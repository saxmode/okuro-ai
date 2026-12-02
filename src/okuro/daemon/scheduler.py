# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: DaemonScheduler — asyncio event loop that fires tasks on cron schedules.
# index: imports | class DaemonScheduler | def running_handlers
# AGENT_HEADER_END -->
"""DaemonScheduler — asyncio event loop that fires tasks on cron schedules."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import yaml
from croniter import croniter

from okuro.bridge.tracker import attributed_to
from okuro.bridge.spend_guard import run_scope
from okuro.db.engine import okuro_home
from okuro.system.job_status import (
    EXIT_SKIPPED, JobPartial, JobSkipped, carried_keys, noop_reason,
)

from .registry import DaemonTask, get_all_tasks

log = logging.getLogger(__name__)

# After SIGTERM to a timed-out run's process group, how long it gets to unwind
# before SIGKILL.
KILL_GRACE_S = 10.0

# For an in-process run, how often the timeout exception is re-raised into a
# handler that is blocked in a C call and has not seen it yet.
_INTERRUPT_RETRY_S = 1.0


class TaskTimeout(BaseException):
    """Raised into an in-process handler that overran its timeout.

    A BaseException so a handler's own ``except Exception`` cannot swallow it.
    """


# ---------------------------------------------------------------------------
# Run record — ~/.okuro/daemon/state.yaml
# ---------------------------------------------------------------------------
# Before this, the only run history was the journal ("[x] completed in Ns"),
# and a run that never ended wrote nothing at all: a 10.5 h cortex hang showed
# up as 136 "still running — skipping this tick" warnings and no failure.
#
#   last_runs: {task_id: ISO start of the last FINISHED run}  — /api/schedules
#                                                               `last_run`
#   runs:      {task_id: {status: ok|noop|failed|timeout|skipped|partial,
#               started_at, finished_at, duration_s, timeout_seconds,
#               exit_code, error, reason, consecutive_failures,
#               consecutive_timeouts, consecutive_skips, deferred, measured,
#               done, failed}}
#               okuro.system.job_status: `skipped` = the handler raised
#               JobSkipped, `partial` = JobPartial (some items failed; `done`
#               / `failed` are its counts), `noop` = it returned noop();
#               `reason` says why. A partial run counts toward
#               consecutive_skips: both mean the work did not get done
#               `deferred` = what a budgeted handler left for its next run —
#               the "deferred" value of the dict it returned (cortex:
#               {roots, files, header_reindex}); absent when it reported none
#               `measured` = the numbers the run measured and acted on (the
#               "measured" value of its dict; db-vacuum: slack, path, chunks)
#   running:   {task_id: {started_at, deadline}} — a deadline in the past
#               means the enforcement itself is broken
#
# Written atomically (tmp + rename) under one lock: worker threads finish
# concurrently, and the web API reads the file from another process.

_state_lock = threading.Lock()


def state_path() -> Path:
    return okuro_home() / "daemon" / "state.yaml"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def read_state() -> dict:
    try:
        data = yaml.safe_load(state_path().read_text()) or {}
    except FileNotFoundError:
        return {}
    except Exception as exc:  # a corrupt record must never stop the scheduler
        log.warning("daemon state %s unreadable (%s) — starting fresh", state_path(), exc)
        return {}
    return data if isinstance(data, dict) else {}


def _update_state(mutate: Callable[[dict], None]) -> None:
    with _state_lock:
        try:
            data = read_state()
            for key in ("last_runs", "runs", "running"):
                if not isinstance(data.get(key), dict):
                    data[key] = {}
            mutate(data)
            path = state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".yaml.tmp")
            tmp.write_text(yaml.safe_dump(data, sort_keys=True))
            os.replace(tmp, path)
        except Exception as exc:  # bookkeeping must never fail a run
            log.warning("daemon state write failed: %s", exc)


def _record_start(task: DaemonTask, started: float) -> None:
    def mutate(data: dict) -> None:
        data["running"][task.id] = {
            "started_at": _iso(started),
            "deadline": _iso(started + task.timeout_seconds),
        }
    _update_state(mutate)


def _record_finish(
    task: DaemonTask,
    started: float,
    finished: float,
    status: str,
    exit_code: Optional[int],
    error: Optional[str],
    carried: Optional[dict] = None,
) -> None:
    # For skipped/noop the third slot of a run's outcome is its REASON, not
    # an error.
    reason = error if status in ("skipped", "partial", "noop") else None
    not_done = status in ("skipped", "partial")
    if reason is not None:
        error = None

    def mutate(data: dict) -> None:
        data["running"].pop(task.id, None)
        prev = data["runs"].get(task.id) or {}
        failures = prev.get("consecutive_failures", 0) if isinstance(prev, dict) else 0
        timeouts = prev.get("consecutive_timeouts", 0) if isinstance(prev, dict) else 0
        skips = prev.get("consecutive_skips", 0) if isinstance(prev, dict) else 0
        data["runs"][task.id] = {
            "status": status,
            "started_at": _iso(started),
            "finished_at": _iso(finished),
            "duration_s": round(finished - started, 1),
            "timeout_seconds": task.timeout_seconds,
            "exit_code": exit_code,
            "error": error,
            "reason": reason,
            # A skip is neither a success nor a failure: it leaves the
            # failure streak as it was and counts its own.
            "consecutive_failures": (failures if not_done
                                     else 0 if status in ("ok", "noop") else failures + 1),
            "consecutive_timeouts": timeouts + 1 if status == "timeout" else 0,
            "consecutive_skips": skips + 1 if not_done else 0,
        }
        for key, value in (carried or {}).items():
            data["runs"][task.id][key] = value
        data["last_runs"][task.id] = _iso(started)
    _update_state(mutate)


def _clear_running() -> None:
    """Drop `running` entries left by a previous process — they died with it."""
    _update_state(lambda data: data["running"].clear())


def _okuro_src() -> str:
    """The directory the daemon imported okuro from.

    A child must run the same tree as its daemon. The venv's editable install
    points at the main checkout, so without this a daemon started from a
    worktree (or a test run from one) would run its tasks from another tree.
    """
    import okuro
    return str(Path(okuro.__file__).resolve().parent.parent)


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM the run's whole process group, SIGKILL after the grace, reap.

    Windows has no process groups, no ``os.killpg`` and no ``signal.SIGKILL``
    (``start_new_session`` is ignored there): the run's process TREE is ended
    instead, terminate first and kill after the same grace.
    """
    if not hasattr(os, "killpg"):
        _kill_tree(proc)
        return
    for sig, grace in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=grace)
            if sig == signal.SIGTERM:
                # The leader is gone; anything it left in the group goes too.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            return
        except subprocess.TimeoutExpired:
            continue


def _kill_tree(proc: subprocess.Popen) -> None:
    """End ``proc`` and every process below it — the no-process-group path (Windows)."""
    import psutil

    try:
        root = psutil.Process(proc.pid)
        tree = root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        tree = []
    for p in tree:
        with contextlib.suppress(psutil.NoSuchProcess):
            p.terminate()
    _gone, alive = psutil.wait_procs(tree, timeout=KILL_GRACE_S)
    for p in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            p.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=KILL_GRACE_S)


# The process's live scheduler. `_run()` builds one DaemonScheduler and the MCP
# HTTP server runs as a sibling supervised task, so /health has no reference to
# it — which is why "is a cron task executing right now?" was unanswerable, and
# why a restart was a coin flip (cortex alone runs ~68% of every 5-min window).
# One scheduler per process, so a module global is the honest shape; the last
# one constructed wins, which in tests means the one under test.
_active_scheduler: Optional["DaemonScheduler"] = None


def running_handlers() -> list[str]:
    """Task ids executing right now. Empty means the scheduler is idle.

    Reads the overlap guard the scheduler already maintains — set before the
    handler runs and cleared in a finally — so it needs no extra bookkeeping to
    stay true.
    """
    scheduler = _active_scheduler
    if scheduler is None:
        return []
    return sorted(tid for tid, busy in scheduler._running.items() if busy)


class DaemonScheduler:
    """Run registered tasks on their cron schedules inside an asyncio loop.

    * Tasks run in a :class:`ThreadPoolExecutor` so they can do blocking I/O
      without stalling the scheduler.
    * Each run is a child process (``okuro.daemon.run_task``) in its own
      session, waited on with the task's ``timeout_seconds``; on overrun the
      whole process group is killed and the run recorded as ``timeout``.
      ``in_process`` tasks run on the worker thread itself instead.
    * If a task is still running when its next fire time arrives, the
      execution is **skipped** (overlap guard).
    * Graceful shutdown via :meth:`stop` or SIGTERM/SIGINT.
    """

    def __init__(self, max_workers: int = 4) -> None:
        self.tasks: list[DaemonTask] = []
        self.next_runs: dict[str, float] = {}  # task_id → epoch
        self._running: dict[str, bool] = {}  # overlap guard
        self._carried: dict[str, dict] = {}  # job_status.CARRIED_KEYS of a run
        self._pool = ThreadPoolExecutor(max_workers=max_workers)
        self._stop_event: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # Set by stop() BEFORE the pool shuts down. Every submit goes through
        # _submit, which checks it: a rerun asked for by a run the stop just
        # killed, a watcher request or a cron fire after the stop is dropped
        # instead of reaching the shut-down pool (8 of 32 daemon stops logged
        # "cannot schedule new futures after shutdown", 2026-11-23..29).
        self._stopping = False
        # Tasks asked for (request_run) while a run of them was in progress:
        # run once more right after it, so the request is never lost.
        self._rerun: set[str] = set()
        global _active_scheduler
        _active_scheduler = self

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Load tasks from registry and compute initial next-run times."""
        self.tasks = [t for t in get_all_tasks() if t.enabled]
        _clear_running()
        now = datetime.now(timezone.utc)
        for task in self.tasks:
            cron = croniter(task.cron, now)
            self.next_runs[task.id] = cron.get_next(float)
            self._running[task.id] = False
        log.info(
            "Loaded %d enabled tasks: %s",
            len(self.tasks),
            ", ".join(t.id for t in self.tasks),
        )

    def reload(self) -> None:
        """Re-read the registry and apply changes without dropping live timers.

        Invoked on the event-loop thread (from the SIGHUP handler), so mutating
        ``self.tasks`` / ``self.next_runs`` here is safe — the run loop reads
        them on the same thread between ticks.

        * Tasks whose cron is unchanged keep their existing next-run time.
        * New tasks, or tasks whose cron changed, get a freshly computed
          next-run.
        * Tasks that were removed or newly disabled are dropped.
        """
        old_cron = {t.id: t.cron for t in self.tasks}
        new_tasks = [t for t in get_all_tasks() if t.enabled]
        new_ids = {t.id for t in new_tasks}
        now = datetime.now(timezone.utc)

        # Drop state for tasks that are gone or newly disabled.
        for tid in list(self.next_runs):
            if tid not in new_ids:
                self.next_runs.pop(tid, None)
                self._running.pop(tid, None)

        for task in new_tasks:
            if task.id not in self.next_runs or old_cron.get(task.id) != task.cron:
                self.next_runs[task.id] = croniter(task.cron, now).get_next(float)
            self._running.setdefault(task.id, False)

        self.tasks = new_tasks
        log.info(
            "Reloaded %d enabled tasks: %s",
            len(self.tasks),
            ", ".join(t.id for t in self.tasks),
        )

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def request_run(self, task_id: str) -> bool:
        """Run ``task_id`` now, from any thread (the cortex watcher asks after
        a burst of edits). A run already in progress is followed by exactly one
        more, never overlapped. False when the loop is not running."""
        loop = self._loop
        if self._stopping or loop is None or loop.is_closed():
            return False
        loop.call_soon_threadsafe(self._start_requested, task_id)
        return True

    def _start_requested(self, task_id: str) -> None:
        """On the loop thread: start the run, or queue one rerun."""
        if self._stopping:
            return  # queued before the stop, landed after it
        task = next((t for t in self.tasks if t.id == task_id), None)
        if task is None:
            return
        if self._running.get(task_id):
            self._rerun.add(task_id)
            return
        # Claimed here, on the loop thread, so a cron fire in the same loop
        # iteration sees it running and skips instead of starting a twin.
        self._running[task_id] = True
        self._submit(task)

    def _submit(self, task: DaemonTask) -> None:
        """Start ``task`` on the pool — the one submit path, so none of them
        can reach the pool after :meth:`stop` shut it down."""
        if self._stopping:
            log.debug("[%s] not started: the scheduler is stopping", task.id)
            return
        asyncio.get_running_loop().run_in_executor(self._pool, self._run_task_sync, task)

    async def run(self) -> None:
        """Main scheduler loop — runs until :meth:`stop` is called."""
        self._stop_event = asyncio.Event()
        self._loop = asyncio.get_running_loop()

        if self._stopping:
            return  # stop() came before the loop started

        # Fire run_on_startup tasks immediately
        for task in self.tasks:
            if task.run_on_startup:
                log.info("[%s] run_on_startup triggered", task.id)
                self._submit(task)

        while not self._stop_event.is_set() and not self._stopping:
            now = time.time()

            for task in self.tasks:
                fire_at = self.next_runs.get(task.id)
                if fire_at is None or now < fire_at:
                    continue

                # Advance the next-run time regardless of skip/execute
                cron = croniter(task.cron, datetime.fromtimestamp(fire_at, tz=timezone.utc))
                self.next_runs[task.id] = cron.get_next(float)

                if self._running.get(task.id):
                    log.warning("[%s] still running — skipping this tick", task.id)
                    continue

                self._submit(task)

            # Sleep until the nearest next-run (capped at 30s for responsiveness)
            if self.next_runs:
                nearest = min(self.next_runs.values())
                sleep_for = max(0.5, min(nearest - time.time(), 30.0))
            else:
                sleep_for = 30.0

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass  # normal — just means the sleep period elapsed

    # ------------------------------------------------------------------
    # Task execution (runs in thread pool)
    # ------------------------------------------------------------------

    def _run_task_sync(self, task: DaemonTask) -> None:
        """Execute one run inside a worker thread, enforcing its timeout."""
        self._running[task.id] = True
        started = time.time()
        t0 = time.monotonic()
        status, exit_code, error = "failed", None, None
        self._carried.pop(task.id, None)
        _record_start(task, started)
        try:
            log.info("[%s] executing %s", task.id, task.handler)
            if task.in_process:
                status, error = self._run_in_process(task)
            else:
                status, exit_code, error = self._run_in_child(task)
            elapsed = time.monotonic() - t0
            if status == "ok":
                log.info("[%s] completed in %.1fs", task.id, elapsed)
            elif status == "noop":
                log.info("[%s] nothing to do (%.1fs): %s", task.id, elapsed, error)
            elif status in ("skipped", "partial"):
                log.warning("[%s] %s after %.1fs: %s",
                            task.id, status.upper(), elapsed, error)
            elif status == "timeout":
                log.error(
                    "[%s] TIMED OUT after %.1fs (timeout %ds) — run killed, "
                    "recorded as timeout in %s",
                    task.id, elapsed, task.timeout_seconds, state_path(),
                )
            else:
                log.error("[%s] failed after %.1fs: %s", task.id, elapsed, error)
        except TaskTimeout:
            # Delivered just outside the handler's own try — still its overrun.
            status = "timeout"
            error = f"exceeded timeout_seconds={task.timeout_seconds}; interrupted"
            log.error("[%s] TIMED OUT (timeout %ds)", task.id, task.timeout_seconds)
        except Exception as exc:
            elapsed = time.monotonic() - t0
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            log.exception("[%s] failed after %.1fs", task.id, elapsed)
        finally:
            _record_finish(task, started, time.time(), status, exit_code, error,
                           self._carried.pop(task.id, None))
            self._running[task.id] = False
            if task.id in self._rerun:
                self._rerun.discard(task.id)
                self.request_run(task.id)

    def _run_in_child(self, task: DaemonTask) -> tuple[str, Optional[int], Optional[str]]:
        """Run the handler in ``okuro.daemon.run_task``; kill it on overrun.

        ``start_new_session`` makes the child a process-group leader, so the
        kill reaches every process the handler spawned into its group (a
        bridge's CLI, a test gate's pytest). Processes that start their own
        session on purpose — orchestrator engines — are left alone, as they
        should be.
        """
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (_okuro_src(), env.get("PYTHONPATH", "")) if p
        )
        # The child writes "<skipped|partial|noop|failed>\t<reason>" here (an exit
        # status cannot carry a reason; partial: "<done>/<failed>\t<reason>").
        fd, outcome_file = tempfile.mkstemp(prefix=f"outcome-{task.id}-", suffix=".txt")
        os.close(fd)
        env["OKURO_TASK_OUTCOME_FILE"] = outcome_file
        # ...and the CARRIED_KEYS of its result (run_task.RESULT_ENV).
        fd, result_file = tempfile.mkstemp(prefix=f"result-{task.id}-", suffix=".json")
        os.close(fd)
        env["OKURO_TASK_RESULT_FILE"] = result_file
        # Its own session puts the child out of reach of the daemon's service
        # stop on launchd, so it is marked for `okuro service stop --all`
        # (lifecycle.find_runs) until it is reaped (report 775e4264, N).
        from okuro.orchestrator import lifecycle

        run_mark = None
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "okuro.daemon.run_task", task.id, task.handler],
                env=env,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            run_mark = lifecycle.mark_daemon_run(proc.pid, task.id)
            try:
                rc = proc.wait(timeout=task.timeout_seconds)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                return (
                    "timeout",
                    proc.returncode,
                    f"exceeded timeout_seconds={task.timeout_seconds}; process group killed",
                )
            self._read_carried(task.id, result_file)
            told, _, reason = Path(outcome_file).read_text(encoding="utf-8").partition("\t")
            if rc == 0:
                if told == "noop":
                    return "noop", 0, reason.strip() or "nothing to do"
                return "ok", 0, None
            if rc == EXIT_SKIPPED:
                if told == "partial":
                    counts, _, reason = reason.partition("\t")
                    self._carry_counts(task.id, counts)
                    return "partial", rc, reason.strip() or "partial (no reason given)"
                return "skipped", rc, reason.strip() or "skipped (no reason given)"
            if told == "failed" and reason.strip():
                return "failed", rc, reason.strip()
            return "failed", rc, f"exit code {rc}"
        finally:
            lifecycle.unmark_daemon_run(run_mark)
            with contextlib.suppress(OSError):
                os.unlink(outcome_file)
            with contextlib.suppress(OSError):
                os.unlink(result_file)

    def _carry_counts(self, task_id: str, counts: str) -> None:
        """Put a partial run's "<done>/<failed>" into its run record."""
        done, _, failed = counts.partition("/")
        with contextlib.suppress(ValueError):
            self._carried.setdefault(task_id, {}).update(
                done=int(done), failed=int(failed))

    def _read_carried(self, task_id: str, result_file: str) -> None:
        try:
            raw = Path(result_file).read_text(encoding="utf-8").strip()
            if raw:
                self._carried[task_id] = carried_keys(json.loads(raw))
        except (OSError, ValueError, AttributeError):
            pass

    def _run_in_process(self, task: DaemonTask) -> tuple[str, Optional[str]]:
        """Run the handler on this thread; raise TaskTimeout into it on overrun.

        The exception lands at the handler's next bytecode. Until it does —
        a handler blocked inside a C call — the slot stays held, so a second
        run can never overlap a first that is still alive.
        """
        handler = self._resolve_handler(task.handler)
        ident = threading.get_ident()
        done = threading.Event()
        fired = threading.Event()
        # Held while raising and while finishing, so the watchdog can never
        # queue an exception after the handler is done.
        gate = threading.Lock()

        def interrupt() -> None:
            if done.wait(task.timeout_seconds):
                return
            fired.set()
            while True:
                with gate:
                    if done.is_set():
                        return
                    ctypes.pythonapi.PyThreadState_SetAsyncExc(
                        ctypes.c_ulong(ident), ctypes.py_object(TaskTimeout)
                    )
                done.wait(_INTERRUPT_RETRY_S)

        watchdog = threading.Thread(
            target=interrupt, name=f"timeout-{task.id}", daemon=True
        )
        watchdog.start()
        skipped: Optional[str] = None
        result = None
        try:
            # attributed_to stamps this task's id onto any bridge call the
            # handler makes (the kind-drift alarm reads it). Entered on the
            # worker thread: a ContextVar set on the loop thread is not copied
            # into the pool.
            with attributed_to(task.id), run_scope(task.id):
                result = handler()
            if carried_keys(result):
                self._carried[task.id] = carried_keys(result)
        except TaskTimeout:
            return "timeout", f"exceeded timeout_seconds={task.timeout_seconds}; interrupted"
        except JobSkipped as exc:
            skipped = str(exc) or "skipped (no reason given)"
            if isinstance(exc, JobPartial):
                self._carry_counts(task.id, f"{exc.done}/{exc.failed}")
        finally:
            # Stop the watchdog and drop an exception it queued but that has
            # not been delivered — it must not fire in the scheduler's own
            # code. One may still land inside this block; retry until clean
            # (``fired`` keeps the verdict).
            while True:
                try:
                    with gate:
                        done.set()
                        ctypes.pythonapi.PyThreadState_SetAsyncExc(
                            ctypes.c_ulong(ident), None
                        )
                    break
                except TaskTimeout:
                    continue
        if fired.is_set():
            return "timeout", f"exceeded timeout_seconds={task.timeout_seconds}"
        if skipped is not None:
            partial = "done" in self._carried.get(task.id, {})
            return ("partial" if partial else "skipped"), skipped
        reason = noop_reason(result)
        if reason is not None:
            return "noop", reason
        return "ok", None

    @staticmethod
    def _resolve_handler(path: str) -> Callable:
        """Import ``"okuro.module.sub:function"`` and return the callable.

        Lazy import — modules are only loaded when the task first fires.
        """
        module_path, _, func_name = path.rpartition(":")
        if not module_path or not func_name:
            raise ValueError(f"Invalid handler path {path!r} — expected 'module:func'")
        mod = importlib.import_module(module_path)
        fn = getattr(mod, func_name)
        if not callable(fn):
            raise TypeError(f"{path!r} resolved to non-callable {type(fn)}")
        return fn

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def stop(self) -> None:
        """Signal the scheduler to exit after the current tick.

        Queued handlers are dropped; a RUNNING handler is not interruptible
        and keeps its worker alive — the daemon's exit deadline bounds that.
        The stopping flag goes up before the pool shuts down, so nothing is
        submitted to it afterwards (see ``_submit``).
        """
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        log.info("Scheduler stop requested")
