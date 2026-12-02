# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The GPU workload START GUARD — one shared, persisted start-failure
#          memory with exponential backoff and a circuit breaker, plus the
#          pre-lease preflight (the files a start needs exist and are
#          readable). Every start path asks it BEFORE a lease: the local
#          gateway, the okuro-gpu serving door and Studio text (EngineRunner),
#          activation / probes (same runner), ComfyUI / systemd / docker
#          runtime starts (runtimes.Runtime) and okuro's own ComfyUI spawn.
#          The class it closes: "a GPU workload start that fails is retried
#          with no memory of failing, takes a lease per attempt and never
#          checks its preconditions" — measured 2026-11-12..14: 105,405 engine
#          starts of one bundle whose GGUF was on an unmounted disk, one lease
#          each, ~1/s for 45 h.
# index:
#   constants (BASE_S / FACTOR / CAP_S / PRECONDITION_CAP_S / PROBE_HOLD_S / RETENTION_S /
#     MAX_ROWS)
#   cause classes (MISSING_FILES / ON_COLD_MEDIA / CRASH / UNHEALTHY / OOM / SPAWN)
#   def gpu_key / def classify / def backoff_s
#   class Verdict / class StartBreaker (check / claim / release / failed /
#     succeeded / recovered / rows / retry_after) / def breaker (shared)
#   preflight: class Missing / def missing_files (links, fstab mounts, parked units) /
#     def expected_mounts / def unmounted / def unmounted_stores
# AGENT_HEADER_END -->
"""The GPU workload start guard: preflight + persisted circuit breaker.

**Breaker.** A start failure is remembered per ``(workload, GPU, cause)`` in
one small SQLite file every okuro process shares (``<okuro home>/
start-breaker.db``, ``OKURO_START_BREAKER_DB``), so an okuro-gpu or
okuro-daemon restart does not forget it. Each failure pushes the next allowed
attempt out by an exponential backoff (60 s, 120 s, 240 s … capped at 1 h).
While ``now < retry_at`` the breaker is OPEN: the start is refused before any
lease, with ``retry_after_s`` = the time left — the number a caller's
``Retry-After`` carries. Once the backoff is spent it is HALF-OPEN: exactly one
starter may :meth:`StartBreaker.claim` the probe (across processes — the
claim is a row update under ``BEGIN IMMEDIATE``), everyone else is still
refused. The probe's success closes it (rows deleted); its failure re-opens it
with the next, longer backoff. A persistently broken workload therefore costs
at most ~6 attempts in its first hour and one an hour after that, per GPU key
— and ZERO leases while open.

``gpu`` is a key, not an index: ``"0"``, ``"1"``, ``"0+1"`` for a split
placement, ``"*"`` (:data:`ANY_GPU`) for a cause no GPU choice changes (the
weights are missing). A GPU-specific failure never blocks another GPU.

Not a start failure, never recorded: the GPU queue had no room (busy, timeout,
skipped, never fits — the broker's verdicts), two starts racing for one port.

**Preflight.** :func:`missing_files` answers, without a lease and in a few
``stat`` calls, whether every file a start opens exists and is readable —
links followed, a dangling link named with its target, a declared (fstab)
mount point that is not mounted named as such, and a missing file that belongs to a model parked on the
RAID named by its parked unit (okuro's owner brings it back; okuro never runs
it from the RAID and never downloads it again).

Retention is bounded: rows untouched for :data:`RETENTION_S` are dropped, and
at most :data:`MAX_ROWS` are kept. The guard fails OPEN — an unreadable or
unwritable breaker file allows the start and says so in the log: a broken
memory must never stop production.
"""

from __future__ import annotations

import logging
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

DB_ENV = "OKURO_START_BREAKER_DB"
DB_NAME = "start-breaker.db"
#: The first failure's backoff, the growth factor and the cap.
BASE_S = 60.0
FACTOR = 2.0
CAP_S = 3600.0
#: A precondition refusal costs no lease (a few stat calls), and the
#: preflight re-judges it on every start — its Retry-After is capped lower, so
#: a caller that honours it is back within minutes once the disk is mounted.
PRECONDITION_CAP_S = 300.0
#: A half-open probe that never reports back (its process died) blocks other
#: starters at most this long — longer than a start (queue wait + health).
PROBE_HOLD_S = 900.0
#: Rows untouched this long are forgotten; at most this many are kept.
RETENTION_S = 7 * 86400.0
MAX_ROWS = 2000
ANY_GPU = "*"

# ---- cause classes ------------------------------------------------------------
#: A file the start opens does not exist or cannot be read (preflight).
MISSING_FILES = "missing_files"
#: The weights' bytes are on cold media (the RAID): okuro never runs them there.
ON_COLD_MEDIA = "on_cold_media"
#: The process exited while starting.
CRASH = "crash"
#: The process lived but never answered healthy in time.
UNHEALTHY = "unhealthy"
#: It ran out of (GPU) memory while loading.
OOM = "oom"
#: The process could not be spawned at all.
SPAWN = "spawn"
#: Causes the preflight decides — re-judged on every start, so they close the
#: moment the precondition holds again (the disk is mounted).
PRECONDITIONS = (MISSING_FILES, ON_COLD_MEDIA)

_OOM_MARKERS = ("out of memory", "cudamalloc failed", "failed to allocate", "oom-kill",
                "oom killer")
_UNHEALTHY_MARKERS = ("timed out", "not healthy", "health check")
_SPAWN_MARKERS = ("spawn failed", "failed to spawn", "no such file or directory: '",
                  "permission denied")


def gpu_key(gpus) -> str:
    """``"0"``, ``"0+1"`` — or :data:`ANY_GPU` for no GPU / None."""
    if gpus is None:
        return ANY_GPU
    if isinstance(gpus, (int, str)):
        gpus = [gpus]
    keys = sorted({int(g) for g in gpus if str(g).strip() not in ("", ANY_GPU)})
    return "+".join(str(g) for g in keys) if keys else ANY_GPU


def classify(text: str) -> str:
    """A start failure's cause class from its own words (the error + log tail).

    Never a :data:`PRECONDITIONS` cause: those are the preflight's, and the
    preflight forgets them when it passes — an engine that passed it and
    then failed to open its file must back off, not be forgiven each time."""
    low = str(text or "").lower()
    if any(m in low for m in _OOM_MARKERS):
        return OOM
    if any(m in low for m in _SPAWN_MARKERS):
        return SPAWN
    if any(m in low for m in _UNHEALTHY_MARKERS):
        return UNHEALTHY
    return CRASH


def backoff_s(failures: int, *, base_s: float = BASE_S, factor: float = FACTOR,
              cap_s: float = CAP_S) -> float:
    """Seconds until the next attempt after ``failures`` consecutive failures."""
    n = min(max(1, int(failures)), 64)     # the cap is reached long before; no overflow
    return float(min(cap_s, base_s * (factor ** (n - 1))))


@dataclass
class Verdict:
    """What the breaker says about one start.

    ``allowed`` False = refused before any lease, ``retry_after_s`` left. A
    half-open ``claimed`` probe must be answered with :meth:`StartBreaker.failed`
    / :meth:`StartBreaker.succeeded` (or handed back with
    :meth:`StartBreaker.release`)."""

    allowed: bool
    retry_after_s: float = 0.0
    cause: Optional[str] = None
    detail: str = ""
    failures: int = 0
    gpu: str = ANY_GPU
    claimed: bool = False

    def words(self) -> str:
        """The refusal in plain words."""
        mins = self.retry_after_s / 60.0
        when = (f"{int(math.ceil(self.retry_after_s))} s" if self.retry_after_s < 120
                else f"{mins:.0f} min")
        tail = f": {self.detail}" if self.detail else ""
        return (f"its last {self.failures} start(s) failed ({self.cause}){tail} — okuro tries "
                f"again in {when}")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS start_failures (
    workload    TEXT NOT NULL,
    gpu         TEXT NOT NULL,
    cause       TEXT NOT NULL,
    failures    INTEGER NOT NULL DEFAULT 0,
    first_at    REAL NOT NULL,
    last_at     REAL NOT NULL,
    retry_at    REAL NOT NULL,
    probe_until REAL NOT NULL DEFAULT 0,
    detail      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (workload, gpu, cause)
);
CREATE INDEX IF NOT EXISTS idx_start_failures_last ON start_failures(last_at);
"""


def default_path() -> Path:
    env = os.environ.get(DB_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    from okuro.db.engine import okuro_home

    return okuro_home() / DB_NAME


class StartBreaker:
    """The persisted start-failure memory (see the module docstring).

    ``path`` None = :func:`default_path` resolved at each connect (it honours
    ``$OKURO_HOME`` at call time). ``clock`` is injectable (tests)."""

    def __init__(self, path=None, *, clock: Callable[[], float] = time.time,
                 base_s: float = BASE_S, factor: float = FACTOR, cap_s: float = CAP_S,
                 probe_hold_s: float = PROBE_HOLD_S, retention_s: float = RETENTION_S,
                 max_rows: int = MAX_ROWS):
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self.base_s, self.factor, self.cap_s = float(base_s), float(factor), float(cap_s)
        self.probe_hold_s = float(probe_hold_s)
        self.retention_s = float(retention_s)
        self.max_rows = int(max_rows)
        self._ready: set = set()
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else default_path()

    def _connect(self) -> sqlite3.Connection:
        p = self.path
        key = str(p)
        if key not in self._ready:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise sqlite3.OperationalError(f"cannot create {p.parent}: {exc}") from exc
        con = sqlite3.connect(str(p), timeout=30.0, isolation_level=None)
        con.row_factory = sqlite3.Row
        if key not in self._ready:
            with self._lock:
                if key not in self._ready:
                    try:
                        con.execute("PRAGMA journal_mode=WAL")
                    except sqlite3.Error:
                        pass
                    con.executescript(_SCHEMA)
                    self._ready.add(key)
        return con

    # ---- reads -----------------------------------------------------------
    def _rows(self, con, workload: str, gpu: str) -> list:
        keys = (gpu, ANY_GPU) if gpu != ANY_GPU else (ANY_GPU,)
        q = ",".join("?" * len(keys))
        return con.execute(f"SELECT * FROM start_failures WHERE workload=? AND gpu IN ({q})",
                           (workload, *keys)).fetchall()

    def _judge(self, rows: list, now: float, gpu: str) -> tuple[Verdict, list]:
        """``(verdict, half-open rows)`` — blocked by the row that waits longest."""
        worst = None
        half = []
        for r in rows:
            wait = float(r["retry_at"]) - now
            if wait <= 0:
                probing = float(r["probe_until"] or 0) - now
                if probing > 0:
                    wait = probing
                else:
                    half.append(r)
                    continue
            if worst is None or wait > worst[0]:
                worst = (wait, r)
        if worst is not None:
            wait, r = worst
            return Verdict(False, round(wait, 1), r["cause"], r["detail"] or "",
                           int(r["failures"]), r["gpu"]), half
        if half:
            r = max(half, key=lambda x: int(x["failures"]))
            return Verdict(True, 0.0, r["cause"], r["detail"] or "", int(r["failures"]),
                           r["gpu"]), half
        return Verdict(True, gpu=gpu), half

    def check(self, workload: str, gpu=ANY_GPU) -> Verdict:
        """Would a start of ``workload`` on ``gpu`` be allowed now? (No claim.)"""
        gpu = gpu if isinstance(gpu, str) else gpu_key(gpu)
        try:
            con = self._connect()
            try:
                v, _half = self._judge(self._rows(con, workload, gpu), self._clock(), gpu)
                return v
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unreadable (%s) — allowing %s", exc, workload)
            return Verdict(True, gpu=gpu)

    def claim(self, workload: str, gpu=ANY_GPU) -> Verdict:
        """:meth:`check`, and when the breaker is half-open, take its one probe
        (``claimed`` True) so no other starter in any process probes too."""
        gpu = gpu if isinstance(gpu, str) else gpu_key(gpu)
        now = self._clock()
        try:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                v, half = self._judge(self._rows(con, workload, gpu), now, gpu)
                if v.allowed and half:
                    for r in half:
                        con.execute("UPDATE start_failures SET probe_until=? WHERE workload=? "
                                    "AND gpu=? AND cause=?",
                                    (now + self.probe_hold_s, r["workload"], r["gpu"], r["cause"]))
                    v.claimed = True
                con.execute("COMMIT")
                return v
            except BaseException:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unwritable (%s) — allowing %s", exc, workload)
            return Verdict(True, gpu=gpu)

    def release(self, workload: str, gpu=ANY_GPU) -> None:
        """Hand back a claimed probe that was not used (another option won)."""
        gpu = gpu if isinstance(gpu, str) else gpu_key(gpu)
        self._write("UPDATE start_failures SET probe_until=0 WHERE workload=? AND gpu=?",
                    (workload, gpu))

    # ---- writes ----------------------------------------------------------
    def _write(self, sql: str, args: tuple) -> int:
        try:
            con = self._connect()
            try:
                return con.execute(sql, args).rowcount
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unwritable (%s)", exc)
            return 0

    def failed(self, workload: str, gpu=ANY_GPU, cause: str = CRASH, detail: str = "", *,
               cap_s: Optional[float] = None) -> Verdict:
        """Record one failed start; returns the (open) verdict it leaves.
        ``cap_s`` lowers the backoff cap for this cause (preconditions)."""
        gpu = gpu if isinstance(gpu, str) else gpu_key(gpu)
        now = self._clock()
        detail = " ".join(str(detail or "").split())[:400]
        try:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute("SELECT failures, first_at FROM start_failures WHERE workload=? "
                                  "AND gpu=? AND cause=?", (workload, gpu, cause)).fetchone()
                n = (int(row["failures"]) if row else 0) + 1
                cap = self.cap_s if cap_s is None else min(self.cap_s, float(cap_s))
                wait = backoff_s(n, base_s=min(self.base_s, cap), factor=self.factor, cap_s=cap)
                con.execute(
                    "INSERT OR REPLACE INTO start_failures (workload, gpu, cause, failures, "
                    "first_at, last_at, retry_at, probe_until, detail) VALUES (?,?,?,?,?,?,?,0,?)",
                    (workload, gpu, cause, n, float(row["first_at"]) if row else now, now,
                     now + wait, detail))
                self._prune(con, now)
                con.execute("COMMIT")
            except BaseException:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unwritable (%s) — %s failure not remembered", exc, workload)
            return Verdict(True, gpu=gpu, cause=cause, detail=detail)
        # one line per failure, louder on the first: a loop is now 6/h, not 1/s
        (log.warning if n == 1 else log.info)(
            "start of %s on gpu %s failed (%s, %d in a row) — next attempt in %.0f s: %s",
            workload, gpu, cause, n, wait, detail[:200])
        return Verdict(False, wait, cause, detail, n, gpu)

    def succeeded(self, workload: str, gpu=ANY_GPU) -> int:
        """A start of ``workload`` on ``gpu`` came up healthy: every failure
        remembered for that GPU key and for :data:`ANY_GPU` is forgotten (the
        breaker closes). Returns how many rows went."""
        gpu = gpu if isinstance(gpu, str) else gpu_key(gpu)
        try:
            con = self._connect()
            try:
                if not self._rows(con, workload, gpu):
                    return 0          # the common case: one read, no write
                keys = (gpu, ANY_GPU)
                n = con.execute("DELETE FROM start_failures WHERE workload=? AND gpu IN (?,?)",
                                (workload, *keys)).rowcount
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unwritable (%s)", exc)
            return 0
        if n:
            log.info("start of %s on gpu %s succeeded — its failure memory is cleared",
                     workload, gpu)
        return n

    def recovered(self, workload: str, causes: Iterable[str] = PRECONDITIONS) -> int:
        """The preflight passes again: forget ``causes`` for ``workload`` (any
        GPU key). One read when there is nothing to forget."""
        causes = tuple(causes)
        if not causes:
            return 0
        q = ",".join("?" * len(causes))
        try:
            con = self._connect()
            try:
                hit = con.execute(f"SELECT 1 FROM start_failures WHERE workload=? AND cause IN "
                                  f"({q}) LIMIT 1", (workload, *causes)).fetchone()
                if hit is None:
                    return 0
                n = con.execute(f"DELETE FROM start_failures WHERE workload=? AND cause IN ({q})",
                                (workload, *causes)).rowcount
            finally:
                con.close()
        except sqlite3.Error as exc:
            log.warning("start breaker unwritable (%s)", exc)
            return 0
        if n:
            log.info("%s: its start precondition holds again — failure memory cleared", workload)
        return n

    def _prune(self, con, now: float) -> None:
        con.execute("DELETE FROM start_failures WHERE last_at < ?", (now - self.retention_s,))
        over = con.execute("SELECT COUNT(*) FROM start_failures").fetchone()[0] - self.max_rows
        if over > 0:
            con.execute("DELETE FROM start_failures WHERE rowid IN (SELECT rowid FROM "
                        "start_failures ORDER BY last_at ASC LIMIT ?)", (over,))

    # ---- status ----------------------------------------------------------
    def rows(self, workload: Optional[str] = None) -> list[dict]:
        """The remembered failures (newest first), each with ``open`` and
        ``retry_after_s`` as of now."""
        now = self._clock()
        try:
            con = self._connect()
            try:
                q = "SELECT * FROM start_failures"
                args: tuple = ()
                if workload is not None:
                    q += " WHERE workload=?"
                    args = (workload,)
                got = [dict(r) for r in con.execute(q + " ORDER BY last_at DESC", args)]
            finally:
                con.close()
        except sqlite3.Error:
            return []
        for r in got:
            left = max(float(r["retry_at"]) - now, float(r["probe_until"] or 0) - now, 0.0)
            r["retry_after_s"] = round(left, 1)
            r["open"] = left > 0
        return got

    def retry_after(self, workload: str, gpus: Optional[Iterable] = None) -> float:
        """Seconds until ANY of ``gpus`` (keys; None = every key remembered)
        may be tried again — the soonest. 0 = one may be tried now."""
        rows = self.rows(workload)
        if gpus is not None:
            keys = {k if isinstance(k, str) else gpu_key(k) for k in gpus} | {ANY_GPU}
            rows = [r for r in rows if r["gpu"] in keys]
        if not rows:
            return 0.0
        anyg = max((r["retry_after_s"] for r in rows if r["gpu"] == ANY_GPU), default=0.0)
        per = {}
        for r in rows:
            if r["gpu"] != ANY_GPU:
                per[r["gpu"]] = max(per.get(r["gpu"], 0.0), r["retry_after_s"])
        if gpus is not None:
            for k in keys - {ANY_GPU}:
                per.setdefault(k, 0.0)
        soonest = min(per.values()) if per else 0.0
        return round(max(anyg, soonest), 1)


_SHARED: Optional[StartBreaker] = None
_SHARED_LOCK = threading.Lock()


def breaker() -> StartBreaker:
    """The process's breaker on the shared file (resolved per call, so a
    changed ``$OKURO_HOME`` is honoured)."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = StartBreaker()
        return _SHARED


# ---- preflight ------------------------------------------------------------------

@dataclass
class Missing:
    """The first file a start needs that is not there (or not readable)."""

    path: str
    target: str
    reason: str
    parked: Optional[str] = None
    unmounted: Optional[str] = None


def _readable(path: str) -> Optional[str]:
    """None when ``path`` (links followed) can be opened for reading, else why."""
    try:
        if os.path.isdir(path):
            with os.scandir(path):
                return None
        fd = os.open(path, os.O_RDONLY)
        os.close(fd)
        return None
    except FileNotFoundError:
        return "does not exist"
    except PermissionError:
        return "is not readable (permission denied)"
    except OSError as exc:
        return f"cannot be read ({exc.strerror or exc})"


FSTAB = "/etc/fstab"
_FSTAB_CACHE: dict = {}


def expected_mounts(fstab: str = FSTAB) -> list[str]:
    """Mount points the host declares (fstab), ``/`` and swap left out —
    a ``nofail`` disk that did not come up leaves its mount point an empty
    directory on the root filesystem (measured 2026-11-12: the model disk,
    "Dependency failed for <its>.mount"). Cached per mtime."""
    try:
        mtime = os.stat(fstab).st_mtime
    except OSError:
        return []
    hit = _FSTAB_CACHE.get(fstab)
    if hit and hit[0] == mtime:
        return hit[1]
    out = []
    try:
        with open(fstab, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split("#", 1)[0].split()
                if len(parts) < 3 or parts[2] == "swap" or parts[1] in ("/", "none"):
                    continue
                out.append(os.path.normpath(parts[1].replace("\\040", " ")))
    except OSError:
        return []
    _FSTAB_CACHE[fstab] = (mtime, out)
    return out


def unmounted(path, *, mounts: Optional[Iterable[str]] = None) -> Optional[str]:
    """The declared mount point ``path`` lies under that is NOT mounted now —
    or None (mounted, or no declared mount covers it)."""
    real = os.path.realpath(str(path))
    cover = [m for m in (expected_mounts() if mounts is None else mounts) if _under(real, m)]
    if not cover:
        return None
    best = max(cover, key=len)
    return None if os.path.ismount(best) else best


def _store_roots() -> list[tuple[str, str]]:
    """``(root, tier)`` of every declared model store — [] when none / unreadable."""
    try:
        from okuro.ai_models.store_scan import configured_stores

        return [(str(s.path), s.tier) for s in configured_stores()]
    except Exception:  # noqa: BLE001 — no stores declared: nothing to name
        return []


def _under(path: str, root: str) -> bool:
    root = root.rstrip(os.sep) or os.sep
    return path == root or path.startswith(root + os.sep)


def _parked_unit(target: str) -> Optional[str]:
    """The parked ledger unit a missing hot-store path belongs to, or None."""
    try:
        from okuro.ai_models.parked import parked_rows

        rows = parked_rows()
    except Exception:  # noqa: BLE001 — no ledger is a normal host
        return None
    for r in rows:
        unit = os.path.join(r["hot_root"], r["rel"])
        if _under(target, unit):
            return r["name"]
    return None


def unmounted_stores(tiers: Iterable[str] = ("hot",), *, stores: Optional[list] = None,
                     mounts: Optional[Iterable[str]] = None) -> list[str]:
    """Declared model store roots of ``tiers`` whose disk is not mounted (a
    runtime such as ComfyUI starts fine without its models, then fails every
    job) — named by the mount point that is missing."""
    want = set(tiers)
    roots = _store_roots() if stores is None else list(stores)
    mounts = list(expected_mounts() if mounts is None else mounts)
    out = []
    for root, tier in roots:
        gone = unmounted(root, mounts=mounts) if tier in want else None
        if gone and gone not in out:
            out.append(gone)
    return out


def missing_files(paths: Iterable, *, mounts: Optional[Iterable[str]] = None) -> Optional[Missing]:
    """The first of ``paths`` a start cannot open — or None when all can.

    A link is followed (``os.path.realpath``): a dangling one is named with
    its target. When the missing target lies under a declared mount point
    (fstab) that is not mounted, that disk is named (measured 2026-11-12:
    the model disk was not mounted on three boots). When it belongs to a
    unit parked on the RAID (``MOVED-TO-RAID.tsv``), the unit is named — the
    caller marks it needed; nothing here writes."""
    for p in paths:
        if p is None:
            continue
        p = str(p)
        why = _readable(p)
        if why is None:
            continue
        target = os.path.realpath(p)
        link = os.path.islink(p) or target != os.path.abspath(p)
        gone = unmounted(target, mounts=mounts) if why == "does not exist" else None
        parked = None if gone else _parked_unit(target)
        name = Path(p).name
        if gone:
            reason = f"{name} is on {gone}, which is not mounted (its disk did not come up)"
        elif parked:
            reason = (f"{name} is parked on the RAID ({parked}) — okuro does not run models "
                      f"from the RAID; bring it back first")
        elif link and why == "does not exist":
            reason = f"{name} is a link to {target}, which does not exist"
        else:
            reason = f"{name} {why} ({p})"
        return Missing(path=p, target=target, reason=reason, parked=parked, unmounted=gone)
    return None


__all__ = ["ANY_GPU", "BASE_S", "CAP_S", "CRASH", "FACTOR", "MISSING_FILES", "Missing", "OOM",
           "ON_COLD_MEDIA", "PRECONDITIONS", "PRECONDITION_CAP_S", "SPAWN", "StartBreaker", "UNHEALTHY", "Verdict",
           "backoff_s", "breaker", "classify", "default_path", "expected_mounts", "gpu_key",
           "missing_files", "unmounted", "unmounted_stores"]
