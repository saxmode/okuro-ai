# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: GPU governor — okuro's hand on GPU holders it does not run itself.
#          Frees a GOVERNED tenant (ComfyUI: POST /free) when a lease needs the
#          GPU, unloads it after N minutes idle, and records every action. It
#          never kills a process and never touches an ungoverned holder.
#          Config is okuro's (conventions: comfyui.governed, gpu.governor.*,
#          gpu.governed) — no hand-set shell env.
# index:
#   config          def governed_comfyui / generate_comfyui / governed_tenants / governor_mode
#   class Governor
#     usage         tenant_usage / holders
#     eviction      evict_foreign (broker foreign_evictor; never a working tenant) / free_gpu / _free
#     idle          idle_tick / _comfy_idle_since
#     waiters       serve_waiters / _working / _busy_reason (settle + free an idle ComfyUI)
#     own ComfyUI   _all_tenants / own_tick (okuro's own install: governed + leased)
#     record        _record / actions / report
# AGENT_HEADER_END -->
"""GPU governor.

Modes (``conventions.gpu.governor.mode``):

- ``observe``  — read identities and idleness, record what WOULD be done,
  send nothing.
- ``dry-run``  — "record only": every would-be call is recorded with its
  exact method, URL and body, nothing is sent (``okuro gpu serve
  --record-only`` or ``gpu.governor.mode: dry-run``).
- ``enforce``  — the DEFAULT (decision D-1, 2026-09-26): send the call, then
  wait until the tenant's VRAM is observed below the free bar.

The governor acts only inside the GPU owner process (``okuro gpu serve`` /
``okuro-gpu.service``) and the explicit CLI commands; okuro-daemon and the
orchestrator never construct one, so the default is live only once that
service runs (the cutover).

Only two kinds of action exist, both targeted:

1. **free a governed tenant** — its own unload endpoint (ComfyUI
   ``POST /free {"unload_models": true, "free_memory": true}``); the server
   stays up, only its models leave VRAM;
2. **stop a named okuro engine** — ``Broker.evict(lease_id)`` on an idle okuro
   lease (the broker's own stop hook, only for engines okuro started).
3. **restart a governed container whose /free got stuck** (decision D-6 B,
   opt-in ``restart_on_stuck_free``): only for an eviction (a lease is waiting
   for the GPU — never for idle unload), only when ``/free`` was answered but the
   tenant's VRAM stayed above the free bar for the grace period, the tenant's
   own ``/queue`` is empty (nothing running, nothing pending — re-read right
   before acting) and no okuro lease depends on it. Done with the container
   runtime (``docker restart --time 60 <name>``: its graceful stop), never a
   signal from okuro. A busy queue means wait. Recorded with VRAM before and
   after.

There is no "kill every compute process on a GPU" path, by design
(GASO's ``cleanup_gpu`` killed llama-server and a voice API service on
2026-09-16).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from okuro.inference.ledger_con import ClosingConnection
from okuro.resolve import coerce

log = logging.getLogger("okuro.inference.gpu_governor")

OBSERVE, DRY_RUN, ENFORCE = "observe", "dry-run", "enforce"
_MODES = (OBSERVE, DRY_RUN, ENFORCE)
_DEFAULT_MODE = ENFORCE
#: GASO's "free" bar: a tenant at or below this holds only a CUDA context.
_FREE_BAR_GB = 2.0
_FREE_WAIT_S = 60.0
_DEFAULT_IDLE_MIN = 30.0
#: A governed ComfyUI idle at least this long (queue empty, nothing in flight)
#: is freed for a WAITING request at once, not after ``idle_unload_min``.
FREE_FOR_WAITER_IDLE_S = 30.0
#: A would-be action is recorded at most this often per tenant (wait loops
#: re-ask every second; the record is evidence, not a flood).
_RECORD_EVERY_S = 60.0
_COMFY_FREE_BODY = {"unload_models": True, "free_memory": True}
#: Grace after an accepted /free before it counts as stuck (the unload is
#: asynchronous: flags wake the worker, models detach, then the cache empties).
_FREE_GRACE_S = 60.0
#: Progress-aware wait after /free (decision A, 2026-09-26). Measured on this
#: machine's ComfyUI 0.7.0: 6.5 GB of models detached at ~2.2 GB/s, and
#: nvidia-smi stays flat at the full amount until the LAST model is detached
#: (then drops in one step) — so nvidia-smi alone cannot tell "slow" from
#: "stuck". ComfyUI's /system_stats torch_vram_free rises while models detach.
#: Rate assumed for the cap: 2.2 GB/s ÷ safety factor 4 = 0.55 GB/s
#: (43 GB → 78 s). The cap never goes below the grace, never above the ceiling.
_FREE_ASSUMED_GBPS = 2.2
_FREE_SAFETY = 4.0
_FREE_MAX_CEILING_S = 300.0
#: No progress (torch free not rising, torch reserved / process VRAM not
#: falling) for this long after the grace → stuck. The measured curve moved
#: every second; 15 s leaves room for one big model's detach step or a gc.
_FREE_STALL_S = 15.0
#: A change smaller than this between samples is noise, not progress.
_PROGRESS_EPS_MB = 64.0
#: `docker restart --time N`: the runtime's own SIGTERM grace for the container.
_RESTART_STOP_S = 60
_RESTART_BACK_WAIT_S = 120.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS governor_actions (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    tenant  TEXT NOT NULL,
    gpu     INTEGER,
    kind    TEXT NOT NULL,
    mode    TEXT NOT NULL,
    call    TEXT NOT NULL DEFAULT '',
    held_gb REAL,
    result  TEXT NOT NULL DEFAULT ''
);
"""
_GOV_ADDED = (("before_gb", "REAL"), ("after_gb", "REAL"), ("progress", "TEXT"))


# ---- config ---------------------------------------------------------------

_CONV_CACHE: dict = {}


def _live_conventions() -> dict:
    """``conventions`` of THIS install's config.yaml, path resolved at CALL
    time (``$OKURO_CONFIG``, else ``okuro_home()/config.yaml`` — the same file
    as yu.conventions in production, but honouring ``$OKURO_HOME`` so a test
    never reads the real one). Cached per file mtime."""
    import os

    import yaml

    env = os.environ.get("OKURO_CONFIG")
    if env:
        path = Path(env).expanduser()
    else:
        from okuro.db.engine import okuro_home

        path = okuro_home() / "config.yaml"
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return {}
    if _CONV_CACHE.get("key") != key:
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            data = {}
        conv = data.get("conventions", data if "host" in data else {})
        _CONV_CACHE.update(key=key, conv=conv if isinstance(conv, dict) else {})
    return _CONV_CACHE["conv"]


def _conv(key: str, default=None, conv: Optional[dict] = None):
    cur = _live_conventions() if conv is None else conv
    for part in key.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (IndexError, ValueError):
                return default
        else:
            return default
        if cur is None:
            return default
    return cur


def _endpoint_block(raw) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    endpoint = str(raw.get("endpoint") or "").strip().rstrip("/")
    endpoints = [str(e).strip().rstrip("/") for e in (raw.get("endpoints") or []) if str(e).strip()]
    if not endpoint and endpoints:
        endpoint = endpoints[0]
    if not endpoint:
        return None
    out = dict(raw)
    out["endpoint"] = endpoint
    out["endpoints"] = endpoints or [endpoint]
    return out


def governed_comfyui(conv: Optional[dict] = None) -> Optional[dict]:
    """The ComfyUI okuro GOVERNS on this machine (frees its VRAM, idle-unloads
    it), from ``conventions.comfyui.governed``::

        comfyui:
          governed: {endpoint: http://127.0.0.1:13003, container: comfyui,
                     gpu: 0, idle_unload_min: 30}

    Governing an instance does NOT make okuro generate on it — see
    :func:`generate_comfyui`. None when not configured."""
    return _endpoint_block(_conv("comfyui.governed", None, conv))


def generate_comfyui(conv: Optional[dict] = None) -> Optional[dict]:
    """The ComfyUI Studio / Draw GENERATES on, from
    ``conventions.comfyui.generate.endpoint(s)``. None (the default) = okuro's
    own install, launched on demand. Independent of the governed instance."""
    return _endpoint_block(_conv("comfyui.generate", None, conv))


def governed_tenants(conv: Optional[dict] = None) -> list[dict]:
    """Every GPU holder okuro governs: the configured ComfyUI (when it names
    the container/unit it runs in) plus ``conventions.gpu.governed``.

    A tenant: ``{name, match: {container|container_prefix|unit|cmdline},
    gpu?, free: {method, url, body}?, idle_unload_min?, activity?}``.

    ``gpu.runtimes`` entries (runtime manager, P1) come first: each with an
    identity is a tenant too (key ``runtime``: its idle unload is the
    manager's, not :meth:`Governor.idle_tick`'s). A runtime naming the same
    container / unit as ``comfyui.governed`` replaces that entry."""
    from okuro.inference.runtimes import GOVERN, runtimes_config, spec_tenant

    out: list[dict] = []
    shadow: set[str] = set()
    for spec in runtimes_config(conv):
        if spec.manage == GOVERN:
            continue                       # the legacy entry itself, built below as before
        t = spec_tenant(spec)
        if t is not None:
            out.append(t)
            shadow |= {spec.name, spec.target}
    comfy = governed_comfyui(conv)
    if comfy and (str(comfy.get("name") or "comfyui") in shadow
                  or (comfy.get("container") or comfy.get("unit")) in shadow):
        comfy = None
    if comfy and (comfy.get("container") or comfy.get("unit")):
        match = {"container": comfy["container"]} if comfy.get("container") else {"unit": comfy["unit"]}
        out.append({
            "name": str(comfy.get("name") or "comfyui"),
            "match": match,
            "gpu": comfy.get("gpu"),
            "endpoint": comfy["endpoint"],
            "free": {"method": "POST", "url": f"{comfy['endpoint']}/free",
                     "body": dict(_COMFY_FREE_BODY)},
            "idle_unload_min": float(comfy.get("idle_unload_min", _DEFAULT_IDLE_MIN) or 0),
            "activity": "comfyui",
            "free_grace_s": float(comfy.get("free_grace_s", _FREE_GRACE_S) or _FREE_GRACE_S),
            "free_stall_s": float(comfy.get("free_stall_s", _FREE_STALL_S) or _FREE_STALL_S),
            # None → derived per call from the held GB (see _free_max_wait_s)
            "free_max_wait_s": (float(comfy["free_max_wait_s"]) if comfy.get("free_max_wait_s")
                                else None),
            "free_max_wait_ceiling_s": float(comfy.get("free_max_wait_ceiling_s",
                                                       _FREE_MAX_CEILING_S) or _FREE_MAX_CEILING_S),
            # D-6 B. Product default OFF: restarting someone's ComfyUI drops its
            # UI session and in-memory history, and a generic install may run
            # it under a supervisor that does not bring it back. This machine
            # turns it on in its config at cutover (the container runs with
            # restart: unless-stopped, and the legacy arbiter already ends it
            # by SIGKILL when /free is stuck — measured 2026-09-26 05:39).
            "restart_on_stuck_free": bool(comfy.get("restart_on_stuck_free", False)),
            "restart": ({"container": comfy["container"]} if comfy.get("container") else None),
        })
    for t in _conv("gpu.governed", [], conv) or []:
        if isinstance(t, dict) and t.get("name") and t.get("match"):
            out.append(dict(t))
    return out


def governor_mode(conv: Optional[dict] = None) -> str:
    mode = str(_conv("gpu.governor.mode", _DEFAULT_MODE, conv) or _DEFAULT_MODE).strip().lower()
    return coerce(mode, _MODES, _DEFAULT_MODE, what="gpu.governor.mode")


# ---- http -----------------------------------------------------------------

def _http(method: str, url: str, body: Optional[dict] = None, timeout: float = 15.0):
    """(status, parsed JSON or None). Network errors → (0, None)."""
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method.upper(),
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw) if raw else None
            except ValueError:
                return resp.status, None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None


def _loopback_url(url: str) -> bool:
    from urllib.parse import urlparse

    try:
        host = (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _docker(argv: list) -> tuple:
    """(returncode, output) of a docker CLI call; (127/126, reason) when docker
    is missing or unreachable — the caller then waits, it never falls back to
    signalling a process."""
    import subprocess

    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=_RESTART_STOP_S + 60)
    except FileNotFoundError:
        return 127, "docker not installed"
    except (subprocess.SubprocessError, OSError) as exc:
        return 126, f"docker unavailable: {exc}"
    return p.returncode, (p.stdout + p.stderr).strip()


def _default_db() -> Path:
    from okuro.inference.broker import _default_db_path

    return _default_db_path()


class Governor:
    def __init__(
        self,
        db_path=None,
        *,
        mode: Optional[str] = None,
        tenants: Optional[list[dict]] = None,
        http: Optional[Callable] = None,
        holders_fn: Optional[Callable[[], dict]] = None,
        broker=None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        free_bar_gb: float = _FREE_BAR_GB,
        free_wait_s: float = _FREE_WAIT_S,
        record_every_s: float = _RECORD_EVERY_S,
        docker: Optional[Callable[[list], tuple]] = None,
        depends_fn: Optional[Callable[[dict], list]] = None,
        restart_back_wait_s: float = _RESTART_BACK_WAIT_S,
        own_fn: Optional[Callable[[], Optional[dict]]] = None,
    ):
        self.db_path = Path(db_path) if db_path is not None else _default_db()
        self.mode = mode if mode in _MODES else governor_mode()
        self.tenants = governed_tenants() if tenants is None else list(tenants)
        self._http = http or _http
        self._holders_fn = holders_fn
        self._broker = broker
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self.free_bar_gb = float(free_bar_gb)
        self.free_wait_s = float(free_wait_s)
        self.record_every_s = float(record_every_s)
        self._last_record: dict[tuple, float] = {}
        self._last_busy: dict[str, float] = {}
        self._docker = docker or _docker
        self._depends_fn = depends_fn
        self.restart_back_wait_s = float(restart_back_wait_s)
        # okuro's OWN ComfyUI is always governed (own_comfy): a tenant derived
        # per call from the engine registry, since it comes and goes.
        self._own_fn = own_fn if own_fn is not None else self._own_from_registry
        #: name → why a managed runtime is busy (door requests / WebSockets),
        #: or None; wired by the GPU owner's runtime manager
        self.runtime_busy: Optional[Callable[[str], Optional[str]]] = None
        #: the card's compute load per process, ``{gpu: {pid: sm %}}``
        #: (``gpu_holders.CardLoad``) — wired by the GPU owner only; None: no
        #: card check (tests, a CLI process), the other signals decide alone
        self.card_load: Optional[Callable[[], dict]] = None
        with self._connect() as con:
            con.executescript(_SCHEMA)
            have = {r["name"] for r in con.execute("PRAGMA table_info(governor_actions)")}
            for col, ddl in _GOV_ADDED:
                if col not in have:
                    try:
                        con.execute(f"ALTER TABLE governor_actions ADD COLUMN {col} {ddl}")
                    except sqlite3.OperationalError:
                        pass

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        return con

    # ---- own ComfyUI --------------------------------------------------------
    def _own_registry(self):
        from okuro.inference.engine_registry import EngineRegistry

        return EngineRegistry(self.db_path)

    def _own_from_registry(self) -> Optional[dict]:
        from okuro.inference.own_comfy import own_instance, own_tenant

        return own_tenant(own_instance(self._own_registry()))

    def _own(self) -> Optional[dict]:
        try:
            t = self._own_fn()
        except Exception:  # noqa: BLE001 — no registry: no own tenant
            log.debug("own ComfyUI tenant unavailable", exc_info=True)
            return None
        if not t:
            return None
        # A configured tenant on the same endpoint already governs it.
        if any(str(c.get("endpoint") or "").rstrip("/") == t["endpoint"] for c in self.tenants):
            return None
        return t

    def _all_tenants(self) -> list[dict]:
        own = self._own()
        return list(self.tenants) + ([own] if own else [])

    def _lease_broker(self):
        if self._broker is None:
            from okuro.inference.broker import Broker

            self._broker = Broker(self.db_path)
        return self._broker

    def own_tick(self) -> dict:
        """GPU-owner pass for okuro's own ComfyUI: the lease ledger says what it
        holds (adopt / heartbeat / grow / release — own_comfy.reconcile)."""
        from okuro.inference.own_comfy import TENANT_NAME, reconcile

        # The same source the tenant list uses (one registry read per pass).
        t = self._own()
        if t is None:
            try:
                raw = self._own_fn()
            except Exception:  # noqa: BLE001
                raw = None
            if raw:   # a configured tenant governs that endpoint; its leases are not ours
                return {"action": "governed by configuration"}
        inst = ({"endpoint": t["endpoint"], "pid": int(t["match"]["pid"]),
                 "gpu_index": int(t.get("gpu") or 0)} if t else None)
        used = 0.0
        if inst is not None:
            used = sum((self.tenant_usage().get(TENANT_NAME) or {}).values())
        return reconcile(self._lease_broker(), inst=inst, used_gb=used,
                         bar_gb=self.free_bar_gb, http=self._http, clock=self._clock)

    # ---- usage ------------------------------------------------------------
    def holders(self) -> dict[int, list[dict]]:
        if self._holders_fn is not None:
            return self._holders_fn()
        from okuro.inference.gpu_holders import holders

        return holders(tenants=self._all_tenants())

    def tenant_usage(self, holders: Optional[dict] = None) -> dict[str, dict[int, float]]:
        """``{tenant: {gpu: GB}}`` for governed tenants currently holding VRAM."""
        holders = self.holders() if holders is None else holders
        out: dict[str, dict[int, float]] = {}
        for gpu, rows in holders.items():
            for r in rows:
                name = r.get("governed")
                if not name:
                    continue
                per = out.setdefault(name, {})
                per[int(gpu)] = round(per.get(int(gpu), 0.0) + float(r.get("used_mb", 0)) / 1024, 3)
        return out

    def _tenant(self, name: str) -> Optional[dict]:
        return next((t for t in self._all_tenants() if t.get("name") == name), None)

    # ---- eviction ---------------------------------------------------------
    def evict_foreign(self, gpu: int, need_gb: float = 0.0) -> bool:
        """Broker ``foreign_evictor``: free governed tenants holding ``gpu``.

        True only when a tenant's VRAM was OBSERVED back below the free bar
        (enforce). In observe / dry-run the would-be call is recorded and
        False is returned — the waiter keeps waiting, nothing is sent."""
        return any(d["decision"] == "freed" for d in self.foreign_reclaim(gpu, need_gb))

    def foreign_reclaim(self, gpu: int, need_gb: float = 0.0, *, dry_run: bool = False,
                        skip: Iterable[str] = (), why: str = "") -> list[dict]:
        """Every governed tenant holding ``gpu`` above the free bar, and what
        became of it — the one rule behind the broker's eviction and the
        owner's reclaim: a working tenant (``_working``) is kept, an idle one
        gets its free call. ``decision``: ``freed`` · ``would free`` (dry run,
        nothing sent or recorded) · ``kept`` (with ``why``) · ``not freed``
        (sent, VRAM not observed back) · the mode's name when not sent.
        ``skip`` = tenant names another verb handles (managed runtimes)."""
        skip = set(skip)
        out: list[dict] = []
        for name, per in sorted(self.tenant_usage().items()):
            held = per.get(int(gpu), 0.0)
            if held <= self.free_bar_gb:
                continue
            tenant = self._tenant(name)
            if not tenant or (tenant.get("runtime") in skip or name in skip):
                continue
            row = {"holder": name, "kind": "tenant", "gb": round(held, 1)}
            if not tenant.get("free"):
                out.append(dict(row, decision="kept", why="it has no free call"))
                continue
            busy = self._working(tenant)
            if busy:
                if not dry_run:
                    self._record(name, int(gpu), "evict", self._call_of(tenant), held,
                                 f"not freed: {busy}")
                out.append(dict(row, decision="kept", why=busy))
                continue
            if dry_run:
                out.append(dict(row, decision="would free"))
                continue
            freed = self._free(tenant, int(gpu), held, kind="evict",
                               why=why or f"a lease needs gpu{gpu} ({need_gb:.1f} GB held outside okuro)")
            out.append(dict(row, decision="freed" if freed else
                            ("not freed" if self.mode == ENFORCE else self.mode)))
        return out

    def serve_waiters(self, broker=None, unload_idle_runtimes=None, stop_idle_runtimes=None,
                      skip_runtimes: bool = False) -> list[dict]:
        """A request waits for a GPU: make room from what is NOT working.

        GPU-owner housekeeping (every ~10 s). For each GPU a non-exclusive
        ticket waits on: (1) nothing to book down (step 2a: no booking
        follows real use after the fact); (2) if the first waiter does not fit, free
        each governed ComfyUI on that GPU that is idle — its own ``/queue``
        empty, nothing in flight on its lease, no activity for
        ``FREE_FOR_WAITER_IDLE_S`` — with its ``/free`` and the progress-aware
        wait, instead of waiting for the ``idle_unload_min`` idle unload; okuro's
        own instance then releases its lease (nothing loaded); (3) managed
        runtimes: idle ones unload (``unload_idle_runtimes``), and when that is
        still short, EMPTY idle ones are stopped (``stop_idle_runtimes``,
        never one a waiter names — owner 2026-11-07, "cheapest first"). A busy
        ComfyUI is never freed: the waiter keeps its place. Steps (2) and (3)
        serve INTERACTIVE waiters only; background waiters get step (1).
        ``skip_runtimes`` (the GPU owner with the broker's unload planner
        wired, placement B step 1): step (2) leaves managed runtimes alone —
        what is freed or stopped for a waiter is chosen from ONE list, by
        Broker._plan_unload, never by a second rule here. Returns what was
        decided.
        """
        broker = broker or self._lease_broker()
        decided: list[dict] = []
        # a waiter its own run's writing holds holds nothing (owner 2026-11-24,
        # A): it is never "the first waiter" a GPU is freed for
        queue = [w for w in broker.queue_report()
                 if not w.get("exclusive") and not w.get("held")]
        if not queue:
            return decided
        # Only an INTERACTIVE waiter may free, unload or stop a runtime: a
        # background one (captions, scheduled callers) gets the cheap step —
        # idle bookings back to real use — and otherwise waits for room.
        # Measured 2026-11-16: waiters unloaded the idle video runtime between
        # jobs 15x in 24 h (389 GB); 27 of 31 clips then started cold.
        # quiet waiters (owner 2026-11-24) are scheduled work too: they free nothing
        urgent = [w for w in queue if str(w.get("priority") or "interactive") not in ("background", "quiet")]
        if not urgent:
            gpus = sorted({int(g) for w in queue for opt in w.get("options") or [] for g in opt})
            for g in gpus:
                decided.append({"gpu": g, "decision": "background waiters only: nothing freed"})
            return decided
        queue = urgent
        need: dict[int, float] = {}
        for w in queue:                       # the FIRST waiter per GPU decides
            for opt in w.get("options") or []:
                for g, gb in opt.items():
                    need.setdefault(int(g), float(gb))
        for g in sorted(need):
            # (no booking is settled to real use here any more — slotline step
            # 2a: admission counts max(booked, used) of every holder, R2)
            adm = float(broker.free_report(g).get("admissible_gb") or 0.0)
            if adm >= need[g]:
                decided.append({"gpu": g, "decision": "fits after settle",
                                "need_gb": need[g], "admissible_gb": round(adm, 1)})
                continue
            usage = self.tenant_usage()
            for tenant in self._all_tenants():
                if tenant.get("activity") != "comfyui" or not tenant.get("free"):
                    continue
                if skip_runtimes and tenant.get("runtime"):
                    continue          # a managed runtime: the broker's unload planner's
                held = (usage.get(tenant["name"]) or {}).get(g, 0.0)
                if held <= self.free_bar_gb:
                    continue
                why = self._busy_reason(tenant, broker)
                if why:
                    decided.append({"gpu": g, "tenant": tenant["name"], "decision": "busy",
                                    "why": why, "held_gb": round(held, 1)})
                    continue
                freed = self._free(tenant, g, held, kind="evict",
                                   why=f"a request waits for gpu{g} ({need[g]:.1f} GB; "
                                       f"admissible {adm:.1f} GB) and ComfyUI is idle")
                if freed and tenant.get("own"):
                    from okuro.inference.own_comfy import release_leases

                    release_leases(broker, "freed for a waiting request")
                decided.append({"gpu": g, "tenant": tenant["name"],
                                "decision": "freed" if freed else self.mode,
                                "held_gb": round(held, 1), "need_gb": need[g]})
            # Managed runtimes (a ComfyUI revision, a model service) are no
            # governed tenant: an idle one holding a loaded model blocked a
            # waiter until its own idle timer (2026-11-01: a vision model waited
            # 4 min behind an idle comfyui-r2 and its Make failed). The runtime
            # manager unloads the idle ones by their busy probe (class fix).
            unloading = False
            if unload_idle_runtimes is not None:
                left = float(broker.free_report(g).get("admissible_gb") or 0.0)
                if left < need[g] and unload_idle_runtimes(g, need[g]):
                    unloading = True
                    decided.append({"gpu": g, "decision": "idle runtimes unloaded",
                                    "need_gb": need[g], "admissible_gb": round(left, 1)})
            # Last cheap step (owner 2026-11-07, "cheapest first"): an EMPTY idle
            # runtime has nothing to unload, yet its booking held a 17 GB job back
            # 25 min on a card with 20.9 GB free (5 Nov) until its idle timer
            # stopped it. Stop such runtimes now — never one a waiter names, and
            # never in a pass that just unloaded (its room shows on the next pass).
            if stop_idle_runtimes is not None and not unloading:
                left = float(broker.free_report(g).get("admissible_gb") or 0.0)
                if left < need[g]:
                    waiting = [f"{w.get('model_id') or ''} {w.get('caller') or ''} {w.get('reason') or ''}"
                               for w in queue]
                    stopped = stop_idle_runtimes(g, need[g] - left, waiting)
                    if stopped:
                        decided.append({"gpu": g, "decision": "idle runtimes stopped (nothing to unload)",
                                        "runtimes": stopped, "need_gb": need[g],
                                        "admissible_gb": round(left, 1)})
        return decided

    def _working(self, tenant: dict) -> Optional[str]:
        """Why a tenant is working right now, or None: a managed runtime's
        busy probe (door traffic, its queue, its own report), else a ComfyUI
        tenant's /queue, else the card's own measurement of its processes.
        Every free of a tenant asks this first."""
        if tenant.get("runtime") and self.runtime_busy is not None:
            why = self.runtime_busy(tenant["runtime"])
            if why:
                return why
        if tenant.get("activity") == "comfyui" and self._queue_idle(tenant) is False:
            return "its queue is not empty"
        return self.card_working(tenant["name"])

    def card_working(self, name: str) -> Optional[str]:
        """Why the CARD says a governed tenant is working — its processes
        compute ≥ ``gpu_holders.BUSY_SM_PCT`` — or None (no reader wired,
        nothing measured, below the bar). A job its /queue does not show (a
        client on another endpoint, a model warm-up) is seen here only."""
        if self.card_load is None:
            return None
        from okuro.inference.gpu_holders import card_reason, load_of

        try:
            pids: dict[int, list[int]] = {}
            for gpu, rows in self.holders().items():
                for r in rows or []:
                    if r.get("governed") == name and r.get("pid"):
                        pids.setdefault(int(gpu), []).append(int(r["pid"]))
            return card_reason(load_of(pids, self.card_load())) if pids else None
        except Exception:  # noqa: BLE001 — no reading: the other signals decide
            log.debug("tenant %s: card load not read", name, exc_info=True)
            return None

    def _busy_reason(self, tenant: dict, broker) -> Optional[str]:
        """Why an idle-looking ComfyUI must NOT be freed now, or None."""
        why = self._working(tenant)
        if why:
            return why
        idle = self._queue_idle(tenant)
        if idle is not True:
            return "its queue is not empty" if idle is False else "its queue is unreadable"
        if tenant.get("own"):
            from okuro.inference.own_comfy import own_leases

            if any(ln.in_flight > 0 for ln in own_leases(broker)):
                return "a run is in flight on its lease"
        since = self._comfy_idle_since(tenant)
        if since is None:
            return "busy"
        if self._clock() - since < FREE_FOR_WAITER_IDLE_S:
            return f"last job {self._clock() - since:.0f}s ago"
        return None

    def free_gpu(self, gpu: int, *, dry_run: bool = False, skip_tenants: Iterable[str] = (),
                 why: str = "") -> dict:
        """Targeted clean-up of one GPU (GASO ``/cleanup`` stand-in, and the
        engine + tenant half of the owner's reclaim): stop IDLE okuro engines
        on it (never one with a request in flight) and free idle governed
        tenants. Ungoverned processes are left alone and reported.

        An engine split over several GPUs is evicted as its group (one stop
        frees every card it holds), found from whichever of its leases sits
        here. ``engines`` / ``tenants`` say what became of each holder;
        ``dry_run`` decides without sending or recording anything."""
        g = int(gpu)
        stopped, engines, seen = [], [], set()
        if self._broker is not None:
            for lease in self._broker.active_leases(g):
                gid = lease.group_id or lease.lease_id
                if not lease.evictable or gid in seen:
                    continue
                seen.add(gid)
                row = {"holder": lease.model_id, "kind": "engine", "gb": round(float(lease.vram_gb), 1)}
                if lease.in_flight > 0:
                    engines.append(dict(row, decision="kept",
                                        why=f"{lease.in_flight} request(s) in flight"))
                    continue
                if dry_run:
                    engines.append(dict(row, decision="would stop"))
                    continue
                if self._broker.evict(gid):
                    stopped.append(lease.model_id)
                    engines.append(dict(row, decision="stopped"))
                    self._record(lease.model_id, g, "stop_engine", "",
                                 lease.vram_gb, "stopped (idle okuro engine)", force=True)
                else:
                    engines.append(dict(row, decision="kept", why="a request started on it"))
        tenants = self.foreign_reclaim(g, dry_run=dry_run, skip=skip_tenants, why=why)
        left = [dict(pid=r.get("pid"), label=r.get("label"), used_mb=r.get("used_mb"),
                     governed=r.get("governed"))
                for r in self.holders().get(g, [])]
        return {"gpu": g, "stopped_engines": stopped,
                "freed_governed": any(d["decision"] == "freed" for d in tenants),
                "engines": engines, "tenants": tenants, "dry_run": bool(dry_run),
                "left_alone": [r for r in left if not r["governed"]]}

    def _call_of(self, tenant: dict) -> dict:
        f = tenant.get("free") or {}
        return {"method": str(f.get("method") or "POST").upper(), "url": f.get("url"),
                "body": f.get("body")}

    def _held_now(self, tenant: dict, gpu: int) -> Optional[float]:
        """GB the tenant holds on ``gpu`` RIGHT NOW, by its own match rule;
        None when that cannot be told (no rule, unreadable holders) — then a
        free goes ahead as before."""
        from okuro.inference.gpu_holders import match_tenant

        if not tenant.get("match"):
            return None
        try:
            rows = (self.holders() or {}).get(int(gpu)) or []
        except Exception:  # noqa: BLE001 — unknown, never "free"
            log.debug("holders unreadable before a free of %s", tenant.get("name"), exc_info=True)
            return None
        # the row's governed label (holders() set it with this same rule) or
        # the tenant's own rule (a runtime tenant built after the holder read)
        mine = [r for r in rows if r.get("governed") == tenant.get("name")
                or match_tenant(r, [tenant]) is not None]
        if any(r.get("used_known") is False for r in mine):
            return None          # E2: an unreadable use is unknown, never 0 ("already free")
        return round(sum(float(r.get("used_mb") or 0) / 1024 for r in mine), 3)

    def _free(self, tenant: dict, gpu: int, held_gb: float, *, kind: str, why: str = "") -> bool:
        call = self._call_of(tenant)
        if not call["url"]:
            return False
        # Already free: nothing to send and nothing happened. MEASURED
        # 2026-11-04: 66 of 174 unload rows were a second /free on a holder
        # another free had just emptied (an evict for a waiter, then the
        # runtime's own unload with its stale held_gb) — logged as "freed
        # 18.3 → 0.6 GB in 0s", a second unload that never was.
        now = self._held_now(tenant, gpu)
        if now is not None and now <= self.free_bar_gb:
            log.debug("%s on gpu%s already free (%.1f GB): %s skipped", tenant.get("name"), gpu,
                      now, kind)
            return True
        if self.mode != ENFORCE:
            self._record(tenant["name"], gpu, kind, call, held_gb,
                         f"{self.mode}: not sent — {why}".strip(" —"))
            return False
        status, _ = self._http(call["method"], call["url"], call["body"])
        if not status or status >= 400:
            self._record(tenant["name"], gpu, kind, call, held_gb, f"HTTP {status or 'error'}",
                         force=True)
            return False
        watch = self._await_free(tenant, gpu, held_gb)
        now_held = watch["end_gb"]
        verdict = watch["verdict"]
        if verdict == "freed":
            self._record(tenant["name"], gpu, kind, call, held_gb,
                         f"freed: {held_gb:.1f} → {now_held:.1f} GB in {watch['duration_s']:.0f}s",
                         force=True, before_gb=held_gb, after_gb=now_held, progress=watch)
            return True
        if verdict == "cap":
            # Still unloading when the cap ran out: NOT stuck. Restarting a
            # server that is visibly freeing memory would throw away the
            # work it is finishing and add a cold start; the waiting lease
            # stays queued and the next eviction round watches again.
            self._record(tenant["name"], gpu, kind, call, held_gb,
                         f"still unloading at the {watch['max_wait_s']:.0f}s cap "
                         f"({held_gb:.1f} → {now_held:.1f} GB) — not stuck, waiting",
                         force=True, before_gb=held_gb, after_gb=now_held, progress=watch)
            return False
        self._record(tenant["name"], gpu, kind, call, held_gb,
                     f"sent, VRAM still {now_held:.1f} GB, no progress for "
                     f"{watch['stalled_s']:.0f}s after {watch['duration_s']:.0f}s (stuck)",
                     force=True, before_gb=held_gb, after_gb=now_held, progress=watch)
        if kind != "evict":
            # idle unload: nobody waits for this GPU — a stuck /free is only
            # recorded; the container is restarted only for a waiting lease
            return False
        return self._restart_stuck(tenant, gpu, now_held, why=why)

    def _free_max_wait_s(self, tenant: dict, held_gb: float) -> float:
        grace = float(tenant.get("free_grace_s") or self.free_wait_s)
        ceiling = float(tenant.get("free_max_wait_ceiling_s") or _FREE_MAX_CEILING_S)
        explicit = tenant.get("free_max_wait_s")
        if explicit:
            return max(grace, min(float(explicit), ceiling))
        derived = float(held_gb) / (_FREE_ASSUMED_GBPS / _FREE_SAFETY)
        return max(grace, min(derived, ceiling))

    def _torch_stats(self, tenant: dict) -> Optional[tuple]:
        """(torch_vram_free_mb, torch_vram_total_mb) of the tenant's first
        device from ComfyUI's /system_stats, None when unreadable."""
        base = str(tenant.get("endpoint") or "").rstrip("/")
        if not base or tenant.get("activity") != "comfyui":
            return None
        status, data = self._http("GET", f"{base}/system_stats")
        try:
            dev = (data or {}).get("devices", [])[0]
            return (float(dev["torch_vram_free"]) / 2**20, float(dev["torch_vram_total"]) / 2**20)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return None

    def _await_free(self, tenant: dict, gpu: int, held_gb: float) -> dict:
        """Watch an accepted /free until the tenant is below the free bar.

        Progress = ComfyUI's torch_vram_free rising, torch_vram_total falling
        or the process's VRAM (nvidia-smi) falling between two samples.
        - within ``free_grace_s``: always keep waiting;
        - after it: ``stuck`` once nothing progressed for ``free_stall_s``;
          without readable /system_stats this is the old rule (stuck at the
          end of the grace);
        - ``cap`` when ``free_max_wait_s`` passes while still progressing.
        Returns the curve summary that goes into the ledger."""
        grace = float(tenant.get("free_grace_s") or self.free_wait_s)
        stall = float(tenant.get("free_stall_s") or _FREE_STALL_S)
        cap = self._free_max_wait_s(tenant, held_gb)
        t0 = self._clock()
        reads = int(cap / 1.0) + 2              # a frozen test clock cannot hang
        prev_held, prev_torch = None, None
        first_torch, last_torch = None, None
        last_progress = t0
        stats_seen = False
        samples = 0
        while True:
            now = self._clock()
            held = self.tenant_usage().get(tenant["name"], {}).get(gpu, 0.0)
            torch = self._torch_stats(tenant)
            samples += 1
            if torch is not None:
                stats_seen = True
                first_torch = first_torch or torch
                last_torch = torch
            progressed = False
            if prev_held is not None and held < prev_held - _PROGRESS_EPS_MB / 1024:
                progressed = True
            if torch is not None and prev_torch is not None and (
                    torch[0] > prev_torch[0] + _PROGRESS_EPS_MB
                    or torch[1] < prev_torch[1] - _PROGRESS_EPS_MB):
                progressed = True
            if progressed:
                last_progress = now
            prev_held = held
            prev_torch = torch if torch is not None else prev_torch
            elapsed = now - t0
            verdict = None
            if held <= self.free_bar_gb:
                verdict = "freed"
            elif elapsed >= grace:
                if not stats_seen:
                    verdict = "stuck"                       # old behaviour, no progress signal
                elif now - last_progress >= stall:
                    verdict = "stuck"
                elif elapsed >= cap:
                    verdict = "cap"
            reads -= 1
            if verdict is None and reads <= 0:
                verdict = "cap" if stats_seen and now - last_progress < stall else "stuck"
            if verdict is not None:
                return {
                    "verdict": verdict, "start_gb": round(float(held_gb), 3),
                    "end_gb": round(float(held), 3), "duration_s": round(elapsed, 1),
                    "stalled_s": round(now - last_progress, 1), "samples": samples,
                    "grace_s": grace, "stall_s": stall, "max_wait_s": round(cap, 1),
                    "system_stats": stats_seen,
                    "torch_free_mb": [round(first_torch[0]), round(last_torch[0])] if first_torch else None,
                    "torch_reserved_mb": [round(first_torch[1]), round(last_torch[1])] if first_torch else None,
                }
            self._sleep(1.0)

    def _await_below_bar(self, tenant: dict, gpu: int, wait_s: float) -> float:
        """Poll the tenant's VRAM until at/below the free bar or ``wait_s``
        passes (bounded by reads too, so a frozen test clock cannot hang)."""
        deadline = self._clock() + wait_s
        reads = int(wait_s / 1.0) + 1
        while True:
            now_held = self.tenant_usage().get(tenant["name"], {}).get(gpu, 0.0)
            if now_held <= self.free_bar_gb:
                return now_held
            reads -= 1
            if self._clock() >= deadline or reads <= 0:
                return now_held
            self._sleep(1.0)

    # ---- D-6 B: guarded restart of a stuck governed container --------------
    def _queue_idle(self, tenant: dict) -> Optional[bool]:
        """True = nothing running or pending; False = busy; None = unreadable."""
        base = str(tenant.get("endpoint") or "").rstrip("/")
        if not base:
            return None
        status, queue = self._http("GET", f"{base}/queue")
        if status != 200 or not isinstance(queue, dict):
            return None
        return not (queue.get("queue_running") or queue.get("queue_pending"))

    def _dependents(self, tenant: dict) -> list:
        """okuro leases that use this tenant (a restart would pull the ground
        from under them): active broker leases whose model or caller names
        the tenant (e.g. a ComfyUI job okuro runs on it)."""
        if self._depends_fn is not None:
            return list(self._depends_fn(tenant))
        if self._broker is None:
            return []
        name = str(tenant.get("name") or "").lower()
        return [ln.model_id for ln in self._broker.active_leases()
                if name and (name in str(ln.model_id).lower() or name in str(ln.caller).lower())]

    def _restart_stuck(self, tenant: dict, gpu: int, held_gb: float, *, why: str = "") -> bool:
        spec = tenant.get("restart") or {}
        container = spec.get("container")
        if not tenant.get("restart_on_stuck_free") or not container:
            return False
        argv = ["docker", "restart", "--time", str(_RESTART_STOP_S), str(container)]
        call = {"runtime": "docker", "argv": argv}
        idle = self._queue_idle(tenant)
        if idle is not True:
            self._record(tenant["name"], gpu, "restart", call, held_gb,
                         "waiting: queue busy — never restarted while a job runs or waits"
                         if idle is False else "waiting: queue unreadable — not restarted",
                         before_gb=held_gb)
            return False
        deps = self._dependents(tenant)
        if deps:
            self._record(tenant["name"], gpu, "restart", call, held_gb,
                         f"waiting: okuro lease(s) depend on it: {', '.join(deps)}",
                         before_gb=held_gb)
            return False
        if self.mode != ENFORCE:
            self._record(tenant["name"], gpu, "restart", call, held_gb,
                         f"{self.mode}: not run — /free stuck at {held_gb:.1f} GB, queue empty"
                         + (f" — {why}" if why else ""), force=True, before_gb=held_gb)
            return False
        if self._queue_idle(tenant) is not True:            # re-read right before acting
            self._record(tenant["name"], gpu, "restart", call, held_gb,
                         "waiting: a job arrived just before the restart", force=True,
                         before_gb=held_gb)
            return False
        rc, out = self._docker(argv)
        if rc != 0:
            self._record(tenant["name"], gpu, "restart", call, held_gb,
                         f"docker failed (rc {rc}): {str(out)[:200]} — waiting", force=True,
                         before_gb=held_gb)
            return False
        after = self._await_below_bar(tenant, gpu, self.restart_back_wait_s)
        ok = after <= self.free_bar_gb
        self._record(tenant["name"], gpu, "restart", call, held_gb,
                     f"restarted: {held_gb:.1f} → {after:.1f} GB" if ok else
                     f"restarted, VRAM still {after:.1f} GB", force=True,
                     before_gb=held_gb, after_gb=after)
        return ok

    def call_hook(self, hook: dict, *, gpu: int, tenant: str, why: str = "") -> dict:
        """Run a lease's own release hook (a caller asked for it, e.g. "unload
        my server when my lease ends"). Same modes: sent only in enforce."""
        call = {"method": str(hook.get("method") or "POST").upper(), "url": hook.get("url"),
                "body": hook.get("body")}
        if not call["url"]:
            return {"sent": False, "reason": "hook has no url"}
        if not _loopback_url(call["url"]):
            # the hook comes from a lease caller's request body: okuro only
            # ever calls back into this machine, never a host a caller names
            self._record(tenant, gpu, "release_hook", call, 0.0,
                         "refused: hook host is not loopback", force=True)
            return {"sent": False, "reason": "hook host is not loopback"}
        if self.mode != ENFORCE:
            self._record(tenant, gpu, "release_hook", call, 0.0,
                         f"{self.mode}: not sent — {why}".strip(" —"), force=True)
            return {"sent": False, "mode": self.mode, "call": call}
        status, _ = self._http(call["method"], call["url"], call["body"])
        self._record(tenant, gpu, "release_hook", call, 0.0, f"HTTP {status or 'error'} — {why}",
                     force=True)
        return {"sent": True, "status": status, "call": call}

    # ---- idle unload ------------------------------------------------------
    def _comfy_idle_since(self, tenant: dict) -> Optional[float]:
        """Epoch seconds of the tenant's last activity, or None when it is
        busy right now (queue not empty) or unreadable."""
        base = str(tenant.get("endpoint") or "").rstrip("/")
        if not base:
            return None
        status, queue = self._http("GET", f"{base}/queue")
        if status != 200 or not isinstance(queue, dict):
            return None
        now = self._clock()
        if queue.get("queue_running") or queue.get("queue_pending"):
            self._last_busy[tenant["name"]] = now
            return None
        last = self._last_busy.get(tenant["name"], 0.0)
        status, hist = self._http("GET", f"{base}/history?max_items=1")
        if status == 200 and isinstance(hist, dict):
            for item in hist.values():
                for msg in ((item or {}).get("status") or {}).get("messages") or []:
                    if isinstance(msg, list) and len(msg) == 2 and isinstance(msg[1], dict):
                        ts = msg[1].get("timestamp")
                        if isinstance(ts, (int, float)):
                            last = max(last, float(ts) / 1000.0)
        return last

    def idle_tick(self) -> list[dict]:
        """Unload every governed tenant idle for its ``idle_unload_min`` that
        still holds VRAM above the free bar. Returns what was decided."""
        decided = []
        usage = self.tenant_usage()
        now = self._clock()
        for tenant in self._all_tenants():
            minutes = float(tenant.get("idle_unload_min") or 0)
            if minutes <= 0 or tenant.get("activity") != "comfyui" or tenant.get("runtime"):
                continue                # a managed runtime: the runtime manager's idle policy
            per = usage.get(tenant["name"], {})
            for gpu, held in sorted(per.items()):
                if held <= self.free_bar_gb:
                    continue
                since = self._comfy_idle_since(tenant)
                if since is None:
                    decided.append({"tenant": tenant["name"], "gpu": gpu, "decision": "busy"})
                    continue
                why = self.card_working(tenant["name"])
                if why:
                    # computing: its idle clock starts after the work, like a
                    # busy /queue (_comfy_idle_since reads _last_busy as floor)
                    self._last_busy[tenant["name"]] = now
                    decided.append({"tenant": tenant["name"], "gpu": gpu, "decision": "busy",
                                    "why": why})
                    continue
                idle_s = now - since
                if idle_s < minutes * 60:
                    decided.append({"tenant": tenant["name"], "gpu": gpu, "decision": "recent",
                                    "idle_min": round(idle_s / 60, 1)})
                    continue
                freed = self._free(tenant, gpu, held, kind="idle_unload",
                                   why=f"idle {idle_s / 60:.0f} min ≥ {minutes:.0f} min")
                if freed and tenant.get("own"):
                    # Its models are gone: so is its claim on the card.
                    from okuro.inference.own_comfy import release_leases

                    release_leases(self._lease_broker(), "idle unload")
                decided.append({"tenant": tenant["name"], "gpu": gpu,
                                "decision": "unloaded" if freed else self.mode,
                                "idle_min": round(idle_s / 60, 1), "held_gb": held,
                                "call": self._call_of(tenant)})
        return decided

    # ---- record -----------------------------------------------------------
    def _record(self, tenant: str, gpu: int, kind: str, call, held_gb: float, result: str,
                *, force: bool = False, before_gb: Optional[float] = None,
                after_gb: Optional[float] = None, progress: Optional[dict] = None) -> None:
        key = (tenant, gpu, kind, result.split(" — ")[0])
        now = self._clock()
        if not force and now - self._last_record.get(key, -1e18) < self.record_every_s:
            return
        self._last_record[key] = now
        log.info("governor %s %s gpu%s: %s (%s)", kind, tenant, gpu, result,
                 json.dumps(call) if call else "")
        with self._connect() as con:
            con.execute("INSERT INTO governor_actions (at, tenant, gpu, kind, mode, call, held_gb, "
                        "result, before_gb, after_gb, progress) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (now, tenant, gpu, kind, self.mode, json.dumps(call) if call else "",
                         round(float(held_gb or 0), 3), result,
                         None if before_gb is None else round(float(before_gb), 3),
                         None if after_gb is None else round(float(after_gb), 3),
                         json.dumps(progress) if progress else None))

    def actions(self, limit: int = 20) -> list[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM governor_actions ORDER BY id DESC LIMIT ?",
                               (int(limit),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["call"] = json.loads(d["call"]) if d["call"] else None
            except ValueError:
                pass
            try:
                d["progress"] = json.loads(d["progress"]) if d.get("progress") else None
            except ValueError:
                pass
            out.append(d)
        return out

    def report(self) -> dict:
        holders = self.holders()
        return {
            "mode": self.mode,
            "free_bar_gb": self.free_bar_gb,
            "tenants": [{k: t.get(k) for k in ("name", "match", "gpu", "endpoint", "free",
                                                "idle_unload_min", "free_grace_s", "free_stall_s",
                                                "free_max_wait_s", "free_max_wait_ceiling_s",
                                                "restart_on_stuck_free", "restart")}
                        for t in self._all_tenants()],
            "usage": self.tenant_usage(holders),
            "holders": holders,
            "actions": self.actions(10),
        }


__all__ = ["DRY_RUN", "ENFORCE", "OBSERVE", "Governor", "generate_comfyui", "governed_comfyui",
           "governed_tenants",
           "governor_mode"]
