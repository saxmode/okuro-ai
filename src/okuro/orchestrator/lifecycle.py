# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B8 — THE door for every end of a run that is not its normal finish.
#   A run whose engine died (an exception in a work loop, a signal, a dead
#   engine a controller found) goes through halt_dead_engine: halted, with a
#   reason saying whether okuro restarts it. An owner stop (cancel) goes
#   through stop_task: stopped, its questions skipped, its machine work
#   stopped, its parts Stopped. Plus the facts the restart path shares: the
#   API boot marker (a part that broke while okuro restarted keeps its try)
#   and the restart-budget reading the feed words "try n of 3" from.
# index: reasons + budget | progress_sig | crash_restarts | halt_dead_engine |
#   claim_stop | kill_engine | find_runs / stop_runs (every run at once:
#   service stop --all, the update's quiesce — task runs, daemon jobs
#   (mark_daemon_run), Keychain helpers; run_label) | stop_task | stop_machine_work |
#   repair_reopened_stops | IN_FLIGHT_PART_STATUSES | api boot marker
#   (mark_api_boot / api_restarted_since)
# AGENT_HEADER_END -->
"""One door for the abnormal ends of a run (system map R5, matrix I02-I04).

Before B8 seven writers ended a run on their own terms. The two work loops
wrote ``failed`` on an exception (never resumed, matrix I02), the exit hook
wrote ``halted`` + ``engine_crash`` (resumed), the API's GET reconciler wrote
``halted`` with no reason (never resumed, I03), the watchdog wrote ``failed``,
and the three cancel branches each wrote their own record and none stopped the
task's machine work (I04). Same fact, five answers.

=====================  ==========================================  ==========
door                   what it writes                              who calls
=====================  ==========================================  ==========
halt_dead_engine       halted + halt_reason + halted_at; parts in  engine
                       flight → failed "task halted…" (the next    loops, exit
                       engine revives them, no try spent);         hook, GET
                       ``.exited`` so only ONE controller (the     reconciler,
                       daemon, 3 tries per progress) restarts it   watchdog,
                                                                   daemon
claim_stop +           a LIVE engine's stop, closed before the     the live
kill_engine            kill: ``.exited``, stopped + cancelled;     cancel
                       then launcher AND engine tree signalled     branch
stop_task              questions skipped; machine work stopped;    every
                       parts in flight → skipped "stopped by       cancel
                       owner"; stopped + halt_reason cancelled;    branch
                       ``.exited``; one ``task_cancelled`` row
=====================  ==========================================  ==========

A stop is final: no task.yaml writer reopens a cancel
(``state._keep_closed_record``), ``--resume`` refuses it, both work loops
leave it (``engine._leave_if_cancelled``), the crash door never halts it for a
restart, and the API start puts back any stop an engine reopened before this
(``repair_reopened_stops``).

``halt_reason`` on a halted run: :data:`CRASH` (okuro restarts it by itself,
``state.is_resumable``) or :data:`RESTARTS_EXHAUSTED` (okuro tried
:data:`RESTART_BUDGET` times at the same point and stopped; the owner
continues it).
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Iterable, Optional

from okuro.orchestrator.state import CRASH_HALT_REASON

logger = logging.getLogger("okuro.orchestrator.lifecycle")

#: An engine died; the daemon restarts the run (``state.is_resumable``).
CRASH = CRASH_HALT_REASON
#: The daemon restarted the run RESTART_BUDGET times without any part
#: finishing in between, and stopped trying. Never restarted by itself.
RESTARTS_EXHAUSTED = "engine_restarts_exhausted"
#: Restarts per progress point (daemon ``reconcile_orphaned_engines``).
RESTART_BUDGET = 3
#: Runs of one part given back without spending a try because okuro
#: restarted under it (engine.handle_failure). Past this a restart failure
#: counts like any other — a deploy loop must not run a part forever.
RESTART_REQUEUE_MAX = 2
#: How long a restarting engine's hand-over lease (held by its launcher)
#: keeps the run alive for every liveness reader. The successor takes it
#: within seconds; if no successor comes the lease ages out.
RESTART_HANDOVER_S = 180.0

#: Part statuses an ended run leaves in flight.
IN_FLIGHT_PART_STATUSES = ("running", "waiting_approval")
#: The error a halt writes on a part it interrupted — the next engine reads
#: it as interrupted, not failed (engine.reconcile_on_startup).
HALT_INTERRUPT_ERROR = "task halted before subtask completed"
#: The note a stop writes on the parts it ended (projection reads the prefix
#: as the part state "Stopped").
STOP_NOTE_PREFIX = "stopped by owner"


# ── the restart budget (one definition for daemon, API and feed) ───────────


def progress_sig(task_dir: Path, status: str) -> str:
    """The progress point a restart is counted against: ``{status}:{parts
    done}``. When it moves, the run advanced and the count starts again."""
    from okuro.orchestrator.yamlfast import yload

    done = 0
    plan = Path(task_dir) / "plan.yaml"
    if plan.is_file():
        try:
            pdata = yload(plan.read_text()) or {}
            for phase in pdata.get("phases") or []:
                for st in phase.get("subtasks") or []:
                    if str(st.get("status") or "").lower() == "done":
                        done += 1
        except Exception:  # noqa: BLE001 — an unreadable plan counts 0 done
            pass
    return f"{status}:{done}"


def crash_restarts(task_dir: Path, status: str) -> Optional[int]:
    """How many times the daemon already restarted the run at its current
    progress point, or None when nothing is recorded."""
    f = Path(task_dir) / ".reconcile.json"
    try:
        state = json.loads(f.read_text()) or {}
    except (OSError, ValueError):
        return None
    if state.get("sig") != progress_sig(task_dir, status):
        return 0
    try:
        return int(state.get("attempts") or 0)
    except (TypeError, ValueError):
        return None


# ── the crash door ─────────────────────────────────────────────────────────


def halt_dead_engine(task_id: str, tasks_dir: Path, *, source: str,
                     reason: str = CRASH, error: str = "",
                     log_type: str = "task_halted_on_exit",
                     from_statuses: Optional[Iterable[str]] = None,
                     from_reason: Optional[str] = None,
                     detail: Optional[dict] = None) -> Optional[dict]:
    """End a run whose engine is gone. Returns the summary, or None when the
    task was not in a state this door may end (then nothing is written).

    Writes only from an engine-driven status (``state.DRIVEN_STATUSES``) by
    default — a parked task has no engine on purpose, a finished one is
    finished. ``from_statuses`` / ``from_reason`` narrow it for the daemon's
    "stopped trying" step (halted + :data:`CRASH` → :data:`RESTARTS_EXHAUSTED`).
    The caller has checked the engine is dead (or is the dying engine).
    """
    from okuro.clock import utc_now_naive
    from okuro.orchestrator.state import (
        DRIVEN_STATUSES, _atomic_write, _locked_task_dir, append_log,
        couple_task_dict, is_cancelled, load_task, mark_engine_exited, update_subtask,
    )
    from okuro.orchestrator.validation import _validate_status_write
    from okuro.orchestrator.yamlfast import yload

    tasks_dir = Path(tasks_dir)
    task_yaml = tasks_dir / task_id / "task.yaml"
    if not task_yaml.exists():
        return None
    allowed = frozenset(DRIVEN_STATUSES if from_statuses is None else from_statuses)
    now = utc_now_naive().isoformat()
    import yaml

    with _locked_task_dir(task_id, tasks_dir):
        with open(task_yaml) as f:
            data = yload(f) or {}
        prior = str(data.get("status") or "")
        if prior not in allowed:
            return None
        # A cancelled run an engine reopened is still the owner's stop: a
        # crash halt (engine_crash) would hand it to the daemon to restart.
        if is_cancelled(data):
            return None
        if from_reason is not None and str(data.get("halt_reason") or "") != from_reason:
            return None
        data.update({"status": "halted", "halt_reason": reason, "halted_at": now})
        couple_task_dict(data)
        _validate_status_write("task", "halted")
        _atomic_write(task_yaml, yaml.dump(data, default_flow_style=False))

    # Parts the dead engine was running: failed with the halt error, which the
    # next engine reads as interrupted and runs again without spending a try.
    reset: list[str] = []
    try:
        task = load_task(task_id, tasks_dir)
        for phase in task.phases:
            for st in phase.subtasks:
                if st.status in IN_FLIGHT_PART_STATUSES:
                    try:
                        update_subtask(task_id, st.id, {
                            "status": "failed",
                            "error": st.error or HALT_INTERRUPT_ERROR,
                        }, tasks_dir)
                        reset.append(st.id)
                    except Exception as exc:  # noqa: BLE001 — one part never blocks the halt
                        logger.warning("[%s] halt: part %s not reset: %r", task_id, st.id, exc)
    except Exception as exc:  # noqa: BLE001 — a plan the model cannot load
        logger.warning("[%s] halt: plan not loadable (%r) — raw reset", task_id, exc)
        reset = _raw_reset_in_flight(tasks_dir / task_id / "plan.yaml")

    # ONE controller restarts a dead run: the daemon (budget RESTART_BUDGET per
    # progress point). Without the sentinel the launcher's respawn loop ran a
    # crashing engine 5 times a minute on top of it.
    mark_engine_exited(task_id, tasks_dir, reason=f"halted:{reason}")
    row = {"type": log_type, "reason": error or "engine exited before terminal status write",
           "halt_reason": reason, "source": source, "prior_status": prior,
           "subtasks_reset": len(reset)}
    if detail:
        row.update(detail)
    try:
        append_log(task_id, row, tasks_dir)
        append_log(task_id, {"type": "orchestrator_state", "state": "idle", "label": ""},
                   tasks_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] halt: log row not written: %r", task_id, exc)
    return {"prior_status": prior, "halt_reason": reason, "halted_at": now,
            "subtasks_reset": reset}


def _raw_reset_in_flight(plan_yaml: Path) -> list[str]:
    """The exit hook's last resort when the plan does not load as a model (a
    hand-written or half-written plan.yaml): the same reset on the raw dict."""
    from okuro.orchestrator.state import atomic_dump_yaml
    from okuro.orchestrator.yamlfast import yload

    reset: list[str] = []
    try:
        plan = yload(plan_yaml.read_text()) or {}
        for phase in plan.get("phases") or []:
            for st in phase.get("subtasks") or []:
                if st.get("status") in IN_FLIGHT_PART_STATUSES:
                    st["status"] = "failed"
                    st["error"] = st.get("error") or HALT_INTERRUPT_ERROR
                    reset.append(str(st.get("id")))
        if reset:
            atomic_dump_yaml(plan_yaml, plan, default_flow_style=False)
    except Exception as exc:  # noqa: BLE001 — the status write already landed
        logger.warning("halt: raw plan reset failed for %s: %r", plan_yaml, exc)
    return reset


# ── the stop door ──────────────────────────────────────────────────────────


def stop_machine_work(task_id: str, tasks_dir: Path, *, note: str) -> list[dict]:
    """Stop every unsettled durable job of the task (job steps and jobs an
    agent started for it). Returns what was stopped: ``[{job_id, kind,
    subtask_id, state}]`` with the state it was in."""
    from okuro.orchestrator import job_step

    try:
        return job_step.stop_jobs(task_id, Path(tasks_dir), note=note)
    except Exception as exc:  # noqa: BLE001 — a stop must still stop the task
        logger.warning("[%s] machine work not stopped: %r", task_id, exc)
        return []


def claim_stop(task_id: str, tasks_dir: Path) -> str:
    """Close the run BEFORE its engine is killed. Returns the status it had.

    The stop door's first half, for a run whose engine is alive: ``.exited``
    first (the launcher reads it the instant the engine dies and ends its
    loop instead of respawning ``--resume``), then the closed record —
    ``stopped`` + ``halt_reason`` cancelled. Whatever runs after this — the
    dying engine's last writes, its exit hook, a respawn that slipped through
    — reads a closed run: ``_refuse_closed_task`` refuses the start and the
    task.yaml writers keep the record (``state._keep_closed_record``).

    Measured 2026-10-12 (task-20261012-104210) with the old order, kill
    first: the launcher saw no sentinel, respawned in 1 s, and the new engine
    read the pre-stop ``active`` and parked the stopped run.
    """
    from okuro.orchestrator.state import (
        CANCEL_HALT_REASON, TASK_STOPPED, mark_engine_exited, update_task_fields,
    )
    from okuro.orchestrator.yamlfast import yload

    tasks_dir = Path(tasks_dir)
    mark_engine_exited(task_id, tasks_dir, reason="stopping")
    try:
        prior = str((yload((tasks_dir / task_id / "task.yaml").read_text()) or {})
                    .get("status") or "")
    except (OSError, ValueError, AttributeError):
        prior = ""
    update_task_fields(task_id, tasks_dir,
                       {"status": TASK_STOPPED, "halt_reason": CANCEL_HALT_REASON},
                       unset=("halted_at",))
    return prior


def _launcher_of(task_id: str, engine):
    """The engine's parent when it is this task's ``.launcher.sh`` loop."""
    try:
        parent = engine.parent()
        if parent is not None and any(f"{task_id}/.launcher.sh" in str(part)
                                      for part in parent.cmdline()):
            return parent
    except Exception:  # noqa: BLE001 — gone, or not ours to read
        pass
    return None


def kill_engine(task_id: str, engine_pid: int) -> list[int]:
    """Stop a live engine AND the launcher loop that would restart it.
    Returns the pids signalled. Call after ``claim_stop``.

    The launcher is signalled first: its TERM trap ends the loop (bash runs
    it as soon as its foreground engine returns). Then the engine's tree —
    SIGTERM, SIGKILL after 5 s. Killing only the engine left the launcher
    looping on ``--resume``. Raises OSError when nothing could be signalled.
    """
    import signal

    import psutil  # a declared dependency (pyproject.toml); the tree walk works on every platform

    killed: list[int] = []
    try:
        engine = psutil.Process(engine_pid)
    except psutil.NoSuchProcess:
        return killed
    launcher = _launcher_of(task_id, engine)
    try:
        children = engine.children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    procs = ([launcher] if launcher is not None else []) + children + [engine]
    for p in procs:
        try:
            p.send_signal(signal.SIGTERM)
            killed.append(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return killed


# ── every run at once: `okuro service stop --all`, the update's quiesce ────
#
# A run outlives its orchestrator BY DESIGN: api/main.spawn_orchestrator starts
# `.launcher.sh` in its own session (macOS) or systemd scope (Linux), so a
# restart of the API does not kill work in flight. That makes stopping the
# services no stop of okuro. Measured 2026-11-30 on the test Mac (report
# 9da9754e, findings H and K): a run the 3.1.1 orchestrator started kept
# reading the Keychain through the whole update, and after every launchd job
# was booted out its chain (.launcher.sh → engine → `claude -p`) needed
# SIGKILL — and a NEW `claude -p --permission-mode bypassPermissions` turned up
# 17 s later with ppid 1 and cwd ~/.okuro/orchestrator (the launcher's `cd`):
# the engine, signalled, went on dispatching while its executor drained, and
# the child it started last outlived it in its own session.
#
# So the stop freezes first. Every process of the run is SIGSTOPped, root to
# leaf, before any is killed: a stopped process cannot fork, so the child list
# of a stopped parent is final, and nothing can start a successor while its
# siblings die. Then all of it is SIGKILLed. The run's record is written by the
# dead-engine door (halt_dead_engine) of whichever controller looks next — the
# daemon or the API reconciler — exactly as after any engine crash.

_ENGINE_MODULE = "okuro.orchestrator.engine"
_LAUNCHER = ".launcher.sh"

# ── the rest of "every run": daemon jobs and okuro's Keychain helpers ──────
#
# Measured 2026-11-30 on the test Mac (report 775e4264, finding N): a daemon
# job (`okuro.daemon.run_task`, child of okuro-daemon) outlived `okuro service
# stop --all`, which still said "nothing of okuro runs"; 4 s later it started
# /usr/bin/security, which raised a Keychain dialog and, orphaned (ppid 1),
# outlived mac-wipe.sh too. The scheduler starts every job in its own session
# (scheduler._run_in_child, so a timeout can kill the job's group) and a
# launchd bootout ends only the job's own process group. (systemd's stop
# kills the unit's whole cgroup, sessions included.)
#
# Both are found by okuro's own markers, never a name pattern:
# * a daemon job — the scheduler writes <okuro home>/daemon/runs/<pid> (the job
#   id) for each child it starts and removes it when the child is done; the
#   pid's command line must still run `okuro.daemon.run_task`.
# * a Keychain helper — /usr/bin/security holding okuro's Keychain lock: every
#   okuro Keychain call holds it and passes it to the child (keyring.storage
#   _macos_security_single_flight). The one marker an orphaned helper keeps.

#: Labels of run roots that are not task runs (``run_label`` names them).
DAEMON_JOB = "daemon job "
KEYCHAIN_HELPER = "keychain helper"
_DAEMON_RUN_MODULE = "okuro.daemon.run_task"
_KEYCHAIN_CLI = "/usr/bin/security"


def run_label(root: str) -> str:
    """How a person reads a root ``find_runs`` returned: ``task run <id>``,
    ``daemon job <id>`` or ``keychain helper``."""
    return root if root.startswith((DAEMON_JOB, KEYCHAIN_HELPER)) else f"task run {root}"


def daemon_runs_dir() -> Path:
    """``<okuro home>/daemon/runs`` — one mark per daemon job child."""
    from okuro.db.engine import okuro_home

    return Path(okuro_home()) / "daemon" / "runs"


def mark_daemon_run(pid: int, job_id: str, runs_dir: Optional[Path] = None) -> Optional[Path]:
    """Record a daemon job's child the moment it is started. Returns the mark
    (for :func:`unmark_daemon_run`), or None when it could not be written."""
    runs_dir = Path(runs_dir) if runs_dir is not None else daemon_runs_dir()
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
        mark = runs_dir / str(pid)
        mark.write_text(job_id)
        return mark
    except OSError as exc:
        logger.warning("could not mark daemon job %s (pid %s): %s", job_id, pid, exc)
        return None


def unmark_daemon_run(mark: Optional[Path]) -> None:
    if mark is None:
        return
    try:
        mark.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("could not remove %s: %s", mark, exc)


def keychain_lock() -> Path:
    """okuro's Keychain lock — held by every /usr/bin/security okuro runs."""
    from okuro.keyring.storage import _KEYCHAIN_LOCK_NAME, _default_keyring_dir

    return _default_keyring_dir() / _KEYCHAIN_LOCK_NAME


def _daemon_jobs(runs_dir: Path) -> dict[int, tuple[str, object]]:
    """Live daemon job children by their marks. A mark whose pid is gone is
    removed (its daemon died before it could); a pid that runs something else
    now is a recycled pid, not a job."""
    import psutil

    found: dict[int, tuple[str, object]] = {}
    try:
        marks = list(runs_dir.iterdir())
    except OSError:
        return found
    for mark in marks:
        try:
            pid = int(mark.name)
        except ValueError:
            continue
        try:
            proc = psutil.Process(pid)
            cmd = proc.cmdline()
        except psutil.NoSuchProcess:
            unmark_daemon_run(mark)
            continue
        except (psutil.Error, OSError):
            continue
        if _DAEMON_RUN_MODULE not in cmd:
            continue
        try:
            job = mark.read_text().strip() or "?"
        except OSError:
            job = "?"
        found[pid] = (f"{DAEMON_JOB}{job}", proc)
    return found


def _holds(proc, path: str) -> bool:
    """True when ``proc`` has ``path`` open (okuro's lock, inherited)."""
    import os

    import psutil

    target = os.path.realpath(path)
    try:
        return any(os.path.realpath(f.path) == target for f in proc.open_files())
    except (psutil.Error, OSError):
        return False


def default_tasks_dir() -> Path:
    """``$OKURO_ROOT/tasks`` — where the orchestrator API keeps its runs."""
    import os

    from okuro.db.engine import okuro_home

    return Path(os.environ.get("OKURO_ROOT", okuro_home() / "orchestrator")) / "tasks"


def _marker_pids(task_dir: Path) -> list[int]:
    """The pids okuro wrote for this run: the engine's ``.orchestrator.pid``
    and the holder of ``.engine.lease`` (the launcher during a restart)."""
    pids: list[int] = []
    try:
        pids.append(int((task_dir / ".orchestrator.pid").read_text().strip()))
    except (OSError, ValueError):
        pass
    try:
        pids.append(int((json.loads((task_dir / ".engine.lease").read_text()) or {}).get("pid") or 0))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return [p for p in pids if p > 0]


def _launcher_task(cmdline: Iterable[str], tasks_dirs: tuple[str, ...]) -> Optional[str]:
    """The task id when ``cmdline`` runs ``<tasks_dir>/<task>/.launcher.sh`` —
    okuro's own file under okuro's own directory, never a name pattern."""
    import os

    for arg in cmdline:
        if not arg.endswith("/" + _LAUNCHER):
            continue
        task_dir = os.path.dirname(arg)
        for candidate in {task_dir, os.path.realpath(task_dir)}:
            if os.path.dirname(candidate) in tasks_dirs:
                return os.path.basename(candidate)
    return None


def find_runs(tasks_dir: Optional[Path] = None, *, daemon_runs: Optional[Path] = None,
              keychain: Optional[Path] = None) -> list[tuple[str, "object"]]:
    """Every live root process of okuro's work outside its services, as
    ``(root, psutil.Process)`` — ``root`` is the task id of a task run,
    ``daemon job <id>`` or ``keychain helper`` (see :func:`run_label`).

    Found only by okuro's own markers: a pid from the run's pidfile or lease
    whose command line is the engine (``-m okuro.orchestrator.engine``) or that
    run's launcher, and any process running a ``.launcher.sh`` that sits in a
    run directory (a launcher between two engines has no pidfile of its own);
    a daemon job by its mark in ``daemon_runs`` (default
    :func:`daemon_runs_dir`); a ``/usr/bin/security`` holding ``keychain``
    (default :func:`keychain_lock`). Never this process.
    """
    import os

    import psutil

    tasks_dir = Path(tasks_dir) if tasks_dir is not None else default_tasks_dir()
    roots = tuple({str(tasks_dir), os.path.realpath(tasks_dir)})
    lock: list[str] = [str(keychain)] if keychain is not None else []
    found: dict[int, tuple[str, object]] = {}
    try:
        task_dirs = [d for d in tasks_dir.iterdir() if d.is_dir()]
    except OSError:
        task_dirs = []
    for task_dir in task_dirs:
        for pid in _marker_pids(task_dir):
            try:
                proc = psutil.Process(pid)
                cmd = proc.cmdline()
            except (psutil.Error, OSError):
                continue
            if _ENGINE_MODULE in cmd or _launcher_task(cmd, roots) == task_dir.name:
                found[pid] = (task_dir.name, proc)
    for pid, root in _daemon_jobs(Path(daemon_runs) if daemon_runs is not None
                                  else daemon_runs_dir()).items():
        found.setdefault(pid, root)
    for proc in psutil.process_iter(["cmdline"]):
        try:
            cmd = proc.info.get("cmdline") or ()
            task = _launcher_task(cmd, roots)
        except (psutil.Error, OSError):
            continue
        if task:
            found.setdefault(proc.pid, (task, proc))
        elif cmd and cmd[0] == _KEYCHAIN_CLI:
            if not lock:
                lock.append(str(keychain_lock()))
            if _holds(proc, lock[0]):
                found.setdefault(proc.pid, (KEYCHAIN_HELPER, proc))
    found.pop(os.getpid(), None)
    return list(found.values())


def _until_stopped(proc, limit_s: float = 0.5) -> None:
    """Wait (bounded) for a SIGSTOP to land: a process that is still running
    could fork once more between our signal and its stop."""
    import psutil

    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        try:
            if proc.status() in (psutil.STATUS_STOPPED, psutil.STATUS_ZOMBIE):
                return
        except psutil.Error:
            return
        time.sleep(0.01)


def stop_runs(tasks_dir: Optional[Path] = None, *, timeout: float = 5.0,
              daemon_runs: Optional[Path] = None, keychain: Optional[Path] = None) -> dict:
    """End every okuro run — task runs, daemon jobs, Keychain helpers — and
    everything it started, so that none of it lives on and nothing of it
    starts again. Freeze the whole tree, then kill it (see the block comment
    above). Returns ``{"runs": {root: [pids]}, "killed": [pids],
    "survivors": [pids]}``.
    """
    import os

    import psutil

    frozen: dict[int, object] = {}
    owner: dict[int, str] = {}
    queue = list(find_runs(tasks_dir, daemon_runs=daemon_runs, keychain=keychain))
    while queue:
        task, proc = queue.pop()
        if proc.pid in frozen or proc.pid == os.getpid():
            continue
        try:
            proc.suspend()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            logger.warning("stop_runs: pid %s of run %s is not ours to stop", proc.pid, task)
            continue
        frozen[proc.pid] = proc
        owner[proc.pid] = task
        _until_stopped(proc)
        try:
            queue.extend((task, child) for child in proc.children())
        except psutil.Error:
            pass
    for proc in frozen.values():
        try:
            proc.kill()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(list(frozen.values()), timeout=timeout)
    survivors = []
    for proc in alive:
        try:
            if proc.status() != psutil.STATUS_ZOMBIE:  # dead, its parent not yet reaped
                survivors.append(proc.pid)
        except psutil.Error:
            pass
    runs: dict[str, list[int]] = {}
    for pid, task in owner.items():
        runs.setdefault(task, []).append(pid)
    for task, pids in runs.items():
        logger.warning("stop_runs: ended run %s (pids %s)", task, sorted(pids))
    return {"runs": {t: sorted(p) for t, p in runs.items()},
            "killed": sorted(set(frozen) - set(survivors)), "survivors": sorted(survivors)}


def stop_task(task_id: str, tasks_dir: Path, *, note: str,
              killed_pids: Iterable[int] = (), parked: bool = False,
              skip_note: str = "", prior_status: Optional[str] = None) -> dict:
    """The owner stopped the run (cancel). The engine is already gone (killed
    by the caller after ``claim_stop``, or the run was parked / orphaned).
    ``prior_status`` is the status ``claim_stop`` replaced. In this order:

    1. every pending question is skipped through the canonical resolver — a
       skip writes no decision and approves nothing;
    2. the run's machine work is stopped (``stop_machine_work``);
    3. parts in flight (running, waiting for approval or for their machine
       work, or interrupted by an earlier halt) read Stopped — never Failed;
    4. ``stopped`` + ``halt_reason`` cancelled (B4), the ``awaiting`` dropped
       (C8), ``.exited`` so nothing respawns;
    5. one ``task_cancelled`` row naming everything above.
    """
    from okuro.orchestrator.state import (
        CANCEL_HALT_REASON, TASK_STOPPED, append_log, load_task, mark_engine_exited,
        resolve_decision_gate, update_subtask, update_task_fields,
    )

    tasks_dir = Path(tasks_dir)
    gates_skipped: list[int] = []
    gate_errors: list[str] = []
    prior = ""
    try:
        task = load_task(task_id, tasks_dir)
        prior = str(task.status or "") if prior_status is None else prior_status
        pending = [p.id for p in task.phases
                   if getattr(getattr(p, "decision_gate", None), "status", "") == "pending"]
    except Exception as exc:  # noqa: BLE001
        task, pending = None, []
        gate_errors.append(f"could not read questions: {exc!r}")
    for phase_id in pending:
        try:
            resolve_decision_gate(task_id, phase_id, "", skip_note or note, tasks_dir,
                                  skipped=True, skip_means_stop=False)
            gates_skipped.append(phase_id)
        except Exception as exc:  # noqa: BLE001
            gate_errors.append(f"question {phase_id}: {exc!r}")

    jobs = stop_machine_work(task_id, tasks_dir, note=note)

    parts: list[str] = []
    try:
        task = load_task(task_id, tasks_dir)
        for phase in task.phases:
            for st in phase.subtasks:
                interrupted = (st.status == "failed"
                               and HALT_INTERRUPT_ERROR in (st.error or "").lower())
                if st.status in (*IN_FLIGHT_PART_STATUSES, "waiting_job") or interrupted:
                    update_subtask(task_id, st.id, {
                        "status": "skipped", "error": "",
                        "output_summary": f"{STOP_NOTE_PREFIX} — {note}",
                    }, tasks_dir)
                    parts.append(st.id)
    except Exception as exc:  # noqa: BLE001 — the status write below still lands
        logger.warning("[%s] stop: parts not relabelled: %r", task_id, exc)

    update_task_fields(task_id, tasks_dir,
                       {"status": TASK_STOPPED, "halt_reason": CANCEL_HALT_REASON},
                       unset=("halted_at",))
    mark_engine_exited(task_id, tasks_dir, reason="cancelled")
    summary = {"prior_status": prior, "gates_skipped": gates_skipped,
               "gate_errors": gate_errors, "jobs_stopped": jobs, "parts_stopped": parts}
    try:
        append_log(task_id, {
            "type": "task_cancelled", "killed_pids": list(killed_pids), "parked": parked,
            "prior_status": prior, "reason": note, "gates_skipped": gates_skipped,
            "jobs_stopped": [j.get("job_id") for j in jobs], "parts_stopped": parts,
        }, tasks_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] stop: log row not written: %r", task_id, exc)
    return summary


# ── repair: a stop a later engine reopened ─────────────────────────────────

#: Owner rows that revive a run. One of them after the last cancel means the
#: owner reopened it (before B4 refused that) — not the engine; left alone.
_OWNER_REVIVE_ROWS = frozenset({
    "task_retry", "checkpoint_restored", "phase_override_blocked_review",
    "approval_batch", "subtask_timeout_cap_resolved",
})
#: Statuses a cancel may carry: today's ``stopped``, the legacy spellings.
_CANCEL_STATUSES = frozenset({"stopped", "cancelled", "halted"})


def _reopened_after_stop(task_dir: Path) -> bool:
    """The log's last owner action is the stop (``task_cancelled``), and
    nothing the owner did after it revived the run."""
    try:
        lines = (task_dir / "log.jsonl").read_text().splitlines()
    except OSError:
        return False
    after: Optional[list[str]] = None
    for line in lines:
        if '"type"' not in line:
            continue
        try:
            kind = json.loads(line).get("type")
        except ValueError:
            continue
        if kind == "task_cancelled":
            after = []
        elif after is not None:
            after.append(kind)
    return after is not None and not (set(after) & _OWNER_REVIVE_ROWS)


def repair_reopened_stops(tasks_dir: Path) -> list[str]:
    """Put every owner-stopped run an engine reopened back to ``stopped``.
    Returns the task ids repaired. Run at API start (one pass, idempotent).

    The shape: ``halt_reason`` cancelled (the owner's stop, which no writer
    may now reopen) with a status a later engine wrote — ``waiting_user`` on
    task-20261012-104210. Needs the stop in the log; a run the owner revived
    after the stop is left to the owner. The legacy cancel (``halted`` +
    cancelled) is a cancel already and is not touched.
    """
    from okuro.orchestrator.state import (
        TASK_STOPPED, append_log, is_cancelled, mark_engine_exited, update_task_fields,
    )
    from okuro.orchestrator.yamlfast import yload

    tasks_dir = Path(tasks_dir)
    repaired: list[str] = []
    for task_yaml in sorted(tasks_dir.glob("*/task.yaml")):
        try:
            text = task_yaml.read_text()
            if "cancelled" not in text:
                continue
            data = yload(text) or {}
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not is_cancelled(data):
            continue
        status = str(data.get("status") or "")
        if status in _CANCEL_STATUSES or not _reopened_after_stop(task_yaml.parent):
            continue
        tid = task_yaml.parent.name
        try:
            update_task_fields(tid, tasks_dir, {"status": TASK_STOPPED},
                               unset=("awaiting", "halted_at"))
            mark_engine_exited(tid, tasks_dir, reason="cancelled")
            append_log(tid, {"type": "stop_restored", "from_status": status,
                             "reason": "an engine reopened the owner's stop"}, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — one task never blocks the pass
            logger.warning("[%s] reopened stop not repaired: %r", tid, exc)
            continue
        repaired.append(tid)
    return repaired


# ── restart facts ──────────────────────────────────────────────────────────

_API_BOOT = ".api_boot"


def _boot_marker(tasks_dir: Path) -> Path:
    return Path(tasks_dir).parent / _API_BOOT


def mark_api_boot(tasks_dir: Path) -> None:
    """The API (which serves the tools every running part calls) came up.
    Written at API start; a part whose attempt spans it broke because okuro
    restarted, not on its own merits."""
    try:
        p = _boot_marker(tasks_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(time.time()))
    except OSError as exc:
        logger.warning("api boot marker not written: %r", exc)


def api_restarted_since(tasks_dir: Path, started_at: str) -> bool:
    """True when the API came up after ``started_at`` (an ISO UTC time, as a
    part's ``started_at``)."""
    from datetime import datetime, timezone

    if not started_at:
        return False
    try:
        booted = float(_boot_marker(tasks_dir).read_text().strip())
        started = datetime.fromisoformat(str(started_at).replace("Z", ""))
    except (OSError, ValueError):
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return booted > started.timestamp()


__all__ = ["CRASH", "HALT_INTERRUPT_ERROR", "IN_FLIGHT_PART_STATUSES", "RESTARTS_EXHAUSTED",
           "RESTART_BUDGET", "RESTART_HANDOVER_S", "RESTART_REQUEUE_MAX", "STOP_NOTE_PREFIX",
           "api_restarted_since", "crash_restarts", "default_tasks_dir", "find_runs",
           "halt_dead_engine", "mark_api_boot", "progress_sig", "stop_machine_work", "stop_runs",
           "stop_task"]
