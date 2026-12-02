# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Who holds each GPU, BY IDENTITY — a compute process is named by the
#          Docker container or systemd unit it runs in (cgroup), not by its
#          executable ("python3"). Governed tenants (config) are matched on
#          that identity, so okuro knows that the 43 GB "python3" on GPU0 is
#          the ComfyUI container and how to free it.
# index:
#   def cgroup_identity        (/proc/<pid>/cgroup → container id / unit)
#   class DockerNames          (container id → name, cached `docker ps`; background: never blocks)
#   def identify               (pid → {container, unit, cmdline})
#   def parent_pid             (/proc/<pid>/stat → ppid)
#   def redact_cmdline         (secret-looking flag values masked before a row leaves)
#   def smi_processes          (EVERY VRAM holder per GPU: compute AND graphics; NVML, no subprocess)
#   def refresh_smi_fallback   (truth pass only: the bounded nvidia-smi read when NVML cannot)
#   def smi_utilization        (compute load per process — nvidia-smi pmon)
#   def with_utilization       (holder rows + sm_pct, the card's own measurement)
#   BUSY_SM_PCT · load_of · card_reason · class CardLoad
#                              (the one "working by the card" bar + cached reader)
#   def holders                (per-GPU processes + identity + governed tenant)
#   def match_tenant           (identity × governed tenant rules)
# AGENT_HEADER_END -->
"""GPU holders by identity.

nvidia-smi reports a pid and an executable name. For a containerised server
that name is ``python3`` — useless for deciding what may be freed. The cgroup
of the pid names what really runs it:

- ``/system.slice/docker-<64 hex>.scope`` (cgroup v2, systemd driver) or
  ``/docker/<64 hex>`` (cgroupfs driver) → a Docker container, whose name
  ``docker ps`` resolves;
- ``…/<unit>.service`` → a systemd unit — the DEEPEST one: a user service
  sits at ``user@1000.service/app.slice/<unit>.service``, and the user
  manager is not who runs it.

A governed tenant (see :mod:`okuro.inference.gpu_governor`) is matched on this
identity, never on a pid (pids change on every container restart).

Reading ``/proc/<pid>/cgroup`` works for other users' processes (root-owned
containers) without privileges. All I/O is injectable.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Callable, Optional

from okuro.system import nvml

_DOCKER_SCOPE = re.compile(r"docker-([0-9a-f]{12,64})\.scope")
_DOCKER_PATH = re.compile(r"/docker/([0-9a-f]{12,64})(?:/|$)")
_UNIT = re.compile(r"/([^/]+\.service)(?=/|$)")
#: The transient unit ``okuro gpu run`` starts a job in (lease_client): its
#: name carries the lease id, so every process of the job links to the lease.
_LEASE_UNIT = re.compile(r"/okuro-lease-([0-9A-Za-z_-]+)\.(?:scope|service)(?=/|$)")
#: A flag whose name says it carries a credential (``--api-key X``,
#: ``--token=X``, ``HF_TOKEN=X``): its value never leaves in a holder row.
#: A desktop-launched app's scope (systemd's XDG convention,
#: ``app-<launcher>-<app id>-<random>.scope``, e.g. ``app-gnome-okuro-2790976.scope``):
#: the app id names what the user started — the unit above it is only the user
#: manager. ``\x2d`` is systemd's escape for a ``-`` inside the app id.
_APP_SCOPE = re.compile(r"/app-[^-/]+-(.+)-[^-/]+\.scope(?=/|$)")
_SECRET_FLAG = re.compile(r"(key|token|secret|passw|auth|credential)", re.I)


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def cgroup_identity(pid: int, *, read: Callable[[str], str] = _read) -> dict:
    """``{"container_id": ..., "unit": ..., "lease": ..., "app": ...}`` from
    ``/proc/<pid>/cgroup`` (values None when not applicable/unreadable).
    ``lease`` is the lease id of an ``okuro-lease-<id>`` unit the process
    runs in; ``app`` the app id of a desktop-launched app scope."""
    text = read(f"/proc/{int(pid)}/cgroup")
    cid = None
    unit = None
    lease = None
    app = None
    for line in text.splitlines():
        path = line.split(":", 2)[-1]
        m = _DOCKER_SCOPE.search(path) or _DOCKER_PATH.search(path)
        if m and not cid:
            cid = m.group(1)
        units = _UNIT.findall(path)
        if units and not unit:
            unit = units[-1]
        leases = _LEASE_UNIT.findall(path)
        if leases and not lease:
            lease = leases[-1]
        apps = _APP_SCOPE.findall(path)
        if apps and not app:
            app = apps[-1].replace("\\x2d", "-")
    return {"container_id": cid, "unit": unit, "lease": lease, "app": app}


#: ``docker ps`` bound for the background name refresh (slotline E2, V3-5)
DOCKER_TIMEOUT_S = 2.0
#: how long a lookup that MISSES waits for the refresh it started (s) — one
#: wait per refresh, shared by every miss during it (``docker ps`` measured
#: 14-19 ms here, review RE2-01)
DOCKER_MISS_WAIT_S = 0.5
#: no new refresh sooner than this after the last one started (s)
_DOCKER_RETRY_S = 1.0


class DockerNames:
    """Container id → name (and its ``okuro.lease`` label), from ``docker ps``
    (cached; refreshed on a miss). A failed ``docker ps`` (timeout, error,
    non-zero exit) keeps the last good names (review RE2-02).

    ``background`` (the default instance; slotline E2, V3-5): a lookup never
    runs docker itself. A stale cache is refreshed by ONE refresher thread
    (:data:`DOCKER_TIMEOUT_S`) while the lookup answers from the last good
    read. A MISS — the first read in a process, a container started since —
    waits for that refresh at most :data:`DOCKER_MISS_WAIT_S`, so a healthy
    docker resolves it at once and a hung one costs ≤ 0.5 s per refresh,
    never its timeout. What stays unresolved is None and its row is marked
    ``identity_known: False`` (:func:`identify`). With an injected ``run``
    (tests) a miss refreshes inline."""

    def __init__(self, run: Optional[Callable[[list[str]], Optional[str]]] = None,
                 clock: Callable[[], float] = time.monotonic, ttl_s: float = 30.0,
                 background: Optional[bool] = None):
        self._background = (run is None) if background is None else bool(background)
        if run is None:
            bound = DOCKER_TIMEOUT_S if self._background else 10.0
            run = lambda argv: _run_docker(argv, timeout_s=bound)  # noqa: E731
        self._run = run
        self._clock = clock
        self._ttl = ttl_s
        self._at = -1e18
        self._names: dict[str, str] = {}
        self._leases: dict[str, str] = {}
        self._guard = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._started: Optional[float] = None       # time.monotonic() of the refresh in flight
        self._tried = -1e18                         # self._clock() at the last refresh start

    def _refresh(self) -> bool:
        """One ``docker ps``; False (names untouched) when it failed."""
        out = self._run(["docker", "ps", "--no-trunc", "--format",
                         '{{.ID}}\t{{.Names}}\t{{.Label "okuro.lease"}}'])
        if out is None:
            return False
        names, leases = {}, {}
        for line in out.splitlines():
            parts = line.strip("\n").split("\t")
            if len(parts) >= 2 and parts[0].strip():
                names[parts[0].strip()] = parts[1].strip()
                if len(parts) >= 3 and parts[2].strip() and parts[2].strip() != "<no value>":
                    leases[parts[0].strip()] = parts[2].strip()
        self._names = names
        self._leases = leases
        self._at = self._clock()
        return True

    def name(self, container_id: Optional[str]) -> Optional[str]:
        if not container_id:
            return None
        if self._background:
            hit = self._lookup(container_id)
            age = self._clock() - self._at
            if age > self._ttl or (hit is None and age > 1.0):
                self._kick()                    # stale, or a container started since
            if hit is None:
                hit = self._await_refresh(container_id)
            return hit
        if self._clock() - self._at > self._ttl:
            self._refresh()
        hit = self._lookup(container_id)
        if hit is None and self._clock() - self._at > 1.0:
            self._refresh()                     # a container started since the last read
            hit = self._lookup(container_id)
        return hit

    def _await_refresh(self, cid: str) -> Optional[str]:
        """A miss: wait for the refresh in flight, until DOCKER_MISS_WAIT_S
        after it started (every miss during one refresh shares that bound)."""
        started = self._started
        if started is None:
            return self._lookup(cid)            # none in flight (or it just finished)
        left = started + DOCKER_MISS_WAIT_S - time.monotonic()
        if left > 0:
            self._idle.wait(left)
        return self._lookup(cid)

    def _kick(self) -> None:
        """Start the one refresher thread unless it already runs or one
        started less than a second ago."""
        with self._guard:
            if not self._idle.is_set() or self._clock() - self._tried < _DOCKER_RETRY_S:
                return
            self._idle.clear()
            self._tried, self._started = self._clock(), time.monotonic()
        try:
            threading.Thread(target=self._refresh_in_background, name="okuro-docker-names",
                             daemon=True).start()
        except Exception:  # noqa: BLE001 — no thread: never latch (review RE2-08)
            self._settle()

    def _refresh_in_background(self) -> None:
        try:
            self._refresh()
        except Exception:  # noqa: BLE001 — the last good names stay
            pass
        finally:
            self._settle()

    def _settle(self) -> None:
        with self._guard:
            self._started = None
            self._idle.set()

    def _lookup(self, cid: str) -> Optional[str]:
        for full, name in self._names.items():
            if full.startswith(cid) or cid.startswith(full):
                return name
        return None

    def lease(self, container_id: Optional[str]) -> Optional[str]:
        """The container's ``okuro.lease`` label (``okuro gpu run --docker``)."""
        if not container_id or self.name(container_id) is None:
            return None
        for full, lease in self._leases.items():
            if full.startswith(container_id) or container_id.startswith(full):
                return lease
        return None


def _run_docker(argv: list[str], timeout_s: float = 10.0) -> Optional[str]:
    """stdout of ``argv``; None when it failed (timeout, no docker, non-zero
    exit) — "no containers" is "", a failure is not (review RE2-02)."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)
    except (subprocess.SubprocessError, OSError):
        return None
    return done.stdout if done.returncode == 0 else None


_DEFAULT_NAMES: Optional[DockerNames] = None


def _forget_names_in_child() -> None:
    """A forked child starts its own cache (the parent's refresher thread is
    not in it)."""
    global _DEFAULT_NAMES
    _DEFAULT_NAMES = None


os.register_at_fork(after_in_child=_forget_names_in_child)


def _default_names() -> DockerNames:
    global _DEFAULT_NAMES
    if _DEFAULT_NAMES is None:
        _DEFAULT_NAMES = DockerNames()
    return _DEFAULT_NAMES


def identify(pid: int, *, read: Callable[[str], str] = _read,
             names: Optional[DockerNames] = None) -> dict:
    """Identity of one process: container name (if any), systemd unit,
    cmdline, and the okuro lease its unit or container names (``lease``)."""
    ident = cgroup_identity(pid, read=read)
    names = names or _default_names()
    container = names.name(ident["container_id"]) if ident["container_id"] else None
    lease = ident.get("lease") or (names.lease(ident["container_id"]) if container else None)
    cmdline = read(f"/proc/{int(pid)}/cmdline").replace("\x00", " ").strip()
    return {"container": container, "container_id": (ident["container_id"] or None) and ident["container_id"][:12],
            "unit": ident["unit"], "lease": lease, "cmdline": cmdline, "app": ident.get("app"),
            # in a container docker has not named (yet): WHO it is is unknown,
            # never "nobody's" — readers that book or free must not act on it
            "identity_known": not (ident["container_id"] and container is None)}


def parent_pid(pid: int, *, read: Callable[[str], str] = _read) -> Optional[int]:
    """The parent of ``pid`` from ``/proc/<pid>/stat`` (None when unreadable).
    The comm field may contain spaces and parentheses: parse after the LAST
    ``)``."""
    text = read(f"/proc/{int(pid)}/stat")
    tail = text.rsplit(")", 1)[-1].split()
    try:
        return int(tail[1]) if len(tail) > 1 else None
    except ValueError:
        return None


def redact_cmdline(cmdline: str) -> str:
    """The command line with every secret-looking flag value replaced by
    ``***`` — holder rows reach the status API, the web app and the user-program
    log, and a server's ``--api-key`` must not."""
    out: list[str] = []
    mask_next = False
    for tok in (cmdline or "").split(" "):
        if mask_next and tok and not tok.startswith("-"):
            out.append("***")
            mask_next = False
            continue
        mask_next = False
        name, eq, _ = tok.partition("=")
        if eq and _SECRET_FLAG.search(name):
            out.append(f"{name}=***")
            continue
        if tok.startswith("-") and _SECRET_FLAG.search(tok):
            mask_next = True
        out.append(tok)
    return " ".join(out)


def _parse_smi_pids(text: str, bus_index: dict[str, int]) -> dict[int, list[dict]]:
    """``nvidia-smi -q -d PIDS`` → ``{gpu: [{pid, name, used_mb, type}]}``.
    ``type`` is nvidia-smi's: ``C`` compute, ``G`` graphics, ``C+G`` both.
    Every row carries ``used_known``; a use printed ``N/A`` is ``used_mb`` 0
    with ``used_known: False`` (``nvml.fill_unknown``, slotline E2)."""
    out: dict[int, list[dict]] = {}
    gpu: Optional[int] = None
    cur: Optional[dict] = None

    def flush():
        if cur is not None and gpu is not None and cur.get("pid"):
            out.setdefault(gpu, []).append(cur)

    for raw in text.splitlines():
        line = raw.strip()
        if raw.startswith("GPU "):
            flush()
            cur = None
            gpu = bus_index.get(raw[4:].strip().upper())
            if gpu is not None:
                out.setdefault(gpu, [])
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if key == "Process ID":
            flush()
            try:
                cur = {"pid": int(val), "name": "", "used_mb": 0, "type": "C"}
            except ValueError:
                cur = None
        elif cur is not None and key == "Type":
            cur["type"] = val or "C"
        elif cur is not None and key == "Name":
            cur["name"] = val
        elif cur is not None and key == "Used GPU Memory":
            try:
                cur["used_mb"] = int(val.split()[0])
            except (IndexError, ValueError):
                cur["used_mb"] = None              # "N/A": named, its use unknown
    flush()
    for rows in out.values():
        nvml.fill_unknown(rows)
    return out


_BUS_INDEX: dict[str, int] = {}


def _smi(argv: list[str], timeout_s: float = 10.0) -> str:
    from okuro.capability import probed

    def ask() -> str:
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s,
                                  check=True).stdout
        except (subprocess.SubprocessError, OSError):
            return ""

    # one answer per question inside a capability.probe_scope (a page read)
    return probed(("smi", tuple(argv)), ask)


#: slotline E2: nvidia-smi runs for holder rows ONLY in the GPU owner's truth
#: pass (:func:`refresh_smi_fallback`), never on the classify_live path the
#: guard and the card publisher read — each call bounded by this timeout (s)
SMI_FALLBACK_TIMEOUT_S = 5.0
#: how long that read answers for everyone else while NVML cannot (s)
SMI_FALLBACK_MAX_AGE_S = 60.0
_FALLBACK: dict = {"at": None, "rows": {}}
_FALLBACK_LOCK = threading.Lock()


def _smi_bounded(argv: list[str]) -> str:
    return _smi(argv, timeout_s=SMI_FALLBACK_TIMEOUT_S)


def smi_processes(*, run: Optional[Callable[[list[str]], str]] = None,
                  cmdline_fn: Optional[Callable[[int], str]] = None,
                  fallback: bool = False) -> Optional[dict[int, list[dict]]]:
    """EVERY process holding VRAM, per CUDA index: compute (``C``) and
    graphics (``G``: the desktop) — ``--query-compute-apps`` lists compute
    only, so a desktop or a GL/Vulkan holder was invisible.

    ``{gpu: [{pid, name, used_mb, used_known, type, tenant}]}`` (``tenant`` =
    the display name from :func:`okuro.capability._classify_tenant`).

    Without an injected ``run`` this process's NVML session answers and NO
    process is started (slotline E2). When NVML cannot answer, the last
    nvidia-smi read of the truth pass (:func:`refresh_smi_fallback`) answers
    while younger than :data:`SMI_FALLBACK_MAX_AGE_S` — in the GPU owner
    process only, where the truth pass runs. Otherwise None: UNREAD, never
    "no holder" (review RE2-06).
    ``fallback=True`` (the truth pass only) or an injected ``run`` reads
    nvidia-smi here: one ``nvidia-smi -q -d PIDS`` call (~30 ms measured;
    the bus-id → index map is read once), the compute-only view when the
    text cannot be read."""
    from okuro.capability import _classify_tenant, _read_cmdline, gpu_processes, probed

    cmdline_fn = cmdline_fn or _read_cmdline
    if run is None:
        procs = probed("nvml.processes", nvml.processes)
        if procs is not None:
            for rows in procs.values():
                for p in rows:
                    p["tenant"] = _classify_tenant(cmdline_fn(p["pid"]), p["name"])
            return procs
        if not fallback:
            return _fallback_rows()
    run = run or _smi_bounded
    real = run in (_smi, _smi_bounded)
    bus_index = _BUS_INDEX if real else {}
    if not bus_index:
        for line in run(["nvidia-smi", "--query-gpu=index,pci.bus_id",
                         "--format=csv,noheader"]).splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                try:
                    bus_index[parts[1].upper()] = int(parts[0])
                except ValueError:
                    continue
    text = run(["nvidia-smi", "-q", "-d", "PIDS"]) if bus_index else ""
    procs = _parse_smi_pids(text, bus_index) if text else {}
    if not procs:
        return {g: [dict(p, type="C") for p in ps] for g, ps in (gpu_processes() or {}).items()} \
            if real else {}
    for rows in procs.values():
        for p in rows:
            p["tenant"] = _classify_tenant(cmdline_fn(p["pid"]), p["name"])
    return procs


def refresh_smi_fallback() -> bool:
    """The truth pass's step (slotline E2, NA-14): when NVML cannot answer in
    this process, read the holders from nvidia-smi once — each call bounded
    by :data:`SMI_FALLBACK_TIMEOUT_S` — and keep that as the answer
    :func:`smi_processes` gives every other caller. NVML answering → nothing
    runs. True when nvidia-smi was read."""
    if nvml.processes() is not None:
        return False
    rows = smi_processes(fallback=True)
    with _FALLBACK_LOCK:
        _FALLBACK.update(at=time.monotonic(), rows=rows)
    return True


def _fallback_rows() -> Optional[dict[int, list[dict]]]:
    """The truth pass's last read while fresh, else None (unread)."""
    with _FALLBACK_LOCK:
        at, rows = _FALLBACK["at"], _FALLBACK["rows"]
    if at is None or time.monotonic() - at > SMI_FALLBACK_MAX_AGE_S:
        return None
    return {g: [dict(p) for p in ps] for g, ps in (rows or {}).items()}


def _parse_pmon(text: str) -> dict[int, dict[int, int]]:
    """``nvidia-smi pmon -c 1 -s u`` → ``{gpu: {pid: sm %}}``.

    Columns: ``gpu pid type sm mem enc dec …`` — ``sm`` is the fourth on every
    driver. A ``-`` there means the process ran no compute in the sample
    window: 0, not unknown (it IS listed). A GPU with no process prints a row
    whose pid is ``-``: skipped."""
    out: dict[int, dict[int, int]] = {}
    for raw in text.splitlines():
        parts = raw.split()
        if len(parts) < 4 or parts[0].startswith("#"):
            continue
        try:
            gpu, pid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        sm = int(parts[3]) if parts[3].isdigit() else 0
        row = out.setdefault(gpu, {})
        row[pid] = max(row.get(pid, 0), sm)
    return out


def smi_utilization(*, run: Optional[Callable[[list[str]], str]] = None) -> dict[int, dict[int, int]]:
    """The card's own compute load per process, ``{gpu: {pid: sm %}}``, from
    one ``nvidia-smi pmon -c 1 -s u`` (all GPUs, ~90 ms measured). ``{}`` when
    it cannot be read — UNKNOWN, never 0. okuro's busy signals (in-flight
    counters, job keys, Make records) only see work okuro started; this is
    what sees everything else.

    Without an injected ``run``, this process's NVML session answers first:
    the last second's samples, read at once instead of a 1 s ``pmon`` run."""
    if run is None:
        util = nvml.utilization(window_s=1.0)
        if util is not None:
            return util
    text = (run or _smi)(["nvidia-smi", "pmon", "-c", "1", "-s", "u"])
    return _parse_pmon(text) if text else {}


def with_utilization(by_gpu: Optional[dict], util: dict[int, dict[int, int]]) -> dict[int, list[dict]]:
    """Copies of the holder rows, each with ``sm_pct``: the process's compute
    load on that GPU, or None when it was not measured (no reading, or the
    process is newer than the sample)."""
    return {int(g): [dict(r, sm_pct=(util.get(int(g)) or {}).get(int(r.get("pid") or 0)))
                     for r in rows or []]
            for g, rows in (by_gpu or {}).items()}


#: Compute load (% of the card) from which a holder counts as WORKING whatever
#: okuro's own signals say. One bar for the GPU page's "Working · N %" and for
#: every idle decision (unload, stop, free for a waiter).
BUSY_SM_PCT = 10


def load_of(pids_by_gpu: dict, util: dict) -> Optional[int]:
    """The compute load the card measured for these processes together
    (``{gpu: pids}``), capped at 100 — None when none of them was measured."""
    seen = [int((util.get(int(g)) or {})[int(p)]) for g, pids in (pids_by_gpu or {}).items()
            for p in pids or () if int(p) in (util.get(int(g)) or {})]
    return min(100, sum(seen)) if seen else None


def card_reason(sm_pct: Optional[int]) -> Optional[str]:
    """Why a holder counts as working by the card's measurement, or None
    (below :data:`BUSY_SM_PCT`, or not measured)."""
    if sm_pct is None or int(sm_pct) < BUSY_SM_PCT:
        return None
    return f"computing on the card ({int(sm_pct)} % of the GPU)"


class CardLoad:
    """:func:`smi_utilization`, cached for ``max_age_s``: every runtime and
    tenant asked in one GPU-owner pass shares one ``pmon`` read. Thread-safe
    (an idle stop runs on its own thread). An unreadable card reads ``{}``."""

    def __init__(self, read: Optional[Callable[[], dict]] = None, *, max_age_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        self._read = read or smi_utilization
        self._max_age = float(max_age_s)
        self._clock = clock
        self._lock = threading.Lock()
        self._at = -1e18
        self._util: dict = {}

    def __call__(self) -> dict:
        with self._lock:
            if self._clock() - self._at > self._max_age:
                try:
                    self._util = self._read() or {}
                except Exception:  # noqa: BLE001 — no reading: unknown, never "idle"
                    self._util = {}
                self._at = self._clock()
            return self._util


def label(ident: dict, fallback: str = "") -> str:
    """One human label: ``comfyui (container)`` / ``tm-foo.service`` / exe name."""
    if ident.get("container"):
        return f"{ident['container']} (container)"
    unit = ident.get("unit")
    if unit and not unit.startswith(("user@", "session-")):
        return unit
    return fallback or "unknown"


def match_tenant(ident: dict, tenants: list[dict]) -> Optional[dict]:
    """The first governed tenant whose ``match`` rule fits this identity.

    Rules (all given keys must fit): ``container`` (exact name),
    ``container_prefix``, ``unit`` (exact), ``cmdline`` (substring), ``pid``
    (exact — okuro's own ComfyUI, known from the engine registry)."""
    for t in tenants or []:
        rule = t.get("match") or {}
        if not rule:
            continue
        ok = True
        if "container" in rule:
            ok &= ident.get("container") == rule["container"]
        if "container_prefix" in rule:
            ok &= str(ident.get("container") or "").startswith(str(rule["container_prefix"])) \
                if ident.get("container") else False
        if "unit" in rule:
            ok &= ident.get("unit") == rule["unit"]
        if "cmdline" in rule:
            ok &= str(rule["cmdline"]) in (ident.get("cmdline") or "")
        if "pid" in rule:
            ok &= ident.get("pid") is not None and int(ident["pid"]) == int(rule["pid"])
        if ok:
            return t
    return None


def holders(*, processes: Optional[dict] = None, tenants: Optional[list[dict]] = None,
            identify_fn: Optional[Callable[[int], dict]] = None) -> dict[int, list[dict]]:
    """Per GPU: every compute process with its identity and governed tenant.

    ``{gpu: [{pid, name, used_mb, used_known, tenant, container, unit, label,
    governed, identity_known}]}`` — ``identity_known`` False: its container
    or cgroup could not be resolved (slotline E2), so "not this tenant's"
    is not proven.
    — ``governed`` is the matching tenant's name or None. ``tenant`` keeps the
    older cmdline classification (capability.gpu_processes) unless the process
    belongs to a governed tenant: then it is that tenant's name (a process
    inside the governed ``comfyui`` container reports ``comfyui``, not
    ``python3``). ``label`` always names the container / unit."""
    if processes is None:
        processes = smi_processes()
    if tenants is None:
        from okuro.inference.gpu_governor import governed_tenants

        tenants = governed_tenants()
    identify_fn = identify_fn or identify
    out: dict[int, list[dict]] = {}
    for gpu, procs in (processes or {}).items():
        rows = []
        for p in procs or []:
            try:
                ident = identify_fn(int(p.get("pid", 0)))
            except Exception:  # noqa: BLE001 — an unreadable pid keeps its nvidia-smi name
                ident = {"identity_known": False}
            ident = {**ident, "pid": int(p.get("pid", 0) or 0)}
            gov = match_tenant(ident, tenants)
            row = dict(p)
            row.update({
                "container": ident.get("container"),
                "unit": ident.get("unit"),
                "app": ident.get("app"),
                "lease_tag": ident.get("lease"),
                "cmdline": redact_cmdline(ident.get("cmdline") or "")[:200],
                "label": label(ident, p.get("name", "")),
                "governed": gov.get("name") if gov else None,
                "endpoint": gov.get("endpoint") if gov else None,
                "identity_known": ident.get("identity_known", True),
            })
            if gov:
                # Only a GOVERNED tenant is relabelled: its name then carries a
                # configured endpoint (graceful /free). An ungoverned container
                # keeps its nvidia-smi tenant — relabelling it "comfyui"
                # without an endpoint would turn the reclaim modal's "none"
                # into "process_stop" for a server okuro does not govern.
                row["tenant"] = gov.get("name")
            rows.append(row)
        out[int(gpu)] = rows
    return out


__all__ = ["BUSY_SM_PCT", "CardLoad", "DockerNames", "card_reason", "cgroup_identity", "holders",
           "identify", "label", "load_of", "match_tenant", "parent_pid", "redact_cmdline",
           "smi_processes", "smi_utilization", "with_utilization"]
