# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The slotline invariant guard (WP P1): every 10 s it gathers the
#          ledger (inference.db, READ-ONLY), the cards (NVML), the runtime
#          slice (cgroup), the owner's snapshot, the upstream ComfyUI queues,
#          the GPU event log and the journals; hands one State to the pure
#          checks (gpu_invariants); persists samples, breaches, corrections and
#          their counts in its OWN database (~/.okuro/guard.db). Its own unit
#          (OD1), so it keeps measuring when the GPU owner stalls. Never builds
#          a Broker, never writes inference.db, never calls a runtime door.
# index:
#   constants · def guard_db_path · def toml_path · def load_config · def code_sha
#   read-only sqlite: def open_ro (mode=ro + query_only + a write-refusing authorizer)
#   class Ledger            (active leases, open holds, engines, events, card_state, demand)
#   readers: read_cards · read_procs · holder_groups · read_units · read_owner ·
#            read_prompts · class Journal · read_mixed
#   class Store             (guard.db: samples, records, meta/cursors, counts)
#   class Guard             (one sample → State → findings → records; loop)
#   replays: replay_at (the ledger at a past instant, swept) · replay_journal
#   def report              (breach counts, corrections, soak validity hours)
#   unit: GUARD_UNIT · def unit_text · def unit_path · def install_unit
# AGENT_HEADER_END -->
"""The slotline invariant guard.

The guard is the measuring instrument of the slotline fix program: "stable"
means it shows zero ledger/card breaches in a 24 h soak under parallel load.
So it must not share the failure modes of what it measures:

- **its own process and unit** (OD1) — an owner whose event loop or pools
  stall cannot silence it (G6 is exactly that check);
- **read-only on the ledger** — ``inference.db`` is opened ``mode=ro`` with
  ``PRAGMA query_only`` and an authorizer that refuses every write; a
  ``Broker()`` is never built (its ``__init__`` writes schema);
- **G0 is attribution-free** — NVML device totals against Σ booked, process
  classes by unit / app scope / engine registry only (no lease link);
  G2/G3 use gpu_truth's lease links on purpose (they check the links);
- **upstream runtime ports only** — a GET on ComfyUI's own ``/queue``, never
  the runtime's door (a door request counts as in flight and resets idle).

Everything it writes goes to ``~/.okuro/guard.db`` (``--guard-db`` for a
scratch path). ``--db`` points the ledger at a copy (sensitivity tests on
injected rows, v3 §4.3).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Iterable, Optional

from okuro.inference import gpu_invariants as inv

log = logging.getLogger("okuro.inference.gpu_guard")

GUARD_UNIT = "okuro-gpu-guard.service"
GUARD_DB_NAME = "guard.db"
TOML_NAME = "guard.toml"
DEFAULT_TOML = Path(__file__).with_name("gpu_guard.toml")
#: samples kept this long (OD19's measured desktop p99 and the soak read them)
SAMPLES_KEEP_S = 30 * 86400.0
_GIB = 1024.0
_SLICE = "okuro-runtimes.slice"
#: the journal prefilter (server side, case-insensitive); the frozen regexes
#: are applied to the short-form line afterwards
_JOURNAL_PREFILTER = ("out of memory|killed|oom-kill|cuda|cublas|cudnn|cudaerror|"
                      "allocation on device")


# ---- paths, config, identity ----------------------------------------------------------

def _home() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home()


def guard_db_path() -> Path:
    """``~/.okuro/gpu-guard/guard.db`` — its own directory, so a later
    filesystem sandbox (``ReadWritePaths=%h/.okuro/gpu-guard``) needs no data
    move (RP1-17r; not ~/.okuro/guard/, which holds the git guard's tokens)."""
    return _home() / "gpu-guard" / GUARD_DB_NAME


def ledger_path() -> Path:
    return Path(os.environ.get("OKURO_INFERENCE_DB", str(_home() / "inference.db")))


def toml_path() -> Path:
    """The owner's copy (~/.okuro/guard.toml) if present, else the shipped file."""
    own = _home() / TOML_NAME
    return own if own.is_file() else DEFAULT_TOML


def load_config(path: Optional[Path] = None) -> tuple[dict, inv.Tolerances, str]:
    """(raw toml, tolerances, sha256 of the file's bytes)."""
    import tomllib

    path = Path(path) if path else toml_path()
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    return data, inv.load_tolerances(data), hashlib.sha256(raw).hexdigest()


def code_sha() -> str:
    """sha256 (12 hex) of the guard's own code — what is stamped on records:
    it names the instrument exactly, whatever else the checkout changed."""
    h = hashlib.sha256()
    for name in ("gpu_invariants.py", "gpu_guard.py"):
        h.update((Path(__file__).with_name(name)).read_bytes())
    return h.hexdigest()[:12]


# ---- read-only sqlite --------------------------------------------------------------

_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
_READ_PRAGMAS = {"table_info", "query_only", "data_version", "user_version", "journal_mode"}


def _authorizer(action, arg1, arg2, dbname, source):
    if action in _READ_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        name = str(arg1 or "").lower()
        # table_info(x) carries its table as arg2; query_only=ON is the guard's
        # own lock; any other pragma only as a read (no value)
        if name in ("table_info", "query_only") or (name in _READ_PRAGMAS and arg2 is None):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_TRANSACTION and str(arg1 or "").upper() in ("BEGIN", "COMMIT",
                                                                              "ROLLBACK"):
        return sqlite3.SQLITE_OK              # a read transaction (one snapshot)
    return sqlite3.SQLITE_DENY


def open_ro(path: Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """A connection that cannot write: ``mode=ro`` (the file), ``query_only``
    (the connection) and an authorizer that denies every non-read action."""
    con = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True, timeout=timeout,
                          isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    con.set_authorizer(_authorizer)
    return con


def _columns(con: sqlite3.Connection, table: str) -> set:
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.DatabaseError:
        return set()


def _col(cols: set, name: str, alias: str, default: str = "0") -> str:
    return f"{alias}.{name}" if name in cols else default


# ---- the ledger (inference.db, read-only) ------------------------------------------------

class Ledger:
    """Reads of the broker's ledger. One connection per sample (one snapshot);
    every column added after the first release is optional (X5: additive)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        return open_ro(self.path)

    def _lease_select(self, con) -> str:
        lc, mc = _columns(con, "leases"), _columns(con, "lease_meta")
        hc = _columns(con, "lease_holder")
        return ("SELECT l.lease_id, l.gpu_index, l.model_id, l.vram_gb, l.state, l.created_at, "
                "l.heartbeat_at, l.ttl_s, " + _col(lc, "caller", "l", "''") + " AS caller, "
                "COALESCE(m.group_id, l.lease_id) AS group_id, "
                "COALESCE(m.phase, 'ready') AS phase, "
                + _col(mc, "ram_gb", "m") + " AS ram_gb, "
                + _col(mc, "ended_at", "m") + " AS ended_at, "
                "COALESCE(h.pid, 0) AS holder_pid, "
                + _col(mc, "serial", "m") + " AS serial, "
                + _col(hc, "start_ticks", "h") + " AS holder_ticks "
                "FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                "LEFT JOIN lease_holder h ON h.group_id=COALESCE(m.group_id, l.lease_id)")

    @staticmethod
    def _lease(r) -> inv.LeaseRow:
        return inv.LeaseRow(
            lease_id=str(r["lease_id"]), gpu=int(r["gpu_index"]), model_id=str(r["model_id"]),
            vram_gb=float(r["vram_gb"] or 0), state=str(r["state"]),
            created_at=float(r["created_at"] or 0), heartbeat_at=float(r["heartbeat_at"] or 0),
            ttl_s=float(r["ttl_s"] or 0), caller=str(r["caller"] or ""),
            group_id=str(r["group_id"] or ""), phase=str(r["phase"] or "ready"),
            ram_gb=float(r["ram_gb"] or 0), ended_at=float(r["ended_at"] or 0),
            holder_pid=int(r["holder_pid"] or 0), holder_ticks=int(r["holder_ticks"] or 0),
            serial=bool(r["serial"] or 0) if "serial" in r.keys() else False)

    def active_leases(self, con) -> list[inv.LeaseRow]:
        """EVERY ``state='active'`` row — no TTL filter (v2 §5.1): a lease past
        its TTL that nobody reaped is still booked to whoever reads it."""
        q = self._lease_select(con) + " WHERE l.state='active' ORDER BY l.created_at"
        return [self._lease(r) for r in con.execute(q).fetchall()]

    def leases_around(self, con, t0: float, t1: Optional[float] = None) -> list[inv.LeaseRow]:
        """Every lease the ledger may have counted at some instant of [t0, t1]
        (replay): created by t1, not ended before t0."""
        t1 = t0 if t1 is None else t1
        q = (self._lease_select(con) + " WHERE l.created_at <= ? AND (l.state='active' OR "
             "COALESCE(NULLIF(" + _col(_columns(con, "lease_meta"), "ended_at", "m") +
             ", 0), l.heartbeat_at + l.ttl_s) > ?)")
        return [self._lease(r) for r in con.execute(q, (float(t1), float(t0))).fetchall()]

    def expired_since(self, con, since: float) -> list[inv.LeaseRow]:
        """Leases the broker marked ``expired`` after ``since`` (B-EXPIRE from
        the ledger itself while gpu_events has no ``expired`` kind — RP1-04)."""
        mc = _columns(con, "lease_meta")
        if "ended_at" not in mc:
            return []
        q = self._lease_select(con) + " WHERE l.state='expired' AND m.ended_at > ? ORDER BY m.ended_at"
        return [self._lease(r) for r in con.execute(q, (float(since),)).fetchall()]

    def open_holds(self, con) -> list[inv.Hold]:
        if not _columns(con, "job_holds"):
            return []
        q = ("SELECT j.lease_id, j.job, j.started_at, COALESCE(l.state, '') AS st, "
             "COALESCE(l.created_at, 0) AS created FROM job_holds j "
             "LEFT JOIN leases l ON l.lease_id=j.lease_id WHERE j.ended_at=0")
        return [inv.Hold(lease_id=str(r["lease_id"]), job=str(r["job"]),
                         started_at=float(r["started_at"]), lease_state=str(r["st"]),
                         lease_created_at=float(r["created"]))
                for r in con.execute(q).fetchall()]

    def engines(self, con) -> list[dict]:
        """The engine registry, read as is (EngineRegistry.list_running would
        DELETE dead rows: a write). Liveness is checked by the caller."""
        if not _columns(con, "engines"):
            return []
        return [dict(r) for r in con.execute(
            "SELECT model_id, gpu_index, pid, lease_id, started_at FROM engines").fetchall()]

    def events_since(self, con, last_id: int, *, limit: int = 5000) -> list[dict]:
        if not _columns(con, "gpu_events"):
            return []
        return [dict(r) for r in con.execute(
            "SELECT id, at, gpu, kind, subject, lease_id, from_gb, to_gb, detail FROM gpu_events "
            "WHERE id > ? ORDER BY id LIMIT ?", (int(last_id), int(limit))).fetchall()]

    def events_between(self, con, t0: float, t1: float, kinds: Iterable[str]) -> list[dict]:
        if not _columns(con, "gpu_events"):
            return []
        ks = list(kinds)
        q = ("SELECT id, at, gpu, kind, subject, lease_id, from_gb, to_gb, detail FROM gpu_events "
             f"WHERE at >= ? AND at <= ? AND kind IN ({','.join('?' * len(ks))}) ORDER BY at")
        return [dict(r) for r in con.execute(q, (float(t0), float(t1), *ks)).fetchall()]

    def max_event_id(self, con) -> int:
        if not _columns(con, "gpu_events"):
            return 0
        row = con.execute("SELECT MAX(id) FROM gpu_events").fetchone()
        return int(row[0] or 0)

    def demand_sources(self, con, leases: list[inv.LeaseRow]) -> int:
        """Distinct callers with an active lease or a ticket (v3 §4.2(c));
        standing leases are records of what is on a card, not demand."""
        callers = {ln.caller or ln.model_id for ln in leases
                   if not str(ln.model_id).startswith("standing:")}
        if _columns(con, "lease_queue"):
            for r in con.execute("SELECT caller, model_id FROM lease_queue").fetchall():
                callers.add(str(r[0] or r[1]))
        return len(callers)


# ---- cards (NVML) ----------------------------------------------------------------------

_RESERVES_TTL_S = 600.0
_reserve_cache: dict = {}


def _reserves() -> dict[int, float]:
    """The policy reserve per card, as the broker reads it (capability:
    ``inference.display_reserve_gb`` on the display GPU). Hardware detection,
    re-read every 10 min — not per sample."""
    hit = _reserve_cache.get("v")
    if hit is not None and time.monotonic() - hit[0] < _RESERVES_TTL_S:
        return hit[1]
    try:
        from okuro.capability import capabilities

        got = {int(g["index"]): float(g.get("reserve_gb", 0) or 0)
               for g in capabilities().get("gpus", []) or []}
    except Exception:  # noqa: BLE001 — no detection: no reserve
        got = {}
    _reserve_cache["v"] = (time.monotonic(), got)
    return got


def read_cards(*, nv=None, reserves: Optional[dict] = None) -> Optional[dict[int, inv.Card]]:
    """``{gpu: Card}``; None when NVML cannot answer (the cards are then
    unknown — never guessed from nvidia-smi totals, which include reserved)."""
    if nv is None:
        from okuro.system import nvml as nv
    mem = nv.memory()
    if mem is None:
        return None
    util = {r.index: r.util_pct for r in (nv.readings(max_age_s=2.0) or [])}
    reserves = _reserves() if reserves is None else reserves
    out = {}
    for gpu, (total, used, free) in mem.items():
        # memory v2: total = reserved + used + free, so usable = used + free
        out[int(gpu)] = inv.Card(gpu=int(gpu), usable_gib=(int(used) + int(free)) / _GIB,
                                 used_gib=int(used) / _GIB,
                                 reserve_gib=float(reserves.get(int(gpu), 0.0)),
                                 util_pct=util.get(int(gpu)))
    return out


# ---- processes -----------------------------------------------------------------------

def known_mb(row: dict) -> Optional[float]:
    """A process row's MiB, or None when the driver could not say. E2 makes an
    unknown explicit; until then anything that is not a real number (or a row
    that says ``used_known: False``) is unknown — never 0."""
    if row.get("used_known") is False or row.get("unknown") is True:
        return None
    v = row.get("used_mb")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _okuro_slice(pid: int, read: Callable[[str], str] = _read_text) -> bool:
    text = read(f"/proc/{int(pid)}/cgroup")
    return "/okuro.slice/" in text or f"/{_SLICE}/" in text


def _alive(pid: int, ticks: Optional[int] = None) -> bool:
    from okuro.inference.broker import proc_start_ticks

    now = proc_start_ticks(int(pid)) if pid else None
    return now is not None and (not ticks or int(ticks) == int(now))


def read_procs(by_gpu: dict, *, leases: list[inv.LeaseRow], engines: list[dict],
               runtime_units: Iterable[str] = (), identify: Optional[Callable] = None,
               okuro_slice: Callable[[int], bool] = _okuro_slice,
               start_ticks: Optional[Callable[[int], Optional[int]]] = None,
               classify: Optional[Callable] = None) -> list[inv.Proc]:
    """NVML process rows → Procs with their G0 class (unit / app scope /
    engine registry / okuro's slices — no lease link) and, separately, the
    lease gpu_truth links them to (G2/G3)."""
    from okuro.inference import gpu_truth

    if identify is None:
        from okuro.inference.gpu_holders import identify
    if start_ticks is None:
        from okuro.inference.broker import proc_start_ticks as start_ticks
    runtime_units = set(runtime_units)
    engine_pids = {int(e["pid"]) for e in engines if e.get("pid")}
    allow = gpu_truth.desktop_allow()
    rows_by_gpu: dict[int, list[dict]] = {}
    procs: list[inv.Proc] = []
    for gpu, rows in (by_gpu or {}).items():
        for raw in rows or []:
            pid = int(raw.get("pid") or 0)
            try:
                ident = identify(pid) or {}
            except Exception:  # noqa: BLE001 — an unreadable pid keeps its NVML name
                ident = {"identity_known": False}                  # as E2's holders()
            # E2: missing key = known; False = a container docker has not
            # named, or identify failed — who it is is unknown, never "foreign"
            id_known = ident.get("identity_known", True) is not False
            unit = ident.get("unit")
            row = {"pid": pid, "name": raw.get("name") or "", "type": raw.get("type") or "C",
                   "used_mb": raw.get("used_mb") if known_mb(raw) is not None else 0,
                   "container": ident.get("container"), "unit": unit, "app": ident.get("app"),
                   "lease_tag": ident.get("lease"), "cmdline": (ident.get("cmdline") or "")[:200],
                   "governed": None, "identity_known": id_known}
            rows_by_gpu.setdefault(int(gpu), []).append(row)
            in_slice = okuro_slice(pid)
            okuro = (gpu_truth.okuro_unit(unit) or gpu_truth.okuro_app(ident.get("app"))
                     or bool(ident.get("lease")) or pid in engine_pids or unit in runtime_units
                     or in_slice or str(unit or "").startswith("okuro-lease-"))
            if okuro:
                cls = inv.OKURO
            elif gpu_truth.is_desktop(row, allow):
                cls = inv.DESKTOP
            else:
                cls = inv.FOREIGN
            standing = (gpu_truth.okuro_unit(unit) and unit not in runtime_units
                        and pid not in engine_pids and not ident.get("lease") and not in_slice)
            mb = known_mb(raw)
            procs.append(inv.Proc(gpu=int(gpu), pid=pid, used_gib=None if mb is None else mb / _GIB,
                                  kind=str(raw.get("type") or "C"), cls=cls, unit=unit,
                                  start_ticks=start_ticks(pid), standing_eligible=bool(standing),
                                  label=gpu_truth.identity_label(row),
                                  # other proof (okuro's slice, an engine pid) settles it
                                  identity_known=id_known or bool(okuro)))
    # the lease each process is linked to (gpu_truth's own rule — G2/G3 check it)
    classify = classify or gpu_truth.classify
    linked = classify(rows_by_gpu, [_as_lease(ln) for ln in leases], engines=engines,
                      ppid_fn=None, links=gpu_truth.lease_links(), desktop=allow)
    link_of = {(int(g), int(r["pid"])): r for g, rs in linked.items() for r in rs
               if r.get("class") == gpu_truth.LEASED}
    for p in procs:
        r = link_of.get((p.gpu, p.pid))
        if r is not None:
            # E2: a split row keeps its primary in lease_id and every lease in
            # lease_ids; before E2 there is only lease_id
            p.linked_lease = r.get("lease_id")
            p.linked_leases = tuple(r.get("lease_ids") or [r.get("lease_id")])
    return procs


def _as_lease(ln: inv.LeaseRow):
    from okuro.inference.broker import Lease

    return Lease(lease_id=ln.lease_id, gpu_index=ln.gpu, model_id=ln.model_id, tier="",
                 vram_gb=ln.vram_gb, state=ln.state, created_at=ln.created_at,
                 heartbeat_at=ln.heartbeat_at, ttl_s=ln.ttl_s, caller=ln.caller,
                 group_id=ln.group_id or ln.lease_id, phase=ln.phase, holder_pid=ln.holder_pid,
                 ram_gb=ln.ram_gb)


def holder_groups(procs: list[inv.Proc], leases: list[inv.LeaseRow]) -> list[inv.HolderGroup]:
    """G2's unit: one holder's leases on one card — and, when one process's
    bytes are split over leases of SEVERAL holders (E2 ``lease_ids``), those
    holders' groups merged into one, so the split is compared as a whole
    (Σ used vs Σ booked) and never lands on the first holder alone. Used = Σ
    of the processes linked to any of its leases (None if one is unknown, or
    nothing is linked: real use is then UNKNOWN, not zero)."""
    key_of: dict[str, str] = {}
    base: dict[str, dict] = {}
    for ln in leases:
        key = f"{ln.holder_pid}:gpu{ln.gpu}" if ln.holder_pid else f"{ln.lease_id}:gpu{ln.gpu}"
        g = base.setdefault(key, {"gpu": ln.gpu, "booked": 0.0, "leases": []})
        g["booked"] += float(ln.vram_gb)
        g["leases"].append(ln.lease_id)
        key_of[ln.lease_id] = key
    parent = {k: k for k in base}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for p in procs:
        # the row's PRIMARY lease (E2: lease_id = the first of lease_ids) gives
        # the root, so the group keeps the key it had before a split showed up
        keys = [key_of[i] for i in (p.linked_leases or (p.linked_lease,)) if i in key_of]
        for k in keys[1:]:
            a, b = find(keys[0]), find(k)
            if a != b:
                parent[b] = a
    merged: dict[str, dict] = {}
    for k, g in base.items():
        m = merged.setdefault(find(k), {"gpu": g["gpu"], "booked": 0.0, "leases": [], "keys": [],
                                        "used": 0.0, "linked": False, "unknown": False})
        m["booked"] += g["booked"]
        m["leases"] += g["leases"]
        m["keys"].append(k)
    for p in procs:
        ids = [i for i in (p.linked_leases or (p.linked_lease,)) if i in key_of]
        if not ids:
            continue
        m = merged[find(key_of[ids[0]])]
        m["linked"] = True
        if p.used_gib is None:
            m["unknown"] = True
        else:
            m["used"] += p.used_gib
    # keyed by its root = the primary lease's holder, so a split that appears
    # or vanishes between samples keeps the same condition (RP1-30); members
    # in the detail
    return [inv.HolderGroup(key=root, members=tuple(sorted(m["keys"])),
                            gpu=m["gpu"], booked_gib=m["booked"],
                            leases=tuple(m["leases"]),
                            used_gib=None if (m["unknown"] or not m["linked"]) else m["used"],
                            unknown=m["unknown"])
            for root, m in merged.items()]


# ---- host RAM (cgroup) -------------------------------------------------------------------

def _user_root() -> Optional[Path]:
    """The user manager's cgroup dir (``…/user@<uid>.service``)."""
    base = Path("/sys/fs/cgroup")
    uid = os.getuid()
    p = base / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service"
    return p if p.is_dir() else None


def slice_dir(root: Optional[Path] = None, name: str = _SLICE) -> Optional[Path]:
    """``okuro-runtimes.slice`` → ``okuro.slice/okuro-runtimes.slice`` (systemd
    nests a dashed slice under its prefix slices)."""
    root = root or _user_root()
    if root is None:
        return None
    stem = name.removesuffix(".slice").split("-")
    parts = ["-".join(stem[:i + 1]) + ".slice" for i in range(len(stem))]
    p = root.joinpath(*parts)
    return p if p.is_dir() else None


def _kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        k, _, v = line.partition(" ")
        if v.strip().lstrip("-").isdigit():
            out[k] = int(v.strip())
    return out


def read_units(sdir: Optional[Path], leases: list[inv.LeaseRow], *,
               unit_of: Callable[[int], Optional[str]],
               read: Callable[[str], str] = _read_text,
               targets: Optional[dict] = None) -> tuple[list[dict], Optional[int]]:
    """Per runtime unit in the slice: resident (anon + shmem), oom_kill total
    and the RAM its active leases book. A lease's RAM belongs to its holder's
    unit, its ``okuro-lease-<id>`` scope, AND — for ``runtime:<name>`` — the
    runtime's own unit (``targets``: name → unit): a runtime gets its holder
    only after start + health (runtimes.py:1388-1393), and its RAM is booked
    from the lease, so a cold start is not "unleased" (RP1-15). Returns
    (rows, slice oom_kill total)."""
    targets = targets or {}
    if sdir is None:
        return [], None
    booked: dict[str, float] = {}
    for ln in leases:
        if ln.ram_gb <= 0:
            continue
        units = set()
        if ln.holder_pid:
            u = unit_of(ln.holder_pid)
            if u:
                units.add(u)
        units.add(f"okuro-lease-{ln.group_id or ln.lease_id}.scope")
        units.add(f"okuro-lease-{ln.lease_id}.scope")
        if str(ln.model_id).startswith("runtime:"):
            target = targets.get(str(ln.model_id)[len("runtime:"):])
            if target:
                units.add(target if target.endswith((".service", ".scope")) else f"{target}.service")
        for u in units:
            booked[u] = booked.get(u, 0.0) + float(ln.ram_gb)
    rows = []
    for child in sorted(sdir.iterdir()) if sdir.is_dir() else []:
        if not child.is_dir() or not child.name.endswith((".service", ".scope")):
            continue
        stat = _kv(read(str(child / "memory.stat")))
        ev = _kv(read(str(child / "memory.events")))
        resident = None
        if "anon" in stat:
            resident = (stat.get("anon", 0) + stat.get("shmem", 0)) / (1024 ** 3)
        rows.append({"unit": child.name, "resident_gib": resident,
                     "booked_gib": booked.get(child.name, 0.0),
                     "oom_kill": ev.get("oom_kill")})
    slice_ev = _kv(read(str(sdir / "memory.events")))
    return rows, slice_ev.get("oom_kill")


def unit_of_pid(pid: int) -> Optional[str]:
    from okuro.inference.gpu_holders import cgroup_identity

    try:
        return cgroup_identity(int(pid)).get("unit")
    except Exception:  # noqa: BLE001
        return None


# ---- the owner ----------------------------------------------------------------------------

def _boot_time() -> float:
    for line in _read_text("/proc/stat").splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    return 0.0


def owner_process(unit: str = "okuro-gpu.service") -> tuple[int, Optional[float], Optional[int]]:
    """(MainPID, its start as epoch, systemd NRestarts) of the GPU owner;
    (0, None, n) when it is down."""
    from okuro.inference.broker import proc_start_ticks

    props = {}
    try:
        out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "MainPID",
                              "-p", "NRestarts"], capture_output=True, text=True,
                             timeout=5).stdout
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    except (subprocess.SubprocessError, OSError):
        pass
    try:
        restarts: Optional[int] = int(props.get("NRestarts", ""))
    except ValueError:
        restarts = None
    try:
        pid = int(props.get("MainPID") or 0)
    except ValueError:
        pid = 0
    ticks = proc_start_ticks(pid) if pid > 0 else None
    if ticks is None:
        return 0, None, restarts
    return pid, _boot_time() + ticks / float(os.sysconf("SC_CLK_TCK")), restarts


def truth_pass_at(home: Optional[Path] = None) -> Optional[float]:
    """When the owner's LAST COMPLETED truth pass ended: ``gpu-truth.json``
    ``at``, written atomically at the end of each pass (gpu_service
    truth_tick). A plain file read — nothing in the owner recomputes it, so
    its age is the truth pass's real age (RP1-05)."""
    try:
        return float(json.loads(((home or _home()) / "gpu-truth.json").read_text())["at"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def observe_interval_s() -> float:
    """The truth pass cadence (``gpu.observe.interval_s``, default 5 s)."""
    try:
        from okuro.inference.gpu_intruders import observe_config

        return float(observe_config()["interval_s"])
    except Exception:  # noqa: BLE001
        return 5.0


def owner_status_url() -> str:
    """The owner's own status endpoint (loopback, no token: gpu_service
    build_api ``status``), on ``gpu.api_port``."""
    from okuro.inference.gpu_governor import _conv

    port = int(_conv("gpu.api_port", 13339) or 13339)
    return f"http://127.0.0.1:{port}/v1/gpu/status"


def owner_body(*, get_json: Optional[Callable] = None, url: Optional[str] = None,
               timeout: float = 2.0) -> tuple[str, Optional[dict]]:
    """(reach, body) of GET /v1/gpu/status with a hard timeout (critic A
    W0-6): ``ok`` + the body; ``timeout`` = no answer in time (stall
    evidence); ``down`` = refused; ``error`` = an answer without a snapshot."""
    get_json = get_json or _http_get_json
    try:
        body = get_json(url or owner_status_url(), timeout)
    except ConnectionRefusedError:
        return "down", None
    except TimeoutError:
        return "timeout", None
    except OSError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ConnectionRefusedError):
            return "down", None
        if isinstance(reason, TimeoutError) or "timed out" in str(exc):
            return "timeout", None
        return "error", None
    except ValueError:
        return "error", None
    if not isinstance(body, dict) or not isinstance(body.get("snapshot"), dict) \
            or "at" not in body["snapshot"]:
        return "error", None
    return "ok", body


def owner_status(*, get_json: Optional[Callable] = None, url: Optional[str] = None,
                 timeout: float = 2.0) -> tuple[str, Optional[float]]:
    """(reach, snapshot at) — :func:`owner_body` reduced. The endpoint
    RECOMPUTES a snapshot older than 30 s before answering, so ``at`` is never
    older than that; the truth pass's own time is ``pass_at`` (RP1-05)."""
    reach, body = owner_body(get_json=get_json, url=url, timeout=timeout)
    return reach, (float(body["snapshot"]["at"]) if body else None)


def body_pass_at(body: Optional[dict]) -> Optional[float]:
    """The truth pass the served snapshot saw: ``user_programs.pass_at``
    (gpu_service status, :935-938) — inside v3.1's HTTP rule (RP1-05)."""
    try:
        return float(((body or {}).get("user_programs") or {})["pass_at"])
    except (KeyError, TypeError, ValueError):
        return None


def is_comfy_runtime(rt: dict, configured: Iterable[str] = ()) -> bool:
    """okuro's own ComfyUI unit, or a runtime configured ``activity:
    comfyui`` — the rule okuro's own GPU page uses (web/gpu_words.is_comfy)."""
    return str(rt.get("target") or "").startswith("okuro-comfyui@") or rt.get("name") in set(configured)


def body_registry(body: Optional[dict], configured_comfy: Iterable[str] = ()) -> Optional[list[dict]]:
    """Every runtime the OWNER runs — config, data-registered and ComfyUI
    revisions alike — from the status body's ``runtimes`` (RP1-25: the
    guard read config only, 3 of the 11 the owner served). None = no body."""
    rows = (body or {}).get("runtimes")
    if not isinstance(rows, list):
        return None
    configured_comfy = set(configured_comfy)
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        out.append({"name": str(r["name"]), "gpu": r.get("gpu"), "upstream": r.get("upstream") or "",
                    "target": r.get("target") or "", "source": r.get("source") or "",
                    "comfy": is_comfy_runtime(r, configured_comfy)})
    return out


# ---- upstream ComfyUI queues (G7) ----------------------------------------------------------

def _http_get_json(url: str, timeout: float):
    import urllib.request

    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def comfy_upstreams(specs=None) -> list[dict]:
    """``[{name, gpu, upstream, target, door}]`` of every ComfyUI runtime (config)."""
    if specs is None:
        from okuro.inference.runtimes import runtimes_config

        specs = runtimes_config()
    out = []
    for s in specs:
        if getattr(s, "activity", None) == "comfyui" and getattr(s, "upstream", ""):
            out.append({"name": s.name, "gpu": s.gpu, "upstream": s.upstream,
                        "target": getattr(s, "target", "") or "",
                        "door": s.door_addr() if hasattr(s, "door_addr") else None})
    return out


def registry_upstreams(registry: list[dict]) -> list[dict]:
    """The ComfyUI upstreams of a registry, in :func:`comfy_upstreams`' shape."""
    return [{"name": r["name"], "gpu": r.get("gpu"), "upstream": r["upstream"],
             "target": r.get("target") or "", "door": None}
            for r in registry if r.get("comfy") and r.get("upstream")]


_STORES_TTL_S = 600.0


def make_stores() -> list[Path]:
    """Every Make store: okuro.db, then each isolation's ``store.db`` (red
    and private lines keep their Make jobs there and their prompts carry
    ``okuro_work = job.id`` — critic A W0-3; the enumeration make.all_backlogs
    uses). Opening an isolation through ``isolation.store()`` would run its
    migrations, so only the path is taken."""
    return make_stores_checked()[0]


def make_stores_checked() -> tuple[list[Path], bool]:
    """(stores, seam ok). The seam is NOT ok when the enumeration raises, or
    when a registered isolation factory produced nothing (extensions logs and
    skips a failing one): then a store may be missing, so an id found
    nowhere is unknown, never "none" (RP1-24)."""
    out = [_home() / "okuro.db"]
    try:
        from okuro import extensions

        isos = extensions.isolations()
        factories = len(getattr(extensions, "_isolations", []) or [])
        ok = len(isos) >= factories
        for iso in isos:
            home = getattr(iso, "home", None)
            if home is not None:
                out.append(Path(home) / "store.db")
            else:
                ok = False
        if not ok:
            log.warning("guard: %d isolation factories, %d isolations — a Make store may be "
                        "missing", factories, len(isos))
        return out, ok
    except Exception:  # noqa: BLE001 — no isolation seam: okuro.db only, and SAY so
        log.warning("guard: the isolation seam failed — Make owners outside okuro.db are "
                    "unknown", exc_info=True)
        return out, False


class MakeJobs:
    """``make_jobs`` rows across every Make store, read-only (JobStore would
    CREATE; an isolation store would migrate)."""

    def __init__(self, paths: Optional[Iterable[Path]] = None, *,
                 discover: Optional[Callable[[], tuple[list[Path], bool]]] = None):
        self._fixed = [Path(p) for p in paths] if paths is not None else None
        self._discover = discover or make_stores_checked
        self._cached: tuple[float, list[Path]] = (-1e18, [])
        self.seam_ok = True
        #: the last owner_of read every store (the guard's ``stores`` source)
        self.last_ok = True

    def paths(self) -> list[Path]:
        if self._fixed is not None:
            return self._fixed
        at, got = self._cached
        if time.monotonic() - at > _STORES_TTL_S or not self.seam_ok:
            got, self.seam_ok = self._discover()
            if self.seam_ok:
                self._cached = (time.monotonic(), got)      # a failure is retried next time
        return got

    @staticmethod
    def _rows(path: Path, ids: list[str]) -> Optional[dict]:
        if not path.is_file():
            return {}
        try:
            con = open_ro(path)
        except sqlite3.Error:
            return None
        try:
            # an unreadable file must read as unknown, not as "no such table"
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                           "name='make_jobs'").fetchone() is None:
                return {}
            q = (f"SELECT id, state, owner_pid, owner_start FROM make_jobs "
                 f"WHERE id IN ({','.join('?' * len(ids))})")
            return {str(r["id"]): dict(r) | {"store": path.parent.name or str(path)}
                    for r in con.execute(q, ids).fetchall()}
        except sqlite3.Error:
            return None
        finally:
            con.close()

    def owner_of(self, ids: list[str]) -> Optional[dict[str, tuple[Optional[bool], str]]]:
        """{id: (owner live?, why)}. A row waiting/running with a live owner
        in ANY store = live. An id found nowhere while a store was unreadable
        = unknown (None) — it may be that store's. All stores unreadable → None."""
        paths = self.paths()
        if not ids:
            self.last_ok = self.seam_ok
            return {}
        found: dict[str, list[dict]] = {}
        unreadable = 0 if self.seam_ok else 1     # a missing store = an unreadable one
        for path in paths:
            got = self._rows(path, ids)
            if got is None:
                unreadable += 1
                continue
            for k, r in got.items():
                found.setdefault(k, []).append(r)
        self.last_ok = unreadable == 0
        if paths and unreadable >= len(paths) and self.seam_ok:
            return None
        out = {}
        for i in ids:
            rows = found.get(i) or []
            live = [r for r in rows if r["state"] in ("waiting", "running")
                    and _alive(int(r["owner_pid"] or 0), int(r["owner_start"] or 0))]
            if live:
                out[i] = (True, str(live[0]["state"]))
            elif rows:
                r = rows[0]
                out[i] = (False, "owner-dead" if r["state"] in ("waiting", "running")
                          else str(r["state"]))
            else:
                out[i] = ((None, "unreadable" if self.seam_ok else "isolation seam failed")
                          if unreadable else (False, "none"))
        return out


def _queue_of(u: dict, timeout: float, get_json: Callable) -> tuple[str, list[inv.Prompt]]:
    """One upstream's queue: ("ok", prompts) · ("down", []) when it refuses
    (a stopped runtime has no prompts) · ("unreadable", []) otherwise."""
    try:
        q = get_json(f"{u['upstream'].rstrip('/')}/queue", timeout)
    except ConnectionRefusedError:
        return "down", []
    except OSError as exc:
        if isinstance(getattr(exc, "reason", None), ConnectionRefusedError):
            return "down", []
        log.debug("queue of %s unreadable: %s", u["name"], exc)
        return "unreadable", []
    except ValueError:
        return "unreadable", []
    prompts = []
    for running, key in ((True, "queue_running"), (False, "queue_pending")):
        for entry in (q or {}).get(key) or []:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            extra = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
            door = extra.get(inv.DOOR_TAG)
            caller = str(door.get(inv.DOOR_CALLER) or "") if isinstance(door, dict) else ""
            prompts.append(inv.Prompt(
                runtime=u["name"], prompt_id=str(entry[1]), gpu=u.get("gpu"),
                okuro_work=str(extra[inv.WORK_KEY]) if extra.get(inv.WORK_KEY) else None,
                door_tagged=bool(door), caller=caller,
                ui=bool(extra.get(inv.UI_KEY)), running=running,
                detail={"number": entry[0], "client_id": extra.get("client_id"),
                        "okuro_job": extra.get("okuro_job"),
                        "create_time": extra.get("create_time"),
                        "upstream": u["upstream"]}))
    return "ok", prompts


def read_queues(upstreams: list[dict], *, make: MakeJobs, timeout: float = 2.0,
                get_json: Callable = _http_get_json) -> tuple[list[inv.Prompt], dict]:
    """Every queued and running prompt of every ComfyUI upstream, read IN
    PARALLEL, each under its own timeout (RP1-26): one slow runtime makes only
    ITS prompts unreadable. Returns (prompts, {runtime: ok|down|unreadable})."""
    import threading

    results: dict[str, tuple] = {}

    def one(u):
        results[u["name"]] = _queue_of(u, timeout, get_json)

    threads = [threading.Thread(target=one, args=(u,), daemon=True,
                                name=f"guard-queue-{u['name']}") for u in upstreams]
    for t in threads:
        t.start()
    end = time.monotonic() + timeout + 0.5
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    state = {u["name"]: results.get(u["name"], ("unreadable", []))[0] for u in upstreams}
    prompts = [p for u in upstreams for p in results.get(u["name"], ("", []))[1]]
    ids = sorted({p.okuro_work for p in prompts if p.okuro_work})
    owners = make.owner_of(ids)
    for p in prompts:
        if p.okuro_work:
            if owners is None:
                p.owner_live, p.owner_state = None, "unreadable"
            else:
                p.owner_live, p.owner_state = owners.get(p.okuro_work, (None, "unreadable"))
    return prompts, state


def read_prompts(upstreams: list[dict], *, make: MakeJobs, timeout: float = 2.0,
                 get_json: Callable = _http_get_json) -> Optional[list[inv.Prompt]]:
    """All prompts, or None when any upstream was unreadable (the strict
    view; the guard itself uses :func:`read_queues`, per runtime)."""
    prompts, state = read_queues(upstreams, make=make, timeout=timeout, get_json=get_json)
    return None if "unreadable" in state.values() else prompts


# ---- journals (B-OOM, suspects, oomd) ------------------------------------------------------

class Journal:
    """New journal entries since the last read (all journals this user may
    read: user, system, kernel). Prefiltered by journalctl, matched exactly
    against the frozen regexes afterwards."""

    def __init__(self, run: Optional[Callable[[list[str]], str]] = None):
        self._run = run or self._journalctl

    @staticmethod
    def _journalctl(argv: list[str]) -> str:
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=15).stdout
        except (subprocess.SubprocessError, OSError):
            return ""

    def tail_cursor(self) -> Optional[str]:
        """The cursor of the newest entry now: reading starts after it (the
        guard grades what happens while it runs, not the history)."""
        m = re.search(r"cursor:\s*(\S+)", self._run(["journalctl", "--no-pager", "-q", "-n", "0",
                                                     "--show-cursor"]))
        return m.group(1) if m else None

    def read(self, *, cursor: Optional[str], since: Optional[float] = None,
             until: Optional[float] = None) -> tuple[list[dict], Optional[str]]:
        argv = ["journalctl", "--no-pager", "-o", "json", "--case-sensitive=false",
                "-g", _JOURNAL_PREFILTER]
        if cursor:
            argv += ["--after-cursor", cursor]
        elif since is not None:
            argv += ["--since", f"@{int(since)}"]
        if until is not None:
            argv += ["--until", f"@{int(until) + 1}"]
        out, last = [], cursor
        for line in self._run(argv).splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            out.append(e)
            last = e.get("__CURSOR") or last
        return out, last


# ---- mixed versions (reach records) ---------------------------------------------------------

def read_mixed(home: Optional[Path] = None) -> Optional[int]:
    """1 when the services' reach records name different code shas, 0 when
    they agree, None when fewer than two records carry a sha (main today: the
    okuro-gpu record holds files only — X.2 adds the sha)."""
    home = home or _home()
    shas = set()
    n = 0
    for path in list(home.glob("*.modules.json")) + list((home / "run").glob("*reach*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        sha = data.get("sha") if isinstance(data, dict) else None
        if sha:
            n += 1
            shas.add(str(sha))
    if n < 2:
        return None
    return 1 if len(shas) > 1 else 0


# ---- the guard's own database ----------------------------------------------------------------

_STORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS samples (
    at REAL NOT NULL, gpu INTEGER NOT NULL, usable REAL, used REAL, booked REAL,
    unavailable REAL, desktop REAL, foreign_gib REAL, unbooked REAL, unknown_rows INTEGER,
    g0b_raw INTEGER, util_pct INTEGER, g0b_ledger INTEGER, okuro_gib REAL, PRIMARY KEY (at, gpu));
CREATE TABLE IF NOT EXISTS sample_globals (
    at REAL PRIMARY KEY, sources TEXT NOT NULL, demand_sources INTEGER, owner_age_s REAL,
    findings INTEGER, cost_ms REAL, mixed INTEGER, spec TEXT, instrument_sha TEXT);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, check_id TEXT NOT NULL,
    key TEXT NOT NULL, severity TEXT NOT NULL, kind TEXT NOT NULL, gpu INTEGER,
    first_at REAL, duration_s REAL, cleared_at REAL, value REAL, limit_v REAL,
    detail TEXT NOT NULL DEFAULT '{}', mixed INTEGER, guard_sha TEXT NOT NULL,
    toml_sha TEXT NOT NULL, spec TEXT NOT NULL DEFAULT '', instrument_sha TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_records_at ON records(at);
CREATE INDEX IF NOT EXISTS idx_records_check ON records(check_id, severity, at);
CREATE TABLE IF NOT EXISTS pending_logs (
    key TEXT PRIMARY KEY, at REAL NOT NULL, record TEXT NOT NULL);
"""
#: columns added after the first build (an older guard.db gets them)
_STORE_ADDED = (("records", "spec", "TEXT NOT NULL DEFAULT ''"),
                ("records", "instrument_sha", "TEXT NOT NULL DEFAULT ''"),
                ("samples", "g0b_ledger", "INTEGER"), ("samples", "okuro_gib", "REAL"),
                ("sample_globals", "spec", "TEXT"), ("sample_globals", "instrument_sha", "TEXT"))


class Store:
    """``guard.db`` — the guard's only write target. One connection for the
    life of the store (RP1-18). ``readonly`` opens an existing file without
    creating or seeding anything (``report`` — RP1-16)."""

    def __init__(self, path: Path, *, readonly: bool = False):
        self.path = Path(path)
        self.readonly = readonly
        if readonly:
            if not self.path.is_file():
                raise FileNotFoundError(f"no guard database at {self.path}")
            self._c = open_ro(self.path)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._c = sqlite3.connect(str(self.path), timeout=10, isolation_level=None,
                                  check_same_thread=False)
        self._c.row_factory = sqlite3.Row
        self._c.execute("PRAGMA journal_mode=WAL")
        self._c.executescript(_STORE_SCHEMA)
        for table, col, ddl in _STORE_ADDED:
            if col not in {r[1] for r in self._c.execute(f"PRAGMA table_info({table})")}:
                self._c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        self._c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('created_at', ?)",
                        (str(time.time()),))

    def close(self) -> None:
        self._c.close()

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self._c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, key: str, value) -> None:
        self._c.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO "
                        "UPDATE SET value=excluded.value", (key, str(value)))

    def write_sample(self, at: float, cards: list[dict], glob: dict) -> None:
        c = self._c
        c.execute("BEGIN")
        try:
            c.executemany(
                "INSERT OR REPLACE INTO samples (at, gpu, usable, used, booked, unavailable, "
                "desktop, foreign_gib, unbooked, unknown_rows, g0b_raw, util_pct, g0b_ledger, "
                "okuro_gib) VALUES (:at, :gpu, :usable, :used, :booked, :unavailable, :desktop, "
                ":foreign, :unbooked, :unknown_rows, :g0b_raw, :util_pct, :g0b_ledger, :okuro)",
                [dict({"g0b_ledger": None, "okuro": None}, **c_, at=at) for c_ in cards])
            c.execute("INSERT OR REPLACE INTO sample_globals (at, sources, demand_sources, "
                      "owner_age_s, findings, cost_ms, mixed, spec, instrument_sha) "
                      "VALUES (?,?,?,?,?,?,?,?,?)",
                      (at, ",".join(sorted(glob["sources"])), glob.get("demand_sources"),
                       glob.get("owner_age_s"), glob.get("findings"), glob.get("cost_ms"),
                       glob.get("mixed"), glob.get("spec"), glob.get("instrument_sha")))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    def insert_record(self, r: inv.Record, *, mixed: Optional[int], guard_sha: str,
                      toml_sha: str, spec: str = "", instrument_sha: str = "") -> int:
        cur = self._c.execute(
            "INSERT INTO records (at, check_id, key, severity, kind, gpu, first_at, "
            "duration_s, value, limit_v, detail, mixed, guard_sha, toml_sha, spec, "
            "instrument_sha) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r.at, r.check, r.key, r.severity, r.kind, r.gpu, r.first_at, r.duration_s,
             r.value, r.limit, json.dumps(r.detail, default=str), mixed, guard_sha, toml_sha,
             spec, instrument_sha))
        return int(cur.lastrowid)

    def clear_record(self, r: inv.Record) -> None:
        """A reported condition ended: stamp the newest open row of it."""
        self._c.execute("UPDATE records SET cleared_at=?, duration_s=? WHERE id=(SELECT "
                        "MAX(id) FROM records WHERE check_id=? AND key=? AND "
                        "kind='condition' AND cleared_at IS NULL)",
                        (r.at, r.duration_s, r.check, r.key))

    def bump_incident(self, rid: int, *, at: float, lines: int, severity: str) -> None:
        """One more line of the same log incident (RP1-06): count it, keep
        the worst severity, never a new row."""
        row = self._c.execute("SELECT detail, severity FROM records WHERE id=?", (rid,)).fetchone()
        if row is None:
            return
        d = json.loads(row["detail"] or "{}")
        d.update(lines=lines, last_line_at=at)
        sev = inv.BREACH if inv.BREACH in (severity, row["severity"]) else row["severity"]
        self._c.execute("UPDATE records SET detail=?, severity=?, duration_s=? - first_at "
                        "WHERE id=?", (json.dumps(d, default=str), sev, at, rid))

    def pend_logs(self, records: list[inv.Record]) -> None:
        self._c.executemany("INSERT OR IGNORE INTO pending_logs (key, at, record) VALUES (?,?,?)",
                            [(r.key + ":" + r.check, r.at, json.dumps(r.as_dict()))
                             for r in records])

    def due_logs(self, before: float) -> list[tuple[str, inv.Record]]:
        rows = self._c.execute("SELECT key, record FROM pending_logs WHERE at <= ? ORDER BY at",
                               (before,)).fetchall()
        return [(r[0], inv.Record(**json.loads(r[1]))) for r in rows]

    def drop_logs(self, keys: list[str]) -> None:
        self._c.executemany("DELETE FROM pending_logs WHERE key=?", [(k,) for k in keys])

    def g0b_near(self, gpu: Optional[int], at: float, window_s: float) -> bool:
        """Did a sample within ±window show G0(b) WITHOUT its OOM clause (card
        full AND ledger over-full) — on that card, or on any when the card is
        unknown? The line being graded cannot satisfy this itself (RP1-07)."""
        q = "SELECT 1 FROM samples WHERE g0b_ledger=1 AND at BETWEEN ? AND ?"
        args: tuple = (at - window_s, at + window_s)
        if gpu is not None:
            q += " AND gpu=?"
            args += (int(gpu),)
        return self._c.execute(q + " LIMIT 1", args).fetchone() is not None

    def prune(self, now: float) -> None:
        self._c.execute("DELETE FROM samples WHERE at < ?", (now - SAMPLES_KEEP_S,))
        self._c.execute("DELETE FROM sample_globals WHERE at < ?", (now - SAMPLES_KEEP_S,))

    def query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return self._c.execute(sql, args).fetchall()


# ---- the instrument's identity ---------------------------------------------------------------

def _okuro_root() -> Path:
    import okuro

    return Path(okuro.__file__).resolve().parent


#: Every okuro module the guard's readers import LAZILY (inside functions).
#: The guard imports them all at start (``warm_closure``), so its import
#: closure is complete before the first sample and the instrument sha is
#: frozen from then on (RP1-27: it used to change at the first okuro_work
#: prompt). `test_instrument_closure_is_complete_at_start` fails when a reader
#: imports something not reached from here.
INSTRUMENT_IMPORTS = (
    "okuro.inference.gpu_invariants", "okuro.inference.gpu_truth", "okuro.inference.gpu_holders",
    "okuro.inference.broker", "okuro.inference.runtimes", "okuro.inference.runtime_slice",
    "okuro.inference.gpu_booking", "okuro.inference.gpu_intruders", "okuro.inference.gpu_governor",
    "okuro.inference.gpu_cutover", "okuro.capability", "okuro.system.nvml", "okuro.extensions",
    "okuro.extensions.isolation", "okuro.ai_models.edition", "okuro.db.engine",
    # okuro's log-record factory (okuro.system.log_redact) imports these on the
    # FIRST log record — in the unit that is the start line, after the freeze
    "okuro.keyring", "okuro.keyring.redact", "okuro.keyring.storage",
)


def warm_closure() -> list[str]:
    """Import every declared module and enumerate the isolations once (which
    loads the extension packages): returns the extension package names whose
    modules the instrument hashes too (RP1-32: an extension package lives
    outside okuro)."""
    import importlib

    for name in INSTRUMENT_IMPORTS:
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 — a missing optional module is not the guard's fault
            log.warning("guard: %s did not import", name, exc_info=True)
    packages = set()
    try:
        from okuro import extensions

        extensions.isolations()                       # loads the extension packages
        # an isolation's factory can return okuro's OWN Isolation class, so the
        # instance's module says okuro.extensions.isolation: the package that
        # decides the isolation's store path is the FACTORY's (RP1-32)
        skip = {"okuro", "builtins"} | set(getattr(sys, "stdlib_module_names", ()))
        for f in list(getattr(extensions, "_isolations", []) or []):
            f = getattr(f, "func", f)                     # a functools.partial
            top = str(getattr(f, "__module__", "") or "").split(".")[0]
            if top and top not in skip:
                packages.add(top)
    except Exception:  # noqa: BLE001
        log.debug("isolations unreadable at start", exc_info=True)
    return sorted(packages)


class Instrument:
    """What the verdicts depend on: the guard's import closure — every okuro
    module, plus the loaded extension packages, plus the
    loaded guard.toml — hashed ONCE at start after :func:`warm_closure`, then
    frozen (RP1-11 / RP1-27). A module imported later is NOT folded into the
    sha (that made the sha flip mid-run); it is listed as a late import
    instead, so a soak can see that its identity was incomplete."""

    def __init__(self, toml_sha: str, *, modules: Optional[Callable[[], dict]] = None,
                 root: Optional[Path] = None, packages: Iterable[str] = ()):
        self.toml_sha = toml_sha
        self._modules = modules or (lambda: dict(sys.modules))
        self._root = root
        self.packages = tuple(packages)
        self.hashes: dict[str, str] = {}
        self.frozen: Optional[str] = None

    def _ours(self, name: str) -> bool:
        return any(name == p or name.startswith(p + ".") for p in ("okuro",) + self.packages)

    def refresh(self) -> str:
        root = self._root or _okuro_root()
        for name, mod in list(self._modules().items()):
            if name in self.hashes or not self._ours(name):
                continue
            f = getattr(mod, "__file__", None)
            if not f:
                continue
            path = Path(f).resolve()
            if name.split(".")[0] == "okuro" and root not in path.parents:
                continue
            try:
                self.hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                self.hashes[name] = "unreadable"
        return self.sha()

    def freeze(self) -> str:
        self.frozen = self.refresh()
        self._at_freeze = set(self.hashes)
        return self.frozen

    def late(self) -> list[str]:
        """Modules of the closure imported after the freeze (never in the sha)."""
        if self.frozen is None:
            return []
        now = {n for n, m in list(self._modules().items()) if self._ours(n)
               and getattr(m, "__file__", None)}
        return sorted(now - self._at_freeze)

    def sha(self) -> str:
        if self.frozen is not None:
            return self.frozen
        h = hashlib.sha256(f"toml:{self.toml_sha}\n".encode())
        for name in sorted(self.hashes):
            h.update(f"{name}:{self.hashes[name]}\n".encode())
        return h.hexdigest()[:16]


# ---- systemd watchdog ---------------------------------------------------------------------------

def sd_notify(state: str) -> bool:
    """``READY=1`` / ``WATCHDOG=1`` to systemd (``Type=notify``,
    ``WatchdogSec``): a guard whose sample loop hangs is restarted instead of
    staying "active" (RP1-10/17). No NOTIFY_SOCKET (a shell) → no-op."""
    import socket

    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(addr)
            sock.sendall(state.encode())
        return True
    except OSError:
        return False


# ---- the guard ------------------------------------------------------------------------------

class Sources:
    """Every input of one sample, each replaceable (tests, ``--db`` copies)."""

    def __init__(self, *, ledger: Ledger, nv=None, make: Optional[MakeJobs] = None,
                 journal: Optional[Journal] = None, home: Optional[Path] = None,
                 upstreams: Optional[Callable[[], list[dict]]] = None,
                 runtime_units: Optional[Callable[[], list[str]]] = None,
                 runtime_targets: Optional[Callable[[], dict]] = None,
                 identify: Optional[Callable] = None, get_json: Callable = _http_get_json,
                 slice_path: Optional[Callable[[], Optional[Path]]] = None,
                 unit_of: Callable[[int], Optional[str]] = unit_of_pid,
                 owner: Callable[[], tuple] = owner_process,
                 owner_status: Optional[Callable[[], tuple[str, Optional[float]]]] = None,
                 reserves: Optional[dict] = None, read: Callable[[str], str] = _read_text,
                 standing_adopt_s: Optional[Callable[[], float]] = None,
                 okuro_slice: Callable[[int], bool] = _okuro_slice,
                 start_ticks: Optional[Callable[[int], Optional[int]]] = None,
                 alive: Optional[Callable[..., bool]] = None,
                 ram_budget: Optional[Callable[[], Optional[float]]] = None,
                 self_pids: Optional[Callable[[], set]] = None,
                 truth_at: Optional[Callable[[], Optional[float]]] = None,
                 observe_interval: Optional[Callable[[], float]] = None):
        self.ledger = ledger
        self.nv = nv
        self.make = make or MakeJobs()
        self.journal = journal or Journal()
        self.home = home
        self.upstreams = upstreams or comfy_upstreams
        self.runtime_units = runtime_units or _runtime_units
        self.runtime_targets = runtime_targets or _runtime_targets
        self.identify = identify
        self.get_json = get_json
        self.slice_path = slice_path or slice_dir
        self.unit_of = unit_of
        self.owner = owner
        self.owner_status = owner_status
        self.reserves = reserves
        self.read = read
        self.standing_adopt_s = standing_adopt_s or _standing_adopt_s
        self.okuro_slice = okuro_slice
        self.start_ticks = start_ticks
        self.alive = alive or _alive
        self.ram_budget = ram_budget or _ram_budget
        self.self_pids = self_pids or (lambda: {os.getpid()})
        self.truth_at = truth_at or (lambda: truth_pass_at(self.home))
        self.observe_interval = observe_interval or observe_interval_s


def _runtime_units() -> list[str]:
    return [t for t in _runtime_targets().values() if t]


def _runtime_targets() -> dict:
    """``{runtime name: its systemd unit}`` (gpu.runtimes)."""
    try:
        from okuro.inference.runtimes import runtimes_config

        return {s.name: s.target for s in runtimes_config() if s.target}
    except Exception:  # noqa: BLE001
        return {}


def _ram_budget() -> Optional[float]:
    """The runtime slice's admission line (runtime_slice.budget high_gb)."""
    try:
        from okuro.inference.runtime_slice import budget

        b = budget()
        return float(b["high_gb"]) if b else None
    except Exception:  # noqa: BLE001
        return None


def _standing_adopt_s() -> float:
    try:
        from okuro.inference.gpu_booking import standing_config

        return float(standing_config()["adopt_after_s"])
    except Exception:  # noqa: BLE001
        return 60.0


class Guard:
    """One sample at a time: gather → State → findings → records → guard.db.

    Sources are read concurrently, each under ONE per-sample deadline
    (``[sample] deadline_s``): a source that has not answered by then is
    unreadable for this sample, and a source still stuck from an earlier
    sample is not asked again until it returns — so a hung docker, NVML or
    journalctl never stops the sampling, and never piles up threads (RP1-10).
    """

    def __init__(self, sources: Sources, store: Store, *, config: Optional[tuple] = None,
                 clock: Callable[[], float] = time.time):
        self.src = sources
        self.store = store
        self.data, self.tol, self.toml_sha = config or load_config()
        self.guard_sha = code_sha()
        self.instrument = Instrument(self.toml_sha, packages=warm_closure())
        self.instrument_sha = self.instrument.freeze()
        self._late: list[str] = []
        self._registry: Optional[tuple[float, list[dict]]] = None
        #: every ComfyUI seen this run (registry ∪ config) — RP1-34(c)
        self._seen_comfy: dict[str, dict] = {}
        self.clock = clock
        self.deadline_s = float((self.data.get("sample") or {}).get("deadline_s", 8.0))
        self._inflight: dict = {}
        self.tracker = inv.Tracker(gap_s=3 * self.tol.interval_s)
        saved = store.get("tracker")
        if saved:
            try:
                self.tracker.load(json.loads(saved))
            except (ValueError, TypeError, KeyError):
                log.warning("guard: saved conditions unreadable — starting fresh")
        self._unit_oom: dict[str, int] = json.loads(store.get("unit_oom", "{}") or "{}")
        last_slice = store.get("slice_oom")
        self._slice_oom: Optional[int] = int(last_slice) if last_slice not in (None, "") else None
        self._incidents: dict[str, dict] = json.loads(store.get("incidents", "{}") or "{}")
        self._expired_seen: list[str] = json.loads(store.get("expired_seen", "[]") or "[]")
        self._owner_start: Optional[float] = None
        self._first_snap: Optional[float] = None
        self._restarts_ok: Optional[int] = None
        self._restart_hist: list[tuple[float, int]] = []
        self._pid_gpu: dict[int, int] = {}
        self._recent_oom: list[tuple[Optional[int], float]] = []
        self._running: list[dict] = []
        self._prev_leases: list[inv.LeaseRow] = []
        legacy = float((self.data.get("g8") or {}).get("legacy_before", 0) or 0)
        self.legacy_before = legacy or float(store.get("created_at") or 0)
        store.put("guard_sha", self.guard_sha)
        store.put("toml_sha", self.toml_sha)
        store.put("spec_version", self.tol.spec_version)
        store.put("instrument_sha", self.instrument_sha)

    # -- sources -------------------------------------------------------------------
    def _read_ledger(self, last_id: Optional[int], expired_since: float) -> dict:
        con = self.src.ledger.connect()
        try:
            con.execute("BEGIN")             # one read snapshot for every ledger read
            out = {"leases": self.src.ledger.active_leases(con),
                   "holds": self.src.ledger.open_holds(con),
                   "engines": [e for e in self.src.ledger.engines(con)
                               if self.src.alive(int(e.get("pid") or 0))]}
            if last_id is None:
                last_id = self.src.ledger.max_event_id(con)   # from now on, not the history
            out["events"] = self.src.ledger.events_since(con, last_id)
            out["event_id"] = max([last_id] + [int(e["id"]) for e in out["events"]])
            out["expired"] = self.src.ledger.expired_since(con, expired_since)
            out["demand"] = self.src.ledger.demand_sources(con, out["leases"])
            con.execute("COMMIT")
            return out
        finally:
            con.close()

    def _read_nvml(self):
        nv = self.src.nv
        if nv is None:
            from okuro.system import nvml as nv
        cards = read_cards(nv=nv, reserves=self.src.reserves)
        return cards, (nv.processes() if cards is not None else None)

    def _read_owner(self):
        got = tuple(self.src.owner())
        pid, started = got[0], got[1]
        restarts = got[2] if len(got) > 2 else None
        body = None
        if self.src.owner_status is not None:
            ans = tuple(self.src.owner_status())
            reach, status_at = ans[0], ans[1]
            body = ans[2] if len(ans) > 2 else None
        else:
            reach, body = owner_body(get_json=self.src.get_json,
                                     timeout=self.tol.g6_http_timeout_s)
            status_at = float(body["snapshot"]["at"]) if body else None
        return {"pid": pid, "started": started, "restarts": restarts, "reach": reach,
                "status_at": status_at, "pass_at": body_pass_at(body),
                "file_at": self.src.truth_at(), "cadence": float(self.src.observe_interval()),
                "registry": body_registry(body, self._configured_comfy()) if body else None}

    def _configured_comfy(self) -> set:
        return {u["name"] for u in self.src.upstreams()}

    def _known_registry(self, now: float) -> tuple[list[dict], bool]:
        """The owner's full runtime registry (last good status body, ≤ 10 min
        old) — or config alone, flagged incomplete (RP1-25)."""
        if self._registry is not None and now - self._registry[0] <= _STORES_TTL_S:
            return self._registry[1], True
        cfg = [{"name": u["name"], "gpu": u.get("gpu"), "upstream": u["upstream"],
                "target": u.get("target") or "", "source": "gpu.runtimes", "comfy": True}
               for u in self.src.upstreams()]
        return cfg, False

    def _fetch_body(self) -> Optional[dict]:
        if self.src.owner_status is not None:
            ans = tuple(self.src.owner_status())
            return ans[2] if len(ans) > 2 else None
        return owner_body(get_json=self.src.get_json, timeout=self.tol.g6_http_timeout_s)[1]

    def _read_queues(self, now: float):
        registry, complete = self._known_registry(now)
        if not complete:
            # no fresh registry yet (first sample, owner was away): ask once
            reg = body_registry(self._fetch_body(), self._configured_comfy())
            if reg is not None:
                self._registry = (now, reg)
                registry, complete = reg, True
        ups = registry_upstreams(registry)
        names = {u["name"] for u in ups}
        ports = {u["upstream"].rstrip("/") for u in ups}
        # (b) config's ComfyUIs are a floor for the reads too
        for u in self.src.upstreams():
            port = (u.get("upstream") or "").rstrip("/")
            if port and u["name"] not in names and port not in ports:
                ups.append(dict(u, door=None))
                names.add(u["name"])
                ports.add(port)
        # (c) a ComfyUI listed before and omitted now is NOT gone until it is
        # proven gone (RP1-34): it is still read, and an unreadable one holds
        # its own conditions. Proof of gone: its port refuses (nothing serves
        # a prompt there), or the owner gave its port to a listed runtime
        for name, u in list(self._seen_comfy.items()):
            if name in names:
                continue
            if u["upstream"].rstrip("/") in ports:
                self._seen_comfy.pop(name, None)               # port reassigned
                continue
            ups.append(dict(u, door=None, vanished=True))
            names.add(name)
        for u in ups:
            if not u.get("vanished"):
                self._seen_comfy[u["name"]] = {k: u.get(k) for k in ("name", "gpu", "upstream",
                                                                      "target")}
        prompts, state = read_queues(
            ups, make=self.src.make,
            timeout=float((self.data.get("sample") or {}).get("queue_timeout_s", 2.0)),
            get_json=self.src.get_json)
        for u in ups:
            if u.get("vanished") and state.get(u["name"]) == "down":
                self._seen_comfy.pop(u["name"], None)          # positively gone
        return ups, prompts, state, registry, complete

    def _read_journal(self, cursor: Optional[str], since: Optional[float]):
        cursor = cursor or self.src.journal.tail_cursor()
        if cursor is None and since is None:
            since = self.clock()
        return self.src.journal.read(cursor=cursor, since=since)

    def _read_slice(self):
        sdir = self.src.slice_path()
        return sdir

    def _concurrent(self, jobs: dict) -> dict:
        """Run every job under one deadline; returns {name: result} for the
        ones that answered in time (a missing name = unreadable now). Daemon
        threads: a source stuck in a driver call never holds the process."""
        import threading

        started = {}
        for name, fn in jobs.items():
            prev = self._inflight.get(name)
            if prev is not None and prev["thread"].is_alive():
                log.warning("guard: source %s still busy from an earlier sample — unreadable", name)
                continue
            job = {"done": threading.Event(), "ok": False, "value": None}

            def run(fn=fn, job=job, name=name):
                try:
                    job["value"], job["ok"] = fn(), True
                except Exception:  # noqa: BLE001 — one source failing = that source unknown
                    log.exception("guard: source %s failed", name)
                finally:
                    job["done"].set()

            job["thread"] = threading.Thread(target=run, name=f"guard-{name}", daemon=True)
            self._inflight[name] = started[name] = job
            job["thread"].start()
        end = time.monotonic() + self.deadline_s
        out = {}
        for name, job in started.items():
            if not job["done"].wait(max(0.0, end - time.monotonic())):
                log.warning("guard: source %s missed the %.0f s deadline — unreadable",
                            name, self.deadline_s)
                continue
            if job["ok"]:
                out[name] = job["value"]
        return out

    # -- one sample ------------------------------------------------------------------
    def gather(self, now: float) -> tuple[inv.State, dict]:
        st = inv.State(at=now, legacy_before=self.legacy_before)
        extra: dict = {"events": [], "logs": [], "expired": [], "demand_sources": None,
                       "upstreams": []}
        known = st.known
        last = self.store.get("event_id")
        expired_since = float(self.store.get("expired_since") or now)
        cursor = self.store.get("journal_cursor")
        since = None if cursor else (float(self.store.get("journal_since"))
                                     if self.store.get("journal_since") else None)
        got = self._concurrent({
            "ledger": lambda: self._read_ledger(None if last is None else int(last), expired_since),
            "nvml": self._read_nvml,
            "owner": self._read_owner,
            "queues": lambda: self._read_queues(now),
            "journal": lambda: self._read_journal(cursor, since),
            "slice": self._read_slice,
            "standing": self.src.standing_adopt_s,
            "budget": self.src.ram_budget,
        })
        if "owner" in got and got["owner"]["registry"] is not None:
            self._registry = (now, got["owner"]["registry"])
        if "queues" in got and got["queues"][4]:
            self._registry = (now, got["queues"][3])
        # every runtime unit the OWNER runs (config + data + revisions), with
        # config's as the floor — G4's RAM mapping, okuro-started classing (RP1-25)
        reg_now, _ = self._known_registry(now)
        targets = dict(self.src.runtime_targets())
        targets.update({r["name"]: r["target"] for r in reg_now if r.get("target")})
        runtime_units = sorted(set(targets.values()) | set(self.src.runtime_units()))
        if "standing" in got:
            st.standing_adopt_s = float(got["standing"])
        st.ram_budget_gib = got.get("budget")
        engines: list = []
        if "ledger" in got:
            L = got["ledger"]
            st.leases, st.holds, engines = L["leases"], L["holds"], L["engines"]
            extra.update(events=L["events"], event_id=L["event_id"], expired=L["expired"],
                         demand_sources=L["demand"], expired_scan_at=now)
            known.add("ledger")
        cards, by_gpu = got.get("nvml", (None, None))
        if cards is not None:
            st.cards = cards
            known.add("cards")
        if by_gpu is not None and "ledger" in known:
            try:
                st.procs = read_procs(by_gpu, leases=st.leases, engines=engines,
                                      runtime_units=runtime_units,
                                      identify=self.src.identify,
                                      okuro_slice=self.src.okuro_slice,
                                      start_ticks=self.src.start_ticks)
                st.groups = holder_groups(st.procs, st.leases)
                known.add("procs")
                self._pid_gpu = {p.pid: p.gpu for p in st.procs}
            except Exception:  # noqa: BLE001
                log.exception("guard: process rows unreadable")
        if "slice" in got and "ledger" in known:
            try:
                rows, slice_oom = read_units(got["slice"], st.leases, unit_of=self.src.unit_of,
                                             read=self.src.read,
                                             targets=targets)
                for r in rows:
                    prev = self._unit_oom.get(r["unit"])
                    cur = r["oom_kill"]
                    delta = (cur - prev) if (cur is not None and prev is not None
                                             and cur > prev) else 0
                    if cur is not None:
                        self._unit_oom[r["unit"]] = cur
                    st.units.append(inv.UnitRam(unit=r["unit"], resident_gib=r["resident_gib"],
                                                booked_gib=r["booked_gib"], oom_kill_delta=delta))
                if slice_oom is not None:
                    if self._slice_oom is not None and slice_oom > self._slice_oom:
                        st.slice_oom_kill_delta = slice_oom - self._slice_oom
                    self._slice_oom = slice_oom
                known.add("units")
            except Exception:  # noqa: BLE001
                log.exception("guard: runtime slice unreadable")
        if "owner" in got:
            o = got["owner"]
            pid, started, restarts, reach = o["pid"], o["started"], o["restarts"], o["reach"]
            if o["registry"] is not None:
                self._registry = (now, o["registry"])
            # the truth pass's completion time (RP1-05): the freshest of the
            # status body's pass_at (its snapshot may itself be ≤ 30 s old, so
            # its limit carries 30 s more) and gpu-truth.json (read directly)
            cadence = max(0.0, o["cadence"])
            cands = [(o["pass_at"], max(self.tol.g6_max_age_s, 30.0 + 3.0 * cadence), "status pass_at"),
                     (o["file_at"], max(self.tol.g6_max_age_s, 3.0 * cadence), "gpu-truth.json")]
            cands = [c for c in cands if c[0] is not None]
            # the freshest wins; on a tie the file (its limit is the tighter one)
            snap, limit, truth_src = (max(cands, key=lambda c: (c[0], c[2] == "gpu-truth.json"))
                                      if cands else (None, 30.0, None))
            if started != self._owner_start:
                self._owner_start, self._first_snap = started, None
            if started is not None and snap is not None and snap >= started \
                    and self._first_snap is None:
                self._first_snap = snap
            got_snapshot = reach == "ok" and snap is not None and (started is None
                                                                  or snap >= started)
            if restarts is not None and (got_snapshot or self._restarts_ok is None):
                self._restarts_ok = restarts
            since_ok = 0 if restarts is None or self._restarts_ok is None \
                else max(0, restarts - self._restarts_ok)
            # also: restarts within the startup bound, snapshots or not — a
            # crash loop whose processes answer between crashes (RP1-22)
            if restarts is not None:
                bound = self.tol.g6_startup_bound_s
                self._restart_hist = [(a_, n) for a_, n in self._restart_hist if now - a_ <= bound]
                self._restart_hist.append((now, restarts))
                since_ok = max(since_ok, restarts - self._restart_hist[0][1])
            st.owner = inv.Owner(snapshot_at=snap, started_at=started,
                                 # a systemctl timeout while the owner answers is not "down"
                                 running=pid > 0 or reach == "ok",
                                 first_snapshot_at=self._first_snap, reach=reach,
                                 restarts_since_snapshot=since_ok,
                                 truth_limit_s=limit, status_at=o["status_at"])
            extra["owner_age_s"] = None if snap is None else round(now - snap, 1)
            extra["truth_source"] = truth_src
            known.add("owner")
        hold_prefixes: list[str] = []
        registry, _ = self._known_registry(now)
        if "queues" in got:
            ups, prompts, qstate, registry, complete = got["queues"]
            extra["upstreams"] = ups
            st.prompts = prompts
            # coverage counts against the OWNER's full registry (RP1-25): the
            # queues source is read only when that list is known; each runtime
            # is its own source (RP1-26) and a runtime that did not answer
            # holds its own open G7-family conditions, nobody else's
            if complete:
                known.add("queues")
            for name, state_ in qstate.items():
                if state_ == "unreadable":
                    hold_prefixes.append(f"{name}:")
                    # up (not refused) but silent: counted against validity (RP1-35)
                    known.add(f"queue-unread:{name}")
                else:
                    known.add(f"queue:{name}")
            if self.src.make.last_ok:
                known.add("stores")
            # running prompts of this and the previous sample, per runtime
            # (which prompt ran when a runtime's OOM line arrives)
            now_running: dict[str, list] = {}
            for p in prompts:
                if p.running:
                    now_running.setdefault(p.runtime, []).append(p)
            self._running = [self._running[-1] if self._running else {}, now_running]
        extra["hold_prefixes"] = hold_prefixes
        extra["registry"] = registry
        if "journal" in got:
            extra["logs"], extra["journal_cursor"] = got["journal"]
            known.add("journal")
        usable = {g: c.usable_gib for g, c in st.cards.items()}
        units = runtime_units
        mine = self.src.self_pids()
        extra["log_records"] = [rec for e in extra["logs"] for rec in inv.classify_log(
            e, self.tol, usable=usable, pid_gpu=self._pid_gpu, runtime_units=units,
            exclude_units={GUARD_UNIT}, exclude_pids=mine)]
        # OOM/suspect lines of the last minute, per card, for G0(b) ±10 s
        self._recent_oom = [(g, a) for g, a in self._recent_oom if now - a <= 60.0]
        self._recent_oom += [(r.gpu, r.at) for r in extra["log_records"]
                             if r.check in ("B-OOM", "B-SUSPECT")]
        for g, a in self._recent_oom:
            st.oom_at.setdefault(g, []).append(a)
        return st, extra

    def _expired_records(self, rows: list[inv.LeaseRow]) -> list[inv.Record]:
        """B-EXPIRE from expired lease rows whose holder still runs (RP1-04);
        each lease once (the A1 event, when it exists, has the same key)."""
        out = []
        for ln in rows:
            if ln.lease_id in self._expired_seen:
                continue
            alive = None
            if ln.holder_pid:
                try:
                    alive = bool(self.src.alive(int(ln.holder_pid), int(ln.holder_ticks or 0)))
                except TypeError:
                    alive = bool(self.src.alive(int(ln.holder_pid)))
            rec = inv.expired_record(ln, holder_alive=alive)
            self._expired_seen.append(ln.lease_id)
            if rec is not None:
                out.append(rec)
        self._expired_seen = self._expired_seen[-500:]
        return out

    def sample(self, now: Optional[float] = None) -> dict:
        t0 = time.perf_counter()
        now = self.clock() if now is None else now
        st, extra = self.gather(now)
        findings = inv.evaluate(st, self.tol)
        records = self.tracker.step(now, findings, st.known,
                                    hold_prefixes=extra.get("hold_prefixes") or ())
        # gpu_events → B-STOP / B-EXPIRE / B-REFUSE; expired rows → B-EXPIRE
        for row in extra["events"]:
            rec = inv.classify_event(row, self.tol)
            if rec is not None and not (rec.check == "B-EXPIRE"
                                        and rec.key[len("lease:"):] in self._expired_seen):
                if rec.check == "B-EXPIRE":
                    self._expired_seen.append(rec.key[len("lease:"):])
                records.append(rec)
        records += self._expired_records(extra["expired"])
        cards_rows = self._card_rows(st)
        mixed = read_mixed(self.src.home)
        # journal lines: okuro-started OOMs and oomd kills at once, the rest
        # once the ±10 s G0(b) window around them has been sampled
        pend, logs = [], []
        for rec in extra["log_records"]:
            if rec.detail.get("needs_g0b"):
                pend.append(rec)
            else:
                logs.append(self._grade_ui_oom(rec, st, extra.get("upstreams") or []))
        self._prev_leases = list(st.leases)
        self.store.write_sample(now, cards_rows, {
            "sources": st.known, "demand_sources": extra.get("demand_sources"),
            "owner_age_s": extra.get("owner_age_s"), "findings": len(findings),
            "cost_ms": round((time.perf_counter() - t0) * 1000, 1), "mixed": mixed,
            "spec": self.tol.spec_version, "instrument_sha": self.instrument_sha})
        if pend:
            self.store.pend_logs(pend)
        logs += self._grade_logs(now)
        late = self.instrument.late()
        if late != self._late:
            log.warning("guard: imported after start, not in instrument %s: %s",
                        self.instrument_sha, ", ".join(late))
            self._late = late
        written = self._write(records, logs, mixed=mixed, now=now)
        self.store.put("tracker", json.dumps(self.tracker.dump(), default=str))
        self.store.put("unit_oom", json.dumps(self._unit_oom))
        self.store.put("incidents", json.dumps(self._incidents))
        self.store.put("expired_seen", json.dumps(self._expired_seen))
        self.store.put("instrument_sha", self.instrument_sha)
        self.store.put("instrument_modules", json.dumps(sorted(self.instrument.hashes)))
        self.store.put("instrument_late", json.dumps(self._late))
        if self._slice_oom is not None:
            self.store.put("slice_oom", self._slice_oom)
        if "event_id" in extra:
            self.store.put("event_id", extra["event_id"])
        if "expired_scan_at" in extra:
            self.store.put("expired_since", extra["expired_scan_at"] - 2 * self.tol.interval_s)
        if extra.get("journal_cursor"):
            self.store.put("journal_cursor", extra["journal_cursor"])
        if "journal" in st.known:
            self.store.put("journal_since", now)
        sd_notify("WATCHDOG=1")
        return {"at": now, "sources": sorted(st.known), "cards": cards_rows,
                "findings": [asdict(f) for f in findings],
                "records": written, "open": self.tracker.dump(), "mixed": mixed,
                "leases": len(st.leases), "procs": len(st.procs), "units": len(st.units),
                "prompts": len(st.prompts), "owner_age_s": extra.get("owner_age_s"),
                "guard_sha": self.guard_sha, "toml_sha": self.toml_sha[:12],
                "instrument_sha": self.instrument_sha, "spec": self.tol.spec_version,
                "cost_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def _write(self, records: list[inv.Record], logs: list[inv.Record], *,
               mixed: Optional[int], now: float) -> list[dict]:
        """Persist this sample's records; log lines collapse into incidents
        (RP1-06): one row per (check, unit, pid, card) until it has been
        quiet for ``[logs] incident_gap_s``, the line count in its detail."""
        stamps = dict(mixed=mixed, guard_sha=self.guard_sha, toml_sha=self.toml_sha,
                      spec=self.tol.spec_version, instrument_sha=self.instrument_sha)
        out = []
        for r in records:
            if r.kind == "cleared":
                self.store.clear_record(r)
                continue
            rid = self.store.insert_record(r, **stamps)
            out.append(r.as_dict() | {"id": rid})
        gap = self.tol.incident_gap_s
        self._incidents = {k: v for k, v in self._incidents.items()
                           if now - v["last"] <= 10 * gap}
        for r in sorted(logs, key=lambda x: x.at):
            ikey = "|".join(str(x) for x in (r.check, r.detail.get("target") or r.detail.get("unit"),
                                             r.detail.get("pid"), r.gpu))
            inc = self._incidents.get(ikey)
            if r.detail.get("kill"):
                inc = None                   # every kill is its own record (RP1-29)
            if inc is not None and r.at - inc["last"] <= gap:
                inc["lines"] += 1
                inc["last"] = max(inc["last"], r.at)
                self.store.bump_incident(inc["id"], at=r.at, lines=inc["lines"],
                                         severity=r.severity)
                continue
            r.first_at = r.at
            r.detail.update(lines=1, incident=ikey)
            rid = self.store.insert_record(r, **stamps)
            self._incidents[ikey] = {"id": rid, "last": r.at, "lines": 1}
            out.append(r.as_dict() | {"id": rid})
        return out

    def _grade_ui_oom(self, rec: inv.Record, st: inv.State, upstreams: list[dict]) -> inv.Record:
        """An okuro ComfyUI unit's OOM: was a UI prompt running, and did okuro
        book another tenant on that card (this or the previous sample)?"""
        rt = next((u for u in upstreams if u.get("target") and u["target"] == rec.detail.get("unit")),
                  None)
        if rt is None or rec.check != "B-OOM":
            return rec
        ui = any(p.ui for run in self._running for p in run.get(rt["name"], []))
        gpu = rec.gpu if rec.gpu is not None else rt.get("gpu")
        own = f"runtime:{rt['name']}"
        tenants = {f"{ln.lease_id}:{ln.model_id}" for ln in st.leases + self._prev_leases
                   if gpu is not None and int(ln.gpu) == int(gpu) and ln.model_id != own}
        return inv.grade_ui_oom(rec, ui_prompt=ui, tenants=tenants)

    def _card_rows(self, st: inv.State) -> list[dict]:
        out = []
        for g, c in sorted(st.cards.items()):
            t = inv.card_terms(st, c, self.tol)
            out.append({"gpu": g, "usable": round(c.usable_gib, 3), "used": round(c.used_gib, 3),
                        "booked": round(t["booked"], 3), "unavailable": round(t["unavailable"], 3),
                        "desktop": round(t["desktop"], 3), "foreign": round(t["foreign"], 3),
                        "unbooked": round(t["unbooked"], 3), "unknown_rows": t["unknown_rows"],
                        "g0b_raw": int(inv.g0b_raw(st, c, t, self.tol)),
                        "g0b_ledger": int(inv.g0b_ledger(c, t, self.tol)), "util_pct": c.util_pct,
                        "okuro": round(t["okuro"], 3)})
        return out

    def _grade_logs(self, now: float) -> list[inv.Record]:
        """Non-okuro OOMs and suspects: a breach iff G0(b) held on that card
        within ±10 s (v3 §4.2 b, f), else a KPI — decided once the window
        after the line has been sampled."""
        w = self.tol.oom_window_s
        due = self.store.due_logs(now - w)
        out = []
        for key, rec in due:
            if self.store.g0b_near(rec.gpu, rec.at, w):
                rec.severity = inv.BREACH
                rec.detail["g0b_near"] = True
            out.append(rec)
        self.store.drop_logs([k for k, _ in due])
        return out

    def loop(self, *, stop: Optional[Callable[[], bool]] = None,
             sleep: Callable[[float], None] = time.sleep) -> None:
        n = 0
        sd_notify("READY=1")
        while not (stop and stop()):
            t = self.clock()
            try:
                out = self.sample(t)
                for r in out["records"]:
                    if r["severity"] == inv.BREACH:
                        # ids and numbers only — never the record's detail: a
                        # quoted OOM line here came back as a new OOM (RP1-02)
                        log.warning("breach record %s: %s gpu=%s value=%s limit=%s",
                                    r.get("id"), r["check"], r["gpu"], r["value"], r["limit"])
            except Exception:  # noqa: BLE001 — one bad sample never stops the instrument
                log.exception("guard sample failed")
            n += 1
            if n % 360 == 0:
                self.store.prune(t)
            sleep(max(0.5, self.tol.interval_s - (self.clock() - t)))


# ---- replays -----------------------------------------------------------------------------------

#: an expired runtime lease followed by a new lease of the same model this soon
#: proves its holder was alive at expiry (it re-acquired) — replay B-EXPIRE
REACQUIRE_S = 60.0


def _same_holder(a: inv.LeaseRow, b: inv.LeaseRow) -> Optional[bool]:
    """Same holder process (pid, and start ticks when both are known), or None
    when either holder is not on record (RP1-36)."""
    if not (a.holder_pid and b.holder_pid):
        return None
    if a.holder_pid != b.holder_pid:
        return False
    if a.holder_ticks and b.holder_ticks and a.holder_ticks != b.holder_ticks:
        return False                    # the pid was reused by a new process
    return True


def replay_expired(rows: list[inv.LeaseRow], t0: float, t1: float) -> list[inv.Record]:
    """B-EXPIRE in a replay (RP1-04): the holder's liveness at a past instant
    is not on record, but its re-acquire is — an ``expired`` lease ended in
    [t0, t1] and the same model got a new lease within REACQUIRE_S (measured
    2026-11-16: c9cca039 expired 18:43:52.244, 82aa57d9 created 18:43:52.262).
    A runtime the owner restarted re-acquires just as fast, so the re-acquirer
    must be the SAME holder process; when either holder is no longer on record
    the result is an inferred KPI, never a breach (RP1-36)."""
    out = []
    for ln in rows:
        if ln.state != "expired" or not (t0 <= float(ln.ended_at or 0) <= t1):
            continue
        nxt = sorted((x for x in rows if x.model_id == ln.model_id and x.lease_id != ln.lease_id
                      and float(ln.ended_at) - 1.0 < float(x.created_at)
                      <= float(ln.ended_at) + REACQUIRE_S), key=lambda x: x.created_at)
        if not nxt:
            continue
        same = _same_holder(ln, nxt[0])
        if same is False:
            continue                    # a NEW process re-acquired: the old holder died
        rec = inv.expired_record(ln, holder_alive=True)
        rec.detail.update(source="replay: re-acquired by the same model",
                          reacquired_by=nxt[0].lease_id,
                          after_s=round(float(nxt[0].created_at) - float(ln.ended_at), 3))
        if same is None:
            # the holder rows are pruned 1 h after a group ends: without both
            # pids a restarted runtime looks the same — inferred, a KPI (RP1-36)
            rec.severity = inv.KPI
            rec.detail["inferred"] = True
        out.append(rec)
    return out


def replay_at(ts: float, *, ledger: Ledger, usable: dict[int, float],
              reserves: Optional[dict] = None, window_s: float = 120.0,
              tol: Optional[inv.Tolerances] = None) -> dict:
    """The ledger swept over [ts − window, ts + window] at the sample
    interval, with the same persistence as live, after a warm-up of the
    longest persistence (``g1_persist_s``) before the window so a condition
    already running is not cut to a correction (RP1-14); a record whose
    condition was already open at the warm-up start is marked ``clipped``.

    - G1 and G8 past-TTL from lease rows (created_at, ended_at or
      heartbeat_at + ttl_s), each booking walked BACK from the row's final
      value through its grown/shrunk steps (±0.5 GiB per lease);
    - B-EXPIRE from expired rows re-acquired by the same model
      (:func:`replay_expired`), and from ``expired`` events once A1 writes them;
    - B-REFUSE from ``refused`` events;
    - B-STOP is inert until A1/D1b write ``stopped`` events (main has none).
    ``usable`` per card is hardware (NVML v2 now, or given). Assert "G1
    fires", not exact sums (critic A W0-4)."""
    tol = tol or load_config()[1]
    reserves = reserves or {}
    start = ts - window_s - tol.g1_persist_s
    con = ledger.connect()
    try:
        con.execute("BEGIN")
        rows = ledger.leases_around(con, start, ts + window_s)
        # walk-back needs every step AFTER the window too (a lease's row holds
        # its final booking, whenever that was reached)
        events = ledger.events_between(con, start, float("inf"), ("grown", "shrunk", "settled"))
        evs = ledger.events_between(con, ts - window_s, ts + window_s,
                                    ("expired", "stopped", "refused"))
        con.execute("COMMIT")
    finally:
        con.close()
    tracker = inv.Tracker(gap_s=3 * tol.interval_s)
    records: list[inv.Record] = []
    timeline = []
    t = start
    while t <= ts + window_s + 1e-6:
        leases = inv.ledger_at(rows, t, events)
        st = inv.State(at=t, leases=leases, known={"cards", "procs", "ledger"},
                       cards={g: inv.Card(gpu=g, usable_gib=u, used_gib=0.0,
                                          reserve_gib=float(reserves.get(g, 0.0)))
                              for g, u in usable.items()})
        findings = [f for f in inv.g1(st, tol) + inv.g8(st, tol) if f.check in ("G1", "G8-ttl")]
        records += tracker.step(t, findings, st.known)
        if t >= ts - window_s - 1e-6:
            timeline.append({"at": t, "booked": {g: round(sum(ln.vram_gb for ln in leases
                                                              if ln.gpu == g), 3)
                                                 for g in usable}})
        t += tol.interval_s
    for r in records:
        if r.first_at is not None and r.first_at <= start + 1e-6:
            r.detail["clipped"] = True          # it may have begun before the replay looked
    seen = set()
    for row in evs:
        rec = inv.classify_event(row, tol)
        if rec is not None:
            seen.add(rec.key)
            records.append(rec)
    records += [r for r in replay_expired(rows, ts - window_s, ts + window_s) if r.key not in seen]
    at_ts = inv.ledger_at(rows, ts, events)
    return {"ts": ts, "window_s": window_s, "warmup_s": tol.g1_persist_s, "usable": usable,
            "accuracy_gib_per_lease": inv.REPLAY_ACCURACY_GIB,
            "leases_at_ts": [asdict(ln) for ln in at_ts],
            "booked_at_ts": {g: round(sum(ln.vram_gb for ln in at_ts if ln.gpu == g), 3)
                             for g in usable},
            "records": [r.as_dict() for r in records if r.kind != "cleared"],
            "timeline": timeline}


def replay_journal(ts: float, *, journal: Optional[Journal] = None, window_s: float = 30.0,
                   tol: Optional[inv.Tolerances] = None, usable: Optional[dict] = None,
                   runtime_units: Iterable[str] = ()) -> dict:
    """The log checks over the journal around ``ts`` (G5 / B-OOM sensitivity:
    the 2026-11-16 03:43:02 systemd-oomd kill of okuro's own ComfyUI unit must fire)."""
    tol = tol or load_config()[1]
    journal = journal or Journal()
    entries, _ = journal.read(cursor=None, since=ts - window_s, until=ts + window_s)
    out: list[inv.Record] = []
    for e in entries:
        out += inv.classify_log(e, tol, usable=usable or {}, pid_gpu={},
                                runtime_units=runtime_units)
    return {"ts": ts, "window_s": window_s, "entries": len(entries),
            "records": [r.as_dict() for r in out]}


# ---- report ------------------------------------------------------------------------------------

def _pct(values: list[float], q: float, ndigits: int = 1) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(q * (len(v) - 1) + 0.999999))], ndigits)


def report(store: Store, *, since: Optional[float] = None, until: Optional[float] = None,
           data: Optional[dict] = None) -> dict:
    """Counts per check × severity over a window, and whether the window is a
    VALID run. A check whose source was missing cannot breach, so "zero
    breaches" means something only where every source was read (RP1-01).

    A wall-clock hour of the window is valid when ALL of ``[validity]`` hold:
    samples ≥ ``min_sample_fraction`` of those expected at ``interval_s``;
    no gap between samples > ``max_gap_s`` (the Tracker's gap: a longer one
    restarts every condition); each REQUIRED source read in ≥
    ``min_source_fraction`` of its samples; both GPUs util ≥ ``util_min_pct``
    in ≥ ``util_hour_fraction`` of them and ≥ ``demand_min`` demand sources in
    ≥ ``demand_hour_fraction`` (v3 §4.2 d). An hour with no sample is an
    invalid hour, never an absent one. The run is valid with ≥
    ``min_valid_hours`` valid hours, ONE spec version and ONE instrument."""
    data = data if data is not None else load_config()[0]
    v = {"min_sample_fraction": 0.90, "max_gap_s": 30.0, "min_source_fraction": 0.95,
         "min_runtime_queue_fraction": 0.80,
         "util_min_pct": 10, "util_hour_fraction": 0.70, "demand_min": 3,
         "demand_hour_fraction": 0.50, "min_valid_hours": 20} | dict(data.get("validity") or {})
    interval = float((data.get("sample") or {}).get("interval_s", 10.0))
    until = until or time.time()
    since = since if since is not None else until - 86400.0
    rows = store.query("SELECT check_id, severity, kind, COUNT(*) n, SUM(COALESCE(mixed,0)) m "
                       "FROM records WHERE at >= ? AND at <= ? GROUP BY check_id, severity, kind "
                       "ORDER BY check_id", (since, until))
    counts = [{"check": r["check_id"], "severity": r["severity"], "kind": r["kind"],
               "n": r["n"], "mixed": r["m"]} for r in rows]
    breaches = sum(c["n"] for c in counts if c["severity"] == inv.BREACH)
    unmixed = sum(c["n"] - (c["mixed"] or 0) for c in counts if c["severity"] == inv.BREACH)
    glob = store.query("SELECT at, sources, demand_sources, cost_ms FROM sample_globals "
                       "WHERE at >= ? AND at <= ? ORDER BY at", (since, until))
    util_low = {r["at"] for r in store.query(
        "SELECT DISTINCT at FROM samples WHERE at >= ? AND at <= ? AND "
        "COALESCE(util_pct, 0) < ?", (since, until, v["util_min_pct"]))}
    card_rows = {r["at"]: r["n"] for r in store.query(
        "SELECT at, COUNT(*) n FROM samples WHERE at >= ? AND at <= ? GROUP BY at",
        (since, until))}
    times = [float(g["at"]) for g in glob]
    srcs = [set(filter(None, str(g["sources"]).split(","))) for g in glob]
    # per-check coverage: the share of samples that could evaluate it
    coverage = {c: round(sum(1 for x in srcs if need <= x) / len(srcs), 4) if srcs else 0.0
                for c, need in sorted(inv.CHECK_SOURCES.items())}
    # per-runtime queue coverage (RP1-26): one slow runtime holds only its own
    # G7 conditions; an UP one that stays silent invalidates the hour (RP1-35)
    runtimes = sorted({x[len("queue:"):] for xs in srcs for x in xs if x.startswith("queue:")})
    queue_coverage = {r: round(sum(1 for x in srcs if f"queue:{r}" in x) / len(srcs), 4)
                      for r in runtimes}
    gaps = [(a, b) for a, b in zip([since] + times, times + [until]) if b - a > v["max_gap_s"]]
    hours_out, valid = [], 0
    h = int(since // 3600)
    while h * 3600 < until:
        lo, hi = max(since, h * 3600.0), min(until, (h + 1) * 3600.0)
        idx = [i for i, t in enumerate(times) if lo <= t < hi]
        span = hi - lo
        expected = span / interval
        n = len(idx)
        why = []
        if span < 60:
            h += 1
            continue                                 # a sliver at the window's edge
        if n < v["min_sample_fraction"] * expected:
            why.append(f"samples {n}/{expected:.0f}")
        worst = max([min(b, hi) - max(a, lo) for a, b in gaps if a < hi and b > lo] or [0.0])
        if worst > v["max_gap_s"]:
            why.append(f"gap {worst:.0f} s")
        for src in sorted(inv.REQUIRED_SOURCES):
            got = sum(1 for i in idx if src in srcs[i])
            if n and got < v["min_source_fraction"] * n:
                why.append(f"{src} {got}/{n}")
        # a runtime that is UP but did not answer its /queue holds its G7
        # conditions: below the floor the hour cannot vouch for it (RP1-35)
        for rt in sorted({x[len("queue-unread:"):] for i in idx for x in srcs[i]
                          if x.startswith("queue-unread:")}):
            ok_ = sum(1 for i in idx if f"queue:{rt}" in srcs[i])
            bad = sum(1 for i in idx if f"queue-unread:{rt}" in srcs[i])
            if ok_ + bad and ok_ < v["min_runtime_queue_fraction"] * (ok_ + bad):
                why.append(f"queue {rt} {ok_}/{ok_ + bad}")
        util_ok = sum(1 for i in idx if card_rows.get(glob[i]["at"]) and glob[i]["at"] not in util_low)
        busy = sum(1 for i in idx if (glob[i]["demand_sources"] or 0) >= v["demand_min"])
        if n and util_ok < v["util_hour_fraction"] * n:
            why.append(f"util {util_ok}/{n}")
        if n and busy < v["demand_hour_fraction"] * n:
            why.append(f"demand {busy}/{n}")
        ok = n > 0 and not why
        valid += ok
        hours_out.append({"hour": h, "samples": n, "valid": ok, "why": why})
        h += 1
    # identity from EVERY sample as well as every record (RP1-32): a change
    # with no later record still shows
    specs = sorted({r[0] for r in store.query(
        "SELECT DISTINCT spec FROM records WHERE at >= ? AND at <= ? UNION "
        "SELECT DISTINCT spec FROM sample_globals WHERE at >= ? AND at <= ? AND spec IS NOT NULL",
        (since, until, since, until))})
    instruments = sorted({r[0] for r in store.query(
        "SELECT DISTINCT instrument_sha FROM records WHERE at >= ? AND at <= ? UNION "
        "SELECT DISTINCT instrument_sha FROM sample_globals WHERE at >= ? AND at <= ? "
        "AND instrument_sha IS NOT NULL", (since, until, since, until))})
    # G0a's idle offset per card (RP1-31): bytes no process row shows while
    # nothing okuro holds or books the card — the p99 to set
    # [g0.idle_offset_gib] from after the baseline
    idle: dict[int, list[float]] = {}
    for r in store.query("SELECT gpu, unbooked FROM samples WHERE at >= ? AND at <= ? AND "
                         "COALESCE(booked, 0) = 0 AND COALESCE(okuro_gib, 0) = 0 AND "
                         "unbooked IS NOT NULL", (since, until)):
        idle.setdefault(int(r["gpu"]), []).append(float(r["unbooked"]))
    costs = [float(g["cost_ms"]) for g in glob if g["cost_ms"] is not None]
    one_spec, one_instrument = len(specs) <= 1, len(instruments) <= 1
    return {"since": since, "until": until, "samples": len(times),
            "first_sample": times[0] if times else None, "last_sample": times[-1] if times else None,
            "breaches": breaches, "breaches_unmixed": unmixed, "counts": counts,
            "coverage": coverage, "queue_coverage": queue_coverage,
            "g0_idle_unbooked_p99": {g: _pct(v, 0.99, 3) for g, v in sorted(idle.items())},
            "instrument_late_imports": json.loads(store.get("instrument_late", "[]") or "[]"),
            "hours": len(hours_out), "valid_hours": valid,
            "invalid_hours": [x for x in hours_out if not x["valid"]],
            "run_valid": valid >= v["min_valid_hours"] and one_spec and one_instrument,
            "validity": v, "cost_ms_p50": _pct(costs, 0.50), "cost_ms_p99": _pct(costs, 0.99),
            "cost_ms_max": max(costs) if costs else None,
            "guard_sha": store.get("guard_sha"), "toml_sha": store.get("toml_sha"),
            "spec_version": store.get("spec_version"),
            "instrument_sha": store.get("instrument_sha"),
            # a soak grades against ONE frozen spec and ONE instrument
            "specs_in_window": specs, "one_spec": one_spec,
            "instruments_in_window": instruments, "one_instrument": one_instrument}


# ---- the unit -----------------------------------------------------------------------------------

def unit_text(python: str = sys.executable, *, workdir: Optional[str] = None) -> str:
    """The okuro-gpu-guard user unit (OD1: its own service). Restart=always;
    exit 78 (an edition without GPU management) is final; a hung sample loop
    is killed by the watchdog. Low CPU weight: it samples every 10 s and must
    never compete with the GPU owner."""
    from okuro.inference.gpu_cutover import EXIT_NO_GPU_MANAGEMENT

    if workdir is None and "/.venv/" in python:
        workdir = python.split("/.venv/", 1)[0]
    path_env = f"{Path.home()}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    return (
        "[Unit]\n"
        "Description=okuro GPU invariant guard — ledger vs card, every 10 s (slotline P1)\n"
        "After=okuro-gpu.service\n\n"
        "[Service]\n"
        # READY=1 after start, WATCHDOG=1 after every sample (gpu_guard.sd_notify):
        # a sample loop that hangs > 60 s is restarted, not left "active"
        "Type=notify\n"
        "NotifyAccess=main\n"
        "WatchdogSec=60\n"
        f"ExecStart={python} -m okuro gpu guard --loop\n"
        + (f"WorkingDirectory={workdir}\n" if workdir else "")
        + f'Environment="PATH={path_env}"\n'
        "Restart=always\n"
        "RestartSec=5\n"
        f"RestartPreventExitStatus={EXIT_NO_GPU_MANAGEMENT}\n"
        "Nice=5\n"
        "CPUWeight=20\n"
        "MemoryMax=1G\n\n"
        "[Install]\n"
        "WantedBy=default.target\n")


def unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / GUARD_UNIT


def install_unit(*, run: Optional[Callable[[list[str]], tuple[int, str]]] = None,
                 path: Optional[Path] = None, text: Optional[str] = None) -> dict:
    """Write the unit and reload systemd. NEVER enables or starts it.
    Idempotent (unchanged file → nothing written, no reload)."""
    path = path or unit_path()
    text = text or unit_text()
    if path.exists() and path.read_text() == text:
        return {"written": False, "path": str(path), "reason": "unchanged"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if run is None:
        def run(argv):
            p = subprocess.run(argv, capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr
    rc, _out = run(["systemctl", "--user", "daemon-reload"])
    return {"written": True, "path": str(path), "daemon_reload_rc": rc}


__all__ = ["GUARD_UNIT", "Guard", "Journal", "Ledger", "MakeJobs", "Sources", "Store",
           "code_sha", "comfy_upstreams", "make_stores", "guard_db_path", "holder_groups", "install_unit",
           "known_mb", "ledger_path", "load_config", "open_ro", "owner_process",
           "owner_status", "read_cards", "read_mixed", "read_procs", "read_prompts",
           "read_units", "replay_at", "replay_expired", "replay_journal", "report", "slice_dir", "toml_path",
           "unit_path", "unit_text"]
