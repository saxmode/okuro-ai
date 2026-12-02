# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Okuro Orchestrator State Management
# index:
#   imports
#   imports
#   def _index_task_artifacts
#   def _atomic_write
#   class Subtask
#   class Phase
#   class Assignment
#   class DAGNode
#   class DAGEdge
#   class DAGGraph
#   class Deliberation
#   class Task
#   def create_task
#   def save_plan
#   def _serialize_graph
#   def _deserialize_graph
#   def load_task
#   def update_node
#   def save_task_meta
#   def update_subtask
#   def get_next_subtask
#   def get_ready_subtasks
#   def plan_dispatch
#   def is_phase_complete
#   def phase_closable | close_finished_phases | repair_unclosed_phases
#   def is_task_complete
#   def apply_supersedes
#   def append_log
#   def rename_task
#   def append_phases
#   def pending_replans | open_replans | held_by_signal | phase_settled | replace_remaining |
#       settle_replans (re-plan primitive)
#   def save_artifact
#   def validate_and_warn
# AGENT_HEADER_END -->
"""
Okuro Orchestrator State Management

File-based task state with human-readable YAML/JSONL formats.
Every state change is logged for full auditability.
"""

from dataclasses import dataclass, field, asdict, fields, replace
from pathlib import Path
from typing import Optional
from datetime import datetime
from okuro.clock import utc_now_naive
try:
    import fcntl  # POSIX (Linux, macOS)
except ImportError:  # Windows — no file locking, single-writer assumption
    fcntl = None
import copy
import logging
import os
import tempfile
import yaml
import json

from okuro.orchestrator.validation import _validate_status_write
from okuro.orchestrator.yamlfast import FastLoader, yload

logger = logging.getLogger("okuro.orchestrator.state")

# libyaml-backed loader — identical SafeLoader semantics, measured 13x faster
# on this corpus (673 task.yaml/plan.yaml, 4.78 MB: 2.59s pure-python vs
# 0.20s C). load_task() is the hottest reader in the process — the doctor's
# artifact check, /api/active-roles and the task-list endpoint all funnel
# through it once per task directory, and N grows by at least one dir a day
# forever. The definition lives in orchestrator/yamlfast.py so there is one
# loader for the package, not a constant copied per module; the local names
# stay so existing call sites and the equivalence test read unchanged.
_FastLoader = FastLoader
_yload = yload


_VALIDATION_WARNING_SEEN: dict[str, set[str]] = {}


# ---------------------------------------------------------------------------
# C7 — Typed event primitive + closed allowlist.
#
# Every emitter that writes to ``log.jsonl`` and changes consumer-visible
# state goes through ``emit_event(..., pool="state_change")``. Telemetry-only
# log lines (engine_version, verify_passed, gap, ...) declare pool="telemetry".
#
# At module import time we lazily fetch the literal ``_STATE_CHANGE_EVENTS``
# frozenset from api/main.py (the test harness extracts the literal by regex
# at that exact site, so it has to stay literal there). We then enforce that
# every state-change emission targets an event type listed in the allowlist
# — a developer that adds a new emitter without registering it gets a
# ``ValueError`` instead of a silent FE invalidation hole.
#
# Closes Gate 2 §C7 (V4 + D15) by construction.
# ---------------------------------------------------------------------------

# Events that are written to log.jsonl but intentionally NOT a state-change
# (engine/internal telemetry). Must match the test harness's hardcoded
# exemption set so adding to one without the other is a loud failure.
TELEMETRY_ONLY_EVENTS: frozenset[str] = frozenset({
    "engine_version", "compression_emitted",
    "verify_passed", "verify_failed",
    "reconciler_discrepancy",
    "subtasks_blocked_upstream",  # derived observability, not a state change
    "project_path_auto_inferred",
    "capabilities_harvested",
    "orchestrator_state",  # routed to /ws/activity, not state pool
    "gap",  # M2 producer-event trace
    # M3 reviewer activity markers — engine writes one row per real
    # subtask into .activity.jsonl when a phase enters / exits review.
    # They feed the per-subtask activity panel only (no state mutation,
    # no log.jsonl emit, no snapshot invalidation). Listed here so the
    # C7 source-scan invariant counts them as telemetry, not silent state.
    "review_starting", "review_complete",
})

_STATE_CHANGE_EVENTS_CACHE: Optional[frozenset[str]] = None


def _load_state_change_allowlist() -> frozenset[str]:
    """Lazily import the allowlist literal from api/main.py.

    api/main.py owns the literal frozenset surface because the Gate 4 test
    extracts it by regex from that exact file. state.py imports it here so
    runtime enforcement and the test contract share a single source.
    """
    global _STATE_CHANGE_EVENTS_CACHE
    if _STATE_CHANGE_EVENTS_CACHE is not None:
        return _STATE_CHANGE_EVENTS_CACHE
    try:
        from okuro.orchestrator.api.main import _STATE_CHANGE_EVENTS as allowlist
    except Exception as exc:  # pragma: no cover — import-order edge case
        logger.warning("could not load _STATE_CHANGE_EVENTS allowlist: %r", exc)
        return frozenset()
    _STATE_CHANGE_EVENTS_CACHE = frozenset(allowlist)
    return _STATE_CHANGE_EVENTS_CACHE


def emit_event(
    task_id: str,
    event_type: str,
    payload: dict,
    tasks_dir: Path,
    *,
    pool: str = "state_change",
):
    """Single primitive for every log.jsonl write.

    pool="state_change" — event must be in api/main.py _STATE_CHANGE_EVENTS;
    pool="telemetry"    — event must be in TELEMETRY_ONLY_EVENTS;
    pool="activity"     — event is intended for /ws/activity broadcasts only.

    The literal frozenset in api/main.py is the closed allowlist. Adding a
    new emitter without listing its type in the allowlist (or the telemetry
    set above) raises ValueError at call time.
    """
    if pool == "state_change":
        allowlist = _load_state_change_allowlist()
        if allowlist and event_type not in allowlist:
            raise ValueError(
                f"emit_event: '{event_type}' is not in _STATE_CHANGE_EVENTS allowlist. "
                f"Add it to api/main.py:_STATE_CHANGE_EVENTS or use pool='telemetry'."
            )
    elif pool == "telemetry":
        if event_type not in TELEMETRY_ONLY_EVENTS:
            raise ValueError(
                f"emit_event: telemetry event '{event_type}' must be listed in "
                f"state.TELEMETRY_ONLY_EVENTS."
            )
    elif pool != "activity":
        raise ValueError(f"emit_event: unknown pool {pool!r}")

    record = dict(payload or {})
    record["type"] = event_type
    append_log(task_id, record, tasks_dir)

    # C9 — invalidate the cached snapshot on every state-change emission.
    # The C9 invariant is: snapshot is cached, invalidated only on a
    # consumer-visible mutation. Telemetry-only events do NOT invalidate.
    # Lazy import dodges the state.py ↔ state_reader.py circular dep.
    if pool == "state_change":
        try:
            from okuro.orchestrator.api.state_reader import invalidate_snapshot_cache
            invalidate_snapshot_cache(task_id)
        except Exception as exc:  # pragma: no cover — import-order edge case
            logger.debug("snapshot cache invalidation skipped: %r", exc)


def set_phase_status(task, phase, new_status: str, tasks_dir: Path):
    """Canonical writer for ``phase.status``.

    Closes the silent phase-transition class (Gate 2 §C7 — engine.py:705 /
    2064 / 2535). The status flip is paired atomically with a
    ``phase_status_changed`` event so any FE consumer that gates on the
    allowlist sees every phase transition.

    Note: ``save_plan`` itself also diffs the on-disk plan and emits
    ``phase_status_changed`` for any phase whose status changed since the
    last serialize — that catches direct ``phase.status = X; save_plan(...)``
    paths that didn't migrate to this helper yet.
    """
    _validate_status_write("phase", new_status)
    phase.status = new_status
    save_plan(task, tasks_dir)


def _index_task_artifacts(
    task_path: Path,
    task_id: str = "",
    tasks_dir: Optional[Path] = None,
):
    """Trigger cortex indexing for a task's artifacts folder.

    Indexes all code files so follow-up subtask agents can discover
    prior work via cortex search. Runs in a background process.

    Wave-6 G14: stderr is now captured to ``{task_path}/.cortex-index.log``
    instead of being silently dropped to DEVNULL. Pre-fix every cortex
    re-index failure was invisible — cortex never re-indexed → next
    subagent's cortex_search_code returned nothing for fresh artifacts.
    Now operators can ``tail .cortex-index.log`` and the sentinel can
    flag stale logs.

    C12 — Gate 2 §C12. Pre-fix, any exception inside this function was
    swallowed with a ``logger.warning`` only; the engine continued and
    the next reviewer pass ran against a partial cortex index. The
    silent-fallback site is now closed by construction: when
    ``task_id`` + ``tasks_dir`` are supplied (the canonical caller
    :func:`save_artifact` does this) any exception is routed through
    the C7 typed-event primitive as ``cortex_index_failed`` so FE
    caches invalidate and operators see the failure without tailing
    ``.cortex-index.log``. The engine still continues — degraded
    indexing is not a halt condition — but it is observable.
    """
    artifacts_dir = task_path / "artifacts"
    if not artifacts_dir.exists():
        return
    try:
        import subprocess
        import sys

        script = (
            "import os; "
            "from pathlib import Path; "
            "from okuro.cortex.vectorstore import VectorStore, VectorConfig; "
            "c = VectorConfig(); "
            "s = VectorStore(c); "
            f"arts = Path('{artifacts_dir}'); "
            "EXTS = {'.md','.ts','.tsx','.py','.yaml','.yml','.json','.css','.prisma','.toml','.sh'}; "
            "SKIP = {'node_modules','.next','__pycache__','.git','.pnpm','dist','.turbo'}; "
            "count = 0; "
            "for dirpath, dirnames, filenames in os.walk(arts): "
            "    dirnames[:] = [d for d in dirnames if d not in SKIP]; "
            "    for fn in filenames: "
            "        if count >= 200: break\n"
            "        fp = Path(dirpath) / fn; "
            "        if fp.suffix in EXTS: "
            "            try: s.index_file(fp, force=True); count += 1\n"
            "            except Exception as ie: print('INDEX_FAIL', fp, ie)\n"
        )
        # Wave-6 G14 — open a log file in append mode so a long-running
        # task accumulates history; rotate is the operator's problem.
        log_path = task_path / ".cortex-index.log"
        try:
            log_handle = open(log_path, "ab")
        except OSError:
            log_handle = subprocess.DEVNULL
        subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        logger.info(f"cortex index triggered for {artifacts_dir} → {log_path}")
    except Exception as e:
        logger.warning(f"cortex index failed for {artifacts_dir}: {e}")
        # C12 — surface the failure as a state-change event so the FE
        # cache invalidates and operators see the failure live. Only
        # fires when the caller supplied task_id + tasks_dir; legacy
        # callers without those keep the historical log-only behaviour
        # (no regression). Any second-order failure inside emit_event
        # itself (e.g. log.jsonl lock contention) is demoted to a
        # ``logger.debug`` so the original cortex error stays the
        # dominant signal.
        if task_id and tasks_dir is not None:
            try:
                emit_event(
                    task_id,
                    "cortex_index_failed",
                    {"reason": str(e), "artifacts_dir": str(artifacts_dir)},
                    tasks_dir,
                    pool="state_change",
                )
            except Exception as emit_exc:  # pragma: no cover — defence in depth
                logger.debug(
                    "cortex_index_failed emit dropped for %s: %r",
                    task_id, emit_exc,
                )


def _atomic_write(path: Path, content: str):
    """Write to a temp file, fsync, then atomic rename.

    Umbrella audit fix #5 — pre-fix used ``path.with_suffix('.tmp')`` so
    concurrent writers on the same target (two engine threads finalizing
    sibling subtasks, or engine + reconciler) raced on the SAME temp
    path. Whichever ``tmp.rename(path)`` lost the race silently clobbered
    the winner. No fsync meant a crash between write and rename could
    leave a zero-byte ``.tmp`` next to a missing target.

    Post-fix uses ``tempfile.NamedTemporaryFile`` (unique name per
    writer) + explicit ``flush + fsync`` (durable on disk) +
    ``os.replace`` (atomic POSIX rename). Each writer gets its own
    temp file, so concurrent writes serialize cleanly via the
    final ``os.replace`` step.
    """
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    # delete=False so we can rename after closing; the temp file lives
    # in the same directory as the target so os.replace stays
    # cross-filesystem-safe.
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp_path = tmp.name
    try:
        os.replace(tmp_path, path)
    except Exception:
        # Best-effort cleanup of the orphan temp on rename failure.
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def atomic_dump_yaml(path: "Path", data, **dump_kwargs) -> None:
    """Atomically serialize ``data`` to ``path`` as YAML (tmp + fsync +
    os.replace via ``_atomic_write``).

    Use for EVERY task.yaml / plan.yaml write. A plain ``open(path, "w")``
    truncates the target to 0 bytes BEFORE the new content lands; a crash or
    SIGTERM (e.g. a service restart) in that window leaves an empty canonical
    state file, which bricks the task — ``load_task`` then reads ``None`` and
    raises ``'NoneType' object is not subscriptable`` on every poll. This
    helper makes the write all-or-nothing so the old file survives a failed
    write. Public mirror of ``_atomic_write`` for callers outside this module.
    """
    _atomic_write(path, yaml.dump(data, **dump_kwargs))


# ---------------------------------------------------------------------------
# C1 — Single locked writer per task directory.
#
# Pre-fix: task.yaml had 6+ unlocked writers (save_task_meta /
# update_task_status / set_awaiting / clear_awaiting / set_task_status /
# _reconcile_task_state / scattered API endpoints). Concurrent
# read-modify-write cycles raced; update_task_status silently preserved
# unknown keys (including stale ``awaiting``) — the D6 / RC3 root.
#
# Post-fix: the shared ``.plan.lock`` cohort is extended to cover task.yaml
# writes too — one lock per task directory protecting both YAML files.
# Every task.yaml writer goes through ``save_task_meta`` (the canonical
# closed-schema writer), which acquires this lock around its read-modify-
# write cycle. ``update_task_status`` is now a thin compatibility wrapper
# that delegates to ``save_task_meta`` so the silent-key-preservation
# behaviour is removed structurally — not by patching one merge function.
#
# Re-entrancy: fcntl flocks are scoped per fd, not per process — opening a
# second fd against the same lock file from the same process would
# DEADLOCK. The helper below tracks lock ownership in a thread-local set
# so nested writers within the same call stack reuse the outer lock
# instead of trying to re-acquire it. This makes it safe for
# ``set_task_status`` → ``save_task_meta`` and similar nestings.
# ---------------------------------------------------------------------------

import contextlib
import threading

_LOCK_TLS = threading.local()


def _held_locks() -> set[str]:
    held = getattr(_LOCK_TLS, "held", None)
    if held is None:
        held = set()
        _LOCK_TLS.held = held
    return held


@contextlib.contextmanager
def _locked_task_dir(task_id: str, tasks_dir: Path):
    """Acquire the shared ``.plan.lock`` for a task directory.

    Re-entrant within the same thread — nested ``with _locked_task_dir(...)``
    calls reuse the outer lock instead of deadlocking on a second fd.

    Used by every canonical task.yaml + plan.yaml writer (save_task_meta,
    update_subtask, update_node, save_plan-via-helpers). Direct callers
    of ``save_plan`` that don't take a lock (e.g. apply_supersedes' inner
    update_subtask paths) hold the lock at their own boundary.
    """
    task_path = tasks_dir / task_id
    task_path.mkdir(parents=True, exist_ok=True)
    lock_key = str(task_path.resolve())
    held = _held_locks()
    if lock_key in held:
        # Re-entrant: outer frame already holds the lock; yield without
        # re-acquiring (would deadlock on a separate fd).
        yield
        return

    lock_path = task_path / ".plan.lock"
    lock_path.touch(exist_ok=True)
    lock_file = open(lock_path, "r")
    try:
        if fcntl is not None:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
        held.add(lock_key)
        try:
            yield
        finally:
            held.discard(lock_key)
            if fcntl is not None:
                try:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        try:
            lock_file.close()
        except OSError:
            pass


@dataclass
class Subtask:
    """Represents a single unit of work within a task."""
    id: str
    role: str
    description: str
    risk: str           # "LOW", "MED", "HIGH"
    complexity: str     # "fast", "standard", "strategic"
    status: str         # "pending", "running", "done", "failed", "skipped", "superseded"
    dependencies: list[str] = field(default_factory=list)
    # When a later continuation makes this subtask obsolete, set status to
    # "superseded" and record the superseding phase id(s) here. Superseded
    # subtasks are skipped by the dispatcher and excluded from task.status
    # aggregation — but kept in history for audit and retro metrics.
    superseded_by: list[str] = field(default_factory=list)
    artifact_name: str = ""
    phase: int = 1
    # Which DRAWN node produced this subtask, for a task compiled from a
    # workflow graph. Empty for every other planning path (an LLM plan has no
    # node behind it).
    #
    # Subtask ids cannot serve this purpose: they are derived from canvas
    # POSITION (sorted by y, then x, then id), so moving a node on the canvas
    # renames its subtask. Without a stable identity, live run status cannot be
    # attached back to the node it came from — which is the whole point of
    # rendering a run as the graph it was drawn as.
    node_id: str = ""
    cli_used: str = ""
    model_used: str = ""
    output_summary: str = ""
    started_at: str = ""
    completed_at: str = ""
    duration: float = 0.0
    retries: int = 0
    error: str = ""
    model_override: str = ""
    produces_capability: Optional[str] = None
    reuses_capabilities: list[str] = field(default_factory=list)
    # Wave-4 G8 — typed contract metadata. All optional; planners can fill
    # them when intent is concrete enough. Without these, subtasks rely on
    # prose `description` alone and downstream subagents re-derive contracts
    # from interpretation. Renderered into the assignment block when present.
    inputs: list[str] = field(default_factory=list)              # typed inputs the subtask consumes (e.g. "User schema", "JWT_SECRET env var")
    outputs: list[str] = field(default_factory=list)             # typed outputs the subtask must produce
    acceptance_criteria: list[str] = field(default_factory=list) # bullets the subagent's deliverable must satisfy
    target_paths: list[str] = field(default_factory=list)        # absolute project paths the subtask is expected to create or modify
    contract_id: str = ""                                        # FK to a contract artifact, when this subtask realizes a previously-defined contract
    # S4 — the brain tables this subtask may WRITE. Non-empty opts the subtask
    # into a pre-dispatch store snapshot of exactly these tables; empty (the
    # default, and every legacy plan) changes nothing.
    #
    # A LIST OF TABLE NAMES, NOT A BOOLEAN, and the distinction is the whole
    # design. `mutates_store: true` can only mean "copy the store", and the
    # store measured 9.57 GB on 2026-09-18 — a full copy per dispatch is the
    # disk cost that filled the root filesystem and halted that session. The
    # declared tables are small, and they are also the only thing a restore
    # needs: a subtask that writes `roles` does not need `agent_events` carried
    # to be recoverable.
    #
    # A name that is not a table in the store REFUSES the dispatch (see
    # dispatcher_streaming). A declaration that lies is worse than none: the
    # subtask would run believing it is protected.
    mutates_store: list[str] = field(default_factory=list)
    # Review-ledger (Phase A): structured critic findings carried into the
    # NEXT dispatch so a retry is a SURGICAL fix of the flagged elements, not
    # a blind regeneration. Populated by the blocked_review "Fix" path from the
    # awaiting payload; rendered into the brief by build_role_prompt via
    # _render_retry_context. Empty on a clean (non-retry) dispatch.
    review_findings: list = field(default_factory=list)          # [{file,line,severity,evidence,summary,suggested_fix}, ...]
    # Findings still open when the review loop CONVERGED and advanced the
    # subtask anyway (no new findings for 2 rounds). Named at completion,
    # which then reads completed_partial — they were a caveat nobody read.
    open_findings: list = field(default_factory=list)
    # R4 — the recovery ladder (engine.handle_failure). A failure that is not
    # about the work (reviewer fault, API outage, lease refusal) is retried
    # automatically, on its OWN budget, after a backoff — before anyone is
    # asked. ``rereview`` means the next dispatch re-runs only the review on
    # the deliverable that already exists; nothing is regenerated.
    recovery_attempts: int = 0
    not_before: str = ""          # ISO time; the scheduler waits until then
    # B8 (I03) — runs given back because the part broke while okuro restarted
    # (its engine for new code, or the API that serves its tools): they do not
    # count as tries. Bounded by lifecycle.RESTART_REQUEUE_MAX.
    restart_requeues: int = 0
    rereview: bool = False
    # blocked_review "Decide" action: authoritative user adjudications of a
    # NEEDS_USER finding. Rendered FIRST in the recovery block (above findings)
    # so the agent APPLIES the decision and does not re-litigate it — the cure
    # for churn when the reviewer escalates a constraint only the user can call.
    decision_guidance: list = field(default_factory=list)        # [{decision, rationale, ts}, ...]
    # Quality-review outcome, kept STRICTLY separate from `status`.
    #
    # `status` answers "did the subagent produce a deliverable". `review_state`
    # answers "did quality review settle". They are orthogonal, and fusing them
    # is what corrupted whole runs: a review that could not settle used to
    # overwrite status with "failed" purely to stop re-dispatch, and every
    # downstream consumer then read that as "the work failed". On
    # task-20260724-110216 subtask 4.2 had shipped an artifact AND a handover;
    # the reviewer looped on one finding (its own subagent diagnosed the critic
    # as substring-matching URL slugs); the engine stamped `failed`; the user's
    # override then discarded real work and the run lost two further phases.
    #
    # A review verdict must NEVER write `status`. `failed` now means exactly
    # one thing: no deliverable was produced.
    #
    #   not_reviewed — no review has run (default)
    #   passed       — reviewer accepted the deliverable
    #   failed       — reviewer rejected it; the phase parks for the human.
    #                  Blocks re-dispatch WITHOUT lying about the work.
    #   overridden   — the human accepted it despite the reviewer. The subtask
    #                  is `done` and dependents run normally; the flagged
    #                  finding rides along in the brief so downstream neither
    #                  re-litigates it nor treats it as a blocker.
    review_state: str = "not_reviewed"
    # O5 — an ENGINE JOB STEP. A non-empty ``job`` ({kind, args, wait_s?,
    # result_path?}) means this subtask is not an agent: the engine starts a
    # durable okuro.jobs unit instead of spawning a subagent, sets status
    # ``waiting_job`` and parks engineless (awaiting kind ``job``). The API's
    # job watcher settles it (see orchestrator/job_step.py). ``job_run`` is
    # the persisted projection of that run — id, kind, state, since, reason —
    # written by job_step only, read by the snapshot. Both are dropped from
    # plan.yaml when unset, so every agent subtask serializes as before.
    job: dict = field(default_factory=dict)
    job_run: dict = field(default_factory=dict)
    # Re-plan primitive — this subtask may end with a ``replan_request`` that
    # re-plans the task's remaining work (see ``replace_remaining``). Set by
    # the planner (every decomposed subtask) or a drawn node's ``replan: true``.
    # Dropped from plan.yaml when False.
    replan_allowed: bool = False
    # B2 — the tools this agent step declared it will call (``uses_tools`` in
    # the plan). The re-plan's invariant check (I1) reads it to demand a
    # consent / make-live gate; kept here so the declaration outlives the
    # plan→Phase conversion and a carry. Dropped from plan.yaml when empty.
    uses_tools: list[str] = field(default_factory=list)
    # B6 — the model this part ACTUALLY ran with, as its provider adapter
    # reported it when the session started ({id, reported, provider, source,
    # at}; see okuro.orchestrator.run_model). Written once per dispatch by the
    # streaming dispatcher; never derived from config, so history cannot
    # rewrite itself. Empty for job steps (machine work) and for every run
    # before B6. Dropped from plan.yaml when empty.
    model_ran: dict = field(default_factory=dict)
    # PARKED ON JOB (orchestrator/job_park.py) — an AGENT subtask whose session
    # ended to wait on a background job. ``parked_on_job`` ({job_id, source,
    # reason, since, last_words}) holds it out of the ready set without
    # spending a retry; ``job_wait_done`` is the settled job the next brief
    # names; ``park_count`` is bounded by job_park.MAX_PARKS. All three are
    # dropped from plan.yaml when unset.
    parked_on_job: dict = field(default_factory=dict)
    job_wait_done: dict = field(default_factory=dict)
    park_count: int = 0
    # WP A4 — workflow-shape options a DRAWN node sets (flow_compiler node
    # contract; plan_to_phases carries them for drawn subtasks only). Each is
    # dropped from plan.yaml when unset, so a subtask that sets none
    # serializes — and runs — exactly as before.
    #
    # ``review_mode`` — "" (today's reviewer) | advisory | off; the meaning
    # lives in reviewer.profiles (review_mode_of / phase_review_mode).
    review_mode: str = ""
    # ``no_replan`` — the step never changes the plan: a re-plan request it
    # writes and the phase review's findings on its work close as advisory
    # (replan.phase_review / replan.record_advisory).
    no_replan: bool = False
    # ``wall_budget_s`` — an agent step's total working time across all its
    # sessions (0 = today's 60-min clock per session). The streaming
    # dispatcher gives each session what is left and keeps the account in
    # ``budget_run`` = {used_s, exhausted_at}: ``exhausted_at`` is stamped
    # when a spent budget ended the step (engine handle_failure); the next
    # dispatch after that — only the owner's Retry re-opens the step — starts
    # a fresh budget.
    wall_budget_s: float = 0.0
    budget_run: dict = field(default_factory=dict)
    # ``park_cap`` — parks on a job this step may take (0 = job_park's
    # default MAX_PARKS; a budgeted step with no park_cap is bounded by its
    # budget instead — job_park.park_cap_of).
    park_cap: int = 0
    # ``deliverable`` — what the step must deliver, in the author's words
    # ("a reviewed report"); the owner's exit card names it. "" = the
    # step's label.
    deliverable: str = ""
    # ``continued_from`` — {reason_class, at}: the owner answered Continue on
    # an exit card (budget / stuck / infra). The step starts again in a new
    # session that is handed the notes of the try it ends; the dispatcher
    # reads and clears it (api ``_continue_exit_steps``).
    continued_from: dict = field(default_factory=dict)


@dataclass
class DecisionGateOption:
    """One option presented at a decision gate."""
    id: str
    label: str
    description: str = ""
    pros: str = ""
    cons: str = ""
    risk: str = ""
    recommended: bool = False
    # O7 — what picking this option DOES to the rest of the plan. "" (every
    # legacy option) = "continue": the gated phase runs next. "stop" ends the
    # task as stopped by owner — no later phase runs. "skip_rounds_until:<id>"
    # jumps past the remaining fix rounds to phase <id>, marking what it
    # passes skipped, never failed. Applied by ``gate_effects.apply_effect``
    # inside ``resolve_decision_gate``, so every resolver path gets it.
    effect: str = ""
    # O7 — on a gate whose subject is a Recipe, picking this option makes
    # that Recipe version live through ``recipes.set_live`` (the R1 path,
    # decision_ref = this gate). Ignored on a gate with no Recipe subject.
    sets_recipe_live: bool = False
    # O9 = A — "gb": the answer carries a number the owner enters (GB more a
    # stopped download may write; positive, never unlimited). "" = none.
    amount: str = ""


@dataclass
class DecisionGate:
    """A blocking gate emitted before a phase to capture a user decision.

    Status flow: pending → resolved (option chosen + locked as ADR) | skipped.
    The engine pauses the orchestrator loop on a pending gate, emits an
    `await_user_decision` log event, polls plan.yaml for selected_option_id,
    locks the chosen option as an ADR in task.adrs, then resumes dispatch.
    M1 primitive — paired with Task.adrs + Task.gates_enabled.

    S2 — a gate may name a SUBJECT: the artifact the decision is made
    against (a diff, a plan, a report). ``subject_artifact_id`` names it
    and ``subject_sha256`` is its body hash AT THE MOMENT THE GATE WAS
    POSED. ``resolve_decision_gate`` re-hashes before locking an ADR and
    refuses when the two disagree, so an approval can never outlive the
    text it approved. Both empty = legacy gate, unchanged in every path.
    """
    id: str
    prompt: str
    options: list[DecisionGateOption] = field(default_factory=list)
    status: str = "pending"               # pending | resolved | skipped
    selected_option_id: str = ""
    selected_rationale: str = ""
    resolved_at: str = ""
    # S2 — the artifact this decision is made against, and its body hash
    # when the gate was posed. Populate via
    # ``okuro.orchestrator.gate_subject.gate_subject_for(artifact_id)``.
    subject_artifact_id: str = ""
    subject_sha256: str = ""
    # S5 gap 3 — LATE BINDING. The id of the phase whose deliverable this
    # decision is about, when the plan cannot yet name an artifact: the
    # gate is written when the plan is written, and the artifact exists
    # only after that phase has run. At POSE time the engine resolves this
    # to the newest report/plan artifact that phase produced FOR THIS TASK
    # and pins ``subject_artifact_id`` + ``subject_sha256`` from it, so
    # everything downstream — the resolve-time hash check, the UI, the ADR
    # — sees an ordinary pinned subject and needs no knowledge of this
    # field. Empty = no late binding, which is every legacy gate.
    subject_from_phase: str = ""
    # O7 — a gate may judge a RECIPE version instead of (or beside) an
    # artifact. ``subject_recipe_version`` "" or "latest" is LATE-BOUND: the
    # newest version of ``subject_recipe_id`` is pinned at pose time (see
    # ``gate_effects.pin_recipe_subject``), so the decision names the exact
    # version the owner looked at. Both empty = no Recipe subject.
    subject_recipe_id: str = ""
    subject_recipe_version: str = ""
    # Onboarding v2 P2 — a register-runtime gate names the RUNTIME it lets
    # in (a proposed runtime row's name); the answer's decision record pins
    # that row's spec sha256 (authority.decision_record). "" = none.
    subject_runtime: str = ""
    # Re-plan primitive — the owner-set invariant this gate enforces
    # (e.g. "consent-download", "make-live"). A re-plan must keep a gate with
    # the same invariant in front of the work it guards. "" = an ordinary gate.
    invariant: str = ""
    # Consent re-ask (owner, 2026-10-12) — set when the engine asks an owner
    # question AGAIN because the earlier answer no longer covers a step:
    # what changed, in plain words ("step 20.2 is bigger now: …"). The feed's
    # why-now says it. "" = asked for the first time.
    reask: str = ""
    # Go-live per Recipe (owner, 2026-10-15) — a make-live question bound
    # from a test step asks about each Recipe that step tested, one at a
    # time: one entry per Recipe question {id: "<recipe id>@v<n>", recipe_id,
    # version, answer: live|improve|drop|"", note, actor, surface, at}. Pinned
    # at pose time (or the first answer); the gate resolves once every entry
    # has its answer (``golive``). Empty = an ordinary question. Dropped from
    # plan.yaml when empty.
    recipe_answers: list = field(default_factory=list)


@dataclass
class Phase:
    """Represents a phase containing multiple subtasks."""
    id: int
    name: str
    subtasks: list[Subtask] = field(default_factory=list)
    status: str = "pending"
    # IDs of prior subtasks this phase makes obsolete. Populated by the
    # continuation planner when the user's correction supersedes earlier
    # pending work (e.g. "deploy on fly, not netlify" → supersedes the
    # netlify-deploy subtask). Apply via apply_supersedes() before
    # append_phases() so the dispatcher never picks up stale work.
    supersedes: list[str] = field(default_factory=list)
    # M1 — when True the dispatcher will not run subtasks of this phase in
    # parallel even if multiple are ready. Used for decision-laden phases
    # where sibling drift would compound. Default False preserves legacy
    # parallel behaviour for every existing planner output.
    serialize: bool = False
    # M1 — optional blocking decision gate. When set and status=="pending",
    # the engine pauses before dispatching any subtask of this phase,
    # emits `await_user_decision`, and waits for the user's choice. On
    # resolve, the chosen option is appended to task.adrs and injected
    # into every downstream subagent brief.
    decision_gate: Optional["DecisionGate"] = None
    # S1/S5 gap 4 — arm the reviewer's citation gate for THIS phase. The
    # flag was global (``orchestrator.review_quote_verification``), so a
    # plan could not say "this research phase must cite, the rest need
    # not". ``False`` (the default, and every legacy plan) falls through
    # to the config value exactly as before, so nothing changes for a plan
    # that does not set it. Applies to the REPORT profile only — see
    # ``reviewer.pipeline._arm_quote_verification``.
    quote_verification: bool = False
    # Re-plan primitive — ids of the ``Intervention(kind="replan")`` signals a
    # phase review consumed to produce this phase. Their presence here is what
    # makes those signals drained (``pending_replans``), so a crash between
    # the plan write and the status write cannot drain them twice. Empty =
    # planned any other way.
    replan_ids: list[str] = field(default_factory=list)
    # Re-plan primitive — the phase review (okuro.orchestrator.replan) has run
    # at this phase's boundary. Durable, so a resumed engine does not ask the
    # review model again. Dropped from plan.yaml when False.
    replan_reviewed: bool = False
    # Re-plan primitive — what that review concluded, for the owner's view:
    # {verdict: no|replan|skipped|forced, reason, finding, source_ref, note,
    # at}. Dropped from plan.yaml when empty.
    replan_check: dict = field(default_factory=dict)
    # B4 (matrix P10) — what this phase IS when it is not a step of work:
    # ``plan_change`` = the empty phase that carries a plan-change question
    # (replan._owner_gate). A plan change is not a step: it has no parts, the
    # quality check never reviews it and the feed shows it as a plan-change
    # card, never "0/0 · Done". "" = a step (every legacy phase). Dropped
    # from plan.yaml when empty.
    kind: str = ""
    # B5 — ids of the plan-change queue entries (``plan_queue``: an owner
    # follow-up, a fan-out) that produced this phase. Like ``replan_ids`` for
    # re-plan signals, the stamp is the crash-safe "drained" marker: the plan
    # is written before the entry's status. Dropped from plan.yaml when empty.
    change_ids: list[str] = field(default_factory=list)


@dataclass
class Intervention:
    """A user-supplied prompt that shaped the task's evolution.

    ``kind`` is ``"initial"`` for the original task description (one per task)
    or ``"continuation"`` for every Continue / Retry instruction the user
    submits afterwards. ``before_phase_id`` anchors the intervention to the
    flow chart: the card renders just above the phase whose id matches —
    i.e. "this prompt produced the phases starting at N". For the initial
    intervention this is always 1.

    ``source`` distinguishes free-text user prompts from agent-suggested
    continuations the user merely clicked-to-accept. The flow chart by
    default surfaces only ``initial`` and ``user_typed`` so the user
    sees their own voice, not the orchestrator's. Recognized values:

    - ``"initial"``           — synonym for ``kind="initial"``; the
                                 original task description.
    - ``"user_typed"``        — free-text continuation typed by the user.
    - ``"suggestion_accepted"`` — text comes verbatim from a
                                 ``continuation_suggestion`` the user
                                 picked from the suggestion list.
    - ``"unknown"``           — historical entries before sourcing was
                                 tracked; rendered as user_typed only when
                                 manually promoted.

    Continuations are persisted the moment the API receives them, BEFORE
    decomposition runs. That guarantees the prompt survives planner crashes
    (e.g. the E2BIG fix in commit fd7b5e4) so the user can always see what
    they asked for, even if no plan was ever produced.
    """
    id: str               # stable id, e.g. "int-{ts}"
    ts: str               # ISO 8601 created_at
    kind: str             # "initial" | "continuation"
    text: str             # full user-provided prompt, untruncated
    before_phase_id: int  # the first phase produced from this prompt
    source: str = "user_typed"
    # Per-continuation override for the deliberation-on-continuation toggle.
    # None = fall through to the task-level default, then the global config
    # default. True/False force a fresh deliberation council (or single-shot
    # decompose) for THIS continuation regardless of the task/global default.
    # Only meaningful for kind="continuation".
    deliberate: Optional[bool] = None
    # Set to the council round number once a deliberation round has been
    # SEEDED for this continuation (deliberate path). While non-None the
    # continuation is "in council, phases pending" — pending_continuations
    # excludes it so the drain loop does not re-seed on every engine tick.
    # Cleared implicitly once the council resolves and phases materialize
    # (before_phase_id <= max phase id).
    council_round: Optional[int] = None
    # Re-plan primitive — only on ``kind="replan"``: a SIGNAL that the
    # remaining work may need re-planning, from a step (source
    # "step:<subtask id>") or the engine's own phase review
    # ("engine:phase-<id>"). A signal is input, not a trigger: the phase
    # review at the end of ``phase_id`` reads every signal of that phase and
    # decides once. Keys: status (see REPLAN_STATUSES), phase_id,
    # from_subtask, request (the step's replan_request; request.kind
    # "blocked" holds the step's same-phase dependents), and once settled:
    # new_phases, superseded, retired_gates, settled_at, note. Dropped from
    # task.yaml when empty.
    replan: dict = field(default_factory=dict)
    # B5 — the plan revision (``plan_queue.current_rev``) this entry was made
    # against: every plan-change queue entry (continuation, replan, fanout)
    # carries it, so one applied after the plan moved is re-based, never
    # applied blind. None = not a queue entry (the initial prompt, legacy).
    base_rev: Optional[int] = None
    # B5 — a queue entry's own record when it is not a re-plan signal (those
    # keep ``replan``): {status: queued|applied|failed, new_phases, rebased_from,
    # nodes (fanout: {node id: items})}. Empty = legacy entry (a continuation
    # is then pending by the old before_phase_id rule). Dropped when empty.
    change: dict = field(default_factory=dict)


# ── DAG Model (deliberation mode) ──────────────────────────────────────────


@dataclass
class Assignment:
    """Authority assignment at a discussion node."""
    role: str
    action: str          # "assign" | "acknowledge" | "dismiss"
    leads: str = ""
    reasoning: str = ""


@dataclass
class DAGNode:
    """A node in the deliberation DAG.

    Types:
      - position:   role presents a structured position artifact
      - discussion: convergence point where user arbitrates
      - execution:  normal subtask (post-deliberation)
    """
    id: str
    type: str                # "position" | "discussion" | "execution"
    status: str = "pending"
    role: str = ""
    source: str = "proposed"
    artifact: str = ""
    description: str = ""
    round: int = 1

    # Discussion node fields
    inputs: list[str] = field(default_factory=list)
    assignments: list[Assignment] = field(default_factory=list)
    user_statement: str = ""
    inherits: str = ""

    # Execution node fields
    authority_from: str = ""

    # Context inheritance (round 2+)
    context_from: str = ""

    # Timing
    started_at: str = ""
    completed_at: str = ""
    duration: float = 0.0

    # Execution node fields (mirrors Subtask for dispatcher compatibility)
    risk: str = "LOW"
    complexity: str = "standard"
    artifact_name: str = ""
    cli_used: str = ""
    model_used: str = ""
    output_summary: str = ""
    error: str = ""
    retries: int = 0

    # B10 (B8 open point O1) — a resolved discussion the planner could not
    # turn into steps: failed planning attempts since the owner last said
    # "try again" (budget plan_queue.FOLLOW_UP_PLAN_ATTEMPTS), the last
    # error, and the id of the question put to the owner when it ran out.
    plan_attempts: int = 0
    plan_error: str = ""
    plan_gate: str = ""


@dataclass
class DAGEdge:
    """Directed edge in the deliberation DAG."""
    source: str
    target: str


@dataclass
class DAGGraph:
    """The full deliberation DAG."""
    nodes: list[DAGNode] = field(default_factory=list)
    edges: list[DAGEdge] = field(default_factory=list)

    def get_node(self, node_id: str) -> Optional[DAGNode]:
        for n in self.nodes:
            if n.id == node_id:
                return n
        return None

    def get_predecessors(self, node_id: str) -> list[str]:
        return [e.source for e in self.edges if e.target == node_id]

    def get_successors(self, node_id: str) -> list[str]:
        return [e.target for e in self.edges if e.source == node_id]

    def add_node(self, node: DAGNode):
        self.nodes = [n for n in self.nodes if n.id != node.id]
        self.nodes.append(node)

    def add_edge(self, source: str, target: str):
        for e in self.edges:
            if e.source == source and e.target == target:
                return
        self.edges.append(DAGEdge(source=source, target=target))

    def remove_node(self, node_id: str):
        self.nodes = [n for n in self.nodes if n.id != node_id]
        self.edges = [e for e in self.edges if e.source != node_id and e.target != node_id]


@dataclass
class Deliberation:
    """Deliberation state for a task."""
    current_round: int = 1
    strategy: str = "parallel"
    panel: list[str] = field(default_factory=list)


@dataclass
class Awaiting:
    """Single-source-of-truth record of what user input the engine is blocked on.

    Set by the engine whenever it exits the work loop because it cannot make
    progress without a user decision. Cleared by API handlers when the
    corresponding decision arrives. UI renders this as a foreground card on
    every task page — task.status='waiting_user' guarantees presence, and the
    payload tells the UI which component to render and where to POST.
    """
    kind: str                              # panel_confirmation | capability_gap | discussion_proceed | decision_gate | blocked_review | timeout_cap
    message: str                           # human-readable one-liner for the card header
    endpoint: str                          # API endpoint the UI should hit
    method: str = "POST"                   # HTTP method (POST/GET)
    payload: dict = field(default_factory=dict)  # opaque blob (proposed roles, gate diff, retry-cap subtasks)
    since: str = ""                        # ISO timestamp the wait started — UI shows "stuck for N min"


@dataclass
class Task:
    """Represents a complete task with multiple phases."""
    id: str
    description: str
    status: str
    created_at: str
    preferred_cli: str = ""
    title: str = ""
    phases: list[Phase] = field(default_factory=list)
    current_phase: int = 1
    links: list[dict] = field(default_factory=list)
    task_type: str = "oneshot"
    recurring_def_id: str = ""
    # B9 — who started this task (run_options.SOURCES: "kind" or "kind:ref").
    # Written once by create_task; nothing branches on it.
    source: str = ""
    continuation_suggestions: list[dict] = field(default_factory=list)
    # User prompts that shaped this task — initial description + every
    # continuation. Persisted the moment they arrive so a planner crash
    # cannot silently swallow them. Surfaced in the pipeline view as
    # inline cards anchored to the phase they produced.
    interventions: list[Intervention] = field(default_factory=list)
    intelligence: str = ""
    # Which trigger fires the M3 review for this task's subtasks:
    # "" (inherit the global default) | "per_artifact" | "closeout".
    # Per-task like `intelligence`, so a closeout experiment can be scoped to
    # ONE task instead of flipping the installation-wide default — the bar for
    # flipping that default is two clean runs on the real stdio path, which
    # means two experiments, and a global flip would put every unrelated task
    # on the new trigger in between.
    review_trigger: str = ""
    required_roles: list[str] = field(default_factory=list)
    mode: str = "auto-execute"
    # A MANUALLY ARRANGED workflow (okuro.orchestrator.workflow_store) this task
    # runs instead of being decomposed by the LLM. Empty = the on-the-fly
    # decomposer plans it, which is the historical behaviour and stays the
    # default. ``workflow_params`` fills the {placeholders} in the drawn nodes'
    # prompts, outputs and acceptance criteria.
    workflow_id: str = ""
    workflow_params: dict = field(default_factory=dict)
    # B5 (R7) — the workflow REVISION this run is pinned to and its name, for
    # the header ("from workflow {name}, version {r}"). The graph of that
    # revision is snapshotted in the task dir (``workflow_run.pin_workflow``):
    # the plan and every fan-out compile from it, never from the live row. A
    # newer revision is OFFERED as a plan change (owner decision 2026-10-11,
    # path B). 0 = not pinned (no workflow, or a task from before B5 — pinned
    # on first use). Written to task.yaml only when set.
    workflow_rev: int = 0
    workflow_name: str = ""
    # How the pin of a run from before B5 was found: "history" = the revision
    # live when its plan was compiled, read from the workflow's history;
    # "unknown" = not provable, pinned to the live revision and never shown
    # as a version. "" = pinned at start (every B5 run). Written when set.
    workflow_pin_basis: str = ""
    # Task-level default for the deliberation-on-continuation toggle. None =
    # fall through to the global config default; True/False sets the default
    # for every continuation on this task (a per-continuation Intervention.
    # deliberate still overrides this). Only effective for deliberate-mode
    # tasks (a fresh council needs a DAG graph).
    deliberate_continuations: Optional[bool] = None
    # F2 — task-level autopilot override. None = inherit the global
    # orchestrator.autopilot config default; True/False forces autopilot on/off
    # for THIS task. When on, gates that would park on a human decision are
    # auto-answered from the profile (resolver + confidence floor + abstain →
    # park fallback). See autopilot.autopilot_gate for the enable resolution.
    autopilot: Optional[bool] = None
    # Re-plan primitive — what happens to a VALID re-plan of the remaining
    # work. True (default) = applied automatically; False = posed to the owner
    # as a gate first. Invariant gates are enforced either way. Written to
    # task.yaml only when False.
    auto_replan: bool = True
    # WP A4 — the re-plan PHASE REVIEW for this task: the model asked, at
    # each settled phase where no step signalled, whether the rest of the
    # plan still holds (replan.phase_review). True (default) = it runs as the
    # global orchestrator.replan_review switch says; False = never for this
    # task. Signals a step DID send (a node drawn with ``replan: true``) are
    # still decided. From create_task(replan_review=) or the drawn workflow's
    # graph.replan_review. Written to task.yaml only when False.
    replan_review: bool = True
    # Re-plan primitive — owner invariants this task adds to the system
    # defaults (consent-download, make-live — always on, see
    # replan.DEFAULT_INVARIANTS): {name: {what, job_kinds, tools,
    # option_flag}}. Add-only; from create_task(invariants=) and the drawn
    # workflow's graph.invariants. Written to task.yaml only when non-empty.
    invariants: dict = field(default_factory=dict)
    # B1 (owner decision D1=B) — the owner's PRE-CONSENT for downloads, given
    # at task start for named models + a GB budget + the licence tick:
    # {id, covers: "downloads", subjects[{catalog_id, file, nodes}],
    # budget_gb, licence_checked, licence_evidence[], given_by, surface, at}
    # (authority.validate_pre_consent). Downloads only — make-live always
    # asks. Written to task.yaml only when set.
    pre_consent: dict = field(default_factory=dict)
    # Onboarding v2 P4 — the onboarding REQUEST this run serves
    # (model_onboarding_requests.id), set by the one creator when a Try starts
    # a planned onboarding task. Every "is this an onboarding run?" reader asks
    # orchestrator.onboarding_binding, never a workflow id. Written when set.
    onboarding_request_id: str = ""
    graph: Optional[DAGGraph] = None
    deliberation: Optional[Deliberation] = None
    # Set when this task was spawned from a registered todo (Now-page
    # Todos column). On task done the engine calls todo_done(id) so the
    # todo→task→done loop closes without manual cleanup.
    source_todo_id: str = ""
    # Set when this task was spawned from an action-item embedded in a
    # thought (Now-page Action Items column). On task done the engine
    # calls update_thought(id, status="resolved").
    source_thought_id: str = ""
    # Audit finding #23 — batched HIGH-risk approvals. When set to "medium"
    # or "high", the orchestrator auto-approves any subtask whose risk is
    # at or below the level (LOW always auto-approves regardless). Default
    # "none" preserves the current per-subtask wait-for-approval flow.
    auto_approve_risk: str = "none"
    # The `--yes` launch flag, persisted. Every other create-path flag (mode,
    # intelligence, preferred_cli, auto_approve_risk, …) already lives on this
    # dataclass; `--yes` used to exist ONLY in argv, and every engine park
    # respawns through `_resume_engine_if_idle` (api/main.py) which spawns a
    # BARE `--resume <id>` with no flags at all. Net effect before this field:
    # a task created with --yes ran unattended until its first park, then
    # started prompting for MED/HIGH approval forever after. Persisted here so
    # the flag survives respawn like every other launch decision.
    auto_approve_yes: bool = False
    # Filesystem path to the project this task is realizing (e.g. a
    # webapp under ~/workspace/.../some-project). Empty
    # string when unknown. Crucial for the preview "See result" feature:
    # tasks REALIZE their work in project directories, not in
    # ~/.okuro/orchestrator/tasks/{id}/artifacts (which only holds
    # bookkeeping — markdown reports, stdout dumps, debug screenshots).
    # The preview proposer scans project_path FIRST when set; without it
    # the auto-detector falls through to picking a random PNG from
    # artifacts and emitting kind=image, breaking "See result" for every
    # webapp task. Recover retroactively from plan.yaml subtask
    # descriptions for legacy tasks; surface in UI for new ones.
    project_path: str = ""
    # Stream C — audience-adapted delivery. When set, the engine fans out
    # peer.delivery.send(artifact_id, person_id=audience, channel=delivery_channel,
    # brand_id=delivery_brand_id) for every Stream B artifact a subtask
    # produces. Best-effort (HR-C3): a delivery failure never fails the
    # subtask. Empty string = no recipient (current default).
    audience: str = ""             # person_id of the recipient
    delivery_channel: str = ""     # markdown | marp | microsite | tts | podcast (default markdown). PPTX/DOCX/XLSX are banned (no MS formats).
    delivery_brand_id: str = ""    # brand override for theme.tokens_to_theme
    # Wave-3 G11 — per-task conventions block. Pinned verbatim into every
    # subagent prompt so folder layout, naming, error envelope, and other
    # cross-cutting rules don't drift across the 30-subagent build. Auto-
    # populated by create_task() from {project_path}/CONVENTIONS.md when
    # that file exists; otherwise empty (no pin → no enforcement, but
    # subagents still see the upstream-handover briefs).
    conventions: str = ""
    # Why this task was halted, in plain words, written by whoever halted it
    # (today: the maintenance sweep). PURELY FOR THE READER — nothing branches
    # on it; the halt DECISION is derived from status by
    # deliberation._task_halt_reason, which is a different thing with a
    # confusingly similar name.
    #
    # It existed on disk before it existed here: the 2026-08-03 sweep wrote a
    # careful explanation into 43 task.yaml files and NOTHING in src read the
    # key back — not the loader, not the API, not the UI, which went on showing
    # the generic failure banner. Write-only data that reads as thoroughness.
    halt_reason: str = ""
    # B8 — when the run broke off (UTC ISO), written with ``halt_reason`` by
    # the one crash door (lifecycle.halt_dead_engine); the feed says "Broke at
    # {time}". Cleared when the run is restarted or stopped.
    halted_at: str = ""
    # Build/test gate — when set, the engine runs this command in
    # project_path (or task.tasks_dir/{id} when project_path is empty)
    # AFTER all subtasks finalize, BEFORE flipping task.status to "done".
    # Non-zero exit fails the task with the verify_command output as the
    # error. This is the canonical answer to "the subagents claimed
    # success but does the code actually work?". Empty = no gate.
    verify_command: str = ""
    # M1 — locked ADRs from resolved decision gates. Each entry: {gate_id,
    # phase_id, prompt, options, selected_option_id, selected_label,
    # selected_rationale, resolved_at}. Persisted in task.yaml. Injected
    # verbatim into every downstream subagent brief as the "Locked
    # Decisions" block so the agent inherits the user-chosen direction
    # without re-deriving it.
    adrs: list[dict] = field(default_factory=list)
    # B4 — one record per PLAN CHANGE, in order (``record_revision``):
    # {id: "rev-N", rev: N, at, kind: replan|follow_up, by: owner|okuro|
    # autopilot, why, replaced: [part ids], replaced_steps: [phase ids],
    # added_steps: [phase ids], signals?: [ids], gate_id?}. The initial plan
    # is revision 0 and has no record. Written to task.yaml only when non-empty.
    revisions: list[dict] = field(default_factory=list)
    # Owner decision A (2026-10-12) — questions a part's AI addressed to the
    # owner in its role handover (``owner_questions.record_from_handover``):
    # one record per question, {id, part_id, step_id, subject, options,
    # recommendation, why, status open|answered|replaced, answer, ...}. Only
    # the owner answers them; nothing waits for them. Written when non-empty.
    owner_questions: list[dict] = field(default_factory=list)
    # M1 — when True the orchestrator routes through gates_enabled
    # behaviour: phases with decision_gate.status=="pending" block dispatch
    # until resolved. intelligence=="max" defaults this to True unless
    # --auto-execute is passed. False preserves the legacy auto-execute
    # path (no gates honoured even if planner emits them).
    gates_enabled: bool = False
    # ROCK-SOLID v5 P6.7 — fast-track profile, per-task opt-in.
    #
    # When on, a phase whose subtasks are ALL risk=LOW passes on the
    # deterministic stage alone and skips the critic + scorer LLM calls.
    # Measured justification: on task-20260730-233206 the critic accounted
    # for 4007s of the review pipeline's 4121s, so the LLM stages ARE the
    # review cost — everything downstream of the critic was 114s.
    #
    # Opt-in and never inferred. A task the user did not mark fast is
    # reviewed in full, because the failure mode of guessing wrong here is
    # shipping unreviewed work, and that is not recoverable by being fast.
    fast_track: bool = False
    # The OWNER APPROVES THE PLAN before any subtask runs (``arm_plan_gate``):
    # after decomposition the plan gets a decision gate (PLAN_GATE_ID) whose
    # pending state blocks all dispatch. Set by callers that hand an agent
    # something it could change on the host — a health alert's "Ask an
    # agent" (okuro.system.health_triage). Opt-in; never inferred.
    plan_gate: bool = False
    # M4 — force the legacy full-body role injection for THIS task. When
    # True, build_role_prompt re-inlines the full lean_prompt as before
    # M4. Default False routes through the metadata-only slice + lazy
    # roles_get() fetch. Honoured per-task so in-flight tasks keep their
    # original mode while new tasks default to M4. Mirrors the
    # OKURO_LEGACY_ROLE_INJECTION env var for one-off CLI overrides.
    legacy_roles: bool = False
    # Single-source-of-truth for "engine has handed control back to user".
    # Engine sets this before exit-on-wait; API handlers clear it when the
    # corresponding decision arrives. None == work in flight or done.
    awaiting: Optional[Awaiting] = None


def _drawn_gate_arms(workflow_id: Optional[str]) -> bool:
    """``gates_for`` asked about the workflow alone — see ``create_task``."""
    if not (workflow_id or "").strip():
        return False
    from okuro.orchestrator.run_options import gates_for

    return gates_for(None, workflow_id=workflow_id)


def create_task(
    description: str,
    tasks_dir: Path,
    task_id: Optional[str] = None,
    preferred_cli: Optional[str] = None,
    intelligence: Optional[str] = None,
    review_trigger: Optional[str] = None,
    required_roles: list[str] | None = None,
    mode: str = "auto-execute",
    source_todo_id: Optional[str] = None,
    source_thought_id: Optional[str] = None,
    auto_approve_risk: str = "none",
    project_path: Optional[str] = None,
    verify_command: Optional[str] = None,
    gates_enabled: bool = False,
    fast_track: bool = False,
    plan_gate: bool = False,
    deliberate_continuations: Optional[bool] = None,
    autopilot: Optional[bool] = None,
    workflow_id: Optional[str] = None,
    workflow_params: Optional[dict] = None,
    auto_replan: Optional[bool] = None,
    invariants: Optional[dict] = None,
    # WP A4 — the re-plan phase review for this task (None = the workflow's
    # graph.replan_review, else on).
    replan_review: Optional[bool] = None,
    # B1 — the owner's pre-consent record (authority.validate_pre_consent,
    # built by an owner entry point); re-checked here, refused when malformed.
    pre_consent: Optional[dict] = None,
    # P4 — the onboarding request a planned onboarding run serves.
    onboarding_request_id: Optional[str] = None,
    # B9 — who started it (run_options.check_source) and the fields a
    # recurring run carries; the recurring scheduler creates through here too.
    source: Optional[str] = None,
    title: Optional[str] = None,
    task_type: Optional[str] = None,
    recurring_def_id: Optional[str] = None,
    # ROCK-SOLID v5 P5.4 — Stream C had no writer.
    #
    # `Task.audience` / `delivery_channel` / `delivery_brand_id` have been
    # declared since Stream C landed, and `_finalize_subtask` reads them:
    # `if getattr(task, "audience", ""): _fan_out_deliveries(...)`. Nothing
    # ever set them. Every field, every reader, every fan-out branch was
    # present and correct, and the feature could not fire once — the guard's
    # input never arrived.
    #
    # Not a default. An unset audience means "no recipient", which is the
    # right behaviour for the overwhelming majority of tasks; forcing one
    # would mail every scratch task to somebody.
    audience: Optional[str] = None,
    delivery_channel: Optional[str] = None,
    delivery_brand_id: Optional[str] = None,
) -> Task:
    """Create a new task with directory structure and initial state files.

    ``deliberate_continuations`` sets the task-level default for the
    deliberation-on-continuation toggle (None = inherit the global config
    default; a per-continuation ``Intervention.deliberate`` still overrides).

    ``workflow_id`` binds this task to a MANUALLY ARRANGED workflow
    (``okuro.orchestrator.workflow_store``): its drawn graph compiles to the plan
    and the LLM decomposer is never called. ``workflow_params`` fills the
    ``{placeholders}`` in the drawn nodes. Omit both for the normal path.

    B9 — THE one writer of a new task. Every creator builds a
    ``run_options.RunOptions`` and arrives here with its ``create_kwargs()``,
    in process (recurring scheduler, proposals, handover) or through the
    engine's new-task branch (``RunOptions.engine_argv``).
    """
    from okuro.orchestrator.run_options import check_source

    source = check_source(source)
    if not task_id:
        task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    created_at = datetime.utcnow().isoformat()

    task_path = tasks_dir / task_id
    task_path.mkdir(parents=True, exist_ok=True)
    (task_path / "artifacts").mkdir(exist_ok=True)

    # Validate auto_approve_risk to prevent silent typos that would change
    # security posture (a typo'd "Hgih" would behave like "none" and the user
    # would never know their approval prompts were re-armed).
    risk_level = (auto_approve_risk or "none").lower()
    if risk_level not in ("none", "medium", "high"):
        risk_level = "none"
    # F5 — a drawn workflow's RUN POLICY decides its autonomy, for every
    # caller: read here, at the one creator, by the one function.
    if (workflow_id or "").strip():
        from okuro.orchestrator.run_options import effective_auto_approve_risk

        risk_level = effective_auto_approve_risk(workflow_id, risk_level)

    # Validate required_roles against the roles DB at create-time. Previously,
    # invalid role ids were silently accepted and the task later wedged in
    # deliberation when the decomposer skipped them and semantic match also
    # failed. Fail loud here with a helpful list so the caller can fix the IDs.
    if required_roles:
        from okuro.roles.registry import get_role
        unknown = [r for r in required_roles if get_role(r) is None]
        if unknown:
            raise ValueError(
                f"required_roles contains unknown role id(s): {unknown}. "
                f"Use mcp__okuro__roles_list or roles_match to find valid ids."
            )

    # Wave-3 G11 — auto-load per-project conventions if CONVENTIONS.md
    # exists at the project root. Bounded read so a misplaced 100MB file
    # cannot blow the prompt budget; agents still see briefs from upstream.
    conventions_text = ""
    if project_path:
        try:
            conv_path = Path(project_path) / "CONVENTIONS.md"
            if conv_path.exists() and conv_path.is_file():
                raw = conv_path.read_text(encoding="utf-8", errors="replace")
                conventions_text = raw[:8000]  # 8KB cap → ~2k tokens
        except OSError:
            conventions_text = ""

    task = Task(
        id=task_id,
        description=description,
        status="pending",
        created_at=created_at,
        preferred_cli=preferred_cli or "",
        title=(title or "").strip(),
        task_type=(task_type or "").strip() or "oneshot",
        recurring_def_id=(recurring_def_id or "").strip(),
        source=source,
        intelligence=intelligence or "",
        review_trigger=review_trigger or "",
        required_roles=required_roles or [],
        mode=mode,
        deliberate_continuations=deliberate_continuations,
        autopilot=autopilot,
        auto_replan=True,
        source_todo_id=source_todo_id or "",
        source_thought_id=source_thought_id or "",
        auto_approve_risk=risk_level,
        workflow_id=(workflow_id or "").strip(),
        workflow_params=dict(workflow_params or {}),
        project_path=project_path or "",
        conventions=conventions_text,
        verify_command=verify_command or "",
        # O1 — task creation is where a drawn gate arms the task, for every
        # caller (engine CLI --workflow, the prism launcher, an API start).
        # `gates_for` is the one derivation; asked here with the workflow
        # alone so a caller that derived gates without it cannot disarm one.
        gates_enabled=bool(gates_enabled) or _drawn_gate_arms(workflow_id),
        fast_track=bool(fast_track),
        plan_gate=bool(plan_gate),
        audience=(audience or "").strip(),
        # A recipient with no channel is the common case — asking a caller to
        # name a format before it knows one is how an optional feature stops
        # being used. `markdown` matches what `_fan_out_deliveries` already
        # falls back to, so the stored value and the runtime value agree.
        delivery_channel=(delivery_channel or "").strip() or (
            "markdown" if (audience or "").strip() else ""
        ),
        delivery_brand_id=(delivery_brand_id or "").strip(),
    )
    if mode == "deliberate":
        task.graph = DAGGraph()
        task.deliberation = Deliberation()

    # Re-plan primitive — a drawn workflow's graph.auto_replan / invariants
    # are the defaults; the caller's values win (auto_replan) or add
    # (invariants). A malformed caller value raises; a workflow lookup never
    # does (its strict compile refuses the same workflow first).
    from okuro.orchestrator.replan import validate_invariants

    wf_replan = {}
    if task.workflow_id:
        try:
            from okuro.orchestrator.run_options import workflow_replan_defaults

            wf_replan = workflow_replan_defaults(task.workflow_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s] workflow re-plan defaults unreadable: %r", task_id, exc)
    task.invariants = {**(wf_replan.get("invariants") or {}),
                       **validate_invariants(invariants or {})}
    if pre_consent:
        from okuro.orchestrator.authority import check_pre_consent_record

        task.pre_consent = check_pre_consent_record(pre_consent)
    task.onboarding_request_id = str(onboarding_request_id or "").strip()
    if auto_replan is not None:
        task.auto_replan = bool(auto_replan)
    elif wf_replan.get("auto_replan") is not None:
        task.auto_replan = bool(wf_replan["auto_replan"])
    if replan_review is not None:
        task.replan_review = bool(replan_review)
    elif wf_replan.get("replan_review") is not None:
        task.replan_review = bool(wf_replan["replan_review"])

    # B5 (R7) — the run is pinned to the workflow revision it starts with:
    # its graph is snapshotted in the task dir, and the plan and every
    # fan-out compile from that snapshot, never from the live row.
    object.__setattr__(task, "_tasks_dir", tasks_dir)
    if task.workflow_id:
        try:
            from okuro.orchestrator.workflow_run import pin_workflow

            pin_workflow(task, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — the strict compile refuses it first
            logger.warning("[%s] workflow revision not pinned: %r", task_id, exc)

    # R1 — the closed schema is written by ONE builder. create_task kept a
    # hand-copied twin of _meta_payload; a knob added to one and not the other
    # (autopilot: in neither) was accepted by every surface and lost on the
    # first load_task.
    task_data = _meta_payload(task)
    task_data["current_phase"] = task.current_phase
    # Seed the initial intervention so every task — not just continued ones —
    # has at least one prompt-node in the flow chart.
    initial = Intervention(
        id=f"int-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}",
        ts=created_at,
        kind="initial",
        text=description,
        before_phase_id=1,
        source="initial",
    )
    task.interventions.append(initial)
    task_data["interventions"] = [_intervention_to_dict(i) for i in task.interventions]
    _atomic_write(task_path / "task.yaml", yaml.dump(task_data, default_flow_style=False))

    log_task_created(task_id, description, tasks_dir)
    return task


def log_task_created(task_id: str, detail: str, tasks_dir: Path) -> int:
    """THE one writer of a task's ``task_created`` log row.

    Every way a task comes into existence ends here: ``create_task`` (the
    engine's new-task branch, which every UI button, the workflow start, MCP
    ``orchestrator_create``, the onboarding consumer, role refresh and todo
    solve reach through ``--task-id``; and the handover registry, in process),
    ``recurring.create_recurring_run`` and the proposals API. The API's
    EventWatcher turns this row into the ``task_started`` frame the web UI
    toasts on (owner rule 2026-10-04) — a creator that writes its own row, or
    none, is a task nobody is told about. Returns the row's ``seq``.
    """
    return append_log(task_id, {"type": "task_created", "detail": detail}, tasks_dir)


# ---------------------------------------------------------------------------
# C3 — `plan.yaml.subtask` is the SoT for execution-type DAG nodes.
#
# Graph nodes of type "execution" carry no independent identity: their
# status / retries / started_at / completed_at / error mirror a subtask
# row in plan.yaml. To close the C3 violation class by construction we
# regenerate every execution node's status from the SoT pair (subtask,
# parent phase) at every plan.yaml write boundary. Position and
# discussion nodes have no subtask analog and are left untouched.
#
# Read path: `get_ready_nodes` continues to inspect `node.status` — the
# value it reads is now the derived view, so dispatch never picks a
# subtask whose parent phase is blocked_review even though the prior
# graph row said "done" (V3 / V8 root).
#
# Sites that mutate plan.yaml without going through save_plan
# (update_subtask's inline write at the bottom of that function) also
# call the derivation to keep the on-disk graph in lockstep.
# ---------------------------------------------------------------------------


def _derive_execution_node_status(
    subtask: "Subtask", phase: "Phase",
) -> str:
    """Compute the canonical graph-node status for an execution node.

    Rules:
      - phase.status == "blocked_review": the phase is gated by the user;
        every subtask in it is treated as non-terminal in the graph view
        so successors observe predecessor satisfaction = False. Closes
        V3 / V8 cascading dispatch.
      - subtask.status in {"approved", "waiting_approval"}: pre-dispatch
        states with no graph-side enum value — map to "pending" so the
        derived view stays within VALID_EXECUTION_STATUSES.
      - otherwise: mirror subtask.status (1:1). "superseded" is in
        VALID_EXECUTION_STATUSES so apply_supersedes mirroring lands on
        the graph node as "superseded" (D5 + continuation-loop class).
    """
    if phase.status == "blocked_review":
        return "pending"
    sst = subtask.status
    if sst in ("approved", "waiting_approval"):
        return "pending"
    if sst == "waiting_job":
        # O5 — in flight from the graph's point of view (a job unit runs it).
        return "running"
    return sst


def _apply_execution_node_derivation(task: "Task") -> None:
    """Regenerate every execution-type graph node's status in place.

    Mutates ``task.graph.nodes`` so the in-memory view matches what will
    be serialized. Called at every plan.yaml write boundary (save_plan +
    update_subtask). Idempotent — safe to call repeatedly.
    """
    if not task.graph or not task.graph.nodes:
        return
    # Index subtasks by id with their parent phase for O(1) lookup.
    subtask_index: dict[str, tuple[Subtask, Phase]] = {}
    for phase in task.phases:
        for st in phase.subtasks:
            subtask_index[st.id] = (st, phase)

    for node in task.graph.nodes:
        if node.type != "execution":
            continue
        pair = subtask_index.get(node.id)
        if pair is None:
            # Execution node without a matching subtask row. Leave it
            # alone — historical migration / partial state. Future writes
            # will catch up once the subtask appears.
            continue
        st, phase = pair
        derived = _derive_execution_node_status(st, phase)
        # Also mirror the rich metadata that lives only on the subtask
        # — keeps the FE-facing dump in sync even when callers read the
        # graph node directly (a few legacy consumers do).
        node.status = derived
        for field_name in ("started_at", "completed_at", "error", "retries"):
            if hasattr(st, field_name) and hasattr(node, field_name):
                setattr(node, field_name, getattr(st, field_name))


def _reject_late_done_write(
    current_status: str, current_retries: int, incoming: dict, kind: str, ident: str,
) -> bool:
    """Dispatch-generation guard for late phantom result events (D10).

    The dispatch flow always flips status to "running" BEFORE the agent
    starts; a subsequent transition pending → done can only originate
    from a result event tied to a prior dispatch generation that M3
    already reset. We detect that pattern via (current_status, retries):

      - status == "pending" AND retries > 0 AND incoming status == "done"
        → reject (a reset already advanced the retry counter; this write
        belongs to the prior generation).

    Fresh dispatches (retries == 0) and manual mark-done from human
    paths (handle_high_risk on a never-dispatched subtask) are not
    affected. Returns True when the caller MUST skip the write.
    """
    incoming_status = incoming.get("status", "")
    if incoming_status != "done":
        return False
    if current_status != "pending":
        return False
    if current_retries <= 0:
        return False
    logger.warning(
        "[C3] Rejecting late %s done write for %s — current state "
        "pending+retries=%d indicates a post-M3-reset generation "
        "(phantom emission from prior dispatch).",
        kind, ident, current_retries,
    )
    return True


#: Subtask fields that are DROPPED from plan.yaml when unset, instead of being
#: written as an empty value.
#:
#: The default for a subtask field is the opposite — ``asdict`` emits every
#: field, and the fields added over the years (``inputs``, ``target_paths``,
#: ``review_findings`` …) all appear as empty lists in plans that predate them.
#: Changing that wholesale now would rewrite all 310 live plan.yaml files on
#: their next save, which is the noise S2 refused to add for one gate field.
#:
#: So a NEW field joins this set and the old ones do not: a plan that never
#: heard of ``mutates_store`` serializes to exactly the bytes it did before the
#: field existed, and the diff of a real change stays readable. Same rule and
#: same reason as the gate's ``subject_artifact_id`` / ``subject_sha256``.
_SUBTASK_DROP_WHEN_UNSET = ("mutates_store", "job", "job_run", "replan_allowed",
                            "uses_tools", "model_ran", "parked_on_job",
                            "job_wait_done", "park_count", "restart_requeues",
                            # WP A4 — workflow-shape options
                            "review_mode", "no_replan", "wall_budget_s",
                            "budget_run", "park_cap", "deliverable",
                            "continued_from")


def _subtask_to_dict(subtask: "Subtask") -> dict:
    """Serialize ONE subtask for plan.yaml. The single writer of that shape.

    Extracted for the same reason ``_phase_to_dict`` was: ``asdict(st)`` was
    inlined in the phase builder, so the drop rule above would otherwise have
    to be repeated at every future call site that serializes a subtask.
    """
    out = asdict(subtask)
    for key in _SUBTASK_DROP_WHEN_UNSET:
        if not out.get(key):
            out.pop(key, None)
    return out


def _phase_to_dict(phase: "Phase") -> dict:
    """Serialize ONE phase for plan.yaml. The single writer of the phase shape.

    Why this is extracted (2026-07-30). Two functions write plan.yaml:
    :func:`save_plan` and :func:`update_subtask`. Each built the phase dict
    inline, and ``update_subtask``'s copy emitted only
    ``{id, name, status, subtasks}`` plus ``supersedes`` — it silently dropped
    ``serialize`` and ``decision_gate``. Since ``update_subtask`` runs on every
    single subtask status change, any phase-level gate or serialization flag was
    erased within moments of being written.

    Measured over the 310 live plan.yaml files: 0 carried ``serialize`` and 1
    carried a ``decision_gate``. The erasure had disarmed both features
    wholesale — ``get_ready_subtasks`` reads exactly these two fields to decide
    whether a phase blocks on a gate or yields one subtask at a time, so it was
    reading defaults for every task in the system.

    Duplicated dict literals across two writers is the class here, so the fix is
    one builder, not a patch to the second copy. Do NOT instead route
    ``update_subtask`` through ``save_plan``: that function also runs the C6
    enum validation and the C7 prior-status diff that emits
    ``phase_status_changed``, so routing through it would double-emit on every
    subtask update.

    Forward-looking only. Historical plans whose flags were already erased are
    NOT repaired here — the information is gone, not hidden.
    """
    phase_dict = {
        "id": phase.id,
        "name": phase.name,
        "status": phase.status,
        "subtasks": [_subtask_to_dict(st) for st in phase.subtasks],
    }
    if getattr(phase, "supersedes", None):
        phase_dict["supersedes"] = list(phase.supersedes)
    if getattr(phase, "serialize", False):
        phase_dict["serialize"] = True
    # S5 gap 4 — same drop rule as the gate subject, same reason: a phase
    # that does not arm the citation gate serializes to exactly the bytes
    # it did before the field existed.
    if getattr(phase, "quote_verification", False):
        phase_dict["quote_verification"] = True
    if getattr(phase, "replan_ids", None):
        phase_dict["replan_ids"] = list(phase.replan_ids)
    if getattr(phase, "replan_reviewed", False):
        phase_dict["replan_reviewed"] = True
    if getattr(phase, "replan_check", None):
        phase_dict["replan_check"] = dict(phase.replan_check)
    if getattr(phase, "kind", ""):
        phase_dict["kind"] = phase.kind
    if getattr(phase, "change_ids", None):
        phase_dict["change_ids"] = list(phase.change_ids)
    gate = getattr(phase, "decision_gate", None)
    if gate is not None:
        gate_dict = asdict(gate)
        # S2 — an unset subject is DROPPED rather than written as "". A
        # gate with no subject must serialize to exactly the bytes it
        # serialized to before the field existed, otherwise every legacy
        # plan.yaml rewrites itself on the first save and the diff of a
        # real change drowns in noise. ``subject_from_phase`` (S5 gap 3)
        # joins the same set for the same reason.
        for key in ("subject_artifact_id", "subject_sha256",
                    "subject_from_phase", "subject_recipe_id",
                    "subject_recipe_version", "subject_runtime", "invariant", "reask",
                    "recipe_answers"):
            if not gate_dict.get(key):
                gate_dict.pop(key, None)
        # O7 — same drop rule per option: a legacy option serializes to the
        # bytes it always did.
        for opt in gate_dict.get("options") or []:
            for key in ("effect", "sets_recipe_live"):
                if not opt.get(key):
                    opt.pop(key, None)
        phase_dict["decision_gate"] = gate_dict
    return phase_dict


# ---------------------------------------------------------------------------
# R7 — writers are three-way merges, not snapshot dumps.
#
# Every whole-document writer (save_plan, save_task_meta) used to serialise
# the caller's in-memory Task. The engine holds one Task for minutes; the API,
# the daemon and sibling threads write the same files meanwhile. The engine's
# next save wrote its stale copy back and silently reverted them: an API
# subtask update undone by a phase flip, a user's continuation deleted by a
# status write (system map 2026-09-27, R7).
#
# The fix is at the persistence boundary, not at the ~100 call sites: a Task
# remembers what it was loaded as (its BASE). A save writes, under the task
# lock, the current disk document plus ONLY what this caller changed since its
# base. A field the caller never touched keeps whatever another writer put
# there. Where both changed the same field, the caller wins — exactly the
# previous behaviour for that field, so nothing that worked gets weaker.
#
# Lists of records keyed by ``id`` (phases, subtasks, graph nodes,
# interventions) merge per record, so a record appended by another writer
# survives and a record this caller deleted stays deleted.
# ---------------------------------------------------------------------------

_MISSING = object()


def _is_id_record_list(value) -> bool:
    if not isinstance(value, list):
        return False
    ids = []
    for item in value:
        if not isinstance(item, dict) or "id" not in item:
            return False
        try:
            hash(item["id"])
        except TypeError:
            return False
        ids.append(item["id"])
    return len(ids) == len(set(ids))


def _merge3(base, mine, disk):
    """Three-way merge of JSON-shaped values. ``_MISSING`` marks absence."""
    if mine == base:
        return disk
    if disk == base:
        return mine
    present = [v for v in (base, mine, disk) if v is not _MISSING]
    if present and all(isinstance(v, dict) for v in present):
        b = base if isinstance(base, dict) else {}
        m = mine if isinstance(mine, dict) else {}
        d = disk if isinstance(disk, dict) else {}
        out = {}
        for key in list(m) + [k for k in d if k not in m]:
            merged = _merge3(b.get(key, _MISSING), m.get(key, _MISSING),
                             d.get(key, _MISSING))
            if merged is not _MISSING:
                out[key] = merged
        return out
    if present and all(_is_id_record_list(v) for v in present):
        b = {r["id"]: r for r in (base if isinstance(base, list) else [])}
        m = {r["id"]: r for r in (mine if isinstance(mine, list) else [])}
        d = {r["id"]: r for r in (disk if isinstance(disk, list) else [])}
        order = list(m) + [i for i in d if i not in m]
        out = []
        for rid in order:
            merged = _merge3(b.get(rid, _MISSING), m.get(rid, _MISSING),
                             d.get(rid, _MISSING))
            if merged is not _MISSING:
                out.append(merged)
        return out
    return mine


def _intervention_to_dict(intervention: "Intervention") -> dict:
    """Serialize ONE intervention for task.yaml. ``replan`` is dropped when
    empty, so every non-replan intervention keeps the bytes it always had."""
    out = asdict(intervention)
    if not out.get("replan"):
        out.pop("replan", None)
    # B5 — same rule: a legacy entry keeps the bytes it always had.
    if out.get("base_rev") is None:
        out.pop("base_rev", None)
    if not out.get("change"):
        out.pop("change", None)
    return out


def _plan_payload(task: "Task") -> dict:
    """The plan.yaml document for ``task`` as it stands in memory."""
    payload: dict = {"phases": [_phase_to_dict(phase) for phase in task.phases]}
    if task.graph and task.graph.nodes:
        payload["graph"] = _serialize_graph(task.graph)
    return payload


def _plan_structure(plan_data: Optional[dict]) -> list:
    """Phase and subtask ids — what 'a new plan' means for plan_created."""
    if not plan_data:
        return []
    return [
        (p.get("id"), [s.get("id") for s in (p.get("subtasks") or [])])
        for p in (plan_data.get("phases") or [])
    ]


def _parse_seconds(ts: str) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "")).timestamp()
    except (TypeError, ValueError):
        return None


def _normalize_for_write(task: "Task") -> None:
    """R9 — derived facts outrank stored decisions, at the one write boundary.

    * A ``done`` subtask that ran carries its duration. Several paths (the
      session-loop park, override, timeout mark_done, manual) wrote ``done``
      without one; it is derivable from ``started_at`` and ``completed_at``,
      so the writer derives it instead of trusting every caller to.
    * A phase is not ``done`` while a subtask in it is unfinished. The
      blocked-review Override stored ``done`` unconditionally and the UI
      showed a Done phase while 1.2 ran inside it (task-20260927-113730).
      Such a write is lowered to ``pending``; the scheduler advances it to
      ``done`` itself once the roster finishes.
    """
    now = utc_now_naive().timestamp()
    for phase in task.phases:
        for st in phase.subtasks:
            if st.status != "done" or (st.duration or 0) > 0 or not st.started_at:
                continue
            start = _parse_seconds(st.started_at)
            end = _parse_seconds(st.completed_at) if st.completed_at else now
            if start is not None and end is not None and end > start:
                st.duration = round(end - start, 3)
        if phase.status in CLOSED_PHASE_STATUSES and any(
            st.status not in FINISHED_STATUSES for st in phase.subtasks
        ):
            logger.warning(
                "[%s] phase %s written as %s with unfinished subtasks %s — "
                "stored as pending", task.id, phase.id, phase.status,
                [st.id for st in phase.subtasks if st.status not in FINISHED_STATUSES],
            )
            phase.status = "pending"


def _job_paths_in_task_dir(task: "Task", task_dir: Path) -> None:
    """A job step's relative file path names a file of its task: it is written
    absolute, so every reader (job start, the consent check, the report)
    finds the file whatever its cwd (see ``job_step.in_task_dir``)."""
    from okuro.orchestrator.job_step import in_task_dir

    for phase in task.phases:
        for st in phase.subtasks:
            job = getattr(st, "job", None)
            if isinstance(job, dict) and job.get("kind"):
                st.job = in_task_dir(job, task_dir)


def _remember_base(task: "Task") -> None:
    """Record what this Task object now agrees with on disk."""
    object.__setattr__(task, "_plan_base", _plan_payload(task))
    object.__setattr__(task, "_meta_base", _meta_payload(task))


def save_plan(task: Task, tasks_dir: Path):
    """Save the task plan with all phases and subtasks.

    R7 — a three-way merge under the task lock (see ``_merge3``): the plan on
    disk plus only what THIS caller changed since it loaded ``task``. A stale
    in-memory Task can no longer revert another writer's subtask update.

    R9 — ``_normalize_for_write`` derives duration and caps a ``done`` phase
    at its roster before anything is validated or written.

    Gate 2 §C6 — every phase.status / subtask.status / graph node status
    is validated against its enum before the file is written. A single
    invalid value aborts the whole save (ValueError) so the plan.yaml on
    disk is never inconsistent with the validator.

    Gate 2 §C3 — execution-type graph nodes are derived views: their
    status is regenerated from the matching subtask + parent phase
    BEFORE validation runs. This closes V3 / V8 / D5 by construction
    (the graph row can no longer drift from the SoT).

    ``plan_created`` is a domain event: it is emitted when a plan comes into
    being or its structure (phase and subtask ids) changes — never for a
    status save. Measured on task-20260927-113730: 11 ``plan_created`` rows
    for one plan, the last after phase 3 had finished.
    """
    _normalize_for_write(task)
    _job_paths_in_task_dir(task, Path(tasks_dir) / task.id)
    task_path = tasks_dir / task.id
    plan_path = task_path / "plan.yaml"

    with _locked_task_dir(task.id, tasks_dir):
        settled = settle_gates_by_policy(task)
        prior_plan: Optional[dict] = None
        try:
            if plan_path.exists():
                prior_plan = _yload(plan_path.read_text()) or {}
        except Exception as exc:
            logger.debug("save_plan prior read failed: %r", exc)

        mine = _plan_payload(task)
        base = getattr(task, "_plan_base", None)
        if prior_plan is None or base is None:
            merged = mine
        else:
            merged = _merge3(base, mine, prior_plan)

        # Rebuild the merged document as objects so derivation, the R9
        # normalization and C6 validation run on what is actually written,
        # not on the caller's partial view.
        view = copy.copy(task)
        view.phases = _phases_from_plan(copy.deepcopy(merged), task.id)
        view.graph = (
            _deserialize_graph(copy.deepcopy(merged["graph"]))
            if merged.get("graph") else None
        )
        _normalize_for_write(view)
        # C3 — derive execution-node status from the SoT subtask + parent
        # phase. Runs before validation so the validator sees the canonical
        # view, never a stale mirror.
        _apply_execution_node_derivation(view)
        # C6 — validate the full closed-enum surface before touching disk.
        for phase in view.phases:
            _validate_status_write("phase", phase.status)
            for st in phase.subtasks:
                _validate_status_write("subtask", st.status)
        if view.graph and view.graph.nodes:
            for node in view.graph.nodes:
                _validate_status_write(node.type, node.status)

        plan_data = _plan_payload(view)
        _atomic_write(plan_path, yaml.dump(plan_data, default_flow_style=False))
        # The caller's view is the new base: fields it did not change keep
        # following the disk on its next save.
        object.__setattr__(task, "_plan_base", mine)
        # Keep derived node statuses visible to the caller as before.
        if task.graph and task.graph.nodes:
            _apply_execution_node_derivation(task)
        if settled:
            save_task_meta(task, tasks_dir)       # the ADRs live in task.yaml

    for phase_id, gate in settled:
        row = {"type": f"await_user_decision_{gate.status}",   # resolved|skipped
               "phase_id": phase_id, "gate_id": gate.id, "by": "policy"}
        if gate.status == "resolved":
            row["selected_option_id"] = gate.selected_option_id
        append_log(task.id, row, tasks_dir)

    if _plan_structure(prior_plan) != _plan_structure(plan_data):
        log_data = {
            "type": "plan_created",
            "phases": len(view.phases),
            "subtasks": sum(len(p.subtasks) for p in view.phases),
        }
        if view.graph and view.graph.nodes:
            log_data["dag_nodes"] = len(view.graph.nodes)
            log_data["dag_edges"] = len(view.graph.edges)
        append_log(task.id, log_data, tasks_dir)

    # C7 — emit phase_status_changed for every phase that flipped status
    # since the prior on-disk plan. Catches engine.py:705 (blocked_review),
    # engine.py:2064 + 2535 (advance to done). Without this, FE consumers
    # gated on the state-change allowlist never learn about phase transitions.
    prior_phase_status = {
        p.get("id"): p.get("status", "")
        for p in ((prior_plan or {}).get("phases") or [])
        if p.get("id") is not None
    }
    for phase in view.phases:
        prior = prior_phase_status.get(phase.id)
        if prior is not None and prior != phase.status:
            try:
                append_log(task.id, {
                    "type": "phase_status_changed",
                    "phase_id": phase.id,
                    "from": prior,
                    "to": phase.status,
                }, tasks_dir)
            except Exception as exc:
                logger.warning("phase_status_changed emit failed: %r", exc)


def _serialize_graph(graph: DAGGraph) -> dict:
    nodes = []
    for n in graph.nodes:
        nd = asdict(n)
        nd["assignments"] = [asdict(a) for a in n.assignments]
        nd = {k: v for k, v in nd.items()
              if v or v == 0 or k in ("id", "type", "status", "round")}
        nodes.append(nd)
    edges = [{"from": e.source, "to": e.target} for e in graph.edges]
    return {"nodes": nodes, "edges": edges}


def _deserialize_graph(data: dict) -> DAGGraph:
    graph = DAGGraph()
    for nd in data.get("nodes", []):
        assignments = [Assignment(**a) for a in nd.pop("assignments", [])]
        node = DAGNode(
            id=nd["id"],
            type=nd["type"],
            status=nd.get("status", "pending"),
            role=nd.get("role", ""),
            source=nd.get("source", "proposed"),
            artifact=nd.get("artifact", ""),
            description=nd.get("description", ""),
            round=nd.get("round", 1),
            inputs=nd.get("inputs", []),
            assignments=assignments,
            user_statement=nd.get("user_statement", ""),
            inherits=nd.get("inherits", ""),
            authority_from=nd.get("authority_from", ""),
            context_from=nd.get("context_from", ""),
            started_at=nd.get("started_at", ""),
            completed_at=nd.get("completed_at", ""),
            duration=nd.get("duration", 0.0),
            risk=nd.get("risk", "LOW"),
            complexity=nd.get("complexity", "standard"),
            artifact_name=nd.get("artifact_name", ""),
            cli_used=nd.get("cli_used", ""),
            model_used=nd.get("model_used", ""),
            output_summary=nd.get("output_summary", ""),
            error=nd.get("error", ""),
            plan_attempts=int(nd.get("plan_attempts", 0) or 0),
            plan_error=nd.get("plan_error", ""),
            plan_gate=nd.get("plan_gate", ""),
        )
        graph.nodes.append(node)

    for ed in data.get("edges", []):
        graph.edges.append(DAGEdge(
            source=ed.get("from", ed.get("source", "")),
            target=ed.get("to", ed.get("target", "")),
        ))
    return graph


def _subtask_from_dict(raw: dict) -> Subtask:
    """Build a Subtask, ignoring keys this build does not know.

    `Subtask(**raw)` is strict: one unrecognised key raises TypeError and
    load_task dies for the whole task. That makes every field addition a
    forward-compatibility trap — a plan written by a newer build becomes
    unreadable to an older one, so a daemon running the previous release
    cannot open the task at all.

    Hit for real on 2026-07-24: `review_state` was backfilled into 20 plans
    while the live daemon still ran the prior build, and every one of those
    tasks became unloadable until the write was rolled back. Dropping unknown
    keys costs nothing (the field is simply absent, so the dataclass default
    applies) and turns a hard failure into a logged degradation.
    """
    known = {f.name for f in fields(Subtask)}
    unknown = set(raw) - known
    if unknown:
        logger.warning(
            "subtask %s: ignoring unknown field(s) %s — plan.yaml was likely "
            "written by a newer build",
            raw.get("id", "?"), ", ".join(sorted(unknown)),
        )
    return Subtask(**{k: v for k, v in raw.items() if k in known})


def _phases_from_plan(plan_data: dict, task_id: str) -> list:
    """Parse plan.yaml phases into Phase objects (shared by load and save)."""
    _STATUS_ALIASES = {"complete": "done", "completed": "done", "finished": "done"}
    phases: list = []
    for phase_dict in plan_data.get("phases", []):
        for st in phase_dict.get("subtasks", []):
            if st.get("status") in _STATUS_ALIASES:
                st["status"] = _STATUS_ALIASES[st["status"]]
        subtasks = [_subtask_from_dict(st) for st in phase_dict.get("subtasks", [])]
        raw_phase_status = phase_dict.get("status", "pending")
        gate_data = phase_dict.get("decision_gate")
        decision_gate = None
        if gate_data:
            options_raw = gate_data.get("options", []) or []
            opts = []
            for o in options_raw:
                try:
                    opts.append(DecisionGateOption(**o))
                except (TypeError, ValueError) as exc:
                    logger.warning(f"[{task_id}] skipping malformed gate option: {exc}")
            decision_gate = DecisionGate(
                id=gate_data.get("id", ""),
                prompt=gate_data.get("prompt", ""),
                options=opts,
                status=gate_data.get("status", "pending"),
                selected_option_id=gate_data.get("selected_option_id", "") or "",
                selected_rationale=gate_data.get("selected_rationale", "") or "",
                resolved_at=gate_data.get("resolved_at", "") or "",
                # S2 — absent keys load as "", which is exactly the
                # legacy gate: no subject, no hash check at resolve.
                subject_artifact_id=gate_data.get("subject_artifact_id", "") or "",
                subject_sha256=gate_data.get("subject_sha256", "") or "",
                # S5 gap 3 — absent loads as "", i.e. no late binding.
                # ``str`` because a drawn flow numbers its phases, so the
                # author writes ``subject_from_phase: 1`` and YAML hands
                # back an int.
                subject_from_phase=str(
                    gate_data.get("subject_from_phase", "") or ""),
                # O7 — absent loads as "", i.e. no Recipe subject.
                subject_recipe_id=str(
                    gate_data.get("subject_recipe_id", "") or ""),
                subject_recipe_version=str(
                    gate_data.get("subject_recipe_version", "") or ""),
                # P2 — absent loads as "", i.e. no runtime subject.
                subject_runtime=str(gate_data.get("subject_runtime", "") or ""),
                invariant=str(gate_data.get("invariant", "") or ""),
                reask=str(gate_data.get("reask", "") or ""),
                recipe_answers=[dict(e) for e in gate_data.get("recipe_answers") or []
                                if isinstance(e, dict)],
            )
        phase = Phase(
            id=phase_dict["id"],
            name=phase_dict["name"],
            status=_STATUS_ALIASES.get(raw_phase_status, raw_phase_status),
            subtasks=subtasks,
            supersedes=list(phase_dict.get("supersedes", []) or []),
            serialize=bool(phase_dict.get("serialize", False)),
            decision_gate=decision_gate,
            quote_verification=bool(phase_dict.get("quote_verification", False)),
            replan_ids=[str(x) for x in (phase_dict.get("replan_ids") or [])],
            replan_reviewed=bool(phase_dict.get("replan_reviewed", False)),
            replan_check=dict(phase_dict.get("replan_check") or {}),
            kind=str(phase_dict.get("kind", "") or ""),
            change_ids=[str(x) for x in (phase_dict.get("change_ids") or [])],
        )
        phases.append(phase)

    return phases


def load_task(task_id: str, tasks_dir: Path) -> Task:
    """Load a task from disk with all its phases and subtasks."""
    task_path = tasks_dir / task_id

    with open(task_path / "task.yaml") as f:
        task_data = _yload(f)

    # A 0-byte / malformed task.yaml parses to None. Fail with a diagnosable
    # message instead of the cryptic "'NoneType' object is not subscriptable"
    # that every poll then 500-spammed. (Writers are now atomic, so this
    # should not recur — but a clear signal beats a confusing crash.)
    if not isinstance(task_data, dict):
        raise ValueError(
            f"task.yaml for {task_id} is empty or corrupt "
            f"(parsed to {type(task_data).__name__}); cannot load task"
        )

    _STATUS_ALIASES = {"complete": "done", "completed": "done", "finished": "done"}
    raw_status = task_data["status"]
    normalized_status = _STATUS_ALIASES.get(raw_status, raw_status)
    if normalized_status != raw_status:
        logger.info(f"[{task_id}] Normalized task status '{raw_status}' → '{normalized_status}'")

    task_mode = task_data.get("mode", "auto-execute")
    delib_data = task_data.get("deliberation")
    deliberation = None
    if delib_data:
        deliberation = Deliberation(
            current_round=delib_data.get("current_round", 1),
            strategy=delib_data.get("strategy", "parallel"),
            panel=delib_data.get("panel", []),
        )
    elif task_mode == "deliberate":
        deliberation = Deliberation()

    task = Task(
        id=task_data["id"],
        description=task_data["description"],
        status=normalized_status,
        created_at=task_data["created_at"],
        preferred_cli=task_data.get("preferred_cli", ""),
        title=task_data.get("title", ""),
        current_phase=task_data.get("current_phase", 1),
        links=task_data.get("links", []) or [],
        task_type=task_data.get("task_type", "oneshot"),
        recurring_def_id=task_data.get("recurring_def_id", ""),
        source=str(task_data.get("source") or ""),
        continuation_suggestions=task_data.get("continuation_suggestions", []) or [],
        intelligence=task_data.get("intelligence", ""),
        review_trigger=task_data.get("review_trigger", ""),
        deliberate_continuations=(
            bool(task_data["deliberate_continuations"])
            if task_data.get("deliberate_continuations") is not None
            else None
        ),
        mode=task_mode,
        deliberation=deliberation,
        source_todo_id=task_data.get("source_todo_id", "") or "",
        source_thought_id=task_data.get("source_thought_id", "") or "",
        auto_approve_risk=(task_data.get("auto_approve_risk") or "none"),
        auto_approve_yes=bool(task_data.get("auto_approve_yes") or False),
        workflow_id=(task_data.get("workflow_id") or ""),
        workflow_params=dict(task_data.get("workflow_params") or {}),
        workflow_rev=int(task_data.get("workflow_rev") or 0),
        workflow_name=str(task_data.get("workflow_name") or ""),
        workflow_pin_basis=str(task_data.get("workflow_pin_basis") or ""),
        project_path=(task_data.get("project_path") or ""),
        conventions=(task_data.get("conventions") or ""),
        halt_reason=(task_data.get("halt_reason") or ""),
        halted_at=str(task_data.get("halted_at") or ""),
        verify_command=(task_data.get("verify_command") or ""),
        adrs=list(task_data.get("adrs") or []),
        revisions=[r for r in (task_data.get("revisions") or []) if isinstance(r, dict)],
        owner_questions=[q for q in (task_data.get("owner_questions") or [])
                         if isinstance(q, dict) and q.get("id")],
        gates_enabled=bool(task_data.get("gates_enabled") or False),
        fast_track=bool(task_data.get("fast_track") or False),
        plan_gate=bool(task_data.get("plan_gate") or False),
        autopilot=(None if task_data.get("autopilot") is None
                   else bool(task_data["autopilot"])),
        auto_replan=bool(task_data.get("auto_replan", True)),
        replan_review=bool(task_data.get("replan_review", True)),
        invariants=dict(task_data.get("invariants") or {}),
        pre_consent=dict(task_data.get("pre_consent") or {}),
        onboarding_request_id=str(task_data.get("onboarding_request_id") or ""),
        # P5.4 — the engine only ever sees a Task rebuilt here. Writing the
        # three Stream C fields in create_task without reading them back
        # would have moved the inert guard one layer down rather than
        # removing it: task.yaml would show a recipient and the fan-out
        # branch would still never be true.
        audience=(task_data.get("audience") or ""),
        delivery_channel=(task_data.get("delivery_channel") or ""),
        delivery_brand_id=(task_data.get("delivery_brand_id") or ""),
    )

    awaiting_raw = task_data.get("awaiting")
    if isinstance(awaiting_raw, dict) and awaiting_raw.get("kind"):
        try:
            task.awaiting = Awaiting(
                kind=str(awaiting_raw.get("kind", "")),
                message=str(awaiting_raw.get("message", "")),
                endpoint=str(awaiting_raw.get("endpoint", "")),
                method=str(awaiting_raw.get("method", "POST")),
                payload=dict(awaiting_raw.get("payload") or {}),
                since=str(awaiting_raw.get("since", "")),
            )
        except (TypeError, ValueError) as exc:
            logger.warning(f"[{task_id}] Dropping malformed awaiting block: {exc}")
            task.awaiting = None

    raw_interventions = task_data.get("interventions") or []
    for entry in raw_interventions:
        if not isinstance(entry, dict):
            continue
        try:
            kind = entry.get("kind", "continuation")
            default_source = "initial" if kind == "initial" else "user_typed"
            _delib = entry.get("deliberate", None)
            _croud = entry.get("council_round", None)
            task.interventions.append(Intervention(
                id=entry["id"],
                ts=entry["ts"],
                kind=kind,
                text=entry.get("text", ""),
                before_phase_id=int(entry.get("before_phase_id", 1)),
                source=entry.get("source") or default_source,
                deliberate=(bool(_delib) if _delib is not None else None),
                council_round=(int(_croud) if _croud is not None else None),
                replan=dict(entry.get("replan") or {}),
                base_rev=(int(entry["base_rev"]) if entry.get("base_rev") is not None
                          else None),
                change=dict(entry.get("change") or {}),
            ))
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(f"[{task_id}] Skipping malformed intervention: {exc}")

    plan_file = task_path / "plan.yaml"
    if plan_file.exists():
        with open(plan_file) as f:
            plan_data = _yload(f) or {}

        task.phases.extend(_phases_from_plan(plan_data, task_id))

        if "graph" in plan_data:
            task.graph = _deserialize_graph(plan_data["graph"])

    warnings = validate_and_warn(task)
    if warnings:
        seen = _VALIDATION_WARNING_SEEN.setdefault(task_id, set())
        for w in warnings:
            if w in seen:
                continue
            seen.add(w)
            logger.warning(f"[{task_id}] {w}")

    _remember_base(task)
    # B5 — where this task lives, for readers that only get the Task (the
    # pinned workflow snapshot sits in its directory).
    object.__setattr__(task, "_tasks_dir", tasks_dir)
    return task


def update_node(task_id: str, node_id: str, updates: dict, tasks_dir: Path):
    """Update a DAG node and log the change. Thread-safe via file locking.

    Gate 2 §C1 — locks the shared ``.plan.lock`` cohort that also covers
    task.yaml writers (save_task_meta). Re-entrant within the same thread
    via ``_locked_task_dir`` so a caller already holding the lock can call
    this without deadlocking.

    Gate 2 §C6 — invalid status enum values raise InvalidStatusError before
    the node mutation runs. Node type (position / discussion / execution)
    selects the right enum; the validator is authoritative.

    Gate 2 §C3 — for execution-type nodes a late ``done`` arriving after
    an M3 reset (current state pending+retries>0) is rejected via the
    dispatch-generation guard. Position / discussion nodes are unaffected.
    """
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        if not task.graph:
            raise ValueError(f"Task {task_id} has no DAG graph")

        node = task.graph.get_node(node_id)
        if not node:
            raise ValueError(f"Node {node_id} not found in task {task_id}")

        # C6 — validate status enum against the node's declared type.
        # Run AFTER node lookup so we know which enum applies; raises
        # before any mutation lands on disk.
        _validate_status_write(node.type, updates.get("status", ""))

        # C3 — late-write rejection (dispatch generation guard). For
        # execution nodes, check the SoT subtask's state, not the graph
        # node's (the graph row is a derived view and may already lag).
        if node.type == "execution":
            sot_status = node.status
            sot_retries = int(getattr(node, "retries", 0) or 0)
            for phase in task.phases:
                for st in phase.subtasks:
                    if st.id == node_id:
                        sot_status = st.status
                        sot_retries = int(getattr(st, "retries", 0) or 0)
                        break
                if sot_status != node.status:
                    break
            if _reject_late_done_write(
                sot_status, sot_retries, updates, "node", node_id,
            ):
                return

        for key, value in updates.items():
            if hasattr(node, key):
                setattr(node, key, value)

        # SYNC graph-node updates into the matching plan.yaml subtask so
        # the dashboard's PipelineView (which reads from task.phases via
        # state_reader.read_task_state) reflects running/done state.
        # Without this, execution nodes stayed "pending" in the UI forever
        # while actually running. Only applies to execution nodes — position
        # and discussion nodes don't have plan.yaml subtask counterparts.
        if node.type == "execution":
            for phase in task.phases:
                for st in phase.subtasks:
                    if st.id == node_id:
                        for key, value in updates.items():
                            if hasattr(st, key):
                                setattr(st, key, value)
                        break

        save_plan(task, tasks_dir)

    event_type = f"node_{updates.get('status', 'updated')}" if "status" in updates else "node_updated"
    append_log(task_id, {"type": event_type, "node": node_id, **{
        k: v for k, v in updates.items() if k != "assignments"
    }}, tasks_dir)


_META_KEYS: frozenset[str] = frozenset({
    "id", "description", "status", "created_at", "deliberate_continuations",
    "mode", "title", "preferred_cli", "intelligence", "review_trigger", "links",
    "task_type", "recurring_def_id", "source_todo_id", "source_thought_id",
    "required_roles", "continuation_suggestions", "auto_approve_risk",
    "auto_approve_yes", "workflow_id", "workflow_params", "project_path",
    "conventions", "verify_command", "halt_reason", "halted_at", "gates_enabled", "adrs",
    "deliberation", "interventions", "awaiting", "current_phase",
    "fast_track", "autopilot", "audience", "delivery_channel",
    "delivery_brand_id", "auto_replan", "invariants", "plan_gate", "pre_consent",
    "source", "onboarding_request_id",
    "replan_review",
    "revisions", "owner_questions",
    "workflow_rev", "workflow_name", "workflow_pin_basis",
})


def _meta_payload(task: "Task") -> dict:
    """The closed task.yaml schema for ``task`` as it stands in memory.

    Pure: builds from an empty dict, so absence means "not set". ``current_phase`` is derived and
    added by the writer; unknown keys are the merge's business.
    """
    task_data: dict = {}
    task_data["id"] = task.id
    task_data["description"] = task.description
    task_data["status"] = task.status
    task_data["created_at"] = task.created_at
    # Deliberation-on-continuation task-level default (tri-state). Only
    # persisted when explicitly set so unaffected tasks stay clean.
    if task.deliberate_continuations is not None:
        task_data["deliberate_continuations"] = task.deliberate_continuations
    task_data["mode"] = task.mode

    # Optional fields — present iff truthy on the in-memory object.
    if task.title:
        task_data["title"] = task.title
    if task.preferred_cli:
        task_data["preferred_cli"] = task.preferred_cli
    if task.intelligence:
        task_data["intelligence"] = task.intelligence
    if task.review_trigger:
        task_data["review_trigger"] = task.review_trigger
    if task.links:
        task_data["links"] = list(task.links)
    if task.task_type and task.task_type != "oneshot":
        task_data["task_type"] = task.task_type
    if task.recurring_def_id:
        task_data["recurring_def_id"] = task.recurring_def_id
    if task.source:
        task_data["source"] = task.source
    if task.source_todo_id:
        task_data["source_todo_id"] = task.source_todo_id
    if task.source_thought_id:
        task_data["source_thought_id"] = task.source_thought_id
    if task.required_roles:
        task_data["required_roles"] = list(task.required_roles)
    if task.continuation_suggestions:
        task_data["continuation_suggestions"] = list(task.continuation_suggestions)
    if task.auto_approve_risk and task.auto_approve_risk != "none":
        task_data["auto_approve_risk"] = task.auto_approve_risk
    if task.auto_approve_yes:
        task_data["auto_approve_yes"] = True
    # The drawn-workflow binding. Absent rather than empty when unset, so a
    # task planned by the LLM decomposer stays visibly free of it.
    if task.workflow_id:
        task_data["workflow_id"] = task.workflow_id
    if task.workflow_params:
        task_data["workflow_params"] = dict(task.workflow_params)
    if task.workflow_rev:
        task_data["workflow_rev"] = int(task.workflow_rev)
    if task.workflow_name:
        task_data["workflow_name"] = task.workflow_name
    if task.workflow_pin_basis:
        task_data["workflow_pin_basis"] = task.workflow_pin_basis
    if task.project_path:
        task_data["project_path"] = task.project_path
    if task.conventions:
        task_data["conventions"] = task.conventions
    if task.verify_command:
        task_data["verify_command"] = task.verify_command
    # Part of the closed schema now, so it round-trips instead of merely
    # surviving as an unknown key nobody claims.
    if task.halt_reason:
        task_data["halt_reason"] = task.halt_reason
    if task.halted_at:
        task_data["halted_at"] = task.halted_at
    if task.gates_enabled:
        task_data["gates_enabled"] = True
    if task.fast_track:
        task_data["fast_track"] = True
    if task.plan_gate:
        task_data["plan_gate"] = True
    # Tri-state: None inherits the global orchestrator.autopilot default.
    if task.autopilot is not None:
        task_data["autopilot"] = bool(task.autopilot)
    # Default True is the absence of the key, so existing task.yaml files keep
    # their bytes.
    if not task.auto_replan:
        task_data["auto_replan"] = False
    # WP A4 — same rule: the default (on) is the absence of the key.
    if not task.replan_review:
        task_data["replan_review"] = False
    if task.invariants:
        task_data["invariants"] = {k: dict(v) for k, v in task.invariants.items()}
    if task.pre_consent:
        task_data["pre_consent"] = dict(task.pre_consent)
    if task.onboarding_request_id:
        task_data["onboarding_request_id"] = task.onboarding_request_id
    # P5.4 — Stream C delivery; the engine only ever sees load_task().
    if task.audience:
        task_data["audience"] = task.audience
        task_data["delivery_channel"] = task.delivery_channel
        if task.delivery_brand_id:
            task_data["delivery_brand_id"] = task.delivery_brand_id
    if task.adrs:
        task_data["adrs"] = list(task.adrs)
    if task.revisions:
        task_data["revisions"] = [dict(r) for r in task.revisions]
    if task.owner_questions:
        task_data["owner_questions"] = [dict(q) for q in task.owner_questions]
    if task.deliberation:
        task_data["deliberation"] = {
            "current_round": task.deliberation.current_round,
            "strategy": task.deliberation.strategy,
            "panel": task.deliberation.panel,
        }
    if task.interventions:
        task_data["interventions"] = [_intervention_to_dict(i) for i in task.interventions]
    # C1 + C8 root — task.awaiting is part of the closed schema. The
    # in-memory value (None or an Awaiting dataclass) is the truth.
    # Pre-fix: update_task_status read disk → merged known fields →
    # wrote back; the existing awaiting block survived even when the
    # engine's in-memory ``task.awaiting`` was None (D6 / RC3).
    #
    # Gate 2 §C8 — atomic coupling enforced at the canonical writer:
    # ``task.status != "waiting_user"`` ⇒ ``task.awaiting is None``.
    # The two fields collapse to one logical state at the persistence
    # boundary. Callers (engine.py gate-resolve sites, api endpoints)
    # that flip status to ``active`` without explicitly clearing the
    # in-memory awaiting block can no longer leave the disk in a
    # divergent state. The clear-on-write direction is chosen because
    # every observed caller's intent is "leave the wait" (engine.py
    # 2730/2744/2797/2801, update_task_status). The in-memory object
    # is also aligned so a subsequent read of ``task.awaiting`` sees
    # the same view the disk reflects.
    if getattr(task, "awaiting", None):
        task_data["awaiting"] = asdict(task.awaiting)
    return task_data


def save_task_meta(task: Task, tasks_dir: Path):
    """Save task.yaml metadata without touching plan.yaml.

    Gate 2 §C1 — canonical, single locked writer for ``task.yaml``. Every
    in-process task.yaml mutation routes through this function so the
    read-modify-write cycle is serialized across threads (and engine /
    reconciler / API endpoints in the same process).

    R7 — a three-way merge (see ``_merge3``): the task.yaml on disk plus only
    the fields THIS caller changed since it loaded ``task``. A stale Task can
    no longer delete a continuation the API recorded meanwhile. The closed
    schema (``_meta_payload``) still decides what the caller's view is; the
    D6 / RC3 guarantee holds because a caller that clears ``awaiting`` has
    changed it, so its clear wins.

    Gate 2 §C6 — task.status is validated against VALID_TASK_STATUSES
    before any file I/O.

    Gate 2 §C8 — ``status != "waiting_user"`` ⇒ no ``awaiting``, enforced on
    the merged document and mirrored onto the in-memory object.
    """
    _validate_status_write("task", task.status)
    task_path = tasks_dir / task.id / "task.yaml"

    with _locked_task_dir(task.id, tasks_dir):
        if task_path.exists():
            with open(task_path) as f:
                disk = _yload(f) or {}
        else:
            disk = {}

        # C2 — task.current_phase is a derived field, recomputed by every
        # writer so the persisted value can never drift past the blocking
        # phase (D1 root).
        task.current_phase = derive_current_phase(task)
        if task.status != "waiting_user" and getattr(task, "awaiting", None):
            task.awaiting = None

        mine = _meta_payload(task)
        base = getattr(task, "_meta_base", None)
        refused = None
        if base is None:
            # No load baseline (create_task, hand-built Task): the closed
            # schema owns every known key, unknown keys survive.
            merged = {k: v for k, v in disk.items() if k not in _META_KEYS}
            merged.update(mine)
        else:
            merged = _merge3(base, mine, disk)
            if not isinstance(merged, dict):
                merged = dict(mine)
            refused = _keep_closed_record(disk, base, merged)
            if refused is not None:
                # Mirror the kept record so this caller (an engine) sees the
                # run it is on and its next write starts from it.
                task.status = merged.get("status", "")
                task.halt_reason = merged.get("halt_reason") or ""
                task.halted_at = merged.get("halted_at") or ""
                if task.status != "waiting_user":
                    task.awaiting = None
                mine = _meta_payload(task)

        # Legacy session-loop opt-out key from pre-cutover task.yaml.
        merged.pop("session_loop_enabled", None)
        merged["current_phase"] = task.current_phase
        _validate_status_write("task", merged.get("status", ""))
        if merged.get("status") != "waiting_user":
            merged.pop("awaiting", None)

        _atomic_write(task_path, yaml.dump(merged, default_flow_style=False))
        object.__setattr__(task, "_meta_base", mine)
        if refused is not None:
            _log_closed_kept(task.id, tasks_dir, disk, refused)


def mark_engine_exited(task_id: str, tasks_dir: Path, *, reason: str = "") -> None:
    """Stamp a sentinel file the liveness check honors over the spawn-grace
    window. Engine writes this on EVERY graceful return path (panel wait,
    capability gap, blocked review, decision gate, done, failed, halted).

    Without this, `_is_orchestrator_running` returns True for up to 15s
    after the engine cleanly exits, because launcher.sh's mtime is fresh
    and pid+heartbeat are absent (engine exited before the work loop wrote
    them). API endpoints that call `_ensure_engine_running` then skip the
    respawn, and the task wedges silently.

    Companion: `spawn_orchestrator` must delete this file before launching
    so a new spawn isn't treated as a dead engine. Idempotent.
    """
    try:
        path = tasks_dir / task_id / ".exited"
        path.write_text(reason or datetime.utcnow().isoformat())
    except Exception:
        pass


#: Awaiting kinds the MACHINE settles on its own — nothing is asked of a
#: person. The engine parks on them the same engineless way it parks on a
#: human gate (status ``waiting_user`` + an ``awaiting`` block, the C8
#: coupling), so the persisted status alone cannot tell the two apart.
#: Every reader that says "waiting on you" (task list, snapshot, activity
#: log, MCP status, notifications) asks :func:`waiting_on` instead.
#: ``job`` = a durable job step (okuro.jobs) is running, queued, waiting for
#: the GPU or held by the quiet window; the API's job watcher resumes the run.
MACHINE_AWAITING_KINDS: frozenset[str] = frozenset({"job"})


def waiting_on(awaiting) -> str:
    """``"machine"`` or ``"user"`` for an awaiting (object, dict or kind
    string); ``""`` when there is none. THE one definition of who a parked
    task waits on."""
    if awaiting is None or awaiting == "":
        return ""
    if isinstance(awaiting, str):
        kind = awaiting
    elif isinstance(awaiting, dict):
        kind = str(awaiting.get("kind") or "")
    else:
        kind = str(getattr(awaiting, "kind", "") or "")
    if not kind:
        return ""
    return "machine" if kind in MACHINE_AWAITING_KINDS else "user"


def set_awaiting(
    task: Task,
    tasks_dir: Path,
    *,
    kind: str,
    message: str,
    endpoint: str,
    method: str = "POST",
    payload: Optional[dict] = None,
) -> None:
    """Mark the task as blocked on user input. Persists to disk + log.

    Every engine code path that exits the work loop because it cannot
    progress without a user decision MUST call this — the alternative is
    the silent-deliberating wedge that previously left tasks stuck for
    hours with no UX surface. Status flips to 'waiting_user' so list views
    and filters can distinguish "engine working" from "engine waiting".

    SELF-HEALING PRESENTATION, and why it heals instead of refusing.
    ``payload["presentation"]`` is what the UI renders as the blocker card.
    A few call sites omit it, so those gates reach the user as a raw kind
    string. The tempting fix is to REFUSE such a payload — but 5 of the 9
    engine call sites wrap this function in ``try/except Exception`` that only
    ``logger.warning``s (e.g. "discussion set_awaiting failed: %r"). A raise
    there is swallowed, the task neither progresses nor shows a blocker, and
    the result is exactly the silent wedge the paragraph above says this
    function exists to prevent — worse than the missing card.

    So a missing presentation is BUILT here via ``humanize_gate`` and logged as
    a warning. This function must never raise for a presentation reason. The
    invariant is enforced by a TEST over the call sites
    (``tests/orchestrator/correctness/test_gate_presentation.py``), which is
    the right place for it: a test failure blocks the commit, a runtime raise
    blocks the user.
    """
    # C1 — single locked writer cohort. Both the in-memory mutation and
    # the persistence step happen under the shared task-dir lock so a
    # parallel reader (engine work-loop / reconciler) cannot observe
    # ``task.status="waiting_user"`` with ``task.awaiting=None`` or vice
    # versa on disk.
    with _locked_task_dir(task.id, tasks_dir):
        # Gate 2 §C8 — idempotency on the (kind, endpoint, message,
        # payload) tuple. Re-emitting the same wait inside the same task
        # MUST NOT append a duplicate ``awaiting_user`` event. Live
        # evidence: V4 row in 03-violation-map.md — cancelled task had
        # two ``awaiting_user blocked_review`` emits 36 s apart for the
        # same phase. The check is structural (writer-level), not
        # per-call-site, so every engine path that re-traverses a wait
        # site benefits.
        existing = getattr(task, "awaiting", None)
        new_payload = dict(payload or {})
        # Self-healing presentation — see the docstring for why this builds
        # rather than refuses. Runs BEFORE the idempotency compare so a healed
        # payload and a hand-authored one converge on the same value and a
        # re-emit still de-duplicates.
        if not new_payload.get("presentation"):
            try:
                from okuro.orchestrator.gate_messages import humanize_gate

                _healed = humanize_gate(kind, "", new_payload)
                new_payload["presentation"] = _healed.to_presentation()
                logger.warning(
                    "set_awaiting(%s) for task %s carried no presentation — "
                    "synthesized one via humanize_gate. The call site should "
                    "pass its own; see test_gate_presentation.py",
                    kind, task.id,
                )
            except Exception as exc:  # noqa: BLE001
                # NEVER raise from here: 5 of the 9 engine call sites swallow
                # exceptions into logger.warning, so a raise wedges the task
                # with no UX surface at all.
                logger.warning(
                    "set_awaiting(%s) presentation synthesis failed (%r) — "
                    "continuing without one; the gate still persists",
                    kind, exc,
                )
        if (
            existing is not None
            and existing.kind == kind
            and existing.endpoint == endpoint
            and existing.message == message
            and existing.method == method
            and existing.payload == new_payload
        ):
            # Already waiting on the same thing; keep the original
            # ``since`` timestamp so "stuck for N min" displays don't reset.
            return
        task.awaiting = Awaiting(
            kind=kind,
            message=message,
            endpoint=endpoint,
            method=method,
            payload=new_payload,
            since=datetime.utcnow().isoformat(),
        )
        task.status = "waiting_user"
        save_task_meta(task, tasks_dir)
        append_log(task.id, {
            "type": "awaiting_user",
            "kind": kind,
            # machine | user — the log row says who is being waited on, so
            # the activity log never reads "waiting on you" for a job wait.
            "waiting_on": waiting_on(kind),
            "message": message,
            "endpoint": endpoint,
            "method": method,
        }, tasks_dir)
    # NOTE: do NOT call mark_engine_exited from here. Only 2 of 5 awaiting
    # kinds (panel_confirmation, capability_gap) actually precede an engine
    # return. The other 3 (discussion_proceed, blocked_review, decision_gate)
    # fire from the still-alive work loop, and marking exit there would
    # cause the API's next _ensure_engine_running call to spawn a SECOND
    # engine concurrent with the first → live evidence: task wedged with
    # two systemd scopes both decomposing. Engine sites that actually
    # return call mark_engine_exited explicitly.


def update_task_fields(task_id: str, tasks_dir: Path, updates: dict,
                       *, unset: tuple = ()) -> dict:
    """Locked, atomic, coupled edit of named task.yaml fields (R7).

    For writers that change a field or two without holding a Task (cancel,
    resume, timeout-cap resolve, project-path declaration, suggestions). Each
    used to ``open(task.yaml, "w")`` — truncating, unlocked, racing every
    other writer. Same lock, same atomic write and same C8 coupling as
    ``save_task_meta``; only the named keys change.

    A cancel is never reopened here either (``_keep_closed_record`` with no
    baseline): these writers hold no load view, and every revive route asks
    ``revive_refusal`` before it writes, so this is the backstop.
    """
    if "status" in updates:
        _validate_status_write("task", updates["status"])
    task_path = tasks_dir / task_id / "task.yaml"
    refused = None
    with _locked_task_dir(task_id, tasks_dir):
        with open(task_path) as f:
            data = _yload(f) or {}
        disk = dict(data)
        data.update(updates)
        for key in unset:
            data.pop(key, None)
        refused = _keep_closed_record(disk, None, data)
        data = couple_task_dict(data)
        _atomic_write(task_path, yaml.dump(data, default_flow_style=False))
    if refused is not None:
        _log_closed_kept(task_id, tasks_dir, disk, refused)
    return data


#: The fields that say a run is over and how it ended.
_CLOSED_RECORD_KEYS: tuple[str, ...] = ("status", "halt_reason", "halted_at")


def closed_record(task_data: dict) -> bool:
    """True when task.yaml says the run is OVER: a terminal status other than
    ``halted`` (a halt is resumed, by okuro or the owner), the legacy
    ``cancelled`` spelling, or any record carrying the owner's cancel. The
    dict twin of ``_task_ended``."""
    status = (task_data.get("status") or "").strip().lower()
    if status in TERMINAL_TASK_STATUSES - {"halted"} or status == "cancelled":
        return True
    return is_cancelled(task_data)


def _keep_closed_record(disk: dict, base: Optional[dict], merged: dict) -> Optional[str]:
    """THE guard at the task.yaml write: no writer reopens a run that is over
    behind its back (measured 2026-10-12, task-20261012-104210: an engine the
    launcher respawned during Stop loaded ``active``, the stop landed, the
    engine parked the stopped run as ``waiting_user``).

    Keeps the disk's closed record (``_CLOSED_RECORD_KEYS``) in ``merged`` and
    returns the status the caller tried to write, or None when the write may
    land. Two rules:

    * an owner's cancel (``is_cancelled``) is never reopened — B4 refuses every
      revive verb on it, so no writer has a reason to;
    * any other closed record (done, failed, completed_partial, stopped by an
      answer) is kept against a caller whose load view (``base``) predates it.
      A caller that loaded the run closed and moves it on — Continue on a done
      or answer-stopped run — is a deliberate reopen and lands.
    """
    if not closed_record(disk):
        return None
    if all(merged.get(k) == disk.get(k) for k in _CLOSED_RECORD_KEYS):
        return None
    if is_cancelled(disk):
        # Moving between the spellings of a cancel (legacy → ``stopped``,
        # the stop door writing its record again) is not a reopen.
        if is_cancelled(merged) and merged.get("status") in (TASK_STOPPED, "cancelled"):
            return None
    else:
        if base is None:
            return None  # no load view: the dict writers' own rule is cancel-only
        if all(base.get(k) == disk.get(k) for k in ("status", "halt_reason")):
            return None
    refused = str(merged.get("status") or "")
    for k in _CLOSED_RECORD_KEYS:
        if k in disk:
            merged[k] = disk[k]
        else:
            merged.pop(k, None)
    return refused


def _log_closed_kept(task_id: str, tasks_dir: Path, disk: dict, refused: str) -> None:
    try:
        append_log(task_id, {"type": "closed_status_kept",
                             "kept": str(disk.get("status") or ""),
                             "halt_reason": str(disk.get("halt_reason") or ""),
                             "refused": refused}, tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the kept record is what matters
        logger.warning("[%s] closed_status_kept row not written: %r", task_id, exc)


def couple_task_dict(task_data: dict) -> dict:
    """Apply the C8 status/awaiting coupling to a RAW task.yaml dict (P4.10).

    ``save_task_meta`` is the canonical writer and enforces this: a task whose
    status is not ``waiting_user`` cannot carry an ``awaiting`` block. Six
    call sites flip status by loading task.yaml into a dict, editing it, and
    dumping it back — cancel, resume, resume-if-idle, timeout-cap resolve,
    the engine's exit reconciler and the watchdog. Every one of them goes
    around the invariant, and the failure is silent: the task reads as active
    while still carrying a gate, and the engine's ``_is_human_park`` parks it
    again on its first tick. That is exactly the shape P4.7 found in retry.

    Rewriting all six to construct Task objects would be a real refactor of
    working code; enforcing the same rule on the dict costs one call and
    leaves their style intact.

    Mutates and returns ``task_data`` for convenient inlining.
    """
    if task_data.get("status") != "waiting_user":
        task_data.pop("awaiting", None)
    return task_data


def refresh_awaiting_presentation(
    task: Task,
    tasks_dir: Path,
    *,
    reset_since: bool = False,
) -> dict:
    """Re-author a parked gate's card from the inputs it was built with (P2.4).

    THE PROBLEM. Gate copy is written once, by the engine, at park time — and
    a human park is engineless: the engine calls ``park_engine_exit`` and dies.
    Nothing is left running to re-render, so a card written by an older version
    of ``gate_messages`` stays on screen verbatim until the user answers it.
    Every copy fix this plan shipped reaches new gates only; the ones already
    waiting on a person — precisely the ones a person is reading — kept the old
    wording, and the only way to correct them was to re-park the task.

    WHY ``since`` IS KEPT BY DEFAULT, against the plan's literal wording.
    The plan says "fresh copy + fresh since". Fresh copy, yes. But ``since``
    answers "how long has this been waiting on you", and re-wording a card
    does not restart the wait — it is the same decision, better phrased.
    P2.2's TTL work reads ``since`` to stale-flag gates older than 48h, so a
    refresh that reset it would hand any caller a silent way to clear
    staleness. ``reset_since=True`` stays available for a genuine re-park,
    where the wait really did start over.

    Returns a small report: what changed, and whether the rebuild was possible
    at all. Gates parked before ``source`` existed cannot be rebuilt (the
    ``cause`` that selects the branch was never written down) — those come
    back ``rebuilt=False`` with the card untouched, rather than being
    re-rendered from a guessed cause into confidently wrong copy.
    """
    from okuro.orchestrator.gate_messages import rebuild

    with _locked_task_dir(task.id, tasks_dir):
        awaiting = getattr(task, "awaiting", None)
        if awaiting is None:
            return {"rebuilt": False, "reason": "no gate is open on this task"}

        payload = dict(awaiting.payload or {})
        before = payload.get("presentation") or {}
        message = rebuild(before)
        if message is None:
            return {
                "rebuilt": False,
                "reason": (
                    "this gate was parked before gates recorded what they were "
                    "built from, so its copy cannot be re-authored without "
                    "guessing why it opened"
                ),
            }

        after = message.to_presentation()
        changed = after != before
        if not changed and not reset_since:
            return {"rebuilt": True, "changed": False}

        payload["presentation"] = after
        task.awaiting = Awaiting(
            kind=awaiting.kind,
            message=message.to_message(),
            endpoint=awaiting.endpoint,
            method=awaiting.method,
            payload=payload,
            since=utc_now_naive().isoformat() if reset_since else awaiting.since,
        )
        # Status is NOT touched: the task was and remains waiting_user. Going
        # through save_task_meta keeps the C8 coupling invariant (status and
        # awaiting are written by one cohort) rather than reaching for a raw
        # YAML write — one of the six raw-writer sites P4.10 exists to close.
        save_task_meta(task, tasks_dir)

    # emit_event, NOT append_log: append_log is the raw file writer and does
    # nothing else. The C9 snapshot-cache invalidation (and with it the push
    # that reaches an open tab) is wired into emit_event's state_change pool.
    # Logging this with append_log would have left the corrected card sitting
    # in a cached snapshot — a stale-copy fix that the user cannot see is the
    # bug it set out to remove. Emitted OUTSIDE the task-dir lock: the
    # invalidation reaches into state_reader, and holding the lock across
    # that is how a cross-module deadlock starts.
    emit_event(task.id, "awaiting_refreshed", {
        "kind": awaiting.kind,
        "reset_since": reset_since,
    }, tasks_dir)

    return {"rebuilt": True, "changed": changed, "reset_since": reset_since}


def clear_awaiting(task: Task, tasks_dir: Path, *, new_status: str = "active") -> None:
    """Clear the awaiting block when user input arrives. Called by API handlers
    after they persist the user's decision and before respawning the engine.

    C1 — locks the shared task-dir cohort so the awaiting clear + status
    flip + persistence are observable as one atomic transition.
    """
    # Gate 2 §C8 sibling site — tolerate task objects without an
    # ``awaiting`` attribute. The deliberation API contract accepts any
    # task-shaped value (SimpleNamespace in tests, partial reloads after a
    # crash). Pre-fix: ``task.awaiting is None`` raised AttributeError on
    # SimpleNamespace lacking the attr, breaking test_capability_gap_api.
    current_awaiting = getattr(task, "awaiting", None)
    if current_awaiting is None and task.status != "waiting_user":
        return
    with _locked_task_dir(task.id, tasks_dir):
        prev_kind = current_awaiting.kind if current_awaiting else ""
        task.awaiting = None
        task.status = new_status
        save_task_meta(task, tasks_dir)
        append_log(task.id, {
            "type": "awaiting_user_cleared",
            "kind": prev_kind,
            "waiting_on": waiting_on(prev_kind),
            "new_status": new_status,
        }, tasks_dir)
        # ROCK-SOLID v5 P1.2 — kill pill permanence at its single choke
        # point. Every resolve path funnels through this function, but none
        # of them told the pill the gate was answered: engine.py only calls
        # _emit_orchestrator_state from the WORK LOOP, and a resolve happens
        # in the API process while the engine may be mid-park (engineless)
        # or busy on another phase's work — nothing on the resolve path ever
        # wrote a fresh state, so the heartbeat thread (if the engine is
        # still alive for other phases) kept re-broadcasting the stale
        # waiting/error row every 3s forever (measured: 347 rows, 17 min,
        # on a task with no blocker). "idle" here is deliberately transient
        # — real work re-asserts "running"/"thinking" within moments once
        # the respawned or continuing engine picks the subtask back up.
        append_log(task.id, {
            "type": "orchestrator_state",
            "state": "idle",
            "label": "",
        }, tasks_dir)


def record_intervention(
    task_id: str,
    text: str,
    tasks_dir: Path,
    kind: str = "continuation",
    before_phase_id: Optional[int] = None,
    source: str = "user_typed",
    deliberate: Optional[bool] = None,
    replan: Optional[dict] = None,
    change: Optional[dict] = None,
) -> Intervention:
    """Persist a user intervention to ``task.yaml`` under file lock.

    Called the moment a continuation arrives — BEFORE decomposition runs —
    so the prompt survives any planner crash. ``before_phase_id`` defaults
    to "next phase to be created", computed from the highest existing
    phase id + 1.

    ``source`` distinguishes free-text user prompts from agent-suggested
    continuations the user clicked-to-accept; only ``initial`` and
    ``user_typed`` surface as cards in the default flow chart view.

    B5 — THE way into the plan-change queue (``plan_queue``): a
    ``continuation``, ``replan`` or ``fanout`` entry is stamped with the plan
    revision it was made against (``base_rev``). A continuation is ``queued``
    (``change.status``) until the queue applies it — explicitly, so a phase
    appended by anything else first can no longer hide it (matrix P02). An
    explicit ``before_phase_id`` at or below the plan's last phase anchors a
    prompt that already produced its phases: recorded ``applied``.
    """
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        # UTC — every other task.yaml timestamp (created_at, awaiting.since,
        # subtask started_at/completed_at) is utcnow(). datetime.now() here
        # wrote LOCAL-naive ts, so interventions appeared offset from the UTC
        # SPAWNED markers in startup.log (a 2h skew in CEST), breaking any
        # cross-timeline ordering / "stuck for N min" math.
        now = datetime.utcnow()
        # Dedupe: continue endpoint + engine.py both call this for the
        # same prompt. Skip if the last recorded intervention has the
        # same kind+text and was written within the last 60 seconds.
        if task.interventions:
            last = task.interventions[-1]
            if last.kind == kind and last.text == text:
                try:
                    last_ts = datetime.fromisoformat(last.ts)
                    if (now - last_ts).total_seconds() < 60:
                        return last
                except ValueError:
                    pass
        max_id = max((p.id for p in task.phases), default=0)
        if before_phase_id is None:
            before_phase_id = max_id + 1
        entry = dict(change or {})
        if kind == "continuation" and not entry.get("status"):
            entry["status"] = "queued" if before_phase_id > max_id else "applied"
        intervention = Intervention(
            id=f"int-{now.strftime('%Y%m%d-%H%M%S-%f')}",
            ts=now.isoformat(),
            kind=kind,
            text=text,
            before_phase_id=before_phase_id,
            source=source,
            deliberate=deliberate,
            replan=dict(replan or {}),
            base_rev=current_plan_rev(task) if kind in QUEUE_KINDS else None,
            change=entry,
        )
        task.interventions.append(intervention)
        save_task_meta(task, tasks_dir)
        return intervention


def delete_intervention(
    task_id: str,
    intervention_id: str,
    tasks_dir: Path,
) -> Intervention:
    """Remove a not-yet-started continuation prompt from ``task.yaml``.

    Only *trailing* continuations are deletable — i.e. a continuation
    whose ``before_phase_id`` is higher than every materialized phase id,
    meaning the decomposer never turned it into a plan (the "queued, not
    yet started" prompt the user can still retract). Guards:

    - ``KeyError``   — no intervention with that id on the task.
    - ``ValueError`` — the intervention is the ``initial`` prompt, or it
                       already materialized into one or more phases
                       (``before_phase_id`` <= the highest phase id).

    Returns the removed :class:`Intervention` on success. Thread-safe via
    the per-task dir lock.
    """
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        target = next(
            (i for i in task.interventions if i.id == intervention_id), None
        )
        if target is None:
            raise KeyError(intervention_id)
        if target.kind == "initial":
            raise ValueError("the initial task prompt cannot be deleted")
        if target.kind != "continuation" or not _continuation_queued(task, target):
            raise ValueError(
                "intervention already produced phases and cannot be deleted"
            )
        task.interventions = [
            i for i in task.interventions if i.id != intervention_id
        ]
        save_task_meta(task, tasks_dir)

    # P3.4 — the deletion is consumer-visible state, so it needs a frame.
    # save_task_meta moves task.yaml's mtime, which means a cache READ
    # self-heals; what was missing is anything to trigger that read, so an
    # open page kept showing a retracted prompt until its next poll.
    #
    # Emitted at the state writer rather than at the endpoint: the API is not
    # the only caller this function can ever have, and putting it here means a
    # future caller cannot forget. OUTSIDE the lock — emit_event reaches into
    # state_reader to invalidate, and holding the task-dir lock across that
    # module boundary is a deadlock shape.
    emit_event(task_id, "intervention_deleted", {
        "intervention_id": target.id,
        "kind": target.kind,
        "before_phase_id": target.before_phase_id,
    }, tasks_dir)
    return target


def pending_continuations(task) -> list["Intervention"]:
    """Continuation interventions recorded but never decomposed into phases.

    A continuation is "queued, not yet started" when its ``before_phase_id``
    is higher than every materialized phase id — the decomposer never turned
    it into a plan. This is the durable on-disk signal used to close the
    continue-vs-resume race: when a continuation arrives for an already-`done`
    task, the ``--continue`` engine can be pre-empted by a daemon ``--resume``
    respawn before ``decompose_continuation`` runs, leaving the intervention
    orphaned and the task silently back at ``done``. Any engine that picks the
    task up drains these (see engine ``_drain_pending_continuations``), so the
    winner of the race no longer matters.

    Returns them in record order. Excludes the ``initial`` prompt.

    B5 (matrix P02) — a continuation recorded by this build says so itself
    (``change.status == "queued"``) and stays pending until a phase carries
    its id in ``change_ids``. Only a legacy entry (no ``change``) still uses
    the before_phase_id rule, which an earlier append silently defeated.
    """
    return [
        i for i in task.interventions
        if i.kind == "continuation"
        and _continuation_queued(task, i)
        # A continuation whose council round has been seeded is NOT pending:
        # its phases are deferred until the council resolves. Excluding it
        # stops the drain from re-seeding a fresh council on every engine
        # tick while positions/discussion are still running.
        and i.council_round is None
    ]


#: B5 — intervention kinds that are plan-change QUEUE entries (``plan_queue``).
QUEUE_KINDS = ("continuation", "replan", "fanout")


def current_plan_rev(task) -> int:
    """B5 — the plan revision ``task`` stands at: the last revision record's
    number (B4 ``task.revisions``), 0 for the initial plan. Every queue entry
    records it as ``base_rev``."""
    revs = [int(r.get("rev") or 0) for r in (getattr(task, "revisions", None) or [])
            if isinstance(r, dict)]
    return max(revs, default=0)


def change_stamped(task) -> set[str]:
    """Ids of the queue entries some phase was produced from (``change_ids``)."""
    out: set[str] = set()
    for p in (getattr(task, "phases", None) or []):
        out.update(getattr(p, "change_ids", None) or [])
    return out


def _continuation_queued(task, i) -> bool:
    change = getattr(i, "change", None) or {}
    if change.get("status"):
        return change["status"] == "queued" and i.id not in change_stamped(task)
    max_phase_id = max((p.id for p in task.phases), default=0)
    return i.before_phase_id > max_phase_id


#: Id prefix of the gate the re-plan review poses to the owner (approve a plan
#: change, or choose how a blocked step goes on). Such a gate is asked before
#: any other pending gate — see ``pending_decision_gates``.
REPLAN_GATE_PREFIX = "gate-replan-"

#: Lifecycle of ``Intervention.replan["status"]``. ``pending`` and
#: ``malformed`` are drained by the phase review. ``declined`` = the review
#: decided no re-plan was needed. ``malformed`` = a step's signal that could
#: not be read (replan.normalize_request) — never dropped, it goes to the owner.
REPLAN_STATUSES: frozenset[str] = frozenset(
    {"pending", "malformed", "applied", "declined", "refused", "needs_owner", "failed"})

#: Statuses the phase review consumes, and the ones that keep a phase's
#: boundary shut (a question to the owner is still open for needs_owner).
_REVIEWED_SIGNAL_STATUSES = ("pending", "malformed")
_OPEN_SIGNAL_STATUSES = ("pending", "malformed", "needs_owner")


def _signal_phase(intervention) -> Optional[int]:
    raw = (getattr(intervention, "replan", None) or {}).get("phase_id")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def pending_replans(task, phase_id: Optional[int] = None) -> list["Intervention"]:
    """Re-plan SIGNALS recorded but not yet drained, in record order.

    The phase boundary is the only re-plan decision point: a step's
    ``replan_request`` (or the engine's own phase review) is recorded as a
    ``kind="replan"`` intervention tagged with its ``phase_id``, and the
    review at the end of that phase reads all of them at once.

    A signal is pending while its status is ``pending`` AND no phase lists its
    id in ``replan_ids``. The phase check is the durable one:
    ``replace_remaining`` writes the plan first and the status second, so a
    crash between the two leaves stamped phases and the signal is not drained
    twice. ``phase_id`` narrows to the signals of one phase.

    While any is pending the task is not complete (``is_task_complete``) and
    no LATER phase dispatches (``get_ready_subtasks``); the signal's own phase
    keeps running, except the dependents a ``blocked`` signal holds
    (``held_by_signal``).
    """
    drained: set[str] = set()
    for p in (getattr(task, "phases", None) or []):
        drained.update(getattr(p, "replan_ids", None) or [])
    out = []
    for i in (getattr(task, "interventions", None) or []):
        if i.kind != "replan" or i.id in drained:
            continue
        if (getattr(i, "replan", None) or {}).get("status", "pending") not in _REVIEWED_SIGNAL_STATUSES:
            continue
        if phase_id is not None and _signal_phase(i) != phase_id:
            continue
        out.append(i)
    return out


def open_replans(task) -> list["Intervention"]:
    """Signals not yet closed: ``pending`` (waiting for the phase review) or
    ``needs_owner`` (the review put them to the owner, who has not answered).
    Both keep the boundary shut — no later phase starts and the task does not
    complete. ``pending_replans`` is the narrower set the REVIEW consumes."""
    drained: set[str] = set()
    for p in (getattr(task, "phases", None) or []):
        drained.update(getattr(p, "replan_ids", None) or [])
    return [
        i for i in (getattr(task, "interventions", None) or [])
        if i.kind == "replan" and i.id not in drained
        and (getattr(i, "replan", None) or {}).get("status", "pending")
        in _OPEN_SIGNAL_STATUSES
    ]


def held_by_signal(task) -> set[str]:
    """Not-started subtasks held by a pending ``blocked`` signal.

    A step that cannot proceed does not halt the task: it goes ``superseded``
    and holds only its not-started DEPENDENTS inside its own phase
    (transitively, along the per-phase dependency edges). Independent
    siblings run and finish, so the phase reaches its boundary and the phase
    review decides. Without the hold, ``superseded`` counts as satisfied and
    a dependent would run without the input its upstream could not produce.

    One definition for both readers: ``get_ready_subtasks`` (plan side) and
    ``deliberation.is_dispatchable`` (graph side).
    """
    # ``needs_owner`` keeps holding: the review put the blocked step to the
    # owner, and the dependents still lack its input until the owner answers
    # (the answer settles the signal another way). Drained signals hold
    # nothing — their held work was superseded by the swap. A signal closed
    # WITHOUT a swap skips what it held first (``skip_held_dependents``).
    return _held_by(task, open_replans(task))


def _blocked_sources(signals) -> dict[str, Optional[int]]:
    """``{blocked step id: its phase}`` for the ``blocked`` signals in ``signals``."""
    sources: dict[str, Optional[int]] = {}
    for i in signals:
        rp = getattr(i, "replan", None) or {}
        if (rp.get("request") or {}).get("kind") == "blocked" and rp.get("from_subtask"):
            sources[str(rp["from_subtask"])] = _signal_phase(i)
    return sources


#: Signal outcomes that close a signal with no plan swap: the plan it asked to
#: change stays as it was (``refused``: the owner kept it; ``failed``: no plan
#: could be made, or the review crashed).
CLOSED_WITHOUT_SWAP: frozenset[str] = frozenset({"refused", "failed"})


def skip_held_dependents(task, signals, why: str) -> list[str]:
    """Close what a ``blocked`` signal held, before the signal closes without
    a swap. IN PLACE on ``task``; returns the subtask ids skipped.

    The held dependents can never get the input their blocked upstream could
    not produce, so they never run: ``skipped`` with ``why``. Releasing them
    instead — the signal closed, ``held_by_signal`` lets go, ``superseded``
    counts as satisfied — ran them without that input (A7 review B1,
    measured: 1.2 became ready after a blocked 1.1's plan change failed).
    Called by ``settle_replans`` for every closure without a swap. NOT by
    the owner's "keep the current plan": his card says "The planned steps
    run as they are.", so under keep they are released and run
    (``replan.apply_owner_choice``)."""
    held = _held_by(task, [s for s in signals
                           if (getattr(s, "replan", None) or {}).get("status")
                           in _OPEN_SIGNAL_STATUSES])
    for ph in task.phases:
        for st in ph.subtasks:
            if st.id in held:
                st.status = "skipped"
                st.output_summary = why
    return sorted(held)


def held_dependents(task, signals) -> dict[str, list[str]]:
    """``{blocked step id: the not-started dependents its signal holds}`` for
    the open ``blocked`` signals in ``signals`` — what ``skip_held_dependents``
    would skip, named by the step each one needs. Read only."""
    out: dict[str, list[str]] = {}
    for s in signals:
        if (getattr(s, "replan", None) or {}).get("status") not in _OPEN_SIGNAL_STATUSES:
            continue
        held = _held_by(task, [s])
        for src in _blocked_sources([s]):
            if held:
                out[src] = sorted(set(out.get(src, [])) | held)
    return out


def _held_by(task, signals) -> set[str]:
    sources = _blocked_sources(signals)
    if not sources:
        return set()
    phase_of = {st.id: ph.id for ph in task.phases for st in ph.subtasks}
    by_id = {st.id: st for ph in task.phases for st in ph.subtasks}
    held: set[str] = set()
    frontier = set(sources)
    while frontier:
        newly: set[str] = set()
        for sid, st in by_id.items():
            if sid in held or sid in sources or st.status in FINISHED_STATUSES:
                continue
            # Held only by an upstream in its OWN phase — a later phase is
            # held by the phase barrier already.
            if any(dep in frontier and phase_of.get(dep) == phase_of.get(sid)
                   for dep in st.dependencies):
                newly.add(sid)
        held |= newly
        frontier = newly
    return held


def phase_settled(task, phase_id: int) -> bool:
    """True when the phase has reached its re-plan decision point: every
    subtask is FINISHED or held by a ``blocked`` signal. The engine's phase
    review runs here — before the next phase dispatches and before the task
    can complete."""
    phase = next((p for p in task.phases if p.id == phase_id), None)
    if phase is None:
        return False
    held = held_by_signal(task)
    return all(st.status in FINISHED_STATUSES or st.id in held for st in phase.subtasks)


def update_subtask(task_id: str, subtask_id: str, updates: dict, tasks_dir: Path):
    """Update a subtask and log the changes. Thread-safe via file locking.

    Gate 2 §C6 — invalid status enum values raise InvalidStatusError BEFORE
    the lock is acquired. The validator is authoritative at this write
    boundary; previously the engine wrote arbitrary strings and the next
    load_task call emitted a warning-only validation error.

    Gate 2 §C3 — subtask is the SoT for execution nodes; this writer
    drives the derived graph view. A late ``done`` arriving after an
    M3 reset (current pending+retries>0) is rejected via the dispatch-
    generation guard; downstream callers see no event and the prior
    reset is preserved.
    """
    _validate_status_write("subtask", updates.get("status", ""))
    # review_state is validated at the same write boundary as status — it is a
    # closed enum too, and a typo there would silently unlock or wedge the
    # dispatch guard.
    _validate_status_write("review_state", updates.get("review_state", ""))
    task_path = tasks_dir / task_id
    plan_path = task_path / "plan.yaml"

    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        # C3 — late-write rejection BEFORE any mutation. Reads the
        # persisted subtask state under the lock so reset writes from
        # a sibling caller are visible.
        for _phase in task.phases:
            for _st in _phase.subtasks:
                if _st.id == subtask_id:
                    if _reject_late_done_write(
                        _st.status,
                        int(getattr(_st, "retries", 0) or 0),
                        updates,
                        "subtask",
                        subtask_id,
                    ):
                        return
                    break
            else:
                continue
            break

        found = False
        for phase in task.phases:
            for subtask in phase.subtasks:
                if subtask.id == subtask_id:
                    for key, value in updates.items():
                        if hasattr(subtask, key):
                            setattr(subtask, key, value)
                    found = True
                    break
            if found:
                break

        if not found:
            raise ValueError(f"Subtask {subtask_id} not found in task {task_id}")

        # C3 — graph nodes type=execution are derived views. Regenerate
        # status (and the mirrored timing/error fields) from the SoT
        # subtask + parent phase BEFORE writing. Replaces the prior
        # field-by-field mirror loop, which only copied updates and
        # never reconciled with phase.status.
        if task.graph and task.graph.nodes:
            _apply_execution_node_derivation(task)

        _normalize_for_write(task)

        # Shared builder — see _phase_to_dict. This call site used to emit its
        # own literal that dropped serialize + decision_gate on every subtask
        # update, which disarmed phase gating across all 310 live plans.
        phases_data = [_phase_to_dict(phase) for phase in task.phases]

        plan_payload: dict = {"phases": phases_data}
        # Preserve the DAG block — deliberate-mode tasks store nodes
        # under plan.yaml:graph and update_subtask would otherwise drop
        # it on every write, leaving load_task with task.graph=None.
        if task.graph and task.graph.nodes:
            plan_payload["graph"] = _serialize_graph(task.graph)
        _atomic_write(plan_path, yaml.dump(plan_payload, default_flow_style=False))

    event_type = f"subtask_{updates['status']}" if "status" in updates else "subtask_updated"
    append_log(task_id, {"type": event_type, "subtask": subtask_id, **updates}, tasks_dir)


# Two ORTHOGONAL axes, deliberately NOT one set. The old single
# TERMINAL_STATUSES fused them, and every downstream pathology traced back to
# that fusion (see the module note below).
#
# SATISFIED — "this subtask's output can be depended on". Consumed by
# dependency resolution only. `failed` is absent: a dependent must NOT run on
# a failed input.
#
# FINISHED — "this subtask no longer needs the dispatcher's attention".
# Consumed by the phase barrier and completion checks. `failed` IS present: a
# permanently-failed subtask is done being worked on, whatever its outcome.
#
# Why the split exists (2026-07-24). `failed` used to be in neither role's set
# — it was simply missing from TERMINAL_STATUSES — so a permanently-failed
# subtask wedged the phase barrier and is_task_complete forever. Two separate
# workarounds papered over the wedge by force-writing `skipped` onto real
# state: the engine's cascade-skip (every transitive dependent) and the
# override endpoint (the failed subtask itself). That laundering made `skipped`
# mean three different things at once — never ran / user accepted / upstream
# dead — which in turn made recovery impossible: a cascade-skip was never
# reverted when its upstream was retried green, so a transient failure silently
# killed every later phase (task-20260724-110216 phases 5-6). Splitting the
# axes removes the wedge at its source, so neither workaround is needed and
# both were deleted.
SATISFIED_STATUSES: frozenset[str] = frozenset({"done", "skipped", "superseded"})
FINISHED_STATUSES: frozenset[str] = SATISFIED_STATUSES | frozenset({"failed"})

# B4 (root cause R6) — a CLOSED phase, in the words of how it closed. Before,
# every closed phase was written ``done``: a step a plan change replaced, a
# step an owner stop never ran and a step a skip-rounds answer jumped all read
# Done ("0/1 · DONE", matrix P01 / I06). ``done`` now means its work ran.
PHASE_REPLACED = "replaced"   # every step superseded by a plan change
PHASE_STOPPED = "stopped"     # never ran: the owner stopped the task
PHASE_SKIPPED = "skipped"     # never ran: an answer skipped it
CLOSED_PHASE_STATUSES: frozenset[str] = frozenset(
    {"done", PHASE_REPLACED, PHASE_STOPPED, PHASE_SKIPPED})


def unanswered_failures(phase) -> list[str]:
    """B4 (I07) — ids of the parts of ``phase`` that failed for good and the
    owner has not accepted (``review_state`` ``overridden`` = "failure
    accepted", ``accept_capped_subtasks``). Such a part holds its step: the
    step is not closed, the next step does not start and the task does not
    finish until the owner answers (try again, accept anyway or stop)."""
    return [st.id for st in getattr(phase, "subtasks", None) or []
            if st.status == "failed" and getattr(st, "review_state", "") != "overridden"]


def closed_phase_status(phase) -> str:
    """The status a finished phase closes with — THE one rule every closer
    uses (engine bottom-of-pass, ``close_finished_phases``, the effects):
    all superseded (or superseded + skipped) → ``replaced``; all skipped by
    an owner stop → ``stopped``; all skipped otherwise → ``skipped``; any
    work ran → ``done``."""
    subs = list(getattr(phase, "subtasks", None) or [])
    if subs and all(st.status in ("superseded", "skipped") for st in subs):
        if any(st.status == "superseded" for st in subs):
            return PHASE_REPLACED
        if all(str(getattr(st, "output_summary", "") or "").startswith(STOP_NOTE_PREFIX)
               for st in subs):
            return PHASE_STOPPED
        return PHASE_SKIPPED
    return "done"


#: The note an owner stop writes on every part it skips (gate_effects).
STOP_NOTE_PREFIX = "stopped by owner"

# In flight — counted as "running" by the phase / task aggregates. O5 adds
# ``waiting_job``: an engine job step whose durable unit is running (or
# re-queued). Deliberately NOT ``running`` itself, so every liveness reader
# that keys on ``running`` (sentinel "may be stuck", watchdog / reconciler
# orphan resets, subtask wall-clock timeouts) leaves a job wait alone.
IN_FLIGHT_STATUSES: frozenset[str] = frozenset(
    {"running", "approved", "waiting_approval", "waiting_job"})

# Subtask statuses that can be made superseded by a later continuation.
# "done" and "failed" are historical truth and never get rewritten; "running"
# must be cancelled first (which resets to pending) before supersession.
SUPERSEDEABLE_STATUSES: frozenset[str] = frozenset({"pending", "approved"})


def get_next_subtask(task: Task) -> Optional[Subtask]:
    """Find the next subtask that's ready to run."""
    statuses = {}
    for phase in task.phases:
        for subtask in phase.subtasks:
            statuses[subtask.id] = subtask.status

    for phase in task.phases:
        for subtask in phase.subtasks:
            if subtask.status in ("pending", "approved"):
                deps_satisfied = all(
                    statuses.get(dep_id) in SATISFIED_STATUSES
                    for dep_id in subtask.dependencies
                )
                if deps_satisfied:
                    return subtask
    return None


def _in_backoff(subtask) -> bool:
    nb = getattr(subtask, "not_before", "") or ""
    if not nb:
        return False
    start = _parse_seconds(nb)
    return start is not None and start > utc_now_naive().timestamp()


def recovery_wait_seconds(task: "Task") -> Optional[float]:
    """Seconds until the earliest recovery backoff expires, or None.

    The engine loop waits instead of declaring the plan stuck while a
    subtask is only waiting out its backoff.
    """
    now = utc_now_naive().timestamp()
    waits = []
    for phase in task.phases:
        for st in phase.subtasks:
            if st.status == "pending" and getattr(st, "not_before", ""):
                start = _parse_seconds(st.not_before)
                if start is not None and start > now:
                    waits.append(start - now)
    return min(waits) if waits else None


def get_ready_subtasks(task: Task, *, max_retries: Optional[int] = None) -> list[Subtask]:
    """Find ALL subtasks that are ready to run (for parallel execution).

    THE plan-side ready set — :func:`plan_dispatch` decides, this returns its
    ready list. B10: the deliberate loop's graph-side guard
    (``deliberation.is_dispatchable``) reads the same decision, so the two
    loops cannot drift apart on questions, the phase barrier or failed parts.
    """
    return plan_dispatch(task, max_retries=max_retries)[0]


def plan_dispatch(task: Task, *, max_retries: Optional[int] = None
                  ) -> tuple[list[Subtask], dict[str, str]]:
    """``(ready, held)``: the subtasks ready to run, and for every other
    subtask the short stable token of the rule that holds it (the same
    tokens ``deliberation.is_dispatchable`` returns).

    Two phase guards apply:
      1. B3 — a phase whose question is open (``gate_in_force``: pending,
         and gates on or a question that needs the owner whatever the
         setting) holds all of its subtasks until it is answered (the engine
         handles the pause; this function just hides them). The owner's plan
         approval holds EVERY phase.
      2. A phase with ``serialize=True`` returns at most one ready subtask;
         later candidates are deferred until the running one terminates.

    Gate 2 §C5 — task-level halts (``task.status`` in halt set OR
    ``task.awaiting`` of a halt-set kind) short-circuit the result. The
    parent-phase ``blocked_review`` check and the retries cap (when
    ``max_retries`` is supplied) are applied per subtask so this reader
    and the graph-side ``get_ready_nodes`` share one source of truth
    — see ``deliberation._task_halt_reason`` /
    ``deliberation.is_dispatchable``.
    """
    # C5 task-level halt — short-circuit before walking the plan. This
    # is the same predicate get_ready_nodes consults, hoisted here so
    # plan-side dispatch (auto-execute work loop) and graph-side dispatch
    # (deliberate work loop) cannot diverge on the halted / awaiting axes.
    # Local import keeps state.py and deliberation.py free of a circular
    # module dependency (deliberation already imports from state).
    from okuro.orchestrator.deliberation import (
        _task_halt_reason, _BLOCKED_PHASE_STATUSES, _DEFAULT_MAX_RETRIES,
    )

    held: dict[str, str] = {}
    halt = _task_halt_reason(task)
    if halt is not None:
        return [], {st.id: halt for p in task.phases for st in p.subtasks}

    cap = int(max_retries) if max_retries is not None else _DEFAULT_MAX_RETRIES

    done_ids = set()
    running_per_phase: dict[int, int] = {}
    for phase in task.phases:
        for subtask in phase.subtasks:
            # SATISFIED, not FINISHED — a `failed` upstream must keep its
            # dependents out of the ready set. They stay `pending` (never
            # written to disk as skipped) so retrying the upstream green makes
            # them runnable again with no revive step.
            if subtask.status in SATISFIED_STATUSES:
                done_ids.add(subtask.id)
            elif subtask.status == "running":
                running_per_phase[phase.id] = running_per_phase.get(phase.id, 0) + 1

    # Hard phase barrier (user contract, 2026-06-03). A phase may dispatch
    # ONLY when every earlier phase (lower id) is fully terminal. Phases are
    # sequential gates: a later-phase subtask never starts before all prior
    # phases complete, regardless of how sparse its own dependency edges are.
    # Without this the scheduler is purely dependency-driven, so an isolated
    # later-phase subtask (e.g. a freak-paper researcher wired only to phase 1)
    # dispatches into a free parallel slot mid-phase-1 — which breaks the
    # phase-by-phase mental model. A phase with no subtasks counts complete
    # (all([]) is True) so empty phases never stall the chain.
    # FINISHED, not SATISFIED — the barrier asks "is this phase still being
    # worked on", and a permanently-failed subtask is not. Using SATISFIED here
    # is what wedged the barrier forever behind a failed subtask.
    # B3 (I01) — a phase parked on a failed quality check is NOT finished,
    # whatever its steps read: the M3 cap leaves them ``done`` with the phase
    # ``blocked_review``, and a barrier that counted steps alone let the next
    # phase dispatch past the FAIL once a verb dropped the park record
    # (probe E3: /resume → 2.1 dispatched).
    # B4 (I07) — nor is a phase holding a part that failed and is not
    # answered: the next phase dispatched past it ("2/3 · DONE", probe P6).
    _phase_complete: dict[int, bool] = {
        p.id: (all(st.status in FINISHED_STATUSES for st in p.subtasks)
               and p.status not in _BLOCKED_PHASE_STATUSES
               and not unanswered_failures(p))
        for p in task.phases
        if isinstance(getattr(p, "id", None), int)
    }
    # B3 — the owner's plan approval keeps the strict rule: nothing runs
    # until it is answered, whichever phase it sits on.
    if any(getattr(p, "decision_gate", None) is not None
           and p.decision_gate.id == PLAN_GATE_ID and gate_in_force(task, p)
           for p in task.phases):
        return [], {st.id: "plan_approval" for p in task.phases for st in p.subtasks}

    # Re-plan primitive — the phase boundary is the only re-plan decision
    # point. A phase whose signals are not yet drained has not passed its
    # boundary, so no later phase may start: the review may supersede it.
    # Inside the signal's own phase, only a ``blocked`` step's dependents
    # are held (``held_by_signal``); everything else runs.
    _signal_phases = {
        q for q in (_signal_phase(i) for i in open_replans(task)) if q is not None
    }
    _held = held_by_signal(task)

    # Owner decision A (2026-10-12) — a quality check that is pending or
    # running holds the next step: a phase whose parts are finished is not
    # finished while its check has not settled (``phase_review_due``). Live:
    # 26.1 dispatched 14:56:19 while phase 20's check ran 14:56:32–14:57:19
    # (task-20261012-104210). A phase with a question in force is excluded:
    # it is not closed until answered, and that question does not hold the
    # next step by the barrier (owner, 2026-10-12, ``_guarded_jobs_held``).
    _check_pending = {
        p.id for p in task.phases
        if isinstance(getattr(p, "id", None), int)
        and phase_review_due(task, p) and not gate_in_force(task, p)
    }

    def _barrier(pid: int) -> Optional[str]:
        if any(q < pid for q in _signal_phases):
            return "replan_signal_pending"
        if not all(done for q, done in _phase_complete.items() if q < pid):
            return "earlier_step_open"
        if any(q < pid for q in _check_pending):
            return "earlier_check_pending"
        return None

    ready: list[Subtask] = []
    phase_ready_count: dict[int, int] = {}
    for phase in task.phases:
        def _hold_all(token: str) -> None:
            for st in phase.subtasks:
                held[st.id] = token
        # C5 — a phase in blocked_review halts every subtask underneath
        # regardless of gates_enabled: the cap-fire reset path leaves
        # subtask.status="pending" with retries==cap, and dispatching
        # again would re-open V3 / V8.
        if phase.status in _BLOCKED_PHASE_STATUSES:
            _hold_all(f"phase_status:{phase.status}")
            continue
        # Phase barrier — defer this phase until all earlier phases are done.
        pid = getattr(phase, "id", None)
        if isinstance(pid, int):
            why = _barrier(pid)
            if why is not None:
                _hold_all(why)
                continue
        # B3 — an open question holds its own step (gates on, or a question
        # that needs the owner whatever the setting: G03).
        if gate_in_force(task, phase):
            _hold_all("question_in_force")
            continue
        # Owner, 2026-10-12 — no guarded job (a download) starts while the
        # question that covers it is open, wherever it sits: a question asked
        # again on an earlier step does not hold this step by the barrier.
        _waiting_owner = _guarded_jobs_held(task, phase)
        # R14 — Phase.serialize is a contract ("will not run in parallel");
        # it used to be honoured only when gates were on.
        serialize = bool(getattr(phase, "serialize", False))
        for subtask in phase.subtasks:
            # A `failed` review holds re-dispatch until the human resolves
            # it; `overridden` does not.
            if getattr(subtask, "review_state", "") == "failed":
                held[subtask.id] = "review_state:failed"
                continue
            if subtask.id in _held:
                held[subtask.id] = "held_by_replan_signal"
                continue
            if subtask.status not in ("pending", "approved"):
                held[subtask.id] = f"status:{subtask.status}"
                continue
            if subtask.id in _waiting_owner:
                held[subtask.id] = "question_in_force"
                continue
            # Retry invariant (single source of truth — the graph-side guard
            # reads this decision; engine.handle_failure mirrors it):
            # a subtask gets ``cap`` correction attempts after its
            # first run = ``cap + 1`` total dispatches. ``retries``
            # is 0 on the first run and incremented on each FAIL.
            # handle_failure resets to ``pending`` while
            # ``retries < cap`` (final reset → retries == cap), so the
            # scheduler MUST dispatch the ``retries == cap`` attempt;
            # it refuses only ABOVE the cap. The next FAIL at
            # ``retries == cap`` hits handle_failure's cap branch,
            # which escalates via set_awaiting instead of resetting —
            # so ``retries > cap`` is a defensive backstop that, in
            # normal operation, never strands a subtask in pending.
            if int(getattr(subtask, "retries", 0) or 0) > cap:
                held[subtask.id] = "retries_cap"
                continue
            # R4 — a subtask in recovery backoff waits for its time.
            if _in_backoff(subtask):
                held[subtask.id] = "in_backoff"
                continue
            # Parked on a background job — waits for the job, not a slot
            # (orchestrator/job_park.py).
            if getattr(subtask, "parked_on_job", None):
                held[subtask.id] = "parked_on_job"
                continue
            if not all(dep_id in done_ids for dep_id in subtask.dependencies):
                held[subtask.id] = "dependencies"
                continue
            if serialize:
                already_running = running_per_phase.get(phase.id, 0)
                already_picked = phase_ready_count.get(phase.id, 0)
                if already_running + already_picked >= 1:
                    held[subtask.id] = "phase_serialized"
                    continue
                phase_ready_count[phase.id] = already_picked + 1
            ready.append(subtask)
    return ready, held


# ---------------------------------------------------------------------------
# B3 — THE QUESTION LIFECYCLE (orchestrator fix plan, matrix G01-G07 + M08).
#
#   declared → posable → posed → answered (resolved | skipped)
#                                 | retired (its step was replaced, never asked)
#                                 | void    (answered, then its step was replaced)
#
# ONE predicate decides when a question may be put to the owner
# (``question_wait_reason``); the scheduler (``get_ready_subtasks``), the
# engine's pause (``pending_decision_gates`` → ``_pause_on_pending_gate``),
# the owner surfaces (``current_decision_gate``) and completion
# (``is_task_complete``) all read it. Owner decisions 2026-10-07: D3=B (a
# plan-change question has no Skip), D5=A (a question a re-plan adds is asked
# when its step is reached, with its basis), Q3=A (an irreversible question
# never defaults to yes and never times out).
#
# This replaces "M1 strict" (every pending gate blocked ALL dispatch, so a
# question on step 5 was put to the owner before step 1 ran — with no basis,
# measured live on task-20261007-005040: make-live answered 10.8 s after a plan
# change, nothing tested). The owner's plan approval keeps the strict rule:
# nothing runs until it is answered.
# ---------------------------------------------------------------------------

#: A question whose step a plan change replaced before it was asked.
GATE_RETIRED = "retired"
#: An answer whose step a plan change replaced: it authorises nothing.
GATE_VOID = "void"
#: Every gate status. pending is the only open one.
GATE_STATUSES: frozenset[str] = frozenset(
    {"pending", "resolved", "skipped", GATE_RETIRED, GATE_VOID})


def gate_needs_owner(gate: "DecisionGate") -> bool:
    """A question no policy may settle: it approves a named subject (an
    artifact, a late-bound phase deliverable, a Recipe version) or it is the
    owner's alone (download / make-live, ``authority.owner_only``).

    One definition for two readers: ``settle_gates_by_policy`` leaves such a
    question pending when gates are off, and ``gate_in_force`` keeps it
    holding its step and posed anyway — before B3 it was left pending AND its
    step ran (matrix G03, probe P3)."""
    from okuro.orchestrator import authority as _auth

    return bool(getattr(gate, "subject_artifact_id", "")
                or getattr(gate, "subject_from_phase", "")
                or getattr(gate, "subject_recipe_id", "")
                or _auth.owner_only(gate))


def _phase_replaced(phase: "Phase") -> bool:
    """Every step of the phase was superseded or skipped by a plan change —
    nothing of it will run. An EMPTY phase (a plan-change question, a plain
    question phase) is not replaced."""
    subs = list(getattr(phase, "subtasks", None) or [])
    return bool(subs) and all(st.status in ("superseded", "skipped") for st in subs) \
        and any(st.status == "superseded" for st in subs)


def _guarded_jobs_held(task: Task, phase: "Phase") -> set[str]:
    """Ids of ``phase``'s job steps whose owner question is open: for each
    invariant guarding the step's job kind, the nearest question with that
    invariant at or before the step (``authority.guarded_parts`` read the
    other way round) is pending and in force."""
    jobs = [st for st in phase.subtasks
            if st.status == "pending" and (getattr(st, "job", None) or {}).get("kind")]
    if not jobs:
        return set()
    from okuro.orchestrator import authority as _auth
    from okuro.orchestrator.replan import invariants_for

    guards = invariants_for(task)
    earlier = sorted((p for p in task.phases if p.id <= phase.id), key=lambda p: p.id,
                     reverse=True)
    out: set[str] = set()
    for st in jobs:
        kind = str(st.job.get("kind") or "")
        for name, g in guards.items():
            if kind not in (g.get("job_kinds") or []):
                continue
            cover = next((p for p in earlier if p.decision_gate is not None
                          and _auth.gate_invariant(p.decision_gate) == name), None)
            if cover is not None and gate_in_force(task, cover):
                out.add(st.id)
    return out


def gate_in_force(task: Task, phase: "Phase") -> bool:
    """The phase's question is open AND holds its step: pending, on a phase a
    plan change did not replace, and either gates are on or the question needs
    the owner whatever the gate setting (``gate_needs_owner``)."""
    gate = getattr(phase, "decision_gate", None)
    if gate is None or getattr(gate, "status", "pending") != "pending":
        return False
    if _phase_replaced(phase):
        # Retired in effect — a question about removed work. Except an owner
        # decision: its answer IS the effect, so replacing the work around it
        # never drops it (main's rule, 3e043f27; incident 884e292f).
        from okuro.orchestrator import authority as _auth

        if not _auth.owner_decision(gate):
            return False
    return bool(getattr(task, "gates_enabled", False)) or gate_needs_owner(gate)


def _task_ended(task: Task) -> bool:
    status = (getattr(task, "status", "") or "").strip().lower()
    if status in TERMINAL_TASK_STATUSES - {"halted"} or status == "cancelled":
        return True
    return (getattr(task, "halt_reason", "") or "").strip() == CANCEL_HALT_REASON


def question_wait_reason(task: Task, phase: "Phase") -> Optional[str]:
    """None when the phase's question may be put to the owner NOW, else the
    plain reason it waits (the sentence a surface can show: "Will ask you at
    step N" and why).

    Posable iff ALL hold (system map 5c18bd87 §3c):
      1. the task has not ended (done / failed / completed_partial / stopped /
         cancelled);
      2. no plan change is queued — an open re-plan signal may remove the
         step this question is about (G02, f7d32475);
      3. every earlier phase is finished: its steps finished (a step stranded
         behind a failed one counts, as for completion), no failed quality
         check (blocked_review), no open question of its own, no machine job
         in flight (G01, G04, M08);
      4. its basis exists: a ``subject_from_phase`` phase has finished
         (``gate_is_posable``, S5 gap 3).

    "Reviewed" (the phase review at each boundary, 304ae611) is guaranteed by
    the engine's loop order — the review runs before the pause, both with
    nothing in flight — and an answer given while a review was still deciding
    is voided if that review replaces the step (``replace_remaining``).

    Two questions skip rules 2-4 by design: the owner's PLAN APPROVAL (nothing
    runs until it is answered) and a PLAN-CHANGE question (it IS the queued
    change; its signals are what hold every other question)."""
    gate = getattr(phase, "decision_gate", None)
    if gate is None or not gate_in_force(task, phase):
        return "not an open question"
    if _task_ended(task):
        return "the task has ended"
    gid = str(getattr(gate, "id", "") or "")
    if gid == PLAN_GATE_ID or gid.startswith(REPLAN_GATE_PREFIX):
        return None
    if open_replans(task):
        return "okuro is checking whether the plan must change"
    stranded = blocked_upstream_ids(task)
    for p in sorted(task.phases, key=lambda p: p.id):
        if p.id >= phase.id:
            break
        if unanswered_failures(p):
            return f"step {p.id} failed"
        if p.status in ("blocked_review",):
            from okuro.orchestrator.gate_messages import blocked_step_words

            c = next((c for c in failed_quality_checks(task) if c["phase_id"] == p.id), {})
            return f"step {p.id} " + blocked_step_words(p.id, **park_evidence(c))["claim"]
        if any(st.status == "waiting_job" for st in p.subtasks):
            return f"okuro is still working on step {p.id}"
        if any(st.status not in FINISHED_STATUSES and st.id not in stranded
               for st in p.subtasks):
            return f"needs the result of step {p.id} first"
        if gate_in_force(task, p):
            return f"the question at step {p.id} comes first"
    if not gate_is_posable(gate, {p.id: p for p in task.phases}):
        return f"needs the result of step {gate.subject_from_phase} first"
    return None


def pending_decision_gates(task: Task) -> list[tuple[int, "DecisionGate"]]:
    """(phase_id, gate) for every question that may be put to the owner NOW
    (``question_wait_reason`` is None), in the order the engine asks them:
    the plan approval first, then a plan-change question, then plan order.
    The engine pauses on the first entry; the rest of the run waits on the
    scheduler, which holds each question's own step (``get_ready_subtasks``).

    A pending question that is not posable yet is NOT returned: its earlier
    steps run first, and the next iteration after they finish surfaces it
    with its basis (B3 / D5=A; before, every pending gate was posed at once).
    With gates off only a question ``gate_needs_owner`` stays open — every
    other one was settled by policy at save time.
    """
    out: list[tuple[int, DecisionGate]] = []
    for phase in sorted(task.phases, key=lambda p: p.id):
        if question_wait_reason(task, phase) is None:
            out.append((phase.id, phase.decision_gate))

    def _rank(pg):
        gid = str(pg[1].id)
        return 0 if gid == PLAN_GATE_ID else 1 if gid.startswith(REPLAN_GATE_PREFIX) else 2
    out.sort(key=_rank)
    return out


def current_decision_gate(task: Task) -> Optional[tuple[int, "DecisionGate"]]:
    """``(phase_id, gate)`` the run is waiting on NOW, or None.

    The same answer the engine acts on: ``_pause_on_pending_gate`` poses
    ``pending_decision_gates(task)[0]`` and nothing else. Every owner surface
    (REST resolve, the gate list, the panel) reads this, so "which question
    is open" has one definition. F1, 2026-10-04: a run-1 panel listed all five
    pending gates with a Skip each and the owner skipped the consent gate from
    a list of future questions.
    """
    pending = pending_decision_gates(task)
    return pending[0] if pending else None


#: The owner's approval of a whole plan (``Task.plan_gate``).
PLAN_GATE_ID = "gate-plan-approval"
PLAN_GATE_APPROVE = "approve"
PLAN_GATE_REJECT = "reject"


def arm_plan_gate(task: "Task") -> bool:
    """Put the owner's plan approval in front of every subtask. Idempotent.

    A plain M1 decision gate, nothing new: ``pending_decision_gates`` blocks
    ALL dispatch while any gate is pending, the headless engine parks
    (waiting_user) and exits, and ``POST /api/tasks/{id}/gates/{gate}/resolve``
    resumes it. Approve continues; Reject carries ``effect: stop`` (O7), so
    the task ends stopped by the owner and no phase runs.

    Placed on the first phase without a gate of its own. A planner gate that
    already sits earlier is asked first — and nothing runs before both are
    answered, because any pending gate blocks every dispatch.

    Returns True when the plan changed (the caller saves it). Called after
    decomposition and again at every engine start, so an engine that died
    between saving the plan and arming the gate arms it on --resume.
    """
    if not getattr(task, "plan_gate", False) or not task.phases:
        return False
    if any(getattr(p, "decision_gate", None) is not None
           and p.decision_gate.id == PLAN_GATE_ID for p in task.phases):
        if not task.gates_enabled:
            task.gates_enabled = True
            return True
        return False
    free = [p for p in sorted(task.phases, key=lambda p: p.id)
            if getattr(p, "decision_gate", None) is None]
    if not free:
        # Every phase already carries a gate; each blocks all dispatch.
        task.gates_enabled = True
        return True
    n = sum(len(p.subtasks) for p in task.phases)
    free[0].decision_gate = DecisionGate(
        id=PLAN_GATE_ID,
        prompt=(f"Approve this plan ({len(task.phases)} phase(s), {n} step(s))? "
                "Nothing runs until you do. Steps that change the host still "
                "ask you again one by one."),
        options=[
            DecisionGateOption(id=PLAN_GATE_APPROVE, label="Approve the plan",
                               description="Run the plan. Risky steps still ask first."),
            DecisionGateOption(id=PLAN_GATE_REJECT, label="Reject the plan",
                               description="Stop the task. Nothing runs.",
                               effect="stop"),
        ],
    )
    task.gates_enabled = True
    return True


class GateNotCurrentError(ValueError):
    """An owner tried to answer a gate the run has not reached. ValueError so
    every existing 409 mapping carries the message unchanged."""


def gate_is_posable(gate: "DecisionGate", phases_by_id: dict) -> bool:
    """Can this gate be put to the user YET — not may it, but CAN it.

    S5 gap 3 gave a gate the right to name the PHASE whose deliverable the
    decision is about instead of an artifact id, because a plan written
    before its own phases have run cannot name one. That right collides
    head-on with the strict rule above: a pending gate blocks ALL dispatch,
    including the phase that would produce its subject.

    The collision is not hypothetical and it is not confined to one flow.
    Any plan with a late-bound gate downstream of the work it judges parks
    on its FIRST engine iteration: ``pending_decision_gates`` returns the
    gate, ``wait_for_decision`` tries to bind it, the subject phase has
    produced nothing, and the gate is refused with ``gate_subject_unbound``
    — before the subject phase has ever been dispatched. The task then sits
    in ``waiting_user`` on a question nobody can answer, which is the exact
    wedge shape that held the structural role-maintenance run from
    2026-09-21 to 2026-09-30.

    So "pending" is split from "posable". A gate whose ``subject_from_phase``
    names a phase that has not reached a terminal aggregate state is not yet
    a question — it is a question about a document that does not exist. It
    is skipped here, the phases in front of it run, and the NEXT iteration
    after that phase finishes surfaces it normally with a subject to bind.

    A gate naming a phase the plan does not have is posable, deliberately:
    that is an authoring mistake, and the refusal belongs in
    ``wait_for_decision`` where the message names the gate and the phase,
    not in a silent skip here that would make the gate disappear.
    """
    want = str(getattr(gate, "subject_from_phase", "") or "")
    if not want:
        return True
    subject_phase = phases_by_id.get(_as_phase_id(want))
    if subject_phase is None:
        return True
    return phase_aggregate_state(subject_phase) in _CURRENT_PHASE_TERMINAL_STATES


def _as_phase_id(value: str):
    """``subject_from_phase`` as a phase id, or the raw string if it is not one.

    The field is stored as a string because ``DecisionGate`` normalises every
    subject key to one, while ``Phase.id`` is an int. A lookup that skipped
    this conversion would miss every phase and report every late-bound gate
    as posable, which is the bug this function exists inside of.
    """
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return value


GATES_OFF_RATIONALE = (
    "Decision gates are off for this task — the planner's recommended option "
    "was locked without asking."
)


def settle_gates_by_policy(task: Task) -> list[tuple[int, "DecisionGate"]]:
    """With gates OFF, a planned gate is decided by its recommendation (R1).

    ``pending_decision_gates`` returns nothing when ``gates_enabled`` is
    False, so a gate the planner emitted (intelligence=max plans for gates;
    ``--auto-execute`` then turns them off) used to stay ``pending`` forever:
    no pause, no locked option, no ADR — the downstream briefs never learned
    what was decided. It now resolves exactly as a user lock would, with the
    recommended option, and says so in its rationale. A gate without a
    recommendation is skipped: nothing is invented. Gates that carry a
    subject (S2) are left alone — those approve a specific text.

    "CARRY A SUBJECT" INCLUDES A LATE-BOUND ONE. The clause was written when
    ``subject_artifact_id`` was the only way to name one, so it read the id
    and nothing else. S5 gap 3 added ``subject_from_phase``: a gate that
    names the PHASE whose deliverable it approves, because the plan was
    written before that artifact existed. The reason the clause exists —
    this gate approves a specific text, and nothing may approve or discard a
    text on its own — does not depend on WHEN the text gets named. Reading
    only the id left a late-bound gate looking like a plain one, and a plain
    gate with no recommended option is marked ``skipped``, which lets the
    phase behind it dispatch. For the roles-structure flow that is an
    unattended weekly write to role bodies with nobody having said yes.

    Mutates ``task`` (gate fields + ``task.adrs``); returns what it settled.
    """
    if getattr(task, "gates_enabled", False):
        return []
    from okuro.orchestrator import authority as _auth

    settled: list[tuple[int, DecisionGate]] = []
    now = utc_now_naive().isoformat()
    for phase in task.phases:
        gate = getattr(phase, "decision_gate", None)
        # A subject (artifact, late-bound phase, O7 Recipe version) or an
        # owner-only question (B1/D1: download / make-live) is never answered
        # by the policy. It stays pending and — B3, G03 — holds its step and
        # is posed (``gate_needs_owner`` / ``gate_in_force``).
        if gate is None or gate.status != "pending" or gate_needs_owner(gate):
            continue
        option = next((o for o in gate.options if o.recommended), None)
        gate.resolved_at = now
        gate.selected_rationale = GATES_OFF_RATIONALE
        if option is None:
            gate.status = "skipped"
        else:
            gate.status = "resolved"
            gate.selected_option_id = option.id
            task.adrs = list(task.adrs) + [{
                "gate_id": gate.id,
                "phase_id": phase.id,
                "prompt": gate.prompt,
                "options": [asdict(o) for o in gate.options],
                "selected_option_id": option.id,
                "selected_label": option.label,
                "selected_rationale": gate.selected_rationale,
                "resolved_at": now,
                "resolved_by": "policy",
                "decision": _auth.decision_record(
                    task, phase.id, gate, option, actor=_auth.POLICY, surface="policy"),
            }]
        settled.append((phase.id, gate))
    return settled


def _verify_gate_subject_or_raise(gate: "DecisionGate") -> None:
    """S2 — refuse to lock an ADR whose basis moved.

    A no-op for a gate with no ``subject_artifact_id``, which is every
    gate that existed before this field, so legacy resolves never touch
    the artifact store at all.

    Every refusal message is built by the exception itself — it names the
    artifact and says the basis moved, because that message is what the
    user reads in the 409 and in the TTY, and "sha256 mismatch" tells
    them nothing they can act on.

    MUTATES the gate in the one case where the subject was named but
    never pinned: the current hash is written and the resolve proceeds.
    The caller is inside ``resolve_decision_gate``'s file lock and saves
    the plan afterwards, so the pin lands with the rest of the decision.
    """
    aid = getattr(gate, "subject_artifact_id", "") or ""
    if not aid:
        return

    from okuro.orchestrator.gate_subject import SubjectError, verify_gate_subject

    try:
        check = verify_gate_subject(
            aid, getattr(gate, "subject_sha256", "") or "", gate_id=gate.id,
        )
    except SubjectError as exc:
        # ValueError keeps this function's contract and the endpoint's 409
        # mapping. `from exc` keeps the SubjectError as __cause__, which is
        # how the engine tells "your basis moved" apart from "that is not
        # an option" without re-querying the store and racing itself.
        raise ValueError(str(exc)) from exc

    if check.recorded_now:
        gate.subject_sha256 = check.sha256
        logger.info(
            "gate %s: subject %s carried no hash — pinned %s at resolve time",
            gate.id, aid, check.sha256[:12],
        )


def resolve_decision_gate(
    task_id: str,
    phase_id: int,
    selected_option_id: str,
    rationale: str,
    tasks_dir: Path,
    skipped: bool = False,
    *,
    skip_means_stop: bool = True,
    require_current: bool = False,
    actor: str = "unknown",
    surface: str = "",
    levers: Optional[dict] = None,
    amount_gb: Optional[float] = None,
    recipe_id: str = "",
    recipe_version: Optional[int] = None,
) -> dict:
    """Lock a user decision into the phase gate AND append an ADR to
    task.adrs under file lock. Emits `await_user_decision_resolved` or
    `await_user_decision_skipped` event. Returns the ADR dict that was
    appended (empty dict when skipped).

    Raises ValueError when the phase or gate is missing, when the gate is
    already resolved, or when ``selected_option_id`` does not match any
    option on the gate.

    S2 — SUBJECT VERIFICATION. When the gate carries a
    ``subject_artifact_id``, the artifact's body is re-hashed here and
    compared against the ``subject_sha256`` recorded when the gate was
    posed. A mismatch, or an artifact that no longer exists, raises
    ValueError and the gate STAYS PENDING: the user is approving a
    specific text, and text that moved underneath them is a different
    decision. The resulting ADR carries both fields, so the approval
    names its basis forever.

    ``skipped=True`` IS ALLOWED REGARDLESS — a skip is not an approval.
    Nothing is locked, no ADR is written, and refusing the skip would
    strand a task whose basis moved with no way out but an abort. The
    verification exists to stop a stale APPROVAL, not to stop a user
    from declining to decide.

    F1 — SKIP ON A GATE WITH A STOP OPTION IS A STOP (owner decision
    2026-10-04, memory 28ae9df5). With ``skip_means_stop`` (the default) a
    skip on a gate offering an ``effect: stop`` option resolves AS that
    option: gate ``resolved``, an ADR with ``resolved_via: "skip"``, and the
    stop effect applied. Never a consent effect: a skip pins no subject,
    checks no basis and never moves a Recipe live (``sets_recipe_live`` is
    stripped before the Recipe seam). A gate with NO stop option keeps the
    legacy skip (a6b42ca9): ``skipped``, no ADR, the gated phase runs.
    ``skip_means_stop=False`` is for system skips that are not an owner
    answer — the parked-cancel path, which halts the task itself.

    ``require_current`` — owner surfaces pass True: a gate that is not
    ``current_decision_gate(task)`` raises :class:`GateNotCurrentError`
    (a ValueError → 409) and nothing is written. The engine's own callers
    answer the gate it just posed and leave it False.

    B1 — WHO ANSWERED. ``actor`` (owner | autopilot | policy | agent |
    unknown) and ``surface`` are bound by the CALLER from the surface that
    authenticated the answer; nothing here defaults to the owner. A download
    or make-live question (``authority.owner_only``) refuses every answer and
    owner skip that is not the owner's (:class:`authority.AuthorityRefused`, a
    ValueError → 409; the gate stays pending). An owner answer through
    ``surface="pre-consent"`` is accepted only when the task's pre-consent
    really answers that option (``authority.pre_consent_option``). Every ADR
    carries ``resolved_by`` + the decision record ``decision``
    (``authority.decision_record``). A system skip (``skip_means_stop=False``)
    answers nothing and is not checked.

    O9 = A — an option with ``amount: "gb"`` needs ``amount_gb``, a positive
    finite number of GB (ValueError otherwise, the gate stays pending); any
    other option refuses one. On a download question about a step that
    stopped at its byte cap, the answer raises that step's cap to the bytes
    it wrote + ``amount_gb`` (or to its listed size) before the decision
    record is built, so the record binds to the new cap
    (``authority.apply_size_answer``).

    LEVERS W2 (2.5) — a KEEP answer curates the levers of the version it
    keeps: ``levers`` (structured {keep|drop: [ids], rename|says: {id: text}})
    and curation lines in ``rationale`` ("drop: a, b") are checked under the
    lock (an unknown lever = ValueError, gate pending), recorded in the ADR
    (``levers_curation``) and written INTO the kept version after the save
    (gate_effects.apply_lever_curation — the owner's answer only). A FIX
    answer's words are translated to lever deltas BEFORE the lock (an LLM
    call must not hold it) and ride in the ADR (``lever_deltas``) into the
    next round's brief; no lever matched = today's behaviour.

    GO-LIVE PER RECIPE (owner, 2026-10-15) — a make-live question bound from
    a test step (``golive.applies``) is answered per Recipe: ``live`` /
    ``improve`` (the note in ``rationale`` is required) / ``drop`` about
    ``recipe_id`` (default: the Recipe asked now). Each answer writes its own
    ADR naming its Recipe; ``live`` moves that version live after the save.
    The gate stays pending until every Recipe has its answer (``golive``).
    The plan's own stop option and a skip keep their meaning: stop the whole
    question.
    """
    adr: dict = {}
    option = None
    recipe_option = None
    skip_as_stop = False
    effect_summary: dict = {}
    curation: Optional[dict] = None
    deltas: Optional[dict] = None
    golive_out: Optional[dict] = None
    if not skipped and selected_option_id == "fix" and str(rationale or "").strip():
        try:
            from okuro.orchestrator import gate_effects as _ge0

            _t0 = load_task(task_id, tasks_dir)
            _p0 = next((p for p in _t0.phases if p.id == phase_id), None)
            if _p0 is not None and _p0.decision_gate is not None:
                deltas = _ge0.fix_lever_deltas(_t0, _p0.decision_gate, "fix", rationale)
        except Exception as exc:  # noqa: BLE001 — the words still reach the brief
            logger.warning("gate on phase %s: fix words not translated — %s", phase_id, exc)
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        target_phase: Optional[Phase] = None
        for phase in task.phases:
            if phase.id == phase_id:
                target_phase = phase
                break
        if target_phase is None:
            raise ValueError(f"Phase {phase_id} not found in task {task_id}")
        gate = target_phase.decision_gate
        if gate is None:
            raise ValueError(f"Phase {phase_id} has no decision_gate")
        if gate.status != "pending":
            raise ValueError(f"Gate {gate.id} already {gate.status}")
        if require_current:
            cur = current_decision_gate(task)
            if cur is None or cur[0] != phase_id:
                where = (f"the run is waiting on gate {cur[1].id} (step {cur[0]})"
                         if cur else "the run is not waiting on any gate")
                raise GateNotCurrentError(
                    f"Gate {gate.id} cannot be answered yet — {where}. "
                    "A gate can be answered or skipped once the run reaches it.")

        # B3 (G07, owner decision D3=B) — a plan-change question has no Skip:
        # use the new plan, keep the current one, or stop. Before, Skip there
        # resolved as its stop option and ended the whole task. A system skip
        # (skip_means_stop=False: the parked-cancel path) is not an answer.
        if skipped and skip_means_stop and str(gate.id).startswith(REPLAN_GATE_PREFIX):
            raise ValueError(
                f"Gate {gate.id} is a plan-change question and has no Skip — choose one "
                "of its answers: use the new plan, keep the current plan, or stop.")

        from okuro.orchestrator import authority as _auth
        from okuro.orchestrator import gate_effects as _ge
        if not (skipped and not skip_means_stop):
            # B1 — before anything is touched: refused = still pending.
            _auth.check_answer(gate, actor, surface)
            if surface == _auth.SURFACE_PRE_CONSENT:
                want = _auth.pre_consent_option(task, phase_id, gate)
                if skipped or want is None or want != selected_option_id:
                    raise _auth.AuthorityRefused(
                        f"Gate {gate.id}: the pre-consent does not answer this question "
                        "— it covers only the downloads you named, within their budget")
        if skipped and skip_means_stop:
            option = _ge.stop_option(gate)
            skip_as_stop = option is not None

        from okuro.orchestrator import golive as _gl
        if not skipped and _gl.applies(gate) and _gl.answer_of(gate, selected_option_id):
            # One Recipe's answer; who may answer was checked above.
            golive_out = _gl.answer(task, phase_id, gate, option_id=selected_option_id,
                                    note=rationale, actor=actor, surface=surface,
                                    tasks_dir=tasks_dir, recipe_id=recipe_id,
                                    recipe_version=recipe_version, levers=levers)
            adr = golive_out["adr"]
            effect_summary = {k: adr[k] for k in ("effect", "skipped_phases", "skipped_subtasks",
                                                  "skipped_gates", "signal", "improve")
                              if k in adr}
            if not golive_out["resolved"]:
                # The question goes on with the next Recipe: the parked
                # payload asks about it (what a payload reader sees is what
                # the owner is asked).
                _gl.refresh_awaiting(task, gate)
        elif skipped and not skip_as_stop:
            gate.status = "skipped"
            gate.resolved_at = datetime.utcnow().isoformat()
        else:
            if skip_as_stop:
                # F1 — a stop needs no basis: nothing is approved, so the
                # subject is neither verified nor pinned, and the Recipe
                # seam below gets an option that can never set anything live.
                recipe_option = replace(option, sets_recipe_live=False)
                why = ("owner skipped the gate — a skip on a gate with a "
                       "stop option means stop")
                rationale = f"{why}: {rationale}" if rationale else why
            else:
                # S2 — the basis is checked BEFORE the option, because a
                # decision made against text that moved is not a decision
                # worth validating. Nothing above this line has mutated the
                # gate, so either raise leaves it pending on disk.
                _verify_gate_subject_or_raise(gate)
                option = next(
                    (o for o in gate.options if o.id == selected_option_id),
                    None,
                )
                if option is None:
                    raise ValueError(
                        f"Option {selected_option_id!r} not on gate {gate.id} "
                        f"(have: {[o.id for o in gate.options]})"
                    )
                recipe_option = option
                # O9 = A — the number an "allow up to M GB more" carries.
                amount_gb = _auth.check_amount(option, amount_gb)
                # O7 — a Recipe subject is pinned (if still late-bound) and a
                # keep that cannot land is refused while the gate is pending.
                if _ge.has_recipe_subject(gate):
                    _ge.pin_recipe_subject(gate, task=task)
                    _ge.precheck_recipe_keep(gate, option, task=task)
                # Levers W2 — a keep's curation is checked while the gate
                # is still pending: a refusal leaves it pending on disk.
                curation = _ge.prepare_curation(task, gate, option, rationale, levers)
            gate.status = "resolved"
            gate.selected_option_id = option.id
            gate.selected_rationale = rationale or ""
            gate.resolved_at = datetime.utcnow().isoformat()
            adr = {
                "gate_id": gate.id,
                "phase_id": phase_id,
                "prompt": gate.prompt,
                "options": [asdict(o) for o in gate.options],
                "selected_option_id": option.id,
                "selected_label": option.label,
                "selected_rationale": gate.selected_rationale,
                "resolved_at": gate.resolved_at,
            }
            # F1 — the audit says what the owner pressed, not just where it
            # landed: an ADR for a skip that became a stop.
            if skip_as_stop:
                adr["resolved_via"] = "skip"
            # O9 = A / O3 = C — a stopped download's new cap, before the
            # record, so the record binds to it.
            size_answer = ({} if skip_as_stop else
                           _auth.apply_size_answer(task, phase_id, gate, option, amount_gb))
            # B1 — who answered, through which surface, about what, on
            # which plan revision. Built before the effect runs.
            adr["resolved_by"] = actor
            adr["decision"] = _auth.decision_record(
                task, phase_id, gate, option, actor=actor, surface=surface,
                pre_consent_id=((task.pre_consent or {}).get("id", "")
                                if surface == _auth.SURFACE_PRE_CONSENT else ""))
            if size_answer:
                adr["decision"].update(size_answer)
                adr.update(size_answer)
            # S2 — only a gate that HAD a subject records one. A legacy
            # gate's ADR keeps the exact shape every existing consumer
            # (brief injection, term-consistency check) already reads.
            if gate.subject_artifact_id:
                adr["subject_artifact_id"] = gate.subject_artifact_id
                adr["subject_sha256"] = gate.subject_sha256
            # O7 — same rule: only a Recipe-subject gate records one, only
            # an option with an effect records it.
            if gate.subject_recipe_id:
                adr["subject_recipe_id"] = gate.subject_recipe_id
                adr["subject_recipe_version"] = gate.subject_recipe_version
            # Levers W2 — only an answer that carries one records one.
            if curation:
                adr["levers_curation"] = curation
            if deltas and option.id == "fix":
                adr["lever_deltas"] = deltas
            # Applied BEFORE anything is saved: an effect the plan cannot
            # honour raises and the gate stays pending on disk.
            effect_summary = _ge.apply_effect(task, phase_id, gate, option)
            if effect_summary:
                adr.update(effect_summary)
            task.adrs = list(task.adrs) + [adr]

        save_plan(task, tasks_dir)
        save_task_meta(task, tasks_dir)
        # The reference this answer's own effects hand on names THIS gate,
        # also when another gate under its id is now the one asked.
        from okuro.orchestrator.gate_identity import decision_ref as _decision_ref

        ref = _decision_ref(task_id, task, target_phase)

    if golive_out is not None:
        _golive_after_save(task_id, phase_id, gate, golive_out, effect_summary, tasks_dir,
                           ref=ref)
        return adr
    if skipped and not skip_as_stop:
        append_log(task_id, {
            "type": "await_user_decision_skipped",
            "phase_id": phase_id,
            "gate_id": gate.id,
        }, tasks_dir)
    else:
        append_log(task_id, {
            "type": "await_user_decision_resolved",
            "phase_id": phase_id,
            "gate_id": gate.id,
            "selected_option_id": gate.selected_option_id,
            **({"resolved_via": "skip"} if skip_as_stop else {}),
        }, tasks_dir)
        # O7 — literal event types (the C7 allowlist scan reads literals).
        if effect_summary.get("effect") == "stop":
            append_log(task_id, {
                "type": "task_stopped_by_owner",
                "phase_id": phase_id,
                "gate_id": gate.id,
                **effect_summary,
            }, tasks_dir)
        elif effect_summary:
            append_log(task_id, {
                "type": "gate_effect_applied",
                "phase_id": phase_id,
                "gate_id": gate.id,
                **effect_summary,
            }, tasks_dir)
        # fb55aa4a — a keep / stop answer on a plan-change question is
        # traceable in the activity log, like an asked or applied change.
        if effect_summary.get("effect") in ("replan_revert", "stop"):
            from okuro.orchestrator.replan import record_owner_answer
            try:
                record_owner_answer(task, gate, option, effect_summary["effect"], tasks_dir)
            except Exception as exc:  # noqa: BLE001 — the decision stands
                logger.warning("gate %s: plan-change answer not logged — %s", gate.id, exc)
        # O7 — the Recipe side, AFTER the save: set_live verifies its
        # decision_ref by loading this task and requires a RESOLVED gate.
        from okuro.orchestrator import gate_effects as _ge
        if recipe_option is not None and _ge.has_recipe_subject(gate):
            try:
                rec = _ge.on_gate_resolved(
                    task_id, gate, recipe_option, tasks_dir,
                    effect=effect_summary.get("effect", ""), ref=ref)
                if rec:
                    append_log(task_id, {
                        "type": "recipe_decision_recorded",
                        "gate_id": gate.id,
                        "recipe_id": gate.subject_recipe_id,
                        "recipe_version": gate.subject_recipe_version,
                        "decision_event": rec.get("decision_event"),
                        "set_live": bool(rec.get("live")),
                    }, tasks_dir)
            except Exception as exc:  # noqa: BLE001 — the decision stands
                logger.warning("gate %s: recipe decision not recorded — %s",
                               gate.id, exc)
                append_log(task_id, {
                    "type": "recipe_decision_failed",
                    "gate_id": gate.id,
                    "recipe_id": gate.subject_recipe_id,
                    "recipe_version": gate.subject_recipe_version,
                    "reason": str(exc),
                }, tasks_dir)
        # Levers W2 — the curated levers go INTO the kept version, AFTER the
        # save (curate_levers verifies this gate's resolved owner answer).
        if curation:
            try:
                got = _ge.apply_lever_curation(task_id, gate, curation, tasks_dir, ref=ref)
                append_log(task_id, {
                    "type": "levers_curated",
                    "gate_id": gate.id,
                    "recipe_id": curation["recipe_id"],
                    "recipe_version": curation["version"],
                    **(got.get("report") or {}),
                }, tasks_dir)
            except Exception as exc:  # noqa: BLE001 — the decision stands
                logger.warning("gate %s: levers not curated — %s", gate.id, exc)
                append_log(task_id, {
                    "type": "levers_curation_failed",
                    "gate_id": gate.id,
                    "recipe_id": curation["recipe_id"],
                    "recipe_version": curation["version"],
                    "reason": str(exc),
                }, tasks_dir)
    return adr


def _golive_after_save(task_id: str, phase_id: int, gate: "DecisionGate", out: dict,
                       effect_summary: dict, tasks_dir: Path, *, ref: str = "") -> None:
    """Go-live per Recipe, AFTER the save: the activity rows of one Recipe's
    answer and its Recipe side (``golive.after_answer``: the decision event;
    ``live`` moves the live pointer, which verifies this answer)."""
    from okuro.orchestrator import gate_effects as _ge
    from okuro.orchestrator import golive as _gl

    entry, one = out["entry"], out["gate"]
    append_log(task_id, {
        "type": "recipe_question_answered",
        "phase_id": phase_id,
        "gate_id": gate.id,
        "recipe_id": entry["recipe_id"],
        "recipe_version": int(entry["version"]),
        "selected_option_id": entry["answer"],
        "resolved_by": entry.get("actor", ""),
    }, tasks_dir)
    if out["resolved"]:
        append_log(task_id, {
            "type": "await_user_decision_resolved",
            "phase_id": phase_id,
            "gate_id": gate.id,
            "selected_option_id": gate.selected_option_id,
        }, tasks_dir)
        if effect_summary.get("effect") == "stop":
            append_log(task_id, {
                "type": "task_stopped_by_owner",
                "phase_id": phase_id,
                "gate_id": gate.id,
                **effect_summary,
            }, tasks_dir)
        elif effect_summary:
            append_log(task_id, {
                "type": "gate_effect_applied",
                "phase_id": phase_id,
                "gate_id": gate.id,
                **effect_summary,
            }, tasks_dir)
    try:
        rec = _gl.after_answer(task_id, out, tasks_dir, ref=ref)
        append_log(task_id, {
            "type": "recipe_decision_recorded",
            "gate_id": gate.id,
            "recipe_id": one.subject_recipe_id,
            "recipe_version": one.subject_recipe_version,
            "decision_event": rec.get("decision_event"),
            "set_live": bool(rec.get("live")),
        }, tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the answer stands
        logger.warning("gate %s: recipe decision not recorded — %s", gate.id, exc)
        append_log(task_id, {
            "type": "recipe_decision_failed",
            "gate_id": gate.id,
            "recipe_id": one.subject_recipe_id,
            "recipe_version": one.subject_recipe_version,
            "reason": str(exc),
        }, tasks_dir)
    if out.get("curation"):
        try:
            got = _ge.apply_lever_curation(task_id, gate, out["curation"], tasks_dir, ref=ref)
            append_log(task_id, {
                "type": "levers_curated",
                "gate_id": gate.id,
                "recipe_id": out["curation"]["recipe_id"],
                "recipe_version": out["curation"]["version"],
                **(got.get("report") or {}),
            }, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — the answer stands
            logger.warning("gate %s: levers not curated — %s", gate.id, exc)
            append_log(task_id, {
                "type": "levers_curation_failed",
                "gate_id": gate.id,
                "recipe_id": out["curation"]["recipe_id"],
                "recipe_version": out["curation"]["version"],
                "reason": str(exc),
            }, tasks_dir)


def lock_blocked_review_decision(
    task_id: str,
    phase_id: int,
    subtask_id: str,
    decision: str,
    tasks_dir: Path,
    *,
    rationale: str = "",
    chosen_label: str = "",
    rejected_labels: Optional[list[str]] = None,
    findings: Optional[list] = None,
    actor: str = "",
    surface: str = "",
) -> dict:
    """Lock a free-form user adjudication of a blocked_review NEEDS_USER finding.

    ``actor`` / ``surface`` — who answered, through which surface (B1). The
    ADR names them (``resolved_by``) like every other answer record: only an
    answer that names the owner closes the AI's open questions on the step
    (owner_questions.answer_closing).

    Unlike :func:`resolve_decision_gate`, this needs NO pre-existing
    ``decision_gate`` on the phase — the reviewer can escalate any phase to
    NEEDS_USER, and the user's decision must be capturable there. It:

      1. Appends an ADR to ``task.adrs`` — so the decision is durable AND the
         deterministic term-consistency check can enforce it on every future
         round (``chosen_label``/``rejected_labels`` become the ADR options the
         check derives drift terms from). This is what closes the gap where a
         deliberation task never locked a decision to check against.
      2. Stamps the decision onto the implicated subtask's ``decision_guidance``
         so ``build_role_prompt`` LEADS the re-dispatch with it as authoritative
         — the agent applies the call instead of re-inventing one each round.
      3. Resets the implicated subtask + its phase to ``pending`` for a scoped,
         DECIDED re-dispatch (not a blind retry).

    All mutations happen under the task-dir file lock and persist via
    ``save_plan`` (subtask/phase + decision_guidance → plan.yaml) and
    ``save_task_meta`` (adrs → task.yaml). Returns the appended ADR dict.
    """
    rejected_labels = list(rejected_labels or [])
    findings = list(findings or [])
    adr: dict = {}
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        target_phase: Optional[Phase] = next(
            (p for p in task.phases if p.id == phase_id), None,
        )
        if target_phase is None:
            raise ValueError(f"Phase {phase_id} not found in task {task_id}")

        # Options carry the chosen + rejected labels so
        # _superseded_terms_from_adrs can derive enforcement terms. Free-text
        # decisions with no chosen/rejected still record the ADR (durable +
        # rendered into the brief) — they just don't drive the term check.
        options: list[dict] = []
        if chosen_label:
            options.append({"id": "chosen", "label": chosen_label, "description": ""})
        for i, rl in enumerate(rejected_labels):
            options.append({
                "id": f"rejected-{i}", "label": rl,
                "description": "rejected by user decision",
            })
        resolved_at = datetime.utcnow().isoformat()
        adr = {
            "gate_id": f"blocked-review-decision-p{phase_id}-{subtask_id}",
            "phase_id": phase_id,
            "prompt": f"User decision on blocked_review (phase {phase_id}, {subtask_id})",
            "options": options,
            "selected_option_id": "chosen" if chosen_label else "",
            "selected_label": chosen_label or decision,
            "selected_rationale": rationale or decision,
            "resolved_at": resolved_at,
            "source": "blocked_review_decide",
        }
        if actor:
            adr.update(resolved_by=actor, surface=surface)
        task.adrs = list(task.adrs) + [adr]

        target_phase.status = "pending"
        for st in target_phase.subtasks:
            if st.id != subtask_id:
                continue
            st.decision_guidance = list(getattr(st, "decision_guidance", []) or []) + [{
                "decision": decision, "rationale": rationale, "ts": resolved_at,
            }]
            if findings:
                st.review_findings = list(findings)
            if st.status in ("done", "failed", "skipped"):
                st.status = "pending"
                st.retries = 0
                st.error = ""
                # Clear the review lock. get_ready_subtasks skips any subtask
                # with review_state == "failed" (and deliberation
                # .is_dispatchable mirrors it), so resetting status alone left
                # the subtask pending-but-undispatchable — the engine parked
                # again immediately and the user's decision achieved nothing.
                # The retry and override paths already do this; Decide was the
                # one revival path that did not. A DECIDED re-dispatch is
                # entitled to a fresh verdict, exactly like a retry.
                st.review_state = "not_reviewed"

        save_plan(task, tasks_dir)
        save_task_meta(task, tasks_dir)

    append_log(task_id, {
        "type": "blocked_review_decided",
        "phase_id": phase_id,
        "subtask": subtask_id,
        "decision": (decision or "")[:300],
        "chosen_label": chosen_label,
        "rejected_labels": rejected_labels,
    }, tasks_dir)
    return adr


def is_phase_complete(task: Task, phase_id: int) -> bool:
    for phase in task.phases:
        if phase.id == phase_id:
            return all(st.status in FINISHED_STATUSES for st in phase.subtasks)
    return False


#: Notes an accept-anyway writes into a part's output summary ({by} = who).
ACCEPT_NOTE = "[review overridden by {by} — reviewer FAIL accepted; deliverable retained as-is]"
ACCEPT_FAILURE_NOTE = "[failure accepted by {by} — no deliverable was produced; task continued]"


def accept_capped_subtasks(phase, has_deliverable, *, by: str = "user") -> list:
    """THE accept-anyway core (owner route and engine autopilot alike):
    accept each part whose check failed, branching on EVIDENCE.

    * a deliverable exists → ``done`` + review-overridden note — only the
      REVIEW is overridden, the work shipped;
    * no deliverable → stays ``failed`` + failure-accepted note.

    ``review_state`` becomes ``overridden`` either way (the feed reads it:
    "accepted anyway"). ``has_deliverable(subtask_id)`` answers the evidence
    question. Mutates the phase; the caller persists. Returns accepted ids."""
    accepted: list = []
    for st in phase.subtasks or []:
        unresolved_review = getattr(st, "review_state", "") == "failed"
        if st.status != "failed" and not unresolved_review:
            continue
        sid = str(st.id)
        if st.status == "done" or has_deliverable(sid):
            st.status = "done"
            st.error = ""
            note = ACCEPT_NOTE.format(by=by)
        else:
            note = ACCEPT_FAILURE_NOTE.format(by=by)
        st.review_state = "overridden"
        st.output_summary = ((st.output_summary or "").rstrip() + "\n" + note).strip()
        accepted.append(sid)
    return accepted


def phase_closable(task: Task, phase) -> bool:
    """``phase`` is finished but not yet marked: every subtask finished, no
    question in force on it (:func:`gate_in_force`), and not already
    ``done`` / ``blocked_review``. THE one closability predicate: the
    engine's bottom-of-pass advance and :func:`close_finished_phases` both
    use it."""
    if phase.status in CLOSED_PHASE_STATUSES or phase.status == "blocked_review":
        return False
    # B3: a question that holds its step (gate_in_force) keeps the step open
    # — also an EMPTY step (a gate-only phase), whose subtasks are vacuously
    # finished. A pending question that is not in force (gates off, nobody
    # needs to answer it) does not.
    if gate_in_force(task, phase):
        return False
    # B4 (I07) — a part that failed and is not answered keeps its step open.
    if unanswered_failures(phase):
        return False
    return is_phase_complete(task, phase.id)


def phase_review_on(task: Task) -> bool:
    """Whether a finished phase gets the M3 quality check: gates on, or a
    deliberate run (wired in deliberate mode since P0-1, whatever the gate
    setting)."""
    return bool(getattr(task, "gates_enabled", False)) or getattr(task, "mode", "") == "deliberate"


def phase_review_due(task: Task, phase) -> bool:
    """THE one "this phase's quality check has not settled" predicate: the
    engine's bottom-of-pass advance WILL run the M3 check on ``phase`` and
    it has not run to a verdict yet (pending, or running now).

    The persisted signal is the phase status: the advance reviews a finished
    phase and closes it in the same pass (``done``); a FAIL resets its parts
    (not finished any more) or parks it (``blocked_review``). So a finished,
    still-open phase that the check covers is exactly a check not settled.

    A phase the check never covers is never due — gates off on a phase-loop
    run, no parts, only job steps (settled by exit code), every part
    replaced, every part's drawn node set ``review: off`` (WP A4), a planned
    reviewer part (pre-M3 plans), or parallel siblings
    with no edges (divergent by design: the next phase is checked) — so the
    owner decision A barrier (2026-10-12) cannot wedge on a check that will
    never run. ``_run_phase_review_gates`` skips by this same predicate."""
    if not phase_review_on(task):
        return False
    if phase.status in CLOSED_PHASE_STATUSES or phase.status == "blocked_review":
        return False
    subs = list(getattr(phase, "subtasks", None) or [])
    if not subs or not all(st.status in FINISHED_STATUSES for st in subs):
        return False
    if all(getattr(st, "job", None) for st in subs):
        return False
    reviewable = [st for st in subs if st.status != "superseded"]
    if not reviewable:
        return False
    # WP A4 — every part's drawn node said ``review: off``: no check runs on
    # this phase, so none is ever due (the barrier must not wait for one).
    from okuro.orchestrator.reviewer.profiles import REVIEW_OFF, phase_review_mode

    if phase_review_mode(reviewable) == REVIEW_OFF:
        return False
    from okuro.orchestrator.reviewer.pipeline import has_planned_reviewer

    if has_planned_reviewer(phase):
        return False
    if len(reviewable) >= 2 and all(not (getattr(st, "dependencies", None) or [])
                                    for st in reviewable):
        return False
    return True


def close_finished_phases(task: Task, tasks_dir: Path) -> list[int]:
    """Close every :func:`phase_closable` phase with its
    :func:`closed_phase_status` (``set_phase_status``: persisted +
    ``phase_status_changed``). Idempotent; returns the ids closed.

    The engine closes phases at the bottom of a loop pass, after the M3
    review. A task whose last step settles while the engine is parked (a job
    step: the watcher resumes a FRESH engine) finalizes at the top of that
    engine's first pass, so the bottom never ran for the last phase —
    task-20261010-010639 / task-20261009-093533 ended ``done`` with phase 3
    still ``pending``. The engine now calls this before finalizing; the
    one-time repair of finished tasks (:func:`repair_unclosed_phases`) too."""
    closed: list[int] = []
    for phase in task.phases:
        if phase_closable(task, phase):
            set_phase_status(task, phase, closed_phase_status(phase), tasks_dir)
            closed.append(phase.id)
    return closed


#: task statuses the one-time phase repair may touch — finished runs only
_REPAIRABLE_TASK_STATUSES = ("done", "completed_partial", "stopped")


def repair_unclosed_phases(tasks_dir: Path, *, apply: bool = False) -> list[dict]:
    """One-time repair: finished tasks (``done`` / ``completed_partial``)
    whose every subtask is finished and whose every gate is answered, but
    with a phase still not ``done``. Dry run by default: returns
    ``[{task_id, status, phases}]`` of what WOULD change; ``apply=True``
    closes those phases (:func:`close_finished_phases`). Idempotent — a
    second ``apply`` finds nothing. A task that is still running, holds an
    unfinished subtask or an unanswered gate is never touched."""
    out: list[dict] = []
    for task_dir in sorted(Path(tasks_dir).glob("task-*")):
        if not (task_dir / "task.yaml").exists():
            continue
        try:
            task = load_task(task_dir.name, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — one unreadable task must not stop the sweep
            logger.warning("repair_unclosed_phases: %s unreadable: %r", task_dir.name, exc)
            continue
        if task.status not in _REPAIRABLE_TASK_STATUSES:
            continue
        if any(st.status not in FINISHED_STATUSES for ph in task.phases for st in ph.subtasks):
            continue
        if any(getattr(ph, "decision_gate", None) is not None
               and ph.decision_gate.status == "pending" for ph in task.phases):
            continue
        ids = [ph.id for ph in task.phases if phase_closable(task, ph)]
        if not ids:
            continue
        if apply:
            ids = close_finished_phases(task, tasks_dir)
        out.append({"task_id": task.id, "status": task.status, "phases": ids})
    return out


def blocked_upstream_ids(task: Task) -> set[str]:
    """Subtask ids that cannot run because an ancestor finished unsatisfied.

    DERIVED, never persisted. This replaces the engine's old cascade-skip,
    which wrote ``status="skipped"`` onto every transitive dependent of a
    permanently-failed subtask. That write was the bug: it was a snapshot of a
    condition ("upstream is dead") stored as terminal fact, and nothing ever
    re-derived it. Retrying the upstream green left the dependents skipped
    forever, silently killing every later phase.

    Computing it per call means the blocked set follows upstream status for
    free — the instant a failed ancestor turns `done`, its dependents drop out
    of this set and the scheduler picks them up on the next loop. No revive
    step exists because none can be forgotten.

    A subtask is blocked when any transitive dependency is FINISHED but not
    SATISFIED (i.e. `failed`). Subtasks already finished are never blocked.
    """
    by_id = {st.id: st for phase in task.phases for st in phase.subtasks}
    dead = {
        sid for sid, st in by_id.items()
        if st.status in FINISHED_STATUSES and st.status not in SATISFIED_STATUSES
    }
    if not dead:
        return set()

    blocked: set[str] = set()
    # Fixpoint: a subtask blocked by a dead ancestor is itself an ancestor
    # that will never satisfy, so its own dependents are blocked too.
    frontier = set(dead)
    while frontier:
        newly: set[str] = set()
        for sid, st in by_id.items():
            if sid in blocked or sid in dead:
                continue
            if st.status in FINISHED_STATUSES:
                continue
            if any(dep in frontier for dep in st.dependencies):
                newly.add(sid)
        if not newly:
            break
        blocked |= newly
        frontier = newly
    return blocked


def is_task_complete(task: Task) -> bool:
    # A task with a blocked/halt phase is BY DEFINITION not complete —
    # even if that phase's subtasks all read "done". The retry-cap
    # escalation parks a capped subtask at status="done" and flips the
    # PHASE to blocked_review + set_awaiting; without this guard the loop
    # top would see all-done subtasks, declare success, and silently
    # override the escalation (false pass). Reuse the same blocked-phase
    # set the scheduler consults (_BLOCKED_PHASE_STATUSES) so completion
    # and dispatch share one definition of "this phase halts progress".
    from okuro.orchestrator.deliberation import _BLOCKED_PHASE_STATUSES
    # A subtask stranded behind a failed ancestor will never become runnable,
    # so it counts as complete-for-this-task — otherwise the engine spins on a
    # ready set that is permanently empty. It stays `pending` on disk (NOT
    # skipped), so retrying the ancestor revives it. See blocked_upstream_ids.
    stranded = blocked_upstream_ids(task)
    for phase in task.phases:
        if phase.status in _BLOCKED_PHASE_STATUSES:
            return False
        # B4 (I07) — a failure nobody answered is not an end: the engine
        # asks the owner (try again / accept anyway / stop) instead.
        if unanswered_failures(phase):
            return False
        for st in phase.subtasks:
            if st.status not in FINISHED_STATUSES and st.id not in stranded:
                return False
    # A re-plan signal not yet closed is remaining work: the step that sent it
    # may have been the last subtask, and finalizing here would drop it. A
    # signal put to the owner counts too — its question is an empty phase
    # with a gate, which the subtask walk above cannot see.
    if open_replans(task):
        return False
    # B8 (P12) — an owner follow-up not planned yet is remaining work: a run
    # whose other work was done ended `done` with the follow-up unplanned.
    if pending_continuations(task):
        return False
    # B3 (G05) — a task never completes with a question open. An open
    # question on a phase with no open work of its own (an empty question
    # phase, a gate whose step already ran) is invisible to the walk above;
    # the engine poses it instead of finalizing (probe P14: it finalized
    # ``done`` and the question was never asked).
    if any(gate_in_force(task, p) for p in task.phases):
        return False
    return True


# ---------------------------------------------------------------------------
# C2 — single canonical derivation for phase aggregate state + current_phase.
#
# `phase_aggregate_state(phase)` is the one place that combines
# `phase.status` (persisted) with the subtask roster to produce the FE-visible
# lifecycle label. Every reader (snapshot, summary, detail) imports it.
#
# `derive_current_phase(task)` is the one place that picks "which phase is the
# task focused on". A phase is treated as terminal-for-the-walk when its
# aggregate state is `done` or `skipped` — `blocked_review` counts as
# non-terminal so a blocked phase 2 anchors current_phase=2 instead of
# silently advancing to phase 4 just because every subtask is `done`
# (D1 — the cancelled-task replica reproduces exactly that drift).
# ---------------------------------------------------------------------------

# Phase-aggregate states that mean "this phase no longer needs the engine's
# attention" for the purposes of the current_phase walk. `blocked_review` is
# explicitly NOT in this set — the walk anchors on the blocking phase.
_CURRENT_PHASE_TERMINAL_STATES: frozenset[str] = frozenset(
    {"done", PHASE_SKIPPED, PHASE_REPLACED, PHASE_STOPPED})


def phase_aggregate_state(phase: "Phase") -> str:
    """Return the canonical lifecycle label for a phase.

    Order matters:
      1. persisted `blocked_review` wins outright; persisted `done` wins only
         while every subtask is FINISHED (R9 — derivation outranks a stale
         stored decision)
      2. pending decision_gate → `awaiting_decision`
      3. any subtask running/approved/waiting_approval → `running`
      4. all subtasks done (+failed=0) → `done`
      5. any subtask failed and nothing else running → `failed`
      6. fallthrough → `pending`

    Returns one of: pending, running, blocked_review, awaiting_decision,
    done, failed — and (B4) replaced, stopped, skipped for a phase none of
    whose work ran: derived from the roster, so a phase an older engine
    stored ``done`` over its superseded parts reads replaced too.
    """
    subtasks = list(getattr(phase, "subtasks", []) or [])
    total = len(subtasks)
    running = sum(
        1 for s in subtasks if s.status in IN_FLIGHT_STATUSES
    )
    done = sum(1 for s in subtasks if s.status in ("done", "skipped", "superseded"))
    failed = sum(1 for s in subtasks if s.status == "failed")
    pending = total - running - done - failed

    declared = getattr(phase, "status", "") or "pending"
    if declared == "blocked_review":
        return "blocked_review"
    if total and all(s.status in ("superseded", "skipped") for s in subtasks):
        if declared in (PHASE_REPLACED, PHASE_STOPPED, PHASE_SKIPPED):
            return declared
        return closed_phase_status(phase)
    # R9 — a stored ``done`` is honoured only while the roster agrees. The
    # Override used to store it over a pending subtask and the UI showed a
    # Done phase with work still running in it.
    if declared == "done" and all(s.status in FINISHED_STATUSES for s in subtasks):
        return "done"

    gate = getattr(phase, "decision_gate", None)
    if gate is not None and getattr(gate, "status", "") == "pending":
        return "awaiting_decision"
    if running > 0:
        return "running"
    if total > 0 and done == total:
        return "done"
    if failed > 0 and (running + pending) == 0:
        return "failed"
    return "pending"


def derive_current_phase(task: "Task") -> int:
    """Canonical derivation for `task.current_phase`.

    Walks phases in order; returns the id of the first phase whose
    aggregate state is non-terminal-for-the-walk. `blocked_review` counts
    as non-terminal so the current_phase anchors on the blocker rather
    than jumping past it (D1 / screenshot bug class).

    If all phases are terminal, returns the last phase id (the task is
    effectively done — `set_task_status` will flip task.status to "done"
    on the same write). If the task has no phases yet (planner in flight),
    returns 1 — the conventional bootstrap value.
    """
    phases = list(getattr(task, "phases", []) or [])
    if not phases:
        return 1
    for phase in phases:
        if phase_aggregate_state(phase) not in _CURRENT_PHASE_TERMINAL_STATES:
            return phase.id
    return phases[-1].id


# ---------------------------------------------------------------------------
# Derive canonical task.status from primitive state — STEP 1 of the canonical
# state migration. Pre-fix task.status was written in 30+ engine sites with no
# invariants, leading to "DELIBERATING during execution", "active with no
# subtasks running", and the blocked_review/parallel-phase contradiction
# documented in docs/audit-2026-05-26/01-backend-state-machine.md §2.4.
#
# Contract:
#   - Engine NEVER writes task.status directly. All writes go through
#     set_task_status() which calls derive_task_status() and persists.
#   - Derivation reads ONLY: task.awaiting, task.phases, gates, and the
#     prior status (for terminal stickiness — done/failed/halted/blocked
#     never auto-revert).
#   - Output is one of TaskLifecycle values — a closed enum FE switches on.
# ---------------------------------------------------------------------------

# `completed_partial` — the task ran to the end of what was reachable, but at
# least one subtask failed permanently or was stranded behind one. Distinct
# from `done` on purpose: before the FINISHED/SATISFIED split a task whose
# later phases had been cascade-skipped still reported a clean `done`, which
# is what let two hollow phases ship unnoticed (task-20260724-110216).
#
# `stopped` (B4, owner decisions D6 / W1 = A) — the run ended because the
# owner said so: a rejected plan, an answer whose effect is stop, or a cancel
# (then ``halt_reason`` is ``cancelled``). Never `done`: the to-do it came
# from stays open and no success notice goes out. Before, an owner stop
# finalized `done` and only ``halt_reason`` said otherwise (matrix I05/I06).
TASK_STOPPED = "stopped"
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {"done", "failed", "halted", "completed_partial", TASK_STOPPED}
)


# Q3 (system map 2026-09-27) — a subtask the user shipped past its review via
# Override makes the task completed_partial, named, rather than a clean done.
# One switch, so the decision can be reversed in one line.
UNREVIEWED_WORK_IS_PARTIAL = True


# R8 — the ONE answer to "should an engine be driving this task right now?".
# The crash reconcile, the daemon's resume sweep, the GET-path reconciler and
# the snapshot used four different sets; a deliberate task whose engine died
# stayed 'deliberating' forever because none of the controllers covered it.
DRIVEN_STATUSES: frozenset[str] = frozenset({
    "pending", "planning", "active", "deliberating", "awaiting_decision",
})
# halt_reason written by an ABNORMAL engine exit. Such a task is resumed
# automatically (bounded by the daemon's respawn cap); a halt with any other
# reason — a cancel, a human halt — is left to the human.
CRASH_HALT_REASON = "engine_crash"


# halt_reason a human cancel writes (api/main.py _cancel_task and
# _halt_parked_task). A cancelled task is CLOSED: no path revives it.
CANCEL_HALT_REASON = "cancelled"

#: Every way a stopped task can be started again. Each API route, the MCP
#: tools that post to them, and the engine CLI (``--resume``/``--continue``)
#: ask ``revive_refusal`` with one of these before touching the task.
REVIVE_VERBS: tuple[str, ...] = (
    "retry", "resume", "continue", "approve", "gate", "override", "restore",
)
# A done task has nothing left to retry, resume or answer; adding work to it
# (continue) and rolling it back (restore) stay open.
_DONE_REFUSES: frozenset[str] = frozenset({"retry", "resume", "approve", "gate", "override"})


def is_cancelled(task_data: dict) -> bool:
    """True when a human cancelled this task — whatever status it now shows.

    Keyed on ``halt_reason``, not on ``status``, on purpose: before the revive
    guard a task-level Retry flipped a cancelled task to ``active`` and the
    engine parked it as ``waiting_user`` with ``halt_reason: cancelled`` still
    on it (task-20261004-090903). The reason is the durable record of the
    cancel; the status is what a revive path overwrote.
    """
    if (task_data.get("status") or "").strip().lower() == "cancelled":
        return True  # legacy spelling
    return (task_data.get("halt_reason") or "").strip() == CANCEL_HALT_REASON


def revive_refusal(task_data: dict, verb: str) -> Optional[str]:
    """The ONE answer to "may ``verb`` start this stopped task again?".

    Returns ``None`` when allowed, else the plain reason to show the caller.

    | task                      | refused verbs                                   |
    |---------------------------|-------------------------------------------------|
    | cancelled (any status)    | all of REVIVE_VERBS                             |
    | done                      | retry, resume, approve, gate, override          |
    | stopped (owner stop)      | retry, resume, approve, gate, override          |
    | failed / completed_partial / halted (other reason) | none — Retry/Resume are the remedy |
    """
    if verb not in REVIVE_VERBS:
        raise ValueError(f"unknown revive verb {verb!r}")
    if is_cancelled(task_data):
        return ("This task was cancelled, and a cancelled task stays closed — "
                f"{verb} would start it again. Start a new run instead.")
    status = (task_data.get("status") or "").strip().lower()
    if status == "done" and verb in _DONE_REFUSES:
        return (f"This task is done — there is nothing left to {verb}. "
                "Use Continue to add work to it.")
    if status == TASK_STOPPED and verb in _DONE_REFUSES:
        return (f"This task was stopped by your answer — there is nothing left to "
                f"{verb}. Use Continue to add work to it.")
    return None


def failed_quality_checks(task: "Task") -> list[dict]:
    """B3 (I01) — every step parked on a failed quality check (phase
    ``blocked_review``): ``{phase_id, subtask_ids, findings, issue}``.

    Derived from the CAUSE (the phase status), never from the park record:
    a verb that drops ``awaiting`` does not make the check pass. Findings come
    from the park record when it names this phase, else from the steps'
    ``review_findings``."""
    out: list[dict] = []
    aw = getattr(task, "awaiting", None)
    aw_payload = (getattr(aw, "payload", None) or {}) if aw is not None else {}
    for phase in sorted(getattr(task, "phases", None) or [], key=lambda p: p.id):
        if getattr(phase, "status", "") != "blocked_review":
            continue
        findings: list = []
        if (aw is not None and getattr(aw, "kind", "") == "blocked_review"
                and str(aw_payload.get("phase_id", "")) == str(phase.id)):
            findings = list(aw_payload.get("critic_findings") or [])
        if not findings:
            for st in phase.subtasks:
                findings.extend(getattr(st, "review_findings", None) or [])
        sids = [st.id for st in phase.subtasks
                if st.status == "failed" or getattr(st, "review_state", "") == "failed"]
        issue = ""
        for f in findings:
            if isinstance(f, dict):
                issue = str(f.get("summary") or f.get("title") or f.get("finding") or "")
            elif f:
                issue = str(f)
            if issue:
                break
        park = (aw_payload if aw is not None and getattr(aw, "kind", "") == "blocked_review"
                and str(aw_payload.get("phase_id", "")) == str(phase.id) else {})
        out.append({"phase_id": phase.id, "subtask_ids": sids,
                    "findings": findings, "issue": issue[:300],
                    # the park's own evidence: what the words may claim
                    "verdict": str(park.get("verdict") or ""),
                    "cause": str(park.get("cause") or ""),
                    "reason": str(park.get("reason") or ""),
                    "presentation": dict(park.get("presentation") or {})})
    return out


def park_evidence(check: dict) -> dict:
    """The keyword arguments ``gate_messages.blocked_step_words`` reads from
    one :func:`failed_quality_checks` entry."""
    return {"verdict": check.get("verdict") or "", "cause": check.get("cause") or "",
            "reason": check.get("reason") or "", "findings": check.get("findings") or [],
            "presentation": check.get("presentation") or {}}


#: B3 (I01) — the owner's three answers to a failed quality check. "accept
#: anyway" is the only explicit override, and it is the owner's alone.
QUALITY_CHECK_ANSWERS = ("try again with a note", "accept anyway", "stop")


def quality_check_refusal(task: "Task", verb: str) -> Optional[str]:
    """Why ``verb`` (resume / retry / continue) may not run now, or None.

    These verbs clear a park RECORD; they do not settle its cause. On a
    failed quality check that let the next step run past the FAIL (probe E3,
    matrix I01). The answers are try again (the phase's own retry / decide),
    accept anyway (owner only) or stop."""
    from okuro.orchestrator.gate_messages import blocked_step_words

    checks = failed_quality_checks(task)
    if not checks:
        return None
    c = checks[0]
    words = blocked_step_words(c["phase_id"], **park_evidence(c))
    issue = f': "{c["issue"]}"' if c["issue"] and words["check_failed"] else ""
    return (f"{words['subject'].rstrip('.')}{issue}. "
            f"{verb.capitalize()} cannot skip this — answer it: "
            f"{', '.join(QUALITY_CHECK_ANSWERS)}.")


def answer_token(task_data: dict) -> str:
    """B8 (X01) — what an owner answer was given to: the run's state and the
    question it waits on (status, halt reason, park kind + since). Two
    screens hold the same token until one of them answers; the API refuses
    the second (``api.answer_guard``). The feed carries it (``answer_token``)."""
    import hashlib

    def _s(x) -> str:
        # A timestamp YAML parsed into a datetime and the same text kept as a
        # string must give one token (the feed reads the model, the API the raw file).
        return x.isoformat() if hasattr(x, "isoformat") else str(x or "")

    aw = task_data.get("awaiting") if isinstance(task_data.get("awaiting"), dict) else {}
    raw = "|".join(_s(x) for x in (
        task_data.get("status"), task_data.get("halt_reason"),
        (aw or {}).get("kind"), (aw or {}).get("since")))
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def is_resumable(task_data: dict) -> bool:
    """True when a controller should (re)start an engine for this task.yaml."""
    if task_data.get("awaiting") or task_data.get("status") == "waiting_user":
        return False
    if is_cancelled(task_data):
        return False  # closed by a human, whatever status a past revive left
    status = (task_data.get("status") or "").lower()
    if status in DRIVEN_STATUSES:
        return True
    return status == "halted" and task_data.get("halt_reason") == CRASH_HALT_REASON


# A task parked on a HUMAN carries one of these, and legitimately has NO live
# engine: park_engine_exit writes the `.exited` sentinel and the process ends
# (see engine.park_engine_exit / engine._is_human_park). `waiting_user` is what
# derive_task_status projects whenever `awaiting` is set; `awaiting_decision` is
# a pending decision_gate before any awaiting record exists; `blocked` is the
# legacy spelling still present in older task.yaml files.
PARKED_TASK_STATUSES: frozenset[str] = frozenset(
    {"waiting_user", "awaiting_decision", "blocked"}
)


def is_parked_task(task_data: dict) -> bool:
    """True when this task.yaml describes a task parked on a human.

    The COMPLEMENT of ``is_resumable`` for the engineless case, and the reason
    it exists separately: "no controller should respawn an engine for this"
    and "there is nothing here to halt" are different questions, and for four
    months every caller answered the second with the first. A parked task has
    no engine BY DESIGN, so a canceller that keys on liveness alone reads it as
    already stopped and returns success without changing anything
    (memory 2f9da81e, measured 2026-09-30).

    Reads the raw dict rather than a ``Task`` so the API's cancel path, which
    holds no Task, asks the same question as everything else.
    """
    if task_data.get("awaiting"):
        return True
    return (task_data.get("status") or "").strip().lower() in PARKED_TASK_STATUSES


def completion_caveats(task: "Task") -> dict:
    """What keeps a finished task from being intact — ONE derivation.

    Used by derive_task_status and by the engine's _finalize_task, which used
    to answer the question separately (the engine named failures, this
    function did not see unreviewed work, neither saw open findings).
    """
    failed, unreviewed, open_findings = [], [], []
    for phase in task.phases or []:
        for st in getattr(phase, "subtasks", []) or []:
            if st.status == "failed":
                failed.append(st.id)
            elif st.status == "done":
                if (UNREVIEWED_WORK_IS_PARTIAL
                        and getattr(st, "review_state", "") == "overridden"):
                    unreviewed.append(st.id)
                if getattr(st, "open_findings", None):
                    open_findings.append(st.id)
    return {
        "failed_ids": failed,
        "blocked_upstream_ids": sorted(blocked_upstream_ids(task)),
        "unreviewed_ids": unreviewed,
        "open_finding_ids": open_findings,
    }


def derive_task_status(task: Task) -> str:
    """Compute canonical task.status from primitive state. Pure function.

    Order matters — earlier conditions win:
      1. terminal stickiness (done/failed/halted/stopped never auto-revert)
      2. explicit user-input wait (task.awaiting) → 'waiting_user'
      3. all phases done → 'stopped' when an owner stop is in effect, else
         'done' / 'completed_partial'
      4. any phase has a running/active subtask → 'active'
      5. any phase has a pending decision_gate → 'awaiting_decision'
      6. all phases pending but planner already ran → 'active' (engine
         will dispatch on next tick)
      7. no phases yet → 'planning' (decomposer in flight) or
         'deliberating' (deliberate-mode panel/positions)
      8. fallthrough → keep prior status
    """
    prior = (task.status or "").strip()

    if prior in TERMINAL_TASK_STATUSES:
        return prior

    if task.awaiting is not None:
        return "waiting_user"

    has_phases = bool(task.phases)
    has_running_subtask = False
    has_pending_gate = False
    all_phases_done = True
    # Stranded = pending behind a permanently-failed ancestor. Derived, so it
    # follows upstream status; retrying that ancestor green un-strands them.
    stranded = blocked_upstream_ids(task)
    for phase in task.phases or []:
        for st in getattr(phase, "subtasks", []) or []:
            if st.status in IN_FLIGHT_STATUSES:
                has_running_subtask = True
            if st.status not in FINISHED_STATUSES and st.id not in stranded:
                all_phases_done = False
        gate = getattr(phase, "decision_gate", None)
        if gate is not None and getattr(gate, "status", "") == "pending":
            has_pending_gate = True

    # B3 (G05) — never "done" with a question open: the same rule as
    # is_task_complete, so the projection cannot finish a task the engine
    # is about to ask about.
    if all_phases_done and any(gate_in_force(task, p) for p in task.phases or []):
        all_phases_done = False
    # B4 (I07) — nor with a failure nobody answered (is_task_complete's rule).
    if all_phases_done and any(unanswered_failures(p) for p in task.phases or []):
        all_phases_done = False

    if has_phases and all_phases_done:
        # B4 — an owner stop is its own end, never `done` (D6 / W1 = A).
        from okuro.orchestrator.gate_effects import stop_in_effect

        if stop_in_effect(task) is not None:
            return TASK_STOPPED
        # Honest terminal: `done` only when the work is intact — nothing
        # failed, stranded, shipped unreviewed or advanced with open findings.
        caveats = completion_caveats(task)
        return "completed_partial" if any(caveats.values()) else "done"
    if has_running_subtask:
        return "active"
    if has_pending_gate:
        return "awaiting_decision"
    if has_phases:
        return "active"
    if task.mode == "deliberate" and task.graph and task.graph.nodes:
        return "deliberating"
    if prior in ("planning", "deliberating"):
        return prior
    return prior or "pending"


def set_task_status(task: Task, tasks_dir: Path, *, force: Optional[str] = None) -> str:
    """Single writer for task.status. Returns the new value.

    Engine call sites that previously wrote ``task.status = "x"`` should
    call this instead. The ``force`` parameter is the escape hatch for
    explicit transitions the engine MUST guarantee (e.g. crash handler
    setting ``failed``); it bypasses the derivation but is still routed
    through this function so the event is emitted uniformly.

    C1 — locks the shared task-dir cohort so the in-memory flip + persist
    + event-emit are observable as one atomic transition (re-entrant if
    called from within another locked writer, e.g. clear_awaiting).
    """
    with _locked_task_dir(task.id, tasks_dir):
        new_status = force if force else derive_task_status(task)
        if new_status == task.status:
            return new_status
        prior = task.status
        task.status = new_status
        save_task_meta(task, tasks_dir)
        try:
            append_log(task.id, {
                "type": "status_changed",
                "from": prior,
                "to": new_status,
                "forced": bool(force),
            }, tasks_dir)
        except Exception:
            pass
        return new_status


def apply_supersedes(task, new_phases: list[Phase], tasks_dir: Path) -> list[str]:
    """Mark prior subtasks as superseded based on new_phases[].supersedes.

    Called by the continuation flow BEFORE ``append_phases`` so the
    dispatcher never picks up work that the user's correction made obsolete.
    Only subtasks in SUPERSEDEABLE_STATUSES (pending/approved) are
    marked — running subtasks must be cancelled first (which resets them
    to pending), and done/failed subtasks are historical truth.

    Returns the list of subtask IDs that were actually marked superseded
    (so callers can log a single audit event).

    Accepts either a ``Task`` object or a task_id string (Gate 2 §C3 —
    consistent with the other writer signatures, ``update_subtask`` /
    ``update_node`` / ``save_task_meta``). String IDs reload the task
    under the lock so external mutations don't get clobbered.

    Gate 2 §C3 — graph mirror is automatic: ``update_subtask`` writes
    "superseded" on the subtask SoT; the graph node for that id is a
    derived view regenerated at the same write boundary. No explicit
    graph-side mirror is needed here.
    """
    if not new_phases:
        return []

    if isinstance(task, str):
        task_id = task
        loaded = load_task(task_id, tasks_dir)
    else:
        task_id = task.id
        loaded = task

    existing_subtasks: dict[str, Subtask] = {}
    for phase in loaded.phases:
        for st in phase.subtasks:
            existing_subtasks[st.id] = st

    superseded_ids: list[str] = []
    for new_phase in new_phases:
        targets = list(getattr(new_phase, "supersedes", []) or [])
        if not targets:
            continue
        for target_id in targets:
            st = existing_subtasks.get(target_id)
            if st is None:
                logger.warning(
                    "[%s] supersedes target %r not found — ignored",
                    task_id, target_id,
                )
                continue
            if st.status not in SUPERSEDEABLE_STATUSES:
                logger.warning(
                    "[%s] supersedes target %s is %s (not pending/approved) — ignored",
                    task_id, target_id, st.status,
                )
                continue
            update_subtask(
                task_id, target_id,
                {
                    "status": "superseded",
                    "superseded_by": list(st.superseded_by or []) + [str(new_phase.id)],
                },
                tasks_dir,
            )
            st.status = "superseded"
            superseded_ids.append(target_id)

    retired: list[str] = []
    voided: list[str] = []
    if superseded_ids:
        # B3 (G06) — a phase this correction emptied keeps no open question
        # and no live answer: pending → retired, answered → void. Before, the
        # question stayed pending and was put to the owner about removed
        # work (repro P4).
        from okuro import clock as _clock

        why = f"its step was replaced by follow-up phase(s) {[p.id for p in new_phases]}"
        with _locked_task_dir(task_id, tasks_dir):
            fresh = load_task(task_id, tasks_dir)
            hit = set(superseded_ids)
            from okuro.orchestrator import authority as _auth

            emptied: list[int] = []
            for phase in fresh.phases:
                if not any(st.id in hit for st in phase.subtasks):
                    continue
                # B4 (P01) — a step this follow-up emptied is replaced, so no
                # closer ever writes it done.
                if (phase.status not in CLOSED_PHASE_STATUSES
                        and phase.status != "blocked_review"
                        and closed_phase_status(phase) == PHASE_REPLACED):
                    phase.status = PHASE_REPLACED
                    emptied.append(phase.id)
                # main's rule (3e043f27): a plan change never drops an owner
                # decision. A follow-up with no gate deciding the same thing
                # keeps its owner decision pending — and gate_in_force keeps
                # asking it (never silently dropped, incident 884e292f). One
                # that brings a successor (verdict-has-examples: the round's
                # verdict) retires it like any question.
                # Read under the lock: an answer or rating given meanwhile keeps it.
                _og = getattr(phase, "decision_gate", None)
                if _auth.owner_decision(_og) and (
                        _auth.dropped_owner_decisions(
                            [_og], [getattr(p, "decision_gate", None) for p in new_phases])
                        or any(isinstance(e, dict) and (e.get("answer") or any(
                            (v or {}).get("rating") or (v or {}).get("comment")
                            for v in (e.get("qualify") or {}).values()))
                            for e in getattr(_og, "recipe_answers", None) or [])):
                    continue
                r, v = _retire_or_void_gate(phase, why, _clock.utc_now_naive().isoformat())
                retired += r
                voided += v
            if retired or voided or emptied:
                save_plan(fresh, tasks_dir)
                if not isinstance(task, str):
                    for phase in loaded.phases:
                        match = next((p for p in fresh.phases if p.id == phase.id), None)
                        if match is not None:
                            phase.decision_gate = match.decision_gate
                            phase.status = match.status
        append_log(task_id, {
            "type": "subtasks_superseded",
            "ids": superseded_ids,
            "by_phases": [p.id for p in new_phases if getattr(p, "supersedes", None)],
            **({"retired_gates": retired} if retired else {}),
            **({"voided_gates": voided} if voided else {}),
        }, tasks_dir)

    return superseded_ids


def _retire_or_void_gate(phase: "Phase", why: str, now: str) -> tuple[list[str], list[str]]:
    """B3 — the question of a phase a plan change replaced (``_phase_replaced``):
    a pending one becomes ``retired`` ("no longer needed"), an answered one
    ``void`` ("no longer valid" — it authorises nothing: every effect guard
    requires ``resolved``). A skipped question or one on a phase that still
    holds work is left as it is. Mutates the gate; returns (retired, voided)."""
    gate = getattr(phase, "decision_gate", None)
    if gate is None or not _phase_replaced(phase):
        return [], []
    if gate.status == "pending":
        gate.status = GATE_RETIRED
        gate.selected_rationale = f"no longer needed — {why}"
        gate.resolved_at = now
        return [gate.id], []
    if gate.status == "resolved" and getattr(gate, "recipe_answers", None):
        # Go-live per Recipe: each answer took effect when it was given (a
        # version went live, a drop was recorded, an "improve it" made this
        # very plan change). Replacing the steps behind it voids none of them.
        return [], []
    if gate.status == "resolved":
        gate.status = GATE_VOID
        prior = gate.selected_rationale or ""
        gate.selected_rationale = (f"no longer valid — {why}"
                                   + (f" (answer was: {prior})" if prior else ""))
        return [], [gate.id]
    return [], []


#: Who changed the plan, in a revision record.
REVISION_BY = ("owner", "okuro", "autopilot")


def _revision_record(task, *, kind: str, by: str, why: str, replaced, added_steps,
                     **extra) -> dict:
    """B4 — the revision record for one plan change of ``task`` (in memory,
    the change already applied): the next rev number, who, why, the parts it
    replaced, the steps it emptied (``replaced_steps``) and the steps it
    added. Pure — the caller appends it and saves."""
    replaced = [str(x) for x in (replaced or [])]
    hit = set(replaced)
    steps = [p.id for p in task.phases
             if p.subtasks and any(st.id in hit for st in p.subtasks)
             and closed_phase_status(p) == PHASE_REPLACED]
    rev = 1 + max((int(r.get("rev") or 0) for r in task.revisions or []), default=0)
    if by not in REVISION_BY:
        by = "okuro"
    from okuro import clock as _clock

    rec = {"id": f"rev-{rev}", "rev": rev, "at": _clock.utc_now_naive().isoformat(),
           "kind": kind, "by": by, "why": str(why or "")[:300],
           "replaced": replaced, "replaced_steps": steps,
           "added_steps": [int(x) for x in (added_steps or [])]}
    rec.update({k: v for k, v in extra.items() if v})
    return rec


def record_revision(task_id: str, tasks_dir: Path, *, kind: str, by: str, why: str,
                    replaced=(), added_steps=(), **extra) -> dict:
    """Append a revision record to ``task.yaml`` under the task lock and log
    ``plan_revised``. The write path for a plan change made OUTSIDE
    ``replace_remaining`` (a follow-up that supersedes work). Returns it."""
    with _locked_task_dir(task_id, tasks_dir):
        fresh = load_task(task_id, tasks_dir)
        rec = _revision_record(fresh, kind=kind, by=by, why=why, replaced=replaced,
                               added_steps=added_steps, **extra)
        fresh.revisions = list(fresh.revisions or []) + [rec]
        save_task_meta(fresh, tasks_dir)
    append_log(task_id, {"type": "plan_revised", **{k: v for k, v in rec.items() if k != "id"}},
               tasks_dir)
    return rec


def _revision_author(task, signals) -> str:
    """Who a re-plan's change is by: the owner (or the autopilot) when the
    signals carry an answer to the plan-change question — the ADR of that
    question names the actor (B1) — else okuro's own phase review."""
    from okuro.orchestrator.gate_identity import adr_matches

    chose = [s for s in signals if (s.replan or {}).get("owner_choice")]
    if not chose:
        return "okuro"
    gids = {(s.replan or {}).get("gate_id") for s in chose} - {None, ""}
    for adr in reversed(list(task.adrs or [])):
        if any(adr_matches(task, adr, gid) for gid in gids):
            return "autopilot" if adr.get("resolved_by") == "autopilot" else "owner"
    return "owner"


def append_log(task_id: str, event: dict, tasks_dir: Path):
    """Append an event to the task log, stamping a monotonic per-task ``seq``.

    ``seq`` is the 1-based line ordinal of the event in log.jsonl — strictly
    increasing per task. It is assigned under an exclusive file lock so the
    value is consistent across the engine main thread, the heartbeat thread,
    and the API process (all of which append here). The FE drops any frame
    whose ``seq`` is ``<=`` the last it applied, which kills the flicker /
    backwards-regression / stale-replay class (canonical-state migration
    Phase 0). Returns the assigned seq for callers that want it.
    """
    task_path = tasks_dir / task_id
    log_file = task_path / "log.jsonl"
    event["ts"] = datetime.utcnow().isoformat()
    # a+ so we can read existing line count then append within one lock hold.
    with open(log_file, "a+") as f:
        locked = False
        if fcntl is not None:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                locked = True
            except OSError:
                pass
        try:
            f.seek(0)
            existing = sum(1 for _ in f)
            event["seq"] = existing + 1
            f.seek(0, os.SEEK_END)
            f.write(json.dumps(event) + "\n")
        finally:
            if locked:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
    return event["seq"]


def rename_task(task_id: str, new_description: str, tasks_dir: Path):
    """Update task description in task.yaml and log the change."""
    task_path = tasks_dir / task_id / "task.yaml"

    with open(task_path) as f:
        task_data = _yload(f)

    old_description = task_data["description"]
    task_data["description"] = new_description

    atomic_dump_yaml(task_path, task_data, default_flow_style=False)

    append_log(task_id, {
        "type": "task_renamed",
        "old_description": old_description[:200],
        "new_description": new_description[:200],
    }, tasks_dir)


def append_phases(task: Task, new_phases: list[Phase], tasks_dir: Path):
    """Append new phases to an existing task's plan.

    Theme C — when the task already has a DAG (deliberate-mode task),
    extend the graph with execution nodes for every new subtask so the
    ``deliberation_loop`` terminal check (``is_graph_complete``) does
    not declare the task COMPLETE just because the original d1.x set
    is all done. Without this hop the continuation's new phases sit
    forever pending while the engine cheerfully reports "All DAG
    nodes resolved" and exits — required manual ``task.mode`` flips
    were the only recovery.

    A gate of ``new_phases`` whose id a gate of the task holds gets a fresh
    one (``gate_identity.unique_gate_ids``; logged as ``renamed_gates``, and
    a part reference it cannot tie to one gate as ``ambiguous_gate_refs``).
    """
    from okuro.orchestrator.gate_identity import unique_gate_ids

    # Gate identity — a gate this brings in never takes an id a gate of the
    # task already holds (retired, void and answered ones included).
    ambiguous: list = []
    renamed = unique_gate_ids(task.phases, new_phases, ambiguous=ambiguous)
    task.phases.extend(new_phases)

    # Extend the DAG when present. Auto-execute tasks have no graph;
    # skip silently — phase iteration handles dispatch for them.
    nodes_added = 0
    edges_added = 0
    if task.graph is not None and task.graph.nodes:
        try:
            nodes_added, edges_added = _extend_graph_with_new_phases(
                task.graph, new_phases,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[%s] append_phases: graph extension failed (%r) — new "
                "subtasks dispatched via phases only", task.id, exc,
            )

    save_plan(task, tasks_dir)
    append_log(task.id, {
        "type": "phases_appended",
        "new_phases": len(new_phases),
        "total_phases": len(task.phases),
        "graph_nodes_added": nodes_added,
        "graph_edges_added": edges_added,
        **({"renamed_gates": renamed} if renamed else {}),
        **({"ambiguous_gate_refs": ambiguous} if ambiguous else {}),
    }, tasks_dir)


def _extend_graph_with_new_phases(
    graph: "DAGGraph", new_phases: list[Phase]
) -> tuple[int, int]:
    """Add execution nodes (+ anchor edges) for every subtask in
    ``new_phases``. Returns (nodes_added, edges_added).

    Anchor selection: each new subtask's node is anchored to the
    last terminal-status execution node already in the graph so the
    DAG remains a single connected component. If no terminal node
    exists yet, anchor to the latest node by insertion order — the
    DAG still extends correctly because new nodes will be runnable
    once their prerequisite finishes.

    Internal dependencies declared on the new subtasks
    (``Subtask.dependencies``) are wired as edges in addition to the anchor,
    so the deliberation_loop's ``get_ready_nodes`` honours
    intra-continuation ordering.
    """
    if not new_phases:
        return (0, 0)

    # Pick anchor: prefer the last execution node that has terminal
    # status (done / skipped / dismissed / failed). Falling back to
    # the last node in insertion order keeps the graph connected even
    # for cases where no execution node yet exists (rare — the first
    # phase always seeds the dag).
    terminal_states = {"done", "skipped", "dismissed", "failed"}
    anchor_id: Optional[str] = None
    for node in reversed(graph.nodes):
        if node.type == "execution" and node.status in terminal_states:
            anchor_id = node.id
            break
    if anchor_id is None:
        anchor_id = graph.nodes[-1].id

    nodes_added = 0
    edges_added = 0
    new_ids: set[str] = set()

    for phase in new_phases:
        for st in phase.subtasks:
            if graph.get_node(st.id) is not None:
                # Already in the graph (shouldn't normally happen, but
                # protects against double-append).
                continue
            node = DAGNode(
                id=st.id,
                type="execution",
                role=getattr(st, "role", "") or "",
                description=getattr(st, "description", "") or "",
                authority_from=anchor_id,
                risk=getattr(st, "risk", "LOW") or "LOW",
                complexity=getattr(st, "complexity", "standard") or "standard",
                artifact_name=getattr(st, "artifact_name", "") or "",
                status="pending",
            )
            graph.add_node(node)
            graph.add_edge(anchor_id, st.id)
            nodes_added += 1
            edges_added += 1
            new_ids.add(st.id)

    # Wire intra-continuation dependencies. B2 (P13): this read
    # ``Subtask.deps``, a field that does not exist, so no edge was ever
    # wired; the field is ``dependencies``. Only a predecessor that IS a
    # node gets an edge: ``add_edge`` does not check, and a predecessor
    # missing from the graph is never satisfied, which would hold the node
    # forever (``deliberation.get_ready_nodes``).
    for phase in new_phases:
        for st in phase.subtasks:
            for dep_id in getattr(st, "dependencies", []) or []:
                dep_id = str(dep_id)
                if dep_id and dep_id != st.id and graph.get_node(dep_id) is not None:
                    try:
                        graph.add_edge(dep_id, st.id)
                        edges_added += 1
                    except Exception:
                        pass

    return (nodes_added, edges_added)


def _pending_signals(fresh, replan_ids: list[str], task_id: str,
                     allow: tuple = ("pending",)) -> list["Intervention"]:
    """The named signals, each required to exist and be in ``allow``
    (ValueError). A plan swap takes only ``pending`` ones; closing without a
    swap (settle_replans) also takes ``malformed`` ones."""
    by_id = {i.id: i for i in fresh.interventions if i.kind == "replan"}
    out = []
    for rid in replan_ids:
        sig = by_id.get(rid)
        if sig is None:
            raise ValueError(f"no pending re-plan signal {rid!r} on task {task_id}")
        status = (sig.replan or {}).get("status", "pending")
        if status not in allow:
            raise ValueError(
                f"no pending re-plan signal {rid!r} on task {task_id} (status {status})")
        out.append(sig)
    return out


def gates_retired_by_replan(phases) -> list["DecisionGate"]:
    """The pending gates a plan swap retires: those on a phase left with no
    unfinished subtask once every pending/approved one is superseded — the
    rule ``replace_remaining`` applies, as one predicate the re-plan
    validator (replan.check_invariants I6) reads too."""
    out = []
    for phase in phases or []:
        gate = getattr(phase, "decision_gate", None)
        if gate is None or gate.status != "pending":
            continue
        if not any(st.status not in FINISHED_STATUSES and st.status not in SUPERSEDEABLE_STATUSES
                   for st in phase.subtasks):
            out.append(gate)
    return out


def replace_remaining(task, new_phases: list[Phase], replan_ids,
                      tasks_dir: Path, *, extra: Optional[dict] = None,
                      revision_kind: str = "replan",
                      revision_extra: Optional[dict] = None) -> dict:
    """Swap the task's NOT-STARTED work for ``new_phases`` — append-only.

    The APPLY half of the phase review: the review read every signal of the
    phase that just reached its boundary (``replan_ids``, see
    ``pending_replans``) and produced ``new_phases``. In one locked plan
    write:

    1. every pending/approved subtask, in any phase, becomes ``superseded``
       with ``superseded_by += ["replan:<first signal id>"]`` — this includes
       the dependents a ``blocked`` signal held. Done, failed, skipped and
       running work is history and is never rewritten;
    2. B3 — the question of a phase now holding only superseded/skipped
       work: pending → ``retired`` ("no longer needed"), answered → ``void``
       ("no longer valid"; no effect guard accepts it). A still-pending
       question on any other phase with no unfinished subtask is retired too;
    3. a phase left holding only superseded/skipped subtasks is marked
       ``done`` (as ``gate_effects._skip_phase`` does), so no reviewer
       judges a phase of supersedes;
    4. ``new_phases`` — ids above every existing phase id — get
       ``replan_ids`` and are appended (the deliberate DAG is extended the
       way ``append_phases`` does it). A gate of theirs whose id a gate of
       the task holds gets a fresh one (``gate_identity.unique_gate_ids``).

    Then every signal's status becomes ``applied``. The plan is written
    BEFORE the statuses, and the stamped phases are what ``pending_replans``
    keys on, so a crash in between does not drain the signals twice.

    Idempotent: when a phase already lists the first signal id nothing is
    written and an empty summary is returned. Raises ``ValueError`` (nothing
    written) when a signal is unknown or not ``pending``, no signal is named,
    or a new phase id is not above the plan's last one; and
    ``authority.OwnerDecisionDropped`` when step 2 would retire an owner
    decision (a make-live / Recipe-curation gate) that no gate of
    ``new_phases`` succeeds — every caller, every re-plan path.

    ``replan_ids`` is one id or a list. Accepts a ``Task`` or a task id; a
    passed ``Task`` is updated in place. Returns ``{superseded,
    retired_gates, voided_gates, phases_done, new_phases, renamed_gates}``.

    B5 — the revision record is of kind ``revision_kind`` (``workflow_fix``
    for an accepted newer workflow revision) and carries ``revision_extra``
    (e.g. the follow-ups the new plan kept) and ``rebased_from`` when a
    signal was made against an older plan revision.
    """
    task_id = task if isinstance(task, str) else task.id
    ids = [replan_ids] if isinstance(replan_ids, str) else list(replan_ids or [])
    if not ids:
        raise ValueError("replace_remaining needs at least one re-plan signal id")
    empty = {"superseded": [], "retired_gates": [], "voided_gates": [], "phases_done": [],
             "new_phases": [], "renamed_gates": {}}

    with _locked_task_dir(task_id, tasks_dir):
        fresh = load_task(task_id, tasks_dir)
        if any(ids[0] in (p.replan_ids or []) for p in fresh.phases):
            return empty
        signals = _pending_signals(fresh, ids, task_id)
        max_id = max((p.id for p in fresh.phases), default=0)
        new_ids = [p.id for p in new_phases]
        low = [pid for pid in new_ids if pid <= max_id]
        if low or len(set(new_ids)) != len(new_ids):
            raise ValueError(
                f"re-plan {ids[0]}: new phase id(s) {new_ids} must be unique and "
                f"above the plan's last phase id {max_id}")
        from okuro.orchestrator import authority as _auth

        dropped = _auth.dropped_owner_decisions(
            gates_retired_by_replan(fresh.phases),
            [getattr(p, "decision_gate", None) for p in new_phases])
        if dropped:
            raise _auth.OwnerDecisionDropped(
                f"re-plan {ids[0]} would retire owner decision(s) "
                f"{', '.join(g.id for g in dropped)} and the new plan poses no gate that "
                "decides the same thing — refused, nothing changed")

        mark = f"replan:{ids[0]}"
        why = f"superseded by re-plan {ids[0]}"
        now = utc_now_naive().isoformat()
        superseded: list[str] = []
        retired: list[str] = []
        voided: list[str] = []
        phases_done: list[int] = []
        for phase in fresh.phases:
            touched = False
            for st in phase.subtasks:
                if st.status in SUPERSEDEABLE_STATUSES:
                    st.status = "superseded"
                    st.superseded_by = list(st.superseded_by or []) + [mark]
                    superseded.append(st.id)
                    touched = True
            gate = phase.decision_gate
            unfinished = any(st.status not in FINISHED_STATUSES for st in phase.subtasks)
            # B3 (G06/M01) — the replaced step's question: an answer to it is
            # VOID (it authorises nothing; O4: the old consent stayed
            # "resolved go" on a superseded phase), an unasked one RETIRED.
            if touched:
                r, v = _retire_or_void_gate(phase, why, now)
                retired += r
                voided += v
            if gate is not None and gate.status == "pending" and not unfinished:
                # A phase with no open work keeps no open question (an empty
                # question phase other than a plan-change one).
                gate.status = GATE_RETIRED
                gate.selected_rationale = f"no longer needed — {why}"
                gate.resolved_at = now
                retired.append(gate.id)
                touched = True
            if (touched and phase.subtasks
                    and phase.status not in CLOSED_PHASE_STATUSES
                    and phase.status != "blocked_review"
                    and all(st.status in ("superseded", "skipped") for st in phase.subtasks)):
                # B4 (P01) — replaced, never done ("0/1 · DONE").
                phase.status = closed_phase_status(phase)
                phases_done.append(phase.id)

        for phase in new_phases:
            phase.replan_ids = list(ids)
        # Gate identity — a planner gate re-asked under the id of the gate it
        # replaces (or of any gate the task held) gets a fresh id, and its
        # parts' references follow (MOSS-Image: one id on steps 4, 11, 14).
        from okuro.orchestrator.gate_identity import unique_gate_ids

        ambiguous: list = []
        renamed = unique_gate_ids(fresh.phases, new_phases, ambiguous=ambiguous)
        # B5 — the plan this change was made against, when it is older.
        now_rev = current_plan_rev(fresh)
        bases = [s.base_rev for s in signals if s.base_rev is not None]
        rebased_from = min(bases) if bases and min(bases) < now_rev else None
        fresh.phases.extend(new_phases)
        # B4 — the plan change is recorded where the feed reads it.
        first_req = (signals[0].replan or {}).get("request") or {} if signals else {}
        rev = _revision_record(
            fresh, kind=revision_kind, by=_revision_author(fresh, signals),
            why=first_req.get("reason") or (signals[0].text if signals else ""),
            replaced=superseded, added_steps=new_ids, signals=list(ids),
            gate_id=next(((s.replan or {}).get("gate_id") for s in signals
                          if (s.replan or {}).get("gate_id")), ""),
            diff_artifact_id=(extra or {}).get("diff_artifact_id", ""),
            **(revision_extra or {}))
        if rebased_from is not None:
            rev["rebased_from"] = rebased_from
        fresh.revisions = list(fresh.revisions or []) + [rev]
        if fresh.graph is not None and fresh.graph.nodes:
            try:
                _extend_graph_with_new_phases(fresh.graph, new_phases)
            except Exception as exc:  # noqa: BLE001 — same fallback as append_phases
                logger.warning(
                    "[%s] replace_remaining: graph extension failed (%r) — new "
                    "subtasks dispatched via phases only", task_id, exc,
                )
        save_plan(fresh, tasks_dir)

        for sig in signals:
            sig.replan = {**(sig.replan or {}), **(extra or {}),
                          "status": "applied", "settled_at": now,
                          "new_phases": new_ids, "superseded": superseded,
                          "retired_gates": retired, "voided_gates": voided,
                          **({"renamed_gates": renamed} if renamed else {})}
        save_task_meta(fresh, tasks_dir)

    append_log(task_id, {
        "type": "replan_applied",
        "signals": ids,
        "superseded": superseded,
        "retired_gates": retired,
        "voided_gates": voided,
        "phases_done": phases_done,
        "new_phases": new_ids,
        "rev": rev["rev"],
        **({"rebased_from": rebased_from} if rebased_from is not None else {}),
        **({"renamed_gates": renamed} if renamed else {}),
        **({"ambiguous_gate_refs": ambiguous} if ambiguous else {}),
    }, tasks_dir)

    if not isinstance(task, str):
        task.phases = fresh.phases
        task.graph = fresh.graph
        task.interventions = fresh.interventions
        task.revisions = fresh.revisions
    return {"superseded": superseded, "retired_gates": retired, "voided_gates": voided,
            "phases_done": phases_done, "new_phases": new_ids, "renamed_gates": renamed}


def settle_replans(task, replan_ids, status: str, note: str,
                   tasks_dir: Path, *, extra: Optional[dict] = None) -> list[str]:
    """Close signals WITHOUT a plan swap — the phase review's other outcomes.

    ``status`` is one of REPLAN_STATUSES except ``pending``/``applied``
    (``replace_remaining`` owns ``applied``). ``note`` says why, in a
    sentence the activity feed can show; ``extra`` is merged into each
    signal's record (e.g. the owner gate id and a staged proposal).

    A ``blocked`` signal cannot be ``declined``: its step is superseded and
    its dependents are held, so "no re-plan" would let them run without the
    input it could not produce. The review must re-plan or ask the owner.
    Closed ``refused`` or ``failed`` (``CLOSED_WITHOUT_SWAP``), it first
    skips the dependents it held (``skip_held_dependents``) — they never run
    on the input that never came.

    Raises ``ValueError`` (nothing written) on an unknown/settled signal or
    a refused status. Returns the settled ids.
    """
    task_id = task if isinstance(task, str) else task.id
    ids = [replan_ids] if isinstance(replan_ids, str) else list(replan_ids or [])
    if status not in REPLAN_STATUSES or status in ("pending", "applied"):
        raise ValueError(f"settle_replans: status {status!r} is not a settle outcome")
    skipped: list[str] = []
    with _locked_task_dir(task_id, tasks_dir):
        fresh = load_task(task_id, tasks_dir)
        signals = _pending_signals(fresh, ids, task_id, allow=_REVIEWED_SIGNAL_STATUSES)
        if status == "declined":
            blocked = [s.id for s in signals
                       if ((s.replan or {}).get("request") or {}).get("kind") == "blocked"]
            if blocked:
                raise ValueError(
                    f"re-plan signal(s) {blocked} are 'blocked' — a step that cannot "
                    "proceed is re-planned or put to the owner, never declined")
        if status in CLOSED_WITHOUT_SWAP:
            # The plan first, the signals second: a crash between the two
            # leaves the signal open and its dependents skipped — never the
            # reverse, which would release them.
            skipped = skip_held_dependents(
                fresh, signals, f"not run — the step it needs could not proceed: {note}"[:300])
            if skipped:
                save_plan(fresh, tasks_dir)
        now = utc_now_naive().isoformat()
        for sig in signals:
            sig.replan = {**(sig.replan or {}), **(extra or {}), "status": status,
                          "settled_at": now, "note": note}
        save_task_meta(fresh, tasks_dir)
    row = {"type": "replan_settled", "signals": ids, "status": status, "note": note}
    if skipped:
        row["skipped_subtasks"] = skipped
    append_log(task_id, row, tasks_dir)
    if skipped and not isinstance(task, str):
        task.phases = fresh.phases
    if not isinstance(task, str):
        task.interventions = fresh.interventions
    return ids


def save_artifact(task_id: str, subtask_id: str, content: str, tasks_dir: Path,
                   artifact_name: str = ""):
    """Save subtask output as an artifact.

    If the agent already wrote the primary file, stdout goes to
    {subtask_id}.stdout.md to avoid overwriting.
    """
    task_path = tasks_dir / task_id
    artifacts_dir = task_path / "artifacts"

    if artifact_name:
        primary_file = artifacts_dir / f"{subtask_id}-{artifact_name}.md"
    else:
        primary_file = artifacts_dir / f"{subtask_id}.md"

    if primary_file.exists():
        stdout_file = artifacts_dir / f"{subtask_id}.stdout.md"
        with open(stdout_file, "w") as f:
            f.write(content)
    else:
        with open(primary_file, "w") as f:
            f.write(content)

    # C12 — pass task_id + tasks_dir so any cortex-index failure surfaces
    # as a typed cortex_index_failed event (state.emit_event) instead of
    # the historical silent logger.warning fallback.
    _index_task_artifacts(task_path, task_id=task_id, tasks_dir=tasks_dir)


def validate_and_warn(task: Task) -> list[str]:
    """Run validation on a loaded task and return warnings."""
    try:
        from okuro.orchestrator.validation import validate_task
        return validate_task(task)
    except Exception as e:
        logger.warning(f"State validation failed to run: {e}")
        return []
