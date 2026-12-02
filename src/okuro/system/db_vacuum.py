# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE weekly okuro.db space job (daemon task db-vacuum) — measure slack; full VACUUM when it pays (gated), else chunked incremental.
# index: constants | def rollback_point | def measure | def _full_vacuum | def run | def main (verdict report)
# AGENT_HEADER_END -->
"""The weekly okuro.db space job — run by the daemon task ``db-vacuum``.

Ruled 2026-10-05 (the owner, option B) from a measurement on a copy of the
10.2 GiB store (report e4e2c8db):

    chunked incremental_vacuum   7.5 s for 321 MiB, writer waited <= 2.0 s
    full VACUUM                  67.4 s, writer blocked 92.4 s, but also
                                 repacks half-empty pages (in-page slack)

A run, in order (okuro.system.job_status for the outcomes):

1. MEASURE (read-only, ~8 s): file size, freelist, and in-page slack —
   ``sum(unused)`` over ``dbstat``. Recorded in the run record (``measured``).
2. Slack >= SLACK_MIN_BYTES or >= SLACK_MIN_FRACTION of the file → FULL VACUUM,
   and only then:
   a. ROLLBACK POINT — restic's consistent dump (/var/backups/okuro/okuro-
      consistent.db, rewritten every hour by ``VACUUM INTO`` + ``mv``) must be
      SQLite and younger than MAX_DUMP_AGE_H, else SKIPPED;
   b. LOCK — own connection, busy_timeout BUSY_TIMEOUT_MS, else SKIPPED
      ("busy: …"). Nothing is stopped: other writers wait (their busy_timeout
      is okuro.db.sqlite.BUSY_TIMEOUT_S = 120 s, sized to outlast this);
   c. VACUUM, ``wal_checkpoint(TRUNCATE)``, ``quick_check`` (not ok → failed).
3. Otherwise free pages present → CHUNKED incremental_vacuum
   (okuro.db.maintenance.vacuum_freelist, ~3 s lock per chunk) → ok.
4. Otherwise → NOOP, with the numbers in the reason.

The daemon kills a run at timeout_seconds (900 s); SQLite then discards the
uncommitted WAL frames — the database is unchanged — and health raises
daemon-task-timeout.

``python -m okuro.system.db_vacuum`` prints the measurement and the path a
run would take; it changes nothing.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

from okuro.system.job_status import JobSkipped, noop

#: restic-backup.sh DUMP_FILE — keep in step with that script.
DUMP = Path("/var/backups/okuro/okuro-consistent.db")
#: The dump is refreshed hourly (the 04:00 daily run included); 3 h tolerates
#: one slow or skipped run and still means "tonight".
MAX_DUMP_AGE_H = 3.0
_SQLITE_MAGIC = b"SQLite format 3\x00"

#: In-page slack at which a full VACUUM (~90 s write lock) pays for itself:
#: either bound triggers it. Measured: 551 MiB repacked = -0.54 GiB of file,
#: -30% cold full-scan time.
SLACK_MIN_BYTES = 1 * 1024**3
SLACK_MIN_FRACTION = 0.10
#: How long to wait for the write lock before calling the run SKIPPED (busy).
BUSY_TIMEOUT_MS = 60_000


def _db() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "okuro.db"


def rollback_point(dump: Optional[Path] = None, max_age_h: float = MAX_DUMP_AGE_H,
                   now: Optional[float] = None) -> tuple[bool, str]:
    """(fresh, why). Fresh = the restic consistent dump exists, is an SQLite
    file, and is younger than ``max_age_h``. ``why`` names the file and its
    age, or the reason it does not count."""
    dump = DUMP if dump is None else dump
    now = time.time() if now is None else now
    try:
        st = dump.stat()
        with dump.open("rb") as fh:
            magic = fh.read(len(_SQLITE_MAGIC))
    except FileNotFoundError:
        return False, f"no restic consistent dump at {dump}"
    except OSError as exc:
        return False, f"restic consistent dump {dump} unreadable ({exc})"
    if magic != _SQLITE_MAGIC or st.st_size == 0:
        return False, f"{dump} is not an SQLite database"
    age_h = (now - st.st_mtime) / 3600
    if age_h > max_age_h:
        return False, (f"restic consistent dump {dump} is {age_h:.1f} h old "
                       f"(> {max_age_h:g} h) — restic-backup.sh's dump step is not refreshing it")
    return True, f"{dump.name} {age_h:.1f} h old, {st.st_size / 1024**3:.1f} GiB"


def measure(db: Optional[Path] = None) -> dict:
    """Read-only: file, freelist and in-page slack, in bytes. ~8 s on 10 GB."""
    db = _db() if db is None else db
    t0 = time.monotonic()
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        slack = conn.execute("SELECT coalesce(sum(unused), 0) FROM dbstat").fetchone()[0]
    finally:
        conn.close()
    file_bytes = page * pages
    return {
        "file_bytes": file_bytes,
        "freelist_bytes": page * free,
        "slack_bytes": int(slack),
        "slack_fraction": round(slack / file_bytes, 4) if file_bytes else 0.0,
        "measure_s": round(time.monotonic() - t0, 1),
    }


def _mib(n: float) -> str:
    return f"{n / 1024**2:.0f} MiB"


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _full_vacuum(db: Path, measured: dict) -> dict:
    fresh, why = rollback_point()
    if not fresh:
        raise JobSkipped(f"full VACUUM due (slack {_mib(measured['slack_bytes'])}) but no "
                         f"rollback point: {why}")
    size_before = db.stat().st_size
    conn = sqlite3.connect(db, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        t0 = time.monotonic()
        try:
            conn.execute("VACUUM")
        except sqlite3.OperationalError as exc:
            if _is_busy(exc):
                raise JobSkipped(f"busy: VACUUM could not take the write lock within "
                                 f"{BUSY_TIMEOUT_MS / 1000:.0f} s ({exc}) — database unchanged")
            raise
        vacuum_s = time.monotonic() - t0
        busy, frames, done = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        t1 = time.monotonic()
        check = conn.execute("PRAGMA quick_check").fetchone()[0]
        check_s = time.monotonic() - t1
    finally:
        conn.close()
    if check != "ok":
        raise RuntimeError(f"quick_check after VACUUM returned {check!r} — investigate "
                           f"(rollback point: {why})")
    return {
        "path": "full",
        "reclaimed_bytes": size_before - db.stat().st_size,
        "vacuum_s": round(vacuum_s, 1),
        "quick_check_s": round(check_s, 1),
        # busy=1: a reader held the old snapshot; the rebuilt pages wait in
        # the WAL until the 10-minute wal-truncate task checkpoints them.
        "checkpoint": {"busy": busy, "log": frames, "checkpointed": done},
        "rollback_point": why,
    }


def _path_for(measured: dict) -> str:
    if (measured["slack_bytes"] >= SLACK_MIN_BYTES
            or measured["slack_fraction"] >= SLACK_MIN_FRACTION):
        return "full"
    return "incremental" if measured["freelist_bytes"] > 0 else "none"


def run(db: Optional[Path] = None) -> dict:
    """One weekly run. Returns ``{"measured": {...}}`` (kept in the run record)
    or noop(); raises JobSkipped (no rollback point, busy) or RuntimeError
    (quick_check not ok)."""
    path = _db() if db is None else db
    measured = measure(path)
    route = _path_for(measured)
    if route == "full":
        measured.update(_full_vacuum(path, measured))
        return {"measured": measured}
    if route == "incremental":
        from okuro.db.maintenance import vacuum_freelist

        if db is None:
            from okuro.db import get_db

            store = get_db()
        else:
            from okuro.db.sqlite import SQLiteDB

            store = SQLiteDB(path)
        measured.update(path="incremental", **vacuum_freelist(store))
        return {"measured": measured}
    out = noop(f"slack {_mib(measured['slack_bytes'])} ({measured['slack_fraction']:.1%}) "
               f"< {_mib(SLACK_MIN_BYTES)} / {SLACK_MIN_FRACTION:.0%}, freelist empty")
    out["measured"] = {**measured, "path": "none"}
    return out


def main(argv: Optional[list[str]] = None) -> int:
    """Print the measurement and the path a run would take. Changes nothing."""
    m = measure()
    route = _path_for(m)
    print(f"file {_mib(m['file_bytes'])}, freelist {_mib(m['freelist_bytes'])}, "
          f"slack {_mib(m['slack_bytes'])} ({m['slack_fraction']:.1%}), measured in {m['measure_s']} s")
    if route == "full":
        fresh, why = rollback_point()
        print(("rollback point: ok — " if fresh else "rollback point: MISSING — ") + why)
        route = "full VACUUM" if fresh else "SKIP (full VACUUM due, no rollback point)"
    print(f"verdict: {route}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
