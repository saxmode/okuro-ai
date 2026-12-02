# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Hard bound on the paid AI calls a background job can make — per run, after provider failures, and per day — counted in attempts before the spawn.
# index: imports | limits | class _Run | run_scope / bind_process_run | budget_scope / spawn_tags | def _ledger | def admit | def settle | def calls_today | def refused | def exhausted
# AGENT_HEADER_END -->
"""Background spend guard — the bridge refuses what a background job may not spend.

WHY. okuro 3.1.1 let background jobs spend the install's AI subscription with
no bound: cortex enriched every file of a backlog in one tick, the model-card
digest counted only its SUCCESSES against its daily budget, and both kept
calling a provider that answered "usage limit reached". Each job had its own
budget, and each budget had its own hole. A bound that every job has to get
right is a bound that one job will get wrong — so the bound lives here, in the
one function every background call goes through, and no job can opt out.

WHAT COUNTS AS BACKGROUND. A call attributed to a daemon task: the task bound to
this process by ``okuro.daemon.run_task`` (one process per run), or the
caller set by ``tracker.attributed_to`` on the current thread. Calls a person
starts — a chat, an orchestrator task, an MCP tool — carry no daemon task and
are never limited here. Calls to the local gateway cost nothing and are never
counted.

THE LIMITS. Every one counts ATTEMPTS and is taken BEFORE the spawn, so a call
that fails, times out or returns garbage still counts:

  per run   MAX_CALLS_PER_RUN paid calls in one run of one job
  failing   after MAX_FAILURES_PER_RUN failed calls, the run makes no more —
            a provider that said "limit reached" is not asked again
  per day   ``calls_per_task_per_day`` per job (``per_task.<job>`` overrides
            it for one job) and ``calls_per_day`` for all
            background jobs together, persisted in
            ``~/.okuro/bridge/background_spend.db`` (UTC day)

The daily limits are settings (bridge config ``background_budget``); the run
limits are not — they are the same numbers the release spend gate checks
(``okuro.release.spend_check`` R3/R4). A refused call is returned as a failed
call with ``budget_refused: True``; the job's work waits for its next run.

WHAT A JOB DOES WITH A REFUSAL. It is DEFERRED work, never a failure: the
bound working, not the provider breaking. And it is final for the run — every
limit only grows within a run (and a UTC day), so once one call is refused,
every later one is too. A job that loops over items asks :func:`exhausted`
before each one and stops; a reply it already got is tested with
:func:`refused` and counted as deferred
(``okuro.system.job_status.finish(deferred=)``), so the bell never reports a
budget doing its job as a broken task (2026-10-13: distill-pipeline "137 of
161 sessions failed", maintenance looping on refusals into its timeout).

A SHARED SERVICE HAS ITS OWN BUDGET LINE. Some calls are made for a service a
job only triggers — the owner's phone words (``okuro.notify.humanize``) are
written whichever job raised the notice. :func:`budget_scope` counts those
calls on the service's own line (its own daily ``per_task.<line>`` limit and
its own per-run counters, shared by every call the service makes inside one
run of the job), so the job's budget and its counters stay untouched. A call
outside any background run still gets the line: the service is bounded
wherever it is called from.

WHICH LINE A CALL WAS COUNTED ON is handed to the spawned CLI as
``OKURO_BRIDGE_BUDGET`` (and ``OKURO_BRIDGE_ITEM``, what the call is about,
when the scope names one) — :func:`spawn_tags`, applied by
``okuro.bridge.executor._spawn_env``. A process listing then shows which okuro
job started a running CLI, and the release spend gate's fake CLIs charge each
call to the line that paid for it.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("okuro.bridge.spend_guard")

#: Paid calls one run of one background job may make (spend gate R3).
MAX_CALLS_PER_RUN = 20
#: Failed calls after which a run stops calling (spend gate R4).
MAX_FAILURES_PER_RUN = 2
#: Default daily limits; bridge config ``background_budget`` overrides them.
CALLS_PER_TASK_PER_DAY = 100
CALLS_PER_DAY = 300

LEDGER_NAME = "background_spend.db"


class _Run:
    """Counters of one run of one background job."""

    def __init__(self, task: str) -> None:
        self.task = task
        self.calls = 0
        self.failures = 0
        #: why the first call was refused — every later one is refused too
        self.stop: Optional[str] = None
        self.refused = 0
        self.lock = threading.Lock()
        #: budget lines of shared services used inside this run (budget_scope)
        self.lines: dict[str, "_Run"] = {}


# One run per ``attributed_to`` context (the daemon's in-process path) …
_run: ContextVar[Optional[_Run]] = ContextVar("okuro_bridge_spend_run", default=None)
# … and one per process for ``run_task``, so threads a handler starts — which do
# not inherit ContextVars — still count against the same run.
_process_run: Optional[_Run] = None


def bind_process_run(task: str) -> None:
    """Make every call in this process part of one run of *task*. Called by
    ``okuro.daemon.run_task``, which runs exactly one job per process."""
    global _process_run
    _process_run = _Run(task)


@contextmanager
def run_scope(task: str):
    """One run of *task* on this thread. Reuses the process run when the
    process is bound to the same task, so a run is never counted twice."""
    run = _process_run if (_process_run and _process_run.task == task) else _Run(task)
    token = _run.set(run)
    try:
        yield run
    finally:
        _run.reset(token)


def current_run() -> Optional[_Run]:
    return _run.get() or _process_run


# What the calls in a budget_scope are about (one notice, one item) — a tag for
# the spawned CLI, never part of the bound.
_item: ContextVar[str] = ContextVar("okuro_bridge_spend_item", default="")


@contextmanager
def budget_scope(line: str, item: str = ""):
    """Count the calls made in this block on the budget *line* of a shared
    service, not on the job that happens to call it.

    Inside a background run the line's counters live as long as that run: every
    use of the service in one run shares one per-run bound (calls, failures),
    so a job raising ten notices while the provider fails still makes at most
    MAX_FAILURES_PER_RUN failed calls for them. Outside a run each block is its
    own run. The daily limit is ``per_task.<line>`` either way.
    """
    parent = current_run()
    if parent is None:
        run = _Run(line)
    elif parent.task == line:
        run = parent
    else:
        with parent.lock:
            run = parent.lines.setdefault(line, _Run(line))
    token, item_token = _run.set(run), _item.set(str(item or ""))
    try:
        yield run
    finally:
        _item.reset(item_token)
        _run.reset(token)


#: The environment names :func:`spawn_tags` sets.
SPAWN_TAGS = ("OKURO_BRIDGE_BUDGET", "OKURO_BRIDGE_ITEM")


def spawn_tags() -> dict[str, str]:
    """Environment for a spawned provider CLI: the budget line its call is
    counted on, and the item when a :func:`budget_scope` names one. Empty
    outside a background run."""
    run = current_run()
    if run is None:
        return {}
    tags = {"OKURO_BRIDGE_BUDGET": run.task}
    if _item.get():
        tags["OKURO_BRIDGE_ITEM"] = _item.get()
    return tags


def _limits(task: str) -> tuple[int, int]:
    """(per-task, all-jobs) daily limits for *task*. ``per_task.<task>``
    overrides ``calls_per_task_per_day`` for that one job, so one busy job
    can get more without raising every other job with it."""
    try:
        from .config import load_config

        cfg = load_config().get("background_budget") or {}
    except Exception:  # noqa: BLE001 — a broken config must not lift the bound
        cfg = {}

    def _int(src: dict, key: str, default: int) -> int:
        try:
            v = int(src.get(key, default))
            return v if v >= 0 else default
        except (TypeError, ValueError, AttributeError):
            return default

    per_task = _int(cfg, "calls_per_task_per_day", CALLS_PER_TASK_PER_DAY)
    overrides = cfg.get("per_task")
    if isinstance(overrides, dict):
        per_task = _int(overrides, task, per_task)
    return per_task, _int(cfg, "calls_per_day", CALLS_PER_DAY)


def _ledger() -> sqlite3.Connection:
    from okuro.db.engine import okuro_home

    path = okuro_home() / "bridge" / LEDGER_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.execute("CREATE TABLE IF NOT EXISTS spend (day TEXT NOT NULL, task TEXT NOT NULL, "
                 "calls INTEGER NOT NULL DEFAULT 0, refused INTEGER NOT NULL DEFAULT 0, "
                 "PRIMARY KEY (day, task))")
    return conn


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def admit(provider_id: str, *, local: bool) -> Optional[str]:
    """Count one paid background call before it spawns. Returns ``None`` when
    it may run, else the reason it may not. Calls outside a background run
    and local calls are always admitted and never counted."""
    run = current_run()
    if run is None or local:
        return None
    with run.lock:
        if run.failures >= MAX_FAILURES_PER_RUN:
            reason = (f"{run.failures} failed AI calls in this run of {run.task}; "
                      "it stops calling until its next run")
        elif run.calls >= MAX_CALLS_PER_RUN:
            reason = (f"{run.task} made {run.calls} AI calls in this run (limit "
                      f"{MAX_CALLS_PER_RUN}); the rest waits for its next run")
        else:
            reason = _admit_today(run.task)
        if reason is None:
            run.calls += 1
        else:
            run.refused += 1
            run.stop = run.stop or reason
    if reason:
        log.warning("background spend guard refused a %s call: %s", provider_id, reason)
        return f"background spend guard: {reason}"
    return None


def _admit_today(task: str) -> Optional[str]:
    per_task, total = _limits(task)
    day = _today()
    try:
        conn = _ledger()
    except (OSError, sqlite3.Error) as exc:
        # No ledger = no proof of today's count. Refuse rather than spend blind.
        return f"spend ledger unavailable ({exc})"
    try:
        conn.execute("BEGIN IMMEDIATE")
        mine = conn.execute("SELECT calls FROM spend WHERE day = ? AND task = ?",
                            (day, task)).fetchone()
        mine = mine[0] if mine else 0
        everyone = conn.execute("SELECT COALESCE(SUM(calls), 0) FROM spend WHERE day = ?",
                                (day,)).fetchone()[0]
        if mine >= per_task:
            reason = (f"{task} reached its {per_task} AI calls for today "
                      f"(~/.okuro/config.yaml inference.background_budget.per_task.{task})")
        elif everyone >= total:
            reason = (f"background jobs reached {total} AI calls for today "
                      "(~/.okuro/config.yaml inference.background_budget.calls_per_day)")
        else:
            reason = None
        col = "refused" if reason else "calls"
        conn.execute(f"INSERT INTO spend (day, task, {col}) VALUES (?, ?, 1) "
                     f"ON CONFLICT(day, task) DO UPDATE SET {col} = {col} + 1", (day, task))
        conn.execute("COMMIT")
        return reason
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return f"spend ledger unavailable ({exc})"
    finally:
        conn.close()


def settle(result: dict) -> None:
    """Record how an admitted call ended: a failure counts toward the run's
    failure limit."""
    run = current_run()
    if run is None or result.get("success"):
        return
    with run.lock:
        run.failures += 1


def calls_today(task: str) -> int:
    """Paid background calls *task* made today (attempts, failures included)."""
    try:
        conn = _ledger()
    except (OSError, sqlite3.Error):
        return 0
    try:
        row = conn.execute("SELECT calls FROM spend WHERE day = ? AND task = ?",
                           (_today(), task)).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def refused(result: object) -> bool:
    """Was this bridge reply refused by the guard — deferred work, not a failure?"""
    return isinstance(result, dict) and bool(result.get("budget_refused"))


def exhausted() -> Optional[str]:
    """Why the current background run can make no more paid calls, else None.

    Set by the run's first refusal and final for the run. ``None`` outside a
    background run — a person's calls are never limited here. A job looping
    over items checks this before each one and leaves the rest for its next
    run instead of collecting refusals.
    """
    run = current_run()
    return run.stop if run is not None else None


__all__ = ["MAX_CALLS_PER_RUN", "MAX_FAILURES_PER_RUN", "CALLS_PER_TASK_PER_DAY",
           "CALLS_PER_DAY", "admit", "settle", "calls_today", "run_scope",
           "bind_process_run", "budget_scope", "current_run", "refused", "exhausted",
           "spawn_tags", "SPAWN_TAGS"]
