# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Okuro Orchestrator Engine
# index:
#   imports
#   imports
#   def signal_handler
#   def _is_process_alive
#   def _is_orchestrator_running
#   def main
#   def _close_phases_before_finalize
#   def _phase_review_on | _finish_if_complete | _pass_head | _no_ready_work |
#     _advance_finished_phases  (B10: the pass discipline of both loops)
#   def _finalize_task
#   def deliberation_loop
#   def orchestrator_loop
#   def handle_approval
#   def handle_high_risk
#   def wait_for_approval
#   def handle_failure
#   def print_plan
#   def print_summary
#   def _generate_continuation_suggestions
#   def list_tasks
#   def update_task_status
#   def format_duration
#   def _brain_session_start
#   def _brain_session_end
#   def _log_to_brain
#   def _harvest_learnings
# AGENT_HEADER_END -->
"""
Okuro Orchestrator Engine

Main entry point for the autonomous workforce orchestrator.
Receives tasks, decomposes, dispatches subtasks, tracks state.
"""

import argparse
import copy
import atexit
import json
import re
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import datetime
from typing import Optional

from okuro.clock import utc_now_naive

import logging

logger = logging.getLogger("okuro.orchestrator")


from okuro.orchestrator.config import (
    apply_cli_preference, load_config, validate_cli_binaries, Config,
    DEFAULT_MAX_RETRIES,
)
from okuro.orchestrator.state import (
    create_task, save_plan, load_task, update_subtask,
    get_next_subtask, get_ready_subtasks, is_phase_complete, is_task_complete,
    save_artifact, append_log, append_phases, apply_supersedes, Task, Subtask,
    pending_decision_gates, resolve_decision_gate, blocked_upstream_ids, arm_plan_gate,
    recovery_wait_seconds,
)
from okuro.orchestrator.validation import validate_task
from okuro.orchestrator.run_options import (
    AUTO_APPROVE_RISKS, INTELLIGENCE_LEVELS, MODES, REVIEW_TRIGGERS, RunOptions,
    gates_for,
)
from okuro.orchestrator.checkpoint import create_checkpoint, get_latest_checkpoint, CheckpointType
from okuro.orchestrator.decomposer import decompose_task, decompose_continuation
from okuro.orchestrator.dispatcher import dispatch_position
from okuro.orchestrator.dispatcher_streaming import (
    dispatch_subtask_streaming,
    is_transient_infra_error,
)
from okuro.orchestrator.sentinel import Sentinel
from okuro.orchestrator.channels import notify_channel
from okuro.orchestrator.decision_brief import brief_payload as _brief_payload
# ROCK-SOLID v5 D-A — user-facing plan nouns come from the vocabulary module,
# never from a literal at the emit site. Module-level (the humanize_gate
# imports further down are function-local for historical reasons only;
# gate_messages imports nothing from this package, so there is no cycle).
from okuro.orchestrator.gate_messages import step_label as _step, part_label as _part
from okuro.orchestrator.yamlfast import yload
from okuro.system.pid import pid_exists

# Global flag for graceful shutdown
shutdown_requested = False

# ROCK-SOLID v5 P4.5 — set by the source watcher THREAD, acted on by the MAIN
# loop between dispatches.
#
# The watcher used to call sys.exit(0) directly. It runs in a daemon thread,
# and sys.exit() off the main thread raises SystemExit in THAT thread only —
# the thread died, the process carried on with the stale modules it had
# already imported, and the `engine_restart_requested` event it had just
# written was a lie. Every "the engine picked up my fix" belief resting on
# that event was wrong; only SIGKILL + respawn ever worked.
#
# A flag instead. The main loop already polls `shutdown_requested` at the top
# of each iteration, which is a natural boundary: no dispatch is mid-flight,
# so the exit is clean and the launcher's respawn loop re-execs against fresh
# modules. Deliberately NOT a threading.Event — the loops read a plain bool
# for shutdown and consistency beats novelty here.
restart_requested = False

# Track the task this engine instance owns so abnormal exits (SIGTERM from
# `okuro service stop` / cancel API, OOM kill, uncaught exception, parent
# shell closing) leave task.yaml in a terminal state instead of stuck on
# "active" / "planning". Without this the dashboard reads stale state and
# the stop button errors with 409 because the process is gone but the file
# still claims active.
_ACTIVE_TASK_ID: Optional[str] = None
_ACTIVE_TASKS_DIR: Optional[Path] = None


# ---------------------------------------------------------------------------
# PR A — orchestrator_state heartbeat. Pre-fix `_emit_orchestrator_state`
# fired at transition boundaries only. Long bridge_invoke calls (reviewer +
# decomposer, 30s–5min) blocked the work loop with zero re-emit, so the
# OkuroThinker pill stayed glued to the last label until the next state
# transition. A separate daemon thread re-emits the *last known state* at
# a fixed cadence so the FE WS pool sees a steady heartbeat even when the
# work loop is blocked on a synchronous LLM call.
#
# Idempotence: we only re-emit the same shape (state + label) the engine
# last called ``_emit_orchestrator_state`` with — never invent new state.
# If the last state is "idle"/"" we skip, so the heartbeat never overrides
# a deliberate idle.
# ---------------------------------------------------------------------------
_HEARTBEAT_INTERVAL_S = 3.0
_LAST_STATE_STATE: str = "idle"
_LAST_STATE_LABEL: str = ""
_HEARTBEAT_THREAD = None
_HEARTBEAT_STOP = None  # threading.Event — set by stop_heartbeat


def _record_last_state(state: str, label: str) -> None:
    """Update module-level cache so the heartbeat thread can re-emit it."""
    global _LAST_STATE_STATE, _LAST_STATE_LABEL
    _LAST_STATE_STATE = state or "idle"
    _LAST_STATE_LABEL = label or ""


def start_orchestrator_heartbeat(task_id: str, tasks_dir: Path) -> None:
    """Spawn the heartbeat daemon thread for this engine instance.

    Safe to call more than once: the second call exits silently because
    the global thread reference is already set. Stop via ``stop_orchestrator_heartbeat``.
    """
    global _HEARTBEAT_THREAD, _HEARTBEAT_STOP
    if _HEARTBEAT_THREAD is not None and _HEARTBEAT_THREAD.is_alive():
        return
    import threading

    _HEARTBEAT_STOP = threading.Event()

    def _loop():
        while not _HEARTBEAT_STOP.wait(_HEARTBEAT_INTERVAL_S):
            # PR C — refresh the engine lease on every heartbeat tick so
            # the TTL stays ahead of any new engine probing for ownership.
            try:
                write_engine_lease(task_id, tasks_dir)
            except Exception:
                pass

            state = _LAST_STATE_STATE
            label = _LAST_STATE_LABEL
            # Skip emitting idle states — they would re-light the badge on
            # tasks that legitimately reached idle/waiting_user.
            if not state or state in ("idle", "complete"):
                continue
            # ROCK-SOLID v5 P1.2 — tie a "waiting" (or genuine-fault "error")
            # re-emit to awaiting still being present on disk. This in-memory
            # cache (_LAST_STATE_STATE) only updates when THIS process calls
            # _emit_orchestrator_state; a resolve happens in the API process
            # via clear_awaiting and this engine process is never told —
            # without this check the heartbeat re-broadcasts a cleared gate
            # forever (measured: 347 rows, 17 min, on a resolved gate).
            if state in ("waiting", "error"):
                try:
                    if getattr(load_task(task_id, tasks_dir), "awaiting", None) is None:
                        continue
                except Exception:
                    pass  # can't confirm either way — keep the existing behaviour
            try:
                from okuro.orchestrator.state import append_log
                append_log(task_id, {
                    "type": "orchestrator_state",
                    "state": state,
                    "label": label,
                    "heartbeat": True,
                }, tasks_dir)
            except Exception:
                pass

    _HEARTBEAT_THREAD = threading.Thread(
        target=_loop, name=f"okuro-orchestrator-heartbeat-{task_id}",
        daemon=True,
    )
    _HEARTBEAT_THREAD.start()


def stop_orchestrator_heartbeat() -> None:
    """Signal the heartbeat thread to exit. Idempotent."""
    global _HEARTBEAT_THREAD
    if _HEARTBEAT_STOP is not None:
        try:
            _HEARTBEAT_STOP.set()
        except Exception:
            pass
    _HEARTBEAT_THREAD = None


def _phase_is_serialized(task, subtask) -> bool:
    """True when the subtask's phase has serialize=True or task.gates_enabled."""
    try:
        if bool(getattr(task, "gates_enabled", False)):
            return True
        for phase in getattr(task, "phases", []) or []:
            for st in getattr(phase, "subtasks", []) or []:
                if getattr(st, "id", None) == getattr(subtask, "id", None):
                    return bool(getattr(phase, "serialize", False))
    except Exception:
        return False
    return False


def _bind_bridge_usage(task_id: str, tasks_dir) -> None:
    """Bind this engine process to its task for bridge token accounting.

    One engine process runs one task, so a process-wide binding reaches every
    thread it starts. Every non-streaming bridge call it makes (compressor,
    re-plan review, tailor, decision brief, autopilot, title, suggestions,
    capability harvest) then writes its usage as a ``type=result`` row into
    the task's ``.activity.jsonl`` — the same row shape the critic / scorer /
    decomposer streaming path writes — and stamps task_id on usage.jsonl.
    """
    try:
        from okuro.bridge.tracker import bind_process_scope

        bind_process_scope(task_id, Path(tasks_dir) / task_id / ".activity.jsonl")
    except Exception as exc:  # noqa: BLE001 — telemetry never blocks the engine
        logger.debug("[%s] bridge usage scope not bound: %r", task_id, exc)


def _usage_scope(subtask_id: str | None):
    """Context narrowing bridge usage to one subtask; a no-op on failure."""
    try:
        from okuro.bridge.tracker import usage_scope

        return usage_scope(subtask_id=subtask_id)
    except Exception:  # noqa: BLE001
        import contextlib

        return contextlib.nullcontext()


def _maybe_compress(task, subtask, config) -> None:
    """Run the compressor before dispatch when the task is decision-laden.

    M2 pre-dispatch hook. Conditions:
      1. phase.serialize or task.gates_enabled (drift-cost is high)
      2. at least one new task_event since the last compression
    Otherwise no-op. Skip on failure — never block dispatch.
    """
    if not _phase_is_serialized(task, subtask):
        return
    try:
        from okuro.sense.task_events import list_events, latest_compression
        from okuro.orchestrator.compressor import run_compression
    except Exception:
        return

    prior = latest_compression(task_id=task.id)
    since_seq = int((prior.get("body") or {}).get("covers_seq_to") or 0) if prior else 0
    new_events = list_events(task_id=task.id, since_seq=since_seq, limit=2)
    if not new_events:
        return  # nothing to compress yet

    with _usage_scope(subtask.id):
        result = run_compression(
            task_id=task.id,
            task_description=task.description,
            project_path=getattr(task, "project_path", "") or "",
            adrs=list(getattr(task, "adrs", []) or []),
            task=task,
        )
    if result.get("ok"):
        try:
            append_log(task.id, {
                "type": "compression_emitted",
                "subtask": subtask.id,
                "event_id": result.get("event_id"),
                "artifact_id": result.get("artifact_id"),
                "prompt_chars": result.get("prompt_chars"),
                "output_chars": result.get("output_chars"),
            }, config.tasks_dir)
        except Exception:
            pass


def _parse_workflow_params(pairs: list[str] | None) -> dict[str, str] | None:
    """``["artifact=abc", "who=the board"]`` -> ``{"artifact": "abc", ...}``.

    Split on the FIRST ``=`` only, so a value may contain more of them. A pair
    with no ``=`` is a typo the user needs to see, not a silently dropped
    parameter — an unfilled ``{placeholder}`` would otherwise reach a subagent
    verbatim and quietly poison the brief.
    """
    if not pairs:
        return None
    out: dict[str, str] = {}
    for raw in pairs:
        key, sep, value = raw.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"--workflow-param expects KEY=VALUE, got {raw!r}")
        out[key.strip()] = value
    return out


def _set_active_task(task_id: str, tasks_dir: Path) -> None:
    """Register the task this engine owns so atexit can reconcile its state."""
    global _ACTIVE_TASK_ID, _ACTIVE_TASKS_DIR
    _ACTIVE_TASK_ID = task_id
    _ACTIVE_TASKS_DIR = tasks_dir


# C4 — engine startup reconciler. .review-active.json is engine-owned: the
# engine writes it in _run_phase_review_gates and unlinks it on the same
# pass. When the engine crashes (SIGKILL, OOM, parent gone) mid-review the
# sentinel survives forever and state_reader keeps reporting "Reviewing"
# (UI3 root). On every engine entry, drop a stale sentinel before the work
# loop sees it. Under C4's spawn-lock cohort only one engine per task can
# exist at a time; any sentinel observed at startup belongs to a dead
# predecessor and must be cleared.
_REVIEW_ACTIVE_TTL_S = 30.0 * 60.0  # 30 min — matches audit-07 UI3 wedge ceiling


def _uses_worktrees(task: Task, max_parallel: int) -> bool:
    try:
        from okuro.orchestrator.worktree import should_use_worktree
        return should_use_worktree(getattr(task, "project_path", ""), max_parallel)
    except Exception:
        return False


def _shared_tree_in_use(task: Task, max_parallel: int, active_futures: dict,
                        worktree_paths: dict) -> bool:
    """True while a subtask runs in the shared project tree (no worktree)."""
    return _uses_worktrees(task, max_parallel) and any(
        worktree_paths.get(f) is None for f in active_futures)


def _setup_subtask_worktree(task: Task, subtask: Subtask,
                            max_parallel: int) -> Optional[str]:
    """Per-subtask git worktree when parallel + git repo, else None.

    Shared by both loops (R15 — the deliberate loop never made one, row W5).
    None on any failure; the caller then serializes (R14)."""
    try:
        from okuro.orchestrator.worktree import should_use_worktree, setup_worktree
        if should_use_worktree(getattr(task, "project_path", ""), max_parallel):
            wt_path = setup_worktree(task.project_path, task.id, subtask.id)
            if wt_path is not None:
                print(f"[WORKTREE] {subtask.id} → {wt_path}")
            return wt_path
    except Exception as exc:
        logger.warning("[worktree] setup raised %r for %s — using shared tree",
                       exc, subtask.id)
    return None


def _cleanup_subtask_worktree(wt_path: Optional[str]) -> None:
    if wt_path is None:
        return
    try:
        from okuro.orchestrator.worktree import cleanup_worktree
        cleanup_worktree(wt_path)
    except Exception as exc:
        logger.warning("[worktree] cleanup raised %r for %s", exc, wt_path)


def _mirror_plan_state_to_node(task: Task, node, result: dict, config: Config) -> None:
    """Copy the plan.yaml decision (retry / fail / skip) back onto the DAG
    node so deliberation's get_ready_nodes sees it on the next iteration."""
    from okuro.orchestrator.state import update_node
    st = _plan_subtask(load_task(task.id, config.tasks_dir), node.id)
    if st is None:
        return
    if st.status == "pending":
        update_node(task.id, node.id, {
            "status": "pending", "error": "", "started_at": "",
            "retries": getattr(st, "retries", 0) or 0,
        }, config.tasks_dir)
    elif st.status in ("failed", "skipped"):
        update_node(task.id, node.id, {
            "status": st.status,
            "error": st.error or result.get("error", "unknown"),
            "output_summary": result.get("output", "")[:500],
        }, config.tasks_dir)


def _plan_subtask(task: Task, subtask_id: str) -> Optional[Subtask]:
    for ph in task.phases:
        for st in ph.subtasks:
            if st.id == subtask_id:
                return st
    return None


def _foreign_engine_owns(task_id: str, tasks_dir: Path) -> bool:
    """True when ANOTHER live engine holds this task's lease.

    R8 — every destructive recovery step (reaping sessions, reviving
    'running' subtasks) asks this FIRST. They used to run before the lease
    check, so a duplicate engine reset a live engine's in-flight subtask and
    killed its subagent, then discovered the lease and exited.
    """
    try:
        lease = read_engine_lease(task_id, tasks_dir)
        if not lease or _lease_handed_to_me(lease):
            return False
        pid = int(lease.get("pid", 0) or 0)
        return bool(pid) and pid != os.getpid() and _is_process_alive(pid)
    except Exception:
        return False


def reap_predecessor_sessions(task_id: str, tasks_dir: Path) -> int:
    """Cancel whatever a previous engine left running for this task (P4.2/P4.3).

    Runs at engine boot, BEFORE ``reconcile_on_startup``. The ordering is the
    whole point: reconcile revives orphaned subtasks, so reviving before
    reaping hands the new engine work that a still-live predecessor subagent
    is also writing — two sessions on one subtask, both producing artifacts,
    and the reviewer grading whichever landed last. P4.2's dispatch lease
    prevents a SECOND spawn; this clears the FIRST one when the engine that
    owned it is gone.

    Keys on session ROWS, not plan status, per the plan: a subtask can read
    "running" with nothing alive, and "pending" with a subagent still writing.
    The rows are the only record of what is actually out there.

    SAFETY — why this does not simply killpg. A process group kill is correct
    only if the subagent leads its own group. The legacy dispatcher has spawned
    with start_new_session=True for a long time; the streaming adapters did NOT
    until this change, so any subagent started by an older engine still alive
    right now shares THIS engine's process group. Signalling that group would
    kill the engine doing the reaping. So the group is verified to be the
    process's own before it is signalled, and otherwise only the single pid is.

    Returns the number of sessions signalled — 0 is the normal case.
    """
    if _foreign_engine_owns(task_id, tasks_dir):
        return 0
    import os as _os
    import signal as _signal

    try:
        from okuro.sense.telemetry import open_sessions_for_task
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("[%s] reap: telemetry unavailable (%r)", task_id, exc)
        return 0

    try:
        rows = open_sessions_for_task(task_id)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("[%s] reap: session enumeration failed (%r)", task_id, exc)
        return 0

    me = _os.getpid()
    # No process groups on Windows (os.getpgrp / getpgid / killpg are POSIX):
    # there every predecessor is signalled alone, which os.kill does there.
    my_group = _os.getpgrp() if hasattr(_os, "getpgrp") else None
    reaped = 0

    for row in rows:
        pid = row.get("pid")
        sid = row.get("session_id", "")
        if not pid or int(pid) == me:
            continue
        pid = int(pid)
        if not pid_exists(pid):
            continue  # already gone; the row is stale, not a live predecessor

        target_group = None
        try:
            pgid = _os.getpgid(pid) if hasattr(_os, "getpgid") else None
            # Its OWN group, and not the group this engine lives in.
            if pgid is not None and pgid == pid and pgid != my_group:
                target_group = pgid
        except OSError:
            target_group = None

        try:
            if target_group is not None and hasattr(_os, "killpg"):
                _os.killpg(target_group, _signal.SIGTERM)
            else:
                # Shares our group (a pre-P4.1 spawn) — the single process
                # only. Its children leak, which is strictly better than
                # signalling a group containing this engine.
                logger.warning(
                    "[%s] reap: session %s pid %s is not its own group leader "
                    "— signalling the process alone", task_id, sid, pid,
                )
                _os.kill(pid, _signal.SIGTERM)
            reaped += 1
            logger.warning(
                "[%s] reaped predecessor session %s (pid %s, subtask %s)",
                task_id, sid, pid, row.get("subtask_id", "?"),
            )
        except OSError as exc:
            logger.warning("[%s] reap: signalling pid %s failed: %r", task_id, pid, exc)

    if reaped:
        try:
            from okuro.orchestrator.state import emit_event as _emit

            _emit(task_id, "predecessor_sessions_reaped", {
                "count": reaped,
                "subtask_ids": [r.get("subtask_id", "") for r in rows][:20],
            }, tasks_dir)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("[%s] reap emit failed: %r", task_id, exc)
    return reaped


def _revive_consent_refusals(task_id: str, tasks_dir: Path) -> list[str]:
    """Reset every part an older engine failed for good on a download refusal
    (error starting ``authority.REFUSED_PREFIX``) whose step is parked
    ``blocked_review`` on nothing but such refusals, and clear that park.
    Recurring runs too (D1c = A: they ask and park needs-you); never an
    ended task. Returns the part ids."""
    from okuro.orchestrator.authority import REFUSED_PREFIX
    from okuro.orchestrator.state import _locked_task_dir, clear_awaiting

    revived: list[str] = []
    phases: set[int] = set()
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        if str(task.status) in ("done", "failed", "stopped", "cancelled", "completed_partial"):
            return []
        for phase in task.phases:
            if phase.status != "blocked_review":
                continue
            failed = [st for st in phase.subtasks if st.status == "failed"]
            if not failed or not all(getattr(st, "job", None)
                                     and str(st.error or "").startswith(REFUSED_PREFIX)
                                     for st in failed):
                continue
            for st in failed:
                st.status, st.error, st.review_state = "pending", "", "not_reviewed"
                revived.append(st.id)
            phase.status = "pending"
            phases.add(int(phase.id))
        if not revived:
            return []
        save_plan(task, tasks_dir)
    task = load_task(task_id, tasks_dir)
    aw = getattr(task, "awaiting", None)
    if aw is not None and aw.kind == "blocked_review" and \
            int((aw.payload or {}).get("phase_id") or 0) in phases:
        clear_awaiting(task, tasks_dir)
    append_log(task_id, {"type": "consent_refusal_revived", "subtasks": revived,
                         "phases": sorted(phases)}, tasks_dir)
    logger.info("[%s] revived %s — parked on a download refusal; the check runs again",
                task_id, ", ".join(revived))
    return revived


def reconcile_on_startup(task_id: str, tasks_dir: Path) -> None:
    """Clear stale per-task sentinels before the work loop starts.

    Called once at engine entry (--resume, --continue, new-task). Idempotent
    and best-effort: any failure logs and proceeds. Closes UI3 (stale
    .review-active.json reads forever) by construction — the sentinel is
    engine-owned and the only correct moment to clear it is at the start of
    the next engine that owns the task.
    """
    if _foreign_engine_owns(task_id, tasks_dir):
        logger.info("[%s] reconcile_on_startup skipped — a live engine owns the "
                    "task (lease)", task_id)
        return
    # R4/R8 — a task halted by an ABNORMAL exit is resumable: its successor
    # (started by the daemon, bounded by the respawn cap) restores it here.
    try:
        from okuro.orchestrator.state import CRASH_HALT_REASON, update_task_fields
        _ty = Path(tasks_dir) / task_id / "task.yaml"
        _td = yload(_ty.read_text()) or {} if _ty.exists() else {}
        if _td.get("status") == "halted" and _td.get("halt_reason") == CRASH_HALT_REASON:
            update_task_fields(task_id, Path(tasks_dir), {"status": "active"},
                               unset=("halt_reason", "halted_at"))
            append_log(task_id, {"type": "engine_crash_recovered"}, Path(tasks_dir))
    except Exception as exc:
        logger.warning("[%s] crash-halt recovery failed: %r", task_id, exc)
    try:
        task_dir = Path(tasks_dir) / task_id
    except Exception:
        return
    if not task_dir.exists():
        return

    # Auto-heal halt-interrupted subtasks. A crash / force-halt marks the
    # running subtasks failed with "task halted before subtask completed".
    # On the next engine (respawned by the daemon or /resume) those were
    # INTERRUPTED, not genuinely failed — reset them to pending so the task
    # SELF-HEALS to completion without a human retry-click (the last gap to
    # fully-autonomous transient-crash recovery). A genuine permanent fail
    # carries a different error (and lives under a blocked_review phase the
    # user must resolve), so it is left alone; the per-subtask retry cap still
    # bounds re-runs.
    try:
        plan_yaml = task_dir / "plan.yaml"
        if plan_yaml.exists():
            pdata = yload(plan_yaml.read_text()) or {}
            healed: list[str] = []
            for ph in pdata.get("phases") or []:
                if ph.get("status") == "blocked_review":
                    continue  # user must resolve this phase — don't revive
                for st in ph.get("subtasks") or []:
                    status = st.get("status")
                    halt_interrupted = (
                        status == "failed"
                        and "task halted" in (st.get("error") or "").lower()
                    )
                    # Orphaned 'running' subtask: an engine that just booted
                    # has dispatched nothing yet, so anything still 'running'
                    # on disk was left by a DEAD engine (crash / force-kill /
                    # parallel-sibling state clobber). It will never complete
                    # on its own and deadlocks every later-phase dependant
                    # (no_subtasks_ready / blocked_review). Revive it so the
                    # plan self-heals to completion — same contract as the
                    # halt-interrupt reset; the per-subtask retry cap still
                    # bounds re-runs.
                    orphaned_running = status == "running"
                    if halt_interrupted or orphaned_running:
                        sid = st.get("id")
                        if sid:
                            healed.append(str(sid))
            for sid in healed:
                try:
                    update_subtask(task_id, sid, {"status": "pending", "error": ""}, tasks_dir)
                except Exception as exc:
                    logger.warning("[%s] orphan/halt reset of %s failed: %r", task_id, sid, exc)
            if healed:
                logger.info(
                    "[%s] reconcile_on_startup auto-reset %d orphaned/halt-interrupted "
                    "subtask(s) to pending (self-heal): %s",
                    task_id, len(healed), ", ".join(healed),
                )
    except Exception as exc:
        logger.warning("[%s] orphan/halt reconcile failed: %r", task_id, exc)

    # Owner, 2026-10-12 — a run an older engine parked on a download refusal
    # (the part failed for good, the step blocked_review with Retry /
    # Override: task-20261012-104210) recovers by itself: the part goes back
    # to pending and starts again, where the download check runs once more —
    # the yes covers it (it starts) or the question is asked again.
    try:
        _revive_consent_refusals(task_id, Path(tasks_dir))
    except Exception as exc:
        logger.warning("[%s] consent-refusal revive failed: %r", task_id, exc)

    # Reap per-subtask in-session review flags first (engine-owned, like the
    # phase flag): a crashed session-loop can leave .review-active.<id>.json
    # behind, which would keep the tile's "Reviewing" badge lit forever.
    try:
        for _sub_flag in task_dir.glob(".review-active.*.json"):
            try:
                _sub_flag.unlink()
                logger.info(
                    "[%s] reconcile_on_startup cleared %s", task_id, _sub_flag.name,
                )
            except OSError:
                pass
    except Exception as exc:
        logger.warning("[%s] per-subtask review-flag reap failed: %r", task_id, exc)

    flag = task_dir / ".review-active.json"
    if not flag.exists():
        return
    try:
        age = time.time() - flag.stat().st_mtime
    except OSError:
        age = float("inf")
    try:
        flag.unlink()
    except OSError as exc:
        logger.warning("[%s] reconcile_on_startup unlink failed: %r", task_id, exc)
        return
    if age < _REVIEW_ACTIVE_TTL_S:
        logger.info(
            "[%s] reconcile_on_startup cleared .review-active.json (age=%.1fs)",
            task_id, age,
        )
    else:
        logger.info(
            "[%s] reconcile_on_startup cleared stale .review-active.json "
            "(age=%.1fs > TTL=%.0fs)",
            task_id, age, _REVIEW_ACTIVE_TTL_S,
        )


def _exit_is_a_restart() -> bool:
    """Is this process leaving on purpose, to come back on fresh code?

    P4.5's source-change restart exits through the SAME DOOR as a crash, and
    the two atexit handlers below could not tell them apart. Measured live
    2026-08-01 (task-20260801-184853): a touched source file restarted the
    engine, ``_reconcile_on_exit`` read status=active and reset a subtask that
    had published verdict PASS 40 seconds earlier to failed/not_reviewed, and
    ``_stop_own_scope_on_exit`` systemctl-stopped the cgroup the launcher's
    respawn loop lives in — so nothing came back. Task halted, work discarded.

    Two independently-correct safety mechanisms that destroy work when
    composed. One flag both consult, per the class fix: not a third handler,
    which would only add a third thing to compose.
    """
    return bool(restart_requested)


def _reconcile_on_exit() -> None:
    """If we exit while task.yaml still says active/planning, mark it halted.

    Three layers healed in one shot so the dashboard reflects truth on the
    next read without waiting for a passive reconcile:
      1. task.yaml.status:    active|planning → halted
      2. plan.yaml subtasks:  running|waiting_approval → halted
      3. log.jsonl:           emit orchestrator_state=idle so the API's
                              EventWatcher relays it to OkuroThinker

    Idempotent — only writes when in a transient state. Best-effort:
    swallows everything because this runs during interpreter teardown.

    Skipped entirely on a restart exit: the states it would "heal" are VALID
    — the engine is leaving on purpose and a successor is coming for exactly
    this task. Halting there does not describe reality, it destroys it.
    """
    if _ACTIVE_TASK_ID is None or _ACTIVE_TASKS_DIR is None:
        return
    if _exit_is_a_restart():
        # Leave a trace, because "no halt event" and "no engine" look the
        # same in log.jsonl, and this exit is the one an operator most needs
        # to be able to see.
        try:
            from okuro.clock import utc_now_naive

            append_log(_ACTIVE_TASK_ID, {
                "type": "engine_restart_exit",
                "ts": utc_now_naive().isoformat(),
                "reason": "source_change — task state left intact for the "
                          "successor engine",
            }, _ACTIVE_TASKS_DIR)
        except Exception:
            pass
        return
    # Ownership guard — do NOT stamp halt if a DIFFERENT, still-alive engine
    # holds the lease. An evicted duplicate (a --continue engine that lost the
    # continue-vs-resume race, or a reconciler double-spawn) exiting must not
    # flip the live owner's task to `halted` or reset its running subtasks to
    # failed. Only the lease-owner — or an engine when no live lease exists —
    # may write the truthful terminal state. Without this a losing duplicate's
    # teardown stamped a spurious `halted` on a task that was actively running.
    try:
        _lease = read_engine_lease(_ACTIVE_TASK_ID, _ACTIVE_TASKS_DIR)
        if _lease:
            _lpid = int(_lease.get("pid", 0) or 0)
            if _lpid and _lpid != os.getpid() and _is_process_alive(_lpid):
                return
    except Exception:
        pass
    # Make the truthful-state write uninterruptible. SIGTERM is also disarmed
    # in _sigterm_handler, but this covers the non-signal exit paths
    # (normal sys.exit from finalize, an uncaught exception) where an
    # async SIGTERM — e.g. _stop_own_scope_on_exit's `systemctl stop` on our
    # own cgroup — could otherwise raise SystemExit mid-yaml-parse and wedge
    # the task in active/planning. Left blocked: the process is exiting.
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    except (ValueError, OSError, AttributeError):
        pass
    try:
        # B8 (I02) — the ONE crash door (lifecycle.halt_dead_engine): only an
        # engine-driven status is ended; halted + engine_crash + halted_at,
        # parts in flight reset with the halt error the next engine heals, and
        # `.exited` so the daemon (budget per progress point) is the only one
        # that restarts it. Locked + C8-coupled; runs in the SIGTERM handler,
        # and P4.10: a halted task keeps no gate no engine is alive to receive.
        from okuro.orchestrator import lifecycle

        lifecycle.halt_dead_engine(_ACTIVE_TASK_ID, _ACTIVE_TASKS_DIR,
                                   source="engine_exit", log_type="task_halted_on_exit")
    except Exception:
        pass


atexit.register(stop_orchestrator_heartbeat)


def _clear_lease_on_exit() -> None:
    """PR C — release the engine lease on clean Python exit so a fast
    follow-up spawn doesn't have to wait for the TTL to age out.

    B8 (I03) — NOT on a restart exit: the lease is handed to the launcher
    that respawns us (``_hand_lease_to_launcher``). Clearing it, with pid and
    heartbeat unlinked by the loop's ``finally``, left the respawn gap with no
    liveness signal at all, and the API's GET reconciler halted the run there
    (MEASURED 005040)."""
    if _ACTIVE_TASK_ID is None or _ACTIVE_TASKS_DIR is None:
        return
    if _exit_is_a_restart() and _hand_lease_to_launcher(_ACTIVE_TASK_ID, _ACTIVE_TASKS_DIR):
        return
    try:
        clear_engine_lease(_ACTIVE_TASK_ID, _ACTIVE_TASKS_DIR)
    except Exception:
        pass


def _launcher_pid(task_id: str) -> Optional[int]:
    """The pid of the launcher.sh respawn loop running this engine, or None
    when this engine was not started by one (a CLI run, a test)."""
    try:
        ppid = os.getppid()
        raw = Path(f"/proc/{ppid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    cmd = raw.replace(b"\0", b" ").decode(errors="ignore")
    return ppid if f"{task_id}/.launcher.sh" in cmd else None


def _hand_lease_to_launcher(task_id: str, tasks_dir: Path) -> bool:
    """B8 (I03) — a restart exit: write the lease in the launcher's name
    (``restart: true``) for ``lifecycle.RESTART_HANDOVER_S``. Every liveness
    reader (API GET reconciler, /resume, the daemon through /resume) sees a
    live run through the respawn gap; the successor — the launcher's child —
    takes it over (``_lease_handed_to_me``). False when no launcher runs us."""
    from okuro.orchestrator.lifecycle import RESTART_HANDOVER_S

    launcher = _launcher_pid(task_id)
    if not launcher:
        return False
    # The heartbeat thread rewrites the lease in OUR name every tick; stop it
    # before the hand-over or it overwrites the launcher's lease.
    thread = _HEARTBEAT_THREAD
    stop_orchestrator_heartbeat()
    if thread is not None:
        thread.join(timeout=2.0)
    try:
        path = _engine_lease_path(task_id, tasks_dir)
        now = time.time()
        tmp = path.with_suffix(".lease.tmp")
        tmp.write_text(json.dumps({"pid": launcher, "restart": True, "from_pid": os.getpid(),
                                   "started_at": now, "expires_at": now + RESTART_HANDOVER_S}))
        os.replace(tmp, path)
        return True
    except Exception as exc:  # noqa: BLE001 — fall back to clearing
        logger.warning("[%s] lease hand-over failed: %r", task_id, exc)
        return False


def _lease_handed_to_me(lease: Optional[dict]) -> bool:
    """A restart hand-over lease held by the launcher that started THIS
    process: the run is ours to take over, not a foreign engine's."""
    if not lease or not lease.get("restart"):
        return False
    try:
        return int(lease.get("pid", 0) or 0) == os.getppid()
    except (TypeError, ValueError):
        return False


atexit.register(_clear_lease_on_exit)


def _stop_own_scope_on_exit() -> None:
    """Reap our own systemd-run --user --scope on engine exit.

    Without this, anything the subagent backgrounded (dev servers,
    MCP servers, http file servers it spawned for QA) keeps the
    cgroup non-empty after the engine exits, leaving the scope
    "active running" forever. Over days, accumulated orphan helpers
    hold okuro.db file handles open and starve new tasks of DB write
    throughput. ``systemctl stop`` on a transient scope is an atomic
    cgroup kill — takes the whole tree out, no race, idempotent.

    Best-effort: if we can't derive our scope name we silently no-op
    so this never blocks a clean exit. Discovery via /proc/self/cgroup
    handles both the systemd-run path and the fallback subprocess path
    where the scope name is absent (no-op).

    NOT on a restart exit. The launcher whose respawn loop brings the engine
    back runs INSIDE this scope (api/main.py spawns `systemd-run --user
    --scope --unit=okuro-<task>-<ts> -- launcher.sh`), and stopping a
    transient scope is an atomic cgroup kill of the whole tree. Cleaning up
    here would kill the supervisor that is the entire point of restarting —
    measured: no `[LAUNCHER] … respawning` line, launcher gone, task halted.
    The successor engine's own exit does this cleanup when it leaves for real.
    """
    if _exit_is_a_restart():
        return
    try:
        with open("/proc/self/cgroup") as f:
            cgline = f.read().strip()
    except Exception:
        return
    # cgroup v2 single line shape:
    #   0::/user.slice/.../app.slice/okuro-task-<id>-<spawn>.scope
    scope = None
    for token in cgline.split("/"):
        if token.endswith(".scope") and token.startswith("okuro-task-"):
            scope = token
            break
    if not scope:
        return
    try:
        import subprocess as _sp
        _sp.Popen(
            ["systemctl", "--user", "stop", "--no-block", scope],
            stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


atexit.register(_stop_own_scope_on_exit)
# Registered LAST so it runs FIRST (atexit is LIFO): the truthful-state
# write must complete BEFORE _stop_own_scope_on_exit tears down our own
# cgroup via `systemctl stop` (whose async SIGTERM previously raced into
# the reconcile and wedged the task in active/planning).
atexit.register(_reconcile_on_exit)


# PR C — subagent wedge detector. When the okuro MCP server restarts
# during a long subagent stream the session can lose its registry
# connection briefly and end up emitting nothing for minutes while
# still "alive". The engine cannot auto-reconnect the session (that's
# a larger refactor, deferred), but it CAN observe the silence and
# emit ``subagent_wedged`` so the FE can surface a "stuck — kill the
# scope?" affordance. ``_WEDGE_TTL_S`` is the silence threshold; one
# event per subtask per wedge episode.
_WEDGE_TTL_S = 120.0
_WEDGE_EMITTED: set[str] = set()


def check_subagent_wedged(task_id: str, subtask_id: str,
                           tasks_dir: Path) -> bool:
    """One-shot wedge probe. Returns True iff we just emitted a
    ``subagent_wedged`` event for this (task_id, subtask_id).

    Idempotent: subsequent calls for the same subtask return False until
    ``reset_wedge_tracking`` clears the entry (e.g. on subtask done /
    new activity row).
    """
    key = f"{task_id}::{subtask_id}"
    if key in _WEDGE_EMITTED:
        return False
    try:
        activity = Path(tasks_dir) / task_id / ".activity.jsonl"
        if not activity.exists():
            return False
        try:
            mtime = activity.stat().st_mtime
        except OSError:
            return False
        age = time.time() - mtime
        if age < _WEDGE_TTL_S:
            return False
        append_log(task_id, {
            "type": "subagent_wedged",
            "subtask_id": subtask_id,
            "silence_s": int(age),
            "ttl_s": int(_WEDGE_TTL_S),
        }, tasks_dir)
        _WEDGE_EMITTED.add(key)
        return True
    except Exception as exc:
        logger.warning(
            "[%s/%s] check_subagent_wedged raised: %r",
            task_id, subtask_id, exc,
        )
        return False


def reset_wedge_tracking(task_id: str, subtask_id: str) -> None:
    """Clear the wedge sentinel so a re-dispatched subtask gets a fresh
    silence budget."""
    _WEDGE_EMITTED.discard(f"{task_id}::{subtask_id}")


def signal_handler(signum, frame):
    """Handle SIGINT (Ctrl+C) gracefully."""
    global shutdown_requested
    print("\n\n[SHUTDOWN] Received interrupt signal. Saving state and exiting...")
    shutdown_requested = True


#: product_guard.refuse_new_spawns, bound when the handlers are armed.
_REFUSE_NEW_SPAWNS = None


def _sigterm_handler(signum, frame):
    """SIGTERM from `okuro service stop` / launchd / cancel API.

    sys.exit triggers atexit handlers (including _reconcile_on_exit) so
    task.yaml gets marked halted before the process dies. Without this,
    SIGTERM bypasses Python cleanup and the file stays "active".

    Self-disarm on first entry. A SECOND SIGTERM — our own
    ``_stop_own_scope_on_exit`` issuing ``systemctl stop`` on our cgroup,
    or a service-stop sending repeated TERMs — must NOT re-enter while the
    atexit chain is mid-write. Re-entry previously raised ``SystemExit``
    out of ``_reconcile_on_exit``'s ``yaml.safe_load``, aborting the
    truthful-state write and leaving the task wedged in active/planning
    (the continuation-halt bug). Ignoring further TERMs guarantees the
    reconcile runs to completion.
    """
    global shutdown_requested
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    shutdown_requested = True
    # No new agent process from here (finding K): the executor this exit
    # unwinds into waits for the parts in flight, and each would otherwise
    # start its next `claude -p` in a session of its own — an orphan once the
    # stop becomes SIGKILL. Bound at install_signal_handlers, not imported
    # here: a signal handler must not take the import lock.
    if _REFUSE_NEW_SPAWNS is not None:
        _REFUSE_NEW_SPAWNS()
    sys.exit(143)


def install_signal_handlers() -> None:
    """Arm the engine's SIGTERM handler — from ``main()``, never at import.

    Installing it at import hijacked SIGTERM in EVERY process that imported
    this module: pytest (tests/orchestrator), and api/main.py via its lazy
    imports. In a test run the first TERM became SystemExit + SIG_IGN, so a
    ``timeout 900`` pytest aborted, hung in a Playwright teardown and could
    no longer be terminated — measured: one run alive 21 h at 100% CPU.
    """
    global _REFUSE_NEW_SPAWNS
    from okuro.orchestrator.product_guard import refuse_new_spawns

    _REFUSE_NEW_SPAWNS = refuse_new_spawns
    signal.signal(signal.SIGTERM, _sigterm_handler)


def _is_process_alive(pid: int) -> bool:
    """Cross-platform check if a process is alive.

    PR C — two-shot probe with a short cooldown. The prior implementation
    used a single ``os.kill(pid, 0)`` which raced with brief kernel-side
    contention (signal queue full, transient PID-table refresh during
    fork): a dying process could read as "dead" for one nanosecond and
    "alive" again the next. The reconciler then flipped task.yaml.status
    to ``halted`` while the engine was still running, and the engine
    itself crashed on the next plan.yaml write. We now probe twice with
    a 200 ms cooldown and require BOTH probes to agree before declaring
    the process dead. False-positive halts disappear because a truly
    dead process is dead forever; a transient blip rebounds on the second
    probe.
    """
    def _probe() -> bool:
        # pid_exists, never signal 0: on Windows os.kill terminates the engine it probes.
        return pid_exists(pid)

    first = _probe()
    if first:
        return True
    # First probe says dead — confirm with a second probe after a cooldown.
    # The kernel rarely produces a transient "dead" reading more than once
    # in close succession; if it does, the second probe catches it.
    time.sleep(_PID_PROBE_COOLDOWN_S)
    return _probe()


_PID_PROBE_COOLDOWN_S = 0.2
# PR C — engine lease lifetime. Set comfortably above the work loop's
# tightest non-blocking tick (a few hundred ms). 300s buys ~5 minutes of
# sleep/suspend tolerance: a laptop that sleeps mid-task (e.g. the CEO's
# Mac closing its lid) must not have reconcile_on_startup reset its live
# subtasks the instant it wakes. The trade-off is that a hard-crashed
# engine's lease takes up to 5 minutes to age out — acceptable, since a
# crashed engine is reclaimed on the next startup reconcile anyway.
_ENGINE_LEASE_TTL_S = 300.0


def _engine_lease_path(task_id: str, tasks_dir: Path) -> Path:
    return Path(tasks_dir) / task_id / ".engine.lease"


def write_engine_lease(task_id: str, tasks_dir: Path) -> None:
    """PR C — atomic write of the current engine's lease.

    Contents: ``{pid, started_at, expires_at}`` (JSON). Called once at
    engine entry and refreshed on the heartbeat thread tick. Atomic via
    ``os.replace`` so a reader never observes a half-written file.
    """
    try:
        path = _engine_lease_path(task_id, tasks_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        body = {
            "pid": os.getpid(),
            "started_at": now,
            "expires_at": now + _ENGINE_LEASE_TTL_S,
        }
        tmp = path.with_suffix(".lease.tmp")
        tmp.write_text(json.dumps(body))
        os.replace(tmp, path)
    except Exception as exc:
        logger.warning("[%s] write_engine_lease failed: %r", task_id, exc)


def read_engine_lease(task_id: str, tasks_dir: Path) -> Optional[dict]:
    """Return the parsed lease dict or None when absent / malformed."""
    try:
        path = _engine_lease_path(task_id, tasks_dir)
        if not path.exists():
            return None
        body = json.loads(path.read_text() or "{}")
        if not isinstance(body, dict) or "pid" not in body:
            return None
        return body
    except Exception:
        return None


def is_engine_lease_alive(task_id: str, tasks_dir: Path) -> bool:
    """PR C — true iff a fresh lease names a still-alive PID.

    Trusts the lease's expires_at over a one-shot PID probe: a fresh
    lease (within TTL) AND a live PID together prove the engine owns
    the task. An expired lease OR a dead PID releases ownership and
    a new engine may take over.
    """
    body = read_engine_lease(task_id, tasks_dir)
    if not body:
        return False
    try:
        if float(body.get("expires_at", 0)) < time.time():
            return False
        pid = int(body["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    if pid == os.getpid():
        return True  # the current process IS the lease-holder
    return _is_process_alive(pid)


def clear_engine_lease(task_id: str, tasks_dir: Path) -> None:
    """Remove the lease (on clean exit / explicit takeover)."""
    try:
        path = _engine_lease_path(task_id, tasks_dir)
        if path.exists():
            path.unlink()
    except Exception as exc:
        logger.warning("[%s] clear_engine_lease failed: %r", task_id, exc)


def park_engine_exit(task_id: str, tasks_dir: Path, *, reason: str) -> None:
    """Park-and-exit: a human-blocking gate has been reached — release the
    engine process cleanly instead of polling indefinitely.

    The lifecycle fix for the stale-engine / auto-restart churn: a task
    parked on a HUMAN (decision gate, blocked_review, waiting_user,
    subtask approval, discussion_proceed) must NOT keep a live process
    polling for hours/days. Such long-lived processes die on reboots,
    orchestrator-api restarts, and source-change self-restart; the dead
    process leaves a stale lease that the reconciler then respawns →
    the user sees "engine not responding — auto-restarted" on resume.

    Contract — three coordinated effects so liveness reads the park as
    NORMAL (engine_state="idle"), the launcher does NOT respawn, and the
    next /resume picks up cleanly:
      1. ``mark_engine_exited`` writes the ``.exited`` sentinel → the
         launcher's respawn loop terminates (present = intentional exit)
         AND ``_is_orchestrator_running`` reports the engine as gone.
      2. ``stop_orchestrator_heartbeat`` halts the lease-refresh thread so
         no fresh lease lingers after the process returns.
      3. ``clear_engine_lease`` removes ``.engine.lease`` so a follow-up
         spawn doesn't wait out the TTL and the snapshot's
         ``_derive_engine_state`` sees no stale lease.

    Caller MUST have already persisted the awaiting/parked state (via
    ``set_awaiting`` / a phase ``blocked_review`` flip) BEFORE calling this
    so the resume endpoint has a resolve surface. After this returns the
    caller should ``return`` / break out of the work loop so the engine
    process ends; the atexit handlers (``_reconcile_on_exit`` etc.) are
    idempotent with the writes above.
    """
    try:
        from okuro.orchestrator.state import mark_engine_exited
        mark_engine_exited(task_id, tasks_dir, reason=reason)
    except Exception as exc:
        logger.warning("[%s] park_engine_exit mark_exited failed: %r", task_id, exc)
    try:
        stop_orchestrator_heartbeat()
    except Exception:
        pass
    try:
        clear_engine_lease(task_id, tasks_dir)
    except Exception:
        pass
    try:
        from okuro.orchestrator.state import waiting_on as _waiting_on

        _kind = reason.split(":", 1)[1] if reason.startswith("park:") else ""
        append_log(task_id, {
            "type": "engine_parked",
            "reason": reason,
            # machine | user — "paused, waiting for you" only when it is you.
            "waiting_on": _waiting_on(_kind) or "user",
        }, tasks_dir)
    except Exception:
        pass


# Awaiting kinds that block on a HUMAN — reaching one of these means the
# engine should EXIT (park=engineless), not poll. Kept in sync with
# deliberation._HALT_AWAITING_KINDS minus nothing: every current halt-awaiting
# kind is a human gate. A future kind that is an internal/transient wait must
# be excluded here explicitly.
_HUMAN_PARK_AWAITING_KINDS = frozenset({
    "blocked_review", "panel_confirmation", "capability_gap",
    "discussion_proceed", "decision_gate", "timeout_cap", "subtask_approval",
    # O5 — not a human, but the same engineless park: a job step waits on a
    # durable okuro.jobs unit and the API's job watcher resumes the engine.
    "job",
})


def _leave_if_cancelled(task: Task, config: Config) -> None:
    """Exit an engine whose run the owner stopped. Both work loops call this
    on every pass, after re-reading task.yaml.

    The stop door closes the run before it kills the engine
    (``lifecycle.claim_stop``) and ``--resume`` refuses a closed run, so an
    engine only meets a cancel here when it was already past those doors —
    started a moment before the stop landed. It must not go on dispatching
    parts of a stopped run. ``.exited`` so the launcher does not restart it;
    the exit hook leaves a cancelled run alone (``halt_dead_engine``)."""
    from okuro.orchestrator.state import is_cancelled, mark_engine_exited

    if not is_cancelled({"status": task.status, "halt_reason": task.halt_reason}):
        return
    print(f"[STOPPED] {task.id}: the owner stopped this run — the engine leaves")
    mark_engine_exited(task.id, config.tasks_dir, reason="cancelled")
    try:
        stop_orchestrator_heartbeat()
    except Exception:  # noqa: BLE001
        pass
    clear_engine_lease(task.id, config.tasks_dir)
    try:
        append_log(task.id, {"type": "engine_left_stopped_run"}, config.tasks_dir)
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(0)


def _is_human_park(task: Task) -> bool:
    """True when the task is parked on a human-blocking awaiting gate.

    The single predicate both work loops consult before deciding to
    park-and-exit. status=="waiting_user" alone is sufficient (set_awaiting
    always pairs it with an awaiting record), but we also accept an awaiting
    record whose kind is human-blocking in case the status projection lags.
    """
    awaiting = getattr(task, "awaiting", None)
    if awaiting is not None and getattr(awaiting, "kind", "") in _HUMAN_PARK_AWAITING_KINDS:
        return True
    return getattr(task, "status", "") == "waiting_user"


def _park_on_human_wait(task: Task, config: Config) -> None:
    """Emit the park log + release the engine for a human-blocking wait.

    Assumes the caller has already persisted the awaiting state. Derives the
    reason from the awaiting kind for telemetry, then calls park_engine_exit.
    Caller must ``raise SystemExit(0)`` (or break + return) immediately after.
    """
    awaiting = getattr(task, "awaiting", None)
    kind = getattr(awaiting, "kind", "") or "waiting_user"
    print(f"[PARKED] {kind} — engine exiting; resolve via API to resume")
    park_engine_exit(task.id, config.tasks_dir, reason=f"park:{kind}")


def _start_job_step(task: Task, subtask: Subtask, config: Config) -> None:
    """O5 — dispatch a job step: start its durable unit instead of an agent.

    No future, no worktree, no wall clock: the subtask goes ``waiting_job``
    and the loop's no-ready branch parks the engine once nothing else runs.
    A spec the job runner refuses is a normal subtask failure.
    """
    from okuro.orchestrator import job_step

    from okuro.orchestrator.replan import InvariantRefused

    try:
        run = job_step.start(task, subtask, config.tasks_dir)
    except InvariantRefused as exc:
        # Owner, 2026-10-12 — a download no answer covers is a question for
        # the owner, never a failed part: the step's question is asked again,
        # saying what changed, and the part waits for it. Both loops start
        # job steps here, so both behave the same.
        gid = job_step.reask_consent(task, subtask, exc, config.tasks_dir)
        if gid:
            print(f"\n[ASK] {subtask.id} — download not covered, asking again ({gid}): "
                  f"{getattr(exc, 'why', '') or exc}")
            return
        print(f"\n[JOB] {subtask.id} — could not start: {exc}")
        handle_failure(subtask, task, job_step.start_failure_result(exc), config)
        return
    except Exception as exc:  # noqa: BLE001 — refused spec / store error
        print(f"\n[JOB] {subtask.id} — could not start: {exc}")
        handle_failure(subtask, task, job_step.start_failure_result(exc), config)
        return
    print(f"\n[JOB] {subtask.id} | {run['kind']} job {run['id']} — {run['state']}")
    append_log(task.id, {
        "type": "orchestrator_state",
        "state": "running",
        "label": f"Job {subtask.id} · {run['kind']} — {run['state']}"[:300],
    }, config.tasks_dir)


def _settle_job_steps(task: Task, config: Config) -> bool:
    """O5 — settle every ``waiting_job`` subtask whose job finished. True when
    any settled (the caller reloads and loops). The API's job watcher does
    the same for a PARKED engine; both go through job_step, so "settled" has
    one definition. A failed / cancelled job is normal failure handling."""
    from okuro.orchestrator import job_step

    changed = False
    for st in job_step.waiting(task):
        cond = job_step.poll(task.id, st, config.tasks_dir)
        if not cond.get("settled"):
            continue
        changed = True
        fresh = _plan_subtask(load_task(task.id, config.tasks_dir), st.id) or st
        if cond.get("state") == "done":
            if job_step.settle_done(task, fresh, cond, config.tasks_dir):
                print(f"[DONE] {fresh.id} — job {(fresh.job_run or {}).get('id')} done")
                continue
            handle_failure(fresh, task, job_step.failure_result(fresh, cond, no_deliverable=True),
                           config)
        elif job_step.settle_over_cap(task, fresh, cond, config.tasks_dir):
            # O3 = C — stopped at the owner's byte cap: an owner question.
            print(f"[ASK] {fresh.id} — the download is bigger than you allowed")
        else:
            handle_failure(fresh, task, job_step.failure_result(fresh, cond), config)
    return changed


def _terminate_recurring_run_failed(task: Task, config: Config) -> None:
    """Fix A — a recurring run must never wedge on a human gate.

    Reaching the "no ready subtasks, nothing running, not complete" state
    means a subtask failed/blocked with its retries exhausted. Parking a
    recurring run on blocked_review/waiting_user wedges it forever: it runs
    unattended on a schedule, so there is no human watching to resolve the
    gate, and every engine restart's reconciler re-parks the same stale run
    (observed 11 days after the original failure). The schedule self-heals —
    the next scheduled run supersedes this one — so mark the run terminally
    failed, record the outcome on the def (best-effort, so an adaptive def's
    next tick learns from it), then park engineless so the launcher does not
    respawn. Oneshot tasks keep the existing blocked_review/waiting_user
    surface; only ``task_type == "recurring"`` routes here.
    """
    err = ""
    for phase in task.phases:
        for st in phase.subtasks:
            if st.status in ("failed", "blocked_review") and getattr(st, "error", ""):
                err = st.error
                break
        if err:
            break

    task.status = "failed"
    try:
        update_task_status(task, config.tasks_dir)
    except Exception as exc:
        logger.warning("[%s] recurring terminal-fail status write failed: %r", task.id, exc)

    # Best-effort: record the failure on the recurring def so its
    # outcome_history / adaptive template sees it. The def may be gone
    # (e.g. media jobs migrated to the deterministic pipeline) — skip
    # silently in that case; the terminal-fail + park still stands.
    try:
        from okuro.orchestrator.recurring import load_recurring_defs, record_outcome
        rdir = getattr(config, "recurring_dir", None)
        def_id = getattr(task, "recurring_def_id", "")
        if rdir and def_id:
            for d in load_recurring_defs(rdir):
                if d.id == def_id:
                    record_outcome(
                        d, run_id=task.id, outcome="failed",
                        summary=(err or "run stuck — no subtasks ready")[:500],
                    )
                    break
    except Exception as exc:
        logger.warning("[%s] recurring record_outcome failed: %r", task.id, exc)

    print("\n[RECURRING-FAILED] No subtasks ready — terminal fail; "
          "next scheduled run supersedes.")
    try:
        append_log(task.id, {
            "type": "orchestrator_state",
            # ROCK-SOLID v5 P1.1/1.3 — this is designed supersession, not a
            # failure: the next scheduled run handles it, no action needed.
            # Was "error" + a "Task Failed" push (mismatch #13, evidence
            # inventory 2026-07-31) for something that isn't a failure.
            "state": "idle",
            "label": "Recurring run superseded — next schedule will pick it up",
        }, config.tasks_dir)
    except Exception:
        pass
    # No push notification — nothing for the user to act on; the next
    # scheduled run supersedes this one automatically.
    park_engine_exit(task.id, config.tasks_dir, reason="park:recurring_failed")


def _reap_ghost_subagent_sessions(task_id: str, tasks_dir: Path,
                                   prior_pid: int) -> int:
    """PR C — reap any subagent kill-flags whose parent engine PID is the
    prior (now-dead) engine.

    On warm-start the new engine's plan.yaml writes may collide with a
    subagent subprocess that's still streaming output into .activity.jsonl.
    The dispatcher polls ``.kill-requests/<subtask_id>`` for SIGTERM
    requests; dropping a flag is enough to make the dispatcher tear down
    its session. Returns the number of subtasks reaped.
    """
    try:
        plan_path = Path(tasks_dir) / task_id / "plan.yaml"
        if not plan_path.exists():
            return 0
        try:
            plan = yload(plan_path.read_text()) or {}
        except Exception:
            return 0
        kill_dir = Path(tasks_dir) / task_id / ".kill-requests"
        kill_dir.mkdir(parents=True, exist_ok=True)
        reaped = 0
        for phase in plan.get("phases", []) or []:
            for st in phase.get("subtasks", []) or []:
                if st.get("status") == "running":
                    flag = kill_dir / str(st.get("id", "?"))
                    try:
                        flag.write_text(
                            f"engine_warm_start prior_pid={prior_pid}"
                        )
                        reaped += 1
                    except OSError:
                        pass
        return reaped
    except Exception as exc:
        logger.warning(
            "[%s] _reap_ghost_subagent_sessions raised: %r", task_id, exc,
        )
        return 0


def _enforce_engine_lease(task: Task, tasks_dir: Path) -> None:
    """PR C — implement the 3-case lease takeover protocol.

    Raises SystemExit(0) when another live engine already owns the task —
    safer than racing on plan.yaml writes. Emits ``engine_resumed`` when
    this is a warm start (prior lease present but dead).
    """
    prior = read_engine_lease(task.id, tasks_dir)
    if prior and _lease_handed_to_me(prior):
        # B8 (I03) — our predecessor left for new code and handed the lease
        # to the launcher that started us: a planned restart, not a resume.
        try:
            append_log(task.id, {"type": "engine_restarted",
                                 "prior_pid": int(prior.get("from_pid", 0) or 0),
                                 "new_pid": os.getpid()}, tasks_dir)
        except Exception as exc:
            logger.warning("[%s] engine_restarted emit failed: %r", task.id, exc)
        write_engine_lease(task.id, tasks_dir)
        return
    if prior:
        prior_pid = int(prior.get("pid", 0) or 0)
        # Don't fight ourselves on retry-resume.
        if prior_pid and prior_pid != os.getpid() and is_engine_lease_alive(
            task.id, tasks_dir
        ):
            logger.warning(
                "[%s] engine lease held by PID %s — refusing duplicate spawn",
                task.id, prior_pid,
            )
            raise SystemExit(0)

        # Prior lease present but expired/dead → warm start.
        try:
            reaped = _reap_ghost_subagent_sessions(
                task.id, tasks_dir, prior_pid,
            )
        except Exception:
            reaped = 0
        try:
            append_log(task.id, {
                "type": "engine_resumed",
                "prior_pid": prior_pid,
                "new_pid": os.getpid(),
                "ghost_subtasks_reaped": reaped,
            }, tasks_dir)
        except Exception as exc:
            logger.warning("[%s] engine_resumed emit failed: %r", task.id, exc)

    # Cold or warm — write our own lease now.
    write_engine_lease(task.id, tasks_dir)


def _is_orchestrator_running(task_id: str) -> bool:
    """Check if an orchestrator process is running for this task."""
    try:
        config = load_config()
        pid_path = config.tasks_dir / task_id / ".orchestrator.pid"
    except Exception:
        pid_path = Path("tasks") / task_id / ".orchestrator.pid"

    if pid_path.exists():
        try:
            pid = int(pid_path.read_text().strip())
            if pid == os.getpid():
                return False
            return _is_process_alive(pid)
        except (ValueError, OSError):
            pass

    # Fallback: scan processes
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "cmdline"]):
            if proc.pid == os.getpid():
                continue
            try:
                cmdline = proc.info.get("cmdline") or []
                if any("okuro" in str(c) and "orchestrat" in str(c) for c in cmdline) and task_id in str(cmdline):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except ImportError:
        pass
    return False


def _make_parser() -> argparse.ArgumentParser:
    """Build the engine CLI argparse. Extracted from main() so tests can
    pin the front-door contract (esp. --intelligence choices) without
    spawning a task. The MCP layer's _ORCH_VALID_INTELLIGENCE must be a
    subset of the choices declared here, otherwise default values from
    the MCP tool crash the engine on spawn."""
    parser = argparse.ArgumentParser(
        description="Okuro Orchestrator",
        epilog="Examples:\n"
               '  %(prog)s "rebuild the website"\n'
               "  %(prog)s --resume task-20260210-140000\n"
               '  %(prog)s --dry-run "test task"\n'
               "  %(prog)s --list",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument("task", nargs="?", help="Task description string")
    parser.add_argument("--resume", metavar="PATH", help="Resume from existing task directory")
    parser.add_argument("--dry-run", action="store_true", help="Decompose and show plan but do not execute")
    parser.add_argument("--list", action="store_true", help="List existing tasks")
    parser.add_argument("--continue", metavar="TASK_ID", dest="continue_task",
                        help="Continue existing task with new instructions")
    parser.add_argument("--config", metavar="PATH", default=None,
                        help="Path to config.yaml (default: auto-detect)")
    parser.add_argument("--yes", action="store_true", help="Skip plan confirmation prompt")
    parser.add_argument("--brief", metavar="PATH", help="Path to briefing file (markdown)")
    parser.add_argument("--task-id", metavar="ID", help="Specify ID for a new task")
    parser.add_argument("--preferred-cli", metavar="CLI",
                        help="Override provider for this task")
    parser.add_argument("--intelligence", metavar="LEVEL",
                        choices=list(INTELLIGENCE_LEVELS),
                        default="", help='Intelligence level: low/balanced/high are aliases for "" (default tiers); "max" forces strategic planner')
    parser.add_argument("--review-trigger", metavar="MODE",
                        choices=list(REVIEW_TRIGGERS), default="",
                        help='Review trigger for this task: "per_artifact" '
                             '(one review per artifact_write) or "closeout" '
                             '(one review per complete submission). Empty '
                             'inherits the global default.')
    parser.add_argument("--mode", choices=list(MODES),
                        default="auto-execute", help="Task mode")
    parser.add_argument("--auto-execute", action="store_true", dest="auto_execute",
                        help="Explicit opt-out of M1 decision gates. Without "
                             "this flag, --intelligence max enables gates by "
                             "default so the orchestrator pauses for a user "
                             "decision before each gate-bearing phase.")
    parser.add_argument("--enable-gates", action="store_true", dest="enable_gates",
                        help="Force-enable decision gates regardless of "
                             "intelligence tier. Useful for testing M1.")
    parser.add_argument("--plan-gate", action="store_true", dest="plan_gate",
                        help="The owner approves the plan before any subtask runs "
                             "(a decision gate after decomposition; state.arm_plan_gate).")
    parser.add_argument("--required-roles", metavar="ROLES",
                        help="Comma-separated role IDs the decomposer must include")
    # Run a HAND-DRAWN workflow instead of decomposing with an LLM. The engine
    # has been able to EXECUTE one since the workflow feature landed
    # (workflow_run.phases_for_task), but nothing could START one on demand —
    # `recurring.py` was the only caller that ever set workflow_id, so an
    # ad-hoc run had no entry point at all. These two flags are that entry point.
    parser.add_argument("--workflow", metavar="ID", default=None,
                        help="Run the drawn workflow with this id (see /workflows). "
                             "The plan is COMPILED from the graph — no LLM decomposition.")
    parser.add_argument("--workflow-param", metavar="K=V", action="append", default=None,
                        dest="workflow_param",
                        help="Fill a {placeholder} in the drawn nodes' prompts. "
                             "Repeatable, e.g. --workflow-param artifact=<id> "
                             "--workflow-param who='the board'")
    parser.add_argument("--source-todo-id", metavar="UUID", default=None,
                        help="If this task was spawned from a registered todo, the todo id "
                             "to mark done on task completion")
    parser.add_argument("--source-thought-id", metavar="UUID", default=None,
                        help="If this task was spawned from an action-item embedded in a "
                             "thought, the thought id to mark resolved on task completion")
    parser.add_argument("--auto-approve-risk", metavar="LEVEL",
                        choices=list(AUTO_APPROVE_RISKS), default="none",
                        help="Skip per-subtask approval prompts up to this risk level "
                             "(default 'none' preserves the wait_for_approval flow)")
    # ROCK-SOLID v5 P5.4 — the Stream C writer, at the layer that actually
    # builds the Task. The API shells out to this parser, so a flag here is
    # what makes the field reachable from the web UI and from MCP; adding it
    # to `create_task` alone would have left the whole chain inert.
    parser.add_argument("--fast-track", action="store_true",
                        help="Fast-track profile. A phase whose subtasks are "
                             "ALL risk=LOW and whose deterministic checks pass "
                             "clean skips the critic+scorer LLM stages. "
                             "Deterministic checks are NEVER skipped; MED and "
                             "HIGH risk are always LLM-reviewed; every skip is "
                             "logged in the activity feed.")
    parser.add_argument("--audience", metavar="PERSON_ID", default="",
                        help="Stream C recipient. When set, each Stream B "
                             "artifact a subtask produces is delivered to this "
                             "person via delivery.send. Unset = no delivery, "
                             "which stays the default.")
    parser.add_argument("--delivery-channel", metavar="CHANNEL", default="",
                        help="How the delivery is rendered: markdown | marp | "
                             "microsite | tts | podcast. Defaults to markdown "
                             "when --audience is set. Ignored without it.")
    parser.add_argument("--delivery-brand", metavar="BRAND_ID", default="",
                        help="Brand override for the delivery theme. "
                             "Ignored without --audience.")
    parser.add_argument("--verify-command", metavar="CMD", default="",
                        help="Build/test gate. When set, runs in project_path "
                             "after all subtasks finalize, before flipping task "
                             "status to 'done'. Non-zero exit fails the task. "
                             "Example: 'pytest -q' or 'npm test --silent'")
    parser.add_argument("--deliberate-continuations", metavar="BOOL",
                        choices=["true", "false"], default=None,
                        help="Task-level default for the deliberation-on-"
                             "continuation toggle. 'true' runs a fresh council "
                             "for later continuations; 'false' forces single-shot. "
                             "Omit to inherit the global config default.")
    parser.add_argument("--autopilot", metavar="BOOL",
                        choices=["true", "false"], default=None,
                        help="Task-level autopilot override. 'true' auto-answers "
                             "every human gate from the profile (high-risk gates "
                             "included); 'false' forces manual gates. Omit to "
                             "inherit the global orchestrator.autopilot default.")
    # B9 — the rest of run_options.RunOptions, so every option a creator
    # holds reaches create_task (RunOptions.engine_argv writes these).
    parser.add_argument("--auto-replan", metavar="BOOL", dest="auto_replan",
                        choices=["true", "false"], default=None,
                        help="Re-plan from a step's findings: 'false' turns it "
                             "off for this task. Omit for the workflow's "
                             "declaration (else on).")
    parser.add_argument("--replan-review", metavar="BOOL", dest="replan_review",
                        choices=["true", "false"], default=None,
                        help="The re-plan phase review at each settled phase: "
                             "'false' turns it off for this task. Omit for the "
                             "workflow's declaration (else on).")
    parser.add_argument("--invariants", metavar="JSON", default=None,
                        help="Extra owner invariants (JSON {name: {what, "
                             "job_kinds, tools, option_flag}}); add-only.")
    parser.add_argument("--source", metavar="KIND[:REF]", default=None,
                        help="Who started this task (run_options.SOURCES), "
                             "recorded as task.yaml source.")
    parser.add_argument("--pre-consent", metavar="JSON", dest="pre_consent", default=None,
                        help="The owner's advance download permission from Try "
                             "(authority.validate_pre_consent record); stored as "
                             "task.yaml pre_consent.")
    parser.add_argument("--onboarding-request", metavar="ID", dest="onboarding_request",
                        default=None,
                        help="The onboarding request this planned run serves "
                             "(onboarding_binding); stored as task.yaml "
                             "onboarding_request_id.")
    return parser


# ---------------------------------------------------------------------------
# Theme E — source-change self-restart.
#
# Pre-fix: the engine subprocess is spawned by the API once and holds onto
# its loaded modules for the lifetime of the task. Editing
# dispatcher_streaming.py / engine.py / review_queue.py and restarting the
# API surface had no effect on the running engine — only SIGKILL + respawn
# picked up the new code. The launcher (api/main.py spawn_orchestrator)
# now wraps the engine in a respawn-on-clean-exit loop and we expose a
# daemon thread here that detects mtime changes on the engine's source
# footprint, writes an `engine_restart_requested` log event, and cleanly
# exits the process. The launcher's outer loop then re-execs the engine
# against the fresh modules.
#
# Acceptance gate: the `.exited` sentinel under the task directory must be
# absent when the engine exits via source-change. The launcher checks this
# sentinel BEFORE respawning — present (set by mark_engine_exited on done/
# failed/cancelled / panel return / capability gap) → terminate; absent
# → respawn.
# ---------------------------------------------------------------------------


def _default_source_watcher_paths() -> list[Path]:
    """Files whose mtime change should trigger a self-restart.

    Per the brief: src/okuro/orchestrator/*.py + src/okuro/bridge/streaming/*.py
    + src/okuro/sense/review_queue.py. Anything else in the package would
    cause spurious restarts (memory_index, role catalog files, etc.).
    """
    pkg_root = Path(__file__).resolve().parent
    okuro_root = pkg_root.parent  # .../src/okuro
    paths: list[Path] = []
    # P4.5 — RECURSIVE over orchestrator/. The previous non-recursive glob
    # covered orchestrator/*.py only, which excluded the two subpackages the
    # engine spends most of its time in: reviewer/ (the critic+scorer
    # pipeline) and api/ (state_reader, the snapshot the UI reads). A fix to
    # the reviewer could NEVER reach a live engine — it would run the old
    # pipeline until the task ended, and the source watcher would report
    # nothing to restart for.
    for p in pkg_root.rglob("*.py"):
        if p.is_file() and "__pycache__" not in p.parts:
            paths.append(p)
    streaming_dir = okuro_root / "bridge" / "streaming"
    if streaming_dir.is_dir():
        for p in streaming_dir.glob("*.py"):
            if p.is_file():
                paths.append(p)
    # Named files outside the two trees above. artifacts.py is the Stream-B
    # write path (audience inference, the dispatch-epoch guard); review_queue
    # is the verdict transport. Both are engine behaviour living in sense/.
    for rel in ("sense/review_queue.py", "sense/artifacts.py"):
        f = okuro_root / rel
        if f.is_file():
            paths.append(f)
    return paths


def _snapshot_mtimes(paths: list[Path]) -> dict[str, float]:
    """Capture (str(path), mtime) tuples in a single sweep."""
    out: dict[str, float] = {}
    for p in paths:
        try:
            out[str(p)] = p.stat().st_mtime
        except OSError:
            # File gone between glob and stat — skip; next poll picks it up.
            continue
    return out


def start_source_watcher(
    task: Optional[Task] = None,
    config: Optional[Config] = None,
    *,
    paths: Optional[list[Path]] = None,
    interval_s: float = 30.0,
    on_change: Optional[callable] = None,
    initial_snapshot: Optional[dict[str, float]] = None,
    stop_event: "Optional[threading.Event]" = None,
) -> "threading.Thread":
    """Spawn a daemon thread that watches engine source-file mtimes.

    Test seam: ``initial_snapshot`` lets unit tests inject a known
    starting state; ``on_change`` lets tests substitute a callback that
    doesn't actually ``sys.exit``. The default ``on_change`` writes the
    ``engine_restart_requested`` log event and calls ``sys.exit(0)`` so
    the launcher's respawn loop picks up the new code.

    The thread is daemon=True — engine shutdown does not wait for it.

    ``stop_event`` terminates the loop. Without it the thread was
    UNSTOPPABLE: ``while True`` with no exit condition other than a source
    change firing the callback, so a watcher that never observes one runs
    for the life of the process. That is a leak in production and, in a test
    process, an escaped thread that outlives the test which created it —
    which is exactly how it corrupted an unrelated test: the leaked thread
    sat in ``time.sleep`` while another test monkeypatched the shared
    ``time`` module, so it began driving that test's virtual clock from a
    second thread. Always pass a stop_event from a test.
    """
    import threading

    watched_paths = paths if paths is not None else _default_source_watcher_paths()
    baseline = (
        initial_snapshot if initial_snapshot is not None
        else _snapshot_mtimes(watched_paths)
    )

    def _default_on_change(changed: list[str]) -> None:
        # Best-effort log write — the launcher's outer respawn loop is
        # the real exit-route guard, the log event is for telemetry.
        if task is not None and config is not None:
            try:
                append_log(task.id, {
                    "type": "engine_restart_requested",
                    "reason": "source_change",
                    "changed_files": changed[:20],
                }, config.tasks_dir)
            except Exception as exc:
                logger.warning("source_watcher: log emit failed: %s", exc)
        logger.warning(
            "Source change detected (%d file(s)) — exiting engine for "
            "respawn against fresh modules. Changed: %s",
            len(changed), ", ".join(changed[:5]),
        )
        # Do NOT mark_engine_exited — the absence of `.exited` is the
        # launcher's signal that a respawn is intended.
        #
        # P4.5 — request, do not exit. sys.exit() here would raise SystemExit
        # in this daemon thread and end nothing else; the engine would keep
        # running the modules it already imported, having just logged that it
        # was restarting.
        global restart_requested
        restart_requested = True

    callback = on_change or _default_on_change

    def _loop() -> None:
        snapshot = dict(baseline)
        while True:
            try:
                if stop_event is not None:
                    # Interruptible wait — returns as soon as the event is set
                    # instead of sleeping out the full interval first.
                    if stop_event.wait(interval_s):
                        return
                else:
                    time.sleep(interval_s)
                current = _snapshot_mtimes(watched_paths)
                changed: list[str] = []
                for path_str, mtime in current.items():
                    prior = snapshot.get(path_str)
                    if prior is None or mtime > prior + 0.001:
                        changed.append(path_str)
                if changed:
                    callback(changed)
                    return  # callback usually sys.exit's; if not, stop watching
                snapshot = current
            except Exception as exc:  # never crash the watcher
                logger.warning("source_watcher loop error: %s", exc)

    t = threading.Thread(
        target=_loop, name="okuro-engine-source-watcher", daemon=True,
    )
    t.start()
    return t


def _refuse_closed_task(task_id: str, tasks_dir: Path, verb: str) -> None:
    """Exit before loading a task that ``state.revive_refusal`` keeps closed.

    The engine CLI is the backstop under every revive path: the API routes
    refuse first with a 409, but ``okuro orchestrator --resume``, a launcher
    respawn or any future spawner lands here. ``.exited`` is stamped so the
    launcher's respawn loop stops instead of retrying the refusal.
    """
    from okuro.orchestrator.state import mark_engine_exited, revive_refusal
    from okuro.orchestrator.yamlfast import yload

    try:
        with open(Path(tasks_dir) / task_id / "task.yaml") as f:
            data = yload(f) or {}
    except Exception:  # noqa: BLE001 — missing or half-written yaml
        return  # the load below reports a missing or broken task
    reason = revive_refusal(data, verb) if isinstance(data, dict) else None
    if not reason:
        return
    print(f"[REFUSED] {task_id}: {reason}")
    try:
        mark_engine_exited(task_id, Path(tasks_dir), reason=f"refused {verb}: closed task")
    except Exception:  # noqa: BLE001 — the refusal stands either way
        pass
    sys.exit(2)


def _respawn_as_resume(args, tasks_dir: Path) -> bool:
    """B8 (I03) — a new-task argv whose ``--task-id`` already has a task.yaml
    is a RESPAWN of that task's first engine (the launcher re-ran its argv
    after a restart or a crash), never a second creation: route it to
    ``--resume``. Before, create_task rewrote task.yaml (status pending, the
    owner's answers gone) and the loop planned again over the plan — a restart
    lost the run. Launchers written by B8 respawn with ``--resume`` themselves;
    this covers the ones already running when it deployed."""
    tid = getattr(args, "task_id", None)
    if (getattr(args, "resume", None) or getattr(args, "continue_task", None)
            or getattr(args, "dry_run", False)
            or not getattr(args, "task", None) or not tid):
        return False
    if not (Path(tasks_dir) / tid / "task.yaml").exists():
        return False
    args.resume = tid
    print(f"[RESPAWN] {tid} already exists — resuming it instead of creating it again")
    try:
        append_log(tid, {"type": "engine_respawned_as_resume",
                         "respawn": os.environ.get("OKURO_ENGINE_RESPAWN", "")}, tasks_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] respawn row not written: %r", tid, exc)
    return True


def main():
    """Parse arguments and route to appropriate action."""
    parser = _make_parser()
    args = parser.parse_args()
    install_signal_handlers()
    signal.signal(signal.SIGINT, signal_handler)

    try:
        config_path = Path(args.config) if args.config else None
        config = load_config(config_path)
    except Exception as e:
        print(f"[ERROR] Failed to load config: {e}")
        sys.exit(1)

    binary_warnings = validate_cli_binaries(config)
    if binary_warnings:
        for warning in binary_warnings:
            print(f"[WARNING] {warning}")
        print("[WARNING] Some CLI tools are missing. Subtask dispatch may fail.\n")

    if args.list:
        list_tasks(config)
        return

    _respawn_as_resume(args, config.tasks_dir)

    if args.resume:
        task_path = Path(args.resume)
        if not task_path.is_absolute():
            task_path = config.tasks_dir / task_path
        task_id = task_path.name
        _refuse_closed_task(task_id, config.tasks_dir, "resume")

        try:
            task = load_task(task_id, config.tasks_dir)
            _set_active_task(task.id, config.tasks_dir)
            config = apply_cli_preference(config, args.preferred_cli or task.preferred_cli)
            print(f"[RESUME] Loading task: {task.id}")
            print(f"Description: {task.description}")
            print(f"Status: {task.status}")

            reset_count = 0
            # R8 — never revive another live engine's in-flight work.
            _owned_elsewhere = _foreign_engine_owns(task.id, config.tasks_dir)
            for phase in task.phases:
                for st in ([] if _owned_elsewhere else phase.subtasks):
                    if st.status in ("running", "waiting_approval"):
                        st.status = "pending"
                        st.error = ""
                        reset_count += 1
            # DAG graph nodes (deliberate mode) — when the prior engine crashed
            # mid-dispatch, position/execution nodes can be stuck in 'running'.
            # The work loop treats 'running' as in-flight and never re-dispatches,
            # so d1.1-style orphans never make progress. Reset them alongside
            # subtasks so resume picks up where the crash left off.
            graph_reset = 0
            if task.graph and not _owned_elsewhere:
                for n in task.graph.nodes:
                    if n.type in ("position", "execution") and n.status == "running":
                        n.status = "pending"
                        n.started_at = ""
                        n.error = ""
                        graph_reset += 1
            if reset_count or graph_reset:
                print(
                    f"[RESUME] Reset {reset_count} orphaned subtask(s) + "
                    f"{graph_reset} graph node(s) to pending"
                )
                save_plan(task, config.tasks_dir)

            warnings = validate_task(task)
            if warnings:
                print(f"[WARN] State validation found {len(warnings)} issue(s):")
                for w in warnings:
                    print(f"  - {w}")
            print()
        except Exception as e:
            print(f"[ERROR] Failed to load task: {e}")
            sys.exit(1)

        # Theme E — daemon source-watcher.
        start_source_watcher(task, config)
        orchestrator_loop(task, config, args)

    elif args.continue_task:
        task_id = args.continue_task
        if not args.task:
            print("[ERROR] Must provide continuation instructions as task argument")
            sys.exit(1)
        _refuse_closed_task(task_id, config.tasks_dir, "continue")

        try:
            task = load_task(task_id, config.tasks_dir)
            _set_active_task(task.id, config.tasks_dir)
        except Exception as e:
            print(f"[ERROR] Failed to load task: {e}")
            sys.exit(1)

        if args.preferred_cli:
            task.preferred_cli = args.preferred_cli
        config = apply_cli_preference(config, task.preferred_cli)
        # R1 — a continuation that names a level runs at it (POST /continue
        # forwards --intelligence; this branch used to drop it). Gates are
        # re-derived exactly as create derives them; '' keeps the task's own.
        if args.intelligence:
            task.intelligence = args.intelligence
            task.gates_enabled = gates_for(
                args.intelligence,
                auto_execute=bool(getattr(args, "auto_execute", False)),
                enable_gates=bool(getattr(args, "enable_gates", False)),
                # O1 — a drawn gate stays armed across a level change.
                workflow_id=task.workflow_id,
            )

        if task.status in ("active", "planning"):
            if _is_orchestrator_running(task_id):
                print(f"[ERROR] Task {task_id} is currently {task.status} with a running orchestrator.")
                sys.exit(1)
            else:
                print(f"[WARN] Task {task_id} was '{task.status}' but no orchestrator running — overriding stale status")

        print(f"[CONTINUE] Task: {task.id}")
        print(f"[CONTINUE] Original: {task.description[:100]}")
        print(f"[CONTINUE] New instructions: {args.task}\n")

        # Persist BEFORE decomposition runs — if the planner crashes, the
        # user can still see what they asked for in the flow chart. Anchor
        # the intervention to the next phase id that decomposition will
        # produce.
        from okuro.orchestrator.state import record_intervention
        try:
            record_intervention(task.id, args.task, config.tasks_dir, kind="continuation")
        except Exception as exc:
            print(f"[WARN] Failed to record continuation intervention: {exc}")

        task.status = "planning"
        update_task_status(task, config.tasks_dir)

        # Bound the continuation-decompose context: run the M2 compressor
        # so a fresh decision-trace artifact exists for the task BEFORE
        # decompose_continuation assembles its prior-work block. The
        # decomposer inlines that trace + top-K relevance-ranked handovers
        # instead of dumping every subtask. Same compressor entry the
        # serial-dispatch brief path uses (_maybe_compress); best-effort,
        # never blocks continuation.
        _bind_bridge_usage(task.id, config.tasks_dir)
        try:
            from okuro.sense.task_events import list_events, latest_compression
            from okuro.orchestrator.compressor import run_compression

            _prior = latest_compression(task_id=task.id)
            _since = int((_prior.get("body") or {}).get("covers_seq_to") or 0) if _prior else 0
            if list_events(task_id=task.id, since_seq=_since, limit=1):
                _cres = run_compression(
                    task_id=task.id,
                    task_description=task.description,
                    project_path=getattr(task, "project_path", "") or "",
                    adrs=list(getattr(task, "adrs", []) or []),
                    task=task,
                )
                if _cres.get("ok"):
                    print(
                        f"[COMPRESS] Decision-trace refreshed "
                        f"({_cres.get('output_chars')} chars) before continuation decompose"
                    )
        except Exception as exc:
            print(f"[WARN] Pre-decompose compression skipped: {exc}")

        # Record-and-defer — root-cause fix for the continue-vs-resume double
        # decompose. The intervention is already recorded above; DO NOT
        # decompose / append / flip mode inline here. Hand off to
        # orchestrator_loop, which drains pending continuations UNDER the engine
        # lease (_drain_pending_continuations, before the completion check).
        #
        # Why the old inline path was wrong: it decomposed + appended + flipped
        # mode (deliberate→auto-execute) OUTSIDE the lease, so a concurrent
        # --resume/drain engine decomposed the SAME intervention. Result:
        # conflicting phases with broken cross-phase deps, and the mid-flight
        # mode flip made the losing engine exit and stamp a spurious `halted`.
        # append_phases already extends the DAG, so a deliberate task runs the
        # appended phases via the deliberation-loop drain guard — no mode flip.
        task.status = "active"
        update_task_status(task, config.tasks_dir)

        if args.dry_run:
            # Preview only — decompose WITHOUT persisting so the user sees the
            # plan; the authoritative decompose happens in the loop's drain.
            try:
                for _ph in decompose_continuation(args.task, task, config):
                    task.phases.append(_ph)
            except Exception as e:
                print(f"[DRY-RUN] decompose preview failed: {e}")
            print_plan(task)
            print("\n[DRY-RUN] Continuation plan preview. Not executing.")
            _mark_intended_end(task.id, config, "dry_run")
            return

        # Theme E — daemon source-watcher.
        start_source_watcher(task, config)
        orchestrator_loop(task, config, args)

    elif args.task:
        task_description = args.task
        if args.brief:
            try:
                brief_path = Path(args.brief)
                if brief_path.is_file():
                    briefing = brief_path.read_text().strip()
                    task_description = f"{args.task}\n\n---\n{briefing}"
                    print(f"[BRIEFING] Loaded from {args.brief}")
                else:
                    print(f"[WARN] Briefing file not found: {args.brief}")
            except Exception as e:
                print(f"[WARN] Failed to read briefing: {e}")

        print(f"[NEW TASK] {task_description}\n")

        # B9 — the argv IS a RunOptions (RunOptions.engine_argv wrote it);
        # read it back as one and hand it to the one creator. Gates are
        # derived inside (M1 intelligence=max / --auto-execute opt-out /
        # --enable-gates; O1 a drawn gate), never passed as a result.
        _parse_workflow_params(getattr(args, "workflow_param", None))  # typo -> exit
        try:
            run_opts = RunOptions.from_engine_args(args).validated()
        except ValueError as exc:
            raise SystemExit(f"[ERROR] {exc}")
        # R11 — validate the CLI preference BEFORE the task exists. It was
        # applied after create_task, so an unknown CLI left a task.yaml that
        # no engine would ever run.
        config = apply_cli_preference(config, args.preferred_cli)
        task = create_task(
            task_description, config.tasks_dir,
            task_id=args.task_id,
            **run_opts.create_kwargs(),
        )
        _set_active_task(task.id, config.tasks_dir)
        print(f"[CREATED] Task ID: {task.id}\n")

        if args.dry_run:
            from okuro.orchestrator.workflow_run import phases_for_task

            phases = phases_for_task(task, tasks_dir=config.tasks_dir)
            if phases is None:
                print("[DRY-RUN] Decomposing task...")
                phases = decompose_task(task_description, config, required_roles=task.required_roles or None, intelligence=task.intelligence, task_id=task.id)
            else:
                print("[DRY-RUN] Compiling drawn workflow...")
            task.phases = phases
            task.status = "planning"
            save_plan(task, config.tasks_dir)
            print_plan(task)
            print(f"\n[DRY-RUN] Plan created. Not executing.")
            print(f"To execute: okuro orchestrator --resume {task.id}")
            _mark_intended_end(task.id, config, "dry_run")
            return

        # Theme E — daemon source-watcher.
        start_source_watcher(task, config)
        orchestrator_loop(task, config, args)
    else:
        parser.print_help()
        sys.exit(1)


def _expected_artifact_path(task_id: str, subtask: Subtask, tasks_dir: Path) -> Path:
    """Resolve the legacy disk path for non-document subagent outputs.

    Stream B (subagent reports) moved to ``artifact_write(kind='report',
    task_id=…, subtask_id=…)`` in migration 035; the document is no
    longer expected on disk. This helper still resolves the historical
    file path so ``_finalize_subtask`` can fall back to a disk artifact
    when one happens to exist (e.g. older recurring tasks finishing
    mid-cutover, or a subagent that wrote screenshots / binaries via
    ``state.save_artifact`` without calling ``artifact_write``).

    Returns ``{tasks_dir}/{task_id}/artifacts/{subtask_id}-{artifact_name}.md``
    when ``artifact_name`` is set, otherwise ``{subtask_id}.md``.
    """
    artifacts_dir = tasks_dir / task_id / "artifacts"
    if subtask.artifact_name:
        return artifacts_dir / f"{subtask.id}-{subtask.artifact_name}.md"
    return artifacts_dir / f"{subtask.id}.md"


def _has_brain_artifact(task_id: str, subtask_id: str) -> bool:
    """Return True if the subagent produced at least one Stream B row.

    Replaces the disk-only ghost-completion check. Brain artifacts are
    keyed by (task_id, subtask_id) since migration 035; ``artifact_list``
    with both filters returns all reports the subagent emitted.
    """
    try:
        from okuro.sense.artifacts import artifact_list

        rows = artifact_list(
            task_id=task_id,
            subtask_id=subtask_id,
            limit=1,
            order="created_at_desc",
        )
        return bool(rows)
    except Exception as exc:
        logger.warning(
            "[%s] brain-artifact verification raised %r — treating as missing",
            subtask_id, exc,
        )
        return False


#: The reason a dispatch that left no deliverable is recorded with. Typed, so
#: the failure path reads it as the engine's own verification, never as an
#: outage (see the R2 notes in _finalize_subtask).
FAILED_DISPATCH_KIND = "no_deliverable"


def _deliverable_present(task_id: str, unit, tasks_dir: Path, *, output: str = "") -> bool:
    """The return gate's one question (lesson 211): did this unit leave the
    deliverable it was dispatched for?

    Yes when there is a Stream B row for (task, unit), or the legacy disk file
    with bytes in it (``_finalize_subtask`` Check 1 accepts the same two). A
    position node's deliverable IS its stated position, which the engine saves
    from stdout, so non-blank ``output`` counts for it too.
    """
    if _has_brain_artifact(task_id, unit.id):
        return True
    if (output or "").strip():
        return True
    try:
        expected = _expected_artifact_path(task_id, unit, tasks_dir)
        return expected.exists() and expected.stat().st_size > 0
    except (OSError, AttributeError, TypeError):
        return False


def _record_failed_dispatch(task, unit, reason: str, tasks_dir: Path) -> None:
    """Write the failed dispatch where the orchestrator's own records live
    (log.jsonl), so a dispatch that ended without its deliverable is a fact
    the parent can read — never a silent end."""
    append_log(task.id, {
        "type": "dispatch_failed",
        "subtask": unit.id,
        "role": getattr(unit, "role", ""),
        "failure_kind": FAILED_DISPATCH_KIND,
        "reason": reason,
    }, tasks_dir)
    logger.warning("[%s/%s] failed dispatch: %s", task.id, unit.id, reason)


def _closeout_gap(task, subtask, result: dict) -> dict | None:
    """The closeout block a returned subtask owes (okuro.sense.closeout.check_block): None when it carried one,
    else the open finding that marks its return partial.

    Read where a block can be: the final message (``final_message``, which the 8000-char ``output`` cuts off on a
    long run), the whole output, and the block the subagent's session recorded through session_closeout or
    session_report (contract_seams). Complements the return gate (lesson 211): that one fails a dispatch that left
    no deliverable; this one marks a dispatch that left its deliverable but no account of it.
    """
    from okuro.sense.closeout import check_block

    candidates = [result.get("final_message") or "", result.get("output") or ""]
    best = None
    for text in candidates:
        if not text.strip():
            continue
        check = check_block(text)
        if check.ok:
            return None
        if best is None or len(check.missing) < len(best.missing):
            best = check
    try:
        from okuro.sense.contract_seams import recorded_closeout

        recorded = recorded_closeout(task.id, subtask.id)
    except Exception:  # noqa: BLE001 — a lookup fault leaves only the output to judge
        recorded = None
    if recorded and check_block(recorded).ok:
        return None
    gaps = (best.missing + best.problems) if best else ["the whole block (the final message is empty)"]
    return {
        "severity": "advisory",
        "kind": "closeout_missing",
        "summary": f"{subtask.id} returned without a valid closeout block — missing: {', '.join(gaps)}",
    }


def _position_return_gate(task, node, result: dict, config) -> dict:
    """A position subagent that exited 0 with no artifact and no output cast no
    vote. It used to be marked done with an empty position, and the discussion
    counted it. Returns the result unchanged, or as a failed dispatch that the
    deliberate loop's existing failure branch then records on the node."""
    if not (result.get("success") and getattr(node, "type", "") == "position"):
        return result
    if _deliverable_present(task.id, node, config.tasks_dir,
                            output=result.get("output") or ""):
        return result
    why = (f"failed dispatch: the {node.role} position ended without its "
           "deliverable (no artifact row, empty output)")
    _record_failed_dispatch(task, node, why, config.tasks_dir)
    return {**result, "success": False, "error": why,
            "failure_kind": FAILED_DISPATCH_KIND}


def _position_closeout_check(task, node, result: dict, config) -> dict | None:
    """The closeout block a returned position owes (todo fd65e211): the same check ``_finalize_subtask`` runs on a
    role subtask (``_closeout_gap``), recorded the same way (a ``closeout_missing`` log row). The vote still counts —
    its deliverable passed the return gate — and a DAG node carries no findings list, so the gap is a logged fact,
    not a partial run. Returns the gap, or None."""
    gap = _closeout_gap(task, node, result)
    if gap:
        append_log(task.id, {"type": "closeout_missing", "subtask": node.id,
                             "summary": gap["summary"]}, config.tasks_dir)
    return gap


def _read_handover_outcome(
    task_id: str, subtask_id: str
) -> tuple[bool, str | None, dict | None]:
    """Return (handover_present, outcome, brief).

    outcome ∈ {"success","partial","failed"} or None when no row exists.
    brief is the full dict for downstream error messages / open_questions.
    Cross-process-safe equivalent of session_state["handover_written"] —
    the subagent's flag lives in its own process; the row is durable.
    """
    try:
        from okuro.sense.role_handover import read_role_handover
        ho = read_role_handover(subtask_id=subtask_id, task_id=task_id)
        if not ho:
            return (False, None, None)
        brief = ho.get("brief") or {}
        outcome = (brief.get("outcome") or "").strip().lower() or None
        return (True, outcome, brief)
    except Exception as exc:
        logger.warning(
            "[%s] role-handover verification raised %r — treating as missing",
            subtask_id, exc,
        )
        return (False, None, None)


def _record_owner_questions(task: Task, subtask: Subtask, config: Config) -> None:
    """Record the questions this part's newest handover addresses to the
    owner (``owner_questions``). Best-effort: a failure here never fails the
    part — the prose stays in the handover either way."""
    try:
        from okuro.orchestrator.owner_questions import record_from_handover
        from okuro.sense.role_handover import read_role_handover

        ho = read_role_handover(subtask_id=subtask.id, task_id=task.id)
        if ho:
            rdir = getattr(config, "recurring_dir", None)
            record_from_handover(task.id, subtask.id, config.tasks_dir,
                                 handover=ho, recurring_dir=rdir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] recording owner questions failed: %r", subtask.id, exc)


def _advise_phase_findings(task: Task, phase, subtasks: list, review_result: dict,
                           config: Config) -> None:
    """WP A4 — an ADVISORY phase check that did not pass: its findings become
    caveats on each part (``open_findings``, which completion_caveats reads,
    so the run ends ``completed_partial`` rather than a clean done) and one
    log row says so. Nothing parks, nothing re-runs. A check that could not
    run at all (reviewer unavailable) leaves that fact as the caveat."""
    findings = [dict(f) for f in (review_result.get("critic_findings") or [])
                if isinstance(f, dict)]
    unavailable = bool(review_result.get("critic_infra_error"))
    if unavailable or not findings:
        findings.append({
            "severity": "advisory",
            "summary": ("the quality check could not run (reviewer unavailable) — "
                        "this step was not reviewed" if unavailable else
                        f"the quality check did not pass ({review_result.get('verdict')})"),
        })
    for st in subtasks:
        sid = getattr(st, "id", "")
        if not sid:
            continue
        prior = list(getattr(st, "open_findings", None) or [])
        update_subtask(task.id, sid, {"open_findings": prior + findings}, config.tasks_dir)
    append_log(task.id, {
        "type": "review_advisory",
        "phase_id": getattr(phase, "id", None),
        "verdict": review_result.get("verdict"),
        "subtasks": [getattr(st, "id", "") for st in subtasks],
        "findings": len(findings),
        "reviewer_unavailable": unavailable,
    }, config.tasks_dir)
    print(f"[M3 REVIEW] phase {getattr(phase, 'id', '?')} — advisory: "
          f"{review_result.get('verdict')} recorded as {len(findings)} caveat(s), advancing")


def _maybe_run_m3_review_gate(task: Task, phase, config: Config) -> list[str]:
    """Run the M3 reviewer pipeline as a post-phase gate (``_m3_review_gate``)
    and close its round with what the run does next (U3 r2): the reset
    parts re-run (``fixing``), the step waits for the owner (``needs_you``,
    blocked_review), a failed check the run went on with (``accepted``), or
    ``passed``. Same return as ``_m3_review_gate``."""
    from okuro.orchestrator.api.projection import review_outcome
    from okuro.orchestrator.reviewer.pipeline import close_review_round

    ctx: dict = {}
    rerun_ids: list[str] = []
    finished = False
    try:
        rerun_ids = _m3_review_gate(task, phase, config, ctx)
        finished = True
        return rerun_ids
    finally:
        if "out" in ctx:
            out = ctx["out"] or {}
            outcome = review_outcome(out.get("verdict") or "FAIL")
            if outcome != "passed":
                if not finished:
                    outcome = "not_passed"
                elif getattr(phase, "status", "") == "blocked_review":
                    outcome = "needs_you"
                elif rerun_ids:
                    outcome = "fixing"
                elif outcome != "needs_you":
                    outcome = "accepted"      # the run went on with the failed check
            close_review_round(task, ctx["review_phase"], config.tasks_dir, out,
                               outcome=outcome, round_no=ctx["round"][0],
                               max_rounds=ctx["round"][1])


def _m3_review_gate(task: Task, phase, config: Config, ctx: dict) -> list[str]:
    """Run the M3 reviewer pipeline as a post-phase gate.

    Returns the list of subtask ids that were reset to pending because
    the verdict was FAIL on load-bearing findings. Empty list means the
    phase passed (or had a planned reviewer subtask — backward-compat
    bypass — or the bridge was unavailable). Caller advances the phase
    only when the returned list is empty.

    Best-effort: any exception is swallowed and an empty list returned so
    the engine never blocks on a reviewer crash. Tests can call
    ``okuro.orchestrator.reviewer.pipeline.run_review`` directly with
    ``strict=True`` to surface failures.
    """
    from okuro.orchestrator.reviewer.pipeline import (
        run_review, has_planned_reviewer, rerun_subtasks_from_verdict,
    )
    if has_planned_reviewer(phase):
        logger.info(
            "M3 review gate skipped for phase %s — planned reviewer subtask present (backward-compat)",
            getattr(phase, "id", "?"),
        )
        return []
    # Re-plan primitive — a superseded step has no deliverable to judge (it
    # signalled "cannot proceed here", or a re-plan replaced it). Reviewing it
    # is the Orbit loop: FAIL on formalities until the cap. The reviewer sees
    # a view of the phase without them; ``phase`` itself stays the object the
    # status writes below act on.
    _all_subs = list(getattr(phase, "subtasks", []) or [])
    _reviewable = [st for st in _all_subs if getattr(st, "status", "") != "superseded"]
    if not _reviewable:
        logger.info("M3 review gate skipped for phase %s — every subtask superseded",
                    getattr(phase, "id", "?"))
        return []
    # WP A4 — the drawn nodes' review mode (strictest wins: one part with
    # today's reviewer keeps today's gate). ``off``: no check on this phase.
    from okuro.orchestrator.reviewer.profiles import (
        REVIEW_ADVISORY, REVIEW_OFF, phase_review_mode,
    )
    _review_mode = phase_review_mode(_reviewable)
    if _review_mode == REVIEW_OFF:
        logger.info("M3 review gate skipped for phase %s — its steps set review: off",
                    getattr(phase, "id", "?"))
        return []
    review_phase = phase
    if len(_reviewable) != len(_all_subs):
        import copy as _copy
        review_phase = _copy.copy(phase)
        review_phase.subtasks = _reviewable
    # P0-5 — skip M3 on divergent-by-design phases. Multiperspective
    # research is supposed to surface disagreements across siblings (4
    # role positions on the same 7 decision axes will not agree by
    # construction). Gating such a phase with a reviewer that scores
    # cross-deliverable consistency forces 3 retries + retries-cap
    # advance — wasted LLM spend for zero forward progress. The
    # *next* phase (solution-architect synthesis) is where convergence
    # is the contract; review fires there.
    #
    # Detection heuristic: every subtask in the phase has empty
    # `dependencies` AND there are 2+ subtasks. A phase with even one
    # internal dep is sequential — convergence is part of its contract
    # — fire as usual.
    subtasks = _reviewable
    if len(subtasks) >= 2 and all(
        not (getattr(st, "dependencies", []) or []) for st in subtasks
    ):
        logger.info(
            "M3 review gate skipped for phase %s — divergent-by-design "
            "(parallel siblings with no inter-subtask deps); convergence "
            "is the next phase's contract.",
            getattr(phase, "id", "?"),
        )
        print(
            f"\n[M3 REVIEW] phase {phase.id} ({phase.name}) — "
            f"SKIPPED (parallel/divergent; review fires at synthesis)"
        )
        return []
    print(f"\n[M3 REVIEW] phase {phase.id} ({phase.name}) — running deterministic→critic→scorer")

    # Inline marker — emit one ``review_starting`` row per real subtask of
    # the phase under review into ``.activity.jsonl``. The FE activity feed
    # interleaves reviewer:phase{N}:* rows under each subtask of phase N, so
    # the user sees the reviewer judging their work in the same panel as
    # the subtask's own activity. Tagged with the subtask's own id+role so
    # the feed's per-subtask filter (selectedSubtaskId) picks it up.
    task_dir = config.tasks_dir / task.id
    # Round markers (review_starting / review_complete) are emitted by
    # run_review itself — one owner for both review drivers.

    # WP7 — thread the engine's resolved tasks_dir so the reviewer's emit
    # helpers + deterministic file checks resolve against the SAME tasks
    # directory the engine dispatched under (not the DEFAULT). Under a
    # non-default --config this is what stops the review path from emitting
    # to / checking the wrong tasks_dir.
    # P5 (#6) — arm the phase-gate critic's verification block. On a re-review
    # (after rerun_subtasks_from_verdict reset + re-dispatch), the subtasks carry
    # the prior round's findings on review_findings (P5 reset stamp); pass them as
    # prior_findings so the critic VERIFIES each (resolved/still-open) instead of
    # re-hunting a fresh set — the DAG-path equivalent of the session loop's
    # prev_findings. Empty on a clean first review (no carried findings → fresh).
    # The verify pass self-corrects any stale item (resolved → dropped).
    _phase_prior_findings: list = []
    for _st in getattr(review_phase, "subtasks", []) or []:
        _phase_prior_findings.extend(getattr(_st, "review_findings", None) or [])
    # U3 r2 — the round, for the owner: attempt = retries + 1 (the grain the
    # convergence row below uses); a DAG run re-runs a failed check up to
    # max_retries times, a phase-loop run asks the owner after one round.
    _k = max((int(getattr(st, "retries", 0) or 0) for st in subtasks), default=0) + 1
    _dag = bool(getattr(task, "graph", None) and getattr(task.graph, "nodes", None))
    _n = (int(getattr(getattr(config, "execution", None), "max_retries", DEFAULT_MAX_RETRIES)
              or 0) + 1) if _dag else _k
    review_result = run_review(
        task=task, phase=review_phase, persist_event=True, strict=False,
        tasks_dir=config.tasks_dir, round_no=_k, max_rounds=max(_n, _k),
        defer_complete=True,
        prior_findings=_phase_prior_findings or None,
        # Reviewer runs on the task's provider (cli_default, set by
        # apply_cli_preference) so `preferred_cli=codex` reviews on openai too —
        # not hard-pinned to claude. None → run_review's claude default.
        provider=(getattr(config, "cli_default", None) or None),
        # getattr-guarded: production Config carries .orchestrator; partial
        # test/legacy configs degrade to None → run_review keeps legacy fallback.
        review_model=getattr(getattr(config, "orchestrator", None), "review_model", None),
        review_model_conceptual=getattr(
            getattr(config, "orchestrator", None), "review_model_conceptual", None
        ),
        # S1/S5 gap 4 — the citation gate, armed per PHASE. `True` when the
        # plan says so; `None` — NOT `False` — when it does not, because
        # None is what makes run_review read
        # `orchestrator.review_quote_verification`, and passing False would
        # make a phase that merely stays silent DISARM the global switch
        # the config owner turned on.
        quote_verification=(
            True if getattr(phase, "quote_verification", False) else None
        ),
    )
    ctx.update(out=review_result, review_phase=review_phase, round=(_k, max(_n, _k)))
    verdict = review_result.get("verdict", "FAIL")
    # Closing marker — emit one ``review_complete`` row per subtask, tagged
    # with the verdict so the per-subtask feed shows the outcome inline.
    # load_bearing_findings count comes from the review_result (already
    # surfaced in the verbose print below).
    _load_bearing = len([
        f for f in (review_result.get("critic_findings") or [])
        if (f or {}).get("severity") == "load_bearing"
    ])
    # P3.9 — the phase-gate driver joins the round timeline.
    #
    # `convergence_telemetry` is the ONLY store keyed by (subtask, attempt);
    # everything else this reviewer emits is phase-scoped, and the durable
    # `verdict` event is filed under a synthetic `reviewer-phase-N` id. Until
    # now only the SESSION-LOOP driver (dispatcher_streaming) published these
    # rows, so a phase-gate review left no per-subtask round trace at all and
    # the timeline would have silently covered one driver of two.
    #
    # One row per subtask in the phase, because that is the grain the timeline
    # reads — a phase gate reviews them together, so they share a verdict and
    # an attempt. `stage_timings` rides along from run_review (P0.5), which is
    # what lets a 30 ms deterministic round leave the same visible trace as a
    # 4-minute LLM one.
    try:
        from okuro.sense.task_events import append_event as _append_event

        _timings = review_result.get("stage_timings") or {}
        for st in subtasks:
            _sid = getattr(st, "id", "") or ""
            if not _sid:
                continue
            _body = {
                "subtask_id": _sid,
                # min_length=1 on the model. A phase gate reviews the phase's
                # whole output rather than one artifact, so it is named for
                # what it is instead of being left empty (which the schema
                # rejects — silently, into the best-effort except below).
                "artifact_id": f"phase-{phase.id}",
                "attempt": int(getattr(st, "retries", 0) or 0) + 1,
                "verdict": verdict,
                "findings_count": len(review_result.get("critic_findings") or []),
                "open_findings": _load_bearing,
                "resolved_findings": 0,
                "reason": "phase gate",
                "ts": utc_now_naive().isoformat(),
            }
            if _timings:
                _body["stage_timings"] = dict(_timings)
            _append_event(
                task_id=task.id, subtask_id=_sid,
                event_type="convergence_telemetry", body=_body,
                from_role=getattr(st, "role", "") or "",
                created_by="engine-phase-gate",
            )
    except Exception as _exc:  # pragma: no cover - telemetry is best-effort
        logger.warning("phase-gate convergence_telemetry emit failed: %r", _exc)
    det = review_result.get("deterministic", {})
    print(
        f"[M3 REVIEW] verdict={verdict} "
        f"det_failed={det.get('failed_checks', 0)} "
        f"det_load_bearing={det.get('load_bearing_failures', 0)} "
        f"critic_findings={len(review_result.get('critic_findings') or [])} "
        f"event={review_result.get('verdict_event_id') or 'none'}"
    )
    if verdict not in ("FAIL", "NEEDS_USER"):
        return []
    if _review_mode == REVIEW_ADVISORY:
        # WP A4 — an advisory check never parks on the owner and never
        # re-runs work: its findings ride on the parts as caveats (the run
        # reads completed_partial for them) and the phase advances.
        _advise_phase_findings(task, phase, _reviewable, review_result, config)
        return []
    # Escalate-only for the auto-execute + session-loop path (post-WP3).
    # Session-loop is the authoritative per-artifact reviewer there — it
    # reviewed/patched every artifact in-session before the subtask was marked
    # done. A FAIL from the M3 phase-gate (which runs only on synthesis phases)
    # is then a cross-subtask concern, NOT a per-artifact defect to re-dispatch:
    # the old reset+re-dispatch oscillated against the session-loop verdict (a
    # passed subtask got reset, re-ran, passed session-loop again, M3-FAILed
    # again — observed: one subtask re-dispatched 14x). So for that path we do
    # NOT reset; we surface the finding to the user via blocked_review below.
    # DELIBERATE/DAG mode has no session-loop review, so its reset+re-dispatch
    # retry is the only review loop it has — keep it unchanged there.
    _has_dag = bool(getattr(task, "graph", None) and getattr(getattr(task, "graph", None), "nodes", None))
    # NEEDS_USER is a user-decision request, not a per-artifact defect — never
    # reset+re-dispatch it; fall straight through to blocked_review so the user
    # is asked. Only a plain FAIL drives the DAG rerun loop.
    if _has_dag and verdict == "FAIL":
        rerun_ids = rerun_subtasks_from_verdict(
            task=task, phase=phase, review_result=review_result, config=config,
        )
    else:
        rerun_ids = []
    # P0-A — retries-cap → blocked_review, NOT silent advance. Audit
    # problem 8: rerun_subtasks_from_verdict skips subtasks at max_retries,
    # so a FAIL verdict on capped subtasks returns []. Pre-fix the engine
    # treated [] as "OK to advance" — phase silently advanced past a FAIL
    # verdict, downstream phases ran against broken artifacts. Now: if
    # any subtask on this phase is already at the cap, the gate has
    # exhausted its retry budget; flip phase.status to "blocked_review"
    # and surface to the user instead of advancing.
    # P0 — a reviewer TRANSPORT fault (critic_infra_error: bridge timeout /
    # unparseable JSON) previously fell through this guard (`and not
    # critic_infra_error`) and let the phase advance SILENTLY — shipping work
    # that was never actually reviewed, with no escalation to the user. That
    # violates "honest about needing human intervention". Now a
    # reviewer-unavailable phase ALSO escalates to blocked_review (recoverable
    # via override/retry once the reviewer is healthy) rather than advancing.
    reviewer_unavailable = bool(review_result.get("critic_infra_error"))
    if not rerun_ids:
        max_retries = getattr(getattr(config, "execution", None), "max_retries", DEFAULT_MAX_RETRIES)
        # Escalate on ANY phase-level FAIL. Session-loop already reviewed each
        # artifact and we no longer re-dispatch (above), so there is no per-phase
        # retry budget to exhaust first — surface every subtask in the phase.
        capped = [
            getattr(st, "id", "") for st in getattr(phase, "subtasks", []) or []
            if getattr(st, "id", "")
        ]
        if capped:
            # F1 — continue-on-exhausted-review. When the operator opts in, a
            # FAIL verdict whose retry budget is spent does NOT park for a
            # human: classify the failure, emit a `review_overridden` event so
            # it is logged (never silently dropped), and advance the phase like
            # a PASS. NEEDS_USER is a genuine decision request — it is never
            # auto-overridden here; it still parks below.
            if (
                getattr(getattr(config, "execution", None),
                        "continue_on_review_exhausted", False)
                and verdict == "FAIL"
            ):
                load_bearing = int((det or {}).get("load_bearing_failures", 0) or 0)
                classification = {
                    "class": "reviewer_unavailable" if reviewer_unavailable else "reviewer_fail",
                    "severity": "high" if (load_bearing or reviewer_unavailable) else "medium",
                    "reviewer_unavailable": reviewer_unavailable,
                    "load_bearing_failures": load_bearing,
                    "critic_findings": len(review_result.get("critic_findings") or []),
                }
                append_log(task.id, {
                    "type": "review_overridden",
                    "phase_id": phase.id,
                    "verdict": verdict,
                    "capped_subtasks": capped,
                    "classification": classification,
                    "reason": "continue_on_review_exhausted",
                }, config.tasks_dir)
                print(
                    f"\n[REVIEW-OVERRIDE] phase {phase.id} — FAIL after "
                    f"{max_retries} retries on {', '.join(capped)}; "
                    f"continue_on_review_exhausted ON → classified "
                    f"{classification['class']}/{classification['severity']}, advancing."
                )
                try:
                    _emit_orchestrator_state(
                        task, state="idle",
                        label=(f"{_step(phase.id)} review overridden "
                               f"({classification['severity']}) — continuing"),
                        tasks_dir=config.tasks_dir,
                    )
                except Exception:
                    pass
                # Advance exactly like a PASS verdict: no park, no reset.
                return []
            # S1 = B (owner, 2026-10-10) — the autopilot may accept a failed
            # check, in-engine and on the record (actor "autopilot"). A check
            # that could not RUN (transport fault) is not a failed check.
            if not reviewer_unavailable and _autopilot_accept_failed_check(
                    task, phase, capped, review_result, config):
                return []
            from okuro.orchestrator.state import set_awaiting, set_phase_status
            # The check waits for the owner's answer to the AI's own question
            # (reviewer NEEDS_USER on an open_question) — said so, with the
            # question; the part that asked is the one a note re-runs.
            asked = ([] if reviewer_unavailable or verdict != "NEEDS_USER"
                     else [q for q in review_result.get("open_questions") or []
                           if str(q.get("part_id")) in set(map(str, capped))])
            asking = sorted({str(q["part_id"]) for q in asked}) or capped
            # C7 — set_phase_status flips phase.status, calls save_plan, AND
            # emits a canonical phase_status_changed event so FE consumers
            # see the transition through the state-change allowlist.
            try:
                set_phase_status(task, phase, "blocked_review", config.tasks_dir)
            except Exception as exc:
                logger.warning("blocked_review set_phase_status failed: %r", exc)
            append_log(task.id, {
                "type": "phase_blocked_by_review_cap",
                "phase_id": phase.id,
                "verdict": verdict,
                "capped_subtasks": asking,
                "critic_findings": len(review_result.get("critic_findings") or []),
                **({"cause": "agent_question", "question": asked[0]["question"]}
                   if asked else {}),
            }, config.tasks_dir)
            append_log(task.id, {
                "type": "orchestrator_state",
                # ROCK-SOLID v5 P1.1 — healthy-but-waiting, not a failure.
                # "error" made this the stuck red pill (347 post-resolution
                # red rows measured on task-20260730-233206).
                "state": "waiting",
                "label": (
                    f"{_step(phase.id)} blocked — the AI asks you on "
                    f"{', '.join(_part(p) for p in asking)}" if asked else
                    f"{_step(phase.id)} blocked — reviewer FAIL after "
                    f"{max_retries} retries on {', '.join(capped)}"
                ),
            }, config.tasks_dir)
            print(
                f"\n[BLOCKED-REVIEW] phase {phase.id} — retries cap hit on "
                f"{', '.join(capped)}; user override required."
            )
            try:
                from okuro.orchestrator.gate_messages import humanize_gate as _hg
                if asked:
                    _gm = _hg("blocked_review", "agent_question", {
                        "phase_id": phase.id, "subtask_id": asking[0],
                        "question": asked[0]["question"],
                        "check_passed": bool(review_result.get("check_passed")),
                        "raw_reason": "phase-level reviewer: an open question to the owner"})
                else:
                    _gm = _hg(
                        "blocked_review",
                        "infra" if reviewer_unavailable else "reviewer",
                        {"phase_id": phase.id, "rounds": 1,
                         "raw_reason": ("phase-level reviewer unavailable (transport fault)"
                                        if reviewer_unavailable
                                        else "phase-level reviewer flagged an issue across the completed work")},
                    )
                set_awaiting(
                    task, config.tasks_dir,
                    kind="blocked_review",
                    message=_gm.to_message(),
                    endpoint=f"/api/tasks/{task.id}/phases/{phase.id}/override-blocked-review",
                    payload={
                        "phase_id": phase.id,
                        "presentation": _gm.to_presentation(),
                        "capped_subtasks": asking,
                        **({"cause": "agent_question", "question": asked[0]["question"],
                            "open_questions": asked,
                            "check_passed": bool(review_result.get("check_passed"))}
                           if asked else {}),
                        "verdict": verdict,
                        "critic_findings": review_result.get("critic_findings") or [],
                        # Raw findings are the reviewer's vocabulary, not the
                        # user's. Attach a phrased version so the UI can ask a
                        # question a person can actually answer; absent on any
                        # failure, and the UI falls back to the raw list.
                        **_brief_payload(
                            review_result.get("critic_findings") or [],
                            task, capped,
                        ),
                    },
                )
                _emit_orchestrator_state(
                    task, state="waiting", label=f"{_step(phase.id)} blocked — needs you",
                    tasks_dir=config.tasks_dir,
                )
            except Exception as exc:
                logger.warning("blocked_review set_awaiting failed: %r", exc)
            # Return the capped IDs so the caller's `if rerun_ids: continue`
            # branch keeps the loop from advancing the phase. They aren't
            # actually being re-dispatched — they're parked.
            return list(capped)
    # DP10 — when a DAG is present (deliberate mode) mirror each subtask
    # reset to its execution node. rerun_subtasks_from_verdict calls
    # update_subtask which only rewrites plan.yaml; the graph node would
    # otherwise stay "done" and the deliberate loop would never re-pick
    # the reset subtask. The auto-execute path has no graph so the block
    # is a no-op there.
    if rerun_ids and getattr(task, "graph", None) and getattr(task.graph, "nodes", None):
        from okuro.orchestrator.state import update_node
        graph_node_ids = {n.id for n in task.graph.nodes}
        for sid in rerun_ids:
            if sid not in graph_node_ids:
                continue
            try:
                update_node(task.id, sid, {
                    "status": "pending",
                    "error": "",
                    "started_at": "",
                    "completed_at": "",
                }, config.tasks_dir)
            except (ValueError, OSError) as exc:
                logger.warning(
                    "M3 review gate: DAG node %s reset failed (%s) — "
                    "subtask is pending but DAG status may be stale",
                    sid, exc,
                )
    return rerun_ids


# ────────────────────────────────────────────────────────────────────────────
# Shared loop primitives
#
# Both `orchestrator_loop` (auto-execute) and `deliberation_loop` (deliberate
# mode) iterate over work units, check gates, dispatch, and review. Pre-fix
# every milestone primitive lived in one loop but not the other — M1 lived in
# orchestrator_loop alone (deliberate never paused on gates), handle_failure
# retry+cascade lived in orchestrator_loop alone (deliberate timeouts were
# permanent), orchestrator_state running events lived in orchestrator_loop
# alone (deliberate's InlineThinker pill stayed silent). Every new feature
# required two writes and every audit found the gap on retry.
#
# These helpers centralise the primitives: one call site per loop body,
# one implementation. Future milestones land here and apply to both modes.
# ────────────────────────────────────────────────────────────────────────────


def _pause_on_pending_gate(task: Task, config: Config) -> bool:
    """M1 + B3 — pose the first question that may be put to the owner NOW.

    Returns True when the engine paused (caller should `continue` its loop).
    Returns False when no question is posable (caller proceeds to dispatch).
    Idempotent — if called repeatedly with the same pending gate, each call
    re-enters wait_for_decision which polls until status changes.

    B3 — a question is posed when it is POSABLE (``state.question_wait_reason``:
    earlier steps finished, its basis exists, no plan change queued, no job in
    flight earlier, task not ended), not merely pending. A later question no
    longer parks the run before step 1 (matrix G01); its own step stays held
    by the scheduler. The plan approval still blocks everything.
    """
    if not task.phases:
        return False
    blocking = pending_decision_gates(task)
    if not blocking:
        return False
    phase_id, gate = blocking[0]
    # verdict-has-examples — a make-live question whose test made no result is
    # never put to the owner: the run goes back to its agent (Onboard → Test →
    # the question again), which retires this one. The caller's loop re-reads
    # the plan and dispatches the round.
    try:
        from okuro.orchestrator.golive import route_back
        if route_back(task, phase_id, gate, config.tasks_dir):
            print(f"[VERDICT] gate {gate.id}: okuro's test had nothing to judge — "
                  "back to the agent, the question comes after the next test")
            return True
    except Exception as exc:  # noqa: BLE001 — the question is posed as before
        logger.warning("decision_gate %s: route back failed — %r", gate.id, exc)
        # what got written before the failure decides: a question it already
        # retired is never posed from this stale object
        task = load_task(task.id, config.tasks_dir)
        again = [(pid, g) for pid, g in pending_decision_gates(task) if pid == phase_id]
        if not again:
            return True
        phase_id, gate = again[0]
    wait_for_decision(phase_id, gate, task, config)
    return True


def _autopilot_accept_failed_check(task: Task, phase, capped: list, review_result: dict,
                                   config: Config, *, part_failed: bool = False) -> bool:
    """S1 = B — on a step's failed quality check the autopilot MAY accept
    anyway (a recurring run always gets an answer: autopilot.never_parks).

    O1 = B (owner, 2026-10-11) — the same path for a step whose part FAILED
    for good (``part_failed``: it produced nothing). The part stays
    ``failed`` with "failure accepted by autopilot"; nothing is marked as a
    failed check, and the question names the failure instead.

    On "override": the same accept core as the owner's route
    (state.accept_capped_subtasks), an accept-anyway decision record with
    actor "autopilot" / surface "engine" (authority.accept_anyway_adr), the
    step closed, and a ``phase_override_blocked_review`` log row carrying the
    actor — the feed shows "accepted by your autopilot". Returns True when it
    accepted (the caller advances); False parks for the owner as before."""
    from okuro.orchestrator import authority as _auth
    from okuro.orchestrator.autopilot import autopilot_gate
    from okuro.orchestrator.state import (
        accept_capped_subtasks, save_plan, save_task_meta, set_phase_status,
    )

    findings = list(review_result.get("critic_findings") or [])
    issue = "; ".join(str((f or {}).get("summary") or "") for f in findings[:3])
    if part_failed:
        errors = review_result.get("errors") or {}
        message = (f"{_step(phase.id)}: {len(capped)} of {len(phase.subtasks)} parts failed: "
                   + "; ".join(f"{k}: {v}" for k, v in errors.items()))[:600]
    else:
        # the review's FAIL is this branch's evidence (gate_messages words)
        from okuro.orchestrator.gate_messages import CHECK_FAILED_SUBJECT

        message = f"{CHECK_FAILED_SUBJECT.format(step=_step(phase.id))}: {issue}"[:600]
    payload = {"phase_id": phase.id, "capped_subtasks": list(capped),
               "verdict": review_result.get("verdict"), "message": message}
    if part_failed:
        payload["reason"] = "part_failed"
    try:
        chosen = autopilot_gate(
            config, task, config.tasks_dir, kind="blocked_review", options=["override"],
            payload=payload, ctx={"phase_id": phase.id},
        )
    except Exception as exc:  # noqa: BLE001 — no answer = park for the owner
        logger.warning("autopilot on failed quality check failed: %r", exc)
        return False
    if chosen != "override":
        return False
    try:
        _auth.check_accept_anyway(_auth.AUTOPILOT, _auth.ENGINE_SURFACE)
    except _auth.AuthorityRefused:
        return False

    fresh = load_task(task.id, config.tasks_dir)
    fp = next((p for p in fresh.phases if p.id == phase.id), None)
    if fp is None:
        return False
    hit = {str(c) for c in capped}
    for st in fp.subtasks or []:
        if str(st.id) in hit and not part_failed:
            st.review_state = "failed"           # the check failed on these parts
    accepted = accept_capped_subtasks(
        fp, lambda sid: _has_brain_artifact(task.id, sid), by="autopilot")
    adr = _auth.accept_anyway_adr(fresh, phase.id, accepted or sorted(hit),
                                  actor=_auth.AUTOPILOT, surface=_auth.ENGINE_SURFACE,
                                  findings=findings,
                                  cause="part_failed" if part_failed else "quality_check")
    fresh.adrs = list(fresh.adrs or []) + [adr]
    save_plan(fresh, config.tasks_dir)
    save_task_meta(fresh, config.tasks_dir)
    set_phase_status(fresh, fp, "done", config.tasks_dir)
    append_log(task.id, {
        "type": "phase_override_blocked_review", "phase_id": phase.id,
        "reset_subtasks": accepted, "actor": _auth.AUTOPILOT,
        "surface": _auth.ENGINE_SURFACE, "findings": len(findings),
    }, config.tasks_dir)
    # Mirror into the caller's in-memory task, so its next save_plan /
    # save_task_meta does not write the old state back over this.
    by_id = {str(st.id): st for st in fp.subtasks or []}
    for st in phase.subtasks or []:
        f = by_id.get(str(st.id))
        if f is not None:
            st.status, st.review_state = f.status, f.review_state
            st.output_summary, st.error = f.output_summary, f.error
    phase.status = fp.status
    task.adrs = fresh.adrs
    what = "failed part(s)" if part_failed else "failed quality check"
    print(f"\n[AUTOPILOT] {_step(phase.id)}: {what} accepted anyway "
          f"({', '.join(accepted) or 'no part'}) — recorded as the autopilot")
    return True


def _repark_failed_quality_check(task: Task, config: Config) -> bool:
    """B3 (I01) backstop — a failed quality check whose park record a verb or
    raw writer dropped is parked again, from its CAUSE.

    The phase is still ``blocked_review`` (nothing answered it: try again and
    accept anyway both move it), so the run must not go on. Before, the next
    phase dispatched past the FAIL (probe E3). Returns True when it re-parked
    (caller exits the engine like any human park)."""
    from okuro.orchestrator.state import failed_quality_checks, set_awaiting

    if getattr(task, "awaiting", None) is not None:
        return False
    checks = failed_quality_checks(task)
    if not checks:
        return False
    c = checks[0]
    from okuro.orchestrator.gate_messages import blocked_step_words, check_failed
    from okuro.orchestrator.state import park_evidence

    # the park record was dropped: what is left is the step's evidence — a
    # review's findings, or a part that SHIPPED and whose review failed. A
    # part that failed carries review_state "failed" too: no evidence alone.
    phase = next((p for p in task.phases if p.id == c["phase_id"]), None)
    shipped_but_failed = phase is not None and any(
        st.status == "done" and getattr(st, "review_state", "") == "failed"
        for st in phase.subtasks)
    failed_check = check_failed(findings=c["findings"]) or shipped_but_failed
    try:
        from okuro.orchestrator.gate_messages import humanize_gate as _hg

        _gm = _hg("blocked_review", "reviewer" if failed_check else "subagent_fail", {
            "phase_id": c["phase_id"], "rounds": 1, "attempts": 1,
            "raw_reason": ("the quality check of this step failed and is not answered yet"
                           if failed_check else "a part of this step failed and is not "
                                                "answered yet")})
        message, presentation = _gm.to_message(), _gm.to_presentation()
    except Exception:  # noqa: BLE001 — the park itself matters, not its wording
        message = blocked_step_words(c["phase_id"], **park_evidence(c))["subject"]
        presentation = {}
    # B4 (I07) — a step parked because a part FAILED (no review on it) is
    # re-parked as what it is, not as a quality check.
    part_failed = (not failed_check and phase is not None and bool(c["subtask_ids"])
                   and all(st.status == "failed" for st in phase.subtasks
                           if st.id in set(c["subtask_ids"])))
    set_awaiting(
        task, config.tasks_dir, kind="blocked_review", message=message,
        endpoint=f"/api/tasks/{task.id}/phases/{c['phase_id']}/override-blocked-review",
        payload={"phase_id": c["phase_id"], "capped_subtasks": c["subtask_ids"],
                 "critic_findings": c["findings"], "presentation": presentation,
                 "restored": True, **({"reason": "part_failed"} if part_failed else {}),
                 # the evidence the words read (gate_messages.check_failed)
                 **({"verdict": "FAIL"} if failed_check else {})},
    )
    append_log(task.id, {"type": "quality_check_reparked", "phase_id": c["phase_id"],
                         "findings": len(c["findings"])}, config.tasks_dir)
    print(f"\n[BLOCKED-REVIEW] {_step(c['phase_id'])} still waits for an answer "
          f"({'failed quality check' if failed_check else 'failed part'}) — parked again; "
          "it is answered by try again, accept anyway or stop.")
    return True


def _park_unanswered_failure(task: Task, config: Config) -> Optional[str]:
    """B4 (I07) — a step whose part failed for good asks the owner before the
    run goes on: the phase goes ``blocked_review`` and the task parks on the
    same answers as a failed quality check (try again, accept anyway, stop).

    Fires once the step has SETTLED (every part finished, or stranded behind
    the failure), so parallel siblings finish first. Before, the step closed
    as done ("2/3 · DONE") and the next step dispatched (probe P6).

    O1 = B / O2 = A (owner, 2026-10-11) — first the autopilot MAY accept the
    failure (S1's path, ``_autopilot_accept_failed_check``; a recurring run
    always gets an answer, autopilot.never_parks): the step closes and the run
    goes on. Returns "accepted" (the caller reloads and continues), "parked"
    (the caller exits) or None (nothing to do; a recurring run the autopilot
    could not answer is left to the no-ready-work branch, which ends it
    failed)."""
    from okuro.orchestrator.state import (
        CLOSED_PHASE_STATUSES, FINISHED_STATUSES, blocked_upstream_ids, set_awaiting,
        set_phase_status, unanswered_failures,
    )

    if getattr(task, "awaiting", None) is not None:
        return None
    stranded = blocked_upstream_ids(task)
    for phase in sorted(task.phases, key=lambda p: p.id):
        if phase.status in CLOSED_PHASE_STATUSES or phase.status == "blocked_review":
            continue
        failed = unanswered_failures(phase)
        if not failed:
            continue
        if not all(st.status in FINISHED_STATUSES or st.id in stranded
                   for st in phase.subtasks):
            return None    # its siblings still run — ask once they are done
        by_id = {st.id: st for st in phase.subtasks}
        errors = {sid: str(by_id[sid].error or "")[:300] for sid in failed}
        if _autopilot_accept_failed_check(
                task, phase, failed, {"verdict": "PART_FAILED", "errors": errors},
                config, part_failed=True):
            return "accepted"
        if getattr(task, "task_type", "oneshot") == "recurring":
            return None    # nobody to ask: the no-ready branch ends it failed
        try:
            from okuro.orchestrator.gate_messages import humanize_gate as _hg

            _gm = _hg("blocked_review", "subagent_fail", {
                "phase_id": phase.id, "subtask_id": failed[0],
                "attempts": int(config.execution.max_retries) + 1,
                "raw_reason": "; ".join(f"{k}: {v}" for k, v in errors.items())[:500]})
            message, presentation = _gm.to_message(), _gm.to_presentation()
        except Exception:  # noqa: BLE001 — the park matters, not its wording
            message, presentation = f"{_step(phase.id)} failed", {}
        set_phase_status(task, phase, "blocked_review", config.tasks_dir)
        set_awaiting(
            task, config.tasks_dir, kind="blocked_review", message=message,
            endpoint=f"/api/tasks/{task.id}/phases/{phase.id}/override-blocked-review",
            payload={"phase_id": phase.id, "capped_subtasks": failed, "reason": "part_failed",
                     "errors": errors, "critic_findings": [], "presentation": presentation},
        )
        append_log(task.id, {"type": "step_failed", "phase_id": phase.id,
                             "failed": failed}, config.tasks_dir)
        notify_channel("needs_decision", task.id, task.description,
                       error=f"{_step(phase.id)}: {len(failed)} of "
                             f"{len(phase.subtasks)} parts failed")
        print(f"\n[STEP FAILED] {_step(phase.id)} — {', '.join(failed)} failed; "
              "parked: try again, accept anyway or stop.")
        return "parked"
    return None


def _run_phase_review_gates(task: Task, config: Config) -> bool:
    """M3 — run the reviewer on every newly-complete phase.

    Returns True if any phase had a FAIL verdict that reset subtasks (the
    caller MUST skip phase-advance this iteration). Returns False when
    every complete phase passed (or had no gate-eligible subtasks) — the
    caller is free to advance.

    Handles blocked_review per audit P0-A: when FAIL hits the retries cap,
    `_maybe_run_m3_review_gate` flips phase.status to blocked_review AND
    returns the capped ids, which this helper surfaces as "reset" so the
    caller doesn't advance.
    """
    from okuro.orchestrator.state import phase_review_due

    any_reset = False
    for phase in task.phases:
        # THE one "check not settled" predicate (state.phase_review_due) —
        # the same one the dispatch barrier holds the next step on, so a
        # phase the barrier waits for is always a phase this pass reviews.
        # It skips: closed / blocked_review; no parts (B4 P10: a plan-change
        # question phase has no work to judge); parts not finished; only job
        # steps (O5: settled by exit code, no LLM review); every part
        # replaced; a planned reviewer; divergent-by-design siblings.
        if not phase_review_due(task, phase):
            continue
        # Surface reviewer activity — the critic + scorer LLM call takes
        # several minutes and was previously invisible: the UI showed
        # "no subtasks running" + frozen status badge while the engine
        # blocked on bridge_invoke. Emit a clear "reviewing" pulse so the
        # user sees the engine is doing work, not stuck.
        #
        # File flag is per-task .review-active.json so state_reader can
        # set phase.review_in_progress=True + subtask.review_in_progress=True
        # on every subtask of the phase being reviewed. FE renders an inline
        # "REVIEWING" badge on those cards so the activity is co-located
        # with the work being judged, not just in the global thinker.
        _review_flag = config.tasks_dir / task.id / ".review-active.json"
        try:
            import json as _json
            subtask_ids = [st.id for st in (getattr(phase, "subtasks", []) or [])]
            _review_flag.write_text(_json.dumps({
                "phase_id": phase.id,
                "phase_name": getattr(phase, "name", ""),
                "subtask_ids": subtask_ids,
                "since": datetime.utcnow().isoformat(),
            }))
        except Exception:
            pass
        try:
            _emit_orchestrator_state(
                task,
                state="reviewing",
                label=f"Reviewing {_step(phase.id).lower()} ({phase.name}) — critic + scorer…",
                tasks_dir=config.tasks_dir,
            )
        except Exception:
            pass
        try:
            rerun_ids = _maybe_run_m3_review_gate(task, phase, config)
        except Exception as exc:
            logger.warning(
                "M3 review gate raised %r on phase %s — proceeding without verdict",
                exc, phase.id,
            )
            rerun_ids = []
        if rerun_ids:
            any_reset = True
            print(
                f"\n[PHASE {phase.id} REVIEW] reset/blocked "
                f"{len(rerun_ids)} subtask(s): {', '.join(rerun_ids)}"
            )
        # Always clear the review flag — pass, fail+retry, or cap+blocked.
        # FE relies on absence-of-flag to switch the inline badge off so it
        # never sticks past the actual review window.
        try:
            _review_flag.unlink(missing_ok=True)
        except Exception:
            pass
        # Emit idle so the global thinker doesn't keep the stale "Reviewing…"
        # label on screen — next dispatch (running) or next set_awaiting
        # (waiting_user) will re-light it with the right context.
        try:
            _emit_orchestrator_state(
                task, state="idle", label="",
                tasks_dir=config.tasks_dir,
            )
        except Exception:
            pass
    return any_reset


def _emit_orchestrator_state(
    task: Task, *, state: str, label: str, tasks_dir: Path,
) -> None:
    """Centralised orchestrator_state emit. Pre-consolidation each loop had
    its own emit lines at dispatch / idle / decompose / gate-wait boundaries,
    and `deliberation_loop` simply omitted most of them — the InlineThinker
    pill stayed silent through deliberate runs. One helper, one call shape,
    no drift."""
    # Dedupe: skip a no-op re-emit of the same (state,label). Lets callers
    # emit idle inside a polling park (e.g. the deliberate wait-for-deps
    # loop) without spamming log.jsonl every tick — only the transition is
    # written. The heartbeat re-emits via append_log directly, bypassing
    # this, so its intentional keep-alive re-emits are unaffected.
    if (state or "idle") == _LAST_STATE_STATE and (label or "") == _LAST_STATE_LABEL:
        return
    append_log(task.id, {
        "type": "orchestrator_state",
        "state": state,
        "label": label,
    }, tasks_dir)
    # PR A — record the last state so the heartbeat daemon can re-emit it
    # while a long bridge_invoke (reviewer / decomposer) blocks the work
    # loop. Without this the OkuroThinker pill freezes on the last label.
    _record_last_state(state, label)


def _append_activity_row(task_dir: Path, row: dict) -> None:
    """Append one tagged row to ``<task_dir>/.activity.jsonl``.

    Single writer for telemetry-style rows the FE activity feed tails
    (review_starting / review_complete markers). Mirrors the
    bridge.executor / dispatcher ``_emit`` shape: caller pre-tags
    ``subtask_id`` + ``role`` + ``type``; helper stamps ``ts`` if missing
    and serialises atomically. Best-effort — never raises on the engine
    hot path (a missing tasks-dir or read-only volume is not a halt).
    """
    try:
        import json as _json

        from okuro.keyring.redact import redact  # no secret value in activity

        row = redact(dict(row))
        row.setdefault("ts", datetime.utcnow().isoformat())
        path = task_dir / ".activity.jsonl"
        with open(path, "a") as af:
            af.write(_json.dumps(row) + "\n")
    except Exception:
        pass


def _reap_subagent_subprocess(task: Task, subtask: Subtask, config: Config,
                              reason: str) -> None:
    """C4 — engine-side reap of any in-flight subagent subprocess for this
    subtask. Drops the kill-request flag the dispatcher polls (dispatcher.py
    ``_watch_kill_request``) — that watcher SIGTERMs the process group with
    a 5 s grace before SIGKILL. Safe to call when no duplicate dispatch is
    in flight: the watcher exits when ``proc.poll() is not None``.

    Belt-and-suspenders alongside the EventWatcher ``is_phantom_event``
    filter — between them, no event from a post-terminal (task, subtask)
    can reach FE clients (D11 root).
    """
    try:
        kill_dir = config.tasks_dir / task.id / ".kill-requests"
        kill_dir.mkdir(parents=True, exist_ok=True)
        flag = kill_dir / subtask.id
        # Idempotent — overwriting the flag is fine; the watcher reads-once
        # on the first observation.
        flag.write_text(reason)
    except OSError as exc:
        logger.warning(
            "[%s] subagent reap kill-flag write failed: %r", subtask.id, exc,
        )


# ROCK-SOLID v5 P5.7 — role hints. One definition in write_intent, shared by
# the decomposer's P5.7 warning, the finalize advisory and the P2.2 gate.
from okuro.orchestrator.write_intent import (  # noqa: E402
    BUILD_SHAPED_ROLE_HINTS as _BUILD_SHAPED_ROLE_HINTS,
    declared_paths as _declared_paths,
    is_build_shaped_role as _is_build_shaped_role,
    writes_outside_workspace as _writes_outside_workspace,
)


def _warn_if_artifact_only_points_at(task: Task, subtask: Subtask,
                                     files: list[str]) -> None:
    """Warn when the artifact body summarises a file instead of carrying it.

    Measured 2026-08-01 across 200 user-audience reports: 11 (6%) have a body
    under 2.5 KB that names a deliverable file. One of them shipped live — a
    briefing whose artifact body read "Deliverable: report.html
    (self-contained, inline CSS)" while the actual content sat on disk.

    That shape degrades three consumers unequally, which is why it is worth a
    warning rather than a shrug:

      * the M3 reviewer reads BOTH artifact bodies and files declared by
        deterministic checks, so it grades the summary AND the file — but the
        critic's judgement is anchored on the body it was told is canonical;
      * the preview proposer resolves declared paths at rank 0, so "See
        result" opens the real file — this consumer is fine;
      * Stream C delivers the artifact BODY ONLY. The recipient receives a
        summary of a document they do not have.

    The delivery asymmetry is the real cost and it is NOT fixed here: making
    `peer/delivery` read declared files would invert a layer — that module is
    generic and must not import orchestrator state. Surfacing it at finalize
    puts the warning where the knowledge already lives.

    Best-effort throughout, like its caller: this runs between "the work
    succeeded" and "mark it done".
    """
    try:
        from okuro.sense.artifacts import artifact_list, artifact_get

        rows = artifact_list(
            task_id=task.id, subtask_id=subtask.id,
            audience="user", include_superseded=False, limit=1,
        )
        if not rows:
            return
        full = artifact_get(str(rows[0].get("id")), include_body=True) or {}
        body_len = len((full.get("body") or "").strip())
        if not body_len:
            return

        # Compare against the LARGEST declared file: a subtask shipping a
        # 4 KB page plus a 200-byte config is not summarising anything.
        largest = 0
        biggest_name = ""
        for f in files:
            try:
                size = os.path.getsize(f)
            except OSError:
                continue
            if size > largest:
                largest, biggest_name = size, f
        if largest < 1024:
            return
        # 2x is deliberately loose. A body genuinely containing the
        # deliverable is usually LARGER than the file (it quotes it plus
        # context); a pointer is a small fraction. The gap between those two
        # is wide, so a tight threshold buys nothing and costs false alarms.
        if body_len * 2 >= largest:
            return

        msg = (
            f"{subtask.id}: the user-facing artifact ({body_len} chars) is much "
            f"smaller than its declared deliverable {biggest_name} ({largest} "
            "bytes) — it likely POINTS AT the file rather than containing it. "
            "The preview opens the file, but Stream C delivers artifact bodies "
            "only, so a recipient would receive the summary instead of the work."
        )
        logger.warning("[%s] %s", subtask.id, msg)
        from okuro.sense.task_events import append_event

        append_event(
            task_id=task.id,
            subtask_id=subtask.id,
            from_role="orchestrator-detector",
            event_type="gap",
            body={"summary": msg, "affects": [subtask.id]},
            confidence=0.7,
            created_by="orchestrator-detector",
        )
    except Exception as exc:  # pragma: no cover — advisory must never fail
        logger.debug("pointer-artifact check raised %r", exc)


def _warn_if_no_user_deliverable(task: Task, subtask: Subtask, brief: dict | None) -> None:
    """Warn when build-shaped work finishes with nothing addressed to the user.

    "Nothing" means both of: no declared file that exists on disk (outputs,
    target_paths, or brief.produced_files), and no user-audience artifact row.
    Either one alone is enough to preview, which is the bar this checks
    against — it asks the same question the preview proposer asks, so a
    warning here predicts a miss there rather than approximating it.

    Best-effort in full: every failure path returns silently. A finalize that
    crashed inside its own advisory check would turn a completed subtask into
    a failed one, which is exactly the trade this is written to avoid.
    """
    try:
        role = str(getattr(subtask, "role", "") or "").lower()
        if not role or not any(h in role for h in _BUILD_SHAPED_ROLE_HINTS):
            return

        declared: list[str] = []
        for src in (
            getattr(subtask, "outputs", None),
            getattr(subtask, "target_paths", None),
            (brief or {}).get("produced_files"),
        ):
            if isinstance(src, (list, tuple)):
                declared.extend(str(x) for x in src if isinstance(x, str))
        # Existence, not declaration: Check 4 above already refuses a brief
        # whose produced_files vanished, but `outputs` is a plan-time promise
        # that nothing verifies, and a promise of a file is not a file.
        existing = [x.strip() for x in declared
                    if x.strip() and os.path.exists(x.strip())]
        if existing:
            _warn_if_artifact_only_points_at(task, subtask, existing)
            return

        from okuro.sense.artifacts import artifact_list

        rows = artifact_list(
            task_id=task.id,
            subtask_id=subtask.id,
            audience="user",
            include_superseded=False,
            limit=1,
        )
        if rows:
            return

        msg = (
            f"{subtask.id} ({role}) finished with no user-facing deliverable: "
            "no declared file exists on disk and no audience='user' artifact "
            "was written. The work is recorded, but 'See result' has nothing "
            "to open — declare outputs, or write the report with audience='user'."
        )
        logger.warning("[%s] %s", subtask.id, msg)
        # Same shape and same table as the decision-silence detector below —
        # a `gap` event from `orchestrator-detector`. A second event type for
        # the second detector would be the "two notions of one thing" mistake
        # this plan keeps deleting; the body says which gap it is.
        from okuro.sense.task_events import append_event

        append_event(
            task_id=task.id,
            subtask_id=subtask.id,
            from_role="orchestrator-detector",
            event_type="gap",
            body={"summary": msg, "affects": [subtask.id]},
            confidence=0.9,
            created_by="orchestrator-detector",
        )
    except Exception as exc:  # pragma: no cover — advisory must never fail
        logger.debug("deliverable check raised %r", exc)


def _finalize_subtask(task: Task, subtask: Subtask, result: dict, config: Config) -> bool:
    """Mark a successful subtask done — but only after verifying all three:
    Stream B (artifact row), Stream A (role-handover row), brief.outcome.

    Verification chain (each step gates the next, all surface via handle_failure):
      1. save_artifact — legacy stdout fallback so cortex re-indexing picks
         up the file under the historical name.
      2. Stream B — at least one ``artifacts(task_id, subtask_id)`` row, OR
         the legacy disk path exists (covers binaries / screenshots / brief
         crossover window).
      3. Stream A — at least one ``role_handovers(task_id, subtask_id)``
         row. Without it, downstream subagents hit the dispatcher's HR9
         "no handover" placeholder and inherit an explicit absence note
         instead of this subtask's context.
      4. brief.outcome == "success" — subagents that ship valid A+B with
         outcome="partial" or "failed" are honestly reporting incomplete
         work; they MUST NOT be silently marked done. This was the largest
         remaining ghost-completion vector after migration 035.

    Returns True when the subtask was marked done, False when it was kicked
    back into the failure path.
    """
    # Wave-6 G24 — only persist legacy disk artifact when Stream B is
    # absent. Pre-fix this ran unconditionally and produced a duplicate
    # `.md` next to every brain row → cortex returned both → contract
    # drift. Now we check Stream B first; if present, skip the legacy
    # save (cortex already has the canonical version via vec_artifacts).
    # If absent, the disk write still fires as a safety net for
    # binaries / screenshots / stdout-only subagents.
    brain_ok = _has_brain_artifact(task.id, subtask.id)
    handover_ok, outcome, brief = _read_handover_outcome(task.id, subtask.id)

    # Re-plan primitive — a step that signals it CANNOT proceed here is set
    # aside (superseded) and its signal waits for the phase review. It never
    # reaches the checks below: an impossible step reported as partial used
    # to retry and loop the reviewer on formalities (Orbit, 2026-10-04).
    from okuro.orchestrator import replan as _replan
    _replan_req = (_replan.request_of(brief)
                   if handover_ok and _replan.allowed(task, subtask) else None)
    if handover_ok and getattr(subtask, "no_replan", False):
        # WP A4 — a step that never changes the plan: its request is kept as
        # an advisory finding, never a signal; the step goes on below.
        _advisory_req = _replan.request_of(brief)
        if _advisory_req:
            _replan.record_advisory(task, subtask, _advisory_req, config.tasks_dir)
    if _replan_req and _replan_req["kind"] == "blocked":
        _replan.capture(task, subtask, _replan_req, config.tasks_dir)
        _reap_subagent_subprocess(task, subtask, config, reason="replan_blocked")
        print(f"[REPLAN] {subtask.id} cannot proceed here — signalled for the phase review")
        return True

    # Owner decision A (2026-10-12) — what the AI asks the OWNER becomes a
    # real question on the task, once, before any check below can bury it in
    # this part's error string (HR9 check 3).
    if handover_ok:
        _record_owner_questions(task, subtask, config)

    if not brain_ok:
        save_artifact(task.id, subtask.id, result["output"], config.tasks_dir,
                      artifact_name=subtask.artifact_name)

    expected = _expected_artifact_path(task.id, subtask, config.tasks_dir)
    try:
        disk_size = expected.stat().st_size if expected.exists() else 0
    except OSError:
        disk_size = 0
    disk_ok = expected.exists() and disk_size > 0

    # Check 1 — Stream B present (artifact row OR legacy disk fallback).
    if not (brain_ok or disk_ok):
        synthetic_error = (
            f"Subagent reported success but produced no artifact (no Stream B "
            f"row in artifacts(task_id={task.id}, subtask_id={subtask.id}) "
            f"and no file at {expected}). Expected artifact_write(kind='report')."
        )
        logger.warning("[%s] artifact verification failed: %s", subtask.id, synthetic_error)
        synthetic_result = {
            # R2 — typed at source: the engine's own verification failed.
            # Its message embeds the task id, which the substring matcher
            # used to read as an API outage (a task created on 05-29 → "529").
            "failure_kind": "no_deliverable",
            **result,
            "success": False,
            "error": synthetic_error,
        }
        handle_failure(subtask, task, synthetic_result, config)
        return False

    # Check 2 — Stream A present. Cross-process equivalent of the subagent's
    # session_state["handover_written"] flag. Without a handover row, every
    # downstream subagent depending on this one will receive the dispatcher's
    # HR9 absence placeholder instead of upstream context — silent context
    # loss across the DAG.
    if not handover_ok:
        synthetic_error = (
            f"Subagent reported success but produced no role-handover row "
            f"(no Stream A in role_handovers(task_id={task.id}, "
            f"subtask_id={subtask.id})). Expected write_role_handover(...). "
            f"Without it, every downstream subagent depending on {subtask.id} "
            f"will receive an HR9 absence note instead of upstream context."
        )
        logger.warning("[%s] handover verification failed: %s", subtask.id, synthetic_error)
        synthetic_result = {
            # R2 — typed at source: the engine's own verification failed.
            # Its message embeds the task id, which the substring matcher
            # used to read as an API outage (a task created on 05-29 → "529").
            "failure_kind": "no_deliverable",
            **result,
            "success": False,
            "error": synthetic_error,
        }
        handle_failure(subtask, task, synthetic_result, config)
        return False

    # Check 3 — brief.outcome must be "success". Honest partial/failed
    # outcomes route to handle_failure; the subtask must either resolve
    # the open questions on retry, surface them, or cascade-skip dependents.
    if outcome != "success":
        open_qs = (brief or {}).get("open_questions") or []
        open_qs_str = (
            "; ".join(str(q) for q in open_qs[:5])
            if open_qs else "(none declared)"
        )
        synthetic_error = (
            f"Subagent self-reported outcome='{outcome or 'missing'}' in "
            f"role-handover. Open questions: {open_qs_str}. Per HR9, this "
            f"subtask cannot be marked done — the orchestrator must either "
            f"(a) re-dispatch with the open questions resolved, "
            f"(b) surface to user, or (c) cascade-skip dependents."
        )
        logger.warning("[%s] outcome verification failed: %s", subtask.id, synthetic_error)
        synthetic_result = {
            # R2 — typed at source: the engine's own verification failed.
            # Its message embeds the task id, which the substring matcher
            # used to read as an API outage (a task created on 05-29 → "529").
            "failure_kind": "no_deliverable",
            **result,
            "success": False,
            "error": synthetic_error,
        }
        # Owner decision 2026-10-12 (retries = A): a partial whose every open
        # question only the owner can answer is put to the owner NOW — a
        # blind retry cannot answer it (MEASURED: two retries, ~$2.9, on
        # task-rec-20261012-080000). A partial with any other open question
        # keeps the retry below (HR9 option a) — until a retry comes back
        # asking the owner the same question: it could not answer it.
        from okuro.orchestrator.owner_questions import (
            asked_again, asks_only_the_owner, waits_on_owner)
        # A part whose every question joined the plan's own download /
        # make-live question waits on nothing of its own: parking it on
        # those would leave a step no answer can move (owner, 2026-10-12).
        _now_task = load_task(task.id, config.tasks_dir)
        if waits_on_owner(_now_task, subtask.id) and (
                asks_only_the_owner(brief) or asked_again(_now_task, subtask.id)):
            _put_to_owner(subtask, task, synthetic_result, config)
            return False
        handle_failure(subtask, task, synthetic_result, config)
        return False

    # Check 4 — produced_files exist on disk at finalize-time. Belt-and-
    # suspenders complement to middleware V11 (handover-write-time check):
    # files can be deleted/renamed in a sibling worktree between handover
    # write and finalize, and audit A3 explicitly flagged this. Cheap
    # re-check closes the worktree-merge window.
    produced_files_final = (brief or {}).get("produced_files") or []
    missing_at_finalize: list[str] = []
    for p in produced_files_final:
        if not isinstance(p, str):
            continue
        p_stripped = p.strip()
        if p_stripped and not os.path.exists(p_stripped):
            missing_at_finalize.append(p_stripped)
    if missing_at_finalize:
        sample = "; ".join(missing_at_finalize[:5])
        synthetic_error = (
            f"Subagent reported success but {len(missing_at_finalize)} "
            f"brief.produced_files path(s) no longer exist on disk: {sample}"
            f"{' (and more)' if len(missing_at_finalize) > 5 else ''}. "
            "Files may have been deleted/renamed in a sibling worktree "
            "before merge, or the brief listed phantom paths. Per umbrella "
            "audit fix #1."
        )
        logger.warning("[%s] produced_files disk-verify failed: %s",
                       subtask.id, synthetic_error)
        synthetic_result = {
            # R2 — typed at source: the engine's own verification failed.
            # Its message embeds the task id, which the substring matcher
            # used to read as an API outage (a task created on 05-29 → "529").
            "failure_kind": "no_deliverable",
            **result,
            "success": False,
            "error": synthetic_error,
        }
        handle_failure(subtask, task, synthetic_result, config)
        return False

    # ROCK-SOLID v5 P5.7 — the other half of the plan-time outputs warning.
    #
    # Check 1 above already refuses a subtask that shipped NOTHING. This is
    # the narrower, quieter failure it cannot see: a build-shaped subtask that
    # shipped only a PROCESS-audience artifact and no file. Check 1 passes —
    # `_has_brain_artifact` filters on (task, subtask) and takes any audience —
    # while the preview proposer's rank-1 detector filters `audience="user"`.
    # So the subtask is done, the reviewer is satisfied, and the user presses
    # "See result" and gets P5.6's chooser. Nothing is broken; there is simply
    # nothing addressed to them.
    #
    # Deliberately a warning. The subagent has already finished and its work
    # is real, so failing here would destroy a good result over a routing
    # mistake — and re-dispatching does not reliably fix routing. It logs, and
    # it emits so the reader sees it at the time rather than in a log they
    # will never open.
    _warn_if_no_user_deliverable(task, subtask, brief)

    # C4 — reap any duplicate subagent subprocess for this subtask BEFORE
    # writing node_done. Closes LF2 / V5: when two engines (or two
    # dispatches from the same engine after a reconciler reset) have
    # running subprocesses for the same (task_id, subtask_id), the
    # dispatcher's _watch_kill_request poller picks up this flag and tears
    # the duplicate down with SIGTERM → SIGKILL grace. Belt-and-suspenders
    # for is_phantom_event filtering on the API side.
    _reap_subagent_subprocess(task, subtask, config, reason="node_done")

    _done_update = {
        "status": "done",
        # A finished subtask leaves the recovery ladder.
        "rereview": False,
        "not_before": "",
        "completed_at": datetime.utcnow().isoformat(),
        "duration": result["duration"],
        "cli_used": result["cli"],
        "model_used": result["model"],
        "output_summary": result["output"][:500],
        "error": "",
    }
    # R9 — a review that passed is recorded. 'passed' had no writer, so every
    # reviewed subtask read not_reviewed, indistinguishable from unreviewed
    # work. A converged pass that still carries open findings is not a pass.
    if (str(result.get("final_verdict") or "").upper() == "PASS"
            and not result.get("unresolved_findings")):
        _done_update["review_state"] = "passed"
    if result.get("unresolved_findings"):
        # R13 — the loop converged and advanced with findings still open. The
        # dispatcher promised they would make the run completed_partial; the
        # key had one writer and no reader. Recorded on the subtask, where
        # completion_caveats reads it.
        _done_update["open_findings"] = list(result["unresolved_findings"])
    # The closeout block (owner decision 2026-11-24): a return that carries
    # none is PARTIAL — done, its work kept, with an open finding that makes
    # the run completed_partial (completion_caveats). Never a failure: the
    # deliverable passed every check above.
    _gap = _closeout_gap(task, subtask, result)
    if _gap:
        _done_update["open_findings"] = list(_done_update.get("open_findings") or []) + [_gap]
        append_log(task.id, {"type": "closeout_missing", "subtask": subtask.id,
                             "summary": _gap["summary"]}, config.tasks_dir)
    update_subtask(task.id, subtask.id, _done_update, config.tasks_dir)

    # Re-plan primitive — a FINISHED step whose findings question the rest of
    # the plan: record the signal; the phase review decides.
    if _replan_req and _replan_req["kind"] == "findings":
        _replan.capture(task, subtask, _replan_req, config.tasks_dir)

    # P0-2 — M2 producer-event silence detector. Stream A + B capture the
    # deliverable surface; M2 captures cross-subtask reasoning. When a
    # subagent finalizes with zero producer events (decision / contract /
    # gap / open_question / supersedes), the silence itself is a finding —
    # downstream subagents lose the Decision-Trace / Active-Decisions
    # context block. Emit a `gap` event so the silence is surfaced in
    # the M2 log instead of being invisible. Best-effort: telemetry, not
    # a failure mode for the subtask.
    _emit_decision_silent_gap_if_needed(task, subtask)

    # Stream B tailoring — rewrite this subtask's user-facing report/plan
    # artifacts from the M3 reviewer-evidence shape into the user's own
    # communication voice, preserving the reviewer body as a process-audience
    # evidence copy. Runs post-finalize (review already passed). Best-effort:
    # any failure leaves the raw artifact user-visible, never fails the subtask.
    _maybe_tailor_user_artifact(task, subtask, config)

    # Stream C — audience-adapted delivery. Fan out per Stream B artifact
    # this subtask produced. HR-C3: best-effort, never fails the subtask.
    if getattr(task, "audience", ""):
        _fan_out_deliveries(task, subtask, config.tasks_dir)

    return True


def _maybe_tailor_user_artifact(task: Task, subtask: Subtask, config: Config) -> None:
    """Run the tailor pass over this subtask's user-facing deliverables.

    Gated by ``config.orchestrator.tailor_user_artifacts`` (default True).
    Best-effort by design — mirrors ``_emit_decision_silent_gap_if_needed``:
    a missing module, a bridge outage, or a translate failure must never turn
    a successful subtask into a failure. On any problem the raw reviewer-shaped
    artifact simply stays user-visible.
    """
    try:
        if not getattr(config.orchestrator, "tailor_user_artifacts", True):
            return
    except Exception:
        return
    try:
        from okuro.orchestrator.tailor import run_tailor
    except Exception as exc:
        logger.debug("[%s] tailor: import failed (%s)", subtask.id, exc)
        return
    try:
        with _usage_scope(subtask.id):
            res = run_tailor(task_id=task.id, subtask_id=subtask.id)
    except Exception as exc:
        logger.warning("[%s] tailor pass skipped: %s", subtask.id, exc)
        return
    if res.get("ok") and res.get("tailored"):
        logger.info(
            "[%s] tailored %d user artifact(s) into reader voice (skipped %d)",
            subtask.id, len(res["tailored"]), res.get("skipped", 0),
        )
    elif res.get("error"):
        logger.debug("[%s] tailor: %s", subtask.id, res["error"])


_PRODUCER_EVENT_TYPES: frozenset[str] = frozenset({
    "decision", "supersedes", "contract", "gap", "open_question",
})


def _emit_decision_silent_gap_if_needed(task: Task, subtask: Subtask) -> None:
    """Append a `gap` event when the subtask finalized without producing
    any decision/contract/gap/open_question/supersedes event. Logs the
    detection at WARNING; the gap event itself is the persisted record.

    Best-effort — any failure in the M2 path is swallowed so a missing
    detector cannot turn a successful subtask into a failure.
    """
    try:
        from okuro.sense.task_events import list_events, append_event
    except Exception as exc:
        logger.debug("[%s] decision-silent detector: import failed (%s)", subtask.id, exc)
        return
    try:
        events = list_events(task_id=task.id, limit=500)
    except Exception as exc:
        logger.debug("[%s] decision-silent detector: list_events failed (%s)", subtask.id, exc)
        return
    has_producer = any(
        (e.get("subtask_id") == subtask.id and e.get("event_type") in _PRODUCER_EVENT_TYPES)
        for e in events
    )
    if has_producer:
        return
    logger.warning(
        "[%s] decision_silent — subtask finalized with zero producer events "
        "(decision/contract/gap/open_question/supersedes). Emitting synthetic gap.",
        subtask.id,
    )
    try:
        append_event(
            task_id=task.id,
            subtask_id=subtask.id,
            from_role="orchestrator-detector",
            event_type="gap",
            body={
                "summary": (
                    f"Subtask {subtask.id} (role={subtask.role}) finalized "
                    f"without emitting any M2 producer event. Downstream "
                    f"subagents lose the Decision-Trace/Active-Decisions "
                    f"context for this work."
                ),
                "affects": [subtask.id],
            },
            confidence=0.9,
            created_by="orchestrator-detector",
        )
    except Exception as exc:
        logger.debug(
            "[%s] decision-silent detector: append_event(gap) failed (%s)",
            subtask.id, exc,
        )


# Extensions a recipient can actually read. A .png or .zip in a markdown
# delivery is bytes in a text field; the preview already opens those, and
# this path is text-shaped by construction.
_DELIVERABLE_TEXT_EXTS = (".md", ".html", ".htm", ".txt", ".csv", ".json", ".yaml", ".yml")
_MAX_EXTRA_DOCUMENTS = 3


def _declared_document_texts(subtask: Subtask) -> list[tuple[str, str]]:
    """The subtask's declared deliverables, as (label, text) for delivery.

    Closes the consumer asymmetry measured 2026-08-01: the M3 reviewer reads
    artifact bodies AND files declared by deterministic checks; the preview
    proposer resolves declared paths at rank 0; the delivery pipeline read
    BODIES ONLY. So a subagent that wrote a pointer-style artifact ("Deliverable:
    report.html") handed its recipient a summary of a document they did not
    have — observed live, on a real person.

    Resolution lives HERE and not in `peer/delivery` on purpose. That module
    serves any artifact from any source, including manual delivery_send calls
    with no orchestrator behind them, and must not learn what a subtask's
    declared outputs are. It takes content; this supplies it.

    Best-effort: any failure yields fewer documents, never an exception. A
    delivery that loses an attachment is worse than one that gains nothing,
    and both are far better than a subtask that fails at finalize.
    """
    out: list[tuple[str, str]] = []
    try:
        declared: list[str] = []
        for src in (getattr(subtask, "outputs", None),
                    getattr(subtask, "target_paths", None)):
            if isinstance(src, (list, tuple)):
                declared.extend(str(x) for x in src if isinstance(x, str) and x.strip())

        seen: set[str] = set()
        for raw in declared:
            if len(out) >= _MAX_EXTRA_DOCUMENTS:
                break
            path = Path(raw.strip())
            if path.suffix.lower() not in _DELIVERABLE_TEXT_EXTS:
                continue
            try:
                if not path.is_file():
                    continue
                key = str(path.resolve())
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if text.strip():
                out.append((path.name, text))
    except Exception as exc:  # pragma: no cover — never block a delivery
        logger.debug("declared-document collection raised %r", exc)
    return out


def _fan_out_deliveries(task: Task, subtask: Subtask, tasks_dir=None) -> None:
    """Run delivery_send per Stream B artifact this subtask produced.

    Best-effort by design — every step is wrapped so a missing person,
    a translate failure, or a channel renderer crash leaves a row with
    success=0 instead of failing the subtask. Logs at INFO on success
    and WARNING on errors; the deliveries table itself is the audit
    log.
    """
    try:
        from okuro.sense.artifacts import artifact_list
        from okuro.peer.delivery.pipeline import send as _delivery_send
    except Exception as exc:
        logger.warning("[%s] delivery imports failed: %s", subtask.id, exc)
        return

    try:
        # Both filters were missing, and the first live Stream C run
        # (2026-08-01) shipped three deliveries for ONE subtask because of it:
        # the draft, the revision that superseded it, and the reviewer's
        # AC-evidence artifact.
        #
        # include_superseded=False — a superseded revision is by definition
        # not what the subtask shipped. Delivering it sends the recipient a
        # draft they then have to reconcile against the real one, and the
        # more review rounds a subtask takes the more copies they get.
        #
        # audience="user" — belt to the braces of the _infer_audience fix in
        # sense/artifacts.py. That fix stops the AC-evidence artifact being
        # BORN as audience="user"; this stops anything not addressed to a
        # person being delivered to one, whatever produced it. The preview
        # proposer has filtered on audience since P5.1 — the fan-out reading
        # the same store through a wider filter was the discrepancy.
        rows = artifact_list(
            task_id=task.id,
            subtask_id=subtask.id,
            audience="user",
            include_superseded=False,
            limit=20,
        )
    except Exception as exc:
        logger.warning("[%s] artifact_list for delivery raised: %s", subtask.id, exc)
        return

    if not rows:
        logger.debug("[%s] no Stream B rows; skipping delivery fan-out", subtask.id)
        return

    channel = getattr(task, "delivery_channel", "") or "markdown"
    brand_id = getattr(task, "delivery_brand_id", "") or None

    for row in rows:
        aid = row.get("id") if isinstance(row, dict) else None
        if not aid:
            continue
        try:
            envelope = _delivery_send(
                aid,
                person_id=task.audience,
                channel=channel,
                brand_id=brand_id,
                created_by=f"orchestrator/{task.id}/{subtask.id}",
                extra_documents=_declared_document_texts(subtask),
            )
        except Exception as exc:
            logger.warning("[%s] delivery_send raised on artifact %s: %s",
                           subtask.id, aid, exc)
            continue
        if envelope.get("success"):
            logger.info("[%s] delivered %s -> %s (channel=%s, person=%s)",
                        subtask.id, aid, envelope.get("delivery_id"),
                        channel, task.audience)
            # P3.3 — the ONLY signal that Stream C moved. Best-effort like the
            # rest of this function: a delivery that happened must not be
            # undone by a logging failure.
            try:
                if tasks_dir is None:
                    raise RuntimeError("no tasks_dir passed to _fan_out_deliveries")
                from okuro.orchestrator.state import emit_event as _emit

                _emit(task.id, "delivery_sent", {
                    "subtask_id": subtask.id,
                    "artifact_id": aid,
                    "delivery_id": envelope.get("delivery_id"),
                    "channel": channel,
                }, tasks_dir)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("[%s] delivery_sent emit failed: %r",
                               subtask.id, exc)
        else:
            logger.warning("[%s] delivery for %s failed: %s",
                           subtask.id, aid, envelope.get("error"))


def _persist_declared_project_path(task: Task, config: Config, *, source: str) -> None:
    """Write ``task.project_path`` back into ``task.yaml`` and emit a
    ``project_path_declared`` log event. ``source`` identifies the
    caller (``finalize_handovers`` / ``user_picker`` / etc.) so the
    log row is auditable. Best-effort: caller catches OSError."""
    # R7 — locked, atomic and C8-coupled (was a truncating unlocked dump).
    from okuro.orchestrator.state import update_task_fields
    update_task_fields(
        task.id, config.tasks_dir, {"project_path": task.project_path},
        unset=("project_path_inferred_none",),
    )
    append_log(task.id, {
        "type": "project_path_declared",
        "project_path": task.project_path,
        "source": source,
    }, config.tasks_dir)


def _adopt_declared_project_path(task: Task, config: Config) -> None:
    """If ``task.project_path`` is empty, look for a declared path in
    role-handover briefs and adopt it. Called once on task finalize so
    the preview "See result" feature can resolve the project root
    without heuristics."""
    if task.project_path:
        return
    try:
        from okuro.sense.role_handover import read_declared_project_path
        declared = read_declared_project_path(task.id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[%s] handover project_path lookup raised: %s", task.id, exc)
        declared = None
    if not declared:
        return
    task.project_path = declared
    try:
        _persist_declared_project_path(task, config, source="finalize_handovers")
        logger.info("[%s] adopted declared project_path=%s", task.id, declared)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] could not persist declared project_path: %s",
                       task.id, exc)


def _run_verify_command(task: Task, config: Config) -> tuple[bool, str]:
    """Execute task.verify_command as the build/test gate.

    Runs in ``task.project_path`` (the actual repo where subagents
    wrote the code). The path is now sourced declaratively from
    role-handover briefs (see ``_adopt_declared_project_path``); when
    a task reaches verify with no project_path declared, we fail with
    a clear message rather than mining activity.jsonl heuristically.
    10-minute hard cap — verify is expected to be a fast
    ``pytest -q``/``npm test``/``make check``-class command, not a
    full CI run. Returns (passed, combined_output).
    """
    import subprocess
    from pathlib import Path

    if not task.project_path:
        return False, ("verify_command could not run: task.project_path is "
                       "unset. Subagents must declare the realized project "
                       "root via brief['project_path'] in their role-handover; "
                       "alternatively set project_path explicitly via "
                       "PUT /api/tasks/{id}/project-path before verify.")
    cwd_path = Path(task.project_path)
    if not cwd_path.exists() or not cwd_path.is_dir():
        return False, f"verify_command cwd does not exist: {cwd_path}"

    try:
        proc = subprocess.run(
            task.verify_command,
            shell=True,
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        return False, f"verify_command timed out after 600s: {task.verify_command}"
    except OSError as exc:
        return False, f"verify_command failed to launch: {exc}"

    output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    return proc.returncode == 0, output


def _should_deliberate_continuation(task: Task, intervention, config: Config) -> bool:
    """Resolve the deliberation-on-continuation toggle for ONE continuation.

    Precedence (most specific wins):
      1. ``Intervention.deliberate``           — per-continuation override
      2. ``Task.deliberate_continuations``     — task-level default
      3. ``config.orchestrator.deliberate_continuations`` — global default (False)
    """
    if getattr(intervention, "deliberate", None) is not None:
        return bool(intervention.deliberate)
    if getattr(task, "deliberate_continuations", None) is not None:
        return bool(task.deliberate_continuations)
    orch = getattr(config, "orchestrator", None)
    return bool(getattr(orch, "deliberate_continuations", False))


def _seed_continuation_council(task: Task, intervention, config: Config) -> bool:
    """Seed a fresh deliberation council round for a continuation.

    Reuses the initial-deliberation machinery: propose a panel keyed on the
    NEW instructions, create position + discussion nodes for the next round,
    and anchor them (``context_from``) on the latest resolved discussion so
    panellists inherit the prior authority map + user direction. The
    continuation text rides on ``directive`` → each node's ``description`` →
    surfaced by ``build_position_prompt``.

    Marks ``intervention.council_round`` so ``pending_continuations`` stops
    treating it as un-decomposed (else the drain re-seeds a council every
    tick while positions/discussion are still running). Phases are NOT created
    here — they materialize when the council resolves and the deliberation
    loop's auto-decompose step runs. Returns True when a council was seeded.
    """
    from okuro.orchestrator.deliberation import propose_panel, create_position_nodes
    from okuro.orchestrator.state import save_plan, save_task_meta

    if task.graph is None or not task.graph.nodes:
        return False

    try:
        panel = propose_panel(intervention.text, max_roles=5)
    except Exception as e:
        print(f"[CONTINUE-COUNCIL] panel proposal error: {e}")
        panel = []
    roles: list[str] = []
    seen: set = set()
    for p in panel:
        r = p.get("role") if isinstance(p, dict) else None
        if r and r not in seen:
            seen.add(r)
            roles.append(r)
    if not roles:
        return False

    resolved = [n for n in task.graph.nodes
                if n.type == "discussion" and n.status == "resolved"]
    context_from = max(resolved, key=lambda n: n.round).id if resolved else ""
    next_round = max(
        (n.round for n in task.graph.nodes if n.type == "discussion"),
        default=0,
    ) + 1

    _, discuss_id = create_position_nodes(
        task.graph, roles=roles, round_num=next_round,
        context_from=context_from,
        sources={r: "continuation" for r in roles},
        directive=intervention.text,
    )
    if task.deliberation:
        task.deliberation.current_round = next_round

    intervention.council_round = next_round
    save_plan(task, config.tasks_dir)
    save_task_meta(task, config.tasks_dir)
    append_log(task.id, {
        "type": "continuation_council_seeded",
        "intervention": intervention.id,
        "round": next_round,
        "discussion": discuss_id,
        "roles": roles,
    }, config.tasks_dir)
    print(
        f"[CONTINUE-COUNCIL] seeded round {next_round} council "
        f"({len(roles)} roles: {', '.join(roles)}) for {intervention.id}"
    )
    return True


def _close_phases_before_finalize(task: Task, config: Config, *, review: bool) -> bool:
    """The bottom-of-pass phase advance, run BEFORE a finalize: the M3 review
    on every newly finished phase (``review``), then ``close_finished_phases``.

    A task whose last step settles while the engine is parked (a job step;
    the watcher resumes a FRESH engine) used to finalize at the top of the
    first pass, so the bottom-of-pass advance never ran for the last phase:
    it stayed ``pending`` (and unreviewed) on a ``done`` task
    (task-20261010-010639, task-20261009-093533). Returns True when the
    review reset or blocked a phase — the caller must NOT finalize then."""
    from okuro.orchestrator.state import close_finished_phases

    if review and _run_phase_review_gates(task, config):
        return True
    fresh = load_task(task.id, config.tasks_dir)
    for pid in close_finished_phases(fresh, config.tasks_dir):
        create_checkpoint(task.id, config.tasks_dir, checkpoint_type=CheckpointType.PHASE,
                          reason=f"Phase {pid} complete", phase_id=pid)
        print(f"\n[PHASE {pid} COMPLETE]")
    return False


# ── B10 — ONE pass discipline for both work loops ──────────────────────────
#
# The phase loop (orchestrator_loop) and the deliberate loop decide
# "finished", "ask the owner" and "nothing to run" through the helpers below
# and nothing else. Before B10 the deliberate loop kept its own copies: it
# wrote ``done`` from is_graph_complete (C03), never re-parked a dropped
# quality check or asked about a failed part, never finalized (no verify, no
# caveats, no stopped), failed job steps outright and parked a plain "DAG
# blocked" where the phase loop waits on jobs, backoffs and recurring rules.
# tests/orchestrator/test_b10_deliberate_convergence.py sweeps for the copies.


def _phase_review_on(task: Task) -> bool:
    """Whether a finished phase gets the M3 review: gates on, or a deliberate
    run (wired in deliberate mode since P0-1, whatever the gate setting)."""
    from okuro.orchestrator.state import phase_review_on

    return phase_review_on(task)


def _finish_if_complete(task: Task, config: Config, active_futures: dict,
                        brain_session_id, *, complete) -> Optional[str]:
    """THE finish door: when ``complete(task)`` holds, close the finished
    phases (review first, ``_phase_review_on``) and finalize through
    ``_finalize_task`` — verify, caveats → completed_partial, a stop →
    stopped, next steps, todo. "finalized" (the loop ends), "reload" (the
    review reset or blocked a phase) or None (not complete)."""
    if not complete(task):
        return None
    if _close_phases_before_finalize(task, config, review=_phase_review_on(task)):
        return "reload"
    _finalize_task(task, config, active_futures, brain_session_id)
    return "finalized"


def _pass_head(task: Task, config: Config, active_futures: dict, brain_session_id,
               *, complete) -> tuple[str, Task]:
    """THE head of a work-loop pass, before anything is dispatched — the same
    rules in the same order for both loops. Returns ``(action, task)``:

    * "park"      — a human answer is needed; the caller parks and exits;
    * "reload"    — the task changed; the caller loops (``task`` reloaded);
    * "finalized" — the run ended; the caller breaks;
    * "go"        — dispatch from ``task``.

    ``complete`` is the loop's completion predicate: ``state.is_task_complete``
    (phase loop) or ``deliberation.run_complete`` (the same rule plus the
    council)."""
    # B3 (I01) — a failed quality check whose park record was dropped (a
    # verb, a raw writer) parks again from its cause.
    if not active_futures and _repark_failed_quality_check(task, config):
        return "park", load_task(task.id, config.tasks_dir)

    # B5 — the plan-change queue, in record order, BEFORE the completion
    # check: queued follow-ups (continue-vs-resume race recovery — a --resume
    # respawn that inherited an all-done plan materializes them instead of
    # finalizing to done), step signals and review verdicts at their phase
    # boundary (the only re-plan decision point), fan-outs whose items
    # appeared, and a newer workflow revision offered as a question.
    if not active_futures and _drain_plan_queue(task, config):
        return "reload", load_task(task.id, config.tasks_dir)

    # B4 (I07) — a step with a part that failed for good asks the owner
    # before anything after it runs.
    failure = None if active_futures else _park_unanswered_failure(task, config)
    if failure == "accepted":
        return "reload", load_task(task.id, config.tasks_dir)
    if failure == "parked":
        return "park", load_task(task.id, config.tasks_dir)

    # B3 (G05) — completion is False while a question is open, so a question
    # left at the end is posed below instead of the task finalizing with it
    # unasked.
    finished = _finish_if_complete(task, config, active_futures, brain_session_id,
                                   complete=complete)
    if finished == "finalized":
        return "finalized", task
    if finished == "reload":
        return "reload", load_task(task.id, config.tasks_dir)

    # M1 + B3 — the first question that may be put to the owner NOW.
    if not active_futures and _pause_on_pending_gate(task, config):
        return "reload", load_task(task.id, config.tasks_dir)

    # PARKED ON JOB — release subtasks whose job settled, so they are in this
    # pass's ready set (orchestrator/job_park.py).
    from okuro.orchestrator import job_park as _job_park
    if _job_park.parked(task) and _job_park.release_settled(task, config.tasks_dir):
        task = load_task(task.id, config.tasks_dir)
    return "go", task


def _no_ready_work(task: Task, config: Config, active_futures: dict, brain_session_id,
                   *, complete) -> tuple[str, Task]:
    """THE "nothing ready, nothing running" branch of both loops. Returns
    ``(action, task)``: "finalized" / "ended" (the loop ends), "reload" (loop
    again), "park" (a job or a human: the caller parks and exits)."""
    finished = _finish_if_complete(task, config, active_futures, brain_session_id,
                                   complete=complete)
    if finished == "finalized":
        return "finalized", task
    if finished == "reload":
        return "reload", load_task(task.id, config.tasks_dir)
    # Owner decision A (2026-10-12) — nothing is ready because the next step
    # waits for an earlier step's quality check (the barrier's
    # ``earlier_check_pending``): run it now — the bottom-of-pass advance,
    # reached from here because a fresh engine (a job settled while parked)
    # has nothing else to do — then dispatch on the next pass. Reload only
    # when a check settled, so a check that cannot settle falls through to
    # the surfaces below instead of looping.
    from okuro.orchestrator.state import gate_in_force, phase_review_due

    def _due(t: Task) -> set:
        return {p.id for p in t.phases if phase_review_due(t, p) and not gate_in_force(t, p)}

    due = _due(task)
    if due:
        task = _advance_finished_phases(task, config)
        if due - _due(task):
            return "reload", load_task(task.id, config.tasks_dir)
    # O5 — job steps in flight are not "stuck". Settle any
    # that finished; otherwise park engineless on an awaiting
    # of kind `job` through the SAME exit a headless gate
    # takes. The API's job watcher resumes a fresh engine.
    from okuro.orchestrator import job_step as _job_step
    if _job_step.waiting(task):
        if _settle_job_steps(task, config):
            return "reload", load_task(task.id, config.tasks_dir)
        _job_step.park(task, config.tasks_dir)
        return "park", load_task(task.id, config.tasks_dir)
    # PARKED ON JOB — an agent waiting on a job that is not a
    # job step of this task (one it started itself): poll the
    # job instead of declaring the plan stuck. A job step's
    # job parks the engine above; its watcher resumes us.
    from okuro.orchestrator import job_park as _job_park
    _park_wait = _job_park.wait_seconds(task)
    if _park_wait is not None:
        time.sleep(_park_wait)
        return "reload", load_task(task.id, config.tasks_dir)
    # R4 — a subtask waiting out a recovery backoff is not
    # stuck: wait for it instead of parking the task.
    _wait = recovery_wait_seconds(task)
    if _wait is not None:
        time.sleep(min(_wait, 5.0))
        return "reload", load_task(task.id, config.tasks_dir)
    # Fix A — recurring runs never wedge on a human gate.
    # Reaching here means no ready work, nothing running, not
    # complete: a failed/blocked subtask with retries
    # exhausted. A recurring run has no human watching to
    # resolve a blocked_review, and the schedule's next run
    # supersedes it — so terminal-fail instead of parking on
    # blocked_review/waiting_user (which the reconciler would
    # otherwise re-park on every restart). Oneshot tasks keep
    # the awaiting/blocked_review surface below.
    if getattr(task, "task_type", "oneshot") == "recurring":
        _terminate_recurring_run_failed(task, config)
        return "ended", task
    # Distinguish "awaiting the user" from "genuinely stuck".
    # A retries-cap hit (reviewer FAIL or handle_failure)
    # routes through set_awaiting, which flips task.status to
    # "waiting_user" and populates task.awaiting. In that case
    # get_ready_subtasks short-circuits to [] (the awaiting
    # kind is in deliberation._HALT_AWAITING_KINDS) and we land
    # here — but the task is NOT a silent failure: the user has
    # a resolve endpoint. Surface it and stop the loop WITHOUT
    # marking the task failed/blocked.
    awaiting = getattr(task, "awaiting", None)
    if awaiting is not None or task.status == "waiting_user":
        reason = getattr(awaiting, "message", "") or (
            "Task is awaiting your input."
        )
        kind = getattr(awaiting, "kind", "") or "awaiting_user"
        print(
            f"\n[AWAITING USER] Loop paused — {kind}: {reason}"
        )
        append_log(task.id, {
            "type": "orchestrator_state",
            # ROCK-SOLID v5 P1.1 — this site's own comment
            # above says "the task is NOT a silent failure:
            # the user has a resolve endpoint" — it was
            # still emitting "error". Not in the evidence
            # inventory's 12-site list; found by a live
            # sweep for remaining state="error" emissions.
            "state": "waiting",
            "label": f"Awaiting you — {reason}"[:300],
        }, config.tasks_dir)
        # Park = engineless: write .exited + clear lease so the
        # launcher doesn't respawn and the snapshot reads idle.
        # The resolve endpoint respawns a fresh --resume engine.
        park_engine_exit(
            task.id, config.tasks_dir, reason=f"park:{kind}",
        )
        return "ended", task
    # Genuinely stuck — no ready work, nothing running, no
    # awaiting surface. This is a real block (e.g. an
    # unsatisfiable dependency). Surface it via set_awaiting so
    # the user sees a reason + can act, instead of a silent
    # status="blocked" kill with nothing on screen.
    print("\n[BLOCKED] No subtasks ready. Remaining subtasks are blocked or failed.")
    from okuro.orchestrator.gate_messages import humanize_gate as _hg
    from okuro.orchestrator.gate_messages import exit_continue_words as _exit_words
    _gm = _hg("blocked_review", "stuck", {
        "phase_id": "?",
        "raw_reason": ("no subtasks ready and none running — unmet "
                       "dependency or a subtask the scheduler refuses "
                       "to dispatch"),
    })
    blocked_reason = _gm.to_message()
    try:
        from okuro.orchestrator.state import set_awaiting as _set_awaiting
        _set_awaiting(
            task, config.tasks_dir,
            kind="blocked_review",
            message=blocked_reason,
            endpoint=f"/api/tasks/{task.id}/override-blocked-review",
            payload={"reason": "no_subtasks_ready",
                     "presentation": _gm.to_presentation(),
                     # WP A4 — an exit card: its reason class and what
                     # Continue costs ride in the card data; the task-level
                     # answer endpoint takes continue / stop on it
                     "cause": "stuck", "reason_class": "stuck",
                     "options": list(_gm.options),
                     "recommended_action": _gm.recommended,
                     "continue_words": _exit_words("stuck", {})},
        )
    except Exception as exc:
        logger.warning("blocked set_awaiting failed: %r", exc)
        task.status = "blocked"
        update_task_status(task, config.tasks_dir)
    append_log(task.id, {
        "type": "orchestrator_state",
        # ROCK-SOLID v5 P1.1 — recoverable park, not a
        # failure (evidence inventory mismatch #12/#13).
        "state": "waiting",
        "label": "Blocked — no parts ready",
    }, config.tasks_dir)
    notify_channel("needs_decision", task.id, task.description,
                   error="No subtasks are ready to run")
    # Park = engineless: write .exited so the launcher does not
    # respawn this parked engine; /override-blocked-review
    # respawns a fresh one when the user acts.
    park_engine_exit(
        task.id, config.tasks_dir, reason="park:blocked_review",
    )
    return "ended", task



def _advance_finished_phases(task: Task, config: Config) -> Task:
    """THE bottom-of-pass phase advance of both loops: the M3 review on every
    newly finished phase (``_phase_review_on``), then every closable phase
    (``state.phase_closable``) closed with its one closed status, a
    checkpoint and ``current_phase`` moved on. Returns the fresh task."""
    task = load_task(task.id, config.tasks_dir)
    phase_advanced = False
    # M3 phase review — shared helper. Returns True if any phase was
    # reset/blocked, in which case this pass skips the advance.
    m3_reset_any = False
    if _phase_review_on(task):
        m3_reset_any = _run_phase_review_gates(task, config)
        if m3_reset_any:
            task = load_task(task.id, config.tasks_dir)
    if not m3_reset_any:
        # C7 — set_phase_status pairs the flip with a canonical
        # phase_status_changed event (persisted + emitted per phase).
        from okuro.orchestrator.state import (
            CLOSED_PHASE_STATUSES, closed_phase_status, phase_closable, set_phase_status,
        )
        for phase in task.phases:
            # One closability predicate (state.phase_closable): an empty step
            # with a question in force is not done.
            if not phase_closable(task, phase):
                continue
            create_checkpoint(
                task.id, config.tasks_dir,
                checkpoint_type=CheckpointType.PHASE,
                reason=f"Phase {phase.id} complete",
                phase_id=phase.id,
            )
            # B4 — one closed status: replaced/stopped/skipped are never
            # written done.
            set_phase_status(task, phase, closed_phase_status(phase), config.tasks_dir)
            print(f"\n[PHASE {phase.id} COMPLETE]")
            for next_phase in task.phases:
                if next_phase.status not in CLOSED_PHASE_STATUSES:
                    task.current_phase = next_phase.id
                    phase_advanced = True
                    break
            else:
                task.current_phase = phase.id
                phase_advanced = True
    # A drawn workflow's fan-out cannot be planned up front — its item count
    # only exists once an upstream phase has produced the list. B5: the queue
    # drain at the loop top records it once its source artifact appears and
    # applies it in order, compiled from the pinned workflow revision.
    if phase_advanced:
        update_task_status(task, config.tasks_dir)
        save_plan(task, config.tasks_dir)
    return task


def _replan_phase_review(task: Task, config: Config) -> bool:
    """Run the re-plan phase review (okuro.orchestrator.replan.phase_review)
    when ``orchestrator.replan_review`` is on (default).

    True when it changed the task (caller reloads and loops). A crash must
    not kill the run or loop forever: the phase's signals are closed as
    ``failed``, the phase is marked reviewed, and the loop goes on.
    """
    from okuro.orchestrator import replan as _replan

    # Same switch shape as the tailor pass: a config without an orchestrator
    # section (library callers, stub configs) runs no review.
    try:
        if not getattr(config.orchestrator, "replan_review", True):
            return False
    except AttributeError:
        return False
    try:
        return _replan.phase_review(task, config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] re-plan phase review failed: %r", task.id, exc)
        try:
            _replan.fail_safe(task, config, exc)
        except Exception as exc2:  # noqa: BLE001
            logger.warning("[%s] re-plan fail-safe failed too: %r", task.id, exc2)
            return False
        return True


def _drain_plan_queue(task: Task, config: Config) -> bool:
    """B5 — the ONE place a running plan changes: apply the head of the
    plan-change queue (``plan_queue.drain``) — the owner's follow-ups, step
    signals and review verdicts (through the phase review), fan-outs and the
    offer of a newer workflow revision, in record order. True when the task
    changed (the caller reloads and loops)."""
    from okuro.orchestrator import plan_queue

    return plan_queue.drain(task, config, continuations=_drain_pending_continuations,
                            review=_replan_phase_review)


def _drain_pending_continuations(task: Task, config: Config,
                                 only: Optional[list] = None) -> bool:
    """Decompose any continuation recorded but never turned into phases.

    Closes the continue-vs-resume race. When a continuation arrives for an
    already-`done` task, ``continue_task`` records the intervention and spawns
    a ``--continue`` engine — but that engine can stall in the pre-decompose
    compression step long enough for the daemon engine-reconciler to respawn a
    ``--resume`` engine, which finds every original phase done, finalizes to
    ``done`` + writes ``.exited``, and the scope teardown kills ``--continue``
    before ``decompose_continuation`` ever runs. The intervention survives on
    disk (``before_phase_id`` > highest phase id); this drain lets WHICHEVER
    engine reaches the work loop materialize it, so the race winner no longer
    matters.

    Idempotent: the applied follow-up is stamped on its phases
    (``Phase.change_ids``) and marked applied, so a second pass finds nothing
    pending. Mutates ``task`` in place with the reloaded
    phases/graph/interventions. Returns True if phases were appended.

    B5 — the queue's applier for follow-ups: ``only`` names the follow-ups at
    the head of the queue (later ones wait behind any other entry), and the
    phases are committed by ``plan_queue.commit`` (stamped, the entry closed,
    a revision recorded — re-based when the plan moved since it was asked).
    """
    from okuro.orchestrator.state import pending_continuations

    pend = pending_continuations(task)
    if only is not None:
        pend = [i for i in pend if i.id in set(only)]
    if not pend:
        return False

    # Split by the deliberation-on-continuation toggle. A fresh council needs a
    # DAG (deliberate mode); auto-execute tasks always take the single-shot
    # path regardless of the toggle.
    can_deliberate = task.graph is not None and bool(task.graph.nodes)
    council_pend = [
        i for i in pend
        if can_deliberate and _should_deliberate_continuation(task, i, config)
    ]
    plain_pend = [i for i in pend if i not in council_pend]

    changed = False

    # (A) Deliberate continuations — seed a fresh council round each. Phases are
    # NOT created here; the council resolves later (positions → discussion →
    # user proceed → auto-decompose). Seeding marks intervention.council_round
    # so this drain does not re-seed on the next tick.
    for i in council_pend:
        try:
            if _seed_continuation_council(task, i, config):
                changed = True
        except Exception as e:
            print(f"[CONTINUE-COUNCIL] seeding failed for {i.id} ({e}) — "
                  f"falling back to single-shot decompose")
            plain_pend.append(i)

    # (B) Single-shot continuations — decompose + append immediately (the
    # original race-recovery path).
    if plain_pend:
        instructions = "\n\n".join(i.text for i in plain_pend)
        print(
            f"[CONTINUE-DRAIN] {len(plain_pend)} un-decomposed continuation(s) "
            f"— decomposing (single-shot)"
        )
        task.status = "planning"
        update_task_status(task, config.tasks_dir)
        plan_error = ""
        try:
            new_phases = decompose_continuation(instructions, task, config)
            if not new_phases:
                plan_error = "the planner produced no steps"
        except Exception as e:
            print(f"[ERROR] Pending-continuation decomposition failed: {e}")
            new_phases = []
            plan_error = str(e) or e.__class__.__name__
        if plan_error:
            # R2 — a typed record, not just stdout: the user's follow-up must
            # not vanish into a clean 'done' with nothing saying it failed.
            try:
                append_log(task.id, {
                    "type": "continuation_planning_failed",
                    "interventions": [i.id for i in plain_pend],
                    "error": plan_error[:500],
                }, config.tasks_dir)
            except OSError as exc:  # a task built in memory has no log yet
                logger.warning("[%s] planning failure row not written: %r", task.id, exc)
            # B8 (P12) — one retry, then the owner is asked (try again /
            # drop it). It was re-planned on every idle pass, and a run with
            # nothing else left ended done with the follow-up never planned.
            from okuro.orchestrator import plan_queue as _pq
            try:
                _pq.record_planning_failure(task, plain_pend, plan_error, config.tasks_dir)
            except Exception as exc:  # noqa: BLE001 — recording never kills the run
                logger.warning("[%s] follow-up planning failure not recorded: %r", task.id, exc)
        if new_phases:
            superseded = apply_supersedes(task, new_phases, config.tasks_dir)
            if superseded:
                print(
                    f"[SUPERSEDED] {len(superseded)} prior subtask(s) marked "
                    f"obsolete by drained correction: {', '.join(superseded)}"
                )
            # B4 + B5 (P02) — every follow-up is a plan change on the card
            # ("Your follow-up was added"), recorded by the queue's writer.
            from okuro.orchestrator import plan_queue
            plan_queue.commit(task, plain_pend, new_phases, config.tasks_dir,
                              kind="follow_up", by="owner", why=instructions,
                              replaced=superseded,
                              extra={"interventions": [i.id for i in plain_pend]})
            append_log(task.id, {
                "type": "continuation_drained_on_resume",
                "interventions": [i.id for i in plain_pend],
                "new_phases": [p.id for p in new_phases],
            }, config.tasks_dir)
            print(
                f"[CONTINUE-DRAIN] appended {len(new_phases)} phase(s): "
                f"{', '.join(str(p.id) for p in new_phases)}"
            )
            changed = True

    # Reload the mutated task in place ONLY when something wrote to disk
    # (council seeding or append_phases). When nothing was produced, avoid a
    # disk read (the task may be purely in-memory) and simply restore `active`
    # so the loop can finalize cleanly rather than parking in `planning`.
    if changed:
        fresh = load_task(task.id, config.tasks_dir)
        task.phases = fresh.phases
        task.graph = fresh.graph
        task.interventions = fresh.interventions
        task.revisions = fresh.revisions
    task.status = "active"
    update_task_status(task, config.tasks_dir)

    return changed


def _finalize_task(task: Task, config: Config, active_futures: dict,
                   brain_session_id: Optional[str] = None):
    """Drain in-flight futures, run the optional verify gate, then mark
    the task done. A non-zero verify exit short-circuits to status=failed
    so harvest/continuation/source-todo cleanup do not fire on broken
    code."""
    if active_futures:
        for future in as_completed(active_futures):
            subtask = active_futures[future]
            try:
                result = future.result()
                if result["success"]:
                    # Route through _finalize_subtask so the disk-verify check
                    # also applies to drained futures (otherwise a subagent that
                    # finished while the loop was exiting could ghost-complete).
                    if _finalize_subtask(task, subtask, result, config):
                        logger.info("Drained future %s completed successfully", subtask.id)
                else:
                    logger.warning("Drained future %s failed: %s", subtask.id, result.get("error", "unknown"))
            except Exception as e:
                logger.warning("Drained future %s raised exception: %s", subtask.id, e)

    # Adopt declared project_path from role-handover briefs BEFORE the
    # verify gate fires. Subagents that realized work in a project root
    # set brief["project_path"]; the freshest non-empty wins. Without
    # this, verify_command (which needs a cwd) would fail and the
    # preview "See result" feature would fall back to scanning
    # task_dir/artifacts.
    _adopt_declared_project_path(task, config)

    # B4 (D6 / W1 = A) — a run the owner stopped (a rejected plan, an answer
    # whose effect is stop) ends `stopped`: never `done`, nothing to verify,
    # no next-step suggestions, its to-do stays open and no success notice
    # goes out (matrix I05 / I06: it finalized `done` and closed the to-do).
    from okuro.orchestrator.gate_effects import stop_in_effect as _stop_in_effect
    _stop = _stop_in_effect(task)

    # Build/test gate. The reconciler's existing checks are structural
    # (Stream A+B presence, brief.outcome=="success") and trust the
    # subagent's self-attestation. verify_command is the answer to "the
    # subagents claimed success but does the code actually work?".
    if task.verify_command and not _stop:
        print(f"\n[VERIFY] running: {task.verify_command}")
        passed, output = _run_verify_command(task, config)
        if not passed:
            task.status = "failed"
            update_task_status(task, config.tasks_dir)
            append_log(task.id, {
                "type": "verify_failed",
                "command": task.verify_command,
                "output": output[:8000],
            }, config.tasks_dir)
            print(f"\n[VERIFY FAILED] {task.verify_command}")
            tail = output[-2000:] if len(output) > 2000 else output
            print(tail)
            # Theme E — mark exited so the launcher's respawn loop stops.
            try:
                from okuro.orchestrator.state import mark_engine_exited
                mark_engine_exited(task.id, config.tasks_dir, reason="verify_failed")
            except Exception:
                pass
            return
        append_log(task.id, {
            "type": "verify_passed",
            "command": task.verify_command,
        }, config.tasks_dir)
        print(f"[VERIFY OK] {task.verify_command} → exit 0")

    # Honest terminal status. `done` is reserved for a run where every subtask
    # actually succeeded. If any subtask failed permanently, or any was left
    # stranded behind one, the task finished but is NOT intact — say so.
    # Pre-split this line hard-wrote "done" unconditionally, so a task whose
    # later phases had been cascade-skipped still reported a clean success
    # (task-20260724-110216 shipped two hollow phases that way).
    # One derivation of "intact" (state.completion_caveats), shared with
    # derive_task_status: failed, stranded, shipped unreviewed (Override,
    # decision Q3), or advanced with open review findings.
    from okuro.orchestrator.state import TASK_STOPPED, completion_caveats
    _caveats = completion_caveats(task)
    if _stop:
        print(f"\n[STOPPED BY OWNER] gate {_stop.get('gate_id')} — "
              f"{_stop.get('selected_label', '')}; skipped "
              f"{len(_stop.get('skipped_subtasks') or [])} subtask(s)")
        final_status = TASK_STOPPED
    elif any(_caveats.values()):
        print(
            "\n[COMPLETE — PARTIAL] "
            + " · ".join(f"{k.replace('_ids', '').replace('_', ' ')}: "
                         f"{', '.join(v) or 'none'}" for k, v in _caveats.items())
        )
        final_status = "completed_partial"
    else:
        print("\n[COMPLETE] All subtasks finished!")
        final_status = "done"

    try:
        from okuro.orchestrator.capabilities.harvester import harvest_capabilities
        caps = harvest_capabilities(str(config.tasks_dir / task.id), config)
        if caps:
            append_log(task.id, {
                "type": "capabilities_harvested",
                "count": len(caps),
                "ids": [c.id for c in caps],
            }, config.tasks_dir)
            print(f"[HARVEST] Extracted {len(caps)} reusable capabilities")
    except Exception as e:
        logger.warning("Capability harvesting failed (non-blocking): %s", e)

    # Auto-generate continuation suggestions at the canonical completion
    # boundary. Previously this only fired at the very end of orchestrator_loop
    # (line ~806) — but the normal exit path breaks out of the loop from
    # _finalize_task, and any exception after that skipped suggestion
    # generation entirely. Calling here makes suggestions a first-class
    # completion side-effect that the UI can rely on.
    if final_status != TASK_STOPPED:
        append_log(task.id, {
            "type": "orchestrator_state",
            "state": "generating",
            "label": "Generating 3 next steps…",
        }, config.tasks_dir)
        try:
            _generate_continuation_suggestions(task, config)
        except Exception as e:
            logger.warning("Continuation suggestion generation failed (non-blocking): %s", e)
        append_log(task.id, {
            "type": "orchestrator_state",
            "state": "idle",
            "label": "",
        }, config.tasks_dir)

    # R12 — the terminal status is published LAST. It used to be written
    # before harvest and suggestions, so an engine killed in that window left
    # a 'done' task with no next steps (20 of 32 finished tasks since June).
    # Until this write the task is still active and the daemon resumes it.
    task.status = final_status
    update_task_status(task, config.tasks_dir)
    if final_status == "completed_partial":
        append_log(task.id, {"type": "task_completed_partial", **_caveats},
                   config.tasks_dir)
    if final_status == TASK_STOPPED:
        append_log(task.id, {"type": "task_stopped", "gate_id": _stop.get("gate_id", ""),
                             "phase_id": _stop.get("phase_id"),
                             "by": _stop.get("resolved_by", ""),
                             "option": _stop.get("selected_label", "")},
                   config.tasks_dir)
        notify_channel("task_stopped", task.id, task.description,
                       extra={"option": _stop.get("selected_label", "")})
        try:
            from okuro.orchestrator.state import mark_engine_exited
            mark_engine_exited(task.id, config.tasks_dir, reason=f"finalize_{task.status}")
        except Exception:
            pass
        return

    # Close the todo→task→done loop: if this task was spawned from a
    # registered todo (Now-page click), mark the todo done now that
    # execution wrapped up. Failures are non-blocking — the todo stays
    # open for manual handling.
    if task.source_todo_id:
        try:
            from okuro.sense.todos import todo_done
            todo_done(task.source_todo_id)
            print(f"[TODO] marked done: {task.source_todo_id}")
        except Exception as exc:
            logger.warning("Failed to close source todo %s: %s",
                           task.source_todo_id, exc)

    # Close the thought→task→resolved loop: same pattern for action-items
    # that were rendered inside a parent thought (Now-page Action Items
    # column). update_thought sets status='resolved' so the thought
    # drops out of the daily-digest unresolved bucket.
    if task.source_thought_id:
        try:
            from okuro.sense.thoughts import update_thought
            update_thought(task.source_thought_id, status="resolved")
            print(f"[THOUGHT] marked resolved: {task.source_thought_id}")
        except Exception as exc:
            logger.warning("Failed to resolve source thought %s: %s",
                           task.source_thought_id, exc)

    # The notice says how the run ended (B4): "completed successfully" only
    # for an intact run.
    notify_channel("task_complete" if final_status == "done" else "task_completed_partial",
                   task.id, task.description)

    # Theme E — write `.exited` so the launcher's respawn loop terminates.
    # Mirrors the existing panel-confirmation / capability-gap exit paths.
    try:
        from okuro.orchestrator.state import mark_engine_exited
        mark_engine_exited(task.id, config.tasks_dir, reason=f"finalize_{task.status}")
    except Exception:
        pass


def _persist_capability_gap(task, gap, phase0_subtasks: list[dict], tasks_dir: Path) -> None:
    """Write the gap + Phase 0 plan to ``capability_gap.json`` for the API.

    The orchestrator UI / API surfaces this file so the user can approve
    the Phase 0 plan before it executes. Atomic via os.replace.
    """
    target = tasks_dir / task.id / "capability_gap.json"
    payload = {
        "task_id": task.id,
        "kind": gap.kind,
        "summary": gap.summary,
        "creator_roles": gap.creator_roles,
        "slot_descriptions": gap.slot_descriptions,
        "payload": gap.payload,
        "phase0": phase0_subtasks,
        "status": "pending_approval",
        "created_at": datetime.utcnow().isoformat() + "Z",
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, target)


def _autopilot_accept_capability_gap(
    task, config, *, gap_kind: str, phase0: list[dict], roles, summary: str,
) -> Optional[str]:
    """F2 — try to auto-accept a capability_gap in-process.

    On a confident 'accept' from the profile: attach the Phase-0 subgraph via
    the SAME core the /capability-gap/accept endpoint uses (DP10, no
    HTTP-to-self), mark the gap json accepted (UI parity), flip the task to
    ``deliberating`` and persist — so the caller falls through into the
    deliberate while-loop and runs Phase 0 (mirrors the required_roles
    fast-path's "populate graph + fall through" pattern). Returns 'accept' when
    applied, else None (caller parks via set_awaiting exactly as today).
    """
    from okuro.orchestrator.autopilot import autopilot_gate
    roles_list = [str(r) for r in (roles or [])]
    chosen = autopilot_gate(
        config, task, config.tasks_dir,
        kind="capability_gap", options=["accept"],
        payload={
            "summary": summary,
            "phase0_count": len(phase0),
            "demanded_roles": roles_list,
            "message": (
                "This task needs new expertise "
                f"({', '.join(roles_list) or 'some specialists'}): {summary}"
            ),
        },
        ctx={"phase_id": 0},
    )
    if chosen != "accept":
        return None
    from okuro.orchestrator.deliberation import attach_capability_gap_phase0
    from okuro.orchestrator.state import (
        save_plan, save_task_meta, DAGGraph, Deliberation,
    )
    if not task.graph:
        task.graph = DAGGraph()
    if not task.deliberation:
        task.deliberation = Deliberation()
    attach_capability_gap_phase0(task.graph, gap_kind, phase0)
    try:
        gap_path = config.tasks_dir / task.id / "capability_gap.json"
        if gap_path.exists():
            data = json.loads(gap_path.read_text())
            data["status"] = "accepted"
            gap_path.write_text(json.dumps(data, indent=2))
    except Exception as exc:
        logger.warning("autopilot capability_gap json mark failed: %r", exc)
    task.status = "deliberating"
    save_plan(task, config.tasks_dir)
    save_task_meta(task, config.tasks_dir)
    print("[AUTOPILOT] capability_gap accepted — Phase 0 injected in-process")
    return "accept"


def _autopilot_confirm_panel(task, config, panel_payload: list[dict]) -> Optional[str]:
    """F2 — try to auto-confirm the proposed expert panel in-process.

    On a confident 'confirm': create the round-1 position + discussion nodes via
    the SAME core the /panel endpoint uses (create_position_nodes, DP10), flip
    to ``deliberating`` and persist so the caller falls through into the
    deliberate while-loop. 'edit' (or abstain) returns None → caller parks (a
    human edit cannot be synthesized). Returns 'confirm' when applied.
    """
    from okuro.orchestrator.autopilot import autopilot_gate
    roles = [p.get("role_id", "") for p in panel_payload if p.get("role_id")]
    if not roles:
        return None
    chosen = autopilot_gate(
        config, task, config.tasks_dir,
        kind="panel_confirmation", options=["confirm", "edit"],
        payload={
            "proposed_roles": roles,
            "message": (
                f"Confirm the {len(roles)}-role expert panel "
                f"({', '.join(roles)}) or edit it before work begins."
            ),
        },
        ctx={"phase_id": 0},
    )
    if chosen != "confirm":
        return None
    from okuro.orchestrator.deliberation import create_position_nodes
    from okuro.orchestrator.state import (
        save_plan, save_task_meta, DAGGraph, Deliberation,
    )
    if not task.graph:
        task.graph = DAGGraph()
    if not task.deliberation:
        task.deliberation = Deliberation()
    task.deliberation.strategy = "parallel"
    task.deliberation.panel = list(roles)
    create_position_nodes(task.graph, roles=roles, round_num=1)
    task.status = "deliberating"
    save_plan(task, config.tasks_dir)
    save_task_meta(task, config.tasks_dir)
    print(f"[AUTOPILOT] panel confirmed in-process ({len(roles)} roles)")
    return "confirm"


def _autopilot_proceed_discussion(task, config, node) -> Optional[str]:
    """F2 — try to auto-proceed a council discussion in-process.

    On a confident 'proceed', resolve the discussion via the SAME core the
    /discussion/{id}/proceed endpoint uses — default assignments (every done
    position role as ``acknowledge``) + resolve_discussion (DP10) — so the
    deliberate loop's auto-decompose picks up the resolved node with no park.
    Returns None (caller parks) when the resolver abstains, when any input
    position is still non-terminal, or when there is no done position to draw
    authority from (mirrors the endpoint's 409/400 guards). 'proceed' when
    applied.
    """
    from okuro.orchestrator.autopilot import autopilot_gate
    chosen = autopilot_gate(
        config, task, config.tasks_dir,
        kind="discussion_proceed", options=["proceed"],
        payload={
            "discussion_id": node.id,
            "round": int(getattr(node, "round", 1) or 1),
            "message": (
                "The expert panel is ready — each expert shared a position. "
                "Proceed to continue."
            ),
        },
        ctx={"subtask_id": node.id},
    )
    if chosen != "proceed":
        return None
    terminal = {"done", "skipped", "dismissed"}
    done_roles: list[str] = []
    pending: list[str] = []
    for pred_id in task.graph.get_predecessors(node.id):
        pred = task.graph.get_node(pred_id)
        if pred is None or pred.type != "position":
            continue
        if pred.status not in terminal:
            pending.append(pred_id)
        elif pred.status == "done" and pred.role:
            done_roles.append(pred.role)
    if pending or not done_roles:
        # Not all positions terminal, or no authority signal — park (the
        # endpoint would 409/400 here too).
        return None
    assignments_raw = [
        {"role": r, "action": "acknowledge", "leads": "", "reasoning": ""}
        for r in done_roles
    ]
    from okuro.orchestrator.deliberation import resolve_discussion
    resolve_discussion(
        task, node.id, assignments_raw,
        getattr(node, "user_statement", "") or "", config.tasks_dir,
    )
    print(
        f"[AUTOPILOT] discussion {node.id} proceeded in-process "
        f"({len(done_roles)} position(s))"
    )
    return "proceed"


def _autopilot_resolve_timeout_cap(
    task, config, subtask, timeout_budget: int, raw_err: str,
) -> Optional[str]:
    """F2 — try to auto-resolve a timeout-cap in-process.

    Applies the SAME action the /timeout-cap-resolve endpoint performs (DP10):
      * extend_and_retry — stage a one-shot wall-clock override sidecar +
        reset the subtask to pending/retries=0 so the C5 guard releases it.
      * mark_done        — flip to done.
      * skip             — flip to skipped (a SATISFIED status: dependents
        still run, matching the pre-split behaviour of an explicit skip).
      * permanent_fail   — flip to failed. Dependents are left `pending` and
        become derivably blocked (state.blocked_upstream_ids); they revive
        automatically if this subtask is later retried green.
    Returns the chosen action when applied, else None (caller parks).
    """
    from okuro.orchestrator.autopilot import autopilot_gate
    options = ["extend_and_retry", "mark_done", "skip", "permanent_fail"]
    attempts = config.execution.max_retries + 1
    chosen = autopilot_gate(
        config, task, config.tasks_dir,
        kind="timeout_cap", options=options,
        payload={
            "subtask_id": subtask.id,
            "role": subtask.role,
            "retries": subtask.retries,
            "last_timeout_s": int(timeout_budget),
            "last_error": raw_err[:500],
            "message": (
                f"{subtask.role} ({subtask.id}) timed out {attempts}× at "
                f"{timeout_budget}s. Extend & retry, mark done, skip, or "
                "permanent-fail?"
            ),
        },
        ctx={"subtask_id": subtask.id, "phase_id": getattr(subtask, "phase_id", None)},
    )
    if chosen not in options:
        return None
    now_iso = datetime.utcnow().isoformat()
    if chosen == "extend_and_retry":
        try:
            from okuro.orchestrator.dispatcher import (
                _PER_ROLE_TIMEOUT_BASE as _BASE,
                _DEFAULT_TIMEOUT_BASE as _DEF,
                _RETRY_TIMEOUT_BUMP_CAP as _CAP,
            )
            new_timeout = int(_BASE.get(subtask.role or "", _DEF) + 2 * _CAP)
        except Exception:
            new_timeout = max(int(timeout_budget) * 2, 1800)
        try:
            sidecar = config.tasks_dir / task.id / ".timeout-overrides.json"
            existing: dict = {}
            if sidecar.exists():
                existing = json.loads(sidecar.read_text(encoding="utf-8") or "{}")
                if not isinstance(existing, dict):
                    existing = {}
            existing[subtask.id] = new_timeout
            sidecar.write_text(json.dumps(existing), encoding="utf-8")
        except Exception as exc:
            logger.warning("autopilot timeout extend sidecar failed: %r", exc)
            return None
        update_subtask(task.id, subtask.id, {
            "status": "pending", "retries": 0, "error": "",
            "started_at": "", "completed_at": "",
        }, config.tasks_dir)
    elif chosen == "mark_done" and not _deliverable_present(task.id, subtask, config.tasks_dir):
        # Return gate (lesson 211): the autopilot chooses, it cannot make a
        # dispatch that left nothing complete. The owner's own mark_done
        # (/timeout-cap-resolve) is an override and stays theirs.
        why = (f"failed dispatch: {subtask.role} timed out without its deliverable "
               "— autopilot mark_done refused, recorded as failed")
        _record_failed_dispatch(task, subtask, why, config.tasks_dir)
        update_subtask(task.id, subtask.id, {
            "status": "failed", "completed_at": now_iso, "error": why,
        }, config.tasks_dir)
        chosen = "permanent_fail"
    elif chosen == "mark_done":
        update_subtask(task.id, subtask.id, {
            "status": "done", "completed_at": now_iso, "error": "",
        }, config.tasks_dir)
    elif chosen == "skip":
        update_subtask(task.id, subtask.id, {
            "status": "skipped", "completed_at": now_iso,
            "error": "autopilot skipped via timeout_cap",
        }, config.tasks_dir)
    else:  # permanent_fail
        update_subtask(task.id, subtask.id, {
            "status": "failed", "completed_at": now_iso,
            "error": "autopilot permanent_fail via timeout_cap",
        }, config.tasks_dir)
    print(f"[AUTOPILOT] timeout_cap {subtask.id} → {chosen} in-process")
    return chosen


def _check_phase0_completion(task, tasks_dir: Path) -> bool:
    """Return True iff Phase 0 just resolved a capability gap.

    Reads ``capability_gap.json``; if the user previously accepted the
    gap (status='accepted') and every Phase 0 execution node now lives
    in a terminal-success state, flips gap status to ``phase0_complete``
    and persists. The caller breaks out of the deliberation loop so the
    process exits cleanly — the next GET /proposed-panel re-runs match
    against the now-updated role registry.

    Idempotent: returns False once status is already ``phase0_complete``.
    """
    gap_path = tasks_dir / task.id / "capability_gap.json"
    if not gap_path.exists():
        return False
    try:
        gap = json.loads(gap_path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if gap.get("status") != "accepted":
        return False

    phase0_ids = {p.get("id") for p in gap.get("phase0", []) if p.get("id")}
    if not phase0_ids or not task.graph:
        return False

    terminal_success = {"done", "completed", "succeeded"}
    for node in task.graph.nodes:
        if node.id in phase0_ids and node.status not in terminal_success:
            return False

    gap["status"] = "phase0_complete"
    tmp = gap_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(gap, indent=2))
    os.replace(tmp, gap_path)

    # PR A — emit role_drafted for any roles the designer subagent
    # registered with maturity='draft' during phase 0. The FE listens for
    # this event in _STATE_CHANGE_EVENTS and refetches /api/roles?
    # maturity=draft so the user can promote each draft. Without this
    # the only signal is the closing of the phase, which doesn't tell the
    # FE which roles landed.
    try:
        from okuro.db import get_db
        db = get_db()
        rows = db.fetchall(
            "SELECT role_id, domain, description FROM roles "
            "WHERE maturity = 'draft'"
        ) or []
        for row in rows:
            try:
                append_log(task.id, {
                    "type": "role_drafted",
                    "role_id": row["role_id"],
                    "domain": row["domain"],
                    "description": (row["description"] or "")[:300],
                    "source": "designer",
                }, tasks_dir)
            except Exception as exc:
                logger.warning("role_drafted emit failed: %r", exc)
    except Exception as exc:
        logger.warning("role_drafted DB scan failed: %r", exc)

    return True


def _emit_capability_gap_event(task, gap) -> None:
    """Append a blocking ``open_question`` event flagging the gap.

    Uses the existing M2 ``task_events`` log so downstream consumers
    (compressor, reviewer, UI) discover the gap through the same
    append-only surface used by every other deliberation signal.
    """
    try:
        from okuro.sense.task_events import append_event
        append_event(
            task_id=task.id,
            subtask_id=f"capability-gap-{gap.kind}",
            from_role="orchestrator",
            event_type="open_question",
            body={
                "question": gap.summary,
                "blocking": True,
            },
            created_by="capability_gap.escalate",
        )
    except Exception as exc:
        logger.warning("capability_gap event emit failed: %s", exc)


def deliberation_loop(task: Task, config: Config, args):
    """DAG-based orchestration loop for deliberation-mode tasks."""
    global shutdown_requested

    # C4 — clear any sentinel left over from a crashed predecessor (UI3).
    # deliberation_loop is reached via orchestrator_loop AND directly via
    # resume paths; the call is idempotent and cheap at both entry points.
    try:
        # P4.3 — reap BEFORE revive. Reconcile resets orphaned subtasks to
        # pending so this engine can dispatch them; doing that while a
        # predecessor's subagent is still writing is how one subtask ends up
        # with two live sessions.
        reap_predecessor_sessions(task.id, config.tasks_dir)
        reconcile_on_startup(task.id, config.tasks_dir)
    except Exception as exc:
        logger.warning("[%s] reconcile_on_startup raised: %r", task.id, exc)

    # PR C — enforce engine lease for deliberate-mode resume paths too
    # (some entry routes skip orchestrator_loop and land here directly).
    # The check is idempotent when orchestrator_loop already ran it.
    try:
        _enforce_engine_lease(task, config.tasks_dir)
    except SystemExit:
        raise
    except Exception as exc:
        logger.warning("[%s] engine lease check raised: %r", task.id, exc)

    # PR A — heartbeat for deliberate-mode entry. Idempotent: if
    # orchestrator_loop already started it, this is a no-op.
    try:
        start_orchestrator_heartbeat(task.id, config.tasks_dir)
    except Exception as exc:
        logger.warning("[%s] heartbeat start raised: %r", task.id, exc)

    from okuro.orchestrator.deliberation import (
        get_ready_nodes, council_follow_ups, council_plan_state, council_in_progress,
        run_complete,
        advance_discussion_state, build_execution_brief,
        propose_panel, create_position_nodes, create_execution_nodes,
    )
    from okuro.orchestrator.state import update_node, save_plan, save_task_meta, set_awaiting

    if not task.graph or not task.graph.nodes:
        # NAMED-ROLE DEMAND GAP (priority over panel match / required_roles).
        # When the user explicitly demands roles the registry cannot fill
        # (e.g. "use a legal advisor", "a media specialist"), offer to create
        # them BEFORE proceeding — even if OTHER roles match the task. The
        # whole-task zero-match detector below cannot catch this, because the
        # task still matches some existing role. Guarded by capability_gap.json:
        # runs only on first entry (no gap file yet), so accepted/declined/
        # completed gaps never re-trigger and the created roles match normally.
        _gap_file = config.tasks_dir / task.id / "capability_gap.json"
        if not _gap_file.exists():
            from okuro.orchestrator.capability_gap import (
                detect_named_role_gaps,
                build_phase0_subtasks,
            )
            try:
                from okuro.orchestrator.config import load_role_index
                from okuro.orchestrator.decomposer import format_role_index
                _role_index_text = format_role_index(load_role_index())
            except Exception:
                _role_index_text = ""
            # An LLM call (up to 60 s) before any other frame: say what runs,
            # or the thinker pill stays silent and the task reads as stuck
            # (todo da2b20f8 #2). The heartbeat re-emits it while it blocks.
            _emit_orchestrator_state(
                task, state="thinking",
                label="Checking whether all required roles exist…",
                tasks_dir=config.tasks_dir,
            )
            named_gap = detect_named_role_gaps(
                task.description, role_index_text=_role_index_text
            )
            if named_gap is not None:
                phase0 = build_phase0_subtasks(named_gap)
                _persist_capability_gap(task, named_gap, phase0, config.tasks_dir)
                _emit_capability_gap_event(task, named_gap)
                print(
                    f"\n[DELIBERATE] NAMED-ROLE GAP: "
                    f"{', '.join(named_gap.slot_descriptions)} — "
                    f"{len(phase0)} Phase 0 step(s) proposed."
                )
                from okuro.orchestrator.gate_messages import humanize_gate as _hg
                _gm = _hg("capability_gap", "", {
                    "phase_id": 0,
                    "roles": named_gap.slot_descriptions,
                    "summary": named_gap.summary,
                    "options": ["accept"],
                })
                # F2 autopilot — auto-accept in-process + fall through to the
                # deliberate loop; else park exactly as today.
                if _autopilot_accept_capability_gap(
                    task, config, gap_kind=named_gap.kind, phase0=phase0,
                    roles=named_gap.slot_descriptions, summary=named_gap.summary,
                ) != "accept":
                    set_awaiting(
                        task, config.tasks_dir,
                        kind="capability_gap",
                        message=_gm.to_message(),
                        endpoint=f"/api/tasks/{task.id}/capability-gap/accept",
                        payload={
                            "summary": named_gap.summary,
                            "phase0_count": len(phase0),
                            "creator_roles": [p.get("role", "") for p in phase0],
                            "demanded_roles": named_gap.slot_descriptions,
                            "presentation": _gm.to_presentation(),
                        },
                    )
                    _emit_orchestrator_state(
                        task, state="idle", label="",
                        tasks_dir=config.tasks_dir,
                    )
                    try:
                        from okuro.orchestrator.state import mark_engine_exited
                        mark_engine_exited(
                            task.id, config.tasks_dir,
                            reason="capability_gap_return",
                        )
                    except Exception:
                        pass
                    return

        # FAST-PATH: if user supplied valid required_roles, build the panel
        # directly without waiting for external panel confirmation. This honors
        # the "MUST include" contract of orchestrator_create.required_roles and
        # unblocks tasks where semantic role-match returns nothing. Validation
        # at create-time guarantees every id is real, but we re-check defensively.
        if task.required_roles:
            from okuro.roles.registry import get_role
            invalid = [r for r in task.required_roles if get_role(r) is None]
            if invalid:
                print(f"[DELIBERATE] required_roles contains unknown ids: {invalid}")
                print(f"[DELIBERATE] falling back to semantic role match.")
            else:
                print(f"[DELIBERATE] honoring required_roles directly ({len(task.required_roles)} roles): {task.required_roles}")
                from okuro.orchestrator.state import DAGGraph, Deliberation, save_plan
                if not task.graph:
                    task.graph = DAGGraph()
                if not task.deliberation:
                    task.deliberation = Deliberation()
                task.deliberation.strategy = "default"
                task.deliberation.panel = list(task.required_roles)
                create_position_nodes(task.graph, roles=task.required_roles, round_num=1)
                task.status = "deliberating"
                save_plan(task, config.tasks_dir)
                save_task_meta(task, config.tasks_dir)
                print(f"[DELIBERATE] panel auto-confirmed; deliberation graph created.")
                # fall through into the while-loop below so position nodes start running

        if not task.graph or not task.graph.nodes:
            print("\n[DELIBERATE] No panel confirmed yet.")
            print(f"[DELIBERATE] Proposing roles for: {task.description[:100]}")

            # The role match and the panel fit check (an LLM judge) run next:
            # one named frame for both (todo da2b20f8 #2).
            _emit_orchestrator_state(
                task, state="thinking",
                label="Choosing the panel for this task…",
                tasks_dir=config.tasks_dir,
            )
            suggestions = propose_panel(task.description)
            if suggestions:
                print(f"[DELIBERATE] Suggested panel ({len(suggestions)} roles):")
                for s in suggestions:
                    print(
                        f"  - {s.get('role_id', '?')} "
                        f"[{s.get('match_type', '?')}, sim={s.get('similarity', 0.0):.3f}]: "
                        f"{s.get('why', '')[:60]}"
                    )
            else:
                print("[DELIBERATE] No role suggestions returned by resolver.")

            # CAPABILITY-GAP ESCALATION (S3/S4).
            # When no role crosses the similarity threshold the engine must
            # not silently stall — emit a blocking open_question event and
            # persist a Phase 0 plan that the API/UI can surface for user
            # approval. The engine itself stays kind-agnostic — only
            # capability_gap knows about missing_role / missing_tool / etc.
            from okuro.orchestrator.capability_gap import (
                detect_capability_gap_from_panel,
                build_phase0_subtasks,
                PANEL_QUALITY_FLOOR,
            )
            # P-ROLE-1 — apply the quality floor so a weak-but-above-0.40 panel
            # (off-target roles) offers the create-role card instead of seeding
            # a poor deliberation. User can still decline and proceed.
            gap = detect_capability_gap_from_panel(
                suggestions, task_description=task.description,
                quality_floor=PANEL_QUALITY_FLOOR,
                llm_gate=True,
            )
            if gap is not None:
                phase0 = build_phase0_subtasks(gap)
                _persist_capability_gap(task, gap, phase0, config.tasks_dir)
                _emit_capability_gap_event(task, gap)
                print(
                    f"\n[DELIBERATE] CAPABILITY GAP: kind={gap.kind} — "
                    f"{len(phase0)} Phase 0 step(s) proposed."
                )
                print(f"[DELIBERATE] Approve / decline via API:")
                print(f"  GET  /api/tasks/{task.id}/capability-gap")
                print(f"  POST /api/tasks/{task.id}/capability-gap/accept")
                from okuro.orchestrator.gate_messages import humanize_gate as _hg
                _gm = _hg("capability_gap", "", {
                    "phase_id": 0,
                    "count": len(phase0),
                    "summary": gap.summary,
                    "options": ["accept"],
                })
                # F2 autopilot — auto-accept in-process + fall through to the
                # deliberate loop (the `else` panel path is skipped because gap
                # was not None); else park exactly as today.
                if _autopilot_accept_capability_gap(
                    task, config, gap_kind=gap.kind, phase0=phase0,
                    roles=getattr(gap, "slot_descriptions", None) or gap.creator_roles,
                    summary=gap.summary,
                ) != "accept":
                    set_awaiting(
                        task, config.tasks_dir,
                        kind="capability_gap",
                        message=_gm.to_message(),
                        endpoint=f"/api/tasks/{task.id}/capability-gap/accept",
                        payload={
                            "summary": gap.summary,
                            "phase0_count": len(phase0),
                            "creator_roles": [p.get("role", "") for p in phase0],
                            "presentation": _gm.to_presentation(),
                        },
                    )
                    _emit_orchestrator_state(
                        task, state="idle", label="",
                        tasks_dir=config.tasks_dir,
                    )
                    # capability_gap path returns from the deliberate loop —
                    # mark exit so liveness check honors it over the spawn-
                    # grace window.
                    try:
                        from okuro.orchestrator.state import mark_engine_exited
                        mark_engine_exited(task.id, config.tasks_dir, reason="capability_gap_return")
                    except Exception:
                        pass
                    return

            else:
                print(f"\n[DELIBERATE] Waiting for panel confirmation via API:")
                print(f"  POST /api/tasks/{task.id}/panel")
                print(f"  GET  /api/tasks/{task.id}/proposed-panel")
                panel_payload = [
                    {
                        "role_id": s.get("role_id", ""),
                        "similarity": float(s.get("similarity", 0.0)),
                        "match_type": s.get("match_type", ""),
                        "why": (s.get("why", "") or "")[:200],
                    }
                    for s in (suggestions or [])
                ]
                # Quality signals — UI surfaces a weak-match warning and shows
                # explicit role-name mentions found in the task body. Fixes the
                # "musician + system-documenter for an audio-engineering task"
                # class of bad picks: when the description literally names a role,
                # the user can add it with one click instead of typing it out.
                top_sim = max((p["similarity"] for p in panel_payload), default=0.0)
                quality_weak = top_sim < 0.20
                mentioned_roles: list[str] = []
                try:
                    from okuro.roles.registry import list_roles as _list_roles
                    desc_low = (task.description or "").lower()
                    proposed_ids = {p["role_id"] for p in panel_payload}
                    for r in _list_roles():
                        rid = r.get("id", "") if isinstance(r, dict) else getattr(r, "id", "")
                        if not rid or rid in proposed_ids:
                            continue
                        if rid.lower() in desc_low:
                            mentioned_roles.append(rid)
                        if len(mentioned_roles) >= 5:
                            break
                except Exception as exc:
                    logger.warning("mentioned-role detection failed: %r", exc)
                from okuro.orchestrator.gate_messages import humanize_gate as _hg
                _gm = _hg("panel_confirmation", "", {
                    "count": len(panel_payload),
                    "options": ["confirm", "edit"],
                })
                # F2 autopilot — auto-confirm the panel in-process + fall through;
                # else park exactly as today ('edit' cannot be synthesized).
                if _autopilot_confirm_panel(task, config, panel_payload) != "confirm":
                    set_awaiting(
                        task, config.tasks_dir,
                        kind="panel_confirmation",
                        message=_gm.to_message(),
                        endpoint=f"/api/tasks/{task.id}/panel",
                        payload={
                            "proposed": panel_payload,
                            "presentation": _gm.to_presentation(),
                            "strategy_default": "parallel",
                            "quality_weak": quality_weak,
                            "top_similarity": top_sim,
                            "mentioned_roles": mentioned_roles,
                        },
                    )
                    _emit_orchestrator_state(
                        task, state="idle", label="",
                        tasks_dir=config.tasks_dir,
                    )
                    # panel_confirmation path returns from the deliberate loop —
                    # mark exit so the API's next _ensure_engine_running call
                    # honors clean exit over the spawn-grace window.
                    try:
                        from okuro.orchestrator.state import mark_engine_exited
                        mark_engine_exited(task.id, config.tasks_dir, reason="panel_confirmation_return")
                    except Exception:
                        pass
                    return

    # The owner's plan approval (Task.plan_gate) — armed on every engine
    # start, as in the phase loop, so a council plan saved before the gate
    # was armed cannot run unapproved. No-op until the council has a plan.
    if arm_plan_gate(task):
        save_plan(task, config.tasks_dir)
        update_task_status(task, config.tasks_dir)

    cli_short = {"claude": "cc", "antigravity": "agy", "codex": "cdx"}.get(config.cli_default, config.cli_default[:3])
    brain_session_id = _brain_session_start(task.id, task.description, cli_short=cli_short)

    max_parallel = config.execution.max_parallel
    pid_path = config.tasks_dir / task.id / ".orchestrator.pid"
    heartbeat_path = config.tasks_dir / task.id / ".heartbeat"
    pid_path.write_text(str(os.getpid()))

    try:
        with ThreadPoolExecutor(max_workers=max_parallel) as executor:
            active_futures = {}
            exec_trees: dict = {}   # execution future -> worktree path (or None)
            exec_units: dict = {}   # execution future -> the Subtask dispatched

            while not shutdown_requested:
                # P4.5 — a source change was seen by the watcher thread. Exit
                # from the MAIN thread, between dispatches, so the launcher
                # respawns against fresh modules. No mark_engine_exited: the
                # absence of `.exited` is what tells the launcher to respawn.
                # R8 — never abandon in-flight subagents: while a restart is
                # pending no new work is dispatched (below), and the loop
                # exits only once the running futures have drained.
                if restart_requested and not active_futures:
                    logger.warning(
                        "[%s] restarting for fresh source (deliberation loop)",
                        task.id,
                    )
                    return
                heartbeat_path.write_text(datetime.utcnow().isoformat())
                task = load_task(task.id, config.tasks_dir)
                _leave_if_cancelled(task, config)

                # Park = engineless (deliberate mode). When the loop has set a
                # HUMAN-blocking awaiting (discussion_proceed, blocked_review,
                # decision_gate, …) and nothing is in-flight, EXIT cleanly
                # instead of looping forever on a 2s sleep. The resolution
                # endpoint (/discussion/{id}/proceed, /override-blocked-review,
                # …) calls _ensure_engine_running to respawn. A transient wait
                # (futures still running) is NOT a human park — keep going.
                if not active_futures and _is_human_park(task):
                    _park_on_human_wait(task, config)
                    raise SystemExit(0)

                if not task.graph:
                    # B10 — not a finish of its own: an abnormal end goes
                    # through the ONE crash door (the except below →
                    # _crash_door), like every other engine crash (B8).
                    raise RuntimeError("deliberate task lost its graph")

                for node in task.graph.nodes:
                    if node.type == "discussion" and node.status in ("proposed", "positions_running"):
                        new_status = advance_discussion_state(task.graph, node.id)
                        if new_status:
                            update_node(task.id, node.id, {"status": new_status}, config.tasks_dir)
                            if new_status == "awaiting_user":
                                print(f"\n[AWAITING USER] Discussion {node.id} — all positions ready")
                                print(f"  Resolve via: POST /api/tasks/{task.id}/discussion/{node.id}/proceed")
                                try:
                                    # F2 autopilot — auto-proceed in-process;
                                    # else park exactly as today.
                                    if _autopilot_proceed_discussion(task, config, node) != "proceed":
                                        position_ids = task.graph.get_predecessors(node.id)
                                        from okuro.orchestrator.gate_messages import (
                                            humanize_gate as _hg_disc,
                                        )
                                        _gm = _hg_disc(
                                            "discussion_proceed", "",
                                            {"discussion_id": node.id,
                                             "position_ids": position_ids},
                                        )
                                        set_awaiting(
                                            task, config.tasks_dir,
                                            kind="discussion_proceed",
                                            message=_gm.to_message(),
                                            endpoint=f"/api/tasks/{task.id}/discussion/{node.id}/proceed",
                                            payload={
                                                "discussion_id": node.id,
                                                "position_ids": position_ids,
                                                "round": int(getattr(node, "round", 1) or 1),
                                                "presentation": _gm.to_presentation(),
                                            },
                                        )
                                        _emit_orchestrator_state(
                                            task, state="idle", label="",
                                            tasks_dir=config.tasks_dir,
                                        )
                                except Exception as exc:
                                    logger.warning("discussion set_awaiting failed: %r", exc)

                # AUTO-DECOMPOSE EXECUTION AFTER COUNCIL.
                # When a discussion resolves the deliberation has produced an
                # execution brief — but historically the loop went straight to
                # is_graph_complete and marked the task done with zero phases.
                # Detect any resolved discussion that has no execution children
                # yet, build the brief, decompose into phases, and inject the
                # subtasks as execution nodes downstream of that discussion.
                for node in task.graph.nodes:
                    if node.type != "discussion" or node.status != "resolved":
                        continue
                    # B10 (O1) — only a council still to plan: not one already
                    # planned, waiting on the owner's answer, or closed by it.
                    if council_plan_state(task, node) != "plan":
                        continue
                    brief = build_execution_brief(task.graph, node.id)
                    if not brief:
                        continue
                    # A continuation council carries the follow-up instructions
                    # on the discussion node's `description` (set at seed time).
                    # When present AND the task already has phases, this is a
                    # LATER round on an existing plan: decompose via the
                    # continuation path (renumbers from max+1, appends) instead
                    # of decompose_task (which numbers from 1 and would collide
                    # with / replace the original phases).
                    _cont_directive = (node.description or "").strip()
                    _is_cont_council = bool(_cont_directive) and bool(task.phases)
                    full_brief = f"{task.description}\n\n{brief}"
                    print(f"\n[DECOMPOSE] discussion {node.id} resolved — generating execution plan...", flush=True)
                    # Emit a log event BEFORE the synchronous LLM call so the
                    # dashboard can render a "decomposing..." banner. Without
                    # this the user sees zero feedback between Proceed and the
                    # phases appearing (which can take several minutes).
                    append_log(task.id, {
                        "type": "decompose_started",
                        "discussion": node.id,
                    }, config.tasks_dir)
                    # Surface live status to InlineThinker — without this the
                    # user sees zero indication that an LLM call is in flight
                    # for 30s–5min after Proceed.
                    append_log(task.id, {
                        "type": "orchestrator_state",
                        "state": "generating",
                        "label": "Decomposing council into execution steps…",
                    }, config.tasks_dir)
                    try:
                        if _is_cont_council:
                            # Council outcome (authority map + user direction)
                            # feeds the continuation planner alongside the new
                            # instructions so the plan reflects the debate.
                            phases = decompose_continuation(
                                f"{_cont_directive}\n\n{brief}", task, config,
                            )
                        else:
                            phases = decompose_task(
                                full_brief, config,
                                required_roles=task.required_roles or None,
                                intelligence=task.intelligence,
                                task_id=task.id,
                            )
                    except Exception as exc:
                        phases, _plan_error = None, str(exc)
                    else:
                        _plan_error = "" if any(p.subtasks for p in (phases or [])) \
                            else "the planner returned no steps"
                    if _plan_error:
                        # B10 (B8 open point O1) — a budget and then the
                        # owner, through the plan queue's own mechanism: a
                        # follow-up council counts on its follow-ups (P12), a
                        # first council on its discussion. It used to retry
                        # on every pass — or, with nothing else open, end the
                        # task `done` with zero steps.
                        print(f"[DECOMPOSE] failed: {_plan_error}", flush=True)
                        append_log(task.id, {
                            "type": "decompose_failed",
                            "discussion": node.id,
                            "error": _plan_error,
                        }, config.tasks_dir)
                        append_log(task.id, {
                            "type": "orchestrator_state",
                            "state": "error",
                            "label": f"Decompose failed: {_plan_error[:80]}",
                        }, config.tasks_dir)
                        from okuro.orchestrator import plan_queue as _pq
                        _follow = council_follow_ups(task, node)
                        if _follow:
                            _pq.record_planning_failure(task, _follow, _plan_error,
                                                        config.tasks_dir)
                        else:
                            _pq.record_council_planning_failure(task, node.id, _plan_error,
                                                                config.tasks_dir)
                        task = load_task(task.id, config.tasks_dir)
                        break
                    # B10 (O1) — a planning question the owner answered "try
                    # again" sits before this plan: it is kept (his answer is
                    # on record) and the plan follows it, renumbered.
                    _asked = [p for p in task.phases if getattr(p, "kind", "") == "plan_change"]
                    if _asked and not _is_cont_council:
                        from okuro.orchestrator.replan import renumber_proposal
                        from okuro.orchestrator.state import _phase_to_dict, _phases_from_plan
                        phases = _phases_from_plan({"phases": renumber_proposal(
                            [_phase_to_dict(p) for p in phases],
                            max(p.id for p in _asked) + 1)}, task.id)
                    subtasks_for_dag = []
                    for phase in phases:
                        for st in phase.subtasks:
                            subtasks_for_dag.append({
                                "id": st.id,
                                "role": st.role,
                                "description": st.description,
                                "risk": st.risk,
                                "complexity": st.complexity,
                                "artifact_name": st.artifact_name,
                                "dependencies": st.dependencies,
                            })
                    create_execution_nodes(task.graph, node.id, subtasks_for_dag)
                    if _is_cont_council:
                        # Append — preserve the original plan's phases. B5:
                        # through the queue's writer, so the council's
                        # follow-up is stamped, closed and recorded like any.
                        from okuro.orchestrator import plan_queue
                        _entries = [i for i in task.interventions
                                    if i.kind == "continuation"
                                    and i.council_round == getattr(node, "round", None)]
                        _sup = apply_supersedes(task, phases, config.tasks_dir)
                        plan_queue.commit(task, _entries, phases, config.tasks_dir,
                                          kind="follow_up", by="owner",
                                          why=_cont_directive, replaced=_sup)
                    else:
                        task.phases = _asked + list(phases)
                        save_plan(task, config.tasks_dir)
                        # The owner's plan approval (Task.plan_gate) — armed
                        # on the council's plan like on any plan: nothing runs
                        # before he approves it. It never was in deliberate
                        # mode (arm_plan_gate ran after this loop returned).
                        if arm_plan_gate(task):
                            save_plan(task, config.tasks_dir)
                            update_task_status(task, config.tasks_dir)
                    print(f"[DECOMPOSE] {len(subtasks_for_dag)} execution nodes added downstream of {node.id}")

                # R4 — Phase 0 completion: when role-researcher +
                # role-designer have persisted new role drafts, exit the
                # deliberation loop so the orchestrator process ends.
                # The user re-fetches /proposed-panel, sees the now-
                # matched roles, and POSTs /panel as usual. We MUST run
                # this check before is_graph_complete, otherwise a fully
                # done Phase 0 sub-DAG would mark the task done with no
                # actual deliberation having happened.
                if _check_phase0_completion(task, config.tasks_dir):
                    task.status = "deliberating"
                    save_task_meta(task, config.tasks_dir)
                    print(
                        "\n[DELIBERATE] Phase 0 complete — role registry "
                        "updated. Awaiting fresh panel confirmation via "
                        f"GET /api/tasks/{task.id}/proposed-panel."
                    )
                    _brain_session_end(brain_session_id, task=task)
                    # B10 — an end on purpose: without `.exited` the launcher
                    # respawned --resume, which re-ran this check in a loop.
                    _mark_intended_end(task.id, config, "phase0_complete")
                    break

                # B10 — THE pass head, the phase loop's own: a dropped failed
                # check parks again, the plan-change queue (B5, deliberate
                # mode too), a failed part asks the owner, completion through
                # the one finish door (deliberation.run_complete = the council
                # is over AND state.is_task_complete), then the question that
                # may be put to the owner now.
                _action, task = _pass_head(task, config, active_futures,
                                           brain_session_id, complete=run_complete)
                if _action == "park":
                    _park_on_human_wait(task, config)
                    raise SystemExit(0)
                if _action == "reload":
                    continue
                if _action == "finalized":
                    # Clear the busy pill — terminal.
                    _emit_orchestrator_state(
                        task, state="complete", label="", tasks_dir=config.tasks_dir,
                    )
                    _brain_session_end(brain_session_id, task=task)
                    break

                # Gate 2 §C5 + B10 (X06) — the graph-side guard reads the
                # plan-side ready decision (deliberation.is_dispatchable).
                ready = get_ready_nodes(
                    task.graph, task,
                    max_retries=getattr(getattr(config, "execution", None), "max_retries", DEFAULT_MAX_RETRIES),
                )
                running_ids = {n.id for n in active_futures.values()}
                ready = [n for n in ready if n.id not in running_ids]
                if restart_requested and active_futures:
                    ready = []   # drain in-flight work before restarting

                if not ready and not active_futures:
                    # The council's own waits (not plan work): a council node
                    # still in its lifecycle, or a council plan to retry on
                    # the next pass (its budget is not used up yet).
                    if council_in_progress(task):
                        _emit_orchestrator_state(
                            task, state="idle", label="", tasks_dir=config.tasks_dir,
                        )
                        time.sleep(2)
                        continue
                    # B10 — THE no-ready branch, the phase loop's own (job
                    # steps settle or park, backoffs wait, a recurring run
                    # ends, a parked or genuinely stuck run says so).
                    _action, task = _no_ready_work(task, config, active_futures,
                                                   brain_session_id, complete=run_complete)
                    if _action == "park":
                        _park_on_human_wait(task, config)
                        raise SystemExit(0)
                    if _action == "reload":
                        continue
                    break

                slots = max_parallel - len(active_futures)
                for node in ready[:slots]:
                    if node.type == "position":
                        print(f"\n[POSITION] {node.id} | {node.role} | dispatching position...")
                        update_node(task.id, node.id, {
                            "status": "running", "started_at": datetime.utcnow().isoformat(),
                        }, config.tasks_dir)
                        append_log(task.id, {
                            "type": "orchestrator_state",
                            "state": "running",
                            "label": f"Position · {node.role} ({node.id})",
                        }, config.tasks_dir)
                        future = executor.submit(dispatch_position, node, task, config, session_id=brain_session_id)
                        active_futures[future] = node

                    elif node.type == "discussion":
                        update_node(task.id, node.id, {"status": "awaiting_user"}, config.tasks_dir)
                        print(f"\n[AWAITING USER] Discussion {node.id}")
                        try:
                            # F2 autopilot — auto-proceed in-process; else park.
                            if _autopilot_proceed_discussion(task, config, node) != "proceed":
                                position_ids = task.graph.get_predecessors(node.id)
                                from okuro.orchestrator.gate_messages import (
                                    humanize_gate as _hg_disc,
                                )
                                _gm = _hg_disc(
                                    "discussion_proceed", "",
                                    {"discussion_id": node.id,
                                     "position_ids": position_ids},
                                )
                                set_awaiting(
                                    task, config.tasks_dir,
                                    kind="discussion_proceed",
                                    message=_gm.to_message(),
                                    endpoint=f"/api/tasks/{task.id}/discussion/{node.id}/proceed",
                                    payload={
                                        "discussion_id": node.id,
                                        "position_ids": position_ids,
                                        "round": int(getattr(node, "round", 1) or 1),
                                        "presentation": _gm.to_presentation(),
                                    },
                                )
                                # Pulse view tracks the last orchestrator_state event;
                                # without an explicit idle the OkuroThinker pill stays
                                # stuck on the last "Position · …" label forever.
                                _emit_orchestrator_state(
                                    task, state="idle", label="",
                                    tasks_dir=config.tasks_dir,
                                )
                        except Exception as exc:
                            logger.warning("discussion(auto) set_awaiting failed: %r", exc)

                    elif node.type == "execution":
                        # First execution dispatch in deliberate mode flips
                        # task.status: positions phase is over, the user has
                        # proceeded, decomposer ran, real work is starting.
                        # Without this the badge stays DELIBERATING forever.
                        if task.status in ("deliberating", "waiting_user"):
                            task.status = "active"
                            save_task_meta(task, config.tasks_dir)
                        brief = build_execution_brief(task.graph, node.authority_from) if node.authority_from else ""
                        # R15 (system map rows E6, A9, W5) — an execution node
                        # dispatches the PLAN's subtask through the same gate
                        # and tree policy as the auto loop. It used to rebuild a
                        # Subtask from the node with only id/role/description/
                        # risk/complexity, dropping dependencies (no
                        # handovers), acceptance criteria, outputs,
                        # target_paths, the retry worklist and the no-artifact
                        # corrective — and it skipped the approval gate and
                        # the worktree.
                        plan_st = _plan_subtask(task, node.id)
                        if plan_st is not None:
                            subtask = copy.copy(plan_st)
                        else:
                            subtask = Subtask(
                                id=node.id, role=node.role, description=node.description,
                                risk=node.risk, complexity=node.complexity,
                                artifact_name=node.artifact_name,
                                retries=int(getattr(node, "retries", 0) or 0),
                            )
                        if brief:
                            subtask.description = f"{subtask.description}\n\n{brief}"
                        _go, task = _approval_gate(subtask, task, config, args)
                        if not _go:
                            continue
                        if plan_st is not None and getattr(plan_st, "job", None):
                            # B10 (X06) — a job step runs as a job, through the
                            # phase loop's door (the shared no-ready branch
                            # settles or parks it). The planner rider teaches
                            # every tier `role: job`, so a council's plan may
                            # hold one; it used to fail with "job steps run in
                            # auto-execute mode only".
                            _start_job_step(task, plan_st, config)
                            continue
                        if _shared_tree_in_use(task, max_parallel, exec_trees, exec_trees):
                            continue
                        wt_path = _setup_subtask_worktree(task, subtask, max_parallel)
                        if wt_path is None and exec_trees and _uses_worktrees(task, max_parallel):
                            append_log(task.id, {
                                "type": "dispatch_serialized_no_worktree",
                                "subtask": subtask.id,
                            }, config.tasks_dir)
                            continue
                        subtask.status = "running"
                        print(f"\n[EXECUTE] {node.id} | {node.role} | {node.description[:60]}")
                        # Surface dispatch on InlineThinker — orchestrator_loop
                        # emits the same event at its dispatch site.
                        _desc_preview = (node.description or "")[:48]
                        if node.description and len(node.description) > 48:
                            _desc_preview += "…"
                        append_log(task.id, {
                            "type": "orchestrator_state",
                            "state": "running",
                            "label": f"Running {node.id} · {node.role} — {_desc_preview}",
                        }, config.tasks_dir)
                        _started = utc_now_naive().isoformat()
                        if plan_st is not None:
                            update_subtask(task.id, subtask.id, {
                                "status": "running", "started_at": _started,
                            }, config.tasks_dir)
                        update_node(task.id, node.id, {
                            "status": "running", "started_at": _started,
                        }, config.tasks_dir)
                        future = executor.submit(
                            dispatch_subtask_streaming, subtask, task, config,
                            session_id=brain_session_id,
                            effective_project_path=wt_path,
                        )
                        active_futures[future] = node
                        exec_trees[future] = wt_path
                        exec_units[future] = subtask

                if active_futures:
                    done_futures = set()
                    try:
                        for future in as_completed(active_futures, timeout=2):
                            done_futures.add(future)
                            node = active_futures[future]
                            try:
                                result = future.result()
                            except Exception as e:
                                result = {"success": False, "output": "", "duration": 0, "cli": "", "model": "", "error": str(e)}

                            _unit = exec_units.pop(future, None)
                            _cleanup_subtask_worktree(exec_trees.pop(future, None))
                            result = _position_return_gate(task, node, result, config)
                            if result["success"] and node.type == "execution" and _unit is not None:
                                # R15 (row E5) — the same completion contract as
                                # the auto loop: Stream B artifact, Stream A
                                # handover and outcome=success, or the failure
                                # path. It used to mark the node done on the
                                # dispatcher's word alone.
                                if _finalize_subtask(task, _unit, result, config):
                                    update_node(task.id, node.id, {
                                        "status": "done",
                                        "completed_at": utc_now_naive().isoformat(),
                                        "duration": result["duration"],
                                        "cli_used": result["cli"],
                                        "model_used": result["model"],
                                        "output_summary": result["output"][:500],
                                        "error": "",
                                    }, config.tasks_dir)
                                    print(f"[DONE] {node.id} (execution) completed in {result['duration']:.1f}s")
                                    try:
                                        _maybe_compress(task, node, config)
                                    except Exception as exc:
                                        logger.warning("[compressor] post-resolution hook raised %r for %s",
                                                       exc, node.id)
                                else:
                                    print(f"[GHOST] {node.id} returned success but failed finalize — routed to retry/escalation")
                                    _mirror_plan_state_to_node(task, node, result, config)
                            elif result["success"]:
                                if node.type == "position":
                                    _position_closeout_check(task, node, result, config)
                                artifact_path = f"artifacts/{node.id}-{node.role}-position.md" if node.type == "position" else ""
                                update_node(task.id, node.id, {
                                    "status": "done",
                                    "completed_at": datetime.utcnow().isoformat(),
                                    "duration": result["duration"],
                                    "cli_used": result["cli"],
                                    "model_used": result["model"],
                                    "output_summary": result["output"][:500],
                                    "artifact": artifact_path,
                                    "error": "",
                                }, config.tasks_dir)
                                # P0-6 — only persist legacy disk artifact when the
                                # brain registry doesn't already have it. Subagents
                                # that called artifact_write() under the Stream B
                                # directive already produced the canonical row;
                                # writing the same content to artifacts/ as a
                                # `.md` file creates a duplicate, double-indexes
                                # cortex, and clutters the UI. Mirrors the same
                                # check _finalize_subtask runs for execution
                                # subtasks. Defensive disk-fallback only on
                                # missing brain row.
                                if not _has_brain_artifact(task.id, node.id):
                                    save_artifact(
                                        task.id, node.id, result["output"],
                                        config.tasks_dir,
                                        artifact_name=(
                                            f"{node.role}-position"
                                            if node.type == "position"
                                            else node.artifact_name
                                        ),
                                    )
                                print(f"[DONE] {node.id} ({node.type}) completed in {result['duration']:.1f}s")
                                # P1-1 — compressor between serial steps in
                                # deliberate mode. _maybe_compress gates on
                                # phase.serialize or task.gates_enabled and
                                # short-circuits when no new events have
                                # accumulated, so calling it on every node
                                # resolution is cheap. Auto-execute has its
                                # own pre-dispatch hook which covers the
                                # equivalent boundary; deliberate had no
                                # call site at all, hence 0 compression
                                # events on every deliberate run.
                                if node.type == "execution":
                                    try:
                                        _maybe_compress(task, node, config)
                                    except Exception as exc:
                                        logger.warning(
                                            "[compressor] post-resolution hook "
                                            "raised %r for %s — continuing without trace",
                                            exc, node.id,
                                        )
                            else:
                                # Execution nodes route through the same
                                # handle_failure logic as orchestrator_loop —
                                # retries up to max_retries on transient
                                # errors (timeout, rate-limit, signal kill),
                                # cascade-skip on permanent failure. Pre-fix
                                # this branch only retried signal kills and
                                # never cascade-skipped, so a timeout in
                                # phase 3 left the whole task blocked with
                                # the rest of the DAG orphaned.
                                if node.type == "execution":
                                    plan_subtask = None
                                    for ph in task.phases:
                                        for st in ph.subtasks:
                                            if st.id == node.id:
                                                plan_subtask = st
                                                break
                                        if plan_subtask:
                                            break
                                    if plan_subtask is None:
                                        # Defensive fallback — synthesize a
                                        # Subtask shim so handle_failure can
                                        # still retry/skip. Without this a
                                        # node-without-plan-row blocks the
                                        # task forever.
                                        plan_subtask = Subtask(
                                            id=node.id, role=node.role,
                                            description=node.description,
                                            risk=node.risk, complexity=node.complexity,
                                            status="failed",
                                            artifact_name=node.artifact_name,
                                            retries=getattr(node, "retries", 0) or 0,
                                        )
                                    handle_failure(plan_subtask, task, result, config)
                                    _mirror_plan_state_to_node(task, node, result, config)
                                else:
                                    # Position / discussion failures keep
                                    # legacy semantics — no retry/cascade
                                    # primitives are wired through the
                                    # council subgraph.
                                    update_node(task.id, node.id, {
                                        "status": "failed",
                                        "error": result.get("error", "unknown"),
                                        "output_summary": result.get("output", "")[:500],
                                    }, config.tasks_dir)
                                    print(f"[FAILED] {node.id} ({node.type}): {result.get('error', 'unknown')}")
                    except TimeoutError:
                        pass
                    for future in done_futures:
                        del active_futures[future]
                else:
                    # Surface idle so the global activity pill hides between
                    # subtasks even in deliberate mode (auto-execute had this
                    # at orchestrator_loop ~line 2089). Without it the
                    # InlineThinker stays stuck on its last "Running …" label.
                    append_log(task.id, {
                        "type": "orchestrator_state",
                        "state": "idle",
                        "label": "",
                    }, config.tasks_dir)
                    time.sleep(1)

                # M3 review gate + phase close — B10: THE bottom-of-pass
                # advance of both loops (_advance_finished_phases). On FAIL the
                # gate resets implicated subtasks AND their DAG nodes to
                # pending, so this loop re-picks them on the next pass. The
                # verdict event is persisted regardless of PASS / CONDITIONAL /
                # FAIL so M2 always has one row per phase per task.
                task = _advance_finished_phases(task, config)

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print(f"\n[FATAL] Deliberation loop crashed: {e}\n{tb}")
        # B8 (I02) — a crash is resumable, through the one door (it wrote
        # `failed` here, which nothing ever resumed).
        _crash_door(task.id, config, e, tb)
        raise
    finally:
        try:
            pid_path.unlink(missing_ok=True)
            heartbeat_path.unlink(missing_ok=True)
        except OSError:
            pass


_RISK_RANK = {"LOW": 1, "MED": 2, "HIGH": 3}
_AUTO_APPROVE_THRESHOLDS = {"none": 0, "medium": 2, "high": 3}


def _risk_auto_threshold(auto_approve_risk: str, subtask_risk: str) -> bool:
    """Return True when ``subtask_risk`` falls at or below the configured ceiling.

    auto_approve_risk levels (audit #23):
      - "none"   → never auto-approve via this mechanism (legacy behavior).
      - "medium" → auto-approve LOW + MED. HIGH still gates on user.
      - "high"   → auto-approve LOW + MED + HIGH (full unattended mode).
    """
    ceiling = _AUTO_APPROVE_THRESHOLDS.get((auto_approve_risk or "none").lower(), 0)
    rank = _RISK_RANK.get((subtask_risk or "").upper(), 0)
    return ceiling > 0 and rank <= ceiling


def _engine_version() -> str:
    """Best-effort engine commit SHA — falls back to 'unknown' if git is unavailable.

    Surfaced via engine_version log event so the Process view can show
    which code revision actually ran the task. Spawn-time-pinned engine
    subprocesses keep their original code for the entire task lifetime,
    even when the orchestrator-api restarts onto a newer commit — without
    this banner, mismatched-engine bugs look identical to working-engine
    bugs in the dashboard.
    """
    try:
        from okuro.system.serving import code_sha

        return code_sha(short=True) or "unknown"
    except Exception:
        return "unknown"


def _mark_intended_end(task_id: str, config: Config, reason: str) -> None:
    """B8 (I03) — an engine that ends ON PURPOSE before the work loop (a dry
    run, a run that cannot start) writes ``.exited``: a respawn runs
    ``--resume`` now, and would have turned a dry run into a real one."""
    try:
        from okuro.orchestrator.state import mark_engine_exited

        mark_engine_exited(task_id, config.tasks_dir, reason=reason)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] .exited not written: %r", task_id, exc)


def _crash_door(task_id: str, config: Config, exc: BaseException, tb: str) -> None:
    """B8 (I02) — an exception escaped a work loop: the run is halted through
    the ONE crash door (``lifecycle.halt_dead_engine``) as ``engine_crash`` —
    the daemon restarts it (budget per progress point), exactly as after a
    SIGTERM. The ``orchestrator_crashed`` row carries the error."""
    try:
        from okuro.orchestrator import lifecycle

        lifecycle.halt_dead_engine(task_id, config.tasks_dir, source="engine_loop",
                                   error=str(exc)[:500], log_type="orchestrator_crashed",
                                   detail={"error": str(exc)[:500], "traceback": tb[:2000]})
    except Exception as door_exc:  # noqa: BLE001 — the atexit hook is the backstop
        logger.warning("[%s] crash door failed: %r", task_id, door_exc)


def orchestrator_loop(task: Task, config: Config, args):
    """The core orchestration loop."""
    global shutdown_requested

    _bind_bridge_usage(task.id, config.tasks_dir)

    # Persist `--yes` onto the task the FIRST time an engine observes it.
    # `--yes` was the only launch flag with no home on the Task dataclass, so
    # it lived in argv and died there: every park respawns via
    # `_resume_engine_if_idle` (api/main.py) with a BARE `--resume <id>`, and
    # the MED/HIGH risk gate below reads the flag. A task launched unattended
    # therefore began prompting for approval after its first park — a user
    # interaction produced by nothing the user did. Persisting here rather
    # than at the create call sites covers EVERY spawner in one place (create,
    # --continue, and the recurring scheduler's `--resume … --yes`).
    if getattr(args, "yes", False) and not task.auto_approve_yes:
        task.auto_approve_yes = True
        try:
            from okuro.orchestrator.state import save_task_meta as _save_task_meta

            _save_task_meta(task, config.tasks_dir)
        except Exception as exc:  # noqa: BLE001 — never fail a run over telemetry
            logger.warning("[%s] persisting --yes failed: %r", task.id, exc)

    # C4 — clear any sentinel left over from a crashed predecessor before
    # the work loop runs. Must happen before any read of state_reader so
    # snapshot consumers don't observe a stale "Reviewing" badge.
    try:
        # P4.3 — reap BEFORE revive. Reconcile resets orphaned subtasks to
        # pending so this engine can dispatch them; doing that while a
        # predecessor's subagent is still writing is how one subtask ends up
        # with two live sessions.
        reap_predecessor_sessions(task.id, config.tasks_dir)
        reconcile_on_startup(task.id, config.tasks_dir)
    except Exception as exc:
        logger.warning("[%s] reconcile_on_startup raised: %r", task.id, exc)

    # PR C — engine-lease takeover protocol. Three cases:
    #
    #   1. No prior lease → cold start, no resume signal.
    #   2. Prior lease present but TTL expired AND its PID is dead →
    #      warm start. Emit ``engine_resumed`` so the FE shows a
    #      "engine resumed — recovering" banner; also scan for orphaned
    #      subagent sessions left over from the dead engine and reap
    #      them via the kill-flag mechanism the dispatcher polls.
    #   3. Lease alive → another engine owns this task. We MUST exit
    #      rather than race over plan.yaml writes. (Stage B G9: the
    #      prior single-shot probe missed this case under restart-cascade.)
    try:
        _enforce_engine_lease(task, config.tasks_dir)
    except SystemExit:
        raise
    except Exception as exc:
        logger.warning("[%s] engine lease check raised: %r", task.id, exc)

    # PR A — spin up the orchestrator_state heartbeat so long bridge_invoke
    # calls (reviewer + decomposer) keep the FE OkuroThinker pill alive.
    try:
        start_orchestrator_heartbeat(task.id, config.tasks_dir)
    except Exception as exc:
        logger.warning("[%s] heartbeat start raised: %r", task.id, exc)

    try:
        append_log(task.id, {
            "type": "engine_version",
            "sha": _engine_version(),
            "mode": task.mode or "auto-execute",
        }, config.tasks_dir)
    except Exception:
        pass

    if task.mode == "deliberate":
        deliberation_loop(task, config, args)
        return

    # Liveness — write the PID file + an initial heartbeat BEFORE the
    # (blocking, multi-minute) agentic decompose runs. Without this, the
    # auto-execute path had no .orchestrator.pid / .heartbeat during
    # decompose (they were only written once the work loop began, below),
    # so any status GET after the 15s spawn grace force-halted a live
    # decompose. Mirrors deliberation_loop, which already writes both before
    # its decompose. Belt-and-suspenders with the .engine.lease check in
    # api.main._is_orchestrator_running. The work loop re-touches both.
    try:
        (config.tasks_dir / task.id / ".orchestrator.pid").write_text(str(os.getpid()))
        (config.tasks_dir / task.id / ".heartbeat").write_text(datetime.utcnow().isoformat())
    except Exception as exc:
        logger.warning("[%s] early pid/heartbeat write raised: %r", task.id, exc)

    # Wave-5 G20 — read-only state↔brain reconciler at startup. Logs any
    # disk-YAML vs DB discrepancies for this task before resuming work.
    # Never auto-repairs (operator inspection only). Wrapped so a
    # reconciler bug cannot block the orchestrator loop from running.
    try:
        from okuro.orchestrator.reconciler import reconcile_task
        for d in reconcile_task(task.id, config.tasks_dir):
            logger.warning(
                "[RECONCILER] %s/%s status=%s — %s",
                d.task_id, d.subtask_id, d.status, d.note,
            )
            try:
                append_log(task.id, {
                    "type": "reconciler_discrepancy",
                    "subtask": d.subtask_id,
                    "status": d.status,
                    "has_artifact": d.has_artifact,
                    "has_handover": d.has_handover,
                    "note": d.note,
                }, config.tasks_dir)
            except Exception:
                pass
    except Exception as exc:
        logger.warning("[RECONCILER] startup pass raised %r — skipped", exc)

    if not task.phases:
        task.status = "planning"
        update_task_status(task, config.tasks_dir)
        append_log(task.id, {
            "type": "orchestrator_state",
            "state": "planning",
            "label": "Decomposing task…",
        }, config.tasks_dir)

        try:
            # A task may name a MANUALLY ARRANGED workflow, in which case its
            # drawn graph compiles to the plan and no LLM is involved. Returns
            # None when there is no workflow, which is the normal path.
            from okuro.orchestrator.workflow_run import describe_workflow, phases_for_task

            phases = phases_for_task(task, tasks_dir=config.tasks_dir)
            if phases is None:
                print("\n[DECOMPOSING] Sending task to LLM for decomposition...")
                phases = decompose_task(task.description, config, required_roles=task.required_roles or None, intelligence=task.intelligence, task_id=task.id)
            else:
                print(f"\n[WORKFLOW] Compiled plan from {describe_workflow(task)} — no LLM decomposition.")
            task.phases = phases
            save_plan(task, config.tasks_dir)
            # Decomposition done — clear the "Decomposing task…" banner.
            # Subtask execution events will re-light the widget with their
            # own labels below.
            append_log(task.id, {
                "type": "orchestrator_state",
                "state": "idle",
                "label": "",
            }, config.tasks_dir)
            if not task.title:
                import threading

                def _generate_title_async(task_id, description, tasks_dir, cfg):
                    try:
                        from okuro.orchestrator.decomposer import call_llm_api
                        title = call_llm_api(
                            "Generate a short title (3-5 words, no quotes) for this task:\n\n" + description[:500],
                            cfg,
                        ).strip().strip("\"'")
                        if title and len(title) < 60:
                            t = load_task(task_id, tasks_dir)
                            t.title = title
                            update_task_status(t, tasks_dir)
                            print(f"[TITLE] {title}")
                    except Exception as e:
                        logger.warning(f"Title generation failed: {e}")

                threading.Thread(
                    target=_generate_title_async,
                    args=(task.id, task.description, config.tasks_dir, config),
                    daemon=True, name="title-gen",
                ).start()
        except Exception as e:
            print(f"\n[ERROR] Decomposition failed: {e}")
            append_log(task.id, {
                "type": "orchestrator_state",
                "state": "error",
                "label": f"Decomposition failed: {str(e)[:60]}",
            }, config.tasks_dir)
            task.status = "failed"
            update_task_status(task, config.tasks_dir)
            _mark_intended_end(task.id, config, "decompose_failed")
            return

        print()
        print_plan(task)

        if not args.yes and sys.stdin.isatty():
            print()
            response = input("Proceed with this plan? [Y/n/edit]: ").strip().lower()
            if response in ("n", "no"):
                # B10 (B8 open point O7) — a rejected plan is a STOP (B4, D6 =
                # A), through the one stop door: `stopped`, `.exited` so no
                # launcher respawns it. It wrote `halted`, which a --resume
                # respawn would have run.
                from okuro.orchestrator import lifecycle

                print("\n[STOPPED] Plan rejected by user.")
                lifecycle.stop_task(task.id, config.tasks_dir,
                                    note="the plan was rejected at the terminal")
                return
            if response == "edit":
                print(f"\n[INFO] Edit: {config.tasks_dir / task.id / 'plan.yaml'}")
                print(f"Then resume with: okuro orchestrator --resume {task.id}")
                task.status = "halted"
                update_task_status(task, config.tasks_dir)
                # B10 — a pause on purpose: a launcher respawn must not run
                # the plan the owner is about to edit.
                _mark_intended_end(task.id, config, "plan_edit")
                return
        elif task.plan_gate:
            print("\n[PLAN GATE] The owner approves this plan before anything runs")
        elif not args.yes:
            print("\n[HEADLESS] No TTY detected — auto-approving plan")

        if not task.plan_gate:
            print("\n[APPROVED] Starting execution...")
        task.status = "active"
        update_task_status(task, config.tasks_dir)

    # The owner's plan approval (Task.plan_gate) — armed after a fresh
    # decomposition AND on every resume, so an engine that died between
    # saving the plan and arming the gate cannot run the plan unapproved.
    # The gate pause in the loop below then parks the run until he answers.
    if arm_plan_gate(task):
        save_plan(task, config.tasks_dir)
        update_task_status(task, config.tasks_dir)

    cli_short = {"claude": "cc", "antigravity": "agy", "codex": "cdx"}.get(config.cli_default, config.cli_default[:3])
    brain_session_id = _brain_session_start(task.id, task.description, cli_short=cli_short)

    sentinel = Sentinel(config)
    config.tasks_dir.mkdir(parents=True, exist_ok=True)

    warnings = validate_task(task)
    if warnings:
        logger.warning(f"Task {task.id} has {len(warnings)} validation warning(s)")
        for w in warnings:
            logger.warning(f"  [{task.id}] {w}")

    if not task.phases:
        print("\n[ERROR] Task has no phases. Cannot execute.")
        task.status = "failed"
        update_task_status(task, config.tasks_dir)
        _mark_intended_end(task.id, config, "no_phases")
        return

    total_subtasks = sum(len(p.subtasks) for p in task.phases)
    if total_subtasks == 0:
        print("\n[ERROR] Task has phases but no subtasks. Cannot execute.")
        task.status = "failed"
        update_task_status(task, config.tasks_dir)
        _mark_intended_end(task.id, config, "no_subtasks")
        return

    start_time = datetime.now()
    max_parallel = config.execution.max_parallel

    pid_path = config.tasks_dir / task.id / ".orchestrator.pid"
    pid_path.write_text(str(os.getpid()))
    heartbeat_path = config.tasks_dir / task.id / ".heartbeat"

    # Wave-5b G18 — when running in parallel, prune any leftover worktree
    # bookkeeping from a prior crashed run before the loop starts. Quick,
    # safe, no-op on non-git project_paths.
    if max_parallel > 1 and getattr(task, "project_path", ""):
        try:
            from okuro.orchestrator.worktree import (
                cleanup_stale_worktrees,
                cleanup_stale_branches,
            )
            pruned = cleanup_stale_worktrees(task.project_path)
            if pruned:
                logger.info("[worktree] pruned %d stale entries before run", pruned)
            # Umbrella audit fix #12 — also delete orphan okuro/* branches
            # whose worktrees no longer exist. Without this, branches
            # accumulate across orchestrator runs indefinitely.
            deleted = cleanup_stale_branches(task.project_path)
            if deleted:
                logger.info("[worktree] deleted %d stale okuro/* branches", deleted)
        except Exception as exc:
            logger.warning("[worktree] startup prune raised %r — continuing", exc)

    try:
        with ThreadPoolExecutor(max_workers=max_parallel) as executor:
            active_futures = {}
            # Wave-5b G18 — track per-future worktree paths so cleanup runs
            # exactly when the future completes, not at task end.
            worktree_paths: dict = {}

            while not shutdown_requested:
                # P4.5 — see the deliberation loop's twin above.
                if restart_requested and not active_futures:
                    logger.warning(
                        "[%s] restarting for fresh source (orchestrator loop)",
                        task.id,
                    )
                    return
                heartbeat_path.write_text(datetime.utcnow().isoformat())
                task = load_task(task.id, config.tasks_dir)
                _leave_if_cancelled(task, config)

                # Park = engineless (auto-execute mode). If the task is parked
                # on a HUMAN gate (decision_gate, blocked_review, waiting_user,
                # subtask_approval) and nothing is in-flight, EXIT cleanly —
                # never poll a human for hours. The resolution endpoint
                # (/gates/{id}/resolve, /override-blocked-review, /approve, …)
                # respawns a fresh --resume engine. A transient wait with
                # futures still running is NOT a human park — keep going.
                if not active_futures and _is_human_park(task):
                    _park_on_human_wait(task, config)
                    raise SystemExit(0)

                # B10 — THE pass head (shared with the deliberate loop).
                _action, task = _pass_head(task, config, active_futures,
                                           brain_session_id, complete=is_task_complete)
                if _action == "park":
                    _park_on_human_wait(task, config)
                    raise SystemExit(0)
                if _action == "reload":
                    continue
                if _action == "finalized":
                    break

                # Gate 2 §C5 — auto-execute work loop also consumes the
                # composite halt set. max_retries threads through so the
                # cap is checked pre-dispatch (V2 root) instead of post-
                # dispatch in handle_failure.
                ready = get_ready_subtasks(
                    task,
                    max_retries=getattr(getattr(config, "execution", None), "max_retries", DEFAULT_MAX_RETRIES),
                )
                running_ids = {st.id for st in active_futures.values()}
                ready = [st for st in ready if st.id not in running_ids]
                if restart_requested and active_futures:
                    ready = []   # drain in-flight work before restarting

                if not ready and not active_futures:
                    # B10 — THE no-ready branch (shared with the deliberate loop).
                    _action, task = _no_ready_work(task, config, active_futures,
                                                   brain_session_id, complete=is_task_complete)
                    if _action == "park":
                        _park_on_human_wait(task, config)
                        raise SystemExit(0)
                    if _action == "reload":
                        continue
                    break

                slots_available = max_parallel - len(active_futures)
                for subtask in ready[:slots_available]:
                    _go, task = _approval_gate(subtask, task, config, args)
                    if not _go:
                        continue

                    create_checkpoint(
                        task.id, config.tasks_dir,
                        checkpoint_type=CheckpointType.DISPATCH,
                        reason=f"Before dispatch {subtask.id}",
                        subtask_id=subtask.id,
                    )

                    # O5 — a job step runs no agent: start its durable unit,
                    # mark it waiting_job, and move on. Approval gate above
                    # still applies; no worktree, no future, no wall clock.
                    if getattr(subtask, "job", None):
                        _start_job_step(task, subtask, config)
                        continue

                    # R14 / ORCH-PARALLEL-TREE — a subtask running in the
                    # SHARED project tree (its worktree could not be made) is
                    # exclusive: nothing else starts until it finishes.
                    if _shared_tree_in_use(task, max_parallel, active_futures,
                                           worktree_paths):
                        continue

                    print(f"\n[DISPATCH] {subtask.id} | {subtask.role} | {subtask.description}")
                    update_subtask(task.id, subtask.id, {
                        "status": "running",
                        "started_at": datetime.utcnow().isoformat(),
                    }, config.tasks_dir)

                    # Surface this subtask on the InlineThinker. Truncated
                    # description keeps the badge readable even for long
                    # subtask labels.
                    _desc_preview = (subtask.description or "")[:48]
                    if subtask.description and len(subtask.description) > 48:
                        _desc_preview += "…"
                    append_log(task.id, {
                        "type": "orchestrator_state",
                        "state": "running",
                        "label": f"Running {subtask.id} · {subtask.role} — {_desc_preview}",
                    }, config.tasks_dir)

                    # M2 — compressor pre-dispatch hook. Distills the
                    # task event log into a decision-trace artifact + a
                    # 'compression' event so the next subtask's brief
                    # inherits cross-subtask context without reading raw
                    # history. Gated on (a) gates_enabled or serialized
                    # phase (decision-laden tasks where drift cost is
                    # high) and (b) presence of new events since last
                    # compression (skip-cheap when log is empty).
                    try:
                        _maybe_compress(task, subtask, config)
                    except Exception as exc:
                        logger.warning(
                            "[compressor] pre-dispatch hook raised %r for %s — "
                            "continuing without trace", exc, subtask.id,
                        )

                    # Wave-5b G18 — create per-subagent git worktree when
                    # parallel + git repo. setup_worktree returns None on
                    # any failure (no git, dirty tree, branch race) and we
                    # fall through to shared-tree dispatch (pre-G18 behavior).
                    wt_path = _setup_subtask_worktree(task, subtask, max_parallel)
                    # R14 — no isolated tree: this subtask may only share the
                    # project tree ALONE. With others in flight it waits.
                    if wt_path is None and active_futures and _uses_worktrees(
                            task, max_parallel):
                        update_subtask(task.id, subtask.id, {
                            "status": "pending", "started_at": "",
                        }, config.tasks_dir)
                        append_log(task.id, {
                            "type": "dispatch_serialized_no_worktree",
                            "subtask": subtask.id,
                        }, config.tasks_dir)
                        continue

                    future = executor.submit(
                        dispatch_subtask_streaming, subtask, task, config,
                        session_id=brain_session_id,
                        effective_project_path=wt_path,
                    )
                    active_futures[future] = subtask
                    worktree_paths[future] = wt_path

                if active_futures:
                    done_futures = set()
                    try:
                        for future in as_completed(active_futures, timeout=2):
                            done_futures.add(future)
                            subtask = active_futures[future]
                            try:
                                result = future.result()
                            except Exception as e:
                                result = {"success": False, "output": "", "duration": 0, "cli": "", "model": "", "error": str(e)}

                            if result["success"]:
                                # _finalize_subtask disk-verifies the artifact
                                # before marking done. Returns False when the
                                # subagent ghost-completed (return code 0 but
                                # missing/empty artifact) — handle_failure was
                                # invoked internally so we just bookkeep.
                                if _finalize_subtask(task, subtask, result, config):
                                    print(f"[DONE] {subtask.id} completed in {result['duration']:.1f}s")
                                    sentinel.record_success()
                                    _log_to_brain(task, subtask, result)
                                else:
                                    print(f"[GHOST] {subtask.id} returned 0 but produced no artifact — routed to retry/escalation")
                                    sentinel.record_failure()
                            else:
                                handle_failure(subtask, task, result, config)
                                sentinel.record_failure()
                    except TimeoutError:
                        pass

                    for future in done_futures:
                        # Wave-5b G18 — cleanup the worktree (if any) the
                        # moment its subagent's future completes. Done
                        # before del-ing from active_futures so we keep
                        # the path in worktree_paths until cleanup runs.
                        wt_path = worktree_paths.pop(future, None)
                        if wt_path is not None:
                            try:
                                from okuro.orchestrator.worktree import cleanup_worktree
                                cleanup_worktree(wt_path)
                            except Exception as exc:
                                logger.warning(
                                    "[worktree] cleanup raised %r for %s",
                                    exc, wt_path,
                                )
                        del active_futures[future]

                    # When the in-flight set drains, surface idle so the
                    # widget hides between subtasks even if the next
                    # dispatch hasn't fired yet.
                    if not active_futures:
                        append_log(task.id, {
                            "type": "orchestrator_state",
                            "state": "idle",
                            "label": "",
                        }, config.tasks_dir)
                else:
                    time.sleep(1)

                if sentinel.should_check():
                    task = load_task(task.id, config.tasks_dir)
                    task_dir = config.tasks_dir / task.id
                    suggestions = sentinel.check(task, task_dir)
                    for suggestion in suggestions:
                        print(f"\n[SENTINEL] {suggestion}")
                    # Operational telemetry → the task's own activity log, NOT
                    # `thoughts`. See Sentinel.log_observations for the measured
                    # damage this used to do to the user's inbox.
                    sentinel.log_observations(task_dir, suggestions)

                # B10 — THE bottom-of-pass phase advance (shared with the
                # deliberate loop).
                task = _advance_finished_phases(task, config)

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print(f"\n[FATAL] Orchestrator crashed: {e}\n{tb}")
        # B8 (I02) — a crash is resumable, through the one door (it wrote
        # `failed` here, which nothing ever resumed).
        _crash_door(task.id, config, e, tb)
        try:
            latest_cp = get_latest_checkpoint(task.id, config.tasks_dir)
            if latest_cp:
                print(f"\n[RECOVERY] Latest checkpoint: {latest_cp.id} ({latest_cp.reason})")
                print(f"  Restore via API: POST /api/tasks/{task.id}/restore/{latest_cp.id}")
        except Exception:
            pass
        raise
    finally:
        try:
            pid_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            heartbeat_path.unlink(missing_ok=True)
        except OSError:
            pass

    end_time = datetime.now()
    duration = (end_time - start_time).total_seconds()

    _brain_session_end(brain_session_id, task=task)

    if task.status == "done":
        _harvest_learnings(task, config)

    if shutdown_requested:
        print(f"\n[SHUTDOWN] Task state saved to: {config.tasks_dir / task.id}")
        print(f"To resume: okuro orchestrator --resume {task.id}")
    else:
        print_summary(task, duration, config)
        # Note: _generate_continuation_suggestions already ran in
        # _finalize_task on the normal exit path; this call is a
        # safety net for exotic completion paths (deliberation mode,
        # retry-drain) that bypass _finalize_task.
        if task.status == "done":
            task_yaml = config.tasks_dir / task.id / "task.yaml"
            needs_suggest = True
            try:
                with open(task_yaml) as _f:
                    _td = yload(_f) or {}
                if (_td.get("continuation_suggestions") or []):
                    needs_suggest = False
            except Exception:
                pass
            if needs_suggest:
                _generate_continuation_suggestions(task, config)


def handle_approval(subtask: Subtask, task: Task) -> bool:
    print()
    print("=" * 70)
    print("[APPROVAL REQUIRED]")
    print("=" * 70)
    print(f"Subtask: {subtask.id} - {subtask.description}")
    print(f"Role: {subtask.role}")
    print(f"Risk: {subtask.risk}")
    print(f"Complexity: {subtask.complexity}")
    print("=" * 70)
    print()
    response = input("Approve execution? [y/N]: ").strip().lower()
    return response in ("y", "yes")


def handle_high_risk(subtask: Subtask, task: Task, config: Config):
    print()
    print("=" * 70)
    print("[HIGH RISK - MANUAL EXECUTION REQUIRED]")
    print("=" * 70)
    print(f"Subtask: {subtask.id} - {subtask.description}")
    print(f"Role: {subtask.role}")
    print()
    print("This subtask requires manual execution.")
    print("Suggested command:")
    print()
    cli_name = config.cli_default
    tool = config.cli_tools[cli_name]
    print(f"  {tool.binary} -p --model {config.orchestrator.decompose_model} \\")
    print(f'    "{subtask.description}"')
    print()
    print("=" * 70)
    print()

    response = input("Mark as [done/skip/fail]: ").strip().lower()
    if response == "done":
        update_subtask(task.id, subtask.id, {
            "status": "done", "completed_at": datetime.utcnow().isoformat(),
        }, config.tasks_dir)
        print(f"[DONE] {subtask.id} marked as completed")
    elif response == "skip":
        update_subtask(task.id, subtask.id, {"status": "skipped"}, config.tasks_dir)
        print(f"[SKIPPED] {subtask.id}")
    else:
        update_subtask(task.id, subtask.id, {
            "status": "failed", "error": "User marked as failed",
        }, config.tasks_dir)
        print(f"[FAILED] {subtask.id}")


def wait_for_decision(phase_id: int, gate, task: Task, config: Config) -> bool:
    """M1 — block dispatch until the user resolves a phase decision gate.

    Three paths:
      - TTY present: render the options table inline and prompt for a choice
        (1..N, "skip", or "abort"). The selection is locked into task.adrs
        and the gate via ``resolve_decision_gate`` (atomic under file lock).
      - Autopilot: answer from the profile via ``autopilot_gate`` and apply
        it through the same ``resolve_decision_gate`` core. Abstain or low
        confidence falls through to the park below.
      - Headless: persist the awaiting (status -> waiting_user) and EXIT the
        engine. ``POST /api/tasks/{id}/gates/{gate_id}/resolve`` resumes a
        fresh engine that reads the locked ADR.

    THE HEADLESS PATH NO LONGER POLLS. It did — plan.yaml every 2s,
    indefinitely — and this docstring went on describing that for long enough
    that ROCK-SOLID v5 raised "make decision_gate park like every other gate"
    as an open DECISION (D-B) against a behaviour the code had already
    stopped having. A stale docstring does not just fail to help; it
    manufactures work. Verified 2026-08-01: zero ``time.sleep`` calls in this
    function, and the single ``while`` is the TTY prompt loop.

    Returns True when the gate was skipped (engine should mark the phase
    accordingly and move on), False when an option was locked. On the
    headless path it does not return at all — it raises SystemExit(0).
    """
    global shutdown_requested

    # S2 — the subject is the artifact this decision is made AGAINST. It
    # rides in the event so any external resolver (web UI, dashboard,
    # another agent) can show the user the same basis the engine hashed,
    # and can re-check it before offering an approve button.
    from okuro.orchestrator.gate_subject import (
        basis_moved as _basis_moved,
        bind_late_subject as _bind_late_subject,
        is_basis_refusal as _is_basis_refusal,
        subject_title,
        SubjectError as _SubjectError,
    )

    # S5 gap 3 — LATE BINDING, and this is the only place it can happen.
    # A gate written by a planner or drawn on a canvas may name the PHASE
    # whose deliverable the decision is about instead of an artifact id,
    # because when the plan was written that artifact did not exist. Pose
    # time is the first moment it does. Resolving here and pinning the
    # id+hash pair means every consumer downstream — the event, the
    # awaiting payload, the resolve-time check, the ADR — reads an
    # ordinary pinned subject and needs to know nothing about this.
    #
    # The plan is SAVED immediately: the resolver runs in a different
    # process (POST /gates/{id}/resolve on a fresh --resume engine), so a
    # pair that lives only in this process's memory is a pair the
    # resolver will not see, and it would re-pin a different artifact.
    bind_error = ""
    try:
        if _bind_late_subject(task, gate):
            save_plan(task, config.tasks_dir)
    except _SubjectError as exc:
        # The gate is NOT posed. Falls through to the park below carrying
        # this sentence, which the awaiting payload already knows how to
        # show: `basis_refusal` means "why this gate cannot be resolved
        # right now", and a basis that was never produced is an instance
        # of that, not a new concept.
        bind_error = str(exc)
        logger.warning("decision_gate %s: subject not bound — %s", gate.id, exc)

    # O7 — a Recipe subject is late-bound the same way: the newest version
    # is pinned NOW and saved, so the resolver (another process) decides
    # about the exact version the owner was shown.
    try:
        from okuro.orchestrator.gate_effects import (
            has_recipe_subject as _has_recipe_subject,
            pin_recipe_subject as _pin_recipe_subject,
        )
        if _has_recipe_subject(gate) and _pin_recipe_subject(gate, task=task):
            save_plan(task, config.tasks_dir)
    except Exception as exc:  # noqa: BLE001 — resolve re-pins / refuses
        logger.warning("decision_gate %s: recipe subject not pinned — %s", gate.id, exc)

    # A download question's size is read NOW, like its subject: the plan's
    # words were written before research named the files (args_file). Saved
    # so the feed and the resolver read the same words.
    try:
        from okuro.orchestrator.plan_contract import pose_size_line as _pose_size_line
        if _pose_size_line(task, phase_id, gate):
            save_plan(task, config.tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the plan's words stay
        logger.warning("decision_gate %s: size line not re-read — %s", gate.id, exc)
    # Its licence line too: read from the TASK's records (the licence the
    # owner accepted, its request, the pulls that ran), never the plan's text
    # — a re-plan after the download has no pull step to name the model.
    try:
        from okuro.orchestrator.plan_contract import pose_licence_line as _pose_licence_line
        if _pose_licence_line(task, phase_id, gate):
            save_plan(task, config.tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the plan's words stay
        logger.warning("decision_gate %s: licence line not re-read — %s", gate.id, exc)

    subject_id = getattr(gate, "subject_artifact_id", "") or ""
    subject_sha = getattr(gate, "subject_sha256", "") or ""
    subject_name = subject_title(subject_id) if subject_id else ""
    # Set above by a failed late binding, or by the autopilot branch below
    # when it was the basis that refused.
    basis_refusal = bind_error

    # Always emit the event so the web UI / log consumers can react. A gate
    # whose subject could not be bound emits a DIFFERENT type: consumers
    # treat `await_user_decision` as "ask the user now", and asking for an
    # approval with no basis is the approval-attached-to-nothing this
    # whole subject mechanism exists to refuse.
    append_log(task.id, {
        "type": "gate_subject_unbound" if bind_error else "await_user_decision",
        "phase_id": phase_id,
        "gate_id": gate.id,
        "prompt": gate.prompt,
        "subject_artifact_id": subject_id,
        "subject_sha256": getattr(gate, "subject_sha256", "") or "",
        **({"subject_from_phase": getattr(gate, "subject_from_phase", ""),
            "reason": bind_error} if bind_error else {}),
        **({"subject_recipe_id": gate.subject_recipe_id,
            "subject_recipe_version": gate.subject_recipe_version}
           if getattr(gate, "subject_recipe_id", "") else {}),
        "options": [
            {"id": o.id, "label": o.label, "recommended": bool(o.recommended)}
            for o in gate.options
        ],
    }, config.tasks_dir)

    # Live status — the global InlineThinker pill shows this as soon as
    # the engine blocks, so off-panel views also know what's happening.
    append_log(task.id, {
        "type": "orchestrator_state",
        "state": "planning",
        "label": f"Awaiting ADR lock — gate {gate.id} ({_step(phase_id).lower()})",
    }, config.tasks_dir)

    # Status banner — the dashboard reads task.status for the "what is the
    # orchestrator doing right now" pill.
    task.status = "awaiting_decision"
    update_task_status(task, config.tasks_dir)

    print(f"\n[GATE] phase {phase_id} — {gate.prompt}")
    if bind_error:
        print(f"  NOT POSED — {bind_error}")
    if subject_id:
        # Named before the options on purpose: the first thing a reader
        # needs is WHAT they are deciding about, and a gate whose basis
        # is unnamed is how an approval ends up attached to text nobody
        # read. Title first, id second — the id is for fetching it.
        print(f"  basis: {subject_name or '(untitled artifact)'} [{subject_id}]")
    for idx, opt in enumerate(gate.options, 1):
        marker = " (recommended)" if opt.recommended else ""
        print(f"  {idx}. [{opt.id}] {opt.label}{marker}")
        if opt.description:
            print(f"       {opt.description}")
        if opt.pros:
            print(f"       pros: {opt.pros}")
        if opt.cons:
            print(f"       cons: {opt.cons}")

    # An unbound subject skips BOTH answer paths — the TTY prompt here and
    # the autopilot below — and goes straight to the park. Neither a human
    # at a terminal nor the profile may answer a question whose basis the
    # engine could not produce.
    # B1 (D1=B) — the owner's PRE-CONSENT answers a download question it
    # covers (named model, within budget, licence ticked at start) before
    # anyone is asked. Downloads only: make-live is never answered this way.
    # resolve_decision_gate re-verifies the cover itself.
    if not bind_error:
        from okuro.orchestrator import authority as _auth

        _pc_option = _auth.pre_consent_option(task, phase_id, gate)
        if _pc_option:
            try:
                resolve_decision_gate(
                    task.id, phase_id, _pc_option,
                    f"pre-consent {(task.pre_consent or {}).get('id', '')}: you allowed "
                    "this download in advance", config.tasks_dir,
                    actor=_auth.OWNER, surface=_auth.SURFACE_PRE_CONSENT,
                )
                task.status = "active"
                update_task_status(task, config.tasks_dir)
                print(f"[PRE-CONSENT] gate {gate.id} → {_pc_option} (phase {phase_id})")
                return False
            except ValueError as exc:
                logger.warning("gate %s: pre-consent not applied — %s", gate.id, exc)

    if not bind_error and sys.stdin.isatty():
        from okuro.orchestrator.gate_effects import stop_option as _stop_option
        from okuro.orchestrator.state import REPLAN_GATE_PREFIX as _RP_PREFIX
        # B3 (D3=B) — a plan-change question has no Skip.
        _no_skip = str(gate.id).startswith(_RP_PREFIX)
        _skip_hint = ("no skip on a plan change" if _no_skip
                      else "'s' to skip (= stop the run)" if _stop_option(gate)
                      else "'s' to skip (step runs undecided)")
        while not shutdown_requested:
            raw = input(
                f"\n[DECIDE] choose option [1-{len(gate.options)}], "
                f"{_skip_hint}, 'a' to abort: "
            ).strip().lower()
            if raw in ("a", "abort"):
                # Owner decision 2026-10-12 (1 = A): an abort at a terminal
                # question is a STOP, like a plan rejected at the terminal
                # (O7) — through the one stop door: `stopped`, never
                # `halted`, `.exited` so no respawn runs past the question.
                from okuro.orchestrator import lifecycle

                print("[STOPPED] gate decision aborted by user")
                lifecycle.stop_task(task.id, config.tasks_dir,
                                    note="the owner aborted at a terminal question")
                shutdown_requested = True
                return True
            if raw in ("s", "skip") and _no_skip:
                print("[?] a plan-change question has no Skip — choose use, keep or stop")
                continue
            if raw in ("s", "skip"):
                # F1 — on a gate with a stop option the skip IS that stop.
                _adr = resolve_decision_gate(
                    task.id, phase_id, "", "", config.tasks_dir, skipped=True,
                    actor="owner", surface="tty",
                )
                task.status = "active"
                update_task_status(task, config.tasks_dir)
                if _adr.get("resolved_via") == "skip":
                    print(f"[STOPPED] gate {gate.id} — skip means stop here: "
                          f"{_adr.get('selected_label', '')}")
                    return False
                print(f"[SKIPPED] gate {gate.id} — phase will proceed without ADR")
                return True
            # The try covers the PARSE and nothing else. It used to wrap the
            # resolve as well, so a refusal — the basis moved, the store
            # would not answer — raised ValueError and printed "invalid
            # selection", forever, at whatever the user typed. A typo and
            # news about the world are different things and must not share
            # a message.
            try:
                idx = int(raw) - 1
            except ValueError:
                print("[?] invalid selection — try again")
                continue
            if not 0 <= idx < len(gate.options):
                print("[?] invalid selection — try again")
                continue

            option = gate.options[idx]
            # O9 = A — "allow up to M GB more" carries the owner's number.
            amount = None
            if getattr(option, "amount", ""):
                amount = input("[DECIDE] how many GB more (a number above 0): ").strip()
            rationale = input(
                "[DECIDE] rationale (optional, enter to skip): "
            ).strip()
            try:
                resolve_decision_gate(
                    task.id, phase_id, option.id, rationale, config.tasks_dir,
                    actor="owner", surface="tty", amount_gb=amount,
                )
            except ValueError as exc:
                # Said in full, then ask again: the option list is still
                # valid, and the user may want to skip instead.
                print(f"[REFUSED] {exc}")
                continue
            task.status = "active"
            update_task_status(task, config.tasks_dir)
            print(f"[LOCKED] ADR for gate {gate.id} → {option.label}")
            return False
        return True

    # F2 autopilot — answer the gate from the profile instead of parking. The
    # chosen option is a gate option id; apply it via the SAME core the resolve
    # endpoint uses (resolve_decision_gate) and continue in-process. Abstain /
    # low confidence falls through to the headless park below.
    try:
        from okuro.orchestrator.autopilot import autopilot_gate as _autopilot_gate
        # Empty on an unbound subject — see the comment at the TTY branch.
        # Expressed as "no options to choose from" rather than a second
        # early return, so this function keeps its single exit shape.
        # O7 — nor on a Recipe subject: keeping a Recipe version is the
        # owner's call, never the profile's (the live pointer must not move
        # on an agent's say-so).
        # B1 (D1) — nor on a download / make-live question: only the owner
        # answers those; without a pre-consent the run parks "needs you".
        from okuro.orchestrator.authority import owner_only as _owner_only
        # B5 — nor on a plan change of a drawn workflow (D4 = A) or the offer
        # of a newer workflow revision: never applied without the owner.
        from okuro.orchestrator.replan import owner_asks as _owner_asks

        _opt_ids = ([] if bind_error or getattr(gate, "subject_recipe_id", "")
                    or _owner_only(gate) or _owner_asks(task, gate)
                    else [o.id for o in gate.options])
        _chosen = _opt_ids and _autopilot_gate(
            config, task, config.tasks_dir,
            kind="decision_gate",
            options=_opt_ids,
            payload={
                "gate_id": gate.id,
                "phase_id": phase_id,
                "prompt": gate.prompt,
                "message": gate.prompt,
                "owner_only": _owner_only(gate),
                "options": [
                    {"id": o.id, "label": o.label, "description": o.description,
                     "pros": o.pros, "cons": o.cons, "recommended": o.recommended}
                    for o in gate.options
                ],
            },
            ctx={"phase_id": phase_id},
        )
        if _chosen:
            resolve_decision_gate(
                task.id, phase_id, _chosen,
                "autopilot: auto-answered from profile", config.tasks_dir,
                actor="autopilot", surface="engine",
            )
            task.status = "active"
            update_task_status(task, config.tasks_dir)
            print(f"[AUTOPILOT] gate {gate.id} → {_chosen} (phase {phase_id})")
            return False
    except Exception as exc:
        # A REFUSED BASIS IS NOT A FAILED AUTOPILOT. Both used to land in
        # this one warning and then park the gate as if the run had merely
        # declined to auto-answer — the single fact a human needs to see
        # before deciding, logged at warning level and discarded. It now
        # rides into the park payload below and gets its own event, so the
        # UI, an MCP poller and the log all say the same thing. Every other
        # exception keeps the old behaviour exactly.
        if _is_basis_refusal(exc):
            basis_refusal = str(exc)
            append_log(task.id, {
                "type": "await_user_decision_basis_moved",
                "phase_id": phase_id,
                "gate_id": gate.id,
                "subject_artifact_id": subject_id,
                "subject_sha256": getattr(gate, "subject_sha256", "") or "",
                "reason": basis_refusal,
            }, config.tasks_dir)
            logger.warning(
                "decision_gate %s: autopilot refused — %s", gate.id, basis_refusal,
            )
        else:
            logger.warning("autopilot decision_gate resolve failed: %r", exc)

    # Headless: poll plan.yaml for the gate to leave "pending".
    print(
        f"[HEADLESS] parking for decision — resolve via "
        f"POST /api/tasks/{task.id}/gates/{gate.id}/resolve"
    )
    try:
        from okuro.orchestrator.state import set_awaiting as _set_awaiting
        from okuro.orchestrator.gate_messages import humanize_gate as _hg
        # Computed HERE, at park time, and carried in the payload — not
        # left for each surface to work out. A resolver that cannot see
        # whether the basis still holds will offer an approve button for a
        # decision the resolver will refuse, which is the worst of both.
        _moved = bool(basis_refusal) or (
            _basis_moved(subject_id, subject_sha) if subject_id else False
        )
        # Go-live per Recipe: the payload says what the owner is asked — the
        # Recipe asked now, live / improve it / drop, nothing recommended —
        # never the plan's own live / stop (MEASURED 2026-10-17).
        from okuro.orchestrator.golive import awaiting_fields as _per_recipe_fields
        _per_recipe = _per_recipe_fields(task, gate)
        _gm = _hg("decision_gate", "", {
            "phase_id": phase_id,
            "prompt": _per_recipe.get("prompt") or gate.prompt,
            "raw_reason": f"gate {gate.id}",
            "subject_artifact_id": subject_id,
            "subject_title": subject_name,
            "basis_moved": _moved,
            "basis_refusal": basis_refusal,
        })
        _set_awaiting(
            task, config.tasks_dir,
            kind="decision_gate",
            message=_gm.to_message(),
            endpoint=f"/api/tasks/{task.id}/gates/{gate.id}/resolve",
            payload={
                "gate_id": gate.id,
                "phase_id": phase_id,
                "presentation": _gm.to_presentation(),
                "prompt": gate.prompt,
                # The basis, for every resolver that is not a terminal.
                "subject_artifact_id": subject_id,
                "subject_sha256": subject_sha,
                "subject_title": subject_name,
                "basis_moved": _moved,
                "basis_refusal": basis_refusal,
                "options": [
                    {
                        "id": o.id,
                        "label": o.label,
                        "description": o.description,
                        "pros": o.pros,
                        "cons": o.cons,
                        "recommended": o.recommended,
                    }
                    for o in gate.options
                ],
                **_per_recipe,
            },
        )
        _emit_orchestrator_state(
            task, state="idle", label="",
            tasks_dir=config.tasks_dir,
        )
    except Exception as exc:
        logger.warning("decision_gate set_awaiting failed: %r", exc)

    # Park = engineless. A decision gate blocks on a HUMAN; the prior
    # implementation polled plan.yaml every 2s indefinitely, keeping a live
    # process alive for hours/days until a reboot / orchestrator-restart /
    # source-change killed it and left a stale lease the reconciler then
    # respawned ("engine not responding — auto-restarted"). The awaiting
    # state is now persisted (set_awaiting above flips status→waiting_user),
    # so exit cleanly. POST /api/tasks/{id}/gates/{gate_id}/resolve calls
    # _resume_engine_if_idle → a fresh --resume engine picks up the locked
    # ADR. SystemExit(0) so the launcher honors the `.exited` sentinel and
    # does NOT respawn.
    print(
        f"[PARKED] decision gate {gate.id} (phase {phase_id}) — engine "
        "exiting; resolve via API to resume"
    )
    park_engine_exit(
        task.id, config.tasks_dir, reason=f"decision_gate:{gate.id}",
    )
    raise SystemExit(0)


def _emit_no_gate_decision(subtask_task, subtask: Subtask, config: Config) -> None:
    """Record a skipped approval gate as a `decision`, visibly.

    A `decision` and not a `gap`: nothing is missing, the system made a
    choice on the user's behalf. It uses the M2 producer-event vocabulary
    (topic/choice/rationale/alternatives), so it lands in the same decision
    trace every other cross-subtask choice does.

    The rule this obeys is P6.7's, restated: a gate that silently does not
    happen is speed bought by hiding something. If the system decides not to
    ask, the reader must be able to see that it decided, and why.

    Best-effort — a telemetry failure must never block dispatch.
    """
    try:
        from okuro.sense.task_events import append_event

        append_event(
            task_id=subtask_task.id,
            subtask_id=subtask.id,
            from_role="orchestrator",
            event_type="decision",
            body={
                "topic": f"approval gate for {subtask.id}",
                "choice": "ran without asking",
                "rationale": (
                    f"scored {subtask.risk} risk, but declares no output outside "
                    "its own task folder — there is no change to approve"
                ),
                "alternatives": ["ask for approval as the risk score implies"],
            },
            confidence=0.9,
            created_by="orchestrator",
        )
    except Exception as exc:  # pragma: no cover — telemetry must not block
        logger.debug("no-gate decision event failed: %r", exc)


def _writes_outside_its_workspace(subtask: Subtask, task: Task,
                                  config: Config) -> bool:
    """P2.2 — gate on BLAST RADIUS, not on a risk score. The definition lives
    in ``write_intent.writes_outside_workspace`` (shared with fast-track);
    the engine knows max_parallel, so relative paths resolve exactly where
    the subagent will run. Returns True when the gate should be kept."""
    return _writes_outside_workspace(
        subtask, task, config.tasks_dir,
        max_parallel=getattr(getattr(config, "execution", None),
                             "max_parallel", 1),
    )


#: The owner's standing boundaries — "NEVER without asking: delete files, make
#: the system vulnerable, expose ports" (profile, 2026-10-05). Matched on the
#: subtask's own description and declared paths, as ACTIONS: a noun alone
#: ("a permission problem", "the port it listens on") is how a read-only
#: diagnosis reads. Measured live 2026-10-05 (task-20261005-234321): a nouns
#: list floored the read-only step "name the class … (missing path,
#: permission, bad glob)" to HIGH.
_OWNER_BOUNDARY_RE = re.compile(
    # deleting
    r"\b(delete[sd]?|deleting|remov(?:e|es|ed|ing)|rm|rmdir|unlink|purge|wipe|"
    r"truncate|shred"
    # loosening security
    r"|chmod|chown|setfacl|sudo|ufw|iptables|nftables"
    r"|(?:disabl(?:e|es|ed|ing)|turn(?:s|ed|ing)? off|weaken(?:s|ed|ing)?|loosen(?:s|ed|ing)?|"
    r"grant(?:s|ed|ing)?|relax(?:es|ed|ing)?)\W+(?:\w+\W+){0,3}?"
    r"(?:firewall|selinux|apparmor|auth\w*|ssh\w*|passwords?|credentials?|keyring|"
    r"permissions?|security|tls|https?)"
    # exposing ports
    r"|0\.0\.0\.0|expos(?:e|es|ed|ing)"
    r"|(?:open(?:s|ed|ing)?|bind(?:s|ing)?|listen(?:s|ing)? on|publish(?:es|ed|ing)?|"
    r"forward(?:s|ed|ing)?)\W+(?:\w+\W+){0,3}?ports?)\b",
    re.IGNORECASE,
)


def _floor_risk_by_owner_boundary(subtask: Subtask, task: Task,
                                  config: Config) -> bool:
    """A plan the owner approved is not consent to cross his boundaries.

    On a task whose plan he approves (``Task.plan_gate``), a subtask whose own
    description touches deleting, permissions/security or ports is raised to
    HIGH before the approval decision. HIGH is never auto-approved by --yes
    (Q4) and only by ``auto_approve_risk=high``, so it parks for a second,
    explicit approval of THAT step — and the blast-radius NO-GATE waiver
    ("declares nothing outside its task folder") does not apply to it: a
    `systemctl`/`ufw`/`rm` step declares no path and still changes the host.
    A floor like the blast-radius one: the unit is the subtask — the
    orchestrator has no per-tool-call gate. Persisted. Returns True when the
    subtask crosses a boundary (raised now or already HIGH)."""
    if not getattr(task, "plan_gate", False):
        return False
    text = " ".join([str(subtask.description or ""), *_declared_paths(subtask)])
    hit = _OWNER_BOUNDARY_RE.search(text)
    if not hit:
        return False
    if subtask.risk == "HIGH":
        return True
    print(f"[RISK-FLOOR] {subtask.id} {subtask.risk} → HIGH — owner boundary "
          f"({hit.group(0)!r}) on a plan-approved task")
    subtask.risk = "HIGH"
    update_subtask(task.id, subtask.id, {"risk": "HIGH"}, config.tasks_dir)
    return True


def _floor_risk_by_blast_radius(subtask: Subtask, task: Task,
                                config: Config) -> bool:
    """THE RISK FLOOR, where the task folder is known (R1).

    The planner floors only UNDECLARED writes — it cannot know the task
    folder. A LOW subtask that DECLARES writes outside its own task folder is
    raised to MED here, before approval is decided, so neither the approval
    gate nor fast-track treats it as LOW. Persisted. Returns True if raised.
    """
    if not (subtask.risk == "LOW" and _declared_paths(subtask)
            and _writes_outside_its_workspace(subtask, task, config)):
        return False
    print(f"[RISK-FLOOR] {subtask.id} LOW → MED — declares writes outside "
          "its task folder")
    subtask.risk = "MED"
    update_subtask(task.id, subtask.id, {"risk": "MED"}, config.tasks_dir)
    return True


def _approval_gate(subtask: Subtask, task: Task, config: Config, args):
    """The ONE pre-dispatch approval decision, shared by both loops (R15).

    Blast-radius risk floor, auto_approve_risk, the no-gate rule for
    task-folder writers, --yes (LOW+MED only), TTY prompts and the engineless
    park. The deliberate loop used to dispatch execution nodes with none of
    this (system map row A9). Returns ``(dispatch?, task)`` — ``task`` is
    reloaded when a human decision may have changed it.
    """
    _floor_risk_by_blast_radius(subtask, task, config)
    boundary = _floor_risk_by_owner_boundary(subtask, task, config)
    # task.auto_approve_risk (audit #23) lets the caller
    # short-circuit per-subtask approval prompts at create-time
    # — "medium" auto-approves LOW+MED, "high" auto-approves
    # everything (LOW+MED+HIGH). Default "none" preserves the
    # existing wait_for_approval / handle_approval flow so the
    # current behavior is intact for callers that don't opt in.
    auto_at_or_below = _risk_auto_threshold(task.auto_approve_risk, subtask.risk)
    if subtask.status == "approved":
        pass
    elif auto_at_or_below:
        print(f"[AUTO-APPROVED] {subtask.id} ({subtask.risk}, auto_approve_risk={task.auto_approve_risk})")
    elif (config.execution.risk_enforcement
          and subtask.risk in ("MED", "HIGH")
          and not boundary
          and not _writes_outside_its_workspace(
              subtask, task, config)):
        # P2.2 — blast radius, not risk score. The subtask
        # scored MED or HIGH but declares nothing outside its
        # own task folder, so there is no change for a human
        # to approve. This is the two-day comprehension-step
        # stall class, closed.
        print(f"[NO-GATE] {subtask.id} ({subtask.risk} risk) — "
              "writes nothing outside its own task folder")
        _emit_no_gate_decision(task, subtask, config)
    elif config.execution.risk_enforcement and subtask.risk in ("MED", "HIGH"):
        # Read the PERSISTED flag, not argv: a respawned engine
        # (every park → `_resume_engine_if_idle` → bare
        # `--resume`) has args.yes False even for a task the
        # user launched with --yes. task.auto_approve_yes is
        # stamped at loop entry, so both spellings agree.
        _yes = getattr(args, "yes", False) or task.auto_approve_yes
        # Q4 (decided 2026-09-29): auto-approve covers LOW+MED.
        # HIGH falls through to the human approval below — it
        # used to be SKIPPED here, silently dropping the work.
        if _yes and subtask.risk == "MED":
            print(f"[AUTO-APPROVED] {subtask.id} (MED risk, --yes flag)")
        elif sys.stdin.isatty():
            if subtask.risk == "MED":
                if not handle_approval(subtask, task):
                    print(f"[SKIPPED] {subtask.id} - User declined approval")
                    update_subtask(task.id, subtask.id, {"status": "skipped"}, config.tasks_dir)
                    return False, task
            else:
                handle_high_risk(subtask, task, config)
                task = load_task(task.id, config.tasks_dir)
                return False, task
        else:
            skipped = wait_for_approval(subtask, task, config)
            task = load_task(task.id, config.tasks_dir)
            if skipped:
                return False, task
    return True, task


def wait_for_approval(subtask: Subtask, task: Task, config: Config) -> bool:
    """Park the task on a HUMAN approval — set awaiting, do NOT poll.

    Park = engineless. The prior implementation polled plan.yaml every 2s
    until the user approved/skipped/rejected, keeping a live process alive
    on a human gate. That process dies on reboot / orchestrator-restart /
    source-change and leaves a stale lease the reconciler respawns
    ("engine not responding — auto-restarted"). Instead: set the subtask to
    waiting_approval and persist a ``subtask_approval`` ``awaiting`` block so
    the snapshot lifecycle reads waiting_user (engine_state=idle, no false
    wedge). The caller ``continue``s; the work loop's top-of-loop human-park
    guard then exits the engine cleanly ONCE in-flight futures have drained
    (so parallel siblings aren't abandoned mid-run). POST
    /api/tasks/{id}/approve (or /approve-batch) clears the awaiting and
    respawns a fresh --resume engine that re-evaluates the approved subtask.

    Returns True so the dispatch loop skips dispatching THIS subtask now.
    """
    # F2 autopilot — auto-answer the approval gate from the profile instead of
    # parking. "approve" ⇒ let the loop dispatch this subtask now (return
    # False); "skip" ⇒ mark it skipped + skip it (return True). Abstain / low
    # confidence falls through to the human-park flow below.
    try:
        from okuro.orchestrator.autopilot import autopilot_gate as _autopilot_gate
        _chosen = _autopilot_gate(
            config, task, config.tasks_dir,
            kind="subtask_approval",
            options=["approve", "skip"],
            payload={
                "subtask_id": subtask.id,
                "risk": subtask.risk,
                "description": subtask.description,
                "message": (
                    f"Approve {subtask.id} (risk {subtask.risk}): "
                    f"{subtask.description}"
                ),
            },
            ctx={"subtask_id": subtask.id},
        )
        if _chosen == "approve":
            update_subtask(task.id, subtask.id, {"status": "approved"}, config.tasks_dir)
            print(f"[AUTOPILOT] approved {subtask.id} (risk {subtask.risk})")
            return False
        if _chosen == "skip":
            update_subtask(task.id, subtask.id, {"status": "skipped"}, config.tasks_dir)
            print(f"[AUTOPILOT] skipped {subtask.id} (risk {subtask.risk})")
            return True
    except Exception as exc:
        logger.warning("autopilot subtask_approval resolve failed: %r", exc)

    update_subtask(task.id, subtask.id, {"status": "waiting_approval"}, config.tasks_dir)
    print(f"\n[WAITING] {subtask.id} requires approval (risk: {subtask.risk})")
    print(f"  Description: {subtask.description}")
    print(f"  Approve via web UI or: POST /api/tasks/{task.id}/approve")

    try:
        from okuro.orchestrator.state import set_awaiting as _set_awaiting
        from okuro.orchestrator.gate_messages import humanize_gate as _hg
        _gm = _hg("subtask_approval", "", {
            "subtask_id": subtask.id,
            "risk": subtask.risk,
            "description": subtask.description,
            # Named work + named deliverable. Without these the card can only
            # say "this step", which tells the reader nothing about what they
            # are approving or what skipping costs them.
            "role": getattr(subtask, "role", "") or "",
            "outputs": list(getattr(subtask, "outputs", []) or []),
            "options": ["approve", "skip"],
        })
        _set_awaiting(
            task, config.tasks_dir,
            kind="subtask_approval",
            message=_gm.to_message(),
            endpoint=f"/api/tasks/{task.id}/approve",
            payload={
                "subtask_id": subtask.id,
                "risk": subtask.risk,
                "presentation": _gm.to_presentation(),
            },
        )
        _emit_orchestrator_state(
            task, state="idle", label="", tasks_dir=config.tasks_dir,
        )
    except Exception as exc:
        logger.warning("subtask_approval set_awaiting failed: %r", exc)

    print(
        f"[PARKED] {subtask.id} awaiting approval — engine will exit once "
        "in-flight work drains; approve via API to resume"
    )
    return True


def _next_session_clock(subtask: Subtask, task: Task, config: Config) -> str:
    """WP A4 — the clock the step's next session would get, as the owner
    reads it: what is left of a drawn node's wall budget, else the streaming
    dispatcher's default session clock (what one more try costs)."""
    from okuro.orchestrator.dispatcher_streaming import (
        _DEFAULT_SESSION_WALL_CLOCK_S, _budget_label,
    )

    budget = float(getattr(subtask, "wall_budget_s", 0.0) or 0.0)
    if budget <= 0:
        return _budget_label(_DEFAULT_SESSION_WALL_CLOCK_S)
    try:
        fresh = _plan_subtask(load_task(task.id, config.tasks_dir), subtask.id) or subtask
    except Exception:  # noqa: BLE001 — the in-memory copy is good enough
        fresh = subtask
    used = float((getattr(fresh, "budget_run", None) or {}).get("used_s") or 0.0)
    return _budget_label(max(budget - used, 60.0))


def _flip_phase_to_blocked_review_for_session_loop(
    subtask: Subtask, task: Task, result: dict, config: Config, *,
    verdict: str,
) -> None:
    """Theme F — terminal session-loop verdict (CAP / NEEDS_USER) routes
    to blocked_review.

    Pre-fix: session-loop hit max_rounds CAP → engine retries hit
    max_retries → task flipped to ``blocked`` but phase.status stayed
    ``pending``. POST /override-blocked-review returned 409 "expected
    blocked_review". The retry ladder also burned time on the
    permanent-fail path that the subagent had already declared
    unreachable.

    Behaviour now: mark subtask failed (terminal), flip the owning
    phase to blocked_review, write the blocked_review awaiting block,
    emit the canonical phase_blocked_review event. Matches the
    deterministic-check path's contract so the existing
    /override-blocked-review endpoint accepts the resolve.
    """
    from okuro.orchestrator.state import set_awaiting, set_phase_status

    # Find the phase that owns this subtask.
    owning_phase = None
    for phase in task.phases:
        if any(st.id == subtask.id for st in phase.subtasks):
            owning_phase = phase
            break

    err = result.get("error") or f"session-loop {verdict}"

    # F2 autopilot — answer the blocked_review gate from the profile instead of
    # parking. "override" ⇒ accept the capped work as-is + advance the phase;
    # "skip" ⇒ skip the subtask + advance. "retry" is intentionally NOT applied
    # here: this path is only reached AFTER the retry budget is exhausted, so a
    # re-run is what already failed — the guard maps it to abstain → park.
    # Abstain / low confidence also falls through to the human-park flow below.
    # WP A4 — the spent-budget moment is the owner's alone: Continue spends
    # another budget, Stop ends the run. The autopilot never answers it.
    if owning_phase is not None and verdict != "BUDGET":
        try:
            from okuro.orchestrator.autopilot import autopilot_gate as _autopilot_gate
            from okuro.orchestrator.state import set_phase_status as _set_phase_status
            _chosen = _autopilot_gate(
                config, task, config.tasks_dir,
                kind="blocked_review",
                options=["override", "skip"],
                payload={
                    "phase_id": owning_phase.id,
                    "subtask_id": subtask.id,
                    "verdict": verdict,
                    "reason": err[:500],
                    "message": (
                        f"{_step(owning_phase.id)} blocked ({verdict}) on "
                        f"{_part(subtask.id)}: {err[:300]}"
                    ),
                },
                ctx={"phase_id": owning_phase.id, "subtask_id": subtask.id},
            )
            if _chosen in ("override", "skip"):
                _new_status = "done" if _chosen == "override" else "skipped"
                _note = (
                    "[autopilot: reviewer FAIL accepted, deliverable retained]"
                    if _chosen == "override"
                    else "[autopilot: subtask skipped, task continued]"
                )
                _completed = datetime.utcnow().isoformat()
                update_subtask(task.id, subtask.id, {
                    "status": _new_status,
                    "review_state": "overridden",
                    "output_summary": _note,
                    "completed_at": _completed,
                }, config.tasks_dir)
                subtask.status = _new_status
                subtask.review_state = "overridden"
                subtask.completed_at = _completed
                if _chosen == "override":
                    # S1 = B — an accept by the autopilot is on the record as
                    # the autopilot: decision record + answer row (the feed
                    # shows "accepted by your autopilot").
                    try:
                        from okuro.orchestrator import authority as _auth
                        from okuro.orchestrator.state import save_task_meta as _save_meta

                        _t = load_task(task.id, config.tasks_dir)
                        _t.adrs = list(_t.adrs or []) + [_auth.accept_anyway_adr(
                            _t, owning_phase.id, [subtask.id], actor=_auth.AUTOPILOT,
                            surface=_auth.ENGINE_SURFACE, findings=[])]
                        _save_meta(_t, config.tasks_dir)
                        task.adrs = _t.adrs
                        append_log(task.id, {
                            "type": "phase_override_blocked_review",
                            "phase_id": owning_phase.id, "reset_subtasks": [subtask.id],
                            "actor": _auth.AUTOPILOT, "surface": _auth.ENGINE_SURFACE,
                        }, config.tasks_dir)
                    except Exception as exc:  # noqa: BLE001 — the accept stands
                        logger.warning("autopilot accept record failed: %r", exc)
                try:
                    _fresh = load_task(task.id, config.tasks_dir)
                    _fp = next(
                        (p for p in _fresh.phases
                         if any(st.id == subtask.id for st in p.subtasks)),
                        None,
                    )
                    if _fp is not None and all(
                        st.status in ("done", "skipped", "failed")
                        for st in _fp.subtasks
                    ):
                        from okuro.orchestrator.state import closed_phase_status
                        _set_phase_status(_fresh, _fp, closed_phase_status(_fp),
                                          config.tasks_dir)
                except Exception as exc:
                    logger.warning("autopilot blocked_review advance failed: %r", exc)
                print(
                    f"[AUTOPILOT] blocked_review phase {owning_phase.id} → "
                    f"{_chosen} ({subtask.id})"
                )
                return
        except Exception as exc:
            logger.warning("autopilot blocked_review resolve failed: %r", exc)

    print(
        f"\n[SESSION-LOOP-{verdict}] {subtask.id} — phase → blocked_review"
    )

    # Stop re-dispatch until the user resolves the blocked_review block — but
    # WITHOUT lying about the work. If the subagent shipped a deliverable, the
    # work succeeded and only the REVIEW is unresolved: status stays `done` and
    # review_state carries the verdict. The dispatch guard reads review_state,
    # so the lock no longer needs to borrow `status` to do its job.
    #
    # Pre-fix this wrote status="failed" unconditionally, with the comment
    # "so the dispatch guard refuses re-dispatch" — a dispatch concern
    # overwriting a work-outcome field. Everything downstream then read a
    # shipped subtask as failed: dependents were blocked, the override endpoint
    # discarded real artifacts, and the run reported hollow phases as done.
    #
    # Mirror to the in-memory subtask so the subsequent set_phase_status
    # (which calls save_plan with the in-memory task) doesn't write the
    # stale 'pending' status back over the disk update.
    completed_at = datetime.utcnow().isoformat()
    shipped = _has_brain_artifact(task.id, subtask.id)
    new_status = "done" if shipped else "failed"
    update_subtask(task.id, subtask.id, {
        "status": new_status,
        "review_state": "failed",
        "error": err,
        "completed_at": completed_at,
    }, config.tasks_dir)
    subtask.status = new_status
    subtask.review_state = "failed"
    subtask.error = err
    subtask.completed_at = completed_at
    # WP A4 — a spent budget is neither (subtask_budget_spent says what it is).
    if verdict != "BUDGET":
        append_log(task.id, {
            # A shipped subtask whose review could not settle is NOT a
            # permanent subtask failure — name the event for what it is so the
            # log stops asserting something the plan no longer says.
            "type": "subtask_review_unresolved" if shipped else "subtask_failed_permanently",
            "subtask": subtask.id,
            "error": err,
            "shipped_deliverable": shipped,
            "retries": int(getattr(subtask, "retries", 0) or 0),
        }, config.tasks_dir)

    if owning_phase is None:
        logger.warning(
            "[%s] Theme F: subtask %s not found on any phase — "
            "blocked_review skipped, task may still wedge",
            task.id, subtask.id,
        )
        return

    # CLOBBER GUARD — set_phase_status calls save_plan(task), which serializes
    # the FULL in-memory task (every asdict(subtask)). The work loop reloads
    # `task` from disk each iteration (engine.py: `task = load_task()`), so the
    # active_futures subtask object handed to this function is a DIFFERENT
    # instance than `task.phases[...]`; the mirror above (`subtask.status =
    # "failed"`) touches the future's object, NOT the one save_plan writes. The
    # live `task.phases` copy of this subtask was loaded BEFORE the targeted
    # update_subtask(failed) above, so it still reads 'running' — and save_plan
    # would overwrite the disk 'failed' back to 'running', orphaning the subtask
    # (running with no engine → no_subtasks_ready deadlock). Re-load from disk so
    # save_plan serializes the targeted write instead of clobbering it, and
    # re-resolve the owning phase on the fresh snapshot.
    try:
        fresh_task = load_task(task.id, config.tasks_dir)
        fresh_phase = next(
            (p for p in fresh_task.phases
             if any(st.id == subtask.id for st in p.subtasks)),
            None,
        )
        if fresh_phase is None:
            fresh_task, fresh_phase = task, owning_phase
    except Exception as exc:
        # Reload is best-effort: if disk can't be read, fall back to the
        # in-memory task. Crashing here would skip the phase flip entirely,
        # leaving phase.status != 'blocked_review' → /override-blocked-review
        # 409s, which is the dead-end this whole path exists to prevent.
        logger.warning("[%s] Theme F: clobber-guard reload failed %r — "
                       "using in-memory task", task.id, exc)
        fresh_task, fresh_phase = task, owning_phase
    try:
        set_phase_status(
            fresh_task, fresh_phase, "blocked_review", config.tasks_dir,
        )
    except Exception as exc:
        logger.warning(
            "[%s] Theme F: set_phase_status raised %r — "
            "phase still pending, /override-blocked-review will 409",
            task.id, exc,
        )

    _rounds = int(result.get("rounds", 0) or 0)
    _reason = (result.get("error") or "").strip()
    _is_infra = (verdict == "INFRA") or bool(result.get("infra_error"))
    _is_decision = verdict == "NEEDS_USER"
    _is_subagent_fail = verdict == "SUBAGENT_FAIL"
    _is_permanent = verdict == "PERMANENT"
    _is_owner_question = verdict == "OWNER_QUESTION"
    _is_budget = verdict == "BUDGET"
    # The check waits for the owner's answer to this part's own open question
    # (reviewer NEEDS_USER on an open_question) — not "the same issue N times".
    _asked = ([] if _is_infra or not _is_decision else
              [q for q in result.get("open_questions") or []
               if str(q.get("part_id")) == str(subtask.id)])
    append_log(task.id, {
        "type": "phase_blocked_review",
        "phase_id": owning_phase.id,
        "verdict": verdict,
        "subtask": subtask.id,
        "rounds": int(result.get("rounds", 0) or 0),
        "source": "session_loop",
        **({"cause": "agent_question", "question": _asked[0]["question"]} if _asked else {}),
    }, config.tasks_dir)
    # Cause-aware user surface — a transient API/server error and a reviewer
    # FAIL are DIFFERENT problems with DIFFERENT fixes, and the block must say
    # which one it is + what to do. Pre-fix both read "session-loop <verdict>
    # after N review round(s)", so an API 500 looked like a reviewer problem.
    _max = int(getattr(getattr(config, "execution", None), "max_retries", 0) or 0)
    # Coarse cause bucket → plain-language surface. The raw reviewer/error string
    # (_reason) is engineer diagnostics; it is quarantined into the gate's
    # technical_details and NEVER spliced into the sentence the user reads.
    if _is_budget:
        cause = "budget"
    elif _is_infra:
        cause = "infra"
    elif _is_permanent:
        cause = "permanent"
    elif _is_owner_question:
        cause = "owner_question"
    elif _asked:
        cause = "agent_question"
    elif _is_decision:
        cause = "decision"
    elif _is_subagent_fail:
        cause = "subagent_fail"
    else:
        cause = "reviewer"
    from okuro.orchestrator.gate_messages import exit_continue_words, humanize_gate

    _exit_class = "budget" if _is_budget else "infra" if verdict == "INFRA" else ""
    _exit_ctx: dict = {}
    if _is_budget:
        _exit_ctx = {"budget_label": result.get("budget_label") or "",
                     "deliverable": getattr(subtask, "deliverable", "") or ""}
    elif _exit_class == "infra":
        _exit_ctx = {"infra_source": "agent",
                     "clock_label": _next_session_clock(subtask, task, config)}
    _gate_msg = humanize_gate(
        "blocked_review", cause,
        {
            "phase_id": owning_phase.id,
            "subtask_id": subtask.id,
            "rounds": _rounds,
            "attempts": _max + 1,
            "raw_reason": _reason,
            # F4 — the classifier's authored reason and cause (permanent only)
            **({"permanent_cause": result.get("permanent_cause") or "",
                "plain_reason": _reason,
                # a plan change is offered only where the step may be re-planned
                "can_replan": _replan_allowed(task, subtask)} if _is_permanent else {}),
            # a failed job step: the job's OWN reason (job_step.failure_result
            # — its kind's words, never the runner's "exit 1")
            **({"plain_reason": str(result.get("plain_reason") or "")}
               if _is_subagent_fail and result.get("plain_reason") else {}),
            **({"question": _asked[0]["question"],
                "check_passed": bool(result.get("check_passed"))} if _asked else {}),
            # WP A4 — the exit cards' own words: the spent budget names the
            # budget and the drawn node's deliverable; verdict INFRA is the
            # part's OWN session failing on the AI service (handle_failure's
            # transient path), not the checker — its card says so and names
            # the clock one more try gets (cause stays "infra").
            **_exit_ctx,
        },
    )
    _message = _gate_msg.to_message()
    _options = _gate_msg.options
    append_log(task.id, {
        "type": "orchestrator_state",
        # ROCK-SOLID v5 P1.1 — healthy-but-waiting, not a failure.
        "state": "waiting",
        "label": (
            f"{_step(owning_phase.id)} blocked — "
            + ("its time budget is used up" if _is_budget
               else "transient API error" if _is_infra
               else "cannot run, not retried" if _is_permanent
               else "the AI asks you" if (_is_owner_question or _asked)
               else "the part failed" if _is_subagent_fail
               else f"reviewer {verdict}")
            + f" on {_part(subtask.id)}"
        ),
    }, config.tasks_dir)

    try:
        set_awaiting(
            task, config.tasks_dir,
            kind="blocked_review",
            message=_message,
            endpoint=(
                f"/api/tasks/{task.id}/phases/{owning_phase.id}"
                "/override-blocked-review"
            ),
            payload={
                "phase_id": owning_phase.id,
                "capped_subtasks": [subtask.id],
                "verdict": verdict,
                "cause": cause,
                "reason": _reason[:500],
                # WP A4 — an exit card's reason class and what Continue
                # costs ride in the card data (the feed words Continue with
                # it; the answer endpoint accepts continue / stop on it)
                **({"reason_class": _exit_class,
                    "continue_words": exit_continue_words(_exit_class, _exit_ctx),
                    **({"budget_label": result.get("budget_label") or "",
                        "budget_s": result.get("budget_s")} if _is_budget else {})}
                   if _exit_class else {}),
                **({"question": _asked[0]["question"], "open_questions": _asked,
                    "check_passed": bool(result.get("check_passed"))} if _asked else {}),
                # An owner question: answering it runs the part again; of the
                # step's own answers, accepting the work as it is fits.
                # the card's own recommendation (gate_messages): it follows
                # the failure class — never Retry for what Retry cannot fix
                "recommended_action": _gate_msg.recommended,
                "options": _options,
                # Structured plain-language surface for the UI: headline +
                # explanation + action + collapsed technical_details. The flat
                # `message` above stays in sync (gm.to_message()) for consumers
                # that don't read this yet.
                "presentation": _gate_msg.to_presentation(),
                "source": "session_loop",
                "rounds": _rounds,
                # Gap #1 — carry the reviewer's structured findings into the
                # blocked_review payload so the user-facing retry can build a
                # surgical worklist (dispatcher reads awaiting.payload
                # .critic_findings). Pre-fix this path wrote NO findings, so
                # retry re-ran blind and re-failed identically; the live
                # blocked task had to be hand-stamped from .activity.jsonl.
                # dispatcher_streaming stashes the last round's findings on
                # result["critic_findings"].
                "critic_findings": result.get("critic_findings") or [],
                # Same phrasing pass as the phase gate — one question the user
                # can answer, instead of the reviewer's raw finding list.
                **_brief_payload(
                    result.get("critic_findings") or [], task, [subtask.id],
                ),
            },
        )
        _emit_orchestrator_state(
            task, state="waiting",
            label=f"{_step(owning_phase.id)} blocked — needs you",
            tasks_dir=config.tasks_dir,
        )
    except Exception as exc:
        logger.warning(
            "[%s] Theme F: set_awaiting raised %r — block UI may not surface",
            task.id, exc,
        )


# R4 — the recovery ladder. Failures that say nothing about the WORK are
# retried automatically on their own budget, with backoff, before a human is
# asked: a reviewer that could not judge (re-review the existing deliverable,
# nothing regenerated), an API/transport fault, a lease refusal while another
# session still owns the subtask. Measured on task-20260927-113730: three
# reviewer faults in a row each became a human click, and Retry discarded the
# shipped work each time.
RECOVERABLE_KINDS = frozenset({"reviewer", "infra", "refused"})
RECOVERY_BUDGET = 3
RECOVERY_BACKOFF_S = (30, 120, 300)


def _failure_kind(result: dict) -> str:
    kind = str(result.get("failure_kind") or "")
    if kind:
        return kind
    # Untyped (legacy) shape of a critic infra fault.
    if result.get("infra_error") and (result.get("final_verdict") or "").upper() == "NEEDS_USER":
        return "reviewer"
    return "infra" if result.get("infra_error") else ""


def _schedule_recovery(subtask: Subtask, task: Task, result: dict,
                       config: Config, kind: str) -> bool:
    """Put the subtask back on the recovery ladder; False when exhausted."""
    attempt = int(getattr(subtask, "recovery_attempts", 0) or 0)
    if kind not in RECOVERABLE_KINDS or attempt >= RECOVERY_BUDGET:
        return False
    delay = RECOVERY_BACKOFF_S[min(attempt, len(RECOVERY_BACKOFF_S) - 1)]
    from datetime import timedelta
    not_before = (utc_now_naive() + timedelta(seconds=delay)).isoformat()
    rereview = kind == "reviewer" and _has_brain_artifact(task.id, subtask.id)
    update_subtask(task.id, subtask.id, {
        "status": "pending",
        "recovery_attempts": attempt + 1,
        "not_before": not_before,
        "rereview": rereview,
        "error": result.get("error", ""),
    }, config.tasks_dir)
    append_log(task.id, {
        "type": "subtask_recovery_scheduled",
        "subtask": subtask.id,
        "kind": kind,
        "attempt": attempt + 1,
        "budget": RECOVERY_BUDGET,
        "backoff_s": delay,
        "rereview": rereview,
    }, config.tasks_dir)
    print(f"\n[RECOVERY] {subtask.id} — {kind} fault; "
          f"{'re-review' if rereview else 're-dispatch'} in {delay}s "
          f"(attempt {attempt + 1}/{RECOVERY_BUDGET})")
    return True


def _replan_allowed(task: Task, subtask: Subtask) -> bool:
    """May the owner's "Change the plan" re-plan this step (replan.allowed)."""
    try:
        from okuro.orchestrator.replan import allowed

        return bool(allowed(task, subtask))
    except Exception:  # noqa: BLE001 — unknown: do not offer it
        return False


def _fail_permanently(subtask: Subtask, task: Task, result: dict, config: Config,
                      verdict) -> None:
    """F4 — a failure no retry can change (``okuro.jobs.failure``): end the
    subtask on THIS attempt, with the plain cause in the task log and on the
    blocked card. Pre-fix a 401 or "no acquirable variant" was retried 3×
    within seconds and then read "failed after 3 retries: exit 1"."""
    raw = str(result.get("job_error") or result.get("error") or "")
    reason = verdict.reason or raw
    print(f"\n[FAILED-PERMANENT] {subtask.id} — {verdict.cause or 'permanent'}: {reason}")
    append_log(task.id, {
        "type": "subtask_failed_fast",
        "subtask": subtask.id,
        "cause": verdict.cause,
        "reason": reason[:500],
        "attempt": int(getattr(subtask, "retries", 0) or 0) + 1,
        "error": raw[:500],
    }, config.tasks_dir)
    if verdict.cause == "auth":
        # The job unit / execute_command already filed it; the streaming
        # (bridge) dispatch path does not. Deduped against the open signal.
        from okuro.orchestrator.unattended_auth import report_login_failure
        report_login_failure()
    notify_channel("task_failed", task.id, task.description,
                   error=f"Subtask {subtask.id} cannot run: {reason}")
    _flip_phase_to_blocked_review_for_session_loop(
        subtask, task, {**result, "error": reason, "permanent_cause": verdict.cause},
        config, verdict="PERMANENT",
    )


def _put_to_owner(subtask: Subtask, task: Task, result: dict, config: Config) -> None:
    """Retries = A — end this attempt without a retry and park the step on
    the AI's question to the owner (blocked_review, cause owner_question).
    The autopilot may still accept the work (S1 = B); the question stays the
    owner's. Answering it runs the part again with the answer."""
    print(f"\n[ASKS-OWNER] {subtask.id} — reported partial; its questions are the "
          f"owner's — not retried")
    append_log(task.id, {
        "type": "subtask_asks_owner",
        "subtask": subtask.id,
        "attempt": int(getattr(subtask, "retries", 0) or 0) + 1,
        "error": str(result.get("error") or "")[:500],
    }, config.tasks_dir)
    _flip_phase_to_blocked_review_for_session_loop(
        subtask, task, result, config, verdict="OWNER_QUESTION",
    )


def _requeue_after_restart(subtask: Subtask, task: Task, result: dict,
                           config: Config) -> bool:
    """B8 (I03) — give the part back without spending a try when okuro
    restarted under it; bounded by ``lifecycle.RESTART_REQUEUE_MAX``."""
    from okuro.orchestrator import lifecycle

    # A verdict on the work, a broken plan entry or a job's own exit is not
    # something a restart causes (a job outlives restarts by design).
    if (str(result.get("failure_kind") or "") in ("job", "review_content", "config", "budget")
            or str(result.get("final_verdict") or "").upper() in ("CAP", "NEEDS_USER")):
        return False
    try:
        fresh = _plan_subtask(load_task(task.id, config.tasks_dir), subtask.id) or subtask
    except Exception:  # noqa: BLE001 — the in-memory copy is good enough
        fresh = subtask
    used = int(getattr(fresh, "restart_requeues", 0) or 0)
    if used >= lifecycle.RESTART_REQUEUE_MAX:
        return False
    started = str(getattr(fresh, "started_at", "") or getattr(subtask, "started_at", "") or "")
    why = ("engine_restart" if restart_requested
           else "api_restart" if lifecycle.api_restarted_since(config.tasks_dir, started)
           else "")
    if not why:
        return False
    update_subtask(task.id, subtask.id, {
        "status": "pending", "error": "", "restart_requeues": used + 1,
    }, config.tasks_dir)
    append_log(task.id, {
        "type": "subtask_interrupted_by_restart", "subtask": subtask.id, "cause": why,
        "error": str(result.get("error") or "")[:500], "requeue": used + 1,
        "retries": int(getattr(fresh, "retries", 0) or 0),
    }, config.tasks_dir)
    print(f"\n[RESTART] {subtask.id} broke while okuro restarted ({why}) — runs again, "
          f"no try spent ({used + 1}/{lifecycle.RESTART_REQUEUE_MAX})")
    return True


def _budget_spent(subtask: Subtask, result: dict) -> bool:
    """WP A4 — this failure is a spent wall budget: typed ``budget`` by the
    dispatcher, or a plain timeout of a budgeted subtask (its session clock
    WAS the rest of the budget)."""
    kind = str(result.get("failure_kind") or "")
    if kind == "budget":
        return True
    return kind == "timeout" and float(getattr(subtask, "wall_budget_s", 0.0) or 0.0) > 0


def _end_on_spent_budget(subtask: Subtask, task: Task, result: dict, config: Config) -> None:
    """End a step whose wall budget is spent: the budget account is stamped
    ``exhausted_at`` and the step waits for the owner on the spent-budget
    moment (blocked_review cause ``budget``, its own words): Continue gives
    exactly the same budget again and the agent resumes from where it
    stopped (api ``continue``; the dispatcher renews on the stamp); Stop
    ends the run. Never a ``timeout_cap`` question, never a retry."""
    budget_s = float(getattr(subtask, "wall_budget_s", 0.0) or 0.0)
    try:
        fresh = _plan_subtask(load_task(task.id, config.tasks_dir), subtask.id) or subtask
    except Exception:  # noqa: BLE001 — the in-memory copy is good enough
        fresh = subtask
    run = dict(getattr(fresh, "budget_run", None) or {})
    run["exhausted_at"] = utc_now_naive().isoformat()
    update_subtask(task.id, subtask.id, {"budget_run": run}, config.tasks_dir)
    from okuro.orchestrator.dispatcher_streaming import _budget_spent_words

    plain = (str(result.get("error") or "") if result.get("failure_kind") == "budget"
             else _budget_spent_words(budget_s))
    append_log(task.id, {"type": "subtask_budget_spent", "subtask": subtask.id,
                         "budget_s": budget_s, "used_s": run.get("used_s"),
                         "retries": int(getattr(subtask, "retries", 0) or 0)},
               config.tasks_dir)
    print(f"[BUDGET] {subtask.id} — {plain}; waits for the owner (Continue / Stop)")
    from okuro.orchestrator.dispatcher_streaming import _budget_label

    _flip_phase_to_blocked_review_for_session_loop(
        subtask, task, {**result, "error": plain, "budget_s": budget_s,
                        "budget_label": _budget_label(budget_s)},
        config, verdict="BUDGET")


def handle_failure(subtask: Subtask, task: Task, result: dict, config: Config):
    # PARKED ON JOB — the session ended to wait on a background job. Not a
    # failure of the work: park the subtask (no retry spent) and let the loop
    # re-dispatch it when the job settles. Past its park cap (job_park.park_cap_of) it falls
    # through to the normal ladder below. See orchestrator/job_park.py.
    from okuro.orchestrator import job_park
    if result.get("failure_kind") == job_park.FAILURE_KIND:
        info = result.get("parked_on_job") or {}
        if job_park.park(task.id, subtask, info, result.get("output", ""), config.tasks_dir):
            print(f"\n[PARKED-ON-JOB] {subtask.id} — waiting for job {info.get('job_id')} "
                  f"({info.get('source')}); retries stay at {subtask.retries}")
            return
        # the real count (WP A4: the cap is per node — job_park.park_cap_of)
        _nth = int(getattr(subtask, "park_count", 0) or 0) + 1
        result = {**result, "failure_kind": "no_deliverable",
                  "error": (f"subagent parked on job {info.get('job_id')} for the "
                            f"{_nth}th time without writing an artifact")}

    # B8 (I03) — a part that broke while okuro restarted under it (this engine
    # is leaving for new code, or the API that serves its tools came back up
    # during the attempt) did not fail on its merits: it runs again and the try
    # does not count. MEASURED 005040: a deploy killed a running part, it was
    # counted as retry 2 and the successor parked at the cap.
    if _requeue_after_restart(subtask, task, result, config):
        return

    # F4 — a PERMANENT failure (bad login, nothing to download, invalid args,
    # licence / consent refused) is not retried: retrying runs the same thing
    # into the same wall. One classification point: okuro.jobs.failure. A
    # session-loop CAP / NEEDS_USER verdict keeps its own route below.
    if ((result.get("final_verdict") or "").upper() not in {"CAP", "NEEDS_USER"}
            and not _budget_spent(subtask, result)):
        from okuro.jobs.failure import classify_result
        _perm = classify_result(result)
        if _perm.permanent:
            _fail_permanently(subtask, task, result, config, _perm)
            return

    # R4 — recover automatically first when the failure is not about the work.
    if _schedule_recovery(subtask, task, result, config, _failure_kind(result)):
        return

    # R2 — the review verdict is a typed outcome and is honoured FIRST. The
    # kill-after-ship recovery below used to run before it and infer success
    # from brain rows, so a CAPPED review whose subagent had written
    # outcome=success was marked done and the reviewer's verdict dropped.
    # Theme F — session-loop terminal verdict (CAP / NEEDS_USER)
    # short-circuits the retry ladder and routes straight to
    # blocked_review. The subagent already declared "this is as far as
    # the session-loop can get" — spinning up retries-then-fail wastes
    # the budget and leaves phase.status='pending' while task.status
    # flips to blocked, breaking the /override-blocked-review contract
    # (which requires phase.status='blocked_review' first).
    final_verdict = (result.get("final_verdict") or "").upper()
    # Owner decision A — a part that ends here (not through _finalize_subtask)
    # may still have asked the owner something in its handover. Idempotent.
    _record_owner_questions(task, subtask, config)
    if final_verdict in {"CAP", "NEEDS_USER"}:
        print(f"\n[FAILED] {subtask.id} - {result['error']}")
        _flip_phase_to_blocked_review_for_session_loop(
            subtask, task, result, config, verdict=final_verdict,
        )
        return

    # Wave-6 G16 — kill-after-ship recovery. The subagent may have shipped
    # both streams just before the harness killed it (timeout, SIGKILL,
    # post-finalize-but-before-exit-code-0). Pre-fix every such case
    # spent a full retry cycle re-doing already-shipped work, then
    # supersede-on-conflict (G13) deduped silently. Now: detect the case
    # and mark done with an explanatory note instead.
    try:
        ks_brain_ok = _has_brain_artifact(task.id, subtask.id)
        ks_handover_ok, ks_outcome, _ks_brief = _read_handover_outcome(
            task.id, subtask.id,
        )
        if ks_brain_ok and ks_handover_ok and ks_outcome == "success":
            note = (
                f"Subagent self-reported failure ({result.get('error', '?')[:160]}) "
                "but BOTH Stream A and Stream B are present with outcome=success. "
                "Marking done — subagent shipped before the harness killed it (G16)."
            )
            print(f"\n[KILL-AFTER-SHIP] {subtask.id} — {note[:120]}…")
            update_subtask(task.id, subtask.id, {
                "status": "done",
                "completed_at": datetime.utcnow().isoformat(),
                "duration": result.get("duration", 0.0),
                "cli_used": result.get("cli", ""),
                "model_used": result.get("model", ""),
                "output_summary": (result.get("output", "") or "")[:500],
                "error": "",
            }, config.tasks_dir)
            append_log(task.id, {
                "type": "subtask_kill_after_ship",
                "subtask": subtask.id,
                "original_error": result.get("error", "")[:500],
                "note": "marked done; both streams present with outcome=success",
            }, config.tasks_dir)
            return
    except Exception as exc:
        logger.warning("[%s] G16 kill-after-ship check raised %r — falling through to retry",
                        subtask.id, exc)

    print(f"\n[FAILED] {subtask.id} - {result['error']}")

    # WP A4 — a drawn node's wall budget is spent: no retry (nothing is
    # left to run on) and no timeout question — the step ends as a failure
    # with its plain cause, and the owner's Retry starts a fresh budget.
    if _budget_spent(subtask, result):
        _end_on_spent_budget(subtask, task, result, config)
        return

    # Retry invariant (single source of truth — see state.get_ready_subtasks
    # and deliberation.is_dispatchable): a subtask gets ``max_retries``
    # CORRECTION attempts after its first run = ``max_retries + 1`` total
    # attempts. ``retries`` is 0 on the first run and incremented on each
    # FAIL. handle_failure resets to ``pending`` while ``retries <
    # max_retries`` (so the last reset is to ``retries == max_retries``);
    # the scheduler dispatches that final attempt (it allows
    # ``retries <= max_retries``) and the NEXT failure lands here with
    # ``retries == max_retries`` → the cap branch fires and escalates.
    if subtask.retries < config.execution.max_retries:
        print(f"[RETRY] Attempt {subtask.retries + 1}/{config.execution.max_retries}")
        # P1 — CARRY the last round's critic findings into the next dispatch so
        # the retry VERIFIES against them (surgical fix) instead of re-hunting
        # from scratch (audit defect #2 — the non-convergence root). Pre-fix this
        # reset wrote only {status,retries,error}, dropping review_findings, so
        # the re-dispatch re-seeded prev_findings=[] (dispatcher_streaming.py:409)
        # → verification_block='' → a fresh adversarial pass each round → the
        # observed 2→5 load_bearing climb. The session loop already surfaces the
        # freshest finding set as result["critic_findings"] (dispatcher_streaming
        # .py:903). Persist it (only when non-empty — an empty set must PRESERVE
        # any worklist already stamped, never blank it, matching _retry_reset_phase).
        _patch = {
            "status": "pending",
            "retries": subtask.retries + 1,
            "error": result["error"],
        }
        _carry_findings = list(result.get("critic_findings") or [])
        if _carry_findings:
            _patch["review_findings"] = _carry_findings
        update_subtask(task.id, subtask.id, _patch, config.tasks_dir)
        return

    # ------------------------------------------------------------------
    # Retries-cap branch — timeout cause routes to ``timeout_cap``
    # awaiting; non-timeout causes route to permanent-fail + cascade-skip
    # as before. Pre-fix every retries-cap hit went silently to the
    # permanent-fail path even when the cause was "subagent needed a
    # longer wall clock" — the user had no surface to extend, retry,
    # mark done, or skip.
    # ------------------------------------------------------------------
    raw_err = (result.get("error") or "")
    # R2 — route on the typed failure kind the dispatcher set at source. The
    # substring guess survives only for untyped (legacy) results, and never
    # overrides an explicit infra flag: "504 Gateway Timeout" is an API fault,
    # not a subagent that needed a longer wall clock.
    kind = str(result.get("failure_kind") or "")
    if kind:
        is_timeout = kind == "timeout"
    else:
        is_timeout = not result.get("infra_error") and (
            raw_err.startswith("Timed out")
            or "timeout" in raw_err.lower()
            or "timed out" in raw_err.lower()
        )
    if is_timeout:
        # The wall clock that actually ran, so the card says "timed out N× at
        # Ms" honestly — dispatcher_streaming reports it. The legacy ladder's
        # budget is the fallback only for results that do not carry one.
        timeout_budget = result.get("wall_clock_s")
        if not timeout_budget:
            try:
                from okuro.orchestrator.dispatcher import _wall_clock_seconds
                timeout_budget = _wall_clock_seconds(subtask.role or "", subtask.retries)
            except Exception:
                timeout_budget = getattr(config.execution, "subtask_timeout", 600)
        attempts = config.execution.max_retries + 1
        from okuro.orchestrator.gate_messages import humanize_gate as _hg
        _gm = _hg("timeout_cap", "", {
            "phase_id": getattr(subtask, "phase_id", "?"),
            "subtask_id": subtask.id,
            "seconds": int(timeout_budget),
            "raw_reason": f"{subtask.role} timed out {attempts}x at {timeout_budget}s",
        })
        message = _gm.to_message()
        # F2 autopilot — auto-resolve the timeout cap in-process; else park.
        if _autopilot_resolve_timeout_cap(
            task, config, subtask, int(timeout_budget), raw_err,
        ):
            return
        try:
            from okuro.orchestrator.state import set_awaiting as _set_awaiting
            _set_awaiting(
                task, config.tasks_dir,
                kind="timeout_cap",
                message=message,
                endpoint=(
                    f"/api/tasks/{task.id}/subtasks/{subtask.id}/timeout-cap-resolve"
                ),
                payload={
                    "subtask_id": subtask.id,
                    "role": subtask.role,
                    "retries": subtask.retries,
                    "max_retries": config.execution.max_retries,
                    "last_timeout_s": int(timeout_budget),
                    "last_error": raw_err[:500],
                    "options": ["extend_and_retry", "mark_done", "skip", "permanent_fail"],
                    "presentation": _gm.to_presentation(),
                },
            )
        except Exception as exc:
            logger.warning("timeout_cap set_awaiting failed: %r", exc)
        append_log(task.id, {
            "type": "subtask_timeout_cap",
            "subtask": subtask.id,
            "role": subtask.role,
            "retries": subtask.retries,
            "max_retries": config.execution.max_retries,
            "last_timeout_s": int(timeout_budget),
            "error": raw_err[:500],
        }, config.tasks_dir)
        try:
            _emit_orchestrator_state(
                task, state="waiting",
                label=f"{_part(subtask.id).capitalize()} timed out — needs you",
                tasks_dir=config.tasks_dir,
            )
        except Exception as exc:
            logger.warning("timeout_cap orchestrator_state emit failed: %r", exc)
        print(
            f"\n[TIMEOUT-CAP] {subtask.id} hit retries cap on timeouts — "
            f"user resolution required."
        )
        # DO NOT mark status=failed. The subtask stays pending; C5
        # dispatch guard refuses re-dispatch because awaiting.kind is in
        # _HALT_AWAITING_KINDS. User decision via the resolve endpoint
        # picks the next state.
        return

    # Transient infra / API errors (server-side 5xx, overloaded, rate-limit)
    # must NOT permanent-fail + cascade-skip a whole subtree over a server
    # blip. Park the owning phase in blocked_review (recoverable via
    # /override-blocked-review action=retry) so the work resumes when the API
    # is healthy. Mirrors the Critic-stage infra_error contract + the
    # timeout_cap recoverable routing above. (task-20260616: subtask 2.1 died
    # 3x on "API Error: 500 Internal server error" and cascade-blocked the task.)
    is_infra = (
        kind == "infra" or bool(result.get("infra_error"))
        or (not kind and is_transient_infra_error(raw_err))
    )
    if is_infra:
        print(
            f"[INFRA-CAP] {subtask.id} — transient infra/API error after "
            f"{config.execution.max_retries + 1} attempts; phase → "
            f"blocked_review (recoverable, no cascade-skip)"
        )
        _flip_phase_to_blocked_review_for_session_loop(
            subtask, task, result, config, verdict="INFRA",
        )
        return

    print(f"[MAX RETRIES] {subtask.id} failed after {config.execution.max_retries} attempts")
    update_subtask(task.id, subtask.id, {
        "status": "failed",
        "error": result["error"],
        "completed_at": datetime.utcnow().isoformat(),
    }, config.tasks_dir)
    notify_channel("task_failed", task.id, task.description,
                   error=f"Subtask {subtask.id} failed after {config.execution.max_retries} retries: {result['error']}")

    # Dependents are NOT written to disk here. `failed` is in FINISHED_STATUSES
    # (not SATISFIED_STATUSES), so the phase barrier and completion check clear
    # while dependency resolution still refuses — the dependents simply stay
    # `pending` and are reported blocked via state.blocked_upstream_ids, which
    # is re-derived every loop. Retrying this subtask green therefore revives
    # the whole subtree with no revive step to forget.
    #
    # This replaces Wave-2 G4 cascade-skip (+ its fallback sweep), which wrote
    # `skipped` onto every transitive dependent. That write was permanent:
    # nothing reverted it when the trigger was retried successfully, so one
    # transient failure silently killed every later phase for the rest of the
    # run (task-20260724-110216 — 4.3 failed, was retried green, and phases
    # 5-6 stayed skipped anyway).
    blocked_now = blocked_upstream_ids(load_task(task.id, config.tasks_dir))
    if blocked_now:
        print(
            f"[BLOCKED-UPSTREAM] {len(blocked_now)} dependent subtask(s) "
            f"held pending behind {subtask.id}: {', '.join(sorted(blocked_now))}"
        )
        append_log(task.id, {
            "type": "subtasks_blocked_upstream",
            "trigger": subtask.id,
            "blocked_count": len(blocked_now),
            "blocked_ids": sorted(blocked_now),
            "note": "derived, not persisted — retrying the trigger revives these",
        }, config.tasks_dir)

    # P0 — a plain permanent content/subagent failure previously left the
    # owning phase `pending` with a `failed` subtask: is_task_complete blocks
    # forever (failed ∉ TERMINAL_STATUSES) and the engine's no-ready fallback
    # parked the task in waiting_user behind an /override-blocked-review CTA
    # that 409'd (the raw error carries no review-cap marker). The task wedged
    # non-terminal with no working CTA (task-20260618-175644 class). Escalate
    # the owning phase to blocked_review so the user is HONESTLY asked: Retry
    # the failed subtask, or Override to accept the failure and continue. Both
    # the override and retry endpoints resolve a blocked_review phase, and
    # _override_accept_capped_subtasks now terminalizes the failed subtask so
    # the task can finish.
    _flip_phase_to_blocked_review_for_session_loop(
        subtask, task, result, config, verdict="SUBAGENT_FAIL",
    )


def print_plan(task: Task):
    print("=" * 70)
    print("TASK PLAN")
    print("=" * 70)
    print(f"Task: {task.description}")
    print(f"Status: {task.status}")
    print()

    for phase in task.phases:
        print(f"PHASE {phase.id}: {phase.name}")
        print("-" * 70)
        for subtask in phase.subtasks:
            icons = {"done": "[v]", "running": "[>]", "failed": "[x]", "skipped": "[-]"}
            icon = icons.get(subtask.status, "[ ]")
            deps = f" (depends: {', '.join(subtask.dependencies)})" if subtask.dependencies else ""
            print(f"  {icon} {subtask.id:<6} {subtask.role:<20} | {subtask.description}{deps}")
            print(f"           Risk: {subtask.risk:<4} | Complexity: {subtask.complexity}")
        print()
    print("=" * 70)


def print_summary(task: Task, duration: float, config: Config):
    done_count = sum(1 for p in task.phases for st in p.subtasks if st.status == "done")
    failed_count = sum(1 for p in task.phases for st in p.subtasks if st.status == "failed")
    skipped_count = sum(1 for p in task.phases for st in p.subtasks if st.status == "skipped")

    print()
    print("=" * 70)
    print("TASK SUMMARY")
    print("=" * 70)
    print(f"Task: {task.description}")
    print(f"Status: {task.status}")
    print(f"Duration: {format_duration(duration)}")
    print()
    print(f"Subtasks: {done_count} done, {failed_count} failed, {skipped_count} skipped")
    print()
    print(f"Artifacts: {config.tasks_dir / task.id / 'artifacts'}")
    print(f"Task Directory: {config.tasks_dir / task.id}")
    print("=" * 70)


def _generate_continuation_suggestions(task: Task, config: Config):
    """Generate 3 structured next-step suggestions via workforce-reviewer role.

    Delegates to ``orchestrator.suggestions.generate_continuation_suggestions``
    so the on-demand ``POST /api/tasks/{id}/suggest`` endpoint produces the
    same output shape with the same prompt. Role prompt + output schema
    live in the ``workforce-reviewer`` role row and are editable without a
    code change.
    """
    try:
        from okuro.orchestrator.suggestions import (
            generate_continuation_suggestions as _gen,
        )

        artifacts_dir = config.tasks_dir / task.id / "artifacts"
        suggestions = _gen(
            task_id=task.id,
            task_description=task.description,
            phase_count=len(task.phases),
            artifacts_dir=artifacts_dir,
            config=config,
        )

        if suggestions:
            # R7 — locked + atomic (was an unlocked fixed-name .tmp rename).
            from okuro.orchestrator.state import update_task_fields
            update_task_fields(task.id, config.tasks_dir,
                               {"continuation_suggestions": suggestions})
            task.continuation_suggestions = list(suggestions)

            print(f"\n[SUGGEST] {len(suggestions)} continuation suggestion(s)")
            for s in suggestions:
                print(f"  [{s['category']}] {s['suggestion_text'][:80]}")
            # P3.1 — state_change, not telemetry: this row is the only
            # signal that the next-steps panel has something to show.
            from okuro.orchestrator.state import emit_event as _emit
            _emit(task.id, "continuation_suggested", {
                "count": len(suggestions),
                "suggestions": [s["suggestion_text"] for s in suggestions],
            }, config.tasks_dir)

    except Exception as e:
        logger.warning(f"Failed to generate continuation suggestions: {e}")


def list_tasks(config: Config):
    tasks_dir = config.tasks_dir
    if not tasks_dir.exists():
        print(f"No tasks directory found at: {tasks_dir}")
        return

    task_dirs = [d for d in tasks_dir.iterdir() if d.is_dir() and d.name.startswith("task-")]
    if not task_dirs:
        print("No tasks found.")
        return

    print("=" * 70)
    print("EXISTING TASKS")
    print("=" * 70)
    print()

    task_dirs.sort(reverse=True)
    for task_dir in task_dirs:
        try:
            task = load_task(task_dir.name, tasks_dir)
            total = sum(len(p.subtasks) for p in task.phases)
            done = sum(1 for p in task.phases for st in p.subtasks if st.status == "done")
            print(f"ID: {task.id}")
            print(f"Description: {task.description}")
            print(f"Status: {task.status}")
            print(f"Progress: {done}/{total} subtasks")
            print(f"Created: {task.created_at}")
            print()
        except Exception as e:
            print(f"ID: {task_dir.name}")
            print(f"Error: Failed to load task - {e}")
            print()

    print("=" * 70)


def update_task_status(task: Task, tasks_dir: Path):
    """Retired writer — thin compatibility wrapper around ``save_task_meta``.

    Pre-fix (Gate 2 §C1 violation root): this function read task.yaml
    from disk, merged the small set of fields it knew about, and wrote
    back — silently preserving every unknown key including stale
    ``awaiting``. That carried the D6 / RC3 bug: engine cleared
    ``task.awaiting = None`` in memory and flipped ``task.status =
    "active"``, but the disk retained the awaiting block because this
    writer never serialized it. FE saw "WAITING ON YOU header + agent
    activity".

    Post-fix: every call delegates to ``save_task_meta`` — the canonical
    closed-schema writer that takes the shared task-dir lock and
    serializes the FULL in-memory ``Task`` (awaiting included). Callers
    that previously did ``task.status = X; update_task_status(task, ...)``
    keep working unchanged; the silent-key-preservation behaviour is
    structurally removed, not patched.

    The ``status_changed`` log event is still appended so subscribers
    that gated on this writer don't regress.
    """
    from okuro.orchestrator.state import save_task_meta

    save_task_meta(task, tasks_dir)
    append_log(task.id, {"type": "status_changed", "status": task.status}, tasks_dir)


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f}s"
    elif seconds < 3600:
        return f"{int(seconds // 60)}m {int(seconds % 60)}s"
    else:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        return f"{h}h {m}m {s}s"


# ── Brain integration (direct imports, no subprocess) ──────────────────────


def _brain_session_start(task_id: str, description: str, cli_short: str = "cc") -> Optional[str]:
    """Register orchestrator as an active session."""
    try:
        from okuro.telemetry.logger import write_bootstrap_marker
        session_id = write_bootstrap_marker(
            provider=f"orchestrator({cli_short})",
            task_hint=description[:100],
        )
        return session_id
    except Exception as e:
        logger.warning(f"Failed to start brain session for {task_id}: {e}")
        return None


def _brain_session_end(session_id: Optional[str], task=None):
    """End brain session with tool ratings derived from subtask outcomes."""
    if not session_id:
        return
    try:
        from okuro.telemetry.logger import mark_session_reported
        mark_session_reported()
    except Exception as e:
        logger.warning(f"Failed to end brain session {session_id}: {e}")


def _log_to_brain(task, subtask, result):
    """Log subtask completion to sense for cross-session memory."""
    try:
        from okuro.sense.progress import log_progress
        log_progress(
            project="orchestrator",
            status="implementing",
            summary=f"{subtask.id} ({subtask.role}/{result.get('model', '?')}): {subtask.description[:80]}",
            files_touched=list(result.get("files", [])),
        )
    except Exception as e:
        logger.warning(f"Failed to log to brain for {subtask.id}: {e}")


def _harvest_learnings(task, config: Config):
    """Post-task knowledge harvest via okuro.sense.memory."""
    if not config.sense.enabled or not config.sense.harvest:
        return

    try:
        from okuro.sense.memory import read_memory, write_memory

        raw = read_memory(project="orchestrator", limit=20)
        if not raw:
            return

        # Extract learnings from memory results
        learnings = []
        entries = raw if isinstance(raw, list) else []
        for entry in entries:
            content = entry.get("content", "") if isinstance(entry, dict) else str(entry)
            for marker in ("gotcha:", "convention:", "learning:", "decision:"):
                if marker in content.lower():
                    learnings.append(content)
                    break

        if not learnings:
            return

        roles_used = set()
        for phase in task.phases:
            for st in phase.subtasks:
                if st.status == "done" and st.role:
                    roles_used.add(st.role)

        for role in roles_used:
            written = 0
            for learning in learnings:
                topic = "learning"
                lower = learning.lower()
                if "gotcha:" in lower:
                    topic = "gotcha"
                elif "convention:" in lower:
                    topic = "convention"
                elif "decision:" in lower:
                    topic = "decision"

                try:
                    write_memory(
                        topic=topic,
                        content=learning,
                        project="orchestrator",
                        role=role,
                    )
                    written += 1
                except Exception as e:
                    logger.warning(f"write_memory failed for role {role}: {e}")
            if written:
                logger.info(f"Harvested {written} learnings for role {role}")

    except Exception as e:
        logger.warning(f"Knowledge harvest failed for {task.id}: {e}")




if __name__ == "__main__":
    try:
        import setproctitle
        setproctitle.setproctitle("okuro-orchestrator")
    except ImportError:
        pass
    main()
