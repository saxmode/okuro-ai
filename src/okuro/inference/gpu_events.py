# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The GPU event log — the few GPU decisions no other ledger keeps:
#          a booking that grew or shrank, an admission refusal, why a runtime
#          let its lease go. Append-only rows in the broker's own database
#          (inference.db), bounded by age and count. Everything else the GPU
#          page's history shows is read from the ledgers that already exist
#          (leases, governor_actions, the intruder log).
# index:
#   def record   (one row; never raises; prunes now and then)
#   def read     (rows in a time window, newest first)
#   def prune    (drop rows past RETENTION_S and beyond MAX_ROWS)
# AGENT_HEADER_END -->
"""GPU event log.

=========  ==============================================================
kind       written by
=========  ==============================================================
grown      ``Broker.book`` — a lease's booking rose by ``MIN_STEP_GB``+;
           ``Broker.grow`` — the same, through admission before a load
shrunk     ``Broker.book`` — it fell by ``MIN_STEP_GB``+ (real-use settle)
refused    ``Broker.acquire`` — no grant: never fits / timed out / busy /
           the waiter went away (one row per model + verdict per minute)
released   a runtime let its lease go, with its reason (idle stop,
           requested, gone)
yielded    ``Broker.grow`` — at a job boundary a runtime gave its room to a
           request queued before its next job (fairness)
released   also ``Broker._end_group`` — a lease ended because its holder
           process is gone (pid + start time, or dead past the grace)
expired    ``Broker._end_group`` — a lease lapsed its TTL with no holder
           process known alive and nothing in flight
ttl_lapsed ``Broker._reap_locked`` — a lease lapsed its TTL while its holder
           lives or a request runs on it: KEPT, only flagged (R8)
fence_would_hit ``GpuService`` fence pass, ``measure`` mode (R9): a runtime's
           memory.current rose above the fence ``enforce`` would have set
           (detail JSON: unit, lease, memory_current_gb, fence_gb,
           resident_gb, kill = its resident set was above it too)
fence_open ``GpuService`` (R9, ``enforce``): a fence raise could not be
           written, so the unit's own limit was opened (``max``)
=========  ==============================================================

A write never raises and never blocks a GPU decision for long: one short
autocommit INSERT. Retention: ``RETENTION_S`` (30 days) and ``MAX_ROWS``,
enforced every ``_PRUNE_EVERY`` writes.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger("okuro.inference.gpu_events")

RETENTION_S = 30 * 24 * 3600.0
MAX_ROWS = 20_000
#: A booking change smaller than this is the real-use booker's noise.
MIN_STEP_GB = 0.5
#: The same refusal (model + verdict) is written at most once per window —
#: a polling client must not fill the log.
REFUSAL_EVERY_S = 60.0
_PRUNE_EVERY = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gpu_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       REAL NOT NULL,
    gpu      INTEGER,
    kind     TEXT NOT NULL,
    subject  TEXT NOT NULL DEFAULT '',
    lease_id TEXT NOT NULL DEFAULT '',
    from_gb  REAL,
    to_gb    REAL,
    detail   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_gpu_events_at ON gpu_events(at);
"""

_lock = threading.Lock()
_writes = 0
_last_refusal: dict[tuple, float] = {}


def _connect(db_path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path), isolation_level=None, timeout=5)
    con.row_factory = sqlite3.Row
    con.executescript(_SCHEMA)
    return con


def record(db_path, kind: str, *, gpu: Optional[int] = None, subject: str = "",
           lease_id: str = "", from_gb: Optional[float] = None, to_gb: Optional[float] = None,
           detail: str = "", at: Optional[float] = None) -> bool:
    """Append one event. Returns False (and logs) instead of raising."""
    global _writes
    now = time.time() if at is None else float(at)
    if kind == "refused":
        key = (str(db_path), subject, detail.split(":")[0])
        with _lock:
            if now - _last_refusal.get(key, -1e18) < REFUSAL_EVERY_S:
                return False
            _last_refusal[key] = now
    try:
        con = _connect(db_path)
        try:
            con.execute("INSERT INTO gpu_events (at, gpu, kind, subject, lease_id, from_gb, to_gb, "
                        "detail) VALUES (?,?,?,?,?,?,?,?)",
                        (now, None if gpu is None else int(gpu), kind, subject, lease_id or "",
                         None if from_gb is None else round(float(from_gb), 2),
                         None if to_gb is None else round(float(to_gb), 2), detail[:500]))
            with _lock:
                _writes += 1
                due = _writes % _PRUNE_EVERY == 0
            if due:
                _prune(con, now)
        finally:
            con.close()
        return True
    except (sqlite3.Error, OSError, ValueError):
        log.exception("gpu event not recorded (%s %s)", kind, subject)
        return False


def ensure_schema(con: sqlite3.Connection) -> None:
    """Create the table on an open connection (outside any transaction:
    ``executescript`` commits first)."""
    con.executescript(_SCHEMA)


def insert(con: sqlite3.Connection, kind: str, *, at: float, gpu: Optional[int] = None,
           subject: str = "", lease_id: str = "", from_gb: Optional[float] = None,
           to_gb: Optional[float] = None, detail: str = "") -> None:
    """Append one event on ``con`` — INSIDE the caller's open transaction (the
    broker's lease-end path writes its event with the end it records, in the
    same commit; a second connection would wait on the caller's write lock).
    The table must exist (:func:`ensure_schema`). Raises like any statement."""
    con.execute("INSERT INTO gpu_events (at, gpu, kind, subject, lease_id, from_gb, to_gb, detail) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (float(at), None if gpu is None else int(gpu), kind, subject, lease_id or "",
                 None if from_gb is None else round(float(from_gb), 2),
                 None if to_gb is None else round(float(to_gb), 2), detail[:500]))


def _prune(con: sqlite3.Connection, now: float) -> int:
    n = con.execute("DELETE FROM gpu_events WHERE at < ?", (now - RETENTION_S,)).rowcount
    n += con.execute("DELETE FROM gpu_events WHERE id <= (SELECT MAX(id) FROM gpu_events) - ?",
                     (MAX_ROWS,)).rowcount
    return n


def prune(db_path, now: Optional[float] = None) -> int:
    """Drop rows past the retention window and beyond ``MAX_ROWS``."""
    con = _connect(db_path)
    try:
        return _prune(con, time.time() if now is None else float(now))
    finally:
        con.close()


def read(db_path, *, since: float, until: float, gpu: Optional[int] = None,
         limit: int = 1000) -> list[dict]:
    """Events in ``[since, until]``, newest first. A database without the
    table (nothing recorded yet) reads as empty — it is never created here."""
    path = Path(db_path)
    if not path.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            q = "SELECT * FROM gpu_events WHERE at >= ? AND at <= ?"
            args: list = [float(since), float(until)]
            if gpu is not None:
                q += " AND gpu = ?"
                args.append(int(gpu))
            q += " ORDER BY at DESC LIMIT ?"
            args.append(int(limit))
            return [dict(r) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()
    except sqlite3.OperationalError:
        return []


__all__ = ["MAX_ROWS", "MIN_STEP_GB", "RETENTION_S", "prune", "read", "record"]
