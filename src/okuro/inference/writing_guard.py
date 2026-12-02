# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE WRITING GUARD's records (owner rule 2026-11-20: a picture model
#          that does not fit beside the writer waits; the writer goes on until
#          ALL prompts are written). Owned here, with every write to them: the
#          inference.db tables ``writing_units`` (a list-run job's declaration
#          "unit U writes prompts", owned by its process: pid + start ticks)
#          and ``writing_helpers`` (the engine bundles U writes with, recorded
#          on that declaration by the gateway). NOT a GPU lease and not a hold:
#          nothing is booked, counted in flight or kept loaded. The GPU owner's
#          broker only READS them (Broker.writing_of / _guarded: its own loads
#          never unload U's helpers) and wakes its waiters when one ends. Every
#          event (declared, helper recorded, ended) goes to the job's OWN log
#          as it happens (S2). A declaration that ends takes its holder's
#          helper rows with it — a Pause keeps them for the same process (S1).
#          held_works: the job side's reader of the broker's TYPED writing
#          wait (F1: a load only the writing keeps out never keeps the run's
#          next slice waiting).
# index: SCHEMA | FIT_PREFIX / lease_bundle | declare | end | note_helper |
#        held_works | _job_log
# AGENT_HEADER_END -->
"""The writing guard's declarations and helpers (inference.db).

A list run (jobs/make_set) declares at its begin and ends the declaration
when every prompt is written, at the owner's Pause and when its job ends. The
gateway records each engine bundle it serves that unit while the declaration
lives. A declaration whose process is gone counts for nothing — the broker
checks the identity when it reads.

Its job's log (``<jobs dir>/<job>.log``, the unit's stdout/stderr) gets one
line per event, from whichever process makes it: the job (declared, ended)
or okuro-gpu's gateway (a helper recorded). Only a log the runner opened is
written to (an O_APPEND line; never a new file).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger("okuro.inference.writing_guard")

SCHEMA = """
CREATE TABLE IF NOT EXISTS writing_units (
    unit        TEXT PRIMARY KEY,
    pid         INTEGER NOT NULL,
    start_ticks INTEGER NOT NULL,
    job         TEXT NOT NULL DEFAULT '',
    run         TEXT NOT NULL DEFAULT '',
    since       REAL NOT NULL
);
-- the models a writing unit writes with (its writer, its judge): durable (an
-- okuro-gpu restart keeps them) and exact (no ring of recent askers to fall
-- out of). Tied to the declaring process: a later holder of the unit starts
-- empty
CREATE TABLE IF NOT EXISTS writing_helpers (
    unit        TEXT NOT NULL,
    pid         INTEGER NOT NULL,
    start_ticks INTEGER NOT NULL,
    model_id    TEXT NOT NULL,
    at          REAL NOT NULL,
    PRIMARY KEY (unit, pid, start_ticks, model_id)
);
"""

#: Model-id prefix of an engine's FIT DRY RUN lease (engine._fit_dry_run:
#: ``fit:<bundle>``, a CUDA context on the cards of a placement) — a lease kind
#: that holds a bundle under another model id. The guard keys on the BUNDLE
#: (:func:`lease_bundle`), whatever lease kind carries it.
FIT_PREFIX = "fit:"


def lease_bundle(model_id) -> str:
    """The engine bundle a lease's model id holds or loads: the id itself
    (an engine start, a warm-up, a ready wait, an adopted engine), or the
    bundle of its fit dry run (``fit:<bundle>``)."""
    m = str(model_id or "")
    return m[len(FIT_PREFIX):] if m.startswith(FIT_PREFIX) else m


def _ledger(db_path) -> Path:
    if db_path is not None:
        return Path(db_path)
    from okuro.inference.broker import _default_db_path    # ONE default ledger path

    return _default_db_path()


def _connect(db_path) -> sqlite3.Connection:
    con = sqlite3.connect(str(_ledger(db_path)), isolation_level=None, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=10000")
    return con


def _job_log(job, text: str) -> None:
    """One line ``<UTC time> writing guard: <text>`` appended to job ``job``'s
    own log, the moment it happens (S2: the guard's events were saved
    nowhere — 2026-11-23, the job's journal had 4 lines, its log 1). Only an
    existing log (the runner opens it at the launch); no job, no file, no
    write. Never raises."""
    job = str(job or "")
    if not job or job == "local" or "/" in job:
        return
    try:
        from okuro.jobs.store import jobs_dir

        path = jobs_dir() / f"{job}.log"
        if not path.is_file():
            return
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} writing guard: {text}\n")
    except Exception:  # noqa: BLE001 — a lost log line never touches the guard
        log.debug("writing guard: job %s log not written", job, exc_info=True)


def _ticks_of(pid: int) -> Optional[int]:
    from okuro.inference.proc_signal import proc_stat

    got = proc_stat(int(pid))
    return int(got[1]) if got else None


def _wake(db_path) -> None:
    """Every GPU waiter looks again now — through the broker's ONE wake seam."""
    try:
        from okuro.inference.broker import Broker

        Broker(_ledger(db_path))._signal_wake()
    except Exception:  # noqa: BLE001 — a missed wake costs one poll, nothing more
        log.debug("writing guard: waiters not woken", exc_info=True)


def declare(unit: str, *, db_path=None, pid: Optional[int] = None,
            ticks: Optional[int] = None, job: str = "", run: str = "") -> bool:
    """"Unit ``unit`` writes prompts" — until :func:`end`. Owned by the process
    ``pid`` (default this one) by pid + start ``ticks`` (default read from
    /proc now); helpers recorded for an earlier holder of the unit go. False
    (nothing declared) when the identity cannot be read — an unknown
    identity is never "alive"."""
    pid = int(pid or os.getpid())
    if not ticks:
        ticks = _ticks_of(pid)
    if not unit or not ticks:
        return False
    con = _connect(db_path)
    try:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT OR REPLACE INTO writing_units (unit, pid, start_ticks, job, run, since) "
                    "VALUES (?,?,?,?,?,?)",
                    (str(unit), pid, int(ticks), str(job or ""), str(run or ""), time.time()))
        con.execute("DELETE FROM writing_helpers WHERE unit=? AND NOT (pid=? AND start_ticks=?)",
                    (str(unit), pid, int(ticks)))
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        con.close()
    log.info("writing guard: %s writes prompts (pid %s%s) — its own loads never unload the "
             "models it writes with until it is done", unit, pid, f", run {run}" if run else "")
    _job_log(job, f"{unit} writes prompts (pid {pid}{f', run {run}' if run else ''}) — its own "
                  f"pictures never unload the models it writes with until every prompt is written")
    return True


def end(unit: str, *, db_path=None, pid: Optional[int] = None, keep_helpers: bool = False,
        job: str = "") -> bool:
    """The unit's writing is over (or paused, or its job ends): the declaration
    ``pid`` (default this process) made goes and every GPU waiter looks again
    now. Its helper rows — this holder's, pid + start ticks — go with it (S1,
    owner 2026-11-23: they outlived their job with a dead pid), also when no
    declaration is left (the job's end after a Pause). ``keep_helpers`` (the
    Pause): they stay for the same process — a Pause lifted in its unit is
    protected again at once (the gateway records a model once per process).
    ``job``: whose log gets the line (default: the declaration's job). True
    when a declaration ended."""
    pid = int(pid or os.getpid())
    gone = dropped = 0
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT start_ticks, job FROM writing_units WHERE unit=? AND pid=?",
                          (str(unit), pid)).fetchone()
        gone = con.execute("DELETE FROM writing_units WHERE unit=? AND pid=?",
                           (str(unit), pid)).rowcount
        if not keep_helpers:
            ticks = int(row["start_ticks"]) if row is not None else _ticks_of(pid)
            if ticks:
                dropped = con.execute("DELETE FROM writing_helpers WHERE unit=? AND pid=? "
                                      "AND start_ticks=?", (str(unit), pid, ticks)).rowcount
        con.execute("COMMIT")
        job = job or (str(row["job"] or "") if row is not None else "")
    except sqlite3.OperationalError:          # a ledger from before the guard
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        gone = dropped = 0
    finally:
        con.close()
    if gone:
        log.info("writing guard: %s is done writing (pid %s)", unit, pid)
        _wake(db_path)
    if gone or dropped:
        what = ("paused — its helper records stay for this process" if keep_helpers
                else f"{dropped} helper record(s) dropped")
        _job_log(job, (f"{unit} is done writing (pid {pid}); " if gone
                       else f"{unit} (pid {pid}): ") + what)
    return bool(gone)


def note_helper(unit: str, pid: int, ticks: int, model_id: str, *, db_path=None) -> bool:
    """Record ``model_id`` (its bundle) as one the declaration of ``unit`` by
    ``pid`` + ``ticks`` writes with — the gateway served it to that unit while
    the broker read the declaration as live. Idempotent. True when recorded
    (or recorded already)."""
    if not unit or not model_id or not pid or not ticks:
        return False
    job = ""
    con = _connect(db_path)
    try:
        new = con.execute("INSERT OR IGNORE INTO writing_helpers (unit, pid, start_ticks, "
                          "model_id, at) VALUES (?,?,?,?,?)",
                          (str(unit), int(pid), int(ticks), lease_bundle(model_id),
                           time.time())).rowcount
        if new:
            row = con.execute("SELECT job FROM writing_units WHERE unit=? AND pid=? AND "
                              "start_ticks=?", (str(unit), int(pid), int(ticks))).fetchone()
            job = str(row["job"] or "") if row is not None else ""
    except sqlite3.OperationalError:          # a ledger from before the guard
        return False
    finally:
        con.close()
    if new:
        _job_log(job, f"{lease_bundle(model_id)} is a model {unit} writes with — not unloaded "
                      f"for its own pictures until every prompt is written")
    return True


def held_works(works, *, db_path=None, now: Optional[float] = None) -> set:
    """Which of ``works`` (a load's work id: a Make job's id) wait NOW because
    only their own run's writing keeps them out — the GPU owner's queue row of
    that load carries the TYPED code wait_reason.GPU_WRITING (Broker._round,
    F1), refreshed within the broker's stale bar (a row a dead owner left is
    no hold). Read-only; no ledger, or one from before F1, holds nothing.
    Never raises."""
    ids = sorted({str(w) for w in works or () if w})
    if not ids:
        return set()
    from okuro.inference.wait_reason import GPU_WRITING

    try:
        from okuro.inference.broker import _TICKET_STALE_S

        path = _ledger(db_path)
        if not path.exists():                 # never create a ledger to read it
            return set()
        con = sqlite3.connect(str(path), timeout=2)
        try:
            q = ",".join("?" * len(ids))
            rows = con.execute(f"SELECT work FROM lease_queue WHERE wait=? AND work IN ({q}) "
                               "AND seen_at >= ?",
                               (GPU_WRITING, *ids,
                                float(time.time() if now is None else now) - _TICKET_STALE_S))
            return {str(r[0]) for r in rows.fetchall()}
        finally:
            con.close()
    except Exception:  # noqa: BLE001 — unreadable: nothing is held (the slice waits, as before)
        log.debug("writing guard: held works not read", exc_info=True)
        return set()


__all__ = ["FIT_PREFIX", "SCHEMA", "declare", "end", "held_works", "lease_bundle",
           "note_helper"]
