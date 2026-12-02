# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Learned VRAM peaks (K4). The GPU owner records the highest VRAM
#          every lease's holder was measured at — per model id (a runtime
#          "runtime:<name>", a serving bundle, any leased tool) and per lease,
#          so one lease is one sample. A booking at start is then
#          max(configured, learned p95 + headroom), capped by the GPU: a
#          hand-typed vram_gb is the starting point, not the truth.
# index:
#   class PeakBook        (observe / learned / rows / forget — table vram_peaks in the
#                          broker's db, created on first use like the broker's side tables)
#   def learned_booking   (configured floor, learned p95 + headroom, GPU cap on both → (gb, basis))
#   def size_whole_request (P5 N3: a whole-GPU request with a learned peak books the peak)
#   host RAM (class D)    ram_book (PeakBook over ram_peaks) / ram_need (learned p95 + margin,
#                         else a conservative default per kind) / cgroup_dir / cgroup_memory_gb /
#                         RAM_BASIS "resident" = anon + shmem, never file cache (older-basis
#                         samples kept, not counted) / cgroup_resident_gb / proc_peak_rss_gb
#                         (VmHWM) / proc_resident_peak_gb (VmHWM - RssFile unless the engine
#                         computes on the CPU from its mapped file) / proc_age_s /
#                         class JobRamWatch (per-job resident peak, sampled every second)
# AGENT_HEADER_END -->
"""Learned VRAM peaks.

Why: ComfyUI's ``vram_gb`` was typed by hand three times in one day (12 → 26
→ 46 GB) while its real peak depends on the backend a client picks (Qwen
45.8–46.4 GB, SD 3.5 29.2 GB, measured 2026-10-02). A booking below the real
peak lets an idle model stay beside it and the render falls back to offload.

One sample per lease (its highest measurement) keeps a long-lived lease from
weighing more than a short one; the learned value is the p95 of the latest
``SAMPLES`` leases (with few samples that is their maximum). A constrained
peak (a render that already fell back to offload) is lower than the true one:
the next unconstrained run raises it — the value only ever reflects what was
seen, and ``okuro gpu peaks --forget`` drops a model's history.
"""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from okuro.inference.ledger_con import ClosingConnection

log = logging.getLogger("okuro.inference.gpu_peaks")

#: Leases per model the learned value looks back on.
SAMPLES = 50
#: Below this a measurement is "nothing loaded" — never a peak.
MIN_PEAK_GB = 0.5
#: A new high must beat the stored one by this much to be written.
_EPS_GB = 0.1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS {table} (
    model_id TEXT NOT NULL,
    lease_id TEXT NOT NULL,
    gpu      INTEGER NOT NULL DEFAULT 0,
    peak_gb  REAL NOT NULL,
    first_at REAL NOT NULL,
    last_at  REAL NOT NULL,
    PRIMARY KEY (model_id, lease_id)
);
CREATE INDEX IF NOT EXISTS idx_{table}_model ON {table}(model_id, last_at);
"""
VRAM_TABLE = "vram_peaks"
#: Host-RAM peaks (class D): the same book, one sample per lease / per job run.
RAM_TABLE = "ram_peaks"


def _p95(values: list[float]) -> float:
    vals = sorted(values)
    return vals[max(0, math.ceil(0.95 * len(vals)) - 1)]


class PeakBook:
    def __init__(self, db_path=None, *, clock: Optional[Callable[[], float]] = None,
                 table: str = VRAM_TABLE):
        if table not in (VRAM_TABLE, RAM_TABLE):
            raise ValueError(f"unknown peak table {table!r}")
        self.table = table
        if db_path is None:
            from okuro.inference.broker import _default_db_path

            db_path = _default_db_path()
        self.db_path = Path(db_path)
        self._clock = clock or time.time
        self._seen: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA.format(table=self.table))
            if self.table == RAM_TABLE:
                cols = {r["name"] for r in con.execute(f"PRAGMA table_info({self.table})")}
                if "in_budget" not in cols:
                    # samples written before this column existed were measured
                    # OUTSIDE the runtime budget (no slice yet): NULL = not counted
                    con.execute(f"ALTER TABLE {self.table} ADD COLUMN in_budget INTEGER")
                if "basis" not in cols:
                    # samples written before this column existed counted the
                    # reclaimable file cache (memory.current / VmHWM): NULL = not counted
                    con.execute(f"ALTER TABLE {self.table} ADD COLUMN basis TEXT")

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        return con

    def observe(self, model_id: str, lease_id: str, gpu: int, gb: float, *,
                in_budget: Optional[bool] = None) -> bool:
        """Record a measurement of ``model_id`` under ``lease_id``; written
        only when it is that lease's new high. True when written.

        ``in_budget`` (host-RAM book only): whether the measured process ran
        INSIDE the GPU runtimes' RAM budget (``okuro-runtimes.slice``) — a
        process outside it sizes its caches against the whole machine, so its
        peak says nothing about what it takes inside the budget. None = not
        known (stored as not in budget)."""
        gb = float(gb or 0.0)
        if gb < MIN_PEAK_GB or not model_id or not lease_id:
            return False
        key = (str(model_id), str(lease_id))
        with self._lock:
            if gb <= self._seen.get(key, 0.0) + _EPS_GB:
                return False
            self._seen[key] = gb
        now = self._clock()
        with self._connect() as con:
            if self.table == RAM_TABLE:
                flag = None if in_budget is None else int(bool(in_budget))
                # a sample of the current basis replaces one of an older basis
                # under the same key (never max'ed with a cache-inflated value)
                con.execute(
                    f"INSERT INTO {self.table} (model_id, lease_id, gpu, peak_gb, first_at, "
                    "last_at, in_budget, basis) VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(model_id, lease_id) DO UPDATE SET "
                    "peak_gb=CASE WHEN basis IS excluded.basis "
                    "THEN MAX(peak_gb, excluded.peak_gb) ELSE excluded.peak_gb END, "
                    "last_at=excluded.last_at, in_budget=COALESCE(excluded.in_budget, in_budget), "
                    "basis=excluded.basis",
                    (key[0], key[1], int(gpu), round(gb, 3), now, now, flag, RAM_BASIS))
            else:
                con.execute(
                    f"INSERT INTO {self.table} (model_id, lease_id, gpu, peak_gb, first_at, last_at) "
                    "VALUES (?,?,?,?,?,?) ON CONFLICT(model_id, lease_id) DO UPDATE SET "
                    "peak_gb=MAX(peak_gb, excluded.peak_gb), last_at=excluded.last_at",
                    (key[0], key[1], int(gpu), round(gb, 3), now, now))
        return True

    def learned(self, model_id: str, *, in_budget: bool = False) -> Optional[dict]:
        """``{n, peak_gb, p95_gb, last_at}`` over the latest leases, or None.

        ``in_budget=True`` (host-RAM book): only samples measured inside the
        runtime RAM budget AND on the resident basis (:data:`RAM_BASIS`) count;
        the others are kept (``okuro gpu peaks`` still lists them) but never
        size an admission."""
        counted = in_budget and self.table == RAM_TABLE
        where = "model_id=?" + (" AND in_budget=1 AND basis=?" if counted else "")
        args = (model_id, RAM_BASIS, SAMPLES) if counted else (model_id, SAMPLES)
        with self._connect() as con:
            rows = con.execute(f"SELECT peak_gb, last_at FROM {self.table} WHERE {where} "
                               "ORDER BY last_at DESC LIMIT ?", args).fetchall()
        if not rows:
            return None
        peaks = [float(r["peak_gb"]) for r in rows]
        return {"n": len(peaks), "peak_gb": round(max(peaks), 2), "p95_gb": round(_p95(peaks), 2),
                "last_at": max(float(r["last_at"]) for r in rows)}

    def outside_budget(self, model_id: str) -> int:
        """Host-RAM samples of ``model_id`` that never size an admission —
        measured outside the runtime budget (before the slice existed, or by a
        process outside it) or on an older basis that counted the reclaimable
        file cache. Kept, never counted."""
        if self.table != RAM_TABLE:
            return 0
        with self._connect() as con:
            return int(con.execute(f"SELECT COUNT(*) FROM {self.table} WHERE model_id=? "
                                   "AND (COALESCE(in_budget, 0) != 1 OR basis IS NOT ?)",
                                   (model_id, RAM_BASIS)).fetchone()[0])

    def rows(self) -> list[dict]:
        """Every model with a learned value (``okuro gpu peaks``)."""
        with self._connect() as con:
            models = [r["model_id"] for r in con.execute(
                f"SELECT DISTINCT model_id FROM {self.table} ORDER BY model_id").fetchall()]
        return [dict(self.learned(m) or {}, model_id=m) for m in models]

    def forget(self, model_id: str) -> int:
        with self._connect() as con:
            n = con.execute(f"DELETE FROM {self.table} WHERE model_id=?", (model_id,)).rowcount
        with self._lock:
            for key in [k for k in self._seen if k[0] == model_id]:
                self._seen.pop(key, None)
        return n


def learned_booking(configured: float, learned: Optional[dict], *, headroom_gb: float,
                    cap_gb: Optional[float] = None) -> tuple[float, str]:
    """``(GB to book at start, basis)``: the configured value is the floor, a
    learned p95 + headroom above it wins, the GPU's bookable VRAM caps both
    (K7: a configured value above the cap is booked AT the cap — before, it
    was left for admission, which refused it permanently at first use;
    measured 2026-10-03, 46 GB vs 44 GB. The runtime manager warns about it
    when the config loads)."""
    base = float(configured or 0.0)
    if cap_gb is not None and cap_gb > 0 and base > float(cap_gb) + 1e-6:
        return round(float(cap_gb), 2), f"configured {base:g} GB capped at the GPU's {float(cap_gb):.1f} GB"
    if not learned:
        return base, "configured"
    want = round(float(learned["p95_gb"]) + float(headroom_gb), 2)
    if cap_gb is not None and cap_gb > 0:
        want = min(want, round(float(cap_gb), 2))
    if want > base + 1e-6:
        return want, "learned"
    return base, "configured"


def size_whole_request(book: Optional["PeakBook"], name: str, gpus: list[int], *,
                       capacity: dict[int, float], headroom_gb: float = 2.0
                       ) -> tuple[Optional[list[dict[int, float]]], str]:
    """Sized by default (P5, N3): a WHOLE-GPU request (GASO protocol, the
    lease API's ``gpus``) whose name has a profile books, per candidate GPU,
    its MEASURED peak there + margin (else its largest estimate —
    profiles.booking, R3) instead of the card; it then shares the card with
    whatever else fits. ``capacity`` = bookable GB per GPU (capacity −
    headroom). Returns ``(options, basis)``; ``options`` None = still whole
    GPU (nothing measured for this name, or it fits no candidate)."""
    from okuro.inference.lease_client import LeaseError, plan_booking, profile_sizes

    db = getattr(book, "db_path", None) if book is not None else None
    per, why = profile_sizes(name, list(gpus), db_path=db, capacity=capacity)
    if not per:
        return None, "whole GPU — no VRAM peak learned for this name yet"
    try:
        plan = plan_booking(name, list(gpus), per_gpu=per, per_gpu_basis=why, capacity=capacity)
    except LeaseError as exc:
        return None, f"whole GPU — {exc}"
    return [{int(g): float(plan.per_gpu[g])} for g in plan.gpus], plan.basis


# ---- host RAM (class D) -------------------------------------------------------
#: What a lease books in host RAM when its model has no learned peak yet —
#: deliberately high (an unknown model must not be admitted beside a known
#: big one on a guess). ``start``: a runtime's own process before any job;
#: ``job``: one job of a runtime (ComfyUI renders peaked at 83-84 GB with
#: --cache-ram, 2026-11-15: two unknown jobs never fit one 88 GB budget
#: together); ``engine``: an okuro engine process (llama-server maps its GGUF:
#: its resident size is about the weights).
RAM_DEFAULT_GB = {"start": 8.0, "job": 48.0, "engine": 16.0}
#: A learned RAM peak is booked with this margin: max(GB, fraction x peak).
RAM_MARGIN_GB = 1.0
RAM_MARGIN_FRACTION = 0.10
#: What a host-RAM sample measures: memory a process really holds — anonymous
#: + shared memory — never the file cache. Measured 2026-11-16: the runtime
#: slice held 46.6 GB anon beside 30.0 GB of file cache (model files read at
#: load, clean, the kernel's to drop), and an idle ComfyUI booked 41.85 GB
#: learned from memory.current while its process held 11.1 GB — the age judge
#: waited 6 min for "0 GB left" with 50 GB available. Samples of an older
#: basis (NULL) are kept and never counted.
RAM_BASIS = "resident"
#: A runtime's start footprint is sampled only while its process is this
#: young (and has run no job): a GPU-owner restart adopts WARM runtimes,
#: whose RAM is their cached models, not their start.
START_SAMPLE_WINDOW_S = 600.0
#: How often a job's RAM watch samples its runtime's resident memory.
JOB_SAMPLE_S = 1.0
_CGROUP_ROOT = Path("/sys/fs/cgroup")
GIB = 1024 ** 3


def ram_book(db_path=None) -> PeakBook:
    """The learned host-RAM peaks (``ram_peaks`` beside ``vram_peaks``)."""
    return PeakBook(db_path, table=RAM_TABLE)


def ram_need(book: Optional[PeakBook], model_id: str, kind: str) -> tuple[float, str]:
    """``(GB of host RAM to book, basis)`` for ``model_id``: the p95 + margin
    of its peaks MEASURED INSIDE the runtime RAM budget, else
    :data:`RAM_DEFAULT_GB` for ``kind`` (start | job | engine).

    Samples measured outside the budget never count — measured 2026-11-15:
    ComfyUI outside the slice sizes its ``--cache-ram`` against the whole
    machine (83-84 GB per render), inside the slice against its budget, so a
    pre-slice peak would serialize renders the budget can hold together.
    They are kept (never deleted) and named in the basis."""
    try:
        learned = (book.learned(model_id, in_budget=True)
                   if book is not None and model_id else None)
    except Exception:  # noqa: BLE001 — an unreadable store: the conservative default
        log.debug("learned RAM peak of %s unreadable", model_id, exc_info=True)
        learned = None
    if learned:
        p95 = float(learned["p95_gb"])
        return (round(p95 + max(RAM_MARGIN_GB, RAM_MARGIN_FRACTION * p95), 2),
                f"learned host RAM p95 {p95:.1f} GB over {learned['n']} run(s) in the budget")
    gb = float(RAM_DEFAULT_GB.get(kind, RAM_DEFAULT_GB["job"]))
    try:
        old = book.outside_budget(model_id) if book is not None and model_id else 0
    except Exception:  # noqa: BLE001
        old = 0
    if old:
        return gb, (f"no host-RAM peak measured inside the runtime budget yet ({old} earlier "
                    f"sample(s) outside it or with file cache not counted): "
                    f"default {gb:.0f} GB for a {kind}")
    return gb, f"no host-RAM peak learned yet: default {gb:.0f} GB for a {kind}"


def in_runtime_budget(path: Optional[Path]) -> bool:
    """Whether a cgroup directory lies inside the GPU runtimes' RAM budget
    (runtime_slice.SLICE in its path) — its memory.max lineage is the budget."""
    if path is None:
        return False
    from okuro.inference.runtime_slice import SLICE

    return SLICE in Path(path).parts


def cgroup_dir(pid: int) -> Optional[Path]:
    """The cgroup v2 directory a process runs in (its unit / container), or None."""
    try:
        for line in Path(f"/proc/{int(pid)}/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                path = _CGROUP_ROOT / line[3:].strip().lstrip("/")
                return path if (path / "memory.current").exists() else None
    except (OSError, ValueError):
        return None
    return None


def cgroup_memory_gb(path: Path) -> dict:
    """``{current, peak}`` GB of a cgroup (peak: since the cgroup began; None
    when unreadable)."""
    out: dict = {"current": None, "peak": None}
    for key in ("current", "peak"):
        try:
            out[key] = round(int((Path(path) / f"memory.{key}").read_text().split()[0]) / GIB, 3)
        except (OSError, ValueError, IndexError):
            pass
    return out


def proc_peak_rss_gb(pid: int) -> Optional[float]:
    """A process's peak resident size (``VmHWM``, GB) — one engine process is
    one lease, so its high-water mark is that lease's RAM peak."""
    try:
        for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) * 1024 / GIB, 3)
    except (OSError, ValueError, IndexError):
        return None
    return None


def cgroup_resident_gb(path: Path) -> Optional[float]:
    """GB a cgroup really holds — ``anon`` + ``shmem`` of its ``memory.stat``
    (:data:`RAM_BASIS`), never its file cache — or None when unreadable."""
    try:
        got = {}
        for line in (Path(path) / "memory.stat").read_text().splitlines():
            key, _, val = line.partition(" ")
            if key in ("anon", "shmem"):
                got[key] = int(val)
        if "anon" not in got:
            return None
        return round((got["anon"] + got.get("shmem", 0)) / GIB, 3)
    except (OSError, ValueError):
        return None


def _proc_status_kb(pid: int) -> dict:
    out: dict = {}
    try:
        for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("VmHWM", "RssAnon", "RssFile", "RssShmem"):
                out[key] = int(rest.split()[0])
    except (OSError, ValueError, IndexError):
        return {}
    return out


#: llama.cpp flags that run weights on the CPU straight from the mapped model
#: file — its file pages are then the engine's working set, not a cache.
_CPU_WEIGHT_FLAGS = ("--cpu-moe", "-cmoe", "--override-tensor", "-ot")
_CPU_MOE_FLAGS = ("--n-cpu-moe", "-ncmoe")
_GPU_LAYER_FLAGS = ("--n-gpu-layers", "-ngl", "--gpu-layers")
#: okuro's "every layer on the GPU" value for --n-gpu-layers.
_ALL_LAYERS = 999


def computes_from_mapped_weights(pid: int) -> bool:
    """Whether an engine process runs weights on the CPU from its mapped
    model file (MoE experts or layers left on the CPU, without --no-mmap)."""
    try:
        args = Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except (OSError, ValueError):
        return False
    if "--no-mmap" in args:
        return False                      # the weights are anonymous memory then
    for i, a in enumerate(args):
        if a in _CPU_WEIGHT_FLAGS:
            return True
        nxt = args[i + 1] if i + 1 < len(args) else ""
        try:
            if a in _CPU_MOE_FLAGS and int(nxt) > 0:
                return True
            if a in _GPU_LAYER_FLAGS and int(nxt) < _ALL_LAYERS:
                return True
        except ValueError:
            continue                      # "auto" / "all": no CPU layers asked
    return False


def proc_resident_peak_gb(pid: int) -> Optional[float]:
    """The RAM an engine process really needed at its peak (GB, :data:`RAM_BASIS`).

    ``VmHWM`` counts the model file's mapped pages too: a llama-server with
    every layer on the GPU maps its GGUF (measured 2026-11-16: a 24B writer
    learned 17.7 GB of host RAM while it computes only on the GPU). Its peak
    without them is ``VmHWM - RssFile`` (never below what it holds now) —
    if pages were dropped since, that over-counts, the safe side. An engine
    that computes on the CPU from the mapped file keeps the full ``VmHWM``."""
    st = _proc_status_kb(pid)
    if "VmHWM" not in st:
        return None
    if computes_from_mapped_weights(pid):
        kb = st["VmHWM"]
    else:
        now = st.get("RssAnon", 0) + st.get("RssShmem", 0)
        kb = max(now, st["VmHWM"] - st.get("RssFile", 0))
    return round(kb * 1024 / GIB, 3)


def proc_age_s(pid: int) -> Optional[float]:
    """Seconds since process ``pid`` started, or None when unreadable."""
    try:
        import os

        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        start_ticks = int(stat.rsplit(")", 1)[1].split()[19])      # field 22: starttime
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        return max(0.0, uptime - start_ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


class JobRamWatch:
    """The host-RAM peak of ONE job of a runtime, from its cgroup, on
    :data:`RAM_BASIS` (anon + shmem — never the file cache).

    The cgroup's ``memory.peak`` cannot serve: it counts the file cache, and a
    render reads tens of GB of model files (30 GB of cache in the runtime
    slice beside 46.6 GB anon, 2026-11-16). So a thread samples
    ``memory.stat`` every :data:`JOB_SAMPLE_S` while the job runs; the job's
    peak is the highest sample (plus each GPU-owner pass's own sample)."""

    def __init__(self, path: Path, *, interval_s: float = JOB_SAMPLE_S):
        self.path = Path(path)
        self.sampled = 0.0
        self._stop = threading.Event()
        self.sample()
        self._thread: Optional[threading.Thread] = None
        if interval_s and interval_s > 0:
            self._thread = threading.Thread(target=self._run, args=(float(interval_s),),
                                            name="okuro-ram-watch", daemon=True)
            self._thread.start()

    def _run(self, interval_s: float) -> None:
        while not self._stop.wait(interval_s):
            self.sample()

    @property
    def exact(self) -> bool:
        """True while the job is sampled every second (not only per pass)."""
        return self._thread is not None and self._thread.is_alive()

    def sample(self) -> Optional[float]:
        cur = cgroup_resident_gb(self.path)
        if cur is not None:
            self.sampled = max(self.sampled, float(cur))
        return cur

    def peak_gb(self) -> float:
        return round(self.sampled, 3)

    def close(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)


__all__ = ["GIB", "JOB_SAMPLE_S", "JobRamWatch", "MIN_PEAK_GB", "PeakBook", "RAM_BASIS",
           "RAM_DEFAULT_GB", "RAM_TABLE", "SAMPLES", "START_SAMPLE_WINDOW_S",
           "VRAM_TABLE", "cgroup_dir", "cgroup_memory_gb", "cgroup_resident_gb",
           "computes_from_mapped_weights", "in_runtime_budget", "learned_booking",
           "proc_age_s", "proc_peak_rss_gb", "proc_resident_peak_gb",
           "ram_book", "ram_need", "size_whole_request"]
