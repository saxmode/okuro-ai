# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Okuro Orchestrator API Server
# index:
#   imports
#   def _validate_task_id
#   def _validate_artifact_name
#   def _load_api_token
#   class BearerAuthMiddleware
#   class _RateLimiter
#   def _get_spawn_lock
#   class ConnectionManager
#   class LogFileHandler
#   class EventWatcher
#   def _require_loopback
#   def _allow_configured_lan
#   class TaskCreateRequest
#   class WorkflowRunRequest / run_workflow (POST /api/workflows/{id}/run)
#   class TaskContinueRequest
#   class TaskRenameRequest
#   class TaskPreviewRequest
#   def spawn_orchestrator
#   def _secure_filename
#   def _is_orchestrator_running
#   def _cancel_task
#   class TaskIntelligenceRequest
#   class SubtaskModelOverrideRequest
#   class ApprovalRequest
# AGENT_HEADER_END -->
"""
Okuro Orchestrator API Server

FastAPI server providing REST endpoints and WebSocket events
for the Okuro autonomous workforce orchestrator.
Reads state from file system (task.yaml, plan.yaml, log.jsonl).
"""

import asyncio
import hashlib as _hashlib
import json
import logging
import os
import re as _re
import secrets as _secrets
import signal
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Request, UploadFile, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, HTMLResponse, FileResponse, Response
from pydantic import BaseModel, ValidationError, field_validator
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response as StarletteResponse
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

from okuro import __version__
from okuro.clock import utc_now_naive
from okuro.orchestrator.yamlfast import yload
from okuro.orchestrator.state import append_log as _append_log
from okuro.orchestrator import start_token
from okuro.trace.live import LiveTail, is_tailed
from okuro.orchestrator.api.models import SystemStatus, WSLogEvent
from okuro.orchestrator.api.proposals import router as proposals_router
from okuro.orchestrator.api.deliberation import router as deliberation_router
from okuro.orchestrator.api.onboarding import router as onboarding_router
from okuro.orchestrator.api.profile_sources import router as profile_sources_router
from okuro.orchestrator.api.keyring import router as keyring_router
from okuro.orchestrator.api.keys import router as keys_router
from okuro.orchestrator.api.websearch import router as websearch_router
from okuro.design_engine.api import router as design_engine_router
from okuro.design_engine.api import public_router as design_engine_public_router
from okuro.orchestrator.api.cortex import router as cortex_router
from okuro.orchestrator.api.embed import router as embed_router
from okuro.orchestrator.api.voice_tier import router as voice_tier_router
from okuro.orchestrator.api.voice_tts import router as voice_tts_router
from okuro.orchestrator.api.services import router as services_router
from okuro.orchestrator.api.people import router as people_router
from okuro.orchestrator.api.media import router as media_router
from okuro.orchestrator.api.slides import router as slides_router
from okuro.orchestrator.api.prism import router as prism_router
from okuro.orchestrator.api.prism_stage import router as prism_stage_router
from okuro.orchestrator.api.sparring import router as sparring_router
from okuro.orchestrator.api.handover import router as handover_router
from okuro.orchestrator.api.target_groups import router as target_groups_router
from okuro.orchestrator.api.resonance import router as resonance_router
from okuro.orchestrator.api.studio import router as studio_router
from okuro.orchestrator.api.brand_assets import router as brand_assets_router
from okuro.orchestrator.api.crm import router as crm_router
from okuro.orchestrator.api.people_ng import router as people_ng_router
from okuro.orchestrator.api.people_ng_compose import router as people_ng_compose_router
from okuro.orchestrator.api.people_ng_selfform import router as people_ng_selfform_router
from okuro.orchestrator.api.people_owner import router as people_owner_router
from okuro.orchestrator.api.people_ng_knowledge import router as people_ng_knowledge_router
from okuro.orchestrator.api.questionnaires import router as questionnaires_router
from okuro.orchestrator.api.reminders import router as reminders_router
from okuro.orchestrator.api.lessons import router as lessons_router
from okuro.orchestrator.api.integrations import router as integrations_router
from okuro.orchestrator.api.bridge import router as bridge_router
from okuro.orchestrator.api.models_api import router as models_api_router
from okuro.orchestrator.api.role_releases_api import router as role_releases_router
from okuro.orchestrator.api.charter_proposals_api import router as charter_proposals_router
from okuro.orchestrator.api.push_api import router as push_router
from okuro.orchestrator.api.abilities_api import router as abilities_router
from okuro.orchestrator.api.make_api import router_made as made_router
from okuro.orchestrator.api.make_api import router_make as make_router
from okuro.orchestrator.api.studio_flows_api import router as studio_flows_router
from okuro.orchestrator.api.studio_cast_api import router as studio_cast_router
from okuro.orchestrator.api.make_views_api import router as make_views_router
from okuro.orchestrator.api.studio_films_api import router as studio_films_router
from okuro.orchestrator.api.studio_film_join_api import router as studio_film_join_router
from okuro.orchestrator.api.studio_runs_api import router as studio_runs_router
from okuro.orchestrator.api.studio_runs_api import router_studio as studio_kinds_router
from okuro.orchestrator.api.make_use_as_api import router_use_as as make_use_as_router
from okuro import extensions as _extensions
from okuro.extensions.web import router as extensions_router
from okuro.orchestrator.api.studio_reader_api import router as studio_reader_router
from okuro.orchestrator.api.model_shelf_api import router as model_shelf_router
from okuro.orchestrator.api.judge_api import router_made as judge_made_router
from okuro.orchestrator.api.judge_api import router_shelf as judge_shelf_router
from okuro.orchestrator.api.prompt_set_runs_api import router as prompt_set_runs_router
from okuro.orchestrator.api.prompt_sets_api import router as prompt_sets_router
from okuro.orchestrator.api.recipes_api import router_modules as modules_router
from okuro.orchestrator.api.recipes_api import router_recipes as recipes_router
from okuro.orchestrator.api.digest import router as digest_router
from okuro.orchestrator.api.knowledge_graph import router as knowledge_graph_router
from okuro.orchestrator.api.repos import router as repos_router
from okuro.orchestrator.api.corpora import router as corpora_router
from okuro.orchestrator.api.sources import router as sources_router
from okuro.orchestrator.api.todos import router as todos_router
from okuro.orchestrator.api.todos_solve import router as todos_solve_router
from okuro.orchestrator.api.feedback import router as feedback_router
from okuro.orchestrator.api.task_fetches import router as task_fetches_router
from okuro.orchestrator.api.reviews import router as reviews_router
from okuro.orchestrator.api.redline import router as redline_router
from okuro.orchestrator.api.chat import router as chat_router
from okuro.orchestrator.api.chat_sessions import router as chat_sessions_router
from okuro.orchestrator.api.signals import router as signals_router
from okuro.orchestrator.api.health_triage import router as health_triage_router
from okuro.orchestrator.api.inbox import router as inbox_router
from okuro.orchestrator.api.queue import router as queue_router
from okuro.orchestrator.api.board import router as board_router
from okuro.orchestrator.api.sessions import router as sessions_router
from okuro.orchestrator.api.roles import router as roles_router
from okuro.orchestrator.api.roles_fit import router as roles_fit_router
from okuro.orchestrator.api.roles_structure import router as roles_structure_router
from okuro.orchestrator.api.roles_shelf import router as roles_shelf_router
from okuro.orchestrator.api.preview import router as preview_router
from okuro.orchestrator.api.state_reader import (
    list_all_tasks, read_task_detail, read_task_logs,
    read_task_artifacts, read_task_state, read_task_snapshot,
)
from okuro.web.app import router as web_router, mount_spa
from okuro.db.engine import okuro_home

# -- Configuration --

# Resolve okuro orchestrator root from env or default ~/.okuro/orchestrator
OKURO_ROOT = Path(os.environ.get("OKURO_ROOT", okuro_home() / "orchestrator"))
TASKS_DIR = OKURO_ROOT / "tasks"
TOOLS_REGISTRY = OKURO_ROOT / "tools" / "registry.yaml"

HOST = os.environ.get("OKURO_HOST", "127.0.0.1")
# Port comes from port_registry — single source of truth across the codebase.
from okuro.system.port_registry import orchestrator_port as _orchestrator_port  # noqa: E402

PORT = _orchestrator_port()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("okuro.orchestrator.api")

if HOST != "127.0.0.1":
    logger.warning(
        "DANGER: okuro API bound to %s — reachable on LAN. Set OKURO_HOST=127.0.0.1 to close.",
        HOST,
    )

app_state = {"start_time": datetime.utcnow()}


# ---------------------------------------------------------------------------
# C7 — closed state-change event allowlist.
#
# Every event_type that the FE state pool (/ws) must invalidate caches on
# is listed here ONCE. Module level so the Gate 4 harness can extract the
# literal by regex; ``state.emit_event(..., pool="state_change")`` reads
# this set at runtime and refuses unknown event types — adding a new state
# changing emitter without updating this set is now a loud ValueError, not
# a silent state-invisible mutation (Gate 2 §C7 / V4 + D15).
#
# Telemetry-only events (engine_version, verify_passed, gap, ...) live in
# state.TELEMETRY_ONLY_EVENTS and intentionally do not appear here. WS
# protocol envelope types (connected, pong, subscribed, snapshot,
# agent_activity, ...) are hoisted to constants below so they no longer
# masquerade as log event types.
# ---------------------------------------------------------------------------

_STATE_CHANGE_EVENTS = frozenset({
    # Task lifecycle.
    "task_created", "task_done", "task_failed",
    "task_completed_partial",
    # O7 — a gate option's effect skipped the rest of the plan (stop) or the
    # remaining fix rounds (skip_rounds_until): subtasks went `skipped`.
    "task_stopped_by_owner", "gate_effect_applied",
    # Go-live per Recipe — one Recipe of a go-live question has its answer.
    "recipe_question_answered",
    # B4 — the run ended stopped (owner stop / rejected plan); a part that
    # failed for good parked its step on the owner; a plan change recorded.
    "task_stopped", "step_failed", "plan_revised",
    "task_halted_on_exit", "task_halted_reconciled",
    "task_renamed", "task_cancelled", "task_retry",
    "status_changed",
    # Subtask lifecycle.
    "subtask_running", "subtask_done", "subtask_failed",
    "subtask_failed_permanently", "subtask_skipped",
    # The return gates (2026-11-24): a dispatch that left no deliverable is a
    # failed dispatch; a return without its closeout block makes the run
    # completed_partial (an open finding) — both change what the page shows.
    "dispatch_failed", "closeout_missing",
    # A shipped subtask whose review could not settle. Terminal for the review
    # axis while the work axis stays `done` — emitted instead of
    # subtask_failed_permanently so the log stops asserting a work failure that
    # did not happen.
    "subtask_review_unresolved",
    "subtask_waiting_approval", "subtask_approved",
    "subtask_pending", "subtask_retry",
    # A part parked on its job, and every later change the job watcher
    # persists for it (state.update_subtask logs subtask_updated: the job's
    # state, its progress row, the real model of an AI part). While a task is
    # parked on a job these are the ONLY rows written, so without them the
    # open Pipeline kept the snapshot of the job's start: MEASURED 2026-10-15,
    # a 7.8 GB pull whose node read 0.0 GB for the whole download.
    "subtask_waiting_job", "subtask_updated",
    # Legacy cascade-skip events. The mechanism is gone, but task logs written
    # before its removal still carry these rows — keep them renderable so
    # historical tasks replay intact.
    "subtask_cascade_skipped", "subtask_cascade_skipped_fallback",
    "subtask_kill_after_ship",
    "subtasks_superseded",
    "cascade_skip_summary", "cascade_skip_fallback_summary",
    # Replacement: dependents held pending behind a permanent failure. Derived
    # per loop, so this is an observability row, not a state change.
    "subtasks_blocked_upstream",
    # Graph node lifecycle.
    "node_running", "node_done", "node_failed",
    "node_pending", "node_resolved", "node_awaiting_user",
    # Phase lifecycle.
    "phases_appended",
    # Re-plan primitive: not-started work superseded, new phases appended,
    # emptied phases' gates retired — one consumer-visible plan swap; or the
    # phase review closed its signals without one (declined / refused / …).
    "replan_applied", "replan_settled",
    # The task's apply-vs-ask switch for re-plans (PUT /auto-replan).
    "auto_replan_changed",
    # A drawn workflow's fan-out could not expand when its phase closed. It IS a
    # state change from the user's side: the run stops short of the phases that
    # fan-out would have added, and the deck (or whatever) is silently smaller
    # than the workflow describes. Surfaced rather than buried in the log.
    "workflow_fanout_failed",
    "phase_status_changed",  # canonical for engine.py:705/2064/2535
    "phase_blocked_by_review_cap",
    "phase_blocked_review",  # Theme F — session-loop CAP/NEEDS_USER → blocked_review
    "phase_override_blocked_review",
    # B3 (I01) — a failed quality check whose park record a verb dropped was
    # parked again from its cause: the task flips back to waiting on you.
    "quality_check_reparked",
    # C9 — retry/decide resolutions were LOGGED but absent from this allowlist,
    # so passive viewers / other tabs never refetched after a Retry or Decide.
    "phase_retry_blocked_review",
    "phase_decide_blocked_review",
    # Decide action (state.lock_blocked_review_decision) — adds an ADR + resets
    # the decided subtask to pending. Consumer-visible state change; was missing
    # from the allowlist (pre-existing C9 gap caught by test_c7_events).
    "blocked_review_decided",
    # Retries-cap timeout flow (timeout_cap awaiting).
    "subtask_timeout_cap", "subtask_timeout_cap_resolved",
    # Planning / decomposition.
    "decompose_started", "decompose_failed",
    "discussion_resolved",
    "recouncil_started",
    "continuation_council_seeded",
    "role_added_to_discussion", "role_removed_from_discussion",
    # User-gated flows.
    "awaiting_user", "awaiting_user_cleared",
    # ROCK-SOLID v5 P2.4 — a parked gate's card was re-authored in place. The
    # gate did not open or close, but the words on screen changed, and the
    # open page is the ONLY consumer that matters here: a refresh that no
    # tab picks up is the stale copy it set out to replace.
    "awaiting_refreshed",
    # ROCK-SOLID v5 P2.2 — a recurring task hit a gate and the run answered it
    # deterministically rather than stopping the schedule on a human who is
    # not watching. Visible by design: "speed is never silent" applies to
    # unattended decisions most of all.
    "gate_auto_resolved",
    # ROCK-SOLID v5 P3.1 — the next-steps panel was permanently empty on a
    # HEALTHY socket. Suggestions are written to task.yaml and logged, but
    # the event was classed as telemetry, and the EventWatcher filters the
    # log tail through THIS set (main.py, handle_log_change) — so the one
    # row that says "there are next steps now" was dropped on the floor and
    # the panel only filled on a manual reload.
    "continuation_suggested",
    # P3.1 — the review transport recovering from a lost closeout sentinel.
    # It was emitted to .activity.jsonl only, which no state consumer
    # tails; the user saw a stall with no explanation and then work
    # resuming with no explanation either.
    "review_sentinel_lost",
    # ROCK-SOLID v5 P3.3 — Stream C actually reached a recipient. The
    # fan-out logged at INFO and emitted nothing, so the deliveries tab
    # (a mount-only fetch) could not learn a delivery had happened
    # without a page reload.
    "delivery_sent",
    # ROCK-SOLID v5 P3.4 — a queued continuation prompt was retracted.
    # delete_intervention wrote task.yaml and logged NOTHING, so no
    # state_change frame existed and no other tab learned the prompt was
    # gone. (The acting tab looked fine only because its own mutation
    # handler invalidated locally.)
    "intervention_deleted",
    # ROCK-SOLID v5 P4.2 — dispatch refused to spawn a second subagent for a
    # subtask that already has a live one. Visible because a refusal that only
    # appears in the engine log looks, from the page, like a subtask that
    # simply never started.
    "dispatch_refused_lease",
    # P4.2/P4.3 — a successor engine cancelled what its predecessor left
    # running. Visible because a subagent being killed underneath a user is
    # otherwise indistinguishable from one that silently stopped.
    "predecessor_sessions_reaped",
    # S4 — a store-mutating subtask had its declared brain tables copied to a
    # sidecar before it was spawned. Consumer-visible because the restore it
    # enables is a MANUAL command: `okuro tasks restore` needs the operator to
    # know a snapshot exists, and a row only the engine log carries is a row
    # nobody reads until after they needed it.
    "store_snapshot",
    "capability_gap",
    "await_user_decision", "await_user_decision_resolved",
    "await_user_decision_skipped",
    # Basis moved while the gate parked: the panel must refetch to show the warning.
    "await_user_decision_basis_moved",
    # S5 gap 3 — the gate declared `subject_from_phase` and that phase
    # produced no deliverable, so the gate was NOT posed and the task
    # parked instead. Emitted in place of `await_user_decision`, and
    # allowlisted for the same reason that one is: the panel is showing a
    # running task and has to refetch to learn it is now waiting on a
    # human. A task that silently stops is the failure this list exists
    # to prevent.
    "gate_subject_unbound",
    # verdict-has-examples — a make-live question with nothing to judge was
    # not asked: the run went back to its agent (Onboard, test, the question
    # again). The panel refetches to show the new steps instead of a question.
    "verdict_routed_back",
    # A question on a step with no parts that a newer round replaced.
    "gates_retired",
    "approval_batch",
    # Single-subtask approvals — POST /api/tasks/:id/approve. Measured
    # 2026-07-27 against a live /ws probe: an allowlisted event reaches the
    # client as state_change + snapshot in ~16 ms, while "approval_approved"
    # produced ONLY a `log` frame and NO cache invalidation, ever. That is a
    # stuck banner rather than a slow one, because task-detail.tsx pauses the
    # taskState query while the WS is connected and use-tasks.ts then turns
    # the 3 s poll OFF — that poll used to mask exactly this omission.
    #
    # NOTE for future editors: comments inside this literal must not contain
    # a curly brace. test_c7_events extracts the set with a regex that stops
    # at the first closing brace, so one stray brace silently empties the
    # parsed allowlist and the guard then reports every event as unregistered.
    "approval_approved", "approval_skipped", "approval_rejected",
    # Plan persistence + engine crash.
    "plan_created",
    # A follow-up the user asked for could not be planned (system map R2):
    # the task view must show it rather than a clean done.
    "continuation_planning_failed",
    # R4 recovery ladder: a subtask went back to pending with a backoff — the
    # task view must show it waiting rather than stalled.
    "subtask_recovery_scheduled",
    # F4: a permanent failure ended the subtask on its first attempt (no
    # retry) — the task view must show the cause now, not after 3 retries.
    "subtask_failed_fast",
    # Owner decision A (2026-10-12): an AI put a question to the owner; the
    # owner answered it; a part that only asks the owner was parked, not retried.
    "owner_question_raised",
    "owner_question_answered",
    "owner_question_already_answered",
    "subtask_asks_owner",
    # Owner, 2026-10-12 (consent dead end): a download no answer covers asks
    # the step's question again; a run parked on such a refusal by an older
    # engine is revived; an AI question that duplicates a download / make-live
    # question joins it instead of becoming a second card.
    "consent_reasked", "consent_refusal_revived", "owner_question_joined",
    # R8: the successor of a crashed engine restored a crash-halted task.
    "engine_crash_recovered",
    "orchestrator_crashed",
    # B8 — the crash door's other rows (watchdog found a dead engine; the
    # daemon stopped restarting a run), a part given back after okuro
    # restarted under it, a planned restart taken over by the successor, and
    # a respawned first engine that resumed instead of creating again.
    "orchestrator_crashed_detected", "task_restarts_exhausted",
    "subtask_interrupted_by_restart", "engine_restarted", "engine_respawned_as_resume",
    # B8 (P12) — a follow-up the planner could not plan was put to the owner.
    "follow_up_needs_owner",
    # WP A4 — ... or closed, not planned, after the owner's try again failed.
    "follow_up_not_planned",
    # WP A4 — a drawn step's wall budget: spent (the step ends, the owner is
    # shown why) or renewed by the owner's Retry.
    "subtask_budget_spent", "subtask_budget_renewed",
    # WP A4 review F3 — the owner's answers on an exit card
    "phase_continue_exit", "exit_stopped",
    # PR A — reviewer pipeline state-changing emissions (Stage A canonical
    # vocab). Producer side now emits these from reviewer/pipeline.py so
    # the FE state pool can refetch when critic / scorer transition.
    # review_starting / review_complete are activity-feed markers
    # written to .activity.jsonl, not log.jsonl — they are NOT allowlisted
    # here (see _append_activity_row at engine.py:1029).
    "review_started", "review_complete_event",
    "critic_finding", "scorer_decision", "verdict_published",
    # WP A4 — an advisory phase check recorded its findings as caveats on
    # the parts (open_findings) and the phase advanced.
    "review_advisory",
    # PR A — drafter side: role-designer subagent persists a draft into the
    # roles table. Stage A spec lists role_drafted as a state-changing event
    # so the FE can pop a draft-review card without polling /api/roles.
    "role_drafted",
    # PR C — restart-resilience surface. engine_resumed is emitted on warm
    # start (post-restart) so the FE can show a "engine resumed" banner.
    # subagent_wedged fires after a session goes silent past the wedge TTL
    # so the FE can surface a "stuck — kill the scope?" affordance.
    "engine_resumed", "subagent_wedged",
    # ROCK-SOLID v5 P1.4 — engine_parked is emitted by every park_engine_exit
    # call (the single choke point for a human-blocking gate releasing its
    # process) but was never allowlisted, so a live viewer never learned why
    # the task went quiet without a manual refresh.
    "engine_parked",
    # Stop vs respawn (feat/stop-race) — a write that kept a closed run closed,
    # an engine that left a run the owner stopped, and the start-up repair of
    # a stop an engine had reopened: each one is the run's state the viewer sees.
    "closed_status_kept", "engine_left_stopped_run", "stop_restored",
    # autopilot_gate (the single choke point for every autopilot-answered
    # gate) already logs this with chosen_option + rationale + confidence —
    # a real structured signal, just never allowlisted, so an autopilot
    # answer was invisible to a live viewer (evidence inventory: "Autopilot
    # answers gates on the user's behalf and never says it did").
    "autopilot_decision",
    # Theme E — source-change self-restart. engine_restart_requested is
    # emitted by the source-watcher daemon thread immediately before
    # sys.exit(0); the launcher's respawn loop then re-execs against
    # fresh modules. FE consumers can surface a "engine restarting…"
    # banner without polling the task dir.
    "engine_restart_requested",
    # Configuration mutations that change task surface.
    "intelligence_changed", "project_path_changed",
    "model_override", "checkpoint_restored",
    # Theme C — continuation forces the engine onto the phase-dispatch
    # path. task.mode flipping deliberate→auto-execute changes which
    # loop runs and which terminal-check applies, so it is a true
    # state change the FE should reflect (badge / activity row).
    "mode_flipped_on_continuation",
    # Resume drains queued continuations into new phases + flips status to
    # active (engine.py _drain_pending_continuations). Consumer-visible
    # state change (new phases appear, status changes) — was emitted but
    # missing from the allowlist (C9 gap caught by test_c7_events).
    "continuation_drained_on_resume",
    # C12 — brain/cortex index write consistency. Pre-fix, exceptions
    # raised inside _index_task_artifacts were swallowed with a
    # logger.warning — reviewer's next pass ran against a partial index
    # and the FE never learned. cortex_index_failed surfaces it as a
    # state-change so FE consumers can refetch and operators can act
    # without tailing .cortex-index.log.
    "cortex_index_failed",
})


# WS protocol / envelope types — hoisted out of inline string literals so
# scanners can distinguish broadcast envelope wrappers from log event types
# that belong in _STATE_CHANGE_EVENTS. These names appear in WS messages
# only; nothing writes them to log.jsonl.
_WS_ENVELOPE_CONNECTED = "connected"
_WS_ENVELOPE_SUBSCRIBED = "subscribed"
_WS_ENVELOPE_PONG = "pong"
_WS_ENVELOPE_LOG = "log"
_WS_ENVELOPE_STATE_CHANGE = "state_change"
_WS_ENVELOPE_SNAPSHOT = "snapshot"
_WS_ENVELOPE_AGENT_ACTIVITY = "agent_activity"
# Owner rule 2026-10-04: every task start toasts in the web UI, wherever it was
# launched. Sent on the ACTIVITY pool (/ws/activity) because that is the one
# socket every page of the shell holds; /ws is opened by the task page only.
_WS_ENVELOPE_TASK_STARTED = "task_started"
# The two other ends of a click's start (start_token): the start was refused,
# or it waits in a queue. Both carry the click's start_id and a plain reason.
_WS_ENVELOPE_TASK_START_FAILED = "task_start_failed"
_WS_ENVELOPE_TASK_START_QUEUED = "task_start_queued"
_WS_INNER_MCP_TOOL_CALL = "mcp_tool_call"

# HTTP response discriminator for recurring-task creation; not a log event.
_HTTP_RESPONSE_RECURRING = "recurring"


# -- Security Utilities --

#: A ``task_created`` row older than this is history, not news. The watcher
#: replays rows written while the API was down (C9 persisted offsets) and reads
#: an unseen log from byte 0, so without a bound a restart or an old task's
#: resume would announce starts from hours ago. The browser applies its own,
#: tighter page-load window on top; this one keeps stale frames off the wire.
TASK_STARTED_MAX_AGE_S = 300.0


def _task_started_frame(
    tasks_dir: Path, task_id: str, row: dict, now: datetime | None = None,
) -> dict | None:
    """The ``task_started`` frame for one ``task_created`` log row, or None.

    Age comes from the row's own ``ts`` (stamped by ``append_log`` in UTC at
    creation) and is sent as SECONDS, not a timestamp, so the browser never
    compares two machines' clocks or guesses a timezone. Title is task.yaml's
    ``title`` when a creator set one (recurring runs do), else the first line
    of the description.
    """
    now = now or utc_now_naive()
    age_s: float | None = None
    ts = row.get("ts") or row.get("timestamp")
    if isinstance(ts, str) and ts:
        try:
            created = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if created.tzinfo is not None:
                created = created.astimezone(timezone.utc).replace(tzinfo=None)
            age_s = max(0.0, (now - created).total_seconds())
        except ValueError:
            age_s = None
    if age_s is None or age_s > TASK_STARTED_MAX_AGE_S:
        return None

    title = ""
    try:
        data = yload((tasks_dir / task_id / "task.yaml").read_text()) or {}
        title = str(data.get("title") or "").strip()
        if not title:
            desc = str(data.get("description") or "").strip()
            title = desc.splitlines()[0].strip() if desc else ""
    except (OSError, ValueError, AttributeError):
        pass
    if not title:
        detail = str(row.get("detail") or "").strip()
        title = detail.splitlines()[0].strip() if detail else task_id
    if len(title) > 120:
        title = title[:119].rstrip() + "\u2026"

    frame = {
        "type": _WS_ENVELOPE_TASK_STARTED,
        "task_id": task_id,
        "title": title,
        "age_s": round(age_s, 3),
        "timestamp": now.isoformat() + "Z",
    }
    # The click that asked for this task (start_token): its "Starting task…"
    # toast becomes this "Task started" one instead of a second toast.
    sid = start_token.read(tasks_dir / task_id)
    if sid:
        frame["start_id"] = sid
    return frame


_TASK_ID_RE = _re.compile(r"^task(?:-[a-z]+)?-\d{8}-\d{6}(?:-[A-Za-z0-9_-]+)?$")



def _append_task_log(log_path: Path, event: dict) -> None:
    """Append ``event`` to a task's log.jsonl through ``append_log`` (R7).

    Every row gets the per-task ``seq`` and the append lock. Endpoints used to
    write rows straight to the file, which left rows without ``seq`` (the FE
    orders frames by it) and skipped line numbers nobody held.
    """
    _append_log(log_path.parent.name, event, log_path.parent.parent)

def _validate_task_id(task_id: str) -> None:
    """Validate task_id format and path containment. Raises HTTPException on failure."""
    if not _TASK_ID_RE.match(task_id):
        raise HTTPException(400, f"Invalid task_id format: {task_id}")
    resolved = (TASKS_DIR / task_id).resolve()
    if not str(resolved).startswith(str(TASKS_DIR.resolve())):
        raise HTTPException(400, f"Invalid task_id: path traversal detected")


def _validate_artifact_name(artifact_name: str, task_id: str) -> Path:
    """Validate artifact_name and return safe resolved path. Raises HTTPException on failure."""
    if ".." in artifact_name or "/" in artifact_name:
        raise HTTPException(400, f"Invalid artifact name: {artifact_name}")
    artifacts_dir = (TASKS_DIR / task_id / "artifacts").resolve()
    artifact_path = (TASKS_DIR / task_id / "artifacts" / artifact_name).resolve()
    if not str(artifact_path).startswith(str(artifacts_dir)):
        raise HTTPException(400, "Invalid artifact name: path traversal detected")
    return artifact_path


def _load_api_token(quiet: bool = False) -> Optional[str]:
    """Load or generate the API bearer token from okuro.keyring.

    Returns None — and ONLY then — when the vault's master password sits in
    a locked OS keyring. That is not "no keyring": the real token exists, it
    is just unreadable for now. So none of the fallbacks below may run —
    minting a token or reading the env/file one would hand out a bearer
    that diverges from the keyring's the moment it unlocks. The API answers
    503 "secrets locked" meanwhile, and ``_watch_locked_api_token`` loads
    the real token once the keyring opens (no restart).
    """
    key_name = "okuro/api_token"
    try:
        from okuro.keyring.storage import KeyringLockedError, KeyringStorage
    except Exception:  # pragma: no cover — keyring package unimportable
        KeyringLockedError = ()  # type: ignore[assignment]
    try:
        ks = KeyringStorage()
        token = ks.get_key(key_name)
        if token:
            return token
        # Generate and store a new token
        token = _secrets.token_urlsafe(32)
        ks.set_key(key_name, token)
        logger.info("Generated new Okuro API bearer token (stored in keyring as '%s')", key_name)
        return token
    except KeyringLockedError as e:
        (logger.debug if quiet else logger.warning)(
            "API bearer token unavailable — %s. /api/* answers 503 until the "
            "keyring is unlocked.", e)
        return None
    except Exception as e:
        logger.warning("okuro.keyring unavailable (%s), falling back to env var OKURO_API_TOKEN", e)
        token = os.environ.get("OKURO_API_TOKEN")
        if token:
            return token
        # Keyring unavailable (first-run / headless, before the wizard's
        # keyring step). Persist a token to a 0600 file under ~/.okuro so it
        # SURVIVES restarts. installability audit 2026-06-04 (S1): the prior
        # behaviour fell straight through to the ephemeral mint below, which
        # re-issued a fresh bearer on every service restart — forcing the SPA
        # to re-auth and breaking anything holding a token across a restart.
        # The keyring stays the primary store; this only covers the
        # not-yet-initialized window. Loopback binding + peer-UID gating
        # already scope the bearer to the local user, and the value is never
        # logged.
        try:
            token_file = okuro_home() / "api_token"
            if token_file.exists():
                existing = token_file.read_text().strip()
                if existing:
                    return existing
            token = _secrets.token_urlsafe(32)
            token_file.parent.mkdir(parents=True, exist_ok=True)
            token_file.write_text(token)
            token_file.chmod(0o600)
            logger.info(
                "Persisted API bearer token to %s (keyring not initialized; "
                "value not logged). Run `okuro keys init` to migrate it into "
                "the keyring.",
                token_file,
            )
            return token
        except Exception as fe:  # noqa: BLE001
            logger.warning(
                "api_token file fallback failed (%s) — using an ephemeral "
                "in-memory token for THIS process (value NOT logged). Finish "
                "onboarding's keyring step or run `okuro keys init`.",
                fe,
            )
        # Last resort: ephemeral in-memory token. FIRST-RUN's auth-exempt
        # /api/onboarding/* routes don't need the bearer, so the wizard still
        # runs; the keyring step then persists a permanent token.
        token = _secrets.token_urlsafe(32)
        return token


_API_TOKEN: Optional[str] = _load_api_token()


def _watch_locked_api_token() -> None:
    """While the token is locked away, re-try loading it every few seconds.

    The first success publishes it; the API opens with the SAME token the
    keyring holds, so clients that knew it before the lock keep working.
    Poll interval: ``OKURO_KEYRING_POLL_SECONDS`` (default 5). Each attempt
    is one bounded, non-prompting D-Bus look (okuro.keyring.storage).
    """
    global _API_TOKEN
    try:
        interval = float(os.environ.get("OKURO_KEYRING_POLL_SECONDS", "5"))
    except ValueError:
        interval = 5.0
    while _API_TOKEN is None:
        time.sleep(max(interval, 0.1))
        token = _load_api_token(quiet=True)
        if token:
            _API_TOKEN = token
            logger.info("OS keyring unlocked — API bearer token loaded; /api/* is open again")
            return


def _secrets_locked_response() -> "StarletteResponse":
    from okuro.keyring.storage import secrets_status
    status = secrets_status()
    hint = status["hint"] or "Secrets locked — unlock the OS keyring"
    return StarletteResponse(
        content=json.dumps({"detail": hint, "secrets_locked": True,
                            "state": status["state"]}),
        status_code=503,
        media_type="application/json",
        headers={"Retry-After": "5"},
    )


# Not in a multiprocessing child (the flow pool's forkserver re-imports the
# main module): only the serving process owns the bearer.
import multiprocessing as _mp

if _API_TOKEN is None and _mp.parent_process() is None:
    threading.Thread(target=_watch_locked_api_token,
                     name="okuro-api-token-watch", daemon=True).start()


def _log_peer_uid_mode() -> None:
    """One-time startup log so operators see which peer-UID mode is active.

    Three states:
      strict    — lookup failures DENY access. Linux default + macOS-as-root +
                  explicit OKURO_PEER_UID_STRICT=1.
      permissive — lookup failures GRANT access. macOS-non-root default +
                  explicit OKURO_PEER_UID_STRICT=0. Co-tenant attack surface
                  exists ONLY if a different-UID user can reach loopback.
                  On a single-user laptop this is impossible.
    """
    explicit = os.environ.get("OKURO_PEER_UID_STRICT")
    if explicit is not None:
        mode = "strict" if explicit != "0" else "permissive"
        why = f"explicit OKURO_PEER_UID_STRICT={explicit!r}"
    elif sys.platform.startswith("linux"):
        mode = "strict"
        why = "linux default (/proc/net/tcp works as non-root)"
    elif hasattr(os, "geteuid") and os.geteuid() == 0:
        mode = "strict"
        why = "running as root (psutil works)"
    else:
        mode = "permissive"
        why = (
            f"{sys.platform} as non-root (psutil.net_connections() requires "
            f"root on Darwin); single-user laptop assumption. Set "
            f"OKURO_PEER_UID_STRICT=1 to override (and accept that "
            f"/api/auth/token will deny on every request)."
        )
    logger.info("peer-UID enforcement: %s — %s", mode, why)


_log_peer_uid_mode()


# Paths exempt from bearer auth:
#   /api/auth/token — bootstrap; protected instead by _require_loopback
#   /api/health     — public readiness probe; returns no sensitive data
#
# The rule that holds for everything else is: /api/* = auth-gated JSON
# data. Any resource that must be loaded via a browser-native mechanism
# (``<link rel="stylesheet">``, ``<script src>``, ``<img src>``, ``<link
# rel="manifest">``) CANNOT attach an Authorization header and therefore
# must NOT live under /api/*. See /tokens.css (okuro.web.app) for the
# historical scar — gating tokens behind this middleware broke the whole
# SPA twice because stylesheets can't carry bearers.
#
# /ws/* bypasses this middleware because WebSockets authenticate inside
# the endpoint handler via the handshake query token.
_AUTH_EXEMPT_PATHS = {
    "/api/auth/token",
    "/api/health",
}

# Prefix-match exemptions. Anything starting with one of these strings is
# served without requiring a bearer. Use sparingly — every entry expands
# the unauthenticated surface. /api/q/ carries per-token questionnaires
# whose tokens are themselves the capability check.
_AUTH_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/api/q/",
    # Inline-session HTTP MCP carries its own per-session bearer
    # (issued at bridge_stream_start, validated in
    # okuro.mcp.inline_http.InlineMcpBearerMiddleware). The global
    # /api/* bearer would reject CLI subprocess requests using the
    # session token instead of the per-user API token.
    "/mcp/",
    # Wave 3c — inline session SSE + control routes use the same
    # per-session bearer as /mcp/v1 (verified via verify_session_bearer
    # in okuro.web.session_sse._SessionBearerMiddleware). The global
    # API bearer would shadow this check.
    "/api/sessions/",
)

# Path suffixes that look exempt by prefix but must STILL pass global
# bearer auth. Wave 5: ``/reissue-bearer`` is the recovery endpoint —
# the caller has just lost the per-session bearer, so it presents the
# global API token to mint a fresh one. Without this override the
# /api/sessions/ exemption would let unauthenticated callers reissue
# arbitrary sessions.
_AUTH_NOT_EXEMPT_SUFFIXES: tuple[str, ...] = ("/reissue-bearer",)

# Regex exemptions for routes whose capability lives in a PATH segment
# rather than a header/query — the global bearer can't gate them because
# the credential isn't where this middleware looks. ``/api/preview/{id}/
# serve/{token}/...`` serves a doc deliverable's files (incl. relative
# sub-resources that carry no header or ?token= of their own); the handler
# validates the in-path token (see preview.serve_asset). Same capability-
# in-path model as the /api/q/ prefix.
# ``/api/redline/doc/{id}/v/{seq}/serve/{token}/...`` serves one VERSION of one
# commented document plus its relative sub-resources. Same reason as preview —
# a browser resolving ./style.css or a CORS-gated @font-face attaches no header
# — but a DIFFERENT credential: redline mints a per-document token that expires
# (see sense/redline.check_token), because the framed document can read the
# in-path token out of location.pathname and the global bearer must never be
# what it reads.
_AUTH_EXEMPT_REGEXES = (
    _re.compile(r"^/api/preview/[^/]+/serve/"),
    _re.compile(r"^/api/redline/doc/[^/]+/v/[^/]+/serve/"),
)


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Require Bearer token on every /api/* route (excluding the bootstrap + health probe).

    Accepts the bearer in EITHER the ``Authorization: Bearer <tok>`` header
    OR a ``?token=<tok>`` query param. Header is the default for every
    fetch() call from the SPA. The query param exists so that browser-
    native cross-process opens (``window.open`` / ``<a target="_blank">``,
    pywebview's ``open_external`` bridge → ``webbrowser.open``) can reach
    bearer-gated download endpoints, since those mechanisms can't attach
    custom headers. Mirrors the existing WebSocket pattern in
    ``_require_ws_auth``. Tradeoff: the query token leaks into browser
    history; acceptable because the bearer scopes only to localhost API
    access on this user's machine.
    """

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # Non-API paths are the SPA + static assets — serve without bearer so
        # the shell can load /api/auth/token over loopback and then auth.
        if not path.startswith("/api/"):
            return await call_next(request)
        # Secrets locked: the bearer is unknown, so NOTHING under /api/ can be
        # authorised — not even the exempt routes, several of which compare a
        # capability against the bearer. Only the health probe answers (it
        # carries the "secrets" state the SPA's banner reads).
        if _API_TOKEN is None and path != "/api/health":
            return _secrets_locked_response()
        if path in _AUTH_EXEMPT_PATHS:
            return await call_next(request)
        if any(path.startswith(p) for p in _AUTH_EXEMPT_PREFIXES):
            # An exempt prefix can carry a suffix that must still pass
            # global bearer auth (e.g. /api/sessions/{id}/reissue-bearer
            # — the per-session bearer is what the caller is missing).
            if not any(path.endswith(s) for s in _AUTH_NOT_EXEMPT_SUFFIXES):
                return await call_next(request)
        # Capability-in-path routes validate their own token in the handler.
        if any(rx.match(path) for rx in _AUTH_EXEMPT_REGEXES):
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        header_ok = auth.startswith("Bearer ") and auth[7:] == _API_TOKEN
        query_ok = request.query_params.get("token") == _API_TOKEN
        if not (header_ok or query_ok):
            return StarletteResponse(
                content=json.dumps({"detail": "Unauthorized — Bearer token required"}),
                status_code=401,
                media_type="application/json",
            )
        return await call_next(request)


def _require_ws_auth(websocket: WebSocket) -> bool:
    """Validate `?token=<bearer>` on a WebSocket handshake.

    Returns True if the handshake carried a valid bearer. Callers must
    close the socket with policy-violation when False — do not accept the
    connection and then reject, to avoid leaking a "connected" event.
    """
    token = websocket.query_params.get("token") or ""
    if not token:
        # Also accept Bearer via the Authorization header (some clients).
        auth = websocket.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
    return bool(token) and token == _API_TOKEN


# -- Rate Limiting --

class _RateLimiter:
    """Simple in-memory rate limiter using sliding window timestamps."""

    def __init__(self):
        self._buckets: Dict[str, list[float]] = defaultdict(list)

    def check(self, bucket: str, max_calls: int, window_seconds: float) -> bool:
        """Return True if request is allowed, False if rate-limited."""
        now = time.time()
        cutoff = now - window_seconds
        timestamps = self._buckets[bucket]
        # Prune old entries
        self._buckets[bucket] = [t for t in timestamps if t > cutoff]
        if len(self._buckets[bucket]) >= max_calls:
            return False
        self._buckets[bucket].append(now)
        return True

    def peek(self, bucket: str, max_calls: int, window_seconds: float) -> bool:
        """Return whether a call WOULD be allowed, without recording it.

        Pair with ``record`` so a slot is consumed only on success — a failed
        or no-op request (clarity-gate intake round, fast spawn failure) must
        not throttle the user's legitimate retry.
        """
        now = time.time()
        cutoff = now - window_seconds
        self._buckets[bucket] = [t for t in self._buckets[bucket] if t > cutoff]
        return len(self._buckets[bucket]) < max_calls

    def record(self, bucket: str) -> None:
        """Record one successful call against the bucket's sliding window."""
        self._buckets[bucket].append(time.time())


_rate_limiter = _RateLimiter()


# -- Spawn Locks (per-task asyncio lock for race condition prevention) --

_spawn_locks: Dict[str, asyncio.Lock] = {}


def _get_spawn_lock(task_id: str) -> asyncio.Lock:
    """Get or create a per-task asyncio lock for spawn operations.

    LOCKED BODIES MUST NOT RUN SYNCHRONOUS WORK DIRECTLY (2026-07-30).

    An ``asyncio.Lock`` can only be held from a coroutine, so every handler in
    this cohort is necessarily ``async def`` — and Starlette runs ``async def``
    path-ops ON the event loop. Until 2026-07-30 all five holders did their
    entire job inside ``async with lock``: yaml read-modify-write, an
    ``atomic_dump_yaml``, and a ``spawn_orchestrator`` process launch, none of
    it awaited. So each one stalled the same loop that serves the /ws push and
    the inline /mcp/v1 mount subagents call.

    The earlier sweep that converted the write endpoints to sync ``def``
    (approve_subtask, resolve_gate, override_blocked_review, …) could not reach
    this cohort: ``async with`` inside a ``def`` is a SyntaxError, and dropping
    the lock would reintroduce the double-spawn race it was added to prevent
    (two concurrent POSTs decomposing the same task into divergent plans —
    audit-07 §B spawns #3+#4).

    The shape that works, and the one every holder now uses::

        lock = _get_spawn_lock(task_id)
        async with lock:
            result = await asyncio.to_thread(_the_sync_body, ...)

    The lock is still held for the whole operation, so the race stays closed,
    but the loop is free while the body runs. Extracted helpers are named
    ``_<endpoint>_locked``. ``asyncio.to_thread`` propagates HTTPException
    unchanged, so the helpers raise exactly as the inline code did.

    ``tests/orchestrator/api/test_spawn_lock_off_loop.py`` re-derives this
    cohort from the AST, so a sixth holder cannot reintroduce the pattern.
    """
    if task_id not in _spawn_locks:
        _spawn_locks[task_id] = asyncio.Lock()
    return _spawn_locks[task_id]


def _create_task_locked(cmd: list[str], task_id: str) -> int | None:
    """Synchronous body of POST /api/tasks. Runs in a worker thread.

    See :func:`_get_spawn_lock` for why this is split out.
    """
    pid = spawn_orchestrator(cmd, task_id)
    if not pid:
        # A non-zero/fast launcher exit is NOT always a failure: in
        # deliberate mode the engine proposes a role panel, persists an
        # `awaiting` state, then parks (fast exit). The task IS created.
        # Only surface 500 when no task state was written (real crash).
        if not _task_created_ok(task_id):
            raise HTTPException(500, "Failed to spawn task orchestrator")
    return pid


# -- WebSocket Manager --

class ConnectionManager:
    """Manages WebSocket connections and task subscriptions."""

    def __init__(self):
        # /ws clients (subscribe by task_id). Receive task-scoped events via
        # broadcast_to_task, plus cross-task state_change via broadcast_state.
        # They must NOT receive agent_activity from other tasks.
        self.state_subs: Set[WebSocket] = set()
        # /ws/activity clients. Receive every global agent_activity / pulse
        # event via broadcast_activity. No per-task subscription.
        self.activity_subs: Set[WebSocket] = set()
        self.task_subs: Dict[str, Set[WebSocket]] = {}
        self._lock = asyncio.Lock()
        # Most recent orchestrator_state envelope PER TASK, replayed to every
        # new /ws/activity client on connect. Without this the OkuroThinker
        # hook only sees state events that fire *after* the WS opens — page
        # refresh / navigation = miss the current state = idle widget even
        # when a subtask is actively running.
        #
        # Phase 0: keyed by task_id (was a single global slot). A single slot
        # let task B's "running" evict task A's last state, so a task-A viewer
        # reloading mid-run replayed B's state (or nothing) and saw idle —
        # cross-task leakage. Per-task keying isolates each task's last frame.
        self._last_orchestrator_state_msg: Dict[str, dict] = {}

    async def connect_state(self, ws: WebSocket):
        await ws.accept()
        async with self._lock:
            self.state_subs.add(ws)

    async def connect_activity(self, ws: WebSocket):
        await ws.accept()
        # Snapshot the per-task last-state map; replay each task's last frame
        # oldest-seq first so a global (unscoped) consumer ends on the
        # freshest, while task-scoped consumers (the inline pill) filter to
        # their own task_id and seq-guard the rest.
        replay = sorted(
            self._last_orchestrator_state_msg.values(),
            key=lambda m: m.get("seq") or 0,
        )
        async with self._lock:
            self.activity_subs.add(ws)
        # Replay outside the lock so a slow client send can't block other
        # broadcasts. Best-effort — if the client drops mid-send the regular
        # send-failure path will collect it.
        for msg in replay:
            try:
                await ws.send_text(json.dumps(msg, default=str))
            except Exception as e:
                logger.debug(f"orchestrator_state snapshot send failed: {e}")
                break

    async def disconnect(self, ws: WebSocket):
        async with self._lock:
            self.state_subs.discard(ws)
            self.activity_subs.discard(ws)
            for task_id in list(self.task_subs):
                self.task_subs[task_id].discard(ws)
                if not self.task_subs[task_id]:
                    del self.task_subs[task_id]

    async def subscribe(self, ws: WebSocket, task_id: str):
        async with self._lock:
            self.task_subs.setdefault(task_id, set()).add(ws)
            # Belt-and-suspenders — re-arm state_subs membership on
            # every subscribe. _broadcast_pool removes sockets from
            # state_subs on transient send failures (back-pressure
            # during multi-minute LLM calls); without this re-add the
            # socket received task-scoped log/agent_activity events
            # but missed cross-task state_change + snapshot broadcasts,
            # which is the "FE state stale after phase 1 review" class.
            self.state_subs.add(ws)

    async def broadcast_to_task(self, task_id: str, data: dict):
        subs = self.task_subs.get(task_id, set()).copy()
        dead = set()
        msg = json.dumps(data, default=str)
        for ws in subs:
            try:
                await ws.send_text(msg)
            except Exception as e:
                logger.debug(f"WebSocket send failed for task {task_id}, removing client: {e}")
                dead.add(ws)
        if dead:
            async with self._lock:
                if task_id in self.task_subs:
                    self.task_subs[task_id] -= dead

    async def _broadcast_pool(self, pool: Set[WebSocket], data: dict):
        dead = set()
        msg = json.dumps(data, default=str)
        for ws in pool.copy():
            try:
                await ws.send_text(msg)
            except Exception:
                dead.add(ws)
        if dead:
            async with self._lock:
                pool -= dead

    async def broadcast_state(self, data: dict):
        """Send to every /ws client (task-detail pages, sidebar list, etc.).

        Used for cross-task state_change events that all clients need to
        refresh their caches on — NOT for per-task agent_activity.
        """
        await self._broadcast_pool(self.state_subs, data)

    async def broadcast_activity(self, data: dict):
        """Send to every /ws/activity client (pulse, shell).

        Used for the global agent-activity stream. /ws clients are NOT in
        this pool, so task-detail pages cannot receive events from other
        tasks through this channel.

        Side effect: when the broadcast is an orchestrator_state event,
        record it as the snapshot served to future client connects (see
        connect_activity). This is the cheapest way to fix the "page
        refreshed after a state change → chip stuck idle" bug; the WS
        stream becomes "snapshot + tail" instead of "tail only".
        """
        if (
            data.get("type") == "agent_activity"
            and isinstance(data.get("event"), dict)
            and data["event"].get("type") == "orchestrator_state"
        ):
            tid = data["event"].get("task_id") or data.get("task_id")
            if tid:
                self._last_orchestrator_state_msg[tid] = data
        await self._broadcast_pool(self.activity_subs, data)


ws_manager = ConnectionManager()


def broadcast_agent_event(event_type: str, payload: dict) -> None:
    """Schedule a global broadcast of an agent event to /ws/activity only.

    Fire-and-forget helper for subsystems (bridge, sense, hashi, …) that want
    to surface activity into the pulse without needing task scope. Safe to call
    from sync code — no-ops if no running loop.

    Goes to the activity pool only: task-detail /ws clients must not receive
    untagged global events that would pollute their per-task feed.
    """
    loop = getattr(event_watcher, "loop", None)
    if loop is None or not loop.is_running():
        return
    msg = {
        "type": _WS_ENVELOPE_AGENT_ACTIVITY,
        "task_id": None,
        "event": {"type": event_type, **payload},
    }
    asyncio.run_coroutine_threadsafe(ws_manager.broadcast_activity(msg), loop)


def broadcast_orchestrator_state(
    state: str,
    label: str,
    task_id: str | None = None,
) -> None:
    """Broadcast an orchestrator lifecycle event to the OkuroThinker widget.

    Emits into the same /ws/activity stream as other agent events, tagged as
    ``event.type == "orchestrator_state"`` so the thinker hook can filter
    without affecting pulse-rate calculations.

    states:
        idle       — nothing running; widget can hide
        thinking   — request received, preparing the call
        planning   — decomposer is running
        running    — a subtask is executing (include subtask_id in payload)
        generating — post-completion work (continuation suggestions, capability harvest)
        complete   — terminal state for a task; transitions to idle after
        error      — something failed; widget surfaces the label

    label: short human string (≤60 chars) shown next to the animation.
        Leads with a verb in present-continuous: "Planning phase 2…",
        "Running backend-engineer…", "Generating 3 next steps…".
    """
    payload = {"state": state, "label": label}
    if task_id:
        payload["task_id"] = task_id
    broadcast_agent_event("orchestrator_state", payload)


# -- EventWatcher (watchdog on tasks/ directory) --


class EventWatcherOffsetStore:
    """C9 — persisted byte-offset store for tailed log files.

    The pre-fix EventWatcher held ``_file_positions: Dict[str, int]`` in
    memory only. On process restart the dict was empty; the bootstrap path
    then seeked every existing ``.activity.jsonl`` to ``stat().st_size`` so
    a restart wouldn't replay history — but that also meant **events
    written during the downtime window were never broadcast** (audit
    `02-invariants.md` §C9 "restart loss class").

    Contract:
        store = EventWatcherOffsetStore(tasks_dir)
        store.set_offset(path, 42)
        # process restarts ...
        EventWatcherOffsetStore(tasks_dir).get_offset(path)  -> 42

    Persistence layout: a single SQLite file at
    ``tasks_dir / ".watcher-offsets.db"`` with one row per watched path.
    SQLite is chosen over per-file ``.offset`` markers because the watcher
    tails ~30+ files concurrently and the bulk of writes hit a single
    table — one fsync per commit beats per-file inode churn.

    Thread-safety: each call opens its own short-lived connection so
    callers from the asyncio loop, the watchdog thread, and tests don't
    share state. SQLite handles serialization at the DB level.
    """

    def __init__(self, tasks_dir: Path):
        self.tasks_dir = Path(tasks_dir)
        # Place the offsets DB beside the tasks tree so it travels with
        # the orchestrator root (OKURO_ROOT). The parent always exists in
        # production (tasks/ is created at startup); in unit-test land
        # the fixture creates it. Be defensive anyway.
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.tasks_dir / ".watcher-offsets.db"
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        import sqlite3
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS offsets ("
                " path TEXT PRIMARY KEY,"
                " offset INTEGER NOT NULL,"
                " updated_at TEXT NOT NULL"
                ")"
            )
            conn.commit()

    def get_offset(self, path: Path) -> int:
        """Return the persisted offset for ``path``, or 0 if unknown."""
        import sqlite3
        key = str(path)
        try:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.execute(
                    "SELECT offset FROM offsets WHERE path = ?", (key,)
                )
                row = cur.fetchone()
                return int(row[0]) if row else 0
        except sqlite3.Error as exc:
            logger.warning("offset read failed for %s: %r", key, exc)
            return 0

    def set_offset(self, path: Path, offset: int) -> None:
        """Persist ``offset`` for ``path``. Upserts on path."""
        import sqlite3
        key = str(path)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO offsets (path, offset, updated_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(path) DO UPDATE SET "
                    " offset = excluded.offset,"
                    " updated_at = excluded.updated_at",
                    (key, int(offset), datetime.utcnow().isoformat()),
                )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("offset write failed for %s: %r", key, exc)


class LogFileHandler(FileSystemEventHandler):
    """Watches for log.jsonl changes and dispatches new events.

    Note: .activity.jsonl is intentionally NOT handled here. The dispatcher
    holds that file open for the duration of a subagent run with periodic
    flushes; macOS FSEvents coalesces on_modified events for long-held-open
    file descriptors and only delivers them when the FD is closed (verified
    live: 50 writes over 5s with flush after each → 0 FSEvents until close,
    then all 50 fire at once). EventWatcher._poll_activity_files() handles
    .activity.jsonl via direct polling instead.
    """

    def __init__(self, watcher: "EventWatcher"):
        self.watcher = watcher
        self._last_sizes: Dict[str, int] = {}
        self._debounce: Dict[str, float] = {}

    def on_modified(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if path.name != "log.jsonl":
            return

        # Debounce
        now = time.time()
        key = str(path)
        if key in self._debounce and now - self._debounce[key] < 0.3:
            return
        self._debounce[key] = now

        self._dispatch(path)

    def on_created(self, event):
        """A brand-new task's log.jsonl.

        The first row of every log is ``task_created``, written milliseconds
        after the task directory is made. A recursive inotify watch on a NEW
        directory is added only after the watcher sees that directory, so a
        file written inside the gap arrives as a (synthetic) created event and
        never as a modify — the start would wait for the task's next write to
        be heard. Dispatched without touching the debounce: recording it there
        would swallow the real modify that follows within 0.3 s.
        """
        if event.is_directory:
            return
        path = Path(event.src_path)
        if path.name != "log.jsonl":
            return
        self._dispatch(path)

    def _dispatch(self, path: Path) -> None:
        # Extract task_id from path: tasks/{task_id}/log.jsonl
        parts = path.parts
        if "tasks" in parts:
            idx = parts.index("tasks")
            if idx + 1 < len(parts):
                task_id = parts[idx + 1]
                if self.watcher.loop:
                    asyncio.run_coroutine_threadsafe(
                        self.watcher.handle_log_change(task_id, path),
                        self.watcher.loop,
                    )


class EventWatcher:
    """Watches log.jsonl files and broadcasts new events via WebSocket.

    Also tails ~/.okuro/telemetry/usage.jsonl to surface MCP tool calls
    from every okuro-infra agent (not just orchestrator task subagents).
    """

    TELEMETRY_FILE = okuro_home() / "telemetry" / "usage.jsonl"
    _TELEMETRY_POLL_SECONDS = 1.0
    # Activity tail polls per-task .activity.jsonl files. Required because
    # macOS FSEvents coalesces on_modified events for files held open with
    # periodic flushes (the dispatcher's exact write pattern), only firing
    # when the FD closes — by which time the subagent has finished and the
    # "live" stream is moot. 250ms gives sub-second perceived latency.
    _ACTIVITY_POLL_SECONDS = 0.25
    # Live tool-call tail (okuro.trace.live). Half a second keeps a call
    # within a few meter columns of when it happened.
    _LIVE_POLL_SECONDS = 0.5

    def __init__(self, tasks_dir: Path):
        self.tasks_dir = tasks_dir
        self.observer: Observer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        # C9 — persisted offset store; survives process restart so events
        # written during downtime are still tailed on next boot. The
        # ``_file_positions`` dict is now a write-through in-memory cache
        # in front of the SQLite store, kept so the hot tail loop doesn't
        # round-trip to disk on every iteration.
        self._offset_store = EventWatcherOffsetStore(tasks_dir)
        self._file_positions: Dict[str, int] = {}
        self._telemetry_task: asyncio.Task | None = None
        self._live_task: asyncio.Task | None = None
        self._activity_task: asyncio.Task | None = None
        # Per-session cache so we don't hit the sessions table for every
        # tool call. Populated lazily from sessions.pid the first time we
        # see a given session_id on the telemetry tail. Sized loosely —
        # session_ids are long-lived, the cache is bounded by concurrent
        # agents, not by call volume.
        self._session_pid_cache: Dict[str, tuple[int | None, str | None]] = {}

    def _get_pos(self, path: Path) -> int:
        """Look up the current read offset, preferring in-memory cache."""
        key = str(path)
        if key in self._file_positions:
            return self._file_positions[key]
        # Lazy hydration from the persisted store on first lookup.
        persisted = self._offset_store.get_offset(path)
        self._file_positions[key] = persisted
        return persisted

    def _set_pos(self, path: Path, offset: int) -> None:
        """Update the in-memory cache AND the persisted store."""
        key = str(path)
        self._file_positions[key] = offset
        self._offset_store.set_offset(path, offset)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.observer = Observer()
        handler = LogFileHandler(self)
        if self.tasks_dir.exists():
            self.observer.schedule(handler, str(self.tasks_dir), recursive=True)
            self.observer.start()
            logger.info(f"EventWatcher started on {self.tasks_dir}")

        # C9 — On startup, hydrate the in-memory cache from the persisted
        # store. If a file has no persisted offset (first-ever start, or a
        # freshly created task), seek to EOF so we don't replay history.
        # The persisted offset is the SoT — never overwrite a known offset
        # with EOF.
        try:
            if self.TELEMETRY_FILE.exists():
                persisted = self._offset_store.get_offset(self.TELEMETRY_FILE)
                if persisted > 0:
                    self._file_positions[str(self.TELEMETRY_FILE)] = persisted
                else:
                    eof = self.TELEMETRY_FILE.stat().st_size
                    self._set_pos(self.TELEMETRY_FILE, eof)
        except OSError:
            pass
        if self.tasks_dir.exists():
            # Same shape as the tail loop: d_type instead of an is_dir stat,
            # and one stat on the FILE instead of exists+stat.
            with os.scandir(self.tasks_dir) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    act = Path(entry.path) / ".activity.jsonl"
                    try:
                        eof = os.stat(act).st_size
                    except OSError:
                        continue
                    try:
                        persisted = self._offset_store.get_offset(act)
                        if persisted > 0:
                            self._file_positions[str(act)] = persisted
                        else:
                            self._set_pos(act, eof)
                    except OSError:
                        pass
        self._telemetry_task = asyncio.create_task(self._tail_telemetry())
        self._activity_task = asyncio.create_task(self._tail_activity_files())
        self._live_task = asyncio.create_task(self._tail_live_tool_calls())

    def is_alive(self) -> bool:
        """Check if the observer thread is still running."""
        if self.observer and not self.observer.is_alive():
            logger.error("EventWatcher observer thread died — real-time updates are stopped")
            return False
        return True

    async def stop(self):
        for task in (self._telemetry_task, self._activity_task, self._live_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        if self.observer:
            self.observer.stop()
            self.observer.join()
            logger.info("EventWatcher stopped")

    async def _tail_activity_files(self):
        """Poll every task's .activity.jsonl and broadcast new lines.

        FSEvents-bypass: the dispatcher holds .activity.jsonl open for the
        whole subagent run with periodic flush; macOS coalesces watchdog
        on_modified events until the FD is closed. Polling sees flushed
        bytes immediately. handle_activity_change does the actual byte
        read + broadcast and dedupes via self._file_positions[pos_key],
        so a future watchdog fire on close becomes a no-op.
        """
        while True:
            try:
                if self.tasks_dir.exists():
                    seen = 0
                    with os.scandir(self.tasks_dir) as entries:
                        for entry in entries:
                            # d_type from getdents — no stat syscall on ext4.
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            # Stat THE FILE, never entry.stat(): entry is the
                            # TASK DIRECTORY, so entry.stat().st_size is 4096.
                            # Compared against a byte offset that makes
                            # ``size <= last_pos`` true for every task whose
                            # activity log passed 4 KB, and the live stream
                            # stops broadcasting with no exception and no log
                            # line — while every latency metric improves,
                            # because the work genuinely disappeared.
                            activity_path = Path(entry.path) / ".activity.jsonl"
                            try:
                                size = os.stat(activity_path).st_size
                            except OSError:
                                continue
                            seen += 1
                            last_pos = self._get_pos(activity_path)
                            if size > last_pos:
                                await self.handle_activity_change(
                                    entry.name, activity_path
                                )
                            # Hand the loop back periodically. Without this the
                            # whole scan is one uninterruptible block: the
                            # profile measured 3.8ms per cycle alone but 473ms
                            # with two CPU-bound threads competing for the GIL,
                            # and for that whole window the loop can neither
                            # accept nor answer anything. Safe at this level —
                            # handle_activity_change's read-modify-write of the
                            # offset has no await inside it, so a yield here
                            # cannot interleave into it.
                            if seen % 50 == 0:
                                await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"activity tail error: {e}")
            await asyncio.sleep(self._ACTIVITY_POLL_SECONDS)

    def _resolve_session_pid(
        self, session_id: str, fallback_provider: str | None
    ) -> tuple[int | None, str | None]:
        """Return (pid, provider) for a session_id, cached.

        The telemetry line carries provider but not pid — pid is only in
        the sessions table (populated by create_session at bootstrap).
        Cache the lookup so the tail stays fast at steady state.
        """
        cached = self._session_pid_cache.get(session_id)
        if cached is not None:
            return cached
        pid: int | None = None
        provider: str | None = fallback_provider
        try:
            from okuro.db import get_db
            row = get_db().fetchone(
                "SELECT pid, provider FROM sessions WHERE session_id = ?",
                (session_id,),
            )
            if row is not None:
                pid = row["pid"]
                provider = row["provider"] or fallback_provider
        except Exception as e:
            logger.debug(f"session pid lookup failed for {session_id}: {e}")
        self._session_pid_cache[session_id] = (pid, provider)
        return pid, provider

    async def _stamp_agent_heartbeat(self, entry: dict) -> None:
        """Make every telemetry line stamp a heartbeat for its agent.

        This is the systematic presence feed: any process that writes to
        usage.jsonl (regardless of which version of the MCP middleware it
        loaded) gets its agent row refreshed here. Also auto-links the
        session row to its agent the first time we see it, so historical
        sessions created before the agents migration pick up agent_id
        retroactively without a backfill script.

        Attribution priority:
          1. `entry.pid` — set by the writer itself via os.getpid() inside
             log_call. Authoritative: each subprocess knows its own pid,
             immune to shared-marker collisions between parallel claude-code
             CLIs.
          2. Session→pid lookup in the sessions table. Fallback for entries
             emitted before log_call started stamping pid (transitional).
        """
        session_id = entry.get("session")
        provider = entry.get("provider")
        if not provider or provider == "unknown":
            return

        pid = entry.get("pid")
        resolved_provider: str | None = provider
        relay_session = entry.get("relay_session")
        if not pid and session_id and not relay_session:
            pid, resolved_provider = self._resolve_session_pid(session_id, provider)
        if pid is None and not relay_session:
            return
        try:
            from okuro.sense.agents import RELAY_TRANSPORT, upsert_heartbeat
            if relay_session:
                # A relay call's pid is the shared daemon's: the agent is the CHAT (option B).
                agent_id = upsert_heartbeat(
                    provider=resolved_provider or provider,
                    transport=RELAY_TRANSPORT, http_session_id=str(relay_session),
                )
            else:
                agent_id = upsert_heartbeat(
                    provider=resolved_provider or provider, pid=pid,
                )
            if agent_id is None:
                return
            # Opportunistic link: fill sessions.agent_id for rows that
            # predate the agents layer. Guarded so an existing link is
            # never overwritten.
            from okuro.db import get_db
            db = get_db()
            db.execute(
                "UPDATE sessions SET agent_id = ? "
                "WHERE session_id = ? AND agent_id IS NULL",
                (agent_id, session_id),
            )
            db.conn.commit()
        except Exception as e:
            logger.debug(f"heartbeat stamp failed for {session_id}: {e}")

    async def _tail_telemetry(self):
        """Poll ~/.okuro/telemetry/usage.jsonl and broadcast new MCP tool calls.

        Every okuro agent (claude-code / gemini / codex / cursor) writes to this
        file via okuro.telemetry.logger.log_call. Tailing it makes the pulse
        reflect *all* okuro-infra activity, not just orchestrator task subagents,
        AND serves as the primary heartbeat source for the agents layer —
        existing MCP subprocesses that loaded the pre-agents middleware still
        appear as "live" as long as they keep writing telemetry.
        """
        pos_key = str(self.TELEMETRY_FILE)
        while True:
            try:
                if self.TELEMETRY_FILE.exists():
                    last_pos = self._get_pos(self.TELEMETRY_FILE)
                    try:
                        size = self.TELEMETRY_FILE.stat().st_size
                    except OSError:
                        size = last_pos
                    if size < last_pos:
                        last_pos = 0  # file rotated
                    if size > last_pos:
                        with open(self.TELEMETRY_FILE) as f:
                            f.seek(last_pos)
                            for line in f:
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    entry = json.loads(line)
                                except json.JSONDecodeError:
                                    continue
                                # Skip synthetic rows the system writes to
                                # itself (e.g., doctor's telemetry_write_health
                                # probe). They have no provider/pid so the
                                # heartbeat path already drops them, but the
                                # broadcast path used to forward them as
                                # mcp_tool_call — inflating CALLS in the pulse
                                # view while AGENTS stayed at 0.
                                if entry.get("type") == "doctor_probe":
                                    continue
                                # Stamp heartbeat FIRST so presence reflects
                                # activity even if the WS broadcast errors.
                                await self._stamp_agent_heartbeat(entry)
                                # Propagate task_id + subtask_id from the
                                # telemetry entry into BOTH the envelope (so
                                # the per-task WS filter keeps them on the
                                # right task) AND the inner event (so the
                                # activity-feed component's subtask scope
                                # filter can match them). Pre-fix, both
                                # fields were dropped → role-researcher
                                # Phase 0 subagent appeared to do nothing in
                                # the panel while it was actively spawning
                                # tool calls. The dispatcher already stamps
                                # these onto every subagent's child env via
                                # OKURO_TASK_ID / OKURO_SUBTASK_ID; the MCP
                                # client adds them to each telemetry row.
                                _ent_task = entry.get("task_id")
                                _ent_sub = entry.get("subtask_id")
                                await ws_manager.broadcast_activity({
                                    "type": _WS_ENVELOPE_AGENT_ACTIVITY,
                                    "task_id": _ent_task,
                                    "event": {
                                        "type": _WS_INNER_MCP_TOOL_CALL,
                                        "server": entry.get("server"),
                                        "tool": entry.get("tool"),
                                        "provider": entry.get("provider"),
                                        "session": entry.get("session"),
                                        "task_id": _ent_task,
                                        "subtask_id": _ent_sub,
                                        "role": entry.get("subtask_role"),
                                        "ok": entry.get("ok", True),
                                        "latency_ms": entry.get("latency_ms"),
                                        "preview": entry.get("preview"),
                                        "ts": entry.get("ts"),
                                        # The live tail already counts this
                                        # provider's calls, okuro MCP included.
                                        "pulse": not is_tailed(entry.get("provider")),
                                    },
                                })
                            self._set_pos(self.TELEMETRY_FILE, f.tell())
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"telemetry tail error: {e}")
            await asyncio.sleep(self._TELEMETRY_POLL_SECONDS)

    async def _tail_live_tool_calls(self):
        """Broadcast every agent CLI's tool calls, read from the CLIs' own logs.

        Provider-agnostic: the sources live in ``okuro.trace.live``. The
        poll runs in a thread because the Claude source walks ~1k files on
        each rescan. One event per call, type ``tool_call``, which the pulse
        counts and the preview feed does not render.
        """
        tail = LiveTail()
        while True:
            try:
                calls = await asyncio.to_thread(tail.poll)
                for c in calls:
                    await ws_manager.broadcast_activity({
                        "type": _WS_ENVELOPE_AGENT_ACTIVITY,
                        "task_id": None,
                        "event": {
                            "type": "tool_call",
                            "provider": c.provider,
                            "session": c.session,
                            "tool": c.tool,
                            "ts": datetime.utcfromtimestamp(c.ts).isoformat() + "Z",
                            "pulse": True,
                        },
                    })
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"live tool-call tail error: {e}")
            await asyncio.sleep(self._LIVE_POLL_SECONDS)

    async def handle_log_change(self, task_id: str, log_path: Path):
        """Read new lines from log.jsonl and broadcast them.

        COALESCING CONTRACT (2026-07-30) — read this before changing the loop.

        The watchdog debounce collapses a write burst into ONE call to this
        method that then iterates over every new line. Until this fix the loop
        body did, per allowlisted line: invalidate the snapshot cache, run the
        *sync* ``read_task_snapshot`` (191 ms at the p99 108 KB plan, because
        the invalidate one line earlier guarantees the cold path), and emit a
        ``state_change`` frame. A review round emits five allowlisted events
        back to back; the busiest observed second held 26. Measured on the p99
        plan with ``scripts/streamline_latency_bench.py``: 26 ``state_change``
        + 26 ``snapshot`` frames, last frame 5.3 s after the append, and 52
        frontend GETs — because ``use-websocket.ts`` blanket-invalidates 8
        query keys on *every* ``state_change`` and never reads ``event_type``.

        So the per-line work was 26 renders of one semantic change. Now:

        - ``log`` frames stay PER LINE. The log view needs every entry.
        - ``orchestrator_state`` forwarding stays PER LINE. It carries ``seq``
          and drives the thinker pill's ordering guard.
        - ``state_change`` + ``snapshot`` fire ONCE per task per batch, after
          the loop, carrying the full list of triggering types so no consumer
          loses information (see :meth:`_push_coalesced_state`).
        """
        try:
            last_pos = self._get_pos(log_path)

            with open(log_path) as f:
                f.seek(last_pos)
                new_lines = f.readlines()
                self._set_pos(log_path, f.tell())

            # Allowlisted types seen in THIS batch, in order. Non-empty ⇒ emit
            # exactly one state_change + one snapshot once the loop is done.
            state_change_types: list[str] = []

            for line in new_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    await ws_manager.broadcast_to_task(task_id, {
                        "type": _WS_ENVELOPE_LOG,
                        "task_id": task_id,
                        "entry": event,
                        "timestamp": datetime.utcnow().isoformat(),
                    })
                    # Task state changes go to every /ws client so
                    # sidebars/task lists invalidate their caches. Stays in
                    # the state pool — does NOT hit /ws/activity pulse
                    # clients. Deferred to the batch tail below.
                    #
                    # C7 — the allowlist lives at module level (top of file).
                    # Adding a new state-change emitter without registering it
                    # there raises ValueError at the state.emit_event boundary.
                    if event.get("type") in _STATE_CHANGE_EVENTS:
                        state_change_types.append(event.get("type"))

                    # A task came into existence — tell every open page, not
                    # just a subscriber of this task (nobody can be subscribed
                    # to a task they have not heard of yet).
                    if event.get("type") == "task_created":
                        frame = await asyncio.to_thread(
                            _task_started_frame, self.tasks_dir, task_id, event,
                        )
                        if frame is not None:
                            await ws_manager.broadcast_activity(frame)

                    # Forward orchestrator_state events from the engine
                    # subprocess into the global activity stream so the
                    # OkuroThinker widget picks them up without needing a
                    # second IPC path.
                    if event.get("type") == "orchestrator_state":
                        # Carry the append_log seq through so the FE pill can
                        # drop out-of-order / stale-replay frames (Phase 0).
                        _seq = event.get("seq")
                        await ws_manager.broadcast_activity({
                            "type": _WS_ENVELOPE_AGENT_ACTIVITY,
                            "task_id": task_id,
                            "seq": _seq,
                            "event": {
                                "type": "orchestrator_state",
                                "state": event.get("state", "idle"),
                                "label": event.get("label", ""),
                                "task_id": task_id,
                                "seq": _seq,
                            },
                        })
                except json.JSONDecodeError:
                    continue

            # Batch tail — one state_change + one snapshot for the whole burst.
            if state_change_types:
                await self._push_coalesced_state(task_id, state_change_types)
        except Exception as e:
            logger.error(f"Error handling log change for {task_id}: {e}")

    async def _push_coalesced_state(self, task_id: str, triggers: list[str]) -> None:
        """Emit ONE ``state_change`` + ONE ``snapshot`` for a batch of events.

        Split out of :meth:`handle_log_change` so the coalescing contract has a
        single call site and a single test surface.

        Two things here are deliberate and load-bearing:

        **The invalidate stays.** It looks redundant next to the mtime cache,
        but it is the only freshness mechanism the snapshot has for log-derived
        fields: ``read_task_snapshot`` derives from ``log.jsonl`` too
        (``state_reader.py`` "Every /api/tasks/{id}/snapshot GET used to
        re-read task.yaml + plan.yaml + log.jsonl"), while the cache signature
        is only the ``(task.yaml, plan.yaml)`` mtime pair. An event appended to
        ``log.jsonl`` alone moves neither mtime, so without the explicit
        invalidate every log-derived field goes permanently stale. Batching it
        keeps that correctness — the read that follows is still cold — while
        paying for the cold read once per burst instead of once per line.

        **The read runs off the event loop.** ``read_task_snapshot`` is a sync
        ``def``; called bare inside a coroutine it holds the loop for its full
        duration. ``asyncio.to_thread`` hands it to a worker. Consequence worth
        stating: ``state_reader``'s module-level ``_SNAPSHOT_CACHE`` /
        ``_SUMMARY_CACHE`` dicts are now written from a worker thread
        concurrently with the sync read endpoints that Starlette already
        threadpools. Both writers only ever rebind whole dict entries, and dict
        item assignment is atomic under the GIL, so a reader sees either the
        old or the new entry — never a torn one. Do not add read-modify-write
        logic to those caches without a lock.
        """
        # event_type keeps the single-value shape every existing consumer was
        # written against (the frontend's state_change case does not read it at
        # all — it blanket-invalidates); event_types carries the full batch so a
        # future consumer that DOES care loses nothing to coalescing.
        await ws_manager.broadcast_state({
            "type": _WS_ENVELOPE_STATE_CHANGE,
            "task_id": task_id,
            "event_type": triggers[-1],
            "event_types": triggers,
            "coalesced": len(triggers),
            "timestamp": utc_now_naive().isoformat(),
        })

        # Push the freshly-rendered snapshot so subscribers update without a
        # /snapshot round-trip. The FE applies the payload directly.
        try:
            from okuro.orchestrator.api.state_reader import (
                read_task_snapshot,
                invalidate_snapshot_cache,
            )
            from pathlib import Path as _Path
            # C9 — belt-and-suspenders invalidation: direct append_log writers
            # that bypass state.emit_event land here when the EventWatcher
            # reads the line off disk. Invalidate before re-reading so the WS
            # push and any downstream GET serve the fresh post-mutation
            # snapshot from cache.
            invalidate_snapshot_cache(task_id)
            _snap = await asyncio.to_thread(
                read_task_snapshot, _Path(TASKS_DIR) / task_id
            )
            if _snap is not None:
                await ws_manager.broadcast_state({
                    "type": _WS_ENVELOPE_SNAPSHOT,
                    "task_id": task_id,
                    "snapshot": _snap,
                    "trigger": triggers[-1],
                    "triggers": triggers,
                    "timestamp": utc_now_naive().isoformat(),
                })
        except Exception as _exc:
            logger.warning(f"snapshot push failed for {task_id}: {_exc}")

    async def handle_activity_change(self, task_id: str, activity_path: Path):
        """Read new lines from .activity.jsonl and broadcast as agent_activity events."""
        try:
            last_pos = self._get_pos(activity_path)

            # Safety: if file somehow got smaller, reset position
            try:
                file_size = activity_path.stat().st_size
                if file_size < last_pos:
                    last_pos = 0
            except OSError:
                return

            with open(activity_path) as f:
                f.seek(last_pos)
                new_lines = f.readlines()
                self._set_pos(activity_path, f.tell())

            for line in new_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue

                # C4 — drop phantom subagent emissions before broadcast.
                # When a duplicate-dispatch (LF1/LF2) or a 600 s claude-cli
                # watchdog timeout writes events for a subtask the engine
                # already marked done, is_phantom_event detects the
                # terminal precedence and we skip the broadcast entirely.
                # Fail-open: any error falls through to broadcast.
                ev_sub = event.get("subtask_id")
                ev_ts = event.get("ts") or ""
                if ev_sub and ev_ts:
                    try:
                        if is_phantom_event(
                            task_id, ev_sub, ev_ts,
                            tasks_dir=self.tasks_dir,
                        ):
                            logger.debug(
                                "phantom event dropped for %s/%s @ %s",
                                task_id, ev_sub, ev_ts,
                            )
                            continue
                    except Exception:
                        pass

                msg = {
                    "type": _WS_ENVELOPE_AGENT_ACTIVITY,
                    "task_id": task_id,
                    "event": event,
                }
                await ws_manager.broadcast_to_task(task_id, msg)
                # tool_use / text also feed the global pulse (/ws/activity).
                # Do NOT hit /ws state-pool clients — they'd see another
                # task's activity in their task-detail feed.
                if event.get("type") in ("tool_use", "text"):
                    # Still broadcast for the feed, but NOT counted as pulse
                    # activity: every orchestrator subagent is a claude /
                    # codex / agy CLI that writes its own session log, which
                    # the live tail already counts — and `text` was never a
                    # tool call.
                    await ws_manager.broadcast_activity(
                        {**msg, "event": {**event, "pulse": False}}
                    )
        except Exception as e:
            logger.error(f"Error handling activity change for {task_id}: {e}")


event_watcher = EventWatcher(TASKS_DIR)


# -- App Lifespan --

def _resume_isolated_orphans(make) -> list:
    from okuro.extensions import isolations
    from okuro.extensions.isolation import entered

    out: list = []
    for iso in isolations():
        try:
            with entered(iso):
                out += make.QUEUE.resume_orphans()
        except Exception as exc:  # noqa: BLE001 — one scope never stops the others
            logger.warning(f"Make job resume in {getattr(iso, 'name', '?')} failed: {exc}")
    return out


def _settle_list_runs() -> list:
    """NEVER A GHOST (owner 2026-11-04): a list run whose job ended without
    finishing is STOPPED — okuro's store and every isolation's — and waits
    for the owner's Resume or Cancel (never resumed here)."""
    from okuro.extensions import isolations
    from okuro.extensions.isolation import entered
    from okuro.media.prompt_sets.run import settle_runs

    out: list = []
    try:
        out += settle_runs()
    except Exception as exc:  # noqa: BLE001 — one store never stops the others
        logger.warning(f"list run settle failed: {exc}")
    for iso in isolations():
        try:
            with entered(iso):
                out += settle_runs()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"list run settle in {getattr(iso, 'name', '?')} failed: {exc}")
    # ONE LINE (owner 2026-11-20): the line is free — the list run that waited
    # longest starts, in okuro's store or an isolation's (a run whose job ended
    # any other way than through its rows, a cancel, the owner's Pause)
    try:
        from okuro.media.prompt_sets.run import take_next

        take_next()
    except Exception as exc:  # noqa: BLE001 — tried again on the next loop
        logger.warning(f"list run line: the next run did not start: {exc}")
    return out


def _settle_studio_runs() -> list:
    """NEVER A GHOST for Studio flow runs (S1-b): a run whose job ended
    without finishing is PARKED ("ended") — okuro's store and every
    isolation's — and waits for Resume or Cancel (never resumed here); a
    cancelled run leaves nothing waiting or running in Make
    (media/studio_runs.settle_runs). A job unit outlives an API restart
    (its own systemd cgroup), so no deploy hold is needed."""
    from okuro.extensions import isolations
    from okuro.extensions.isolation import entered
    from okuro.media.studio_runs import settle_runs

    out: list = []
    try:
        out += settle_runs()
    except Exception as exc:  # noqa: BLE001 — one store never stops the others
        logger.warning(f"studio run settle failed: {exc}")
    for iso in isolations():
        try:
            with entered(iso):
                out += settle_runs()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"studio run settle in {getattr(iso, 'name', '?')} failed: {exc}")
    return out


def _resume_list_runs_after_update(before: str) -> dict:
    """A deploy is safe for runs (owner 2026-11-04): the list runs the drain
    paused before THIS process started go on — okuro's store and every
    isolation's (inside one only while it is open, else they show Stopped)."""
    from okuro.extensions import isolations
    from okuro.extensions.isolation import entered
    from okuro.media.prompt_sets.run import resume_after_update

    out: dict = {"resumed": [], "going_on": [], "stopped": []}

    def add(got: dict) -> None:
        for k in out:
            out[k] += got.get(k) or []

    try:
        add(resume_after_update(before=before))
    except Exception as exc:  # noqa: BLE001 — one store never stops the others
        logger.warning(f"list runs not taken up after the update: {exc}")
    for iso in isolations():
        try:
            with entered(iso):
                add(resume_after_update(before=before, iso=iso))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"list runs in {getattr(iso, 'name', '?')} not taken up: {exc}")
    return out


def _resume_studio_runs_after_update(before: str) -> dict:
    """A deploy is safe for Studio flow runs too (S1-b review S6, the list
    runs' rule): the runs the drain paused (hold update) before THIS process
    started go on — okuro's store and every isolation's (inside one only
    while it is open, else they wait for the person: hold locked)."""
    from okuro.extensions import isolations
    from okuro.extensions.isolation import entered
    from okuro.media.studio_runs import resume_after_update

    out: dict = {"resumed": [], "going_on": [], "stopped": []}

    def add(got: dict) -> None:
        for k in out:
            out[k] += got.get(k) or []

    try:
        add(resume_after_update(before=before))
    except Exception as exc:  # noqa: BLE001 — one store never stops the others
        logger.warning(f"studio runs not taken up after the update: {exc}")
    for iso in isolations():
        try:
            with entered(iso):
                add(resume_after_update(before=before, iso=iso))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"studio runs in {getattr(iso, 'name', '?')} not taken up: {exc}")
    return out


async def _make_resume_loop(first_s: float = 5.0, every_s: float = 30.0) -> None:
    from datetime import datetime, timezone

    # this process's start: a deploy's hold set before it is taken up, one set
    # after it (a drain going on now, before OUR restart) is left alone
    started = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await asyncio.sleep(first_s)
    while True:
        try:
            from okuro.media import make

            ids = await asyncio.to_thread(make.QUEUE.resume_orphans)
            if ids:
                logger.info("Make: re-running %d job(s) whose process ended: %s",
                            len(ids), ", ".join(ids))
            # every isolated scope's line too: its orphans are settled there
            # (never run again on their own) instead of waiting "In line"
            # for good (an isolation, measured 2026-11-03)
            ids = await asyncio.to_thread(_resume_isolated_orphans, make)
            if ids:
                logger.info("Make: re-running %d isolated job(s) whose process ended",
                            len(ids))
            # the list runs a deploy paused before this process started go on
            got = await asyncio.to_thread(_resume_list_runs_after_update, started)
            if any(got.values()):
                logger.info("Make: list runs after the update — resumed %s, going on %s, "
                            "stopped %s", got["resumed"], got["going_on"], got["stopped"])
            # a list run whose job ended without finishing: Stopped, never a ghost
            ids = await asyncio.to_thread(_settle_list_runs)
            if ids:
                logger.info("Make: %d list run(s) stopped — their job ended: %s",
                            len(ids), ", ".join(ids))
        except Exception as exc:  # noqa: BLE001 — never stops the server
            logger.warning(f"Make job resume failed: {exc}")
        # Studio flow runs, in their own try (review N5): a failure above never
        # skips them. The runs a deploy paused go on; then the never-a-ghost settle.
        try:
            got = await asyncio.to_thread(_resume_studio_runs_after_update, started)
            if any(got.values()):
                logger.info("Studio: flow runs after the update — resumed %s, going on %s, "
                            "waiting for you %s", got["resumed"], got["going_on"],
                            got["stopped"])
            ids = await asyncio.to_thread(_settle_studio_runs)
            if ids:
                logger.info("Studio: %d flow run(s) settled: %s", len(ids), ", ".join(ids))
        except Exception as exc:  # noqa: BLE001 — never stops the server
            logger.warning(f"Studio run resume/settle failed: {exc}")
        await asyncio.sleep(every_s)


def _stop_jobs_of_closed_runs(base: Path) -> list[str]:
    """B8 (I04) — cancel the unsettled jobs of runs that are over: finished,
    stopped or cancelled (``halted`` is not over: a crashed run keeps its
    machine work, which outlives an engine by design). Returns the job ids."""
    from okuro.jobs import runner as _runner
    from okuro.orchestrator import lifecycle
    from okuro.orchestrator.state import TERMINAL_TASK_STATUSES, is_cancelled

    stopped: list[str] = []
    seen: set[str] = set()
    for job in _runner.runner().store.list(("running", "waiting_gpu", "queued", "requeued"),
                                           limit=1000):
        tid = str(job.get("task_id") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        task_yaml = base / tid / "task.yaml"
        if not task_yaml.exists():
            continue
        try:
            data = yload(task_yaml.read_text()) or {}
        except Exception:  # noqa: BLE001
            continue
        status = str(data.get("status") or "")
        if (status in TERMINAL_TASK_STATUSES and status != "halted") or is_cancelled(data):
            for j in lifecycle.stop_machine_work(tid, base, note=f"the task is {status}"):
                stopped.append(j["job_id"])
    return stopped


def _job_watch_once(tasks_dir: Path | None = None) -> dict:
    """O5 — one pass of the engine-job-step watcher. Stateless: everything it
    needs is on disk (task.yaml awaiting, plan.yaml job_run) and in the
    `jobs` table, so an API restart (auto-deploy) loses nothing — the next
    pass, including the one at start-up, picks up where the last left off.

    1. ``okuro.jobs.reconcile()`` — settles finished units and launches due
       re-queued jobs (the O4 contract: at API start + on a timer).
    2. For every task parked on an awaiting of kind ``job`` with no engine
       alive: poll each ``waiting_job`` subtask. A done job gets its Stream-B
       artifact + Stream-A handover and is marked done here. A failed or
       cancelled job is left for the resumed engine, which routes it through
       handle_failure (normal failure handling). Requeued / running jobs keep
       waiting — never a failure.
    3. When anything settled: clear the awaiting through
       ``_clear_awaiting_resumable`` (the .resume.touch shield first) and
       ``_resume_engine_if_idle`` — the decision-gate resolve template.
    """
    from okuro.orchestrator import job_step
    from okuro.orchestrator.state import load_task as _load_task

    base = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
    out: dict = {"reconciled": None, "checked": [], "settled": [], "resumed": [],
                 "closed_run_jobs_stopped": []}
    # B8 (I04) — BEFORE reconcile launches due re-queued jobs: a run that is
    # over owns no machine work. Catches every path that ended a run without
    # the stop door (and runs that ended before B8).
    try:
        out["closed_run_jobs_stopped"] = _stop_jobs_of_closed_runs(base)
    except Exception as exc:  # noqa: BLE001 — never stops the watcher
        logger.warning(f"closed-run job sweep failed: {exc}")
    try:
        from okuro import jobs as _jobs

        out["reconciled"] = _jobs.reconcile()
    except Exception as exc:  # noqa: BLE001 — never stops the watcher
        logger.warning(f"jobs reconcile failed: {exc}")
    for task_id in job_step.tasks_awaiting_jobs(base):
        try:
            if _is_orchestrator_running(task_id, base):
                continue                      # a live engine settles its own jobs
            task = _load_task(task_id, base)
            aw = getattr(task, "awaiting", None)
            if aw is None or aw.kind != job_step.AWAITING_KIND:
                continue
            out["checked"].append(task_id)
            pending = job_step.waiting(task)
            settled_any = not pending         # stale park: let the engine decide
            for st in pending:
                cond = job_step.poll(task_id, st, base)
                if not cond.get("settled"):
                    continue
                settled_any = True
                out["settled"].append(f"{task_id}:{st.id}:{cond.get('state')}")
                if cond.get("state") == "done":
                    job_step.settle_done(task, st, cond, base)
            if not settled_any:
                continue
            _clear_awaiting_resumable(_load_task(task_id, base), base, new_status="active")
            _resume_engine_if_idle(task_id, base / task_id)
            out["resumed"].append(task_id)
        except Exception as exc:  # noqa: BLE001 — one bad task never stops the rest
            logger.warning(f"job watch: task {task_id} skipped: {exc!r}")
    return out


def _onboarding_watch_once(tasks_dir: Path | None = None) -> dict | None:
    """O8 — one pass of the onboarding request consumer: settle the running
    onboarding task onto its request row, then start the oldest
    queued request when none holds the queue. Stateless like the job watch
    (the request row carries the task id), so a restart never double-starts.
    OKURO_ONBOARDING_CONSUMER_ENABLED=0 disables it alone."""
    if os.environ.get("OKURO_ONBOARDING_CONSUMER_ENABLED", "1") == "0":
        return None
    from okuro.ai_models import onboarding

    return onboarding.consume_once(
        tasks_dir=Path(tasks_dir) if tasks_dir is not None else TASKS_DIR)


def _onboarding_frames(res: dict | None, woken: set[str]) -> list[dict]:
    """What one consumer pass tells the click that queued a request.

    The Try / Start again click holds a "Starting task…" toast keyed by the
    request id (start_token). A started request answers with the engine's own
    ``task_started`` frame; this covers the two ends that frame never comes
    for: the start was refused (``task_start_failed``), or another onboarding
    holds the one-at-a-time queue (``task_start_queued``, only for requests
    this process just woke on, so a poll tick never repeats it)."""
    frames: list[dict] = []
    if not res:
        return frames
    failed = res.get("start_failed") or {}
    if failed.get("request_id"):
        frames.append({"type": _WS_ENVELOPE_TASK_START_FAILED,
                       "start_id": failed["request_id"],
                       "reason": failed.get("reason") or "the task could not start"})
    held = res.get("held_by")
    if held:
        for rid in sorted(woken - {held}):
            frames.append({"type": _WS_ENVELOPE_TASK_START_QUEUED, "start_id": rid,
                           "reason": "Queued — it starts when the current onboarding "
                                     "finishes"})
    return frames


async def _job_watch_loop(first_s: float = 3.0, every_s: float | None = None) -> None:
    """O5 — runs ``_job_watch_once`` at API start and every ``every_s``;
    O8 — then one onboarding-consumer pass.

    A new onboarding request (``onboarding.notify_request_created``) wakes the
    loop for an immediate consumer pass instead of waiting out the tick — the
    Try click starts its task in about a second, not up to 20 s. The tick
    stays the fallback (requests written by another process, a missed wake).
    The job watch keeps its own cadence; a wake runs the consumer only."""
    from okuro.ai_models import onboarding

    every = every_s if every_s is not None else float(
        os.environ.get("OKURO_JOB_WATCH_EVERY_S", "20") or 20)
    loop = asyncio.get_running_loop()
    wake = asyncio.Event()
    woken: set[str] = set()

    def _on_request(rid: str) -> None:            # any thread
        def _set() -> None:
            woken.add(rid)
            wake.set()
        loop.call_soon_threadsafe(_set)

    unsubscribe = onboarding.on_request_created(_on_request)
    try:
        await asyncio.sleep(first_s)
        next_job_watch = 0.0
        while True:
            if loop.time() >= next_job_watch:
                next_job_watch = loop.time() + every
                try:
                    res = await asyncio.to_thread(_job_watch_once)
                    if res.get("resumed"):
                        logger.info("Job watch: resumed %s", ", ".join(res["resumed"]))
                except Exception as exc:  # noqa: BLE001 — never stops the server
                    logger.warning(f"Job watch failed: {exc}")
            wake.clear()
            woken_now = set(woken)
            woken.clear()
            try:
                res = await asyncio.to_thread(_onboarding_watch_once)
                for frame in _onboarding_frames(res, woken_now):
                    await ws_manager.broadcast_activity(frame)
            except Exception as exc:  # noqa: BLE001 — never stops the server
                logger.warning(f"Onboarding consumer failed: {exc}")
            try:
                await asyncio.wait_for(wake.wait(),
                                       timeout=max(0.0, next_job_watch - loop.time()))
            except (asyncio.TimeoutError, TimeoutError):
                pass
    finally:
        unsubscribe()


def _prewarm_ability_snapshot():
    """Start the ability-map snapshot's pre-warm (ai_models/ability_snapshot.
    prewarm: a background thread, normal scope only). Returns its thread or
    None; a failure to even start it is logged, never raised."""
    try:
        from okuro.ai_models.ability_snapshot import prewarm

        return prewarm()
    except Exception as exc:  # noqa: BLE001 — the first compile builds the map instead
        logger.warning(f"ability snapshot pre-warm not started: {exc}")
        return None


def _prewarm_page_reads(after=None):
    """PRODUCE > Abilities' two reads, once, in the background after the map's
    pre-warm (ai_models/ability_snapshot.prewarm_page_reads): the first visit
    after a restart then does not pay their lazy imports and first fills.
    Returns its thread or None; a failure to start it is logged, never raised."""
    try:
        from okuro.ai_models.ability_snapshot import prewarm_page_reads

        return prewarm_page_reads(after=after)
    except Exception as exc:  # noqa: BLE001 — the first visit pays for it instead
        logger.warning(f"abilities page pre-warm not started: {exc}")
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting Okuro Orchestrator API Server")
    logger.info(f"Okuro root: {OKURO_ROOT}")
    logger.info(f"Tasks dir: {TASKS_DIR}")
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    # B8 (I03) — the API serves the tools every running part calls; a part
    # whose attempt spans this boot broke because okuro restarted, and the
    # engine gives it back without spending a try (engine.handle_failure).
    from okuro.orchestrator.lifecycle import mark_api_boot, repair_reopened_stops

    mark_api_boot(TASKS_DIR)
    # A run the owner stopped that an engine reopened (the stop/respawn race,
    # fixed at its doors) is put back to Stopped — one pass per start.
    try:
        repaired = await asyncio.to_thread(repair_reopened_stops, TASKS_DIR)
        if repaired:
            logger.warning("Restored %d stopped task(s) an engine had reopened: %s",
                           len(repaired), ", ".join(repaired))
    except Exception as exc:  # noqa: BLE001 — never blocks the start
        logger.warning(f"reopened-stop repair failed: {exc}")

    # This line used to re-seed the role catalog from YAML on every start,
    # which is what made role drift RECURRING rather than a one-off: the
    # catalog and the table were two homes for the same content, and each
    # restart re-litigated which one won. There is one home now — the table —
    # so nothing is synced here any more.
    #
    # What remains is derived data. A role with no row in vec_roles is
    # invisible to roles_match, and the two paths that can write a role row
    # without reaching the embed service are a SQL migration and an embed
    # service that was down at the time. Both are settled here, on the next
    # start. Costs one anti-join when there is nothing to do.
    # Shipped roles a migration asked to be active are promoted first, through
    # the structure-audit gate, once each (roles/ship_promotions.py).
    try:
        from okuro.db import get_db
        from okuro.roles.ship_promotions import settle as settle_ship_promotions
        from okuro.roles.vectors import backfill_missing_role_vectors

        settle_ship_promotions(get_db())
        written = backfill_missing_role_vectors(get_db())
        if written:
            logger.info(f"Embedded {written} role(s) with a missing or stale vector")
    except Exception as exc:
        logger.warning(f"Role vector backfill failed: {exc}")

    # The user's own role-file layer under the okuro home is no longer loaded
    # by anything. The files are the user's, so they are not touched — but a
    # directory that silently stopped working is worse than one that is gone:
    # drop a YAML in, restart, and without this there is no error, no log line
    # and no role. Say so once per start, by name.
    #
    # This is the ONE place allowed to look at that directory, and it only
    # counts and names the files — it never parses one. tests/roles/
    # test_no_role_catalog.py pins both halves of that sentence.
    try:
        from okuro.db.engine import okuro_home

        # Dotfiles excluded via okuro.fsutil: this is the very directory the
        # catalog pin test asserted was absent and cortex recreated, WITH its
        # sidecar. Without the filter this warning would tell the user they
        # have an inert role file called `.okuro-index` — a false alarm about
        # a file that was never a role, in the one message whose whole job is
        # to be believed.
        from okuro.fsutil import data_entries

        orphaned = data_entries(
            okuro_home() / "roles" / "catalog", suffixes=(".yaml",)
        )
        if orphaned:
            logger.warning(
                "%d role YAML file(s) under %s are no longer loaded by anything "
                "— the role catalog was removed in migration 155 and roles live "
                "only in the database now. These roles already have rows and "
                "keep working; the FILES are inert. Create a new role with "
                "POST /api/roles or store_designed_role instead: %s",
                len(orphaned),
                okuro_home() / "roles" / "catalog",
                ", ".join(p.name for p in orphaned),
            )
    except Exception as exc:  # noqa: BLE001 — advisory only
        logger.debug(f"orphaned role-file check skipped: {exc}")

    # Hydrate the orchestrator-state snapshot from disk so a server restart
    # doesn't reset the OkuroThinker to "no current state". Scans every task
    # log.jsonl, finds the most recent orchestrator_state event globally,
    # and seeds ws_manager._last_orchestrator_state_msg. New /ws/activity
    # connects then receive that snapshot immediately on connect.
    try:
        _hydrate_orchestrator_state_snapshot()
    except Exception as exc:
        logger.warning(f"orchestrator_state snapshot hydration failed: {exc}")

    await event_watcher.start()
    # Studio v2: warm the role compiler's ability-map snapshot for the normal
    # scope in the background — the start never waits for it, it never raises
    _prewarm_page_reads(_prewarm_ability_snapshot())
    # restart-clean: Make / chat ability jobs whose process ended while they
    # waited or ran (a deploy restart, a crash) are taken over and run again
    # under the same id — at start and every 30 s (the daemon's jobs too).
    make_resume_task = asyncio.create_task(_make_resume_loop())
    # O5 — engine job steps: tasks parked on a durable job are resumed when
    # it settles. First pass at start-up, so a deploy restart mid-job loses
    # nothing. OKURO_JOB_WATCH_ENABLED=0 disables (tests).
    job_watch_task = None
    if os.environ.get("OKURO_JOB_WATCH_ENABLED", "1") != "0":
        job_watch_task = asyncio.create_task(_job_watch_loop())
    # Theme H — periodic scope reaper. Old http.server / engine scopes
    # accumulated over a 2-hour session (0 → 4) when engine death didn't
    # cascade to nested scopes; this reaper backstops the launcher's
    # EXIT trap by sweeping orphans every 60 s. Gate via env so tests
    # can disable. Disabled when systemd-run is unavailable (macOS,
    # non-systemd Linux).
    reaper_enabled = os.environ.get("OKURO_SCOPE_REAPER_ENABLED", "1") != "0"
    scope_reaper_task = None
    if reaper_enabled and _can_use_systemd_run():
        scope_reaper_task = asyncio.create_task(_scope_reaper_loop())

    # Inline-MCP sub-app lifespan is NOT propagated by Starlette mount —
    # enter it explicitly so StreamableHTTPSessionManager.run() is active.
    from okuro.mcp.inline_http import inline_mcp_lifespan

    # The flow-draw pool is pre-spawned by the server's start and stopped at
    # its end — never at import, where every importer (each pytest worker
    # included) grew a forkserver that outlived it on an abrupt exit.
    from okuro.orchestrator.api.chat import shutdown_chat_pool
    from okuro.web.app import _warm_flow_pool, shutdown_flow_pool

    _warm_flow_pool()
    # A deploy restarts this process while orchestrator subagents wait in
    # await_review on /mcp/v1. Announce the stop before uvicorn's graceful stop
    # so each wait answers 'restarting' (call again after the restart) instead
    # of being cut and leaving its client on a dead stream.
    from okuro.sense.review_queue import install_stop_hook

    install_stop_hook()
    try:
        async with inline_mcp_lifespan():
            yield
    finally:
        shutdown_flow_pool()
        shutdown_chat_pool()

    make_resume_task.cancel()
    if job_watch_task is not None:
        job_watch_task.cancel()
    if scope_reaper_task is not None:
        scope_reaper_task.cancel()
        try:
            await scope_reaper_task
        except (asyncio.CancelledError, Exception):
            pass
    await event_watcher.stop()
    logger.info("Okuro Orchestrator API Server stopped")


# ---------------------------------------------------------------------------
# Theme H — scope reaper.
#
# When the engine subprocess dies abnormally (SIGKILL, OOM, crash before
# trap installs), the launcher's EXIT trap doesn't fire and nested
# scopes (engine's http.server children, etc.) survive as orphans.
# Observed in a long 2026-05-29 session: scope_count grew
# 0 → 4 over 2 hours on a single task.
#
# The reaper sweeps every 60 s:
#   1. ``systemctl --user list-units --type=scope --no-legend --plain``
#   2. Match scope names against ``okuro-task-<id>-<digits>.scope``.
#   3. For each, load task.yaml — if status ∈ {done, failed, halted}
#      AND scope is running, ``systemctl --user stop <scope>``.
#
# All subprocess calls have a 5 s timeout so a hung systemctl can never
# block the loop.
# ---------------------------------------------------------------------------


_SCOPE_RE = _re.compile(r"^(okuro-(task-[^\s.]+)-\d+\.scope)\b")
# B4 — "stopped": every cancel and owner stop ends there now (was halted).
_REAPER_TERMINAL_STATUSES = {"done", "failed", "halted", "stopped"}


def _list_okuro_scopes() -> list[tuple[str, str]]:
    """Return ``[(scope_name, task_id), ...]`` for every active okuro scope.

    Empty list on subprocess error / missing systemctl / unparseable line.
    Each ``scope_name`` includes the ``.scope`` suffix so it round-trips
    through ``systemctl stop`` without re-formatting.
    """
    try:
        result = subprocess.run(
            ["systemctl", "--user", "list-units", "--type=scope",
             "--no-legend", "--plain"],
            capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        logger.warning("scope_reaper: list-units failed: %s", exc)
        return []
    if result.returncode != 0:
        logger.warning("scope_reaper: list-units rc=%s stderr=%s",
                       result.returncode, (result.stderr or "")[:200])
        return []
    out: list[tuple[str, str]] = []
    for line in (result.stdout or "").splitlines():
        # ``--plain`` strips column padding but the unit name still leads.
        line = line.strip()
        if not line:
            continue
        first = line.split(None, 1)[0]
        m = _SCOPE_RE.match(first)
        if not m:
            continue
        scope_name = m.group(1)
        task_id = m.group(2)
        out.append((scope_name, task_id))
    return out


def _task_status_terminal(task_id: str) -> bool:
    """True iff task.yaml's status field is in {done, failed, halted}.

    Defensive: missing task dir, missing task.yaml, or YAML parse error
    all return False so the reaper never stops a scope whose status
    cannot be confirmed.
    """
    try:
        task_yaml = TASKS_DIR / task_id / "task.yaml"
        if not task_yaml.is_file():
            return False
        with open(task_yaml) as fh:
            data = yload(fh) or {}
        status = str(data.get("status") or "").strip().lower()
        return status in _REAPER_TERMINAL_STATUSES
    except Exception as exc:
        logger.warning("scope_reaper: cannot read status for %s: %s",
                       task_id, exc)
        return False


def _stop_scope(scope_name: str) -> bool:
    """``systemctl --user stop <scope>``. True iff the stop call succeeded."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "stop", scope_name],
            capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        logger.warning("scope_reaper: stop %s failed: %s", scope_name, exc)
        return False
    if result.returncode != 0:
        logger.warning("scope_reaper: stop %s rc=%s stderr=%s",
                       scope_name, result.returncode,
                       (result.stderr or "")[:200])
        return False
    return True


def _reaper_sweep_once() -> dict:
    """One reaper pass — list scopes, stop terminal ones, return counts.

    Pure function (no asyncio) — drives the periodic loop AND the unit
    tests directly.
    """
    scopes = _list_okuro_scopes()
    reaped: list[str] = []
    for scope_name, task_id in scopes:
        if _task_status_terminal(task_id):
            if _stop_scope(scope_name):
                reaped.append(scope_name)
                logger.info("scope_reaper: reaped %s (task %s terminal)",
                            scope_name, task_id)
    return {"scanned": len(scopes), "reaped": reaped}


async def _scope_reaper_loop(interval_s: float = 60.0) -> None:
    """Periodic reaper task. Cancellable from lifespan teardown."""
    while True:
        try:
            await asyncio.sleep(interval_s)
            # Run the sweep in a thread so the synchronous subprocess
            # calls don't block the event loop even with their 5s caps.
            await asyncio.to_thread(_reaper_sweep_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("scope_reaper loop error: %s", exc)


def _hydrate_orchestrator_state_snapshot() -> None:
    """Find the latest orchestrator_state event across all task log.jsonl files.

    Scans only the bottom of each log (last ~16 KB) — orchestrator_state is
    appended frequently enough that the latest one is always near the tail.
    Sets ``ws_manager._last_orchestrator_state_msg`` if any found so the
    next /ws/activity connect serves it as a snapshot.
    """
    if not TASKS_DIR.exists():
        return
    hydrated = 0
    for task_dir in TASKS_DIR.iterdir():
        if not task_dir.is_dir():
            continue
        log_path = task_dir / "log.jsonl"
        if not log_path.exists():
            continue
        try:
            with open(log_path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 16384))
                tail = f.read().decode(errors="ignore").splitlines()
        except OSError:
            continue
        for line in reversed(tail):
            line = line.strip()
            if not line or "orchestrator_state" not in line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") != "orchestrator_state":
                continue
            # Only resurrect genuinely-active tasks. An idle/complete/empty
            # last-frame carries no signal — the FE pill defaults to idle —
            # and hydrating one per historical task would flood every fresh
            # /ws/activity connect with hundreds of idle replays. We still
            # break after the first orchestrator_state per file (the latest);
            # if that latest is non-active this task simply isn't hydrated.
            if (ev.get("state") or "idle") in ("idle", "complete"):
                break
            # Per-task: store each task's own latest frame so a restart
            # replays the correct state to each task's viewers (was: only the
            # single globally-latest task got a replay — every other task's
            # viewer saw idle after a server restart).
            _seq = ev.get("seq")
            ws_manager._last_orchestrator_state_msg[task_dir.name] = {
                "type": _WS_ENVELOPE_AGENT_ACTIVITY,
                "task_id": task_dir.name,
                "seq": _seq,
                "event": {
                    "type": "orchestrator_state",
                    "state": ev.get("state", "idle"),
                    "label": ev.get("label", ""),
                    "task_id": task_dir.name,
                    "seq": _seq,
                },
            }
            hydrated += 1
            break  # only the most recent in this file matters
    if hydrated:
        logger.info(f"orchestrator_state snapshot hydrated for {hydrated} task(s)")


# audit(NF-5): /docs, /redoc, /openapi.json are publicly reachable on loopback
# by default in FastAPI. On multi-user boxes or malware-compromised laptops any
# local reader gets a 167-path API map. Gate the three endpoints on OKURO_DEV=1;
# in prod they 404. Overrideable via OKURO_EXPOSE_DOCS=1 for ops who want them.
def _should_expose_docs() -> bool:
    """Return True when FastAPI's auto-docs (/docs, /redoc, /openapi.json) should
    be reachable. Defaults to False — opt in via OKURO_DEV=1 (general dev mode)
    or OKURO_EXPOSE_DOCS=1 (docs-only override for ops who need the schema)."""
    return (
        os.environ.get("OKURO_DEV") == "1"
        or os.environ.get("OKURO_EXPOSE_DOCS") == "1"
    )


_expose_docs = _should_expose_docs()

app = FastAPI(
    title="Okuro Orchestrator API",
    description="REST API and WebSocket events for Okuro autonomous workforce",
    version=__version__,  # derived: pyproject is the SSOT, see okuro.release.version
    lifespan=lifespan,
    docs_url="/docs" if _expose_docs else None,
    redoc_url="/redoc" if _expose_docs else None,
    openapi_url="/openapi.json" if _expose_docs else None,
)

from okuro.orchestrator.api.security_headers import SecurityHeadersMiddleware

# Auth middleware must be added before CORS so CORS preflight (OPTIONS) passes through.
# Security headers are added AFTER the bearer auth middleware so 401 responses also
# carry the hardening headers (Starlette wraps in reverse-add order — last-added is
# outermost, so SecurityHeadersMiddleware wraps BearerAuthMiddleware's direct 401 replies).
# B8 (X01) — added FIRST so it runs innermost, after the bearer check: one
# per-task lock for the owner verbs, and a stale screen's answer is refused.
from okuro.orchestrator.api.answer_guard import AnswerGuardMiddleware
# okuro extensions (okuro.extensions): a PRODUCE request an installed extension
# isolates runs in its isolated scope; with no extension this does nothing.
# Innermost — after the bearer check, so an unauthorised request never reaches it.
from okuro.extensions.web import IsolationMiddleware, read_only_refused
from okuro.extensions.isolation import ReadOnlyNormal
# An upload that arrives EMPTY (WebKit can send a multipart body of 0 bytes)
# is one plain 400 for every route, never "file: Field required"; every other
# multipart 422 is logged with the field names it carried (upload_guard.py).
# Added first = innermost: after the bearer check, before any route parses.
from okuro.orchestrator.api.upload_guard import EmptyUploadMiddleware, multipart_validation_logged
from fastapi.exceptions import RequestValidationError as _RequestValidationError

app.add_middleware(EmptyUploadMiddleware)
app.add_exception_handler(_RequestValidationError, multipart_validation_logged)
# inside an isolation, normal okuro's rows are read through, never written: any
# route whose write names one answers 409 read_only_normal (never a silent no-op)
app.add_exception_handler(ReadOnlyNormal, read_only_refused)
app.add_middleware(IsolationMiddleware)
app.add_middleware(AnswerGuardMiddleware, tasks_dir=lambda: TASKS_DIR)
app.add_middleware(BearerAuthMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
# Wraps auth: binds X-Okuro-Start-Id before the auth layer copies the context.
app.add_middleware(start_token.StartIdMiddleware)

def _build_cors_regex() -> str:
    """Build CORS origin regex: always localhost, plus user's LAN domain if configured.

    audit fix #21: previously matched `[\\w.-]+\\.<host.domain>` which
    permitted any subdomain (e.g. `evil.example.lan`) to make
    credentialed cross-origin requests once the user had set
    `host.domain`. Now: only the bare host.domain plus an explicit allow-list
    of subdomains is permitted. The allow-list is read from convention
    `host.allowed_subdomains` (list of strings); if absent, defaults to
    `["okuro"]` so `okuro.<domain>` keeps working without configuration.
    """
    base = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    try:
        from okuro.yu.conventions import get_convention
        domain = get_convention("host.domain")
        if domain:
            escaped_domain = _re.escape(domain)
            # Bare domain, e.g. https://example.lan
            base += rf"|^https?://{escaped_domain}(:\d+)?$"
            # Explicit subdomain allow-list (defaults to ["okuro"]).
            allowed = get_convention("host.allowed_subdomains") or ["okuro"]
            if isinstance(allowed, str):
                allowed = [allowed]
            for sub in allowed:
                if not isinstance(sub, str) or not sub:
                    continue
                escaped_sub = _re.escape(sub)
                base += rf"|^https?://{escaped_sub}\.{escaped_domain}(:\d+)?$"
    except Exception:
        pass
    return base


app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=_build_cors_regex(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# LAST added = outermost: every request's post-response tail — the time its
# BackgroundTasks run — is registered by route template in BACKGROUND_TASKS,
# which /api/health shows and `okuro service drain` waits on before a deploy
# restart (todo a0eab11b: a restart SIGKILLed a running repo sync).
from okuro.system.inflight import BACKGROUND_TASKS, BackgroundTailMiddleware

app.add_middleware(BackgroundTailMiddleware, registry=BACKGROUND_TASKS)

# -- Proposals Router (signal proposals/opportunities CRUD) --
app.include_router(proposals_router)

# -- Deliberation Router (DAG-based deliberation) --
app.include_router(deliberation_router)

# -- Onboarding Router (9-step dependency-gated wizard) --
app.include_router(onboarding_router)
app.include_router(profile_sources_router)

# -- Keyring Router (localhost-only; password-gated secret CRUD) --
app.include_router(reviews_router)
# -- Redline Router (comment on an HTML document, per version; migration 145).
# The serve sub-route is exempt from the global bearer (see
# _AUTH_EXEMPT_REGEXES) and validates its own per-document token instead.
app.include_router(redline_router)
app.include_router(keyring_router)
# -- Keys Router (semantic key catalog over the keyring; writes need an
#    unlocked keyring session, same gate as /api/keyring) --
app.include_router(keys_router)
# -- Web search Router (bundled SearXNG row of Settings › Keys: status,
#    install job, start/stop, one-query test; loopback-only) --
app.include_router(websearch_router)

# -- Cortex Router (codebase semantic + literal search, stats, reindex) --
app.include_router(cortex_router)

# -- Design-engine Router (the v2 engine: kits, resolve, sheet, growth).
#
# THE v1 ROUTER USED TO BE MOUNTED ABOVE THIS, and its import line was the
# single most dangerous thing about retiring that package. `from
# okuro.design_systems.api import router` sat at indent 0 in THIS module — the
# one that mounts ~40 routers including prism, slides, media, preview, cortex
# and the SPA catch-all. No try/except. Deleting the package without deleting
# that line does not degrade a page: the orchestrator process does not start.
#
# It is gone because the v2 engine is now the only design layer the app reads.
# /ds-tokens.css went with it; it was never linked from index.html.
app.include_router(design_engine_router)
# /engine.css — the emitted sheet the SPA links. OUTSIDE /api/* for the reason
# stated at _AUTH_EXEMPT_PATHS: a stylesheet fetch carries no bearer, and
# gating one behind this middleware broke the whole SPA twice. Same shape as
# v1's /ds-tokens.css, and a separate router rather than an exemption prefix,
# because an exemption widens the unauthenticated surface for every future
# /api/design-engine route while a prefix-less router widens nothing.
app.include_router(design_engine_public_router)

# -- Embed Router (embedding tier config + hardware detection + tier switch) --
app.include_router(embed_router)

# -- Voice STT tier Router (dictation tier catalogue + user selection) --
app.include_router(voice_tier_router)

# -- Voice TTS Router (delivery voices: podcast/summary/brief + previews) --
app.include_router(voice_tts_router)

# -- Services Router (localhost-only mutations; start/stop/restart/install) --
app.include_router(services_router)

# -- GPU page Router (SYSTEM › GPU: live usage, holders, history, runtime /
#    engine actions through the GPU owner). Edition-gated: 404 on air. --
from okuro.web.gpu_page import router as gpu_page_router  # noqa: E402

app.include_router(gpu_page_router)

# -- Quota Router (WORK › BRIDGE budget panel: subscription windows of the
#    cloud CLIs + their history). Read-only. --
from okuro.web.quota_page import router as quota_page_router  # noqa: E402

app.include_router(quota_page_router)

# -- Artifact images (bytes from the blob store, linked from report bodies
#    as /api/artifact-images/<id>). Read-only. --
from okuro.web.artifact_images_page import router as artifact_images_router  # noqa: E402

app.include_router(artifact_images_router)

# -- People Router (communication partners — CRUD + match + lens) --
app.include_router(people_router)
# -- Media Router (podcast-on-a-topic for a person, optional recurring) --
app.include_router(media_router)
app.include_router(slides_router)
app.include_router(prism_stage_router)
app.include_router(prism_router)
app.include_router(sparring_router)
# -- Handover Router (content-interchange: selection → any target tool) --
app.include_router(handover_router)
# -- Target-groups Router (JSON group list for the handover recipient picker) --
app.include_router(target_groups_router)
app.include_router(resonance_router)
app.include_router(studio_router)
app.include_router(brand_assets_router)
# -- CRM Router (companies + hats + connections + engagements, mig 056) --
app.include_router(crm_router)
# -- PEOPLE-NG Router (owner hats, relations, channels + resolve, mig 231) --
app.include_router(people_ng_router)
# -- PEOPLE-NG COMPOSE (claim ledger + 1→n compose, profile v2) --
app.include_router(people_ng_compose_router)
# -- PEOPLE-NG SELF-FORM (self-service profile form: download + import) --
app.include_router(people_ng_selfform_router)
# -- PEOPLE-NG OWNER (owner session + owner-level reads, contract r2 §2 G1) --
app.include_router(people_owner_router)
# -- PEOPLE-NG KNOWLEDGE (survey about a person, activity log; owner level) --
app.include_router(people_ng_knowledge_router)
# Public questionnaire routes at /q/{token} — deliberately NOT under /api/*
# so the bearer middleware lets them through. Registered before mount_spa
# so the SPA catch-all doesn't eat them.
app.include_router(questionnaires_router)

# -- Reminders Router (CRUD + snooze/dismiss/ack + suggestions) --
app.include_router(reminders_router)

# -- Lessons Router (mined-lesson review queue + approve/reject) --
app.include_router(lessons_router)

# -- Integrations Router (ingress channel toggle + chat_id approval) --
app.include_router(integrations_router)

# -- Bridge Router (provider status + routing table + try-it-out invoke) --
app.include_router(bridge_router)

# -- Models Router — registered LAST (see near web_router) so its greedy
#    /api/models/{model_id:path} detail route stops shadowing web_router's
#    literal siblings (/search, /edition, /gpu, /pull/status, /discoveries).

# -- Digest Router (home-page daily digest: thoughts + action items + forgotten) --
app.include_router(digest_router)

# -- Knowledge-graph Router (/api/knowledge/graph — unified memory+thoughts+artifacts+progress+kg) --
app.include_router(knowledge_graph_router)

# -- Managed-repos Router (/api/repos — clone remote repos + code-graph ingest, mig 081) --
app.include_router(repos_router)

# -- Managed-corpora Router (/api/corpora — non-git document sources → cortex, mig 129) --
app.include_router(corpora_router)
app.include_router(sources_router)

# -- Todos Router (dedicated actionable-items registry; Now-page feeder) --
app.include_router(todos_router)

# -- Solve Router (POST /api/todos/{id}/solve — mint session or kick orchestrator) --
app.include_router(todos_solve_router)
# -- Flow Feedback (F3) — post-flow rating + autopilot-decision learning join --
app.include_router(feedback_router)
# S1 — POST /api/tasks/{task_id}/fetches. Registered after feedback_router:
# both carry the /api/tasks prefix, and this one's path segment ('fetches')
# is a literal, so no route of either can shadow the other.
app.include_router(task_fetches_router)
app.include_router(chat_router)

# -- Chat Sessions Router (/api/chat/sessions, /api/chat/models — the chat
# page's conversation list over sessions_inline). Registered AFTER chat_router
# so the PulseChat POST /api/chat keeps its exact path; the two never collide
# (one is /api/chat, these are /api/chat/…), but registration order is what
# Starlette matches on and leaving it to luck is how a route disappears.
app.include_router(chat_sessions_router)

# -- Signals Router (proactive proposals → todos pipeline; wave 4b) --
app.include_router(signals_router)
app.include_router(health_triage_router)

# -- Inbox Router (unified inbox overlay; read-only ranked list + reduce trigger) --
app.include_router(inbox_router)

# -- Human queue (GET /api/queue — what waits on the owner, read live) --
app.include_router(queue_router)

# -- Board (GET /api/board — the board section of START · INBOX) --
app.include_router(board_router)

# -- Sessions Router (POST /api/sessions/{id}/reissue-bearer — wave 5) --
# Registered BEFORE the /api/sessions sub-app mount (further down) so the
# explicit reissue-bearer route matches first. The sub-app's per-session
# bearer middleware never sees this path — auth is the global API bearer
# enforced by BearerAuthMiddleware (which has a hard-coded exception for
# the reissue-bearer suffix).
app.include_router(sessions_router)

# -- Roles Fit Router (five-segment fit analytics: fleet rollup + per-role) --
# Registered BEFORE roles_router, not after, because roles_router carries a
# GET /{role_id} wildcard partway down its file. Appended after it, the literal
# GET /api/roles/fit would never be reached — Starlette matches in registration
# order and every request would land on the detail route as role "fit".
app.include_router(roles_fit_router)

# -- Roles Structure Router (source registry + the research dispatch) --
# Ahead of roles_router for the same reason roles_fit is: /{role_id} is a
# wildcard partway down that file, so a literal appended after it is
# unreachable and every request comes back "Role 'structure-sources' not
# found". Third literal caught by the same trap; a module is cheaper than a
# fourth debugging session.
app.include_router(roles_structure_router)

# -- Roles Shelf Router (the ingested files a role reads from) --
# Ahead of roles_router like the two above. Its paths are all deeper than
# /{role_id}, so the wildcard cannot swallow them today; registering it here
# keeps that true if a literal is ever added at depth one.
app.include_router(roles_shelf_router)

# -- Roles Router (list/detail/CRUD + knowledge + maintenance surface) --
# Registered BEFORE web_router because both expose /api/roles — the roles
# router is the source of truth now (extended with stale + knowledge_count).
app.include_router(roles_router)

# -- Preview Router (launch the visible result of an orchestration task) --
app.include_router(preview_router)

# -- Web utility router (system, design, doctor, bridge, models discover/search/gpu, ...) --
# SPA static mount is added at the end of this file.
app.include_router(web_router)

# -- Guided tour (owner spec 2026-11-17): the version last offered, and the
#    tour's asset folder at /tour/ — before the SPA fallback, outside /api/
#    because an <audio src> carries no bearer. --
from okuro.web.tour_page import router as tour_router  # noqa: E402

app.include_router(tour_router)

# -- Models Router (AI model registry: local GGUFs + subscription models + the
#    /api/models/{id} detail route). Registered AFTER web_router on purpose: its
#    catch-all /{model_id:path} would otherwise shadow web_router's literal
#    /api/models/* GET routes (search, edition, gpu, pull/status, discoveries).
app.include_router(models_api_router)

# -- Role releases Router (the owner releases role text to public before any
#    migration may carry it — okuro.roles.release). Its own prefix
#    /api/role-releases, so /api/roles/{role_id} cannot shadow it.
app.include_router(role_releases_router)

# -- Charter proposals Router (an agent proposes a project charter; only the
#    owner's tap on the Projects page makes it live — okuro.sense.charter_proposals).
app.include_router(charter_proposals_router)

# -- Push Router (okuro's own phone notifications: the settings switch's
#    status / subscribe / unsubscribe / test — okuro.notify.push). Own prefix.
app.include_router(push_router)

# -- Model shelf Router (model shelf M1: a Module's kinds, the owner's
#    favourites and bench, the pick preview). Its own prefix /api/model-shelf;
#    mounted BEFORE the Make routers so no router after it can take one of its
#    literal paths (tests/media/test_model_shelf_api.py checks it on this app).
app.include_router(model_shelf_router)
# -- Model judging (judge sheet, strengths per model, blind arena): its
#    /api/made routes BEFORE the Made router, whose GET /{asset_id} would
#    take /api/made/judge as an id (orchestrator/api/judge_api).
app.include_router(judge_shelf_router)
app.include_router(judge_made_router)

# -- Abilities Router (the ability map: Write · See · Draw · Film · Speak ·
#    Listen · Compose · Shape, one state each). Own prefix, never shadowed.
app.include_router(abilities_router)
# -- Studio flows (okuro-studio v2 S1-a): /api/make/flows, a PRODUCE path, so an
#    isolation's flows live in its own store (orchestrator/api/studio_flows_api).
app.include_router(studio_flows_router)
# -- Studio cast (Film plan A1): /api/make/cast, a PRODUCE path, so an isolation's
#    kept people and places live in its own store (orchestrator/api/studio_cast_api).
app.include_router(studio_cast_router)
# -- Make views (CHAR-V): /api/make/views, a PRODUCE path — a set of views of one picture
#    with one model, in the scope it is started in (orchestrator/api/make_views_api).
app.include_router(make_views_router)
# -- Studio films (Film plan A2): /api/make/films, a PRODUCE path — a film's shot plan,
#    compiled onto the flow runner (orchestrator/api/studio_films_api).
app.include_router(studio_films_router)
# -- Film join (Film plan A4): /api/make/films/{id}/join — a film's locked clips into one
#    Made clip, a new version per cut, in the film's scope (orchestrator/api/studio_film_join_api).
app.include_router(studio_film_join_router)
# -- Studio flow runs (S1-b): made on the server by a studio_flow job, in the
#    scope they are started in (orchestrator/api/studio_runs_api).
app.include_router(studio_runs_router)
# -- Studio kinds table (Studio S1 §2): /api/make/studio/kinds — what each node kind
#    takes per model, in the scope the page asks in (orchestrator/api/studio_runs_api).
app.include_router(studio_kinds_router)
app.include_router(make_router)
# Studio v2 S3ab: the "use as" catalogue + coverage, the translate preview
# (under /api/make, so an extension's isolation applies)
app.include_router(make_use_as_router)
app.include_router(made_router)
# -- Studio reader (okuro-studio v2 S2-a): /api/make/read, /lenses, /handles — a
#    PRODUCE path, so an isolation's readings live in its own store; Make has no
#    route these paths could shadow (orchestrator/api/studio_reader_api).
app.include_router(studio_reader_router)
# okuro extensions: what PRODUCE shows for them, and the routes they bring
app.include_router(extensions_router)
for _ext_router in _extensions.routers():
    app.include_router(_ext_router)
# Prompt Sets P3: the runs router BEFORE P1's, whose GET /{prompt_id} would
# otherwise take GET /api/prompt-sets/runs (tests/media/prompt_sets/test_run_routes.py)
app.include_router(prompt_set_runs_router)
app.include_router(prompt_sets_router)
app.include_router(modules_router)
app.include_router(recipes_router)


# -- Auth Token Endpoint (localhost-only) --

def _require_loopback(request: Request):
    """Raise 403 if request is not from the loopback interface.

    Strict: no RFC1918, no Tailscale CGNAT. A same-host reverse proxy is
    loopback by address but forwards whoever reached it, so a proxied request
    (proxy socket UID or forwarding headers) passes only as a verified owner
    — okuro.keys.proxy_trust, off unless security.proxy_identity is set.
    Named routes that want LAN exposure must call `_allow_configured_lan`
    instead (off by default, opt-in via `OKURO_LAN_ALLOW=1`).
    """
    from okuro.keys.proxy_trust import require_local_or_owner

    return require_local_or_owner(request, uid_of=_peer_uid_from_proc)


# audit(NF-4): `_require_loopback` only checks the SOURCE IP of the TCP
# connection. On a multi-user box, user Eve (not Alice, who runs okuro) can
# connect to 127.0.0.1:13333, look like loopback, and hit /api/auth/token —
# leaking Alice's bearer to any local UID. Defense-in-depth: verify the peer
# socket's owning process belongs to the SAME UID as the orchestrator.
#
# On Linux we parse /proc/net/tcp + /proc/net/tcp6 directly — those files
# expose the socket-owner UID in column 8 for EVERY socket, regardless of
# ownership, and are readable by unprivileged users. We cannot use psutil
# alone because, as a non-root user on Linux, psutil masks out the PID of
# other users' sockets, so we never learn the peer UID.
#
# On macOS/other Unix we fall back to psutil.net_connections(). On error or
# when the peer's socket can't be located (TIME_WAIT between lookup and
# request handling, non-Linux without psutil) we fail OPEN unless
# OKURO_PEER_UID_STRICT=1 — the loopback check remains the primary defense
# and the attack still requires same-box local execution.
def _peer_uid_from_proc(peer_host: str, peer_port: int, our_port: int) -> int | None:
    """Linux: the peer socket's owning UID from /proc/net/tcp[6], or None if
    no match. Non-root readable. The lookup is shared with every okuro
    surface that trusts a local caller (okuro.keys.peer_uid)."""
    from okuro.keys.peer_uid import peer_uid

    return peer_uid(peer_host, peer_port, our_port)


def _peer_uid_matches_us(request: Request) -> bool:
    """Return True if the TCP peer's owning process shares our UID.

    Linux:        /proc/net/tcp direct parse (works as non-root).
    macOS root:   psutil.net_connections() works.
    macOS non-root: net_connections() raises AccessDenied — psutil docs say
                  this call requires root on Darwin. We can't enumerate the
                  peer's UID at all. Treat the peer as same-UID by default
                  (loopback only, single-user laptop reality). Set
                  OKURO_PEER_UID_STRICT=1 to opt back into deny-on-failure.

    audit fix #2 (revised after macOS install regression on 2026-04-27):
    the original Sprint-1 fix made strict the default everywhere. That broke
    every macOS install where okuro runs as the user (which is every install).
    Symptom: /api/auth/token always 403, frontend gets "Failed to fetch auth
    token", every wizard step is unusable. The race attack the strict default
    was guarding against requires (a) a different-UID co-tenant on the same
    machine AND (b) Linux. So strict default is right ONLY where the lookup
    actually works. Where it doesn't, default-strict is a denial-of-service.
    """
    peer = request.client
    if peer is None:
        return True

    # Windows: no /proc, and psutil.Process.uids() is POSIX-only, so peer-UID
    # matching can't run. On a single-user Windows box reaching us over
    # loopback (already enforced upstream) the peer is us — trust it. Also
    # avoids os.getuid()/os.geteuid(), which don't exist on Windows.
    if not sys.platform.startswith(("linux", "darwin")):
        return True

    my_uid = os.getuid()
    # Trusted LOCAL UIDs only. A same-box reverse proxy (Caddy as `caddy`) is
    # NOT one: it forwards whoever reached it. Until 2026-10-04 OKURO_PROXY_UID
    # was this allowlist, which made every proxied request local and handed the
    # global bearer to anyone who could reach Caddy. Proxy UIDs are now
    # excluded here; a proxied caller is admitted only as a verified owner
    # (okuro.keys.proxy_trust, checked by the routes before this helper).
    # one mechanism for every okuro listener (okuro.keys.local_trust):
    # security.trusted_uids["orchestrator"|"*"], minus every proxy UID
    from okuro.keys.local_trust import trusted_uids_for

    allowed_uids = trusted_uids_for("orchestrator") | {my_uid}
    peer_host, peer_port = peer.host, peer.port
    # The port this request actually arrived on — NOT the orchestrator port.
    # _peer_uid_from_proc finds the peer's socket by matching its remote
    # address against ours, so guessing the wrong port means the row can never
    # match: the lookup returns None, Linux defaults to strict, and we 403.
    #
    # We do not serve only the orchestrator port. `okuro init` binds the
    # transient wizard port (13335, or 13336-13399 when busy), so on Linux
    # EVERY onboarding request was denied — "Failed to fetch auth token" on
    # each step, Next greyed out, wizard unusable on a fresh install. macOS
    # hid it: non-root there is permissive by default, so the same failed
    # lookup fell through to allow.
    #
    # scope["server"] is set by uvicorn from the real listening socket. Unlike
    # request.url.port it is not derived from the Host header, so a client
    # cannot steer the lookup by spoofing it. getattr keeps this tolerant of
    # request-shaped stubs that carry no scope — falling back to the old
    # assumption is correct there, since a stub has no real socket anyway.
    _scope = getattr(request, "scope", None) or {}
    _server = _scope.get("server")
    our_port = _server[1] if _server and len(_server) > 1 and _server[1] else None
    if our_port is None:
        try:
            our_port = _orchestrator_port()
        except ValueError:
            from okuro.system.port_registry import ORCHESTRATOR_PORT_DEFAULT
            our_port = ORCHESTRATOR_PORT_DEFAULT

    # ──────────────────────────────────────────────────────────────────
    # Strict-mode resolution. The default differs by platform because the
    # underlying lookup mechanism differs in reliability:
    #
    #   - Linux:        /proc/net/tcp works as non-root → strict by default.
    #   - macOS root:   psutil.net_connections() works → strict.
    #   - macOS non-root: net_connections() raises AccessDenied → permissive
    #                   by default (the alternative is to deny every request).
    #
    # OKURO_PEER_UID_STRICT explicitly overrides the per-platform default
    # to "1" (always strict) or "0" (always permissive).
    # ──────────────────────────────────────────────────────────────────
    explicit = os.environ.get("OKURO_PEER_UID_STRICT")
    if explicit is not None:
        strict = explicit != "0"
    else:
        strict = sys.platform.startswith("linux") or os.geteuid() == 0

    # Linux path: /proc/net/tcp
    if sys.platform.startswith("linux"):
        peer_uid = _peer_uid_from_proc(peer_host, peer_port, our_port)
        if peer_uid is not None:
            if peer_uid in allowed_uids:
                return True
            logger.warning(
                "Peer UID mismatch on %s: peer_uid=%s, allowed=%s — denying",
                request.url.path, peer_uid, sorted(allowed_uids),
            )
            return False
        # Lookup failed (socket not in table, race with close)
        logger.debug("peer UID: /proc/net/tcp had no match for %s:%s", peer_host, peer_port)
        return not strict

    # Non-Linux fallback via psutil
    try:
        import psutil
    except ImportError:
        logger.debug("psutil unavailable on %s — skipping peer UID check", sys.platform)
        return not strict

    try:
        for conn in psutil.net_connections(kind="inet"):
            if not conn.laddr or not conn.raddr:
                continue
            if conn.laddr.port != peer_port:
                continue
            if conn.raddr.port != our_port:
                continue
            if conn.raddr.ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                continue
            if conn.pid is None:
                continue
            try:
                p = psutil.Process(conn.pid)
                peer_uid = p.uids().real
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if peer_uid in allowed_uids:
                return True
            logger.warning(
                "Peer UID mismatch on %s: peer_uid=%s, allowed=%s (pid=%s) — denying",
                request.url.path, peer_uid, sorted(allowed_uids), conn.pid,
            )
            return False
    except (psutil.AccessDenied, PermissionError) as e:
        logger.debug("psutil access denied for peer UID lookup: %s", e)
        return not strict
    except Exception as e:
        logger.debug("peer UID lookup failed: %s", e)
        return not strict

    logger.debug("peer UID: no matching socket found for %s:%s", peer_host, peer_port)
    return not strict


def _allow_configured_lan(request: Request):
    """Loopback, plus RFC1918 / Tailscale CGNAT *only* when OKURO_LAN_ALLOW=1.

    Not wired into any route in this commit — added as the separate opt-in
    path for future LAN-enabled workflows. Callers that use this instead of
    `_require_loopback` are accepting LAN exposure deliberately.
    """
    import ipaddress
    client = request.client
    if not client:
        raise HTTPException(403, "This endpoint is loopback-only")
    try:
        addr = ipaddress.ip_address(client.host)
    except ValueError:
        if client.host == "localhost":
            return
        raise HTTPException(403, "This endpoint is loopback-only")
    if addr.is_loopback:
        return
    if os.environ.get("OKURO_LAN_ALLOW") == "1":
        _TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
        if addr.is_private or addr in _TAILSCALE_CGNAT:
            return
    raise HTTPException(403, "This endpoint is loopback-only")


@app.get("/api/auth/token")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_auth_token(request: Request):
    """Return the API bearer token. Restricted to localhost clients.

    audit(NF-4): additional peer-UID check — the requester's process must
    belong to the same UID as the orchestrator. Blocks cross-user PrivEsc
    on shared boxes (user Eve cannot grab Alice's bearer just by reaching
    127.0.0.1:13333).
    """
    origin = _require_loopback(request)
    if origin is not None and origin.kind == "owner":
        # a proxied request the proxy's auth gate tied to a configured owner
        # login (security.proxy_identity) — the owner's own devices
        logger.info("auth token: verified owner via proxy (%s %s)",
                    origin.via, origin.login or "")
        return {"token": _API_TOKEN}
    if not _peer_uid_matches_us(request):
        raise HTTPException(403, "Peer UID does not match orchestrator UID")
    return {"token": _API_TOKEN}


@app.post("/api/auth/token/rotate")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def rotate_auth_token(request: Request):
    """Generate a new API token, invalidating the old one. Localhost-only."""
    global _API_TOKEN
    _require_loopback(request)
    if not _peer_uid_matches_us(request):
        raise HTTPException(403, "Peer UID does not match orchestrator UID")

    # Require current token to authorize rotation
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or auth[7:] != _API_TOKEN:
        raise HTTPException(401, "Current bearer token required to rotate")

    new_token = _secrets.token_urlsafe(32)

    # Persist to okuro.keyring if available
    try:
        from okuro.keyring.storage import KeyringStorage
        KeyringStorage().set_key("okuro/api_token", new_token)
    except Exception as e:
        logger.warning("Could not persist rotated token to keyring: %s", e)

    old_prefix = _API_TOKEN[:8]
    _API_TOKEN = new_token
    logger.info("API token rotated (old prefix: %s...)", old_prefix)
    return {"token": _API_TOKEN}


# -- Deploy drain ------------------------------------------------------------
#
# The orchestrator half of the deploy drain (todo 72f9dc4c): the daemon had
# POST /drain, this process — which serves /mcp/v1 to every orchestrator
# subagent — had nothing, so a deploy restart cut a long call in flight.
# `okuro service drain` (okuro.system.deploy_drain) begins it right before the
# restart and watches /api/health until the calls in flight have finished.
# Bearer (global middleware) AND loopback: a drain refuses work for up to
# relay_budget.HOLD_S, so nobody but this install's own deploy may start one.
DRAIN_CONTROL_PATH = "/api/service/drain"


def _drain_fields() -> dict:
    from okuro.mcp import drain
    from okuro.orchestrator.api.chat_session import turns_in_flight

    calls = drain.CALLS.snapshot()
    return {"mcp_in_flight": len(calls), "mcp_in_flight_calls": calls,
            "chat_turns_in_flight": turns_in_flight(),
            "draining": drain.STATE.snapshot()}


@app.post(DRAIN_CONTROL_PATH)
# Sync `def`: no awaits (see rotate_auth_token above).
def begin_service_drain(request: Request):
    """Refuse new /mcp/v1 calls (503 + Retry-After) until the restart, at most
    relay_budget.HOLD_S; calls already in a handler finish. Answers with what
    is still in flight, by name."""
    _require_loopback(request)
    from okuro.mcp import drain

    drain.STATE.begin()
    return _drain_fields()


@app.delete(DRAIN_CONTROL_PATH)
def end_service_drain(request: Request):
    """Serve again — a deploy that will not restart this process lifts it."""
    _require_loopback(request)
    from okuro.mcp import drain

    return {"lifted": drain.STATE.end(), **_drain_fields()}


# -- Health & Status --

@app.get("/api/health")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def health():
    """Health check — under /api so the SPA can own /health as a route.

    Public (see the auth-exemption note above), so this stays counts-only: how
    many agents are attached and how many turns are streaming — never who they
    are or what they said. The in-flight lists name routes by template and
    prism jobs by id, for the same reason.

    These two exist so a restart can be gated on evidence instead of hope.
    Everything else here survives or self-heals: engines run in their own
    systemd scopes, uvicorn waits out in-flight HTTP, browsers re-establish SSE.
    What doesn't:
      * mcp_sessions — inline MCP at /mcp/v1 runs with no event store, so a
        restart 404s attached agents and each must re-initialize;
      * chat_turns_in_flight — chat CLIs are plain subprocess children (no
        systemd-run --scope), so a streaming reply dies mid-sentence. Idle
        sessions are excluded: they respawn transparently.
    """
    from okuro.mcp.inline_http import live_session_count
    from okuro.orchestrator.api.chat_session import turns_in_flight

    payload = {
        "status": "healthy",
        # null = the SDK's internals moved; callers must treat it as unknown,
        # never as zero.
        "mcp_sessions": live_session_count(),
        "chat_turns_in_flight": turns_in_flight(),
    }
    # Work a restart would kill, named so the deploy drain can wait for it and
    # name what it abandons: BackgroundTasks by ROUTE TEMPLATE, prism jobs by
    # id and phase — never a concrete path, a topic or a body (public endpoint).
    try:
        from okuro.prism.jobs import running as prism_running
        from okuro.system.inflight import BACKGROUND_TASKS

        payload["background_in_flight"] = BACKGROUND_TASKS.snapshot()
        payload["prism_jobs_running"] = prism_running()
    except Exception:  # a diagnostic must never take /api/health down
        pass
    # MCP background jobs of THIS process: /mcp/v1 is served here, so every
    # job_start of an orchestrator subagent runs in this store. The drain used
    # to wait only for the daemon's store, and a deploy killed these unseen.
    try:
        from okuro.mcp.jobs import get_store as _mcp_jobs

        payload["mcp_jobs_running"] = [
            {"name": f"{j['tool']} (job {j['job_id']})", "kind": "mcp job", "running_s": j["elapsed_s"]}
            for j in _mcp_jobs().running()
        ]
    except Exception:  # a diagnostic must never take /api/health down
        pass
    # /mcp/v1 calls inside a handler (by tool name, like the daemon's /health)
    # and whether this process is draining: the deploy drain waits for these.
    try:
        from okuro.mcp import drain as _drain

        payload["mcp_in_flight_calls"] = _drain.CALLS.snapshot()
        payload["draining"] = _drain.STATE.snapshot()
    except Exception:  # a diagnostic must never take /api/health down
        pass
    # Studio setup/generation jobs: in-process threads a restart cuts.
    try:
        from okuro.inference.studio_jobs import JOBS as _studio_jobs

        payload["studio_jobs_running"] = _studio_jobs.running()
    except Exception:  # a diagnostic must never take /api/health down
        pass
    # WHO is answering. Public by design and safe to be: install home, uid,
    # username, code rev, unit, pid. None of it is a secret, and without it a
    # caller cannot tell this orchestrator from a second install's on the same
    # loopback port — which is how a bearer token minted here ends up posted
    # to someone else's API. See okuro.system.install_identity.
    try:
        from okuro.system.install_identity import IDENTITY_KEY, install_identity
        payload[IDENTITY_KEY] = install_identity("okuro-orchestrator")
    except Exception:  # a diagnostic must never take /api/health down
        pass
    # Whether the API is locked out of its secrets, and the one line that
    # fixes it. Read from memory — never touches the OS keyring.
    try:
        from okuro.keyring.storage import secrets_status
        secrets = secrets_status()
        if _API_TOKEN is None:
            secrets["locked"] = True
            secrets["hint"] = secrets["hint"] or "Secrets locked — unlock the OS keyring"
        payload["secrets"] = secrets
    except Exception:
        pass
    return payload


# One answer per window, however many tabs poll it: the scan shells out to git
# and systemctl and walks src/okuro, ~0.2-0.5 s.
_HEALTH_ALERTS_TTL_S = 15.0
_health_alerts_cache: dict = {"at": 0.0, "body": None}


@app.get("/api/health/alerts")
# Sync `def` for the same reason as /api/health: no awaits, blocking probes.
# Bearer-gated (NOT under the /api/health exemption): it names units, pids and
# repos. While secrets are locked it answers 503 like every gated route, and
# the SPA reads the lock itself from the public /api/health.
def health_alerts():
    """Everything out of order in okuro right now, one entry per CAUSE.

    `status` is "ok" with no alerts, else "degraded". See
    okuro.system.health_alerts for what each detector covers.
    """
    import time as _time

    now = _time.monotonic()
    cached = _health_alerts_cache["body"]
    if cached is not None and now - _health_alerts_cache["at"] < _HEALTH_ALERTS_TTL_S:
        return cached

    from okuro.system.health_alerts import collect_alerts

    secrets: dict | None = None
    try:
        from okuro.keyring.storage import secrets_status

        secrets = secrets_status()
    except Exception:  # None: collect_alerts retries and reports the failure
        secrets = None
    alerts = collect_alerts(secrets=secrets)
    # The owner's Hide / Snooze / Fix / Ask-an-agent per cause, and the
    # lifecycle that ends them (okuro.system.health_triage). A triage failure
    # leaves every cause un-muted: louder, never quieter.
    try:
        from okuro.system.health_triage import MUTED, sync

        alerts = sync(alerts)
    except Exception:  # noqa: BLE001
        logger.exception("health triage failed; serving causes untriaged")
        MUTED = ()
    # info = nothing is wrong (okuro.system.health_alerts.Severity): listed, not degraded
    active = [a for a in alerts if (a.get("triage") or {}).get("state") not in MUTED
              and a.get("severity") != "info"]
    body = {
        "status": "degraded" if active else "ok",
        "alerts": alerts,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _health_alerts_cache.update({"at": now, "body": body})
    return body


@app.get("/api/status", response_model=SystemStatus)
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_status():
    tasks = list_all_tasks(TASKS_DIR)
    active = sum(1 for t in tasks if t.status in ("active", "planning"))
    tools_count = 0
    if TOOLS_REGISTRY.exists():
        with open(TOOLS_REGISTRY) as f:
            reg = yload(f)
        for cat in reg.get("tools", {}).values():
            tools_count += len(cat)

    uptime = (datetime.utcnow() - app_state["start_time"]).total_seconds()
    return SystemStatus(
        okuro_root=str(OKURO_ROOT),
        tasks_count=len(tasks),
        active_tasks=active,
        tools_count=tools_count,
        uptime_seconds=uptime,
    )


# -- Task Request Models --

# ROCK-SOLID v5 P5.4 — the delivery channels Stream C can actually render.
#
# The banned list is not stylistic. `Task.delivery_channel` has carried the
# note "PPTX/DOCX/XLSX are banned (no MS formats)" since Stream C landed, and
# with no writer there was nothing to enforce it. Adding the writer without
# the check would make the first thing a caller can do the thing the field
# explicitly forbids.
DELIVERY_CHANNELS = ("markdown", "marp", "microsite", "tts", "podcast")


def _normalize_delivery_channel(raw: str | None) -> str:
    """Lower-cased channel, or "" for unset/unknown.

    Unknown falls back to "" rather than raising: `create_task` resolves an
    empty channel to "markdown" whenever a recipient is set, so a typo
    degrades to the default delivery instead of failing task creation
    outright. The value is logged by the CLI it is forwarded to.
    """
    value = (raw or "").strip().lower()
    return value if value in DELIVERY_CHANNELS else ""


def _request_model(model_cls, data: dict):
    """Build a request model from raw input; a rejected option is a 422.

    The create/continue endpoints construct their models by hand (JSON and
    multipart share the handler), so a validation error used to escape as a
    500. R11 — every create surface answers with the engine's own schema.
    """
    try:
        return model_cls(**data)
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(e["msg"] for e in exc.errors()))


def _check_run_options_or_422(**options) -> None:
    """The multipart form path parses fields by hand; validate them against
    the same schema the JSON model uses (okuro.orchestrator.run_options)."""
    from okuro.orchestrator import run_options as ro

    try:
        ro.check_choice("mode", options.get("mode"), ro.MODES)
        ro.check_choice("intelligence", options.get("intelligence"), ro.INTELLIGENCE_LEVELS)
        ro.check_choice("review_trigger", options.get("review_trigger"), ro.REVIEW_TRIGGERS)
        ro.check_choice("auto_approve_risk", options.get("auto_approve_risk"),
                        ro.AUTO_APPROVE_RISKS)
        ro.check_preferred_cli(options.get("preferred_cli"))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


class TaskCreateRequest(BaseModel):
    description: str
    # WP4a smart gate: default is None (caller left mode unspecified) so the
    # intake gate can distinguish "not chosen — okuro may auto-route" from an
    # explicit caller choice ("auto-execute" or "deliberate"), which is always
    # honored. Resolved to a concrete mode before spawn.
    mode: str | None = None  # None | "auto-execute" | "deliberate"
    dry_run: bool = False
    auto_approve: bool = False
    preferred_cli: str | None = None
    intelligence: str | None = None  # "" or "max"
    # "" (inherit the global default) | "per_artifact" | "closeout".
    # Per-task so a closeout experiment is scoped to ONE run.
    review_trigger: str | None = None
    required_roles: list[str] | None = None  # user-specified roles the decomposer MUST use
    recurring: bool = False
    recurring_title: str | None = None
    recurring_role: str | None = None
    recurring_schedule: str | None = None  # cron expression
    # If the task was spawned from a registered todo (clicked from the
    # Now-page Todos column), the todo id flows through here so the engine
    # can mark the todo done when this task reaches a terminal state.
    source_todo_id: str | None = None
    # Same idea for an action-item rendered inside a parent thought
    # (Now-page Action Items column). On task done the engine calls
    # update_thought(id, status="resolved").
    source_thought_id: str | None = None
    # P5.4 — Stream C. `audience` is a person_id from the people store; the
    # other two only mean anything alongside it.
    # P6.7 — fast-track profile, per-task opt-in.
    fast_track: bool = False
    audience: str | None = None
    delivery_channel: str | None = None
    delivery_brand_id: str | None = None
    # Audit finding #23 — batched HIGH-risk approvals. Lets the caller
    # short-circuit per-subtask wait_for_approval prompts up to a chosen
    # risk ceiling. "none" (default) preserves the current behavior.
    auto_approve_risk: str = "none"  # "none" | "medium" | "high"
    # Sprint 3C — intake gate. By default, the API runs assess_task_clarity()
    # before spawning the orchestrator and refuses vague tasks with an
    # `intake_required` response. Set true to bypass when the user is sure.
    skip_intake: bool = False
    # Autonomous (agent/MCP) caller — there is no human in the loop to answer
    # intake questions, so the BLOCKING gate is skipped (same rationale as
    # recurring tasks). The clarity score is still assessed in the background
    # and logged (intake_assessment) for observability; it never blocks.
    # UI callers leave this False to keep the interactive intake_required flow.
    autonomous: bool = False
    # Optional project slug context for the clarity assessor.
    project: str | None = None
    # Build/test gate. When set, runs in project_path after all subtasks
    # finalize, before flipping the task to "done". Non-zero exit fails
    # the task. Closes the "subagents claimed success but does the code
    # actually work?" gap left by the structural-only reconciler.
    verify_command: str | None = None
    # Task-level default for the deliberation-on-continuation toggle. None =
    # inherit the global config default; True/False sets the default for
    # every continuation on this task (a per-continuation `deliberate` still
    # overrides). Only effective for deliberate-mode tasks.
    deliberate_continuations: bool | None = None
    # F2 — task-level autopilot override. None = inherit the global
    # orchestrator.autopilot config default; True/False forces autopilot on/off
    # for this task. When on, every human gate (including high-risk approvals +
    # capability-gap) is auto-answered from the profile — the confidence/abstain
    # fallback is the only safeguard.
    autopilot: bool | None = None
    # B9 — the rest of run_options.RunOptions, so this route forwards every
    # option a task can be created with (it dropped these four).
    workflow_id: str | None = None
    workflow_params: dict | None = None
    auto_replan: bool | None = None
    invariants: dict | None = None
    enable_gates: bool = False
    auto_execute: bool = False
    plan_gate: bool = False
    # Who started it (run_options.SOURCES); an HTTP caller that names none is "api".
    source: str | None = None

    # R11 — the SAME allowed values the engine parser uses
    # (okuro.orchestrator.run_options). REST used to accept anything, answer
    # 202, and let the engine exit on a value it could not parse.
    @field_validator("intelligence")
    @classmethod
    def _v_intelligence(cls, v):
        from okuro.orchestrator.run_options import INTELLIGENCE_LEVELS, check_choice
        return check_choice("intelligence", v, INTELLIGENCE_LEVELS)

    @field_validator("preferred_cli")
    @classmethod
    def _v_preferred_cli(cls, v):
        from okuro.orchestrator.run_options import check_preferred_cli
        return check_preferred_cli(v)

    @field_validator("source")
    @classmethod
    def _v_source(cls, v):
        from okuro.orchestrator.run_options import check_source
        return check_source(v) or None

    @field_validator("invariants")
    @classmethod
    def _v_invariants(cls, v):
        from okuro.orchestrator.replan import validate_invariants
        validate_invariants(v or {})
        return v

    @field_validator("review_trigger")
    @classmethod
    def _v_review_trigger(cls, v):
        from okuro.orchestrator.run_options import REVIEW_TRIGGERS, check_choice
        return check_choice("review_trigger", v, REVIEW_TRIGGERS)

    @field_validator("mode")
    @classmethod
    def _v_mode(cls, v):
        from okuro.orchestrator.run_options import MODES, check_choice
        return check_choice("mode", v, MODES)

    @field_validator("auto_approve_risk")
    @classmethod
    def _v_auto_approve_risk(cls, v):
        from okuro.orchestrator.run_options import AUTO_APPROVE_RISKS, check_choice
        return check_choice("auto_approve_risk", v, AUTO_APPROVE_RISKS)

class TaskContinueRequest(BaseModel):
    description: str
    dry_run: bool = False
    auto_approve: bool = False
    preferred_cli: str | None = None
    intelligence: str | None = None
    # Per-continuation override for the deliberation-on-continuation toggle.
    # None → inherit task-level default → global config default. True/False
    # forces a fresh council / single-shot decompose for this continuation.
    deliberate: bool | None = None

    # R11 — the SAME allowed values the engine parser uses
    # (okuro.orchestrator.run_options). REST used to accept anything, answer
    # 202, and let the engine exit on a value it could not parse.
    @field_validator("intelligence")
    @classmethod
    def _v_intelligence(cls, v):
        from okuro.orchestrator.run_options import INTELLIGENCE_LEVELS, check_choice
        return check_choice("intelligence", v, INTELLIGENCE_LEVELS)

    @field_validator("preferred_cli")
    @classmethod
    def _v_preferred_cli(cls, v):
        from okuro.orchestrator.run_options import check_preferred_cli
        return check_preferred_cli(v)

class TaskRenameRequest(BaseModel):
    description: str


# -- Task Endpoints --

def _can_use_systemd_run() -> bool:
    """True only when the host can actually run ``systemd-run --user --scope``.

    systemd-run is the cgroup-escape trick on Linux — it puts the engine in
    its own transient unit so the API's KillMode=control-group doesn't reap
    it on a service restart. macOS, WSL1, Alpine without systemd, Devuan,
    and any non-systemd box has no systemd-run binary; trying anyway raises
    FileNotFoundError and the spawn fails (caught on macOS Tahoe install
    report 2026-04-28). On those hosts we fall back to plain Popen with
    start_new_session=True — the child becomes a session leader and
    reparents to PID 1 (launchd / init) on parent exit, giving the same
    survive-API-restart guarantee.
    """
    if sys.platform != "linux":
        return False
    return shutil.which("systemd-run") is not None


def _resume_argv(cmd: list[str], task_id: str) -> list[str]:
    """The engine argv a RESPAWN runs: ``--resume <task>`` with the same
    interpreter (``cmd[0]``)."""
    return [cmd[0] if cmd else sys.executable, "-m", "okuro.orchestrator.engine",
            "--resume", task_id]


def _launcher_script(cmd: list[str], resume_cmd: list[str], *, task_dir: Path,
                     startup_log: Path, root: Path) -> str:
    """The launcher.sh body ``spawn_orchestrator`` writes.

    Theme E + H — the launcher wraps the engine in:

      * an INT/TERM trap that sends SIGTERM to every nested child process
        (Theme H — http.server scopes spawned inside the launcher's process
        group get reaped on engine death instead of orphaning into the scope).
        EXIT is not trapped: it fires for the script's own clean exit and
        would kill respawns mid-flight;
      * a respawn-on-clean-exit loop (Theme E — the engine writes ``.exited``
        on every intended end; absence means "restart requested, respawn
        against fresh modules"), hard-capped at 5 respawns/min.

    B8 (I03) — a respawn runs ``resume_cmd`` (``--resume <task>``), never
    ``cmd`` again: re-running a new-task argv re-created the task over its own
    state. ``OKURO_ENGINE_RESPAWN`` tells the engine which respawn it is.
    """
    import shlex

    task_dir_q = shlex.quote(str(task_dir))
    log_q = shlex.quote(str(startup_log))
    return "".join([
        "#!/bin/bash\n",
        f"cd {shlex.quote(str(root))}\n",
        "trap 'pkill -P $$ 2>/dev/null; exit 130' INT\n",
        "trap 'pkill -P $$ 2>/dev/null; exit 143' TERM\n",
        "RESPAWN_COUNT=0\n",
        "RESPAWN_TOTAL=0\n",
        "RESPAWN_WINDOW_START=$(date +%s)\n",
        "while true; do\n",
        "  if [ $RESPAWN_TOTAL -eq 0 ]; then\n",
        f"    {shlex.join(cmd)} >>{log_q} 2>&1\n",
        "  else\n",
        f"    OKURO_ENGINE_RESPAWN=$RESPAWN_TOTAL {shlex.join(resume_cmd)} >>{log_q} 2>&1\n",
        "  fi\n",
        "  rc=$?\n",
        f"  if [ -f {task_dir_q}/.exited ]; then\n",
        "    exit 0\n",
        "  fi\n",
        "  NOW=$(date +%s)\n",
        "  if [ $((NOW - RESPAWN_WINDOW_START)) -ge 60 ]; then\n",
        "    RESPAWN_COUNT=0\n",
        "    RESPAWN_WINDOW_START=$NOW\n",
        "  fi\n",
        "  RESPAWN_COUNT=$((RESPAWN_COUNT + 1))\n",
        "  RESPAWN_TOTAL=$((RESPAWN_TOTAL + 1))\n",
        "  if [ $RESPAWN_COUNT -gt 5 ]; then\n",
        f"    echo \"[LAUNCHER] respawn rate-limited (>5/min). Last exit $rc — aborting.\" >>{log_q}\n",
        "    exit $rc\n",
        "  fi\n",
        f"  echo \"[LAUNCHER] engine exited rc=$rc, no .exited sentinel — respawning (#$RESPAWN_COUNT)\" >>{log_q}\n",
        "  sleep 1\n",
        # A door that ended the run during the pause (a stop) wins over the
        # respawn.
        f"  if [ -f {task_dir_q}/.exited ]; then\n",
        "    exit 0\n",
        "  fi\n",
        "done\n",
    ])


def spawn_orchestrator(cmd: list[str], task_id: str):
    """Spawn the okuro orchestrator engine so it survives API restarts.

    Two supervision strategies, picked by host:

    * **systemd Linux** — ``systemd-run --user --scope`` puts the engine in
      its own transient cgroup so KillMode=control-group on the API unit
      can't reach it.
    * **Everywhere else** (macOS, non-systemd Linux) — plain
      ``Popen(start_new_session=True)``. The child becomes a session
      leader; when the API exits, the child reparents to PID 1 (launchd
      on macOS, init on systemd-less Linux) and keeps running.

    Both paths share the same launcher.sh that handles cwd, env, and
    stdout/stderr redirection to ``startup.log``.
    """
    try:
        # Pre-create task directory for the startup log
        task_path = TASKS_DIR / task_id
        task_path.mkdir(parents=True, exist_ok=True)
        startup_log = task_path / "startup.log"
        launcher_script = task_path / ".launcher.sh"

        # Clear the engine-exit sentinel before launching — a new spawn must
        # not be treated as a cleanly-exited engine by the liveness check.
        # Idempotent; companion to state.mark_engine_exited.
        try:
            (task_path / ".exited").unlink(missing_ok=True)
        except Exception:
            pass

        # A click's start id (X-Okuro-Start-Id, or the onboarding consumer's
        # request id) binds to a NEW task here, before the engine exists, so
        # the task_started frame can name the click that asked for it.
        start_token.write_for_new_task(task_path)

        # Write spawn marker
        with open(startup_log, "a") as f:
            f.write(f"\n--- {datetime.utcnow().isoformat()} - SPAWNED ---\n")

        # Strip CLAUDECODE env var to avoid nested-session detection.
        from okuro.bridge.child_env import without_provider_credentials

        env = {k: v for k, v in without_provider_credentials(os.environ).items() if k != "CLAUDECODE"}
        # Refresh PATH at SPAWN time, not at install time. The plist's
        # frozen PATH is fine for the orchestrator API itself, but each
        # per-task engine should see CLIs the user installed since the
        # plist was rendered. _user_path_dirs() probes nvm-newest, fnm,
        # asdf, Homebrew, ~/.local/bin, etc. dynamically.
        from okuro.system.service_manager import _user_path_dirs
        existing_path = env.get("PATH", "")
        seen: set[str] = set()
        merged: list[str] = []
        for d in (existing_path.split(os.pathsep) if existing_path else []) + _user_path_dirs():
            if d and d not in seen:
                seen.add(d)
                merged.append(d)
        env["PATH"] = os.pathsep.join(merged)  # ";" on Windows

        # Write launcher script to avoid shell quoting issues (_launcher_script).
        # Swapped in whole (temp + rename, mode set before the rename): a resumed
        # task re-writes it while the previous launch may still be reading it,
        # and bash reads a script as it runs it (todo 0cefb277).
        from okuro.sense.providers._profile_compliance import atomic_write_text

        atomic_write_text(str(launcher_script), _launcher_script(
            cmd, _resume_argv(cmd, task_id), task_dir=task_path,
            startup_log=startup_log, root=OKURO_ROOT), mode=0o755)

        from datetime import datetime as _dt
        scope_ts = _dt.now().strftime("%H%M%S")
        scope_name = f"okuro-{task_id}-{scope_ts}"
        use_systemd = _can_use_systemd_run()
        if use_systemd:
            spawn_cmd = [
                "systemd-run", "--user", "--scope",
                f"--unit={scope_name}",
                "--", str(launcher_script),
            ]
            supervisor = f"systemd scope '{scope_name}'"
        else:
            spawn_cmd = [str(launcher_script)]
            supervisor = "Popen+setsid"

        proc = subprocess.Popen(
            spawn_cmd,
            cwd=str(OKURO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
        # Wait briefly to catch immediate failures. systemd-run exits ~0s
        # after bootstrapping the scope (we observe its exit code); the
        # plain launcher.sh exec's into a long-running engine, so
        # TimeoutExpired here is the success signal. When the launcher's
        # exec fails fast (e.g. CLI binary missing, config.yaml unreadable)
        # the engine writes its traceback to startup.log via the launcher's
        # 2>&1 redirect — the API's stderr pipe is empty, which is why we
        # point operators there instead of repeating "unknown error".
        try:
            _, stderr = proc.communicate(timeout=5)
            if proc.returncode and proc.returncode != 0:
                # A non-zero exit within the window is NOT necessarily a spawn
                # failure. The scope/launcher may have started fine and the
                # engine then parked fast BY DESIGN: a deliberate-mode task
                # proposes a panel + persists an awaiting state then exits
                # non-zero; a --resume with no ready work (e.g. everything
                # already terminal, or task parked at an awaiting gate)
                # likewise exits fast. _task_created_ok confirms valid task
                # state was persisted — that is a successful run, not a
                # failed spawn. Without this the systemd branch logged
                # systemd-run's benign "Running as unit: …" stderr as an
                # error and returned None → the caller 500'd on a healthy park.
                if _task_created_ok(task_id):
                    logger.info(
                        f"Orchestrator for {task_id} parked fast (rc={proc.returncode}, "
                        f"task state persisted) via {supervisor} — treated as success, "
                        "not a spawn failure."
                    )
                    return proc.pid
                err_msg = stderr.decode().strip() if stderr else ""
                if use_systemd:
                    detail = err_msg or "unknown error"
                    logger.error(
                        f"orchestrator spawn failed for {task_id} via {supervisor}: {detail}"
                    )
                else:
                    # Popen path: returncode is the engine's exit code. The
                    # actual failure is in startup.log, not on our pipes.
                    log_hint = task_path / "startup.log"
                    detail = (
                        f"engine exited with code {proc.returncode} immediately "
                        f"after launch — check {log_hint} for the underlying "
                        "error (e.g. CLI binary missing, config.yaml unreadable, "
                        "import error)."
                    )
                    if err_msg:
                        detail += f" stderr: {err_msg}"
                    logger.error(
                        f"orchestrator engine failed fast for {task_id}: {detail}"
                    )
                return None
        except subprocess.TimeoutExpired:
            pass  # Process is running — expected for long-lived orchestrator
        logger.info(
            f"Spawned orchestrator via {supervisor} (PID {proc.pid}) for task {task_id}"
        )
        return proc.pid
    except Exception as e:
        logger.error(f"Failed to spawn orchestrator for {task_id}: {e}")
        return None


def _task_created_ok(task_id: str) -> bool:
    """True if the engine persisted a valid task state, even when the launcher
    process exited fast. Deliberate-mode tasks propose a role panel, persist an
    ``awaiting`` state, then park (fast non-zero exit) — that is a successful
    creation, not a spawn failure. A real fast-crash writes no task.yaml/status,
    so this cleanly distinguishes the two.
    """
    try:
        p = TASKS_DIR / task_id / "task.yaml"
        if not p.exists():
            return False
        data = yload(p.read_text()) or {}
        return bool(data.get("status"))
    except Exception:
        return False


_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB per file

def _secure_filename(filename: str) -> str:
    """Sanitize a filename: strip path separators and dangerous sequences."""
    # Remove directory components
    filename = filename.replace("\\", "/")
    filename = filename.split("/")[-1]
    # Remove leading dots (hidden files), strip dangerous chars
    filename = _re.sub(r"[^\w.\-]", "_", filename).lstrip(".")
    return filename or "upload"


class TaskPreviewRequest(BaseModel):
    description: str
    required_roles: list[str] | None = None


@app.post("/api/tasks/preview")
async def preview_task(body: TaskPreviewRequest):
    """
    Decompose a task without spawning the orchestrator.

    Returns the same `phases[]` shape used by /api/tasks/{id}/state, so the
    frontend's PipelineView renders it unchanged. Does not write any files.
    Subtask statuses are left at their dataclass default ("pending") — nothing
    has executed.
    """
    if not _rate_limiter.check("task_preview", max_calls=3, window_seconds=30):
        raise HTTPException(429, "Rate limited — max 3 previews per 30 seconds")

    description = (body.description or "").strip()
    if not description:
        raise HTTPException(400, "description is required")

    try:
        from okuro.orchestrator.config import load_config
        from okuro.orchestrator.decomposer import decompose_task
        from dataclasses import asdict

        config = load_config(OKURO_ROOT / "config.yaml")
        phases = await asyncio.to_thread(
            decompose_task, description, config, body.required_roles or None,
        )
    except Exception as e:
        logger.exception("Preview decompose failed")
        raise HTTPException(500, f"Decompose failed: {e}")

    phases_data = [
        {
            "id": phase.id,
            "name": phase.name,
            "status": phase.status,
            "subtasks": [asdict(st) for st in phase.subtasks],
        }
        for phase in phases
    ]
    return {
        "phases": phases_data,
        "required_roles": body.required_roles or [],
        "description": description,
    }


def _spawn_background_clarity_assessment(
    task_id: str, description: str, project_slug: str | None
) -> None:
    """Assess task clarity OFF the request path and log the score.

    Autonomous (agent/MCP) callers skip the blocking intake gate, but the
    clarity signal is still useful for observability. Runs in a daemon thread
    so the create response — and the MCP tool's 30s call budget — never waits
    on the clarity LLM. Best-effort: any failure is logged and swallowed.
    """
    import threading

    def _run():
        try:
            from okuro.orchestrator.clarity import assess_task_clarity
            project_context = {"project": project_slug} if project_slug else None
            clarity = assess_task_clarity(description, project_context)
            task_dir = TASKS_DIR / task_id
            task_dir.mkdir(parents=True, exist_ok=True)
            _append_task_log(task_dir / "log.jsonl", {
                "type": "intake_assessment",
                "autonomous": True,
                "confidence": clarity.get("confidence"),
                "missing": clarity.get("missing"),
                "ts": utc_now_naive().isoformat(),
            })
        except Exception as exc:
            logger.warning(
                "[intake_assessment] background assess failed for %s: %r",
                task_id, exc,
            )

    threading.Thread(
        target=_run, name=f"intake-assess-{task_id}", daemon=True,
    ).start()


@app.post("/api/tasks", status_code=202)
async def create_task(request: Request):
    """
    Create and execute a new task.
    Accepts application/json (original) or multipart/form-data (with file uploads).
    """
    # Rate limit: max 1 task creation per 30 seconds. Peek only — the slot is
    # consumed via _rate_limiter.record() on SUCCESS, so a failed spawn or a
    # clarity-gate intake round does not throttle the user's next attempt.
    if not _rate_limiter.peek("task_create", max_calls=1, window_seconds=30):
        raise HTTPException(429, "Rate limited — max 1 task creation per 30 seconds")

    content_type = request.headers.get("content-type", "")

    if "multipart/form-data" in content_type:
        form = await request.form()
        description = form.get("description", "")
        if not description:
            raise HTTPException(400, "description is required")
        # WP4a: preserve "unspecified" (None) vs explicit so the smart gate
        # can auto-route only when the caller left mode at its default. An
        # unsupported value is rejected below (R11).
        _raw_mode = form.get("mode")
        mode = None if _raw_mode in (None, "") else _raw_mode
        dry_run = form.get("dry_run", "false").lower() in ("true", "1", "yes")
        auto_approve = form.get("auto_approve", "false").lower() in ("true", "1", "yes")
        preferred_cli = form.get("preferred_cli") or None
        intelligence = form.get("intelligence") or None
        review_trigger = form.get("review_trigger") or None
        _roles_raw = form.get("required_roles") or None
        required_roles = [r.strip() for r in _roles_raw.split(",")] if _roles_raw else None
        source_todo_id = form.get("source_todo_id") or None
        source_thought_id = form.get("source_thought_id") or None
        auto_approve_risk = (form.get("auto_approve_risk") or "none").lower()
        # R11 — reject an unsupported option instead of silently rewriting it
        # (mode used to become auto-execute, auto_approve_risk "none").
        _check_run_options_or_422(
            mode=mode, intelligence=intelligence, review_trigger=review_trigger,
            auto_approve_risk=auto_approve_risk, preferred_cli=preferred_cli,
        )
        skip_intake = form.get("skip_intake", "false").lower() in ("true", "1", "yes")
        autonomous = form.get("autonomous", "false").lower() in ("true", "1", "yes")
        project_slug = form.get("project") or None
        verify_command = (form.get("verify_command") or "").strip()
        fast_track = (form.get("fast_track") or "").lower() in ("true", "1", "yes")
        audience = (form.get("audience") or "").strip()
        delivery_channel = _normalize_delivery_channel(form.get("delivery_channel"))
        delivery_brand_id = (form.get("delivery_brand_id") or "").strip()
        _dc = form.get("deliberate_continuations")
        deliberate_continuations = (
            None if _dc in (None, "")
            else str(_dc).lower() in ("true", "1", "yes")
        )
        _ap = form.get("autopilot")
        autopilot = (
            None if _ap in (None, "")
            else str(_ap).lower() in ("true", "1", "yes")
        )
        # B9 — the same RunOptions fields the JSON model takes.
        _ar = form.get("auto_replan")
        auto_replan = (
            None if _ar in (None, "")
            else str(_ar).lower() in ("true", "1", "yes")
        )
        try:
            invariants = json.loads(form.get("invariants") or "{}")
            workflow_params = json.loads(form.get("workflow_params") or "{}")
        except ValueError as exc:
            raise HTTPException(422, f"invariants / workflow_params must be JSON: {exc}")
        workflow_id = (form.get("workflow_id") or "").strip()
        enable_gates = (form.get("enable_gates") or "").lower() in ("true", "1", "yes")
        auto_execute = (form.get("auto_execute") or "").lower() in ("true", "1", "yes")
        plan_gate = (form.get("plan_gate") or "").lower() in ("true", "1", "yes")
        source = (form.get("source") or "").strip()

        # Generate task ID and save uploaded files
        task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        inputs_dir = TASKS_DIR / task_id / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)

        saved_files = []
        for key in form:
            item = form[key]
            if hasattr(item, "filename") and item.filename:
                safe_name = _secure_filename(item.filename)
                content = await item.read()
                if len(content) > _MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"File '{safe_name}' exceeds 10MB limit")
                dest = inputs_dir / safe_name
                dest.write_bytes(content)
                saved_files.append(str(dest))
                logger.info(f"Saved upload: {dest}")

        # Append file context to description
        if saved_files:
            file_list = "\n".join(f"  - {p}" for p in saved_files)
            description = f"{description}\n\nAttached files:\n{file_list}"
    else:
        body = _request_model(TaskCreateRequest, await request.json())
        description = body.description
        # WP4a: None = unspecified (smart gate may auto-route); an explicit
        # value is honored. An unsupported value never gets here — the model
        # rejects it with 422 (R11) instead of silently running auto-execute.
        mode = body.mode
        dry_run = body.dry_run
        auto_approve = body.auto_approve
        preferred_cli = body.preferred_cli
        intelligence = body.intelligence
        review_trigger = body.review_trigger
        required_roles = body.required_roles
        source_todo_id = body.source_todo_id
        source_thought_id = body.source_thought_id
        auto_approve_risk = (body.auto_approve_risk or "none").lower()
        if auto_approve_risk not in ("none", "medium", "high"):
            auto_approve_risk = "none"
        skip_intake = body.skip_intake
        autonomous = body.autonomous
        project_slug = body.project
        verify_command = (body.verify_command or "").strip()
        fast_track = bool(body.fast_track)
        audience = (body.audience or "").strip()
        delivery_channel = _normalize_delivery_channel(body.delivery_channel)
        delivery_brand_id = (body.delivery_brand_id or "").strip()
        deliberate_continuations = body.deliberate_continuations
        autopilot = body.autopilot
        auto_replan = body.auto_replan
        invariants = body.invariants or {}
        workflow_id = (body.workflow_id or "").strip()
        workflow_params = body.workflow_params or {}
        enable_gates = body.enable_gates
        auto_execute = body.auto_execute
        plan_gate = body.plan_gate
        source = body.source or ""
        task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        saved_files = []

        # Handle recurring task creation
        if body.recurring:
            return await _create_recurring_def(body)

    # B9 — every option this route took, as the one RunOptions; the engine
    # argv is RunOptions.engine_argv, read back by the engine into
    # state.create_task. Checked BEFORE the intake gate spends an LLM call:
    # a bad option, or a drawn workflow that cannot start (same checks as
    # POST /api/workflows/{id}/run), is refused before any task exists.
    from okuro.orchestrator.run_options import RunOptions

    run_opts = RunOptions(
        mode=mode or "auto-execute", yes=bool(auto_approve),
        preferred_cli=preferred_cli or "", intelligence=intelligence or "",
        review_trigger=review_trigger or "",
        required_roles=list(required_roles or []),
        source_todo_id=source_todo_id or "", source_thought_id=source_thought_id or "",
        auto_approve_risk=auto_approve_risk or "none",
        verify_command=verify_command or "", fast_track=bool(fast_track),
        audience=audience or "", delivery_channel=delivery_channel or "",
        delivery_brand_id=delivery_brand_id or "",
        deliberate_continuations=deliberate_continuations, autopilot=autopilot,
        auto_replan=auto_replan, invariants=dict(invariants or {}),
        workflow_id=workflow_id or "", workflow_params=dict(workflow_params or {}),
        enable_gates=bool(enable_gates), auto_execute=bool(auto_execute),
        plan_gate=bool(plan_gate), source=source or "api",
    )
    try:
        run_opts.validated()
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if run_opts.workflow_id:
        from okuro.orchestrator.workflow_start import WorkflowStartError, check_startable

        try:
            check_startable(run_opts.workflow_id, run_opts.workflow_params)
        except WorkflowStartError as exc:
            raise HTTPException(exc.status, str(exc))
    # -- Sprint 3C: intake gate --
    # Bridge a fast LLM check before spawning the orchestrator. If the task
    # description is too vague to plan well, return targeted questions so the
    # user can resubmit with richer context — instead of silently producing a
    # low-quality plan and burning a strategic-tier LLM call.
    #
    # FAIL-OPEN: any clarity-assessor error returns confidence=1.0, so an LLM
    # outage never blocks a real task. Recurring tasks bypass the gate (the
    # cron-template runs daily — no human in the loop to answer questions).
    #
    # AUTONOMOUS (agent/MCP) callers bypass the BLOCKING gate for the same
    # reason recurring tasks do — there is no human to answer intake questions,
    # so blocking would dead-end the task. Two problems this closes:
    #   1. agent-created tasks could never get past a low-confidence score;
    #   2. the synchronous clarity LLM exceeded the MCP tool's 30s call timeout.
    # The score is still assessed in the background and logged for
    # observability (intake_assessment event) — it just never blocks dispatch.
    if autonomous and not skip_intake:
        _spawn_background_clarity_assessment(task_id, description, project_slug)
    if not skip_intake and not autonomous:
        try:
            from okuro.orchestrator.clarity import (
                CONFIDENCE_THRESHOLD,
                DELIBERATE_CONFIDENCE_CEILING,
                assess_task_clarity,
            )
            project_context = {"project": project_slug} if project_slug else None
            clarity = await asyncio.to_thread(
                assess_task_clarity, description, project_context,
            )
            confidence = clarity["confidence"]
            if confidence < CONFIDENCE_THRESHOLD:
                logger.info(
                    "[intake_gate] blocking task — confidence=%.2f, missing=%s",
                    confidence, clarity["missing"],
                )
                return {
                    "status": "intake_required",
                    "confidence": confidence,
                    "missing": clarity["missing"],
                    "questions": clarity["questions"],
                    "hint": (
                        "Resubmit with skip_intake=true to force, or refine "
                        "the description to address the questions above."
                    ),
                }
            # WP4a smart gate — CLARITY band.
            # [CONFIDENCE_THRESHOLD, CEILING): clear enough to proceed but
            # ambiguous enough to deserve options. Auto-route into deliberation
            # (research → options → user decides) ONLY when the caller left mode
            # unspecified (mode is None). An explicit caller choice is never
            # overridden.
            if (
                mode is None
                and CONFIDENCE_THRESHOLD <= confidence < DELIBERATE_CONFIDENCE_CEILING
            ):
                mode = "deliberate"
                logger.info(
                    "[smart_gate] auto-routing to deliberation — "
                    "confidence=%.2f band=[%.2f,%.2f)",
                    confidence, CONFIDENCE_THRESHOLD, DELIBERATE_CONFIDENCE_CEILING,
                )
                # Observability: make the auto-route visible in the global
                # activity/pulse stream so the smart gate is never "magic".
                broadcast_agent_event(
                    "smart_gate_deliberation",
                    {
                        "task_id": task_id,
                        "confidence": round(confidence, 4),
                        "band": [CONFIDENCE_THRESHOLD, DELIBERATE_CONFIDENCE_CEILING],
                        "reason": (
                            "clarity in deliberation band — auto-routed to "
                            "research→options→user-decide"
                        ),
                    },
                )
        except Exception as exc:
            # Defensive: never let the gate itself crash task creation
            logger.warning("[intake_gate] assessor crashed (%s) — proceeding", exc)

    # WP4a: resolve any still-unspecified mode to the default auto-execute.
    # This covers skip_intake=true, an assessor crash, and confidence ≥ CEILING.
    if mode is None:
        mode = "auto-execute"

    # B9 — the mode the intake gate resolved; everything else was checked above.
    run_opts.mode = mode
    cmd = run_opts.engine_argv(task_id, description, dry_run=bool(dry_run))

    # C4 — create_task joins the spawn-lock cohort (LF1 root). Two
    # concurrent POSTs to /api/tasks for the SAME task id used to race
    # past spawn_orchestrator unguarded → two engines decomposed the same
    # task in parallel and produced divergent plans (audit-07 §B spawns
    # #3+#4). continue_task / resume_task / retry_task already acquire
    # the same lock; create_task now joins the cohort.
    lock = _get_spawn_lock(task_id)
    async with lock:
        pid = await asyncio.to_thread(_create_task_locked, cmd, task_id)

    # Success (live engine or intentionally parked) — consume the rate slot.
    _rate_limiter.record("task_create")
    return {
        "status": "accepted",
        "task_id": task_id,
        "pid": pid,
        "description": description,
        "mode": mode,
        "dry_run": dry_run,
        "files": [Path(f).name for f in saved_files],
    }


class WorkflowRunRequest(BaseModel):
    """POST /api/workflows/{id}/run. ``params`` fills the drawn nodes'
    ``{placeholders}``; ``title`` is the task's description line."""
    params: dict = {}  # pydantic copies the default per instance
    title: str | None = None
    auto_approve_risk: str = "none"
    intelligence: str | None = None
    preferred_cli: str | None = None
    fast_track: bool = False
    # B9 — who started it (run_options.SOURCES): designer / mcp / … ; none = "workflow".
    source: str | None = None


@app.post("/api/workflows/{workflow_id}/run", status_code=202)
async def run_workflow(workflow_id: str, request: Request):
    """Start a drawn or bundled workflow (O3) — ``workflow_start.start_workflow``,
    the one start path the MCP tool and the prism launcher share.

    Same gate as ``POST /api/tasks``: bearer/owner auth (middleware), the
    task-create rate slot and the per-task spawn lock. Refusals happen before
    any task exists: unknown workflow 404, a declared ``{placeholder}`` with no
    param 400 (``missing`` names it), a strict compile failure 422
    (``reasons``), a bad run option 422.
    """
    from okuro.orchestrator.workflow_start import (
        MissingWorkflowParams,
        WorkflowCompileRefused,
        WorkflowStartError,
        new_task_id,
        start_workflow,
    )

    if not _rate_limiter.peek("task_create", max_calls=1, window_seconds=30):
        raise HTTPException(429, "Rate limited — max 1 task creation per 30 seconds")
    try:
        raw = await request.json() if (await request.body()) else {}
    except json.JSONDecodeError:
        raise HTTPException(400, "body must be JSON")
    body = _request_model(WorkflowRunRequest, raw if isinstance(raw, dict) else {})

    task_id = new_task_id()
    lock = _get_spawn_lock(task_id)
    try:
        async with lock:
            out = await asyncio.to_thread(
                start_workflow, workflow_id, body.params,
                title=body.title, task_id=task_id,
                auto_approve_risk=(body.auto_approve_risk or "none").lower(),
                intelligence=body.intelligence, preferred_cli=body.preferred_cli,
                fast_track=body.fast_track, source=body.source or "workflow",
            )
    except WorkflowStartError as exc:
        detail: dict = {"error": str(exc), "workflow_id": workflow_id}
        if isinstance(exc, MissingWorkflowParams):
            detail["missing"] = exc.missing
        if isinstance(exc, WorkflowCompileRefused):
            detail["reasons"] = exc.reasons
        raise HTTPException(exc.status, detail)
    except RuntimeError as exc:  # the engine did not start
        raise HTTPException(500, str(exc))

    _rate_limiter.record("task_create")
    return {"status": "accepted", **out}


async def _create_recurring_def(body: TaskCreateRequest):
    """Create a recurring task definition in recurring/*.yaml."""
    import re
    role = body.recurring_role or ""
    schedule = body.recurring_schedule or "0 6 * * *"  # default: daily 6am
    title = body.recurring_title or body.description[:60]

    if not role:
        raise HTTPException(400, "recurring_role is required for recurring tasks")

    # Sanitize role to filename
    def_id = re.sub(r'[^a-z0-9-]', '-', role.lower()).strip('-')
    recurring_dir = OKURO_ROOT / "recurring"
    recurring_dir.mkdir(exist_ok=True)
    def_path = recurring_dir / f"{def_id}.yaml"

    if def_path.exists():
        raise HTTPException(409, f"Recurring definition '{def_id}' already exists")

    def_data = {
        "id": def_id,
        "title": title,
        "description": body.description,
        "role": role,
        "scheduler": schedule,
        "status": "scheduled",
        "last_run_at": None,
        "next_run_at": None,
        "run_count": 0,
    }

    import yaml
    def_path.write_text(yaml.dump(def_data, default_flow_style=False))
    logger.info(f"Created recurring definition: {def_id} (schedule: {schedule})")

    return {
        "status": "created",
        "type": _HTTP_RESPONSE_RECURRING,
        "def_id": def_id,
        "role": role,
        "schedule": schedule,
        "title": title,
    }


# Bounds for the two O(N) request-path corpus walks below (/api/recent-files
# and /api/active-roles). Both are polled by the SPA, so their cost lands on
# every dashboard tick, and both were unbounded over a corpus that only grows.
_RECENT_FILES_SCAN_LIMIT = 60
_RECENT_FILES_MAX_AGE_S = 3 * 86400
# 256 KiB comfortably holds the last 50 activity lines (they are ~100-400 B)
# without reading multi-megabyte logs from byte zero.
_ACTIVITY_TAIL_BYTES = 256 * 1024

_ACTIVE_ROLES_SCAN_LIMIT = 200
# A dir with no fresh liveness marker cannot host a running engine, so the
# expensive _is_orchestrator_running (lease read, several stats, psutil cmdline
# scan) never has to run for it. The window is deliberately ~60x the largest
# TTL that check honours (15s engine lease, 15s spawn grace, ~1 Hz heartbeat),
# so this pre-filter can only ever admit MORE dirs than the real check accepts.
_ACTIVE_MARKER_FILES = (".engine.lease", ".heartbeat", ".orchestrator.pid",
                        ".launcher.sh", ".exited")
_ACTIVE_MARKER_MAX_AGE_S = 900


def _has_fresh_liveness_marker(task_dir: Path, now: float) -> bool:
    """Cheap negative filter for 'could this task's engine be alive?'."""
    for marker in _ACTIVE_MARKER_FILES:
        try:
            if now - os.stat(task_dir / marker).st_mtime < _ACTIVE_MARKER_MAX_AGE_S:
                return True
        except OSError:
            continue
    return False


@app.get("/api/recent-files")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def recent_files(limit: int = 20):
    """Return recently touched filenames from active task activity logs.

    BOUNDED. The old version sorted every task dir, then read each
    ``.activity.jsonl`` IN FULL only to keep its last 50 lines — over a corpus
    that grows by at least a directory a day. Measured at 1.19s per request
    before the tracemalloc removal, and the SPA polls it.

    Three bounds, all of which sharpen the endpoint's own meaning ("recently
    touched"): activity logs older than ``_RECENT_FILES_MAX_AGE_S`` cannot hold
    recent files; only the ``_RECENT_FILES_SCAN_LIMIT`` most recently written
    are read; and each is read from the TAIL, not from the start.
    """
    import json as _json
    files = []
    seen = set()
    cutoff = time.time() - _RECENT_FILES_MAX_AGE_S

    # One scandir with d_type, one stat on the FILE (never entry.stat(), which
    # would return the directory's 4096), and sort by real recency.
    candidates: list[tuple[float, Path]] = []
    with os.scandir(TASKS_DIR) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            activity = Path(entry.path) / ".activity.jsonl"
            try:
                mtime = os.stat(activity).st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                continue
            candidates.append((mtime, activity))
    candidates.sort(key=lambda pair: pair[0], reverse=True)

    for _mtime, activity in candidates[:_RECENT_FILES_SCAN_LIMIT]:
        try:
            with open(activity, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - _ACTIVITY_TAIL_BYTES))
                chunk = fh.read()
            lines = chunk.decode("utf-8", errors="ignore").strip().split("\n")
            # A mid-line seek makes the first line a fragment; json.loads would
            # reject it anyway, but dropping it keeps the parse loop honest.
            if size > _ACTIVITY_TAIL_BYTES and len(lines) > 1:
                lines = lines[1:]
            for line in reversed(lines[-50:]):  # last 50 events
                evt = _json.loads(line)
                if evt.get("type") == "tool_use" and evt.get("preview"):
                    name = evt.get("name", "")
                    preview = evt["preview"]
                    # File reads show filename in preview
                    if name in ("Read", "cortex_read_header", "cortex_read_section",
                                "cortex_read_file", "Edit", "Write", "Grep"):
                        if preview not in seen and len(preview) > 2:
                            seen.add(preview)
                            files.append({"file": preview, "tool": name, "ts": evt.get("ts", "")})
                            if len(files) >= limit:
                                return {"files": files}
        except Exception:
            continue
    return {"files": files}


@app.get("/api/active-roles")
def active_roles():
    """Return currently running subtask roles across all active tasks.

    Sync `def` (NOT async) on purpose: the body is pure blocking I/O —
    iterates task dirs, yaml-parses plans, and calls _is_orchestrator_running
    (file stats + a psutil scan). As an `async def` it ran entirely on the
    event loop and starved the inline /mcp/v1 mount that subagents call for
    artifact_write (→ "subagent never wrote an artifact"). Starlette runs sync
    path-ops in its threadpool, so the loop stays free for MCP + SSE under
    heavy dashboard polling.

    BUT the threadpool only moves work off the loop's STACK, not off the GIL:
    for CPU-bound pure-Python work it converts a clean block into a convoy,
    which is worse for tail latency. The real fix is doing less work, so the
    walk is bounded: newest-first (task dir names are timestamps, so a reverse
    name sort is chronological and needs no stat), capped, and gated behind a
    cheap liveness-marker check so the expensive per-task liveness probe runs
    only for dirs that could plausibly be alive. Measured at 8.81s per request
    before the tracemalloc removal, 0.20s after — and the SPA polls it.
    """
    roles = []
    now = time.time()

    names: list[str] = []
    with os.scandir(TASKS_DIR) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                names.append(entry.name)
    names.sort(reverse=True)

    for name in names[:_ACTIVE_ROLES_SCAN_LIMIT]:
        task_dir = TASKS_DIR / name
        if not _has_fresh_liveness_marker(task_dir, now):
            continue
        plan_path = task_dir / "plan.yaml"
        if not plan_path.exists():
            continue
        # Quick check: is orchestrator running?
        if not _is_orchestrator_running(task_dir.name):
            continue
        try:
            with open(plan_path) as f:
                plan = yload(f)
            for phase in plan.get("phases", []):
                for st in phase.get("subtasks", []):
                    if st.get("status") == "running":
                        roles.append({
                            "task_id": task_dir.name,
                            "subtask": st.get("id", ""),
                            "role": st.get("role", ""),
                            "description": (st.get("description", ""))[:80],
                        })
        except Exception:
            continue
    return {"active": len(roles) > 0, "roles": roles}


@app.get("/api/recurring")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def list_recurring_defs():
    """List all recurring task definitions with schedule info."""
    from okuro.orchestrator.recurring import blocking_run_for_def, load_recurring_defs
    # A REFUSED FILE MUST EXIST SOMEWHERE A PERSON LOOKS.
    #
    # The loader's log was the only place a stray YAML in the recurring
    # directory was reported, and nobody reads a scheduler log to find out why
    # a job they wrote is absent. `ignored` carries the ones worth acting on —
    # a draft, a backup, a typo — so the panel can say "this file is here and
    # is not scheduled, here is why". Generated sidecars are excluded by the
    # loader itself: surfacing those would be clutter, which is how a panel
    # stops being read.
    ignored: list[dict] = []
    defs = load_recurring_defs(OKURO_ROOT / "recurring", ignored=ignored)
    now = datetime.now()
    result = []
    for d in defs:
        next_seconds = None
        if d.next_run_at:
            try:
                next_dt = datetime.fromisoformat(d.next_run_at.replace("Z", "+00:00"))
                if next_dt.tzinfo is not None:
                    next_dt = next_dt.replace(tzinfo=None)
                next_seconds = max(0, int((next_dt - now).total_seconds()))
            except ValueError:
                pass
        result.append({
            "id": d.id,
            "title": d.title,
            "role": d.role,
            "roles": d.roles,
            "schedule": d.scheduler,
            "status": d.status,
            "last_run_at": d.last_run_at,
            "next_run_at": d.next_run_at,
            "next_run_seconds": next_seconds,
            "run_count": d.run_count,
            "adaptive": d.adaptive,
            "description_template": d.description_template,
            # Every recurring def spawns an engine — the kind is structural, not
            # declared, so it is stated here rather than stored per-def.
            "kind": "orchestrator",
            "tier": d.tier,
            # WHY THIS DEFINITION CANNOT RUN AS WRITTEN, if it cannot.
            #
            # A definition with a missing or blank cron used to be dropped by
            # the loader, and dropping it took the repair route with it: absent
            # from this list meant PATCH answered 404, so the one route that
            # could have fixed the cron could not reach the file. It loads now
            # and arrives here flagged instead. `needs_repair` is the flag a
            # panel can render without knowing the vocabulary; `problems`
            # carries the sentences.
            #
            # `status` is deliberately left as the FILE says. It is a
            # user-settable field with three legal values (scheduled | paused
            # | disabled) and PATCH validates against exactly those, so
            # inventing a fourth here would put a value in the response that
            # cannot be sent back.
            "problems": list(d.problems),
            "needs_repair": bool(d.problems),
            # WHY A DUE DEFINITION IS NOT RUNNING, when that is the reason.
            #
            # The id of its previous run while that run is still live, else
            # null — which is almost every definition almost always. Same
            # derivation the scheduler skips on
            # (``recurring.blocking_run_for_def``), so this panel cannot
            # disagree with the tick that produced the state it shows.
            # Derived, never stored, for the same reason `problems` is: a
            # repair clears it by finishing the run, not by clearing a flag.
            "blocked_by_run": blocking_run_for_def(d, TASKS_DIR) or None,
        })
    return {"definitions": result, "ignored": ignored}


class RecurringCreate(BaseModel):
    title: str
    description: str            # the prompt the scheduled run executes
    role: str | None = None
    roles: list[str] | None = None
    schedule: str = "0 6 * * *"


@app.post("/api/recurring")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def create_recurring_def(body: RecurringCreate):
    """Create a recurring orchestrator run — role(s) + prompt on a cron.

    This is the dedicated create path for the Scheduled page (the older
    ``POST /api/tasks {recurring:true}`` branch derives the id from the role;
    this one derives it from the title so multiple runs can share a role).
    """
    import re
    import yaml
    from okuro.orchestrator.recurring import load_recurring_defs

    roles = [r for r in (body.roles or []) if r] or (
        [body.role] if body.role else []
    )
    if not roles:
        raise HTTPException(400, "at least one role is required")
    if not body.description.strip():
        raise HTTPException(400, "description (the prompt to run) is required")
    _validate_cron_5field(body.schedule)

    title = body.title.strip() or body.description[:60]
    def_id = re.sub(r"[^a-z0-9-]", "-", title.lower()).strip("-") or "scheduled-run"

    recurring_dir = OKURO_ROOT / "recurring"
    recurring_dir.mkdir(exist_ok=True)
    def_path = recurring_dir / f"{def_id}.yaml"
    if def_path.exists():
        raise HTTPException(409, f"A scheduled run named '{def_id}' already exists")

    def_data = {
        "id": def_id,
        "title": title,
        "description": body.description,
        "role": roles[0],
        "roles": roles,
        "scheduler": body.schedule,
        "status": "scheduled",
        "last_run_at": None,
        "next_run_at": None,
        "run_count": 0,
    }
    def_path.write_text(
        yaml.dump(def_data, default_flow_style=False, sort_keys=False)
    )
    logger.info(f"Created recurring def via /api/recurring: {def_id} ({body.schedule})")
    return {"status": "created", "id": def_id, "title": title, "schedule": body.schedule}


@app.delete("/api/recurring/{def_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def delete_recurring_def(def_id: str):
    """Delete a recurring task definition (removes its YAML file)."""
    import re
    if not re.fullmatch(r"[a-z0-9-]+", def_id):
        raise HTTPException(400, f"invalid definition id: {def_id!r}")
    def_path = OKURO_ROOT / "recurring" / f"{def_id}.yaml"
    if not def_path.exists():
        raise HTTPException(404, f"Recurring definition '{def_id}' not found")
    def_path.unlink()
    logger.info(f"Deleted recurring def: {def_id}")
    return {"status": "deleted", "id": def_id}


@app.get("/api/recurring/{def_id}/history")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_recurring_history(def_id: str):
    """Get run outcome history for a recurring task definition."""
    from okuro.orchestrator.recurring import load_recurring_defs
    defs = load_recurring_defs(OKURO_ROOT / "recurring")
    for d in defs:
        if d.id == def_id:
            return {
                "id": d.id,
                "outcomes": [
                    {
                        "run_id": o.run_id,
                        "outcome": o.outcome,
                        "summary": o.summary,
                        "completed_at": o.completed_at,
                    }
                    for o in d.outcome_history
                ],
            }
    raise HTTPException(404, f"Recurring definition '{def_id}' not found")


class RecurringDefPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    description_template: str | None = None
    role: str | None = None
    roles: list[str] | None = None
    scheduler: str | None = None
    schedule: str | None = None   # UI-friendly alias for `scheduler` (cron expr)
    status: str | None = None
    paused: bool | None = None    # convenience boolean → maps to status scheduled|paused
    adaptive: bool | None = None
    tier: str | None = None       # standard | quality — validated below


def _validate_recurring_tier(value: str) -> None:
    """Reject an unknown tier at the API edge.

    The loader falls back to standard on a bad value so one typo can't stop the
    schedule, but that silence is wrong for an interactive edit — a user who
    asks for `quaility` should be told, not quietly given standard forever.
    """
    from okuro.orchestrator.recurring import RECURRING_TIERS
    if value not in RECURRING_TIERS:
        raise HTTPException(
            status_code=400,
            detail=f"tier must be one of {sorted(RECURRING_TIERS)} (got {value!r})",
        )


def _validate_cron_5field(expr: str) -> None:
    """Raise HTTPException(400) if ``expr`` is not a well-formed 5-field cron.

    Uses croniter to parse; mirrors how the scheduler itself validates at
    run time, so a PATCH failure is authoritative.
    """
    parts = expr.strip().split()
    if len(parts) != 5:
        raise HTTPException(
            400,
            f"Invalid cron expression: expected 5 fields, got {len(parts)} — '{expr}'",
        )
    try:
        from croniter import croniter as _croniter  # type: ignore

        _croniter(expr)
    except Exception as exc:
        raise HTTPException(400, f"Invalid cron expression '{expr}': {exc}")


@app.patch("/api/recurring/{def_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def patch_recurring_def(def_id: str, body: RecurringDefPatch):
    """Update fields on a recurring task definition.

    Accepts UI-friendly aliases:
    - ``schedule`` → written as ``scheduler`` in yaml (+ validated as 5-field cron)
    - ``paused`` boolean → written as ``status: paused|scheduled``
    - ``status`` direct ("scheduled"|"paused") still accepted as-is.

    On a cron change, the scheduler picks it up on its next poll (mtime-based).
    """
    from okuro.orchestrator.recurring import (
        compute_next_run,
        load_recurring_defs,
        update_recurring_def,
    )

    defs = load_recurring_defs(OKURO_ROOT / "recurring")
    for d in defs:
        if d.id == def_id:
            raw = body.model_dump()
            updates: dict = {}

            # schedule alias → scheduler
            if raw.get("schedule") is not None and raw.get("scheduler") is None:
                raw["scheduler"] = raw["schedule"]
            raw.pop("schedule", None)

            # paused alias → status
            if raw.get("paused") is not None:
                if raw.get("status") is None:
                    raw["status"] = "paused" if raw["paused"] else "scheduled"
            raw.pop("paused", None)

            for k, v in raw.items():
                if v is not None:
                    updates[k] = v
            if not updates:
                raise HTTPException(400, "No fields to update")

            # Validate cron + recompute next_run_at when scheduler changes.
            if "scheduler" in updates:
                _validate_cron_5field(updates["scheduler"])
                try:
                    updates["next_run_at"] = compute_next_run(updates["scheduler"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        f"next_run_at recompute failed for {def_id}: {exc}"
                    )

            # Guard status values
            if "status" in updates and updates["status"] not in (
                "scheduled",
                "paused",
                "disabled",
            ):
                raise HTTPException(
                    400,
                    f"Invalid status '{updates['status']}' — "
                    "use scheduled|paused|disabled",
                )

            # Guard tier — this one moves money, so a typo must not pass.
            if "tier" in updates:
                updates["tier"] = str(updates["tier"]).strip().lower()
                _validate_recurring_tier(updates["tier"])

            ok = update_recurring_def(d, updates)
            if not ok:
                raise HTTPException(500, "Failed to update definition")
            return {"status": "updated", "id": def_id, "fields": list(updates.keys())}
    raise HTTPException(404, f"Recurring definition '{def_id}' not found")


@app.post("/api/tasks/{task_id}/continue", status_code=202)
async def continue_task(task_id: str, request: Request):
    """Continue an existing task with new instructions.

    Accepts application/json (original) or multipart/form-data (with file
    uploads). Uploaded files land under ``tasks/{id}/inputs/`` — the same
    place create_task writes them — and an "Attached files:" block is appended
    to the continuation prompt so the continued subagent can read them
    (artifacts-to-disk convention)."""
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    # Before the upload lands in inputs/: a cancelled task takes no new work.
    _refuse_revive(task_dir, "continue")
    # B3 (I01) — new work never skips past a failed quality check.
    _refuse_past_failed_check(task_dir, "continue")

    # Parse multipart-or-JSON into a uniform ContinueTaskRequest, mirroring
    # create_task. Files are saved BEFORE the spawn lock so a slow upload does
    # not hold the lock.
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type:
        form = await request.form()
        _desc = (form.get("description") or "").strip()
        if not _desc:
            raise HTTPException(400, "description is required")
        inputs_dir = task_dir / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        saved_files: list[str] = []
        for key in form:
            item = form[key]
            if hasattr(item, "filename") and item.filename:
                safe_name = _secure_filename(item.filename)
                content = await item.read()
                if len(content) > _MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"File '{safe_name}' exceeds 10MB limit")
                dest = inputs_dir / safe_name
                dest.write_bytes(content)
                saved_files.append(str(dest))
                logger.info(f"Saved continuation upload: {dest}")
        if saved_files:
            file_list = "\n".join(f"  - {p}" for p in saved_files)
            _desc = f"{_desc}\n\nAttached files:\n{file_list}"
        request = _request_model(TaskContinueRequest, dict(
            description=_desc,
            dry_run=(form.get("dry_run", "false").lower() in ("true", "1", "yes")),
            auto_approve=(form.get("auto_approve", "false").lower() in ("true", "1", "yes")),
            preferred_cli=(form.get("preferred_cli") or None),
            intelligence=(form.get("intelligence") or None),
            deliberate=(
                None if form.get("deliberate") in (None, "")
                else str(form.get("deliberate")).lower() in ("true", "1", "yes")
            ),
        ))
    else:
        request = _request_model(TaskContinueRequest, await request.json())

    lock = _get_spawn_lock(task_id)
    async with lock:
        return await asyncio.to_thread(
            _continue_task_locked, task_id, task_dir, request
        )


def _continue_task_locked(
    task_id: str, task_dir: Path, request: "TaskContinueRequest"
) -> dict:
    """Synchronous body of POST /continue. Runs in a worker thread.

    See :func:`_get_spawn_lock` for why this is split out. The multipart/JSON
    parse stays in the coroutine — it genuinely awaits, and it deliberately
    happens BEFORE the lock so a slow upload does not hold it.
    """
    task_yaml = task_dir / "task.yaml"
    try:
        with open(task_yaml) as f:
            task_data = yload(f)
    except Exception as e:
        logger.warning(f"Failed to read task.yaml for continue of {task_id}: {e}")
        raise HTTPException(500, f"Failed to read task state: {e}")
    # Again under the spawn lock: a cancel may have landed since the check
    # in the coroutine, and record_intervention below writes to the task.
    _refuse_revive(task_dir, "continue")
    _refuse_past_failed_check(task_dir, "continue")

    is_running = (
        task_data.get("status") in ("active", "planning")
        and _is_orchestrator_running(task_id)
    )

    # Persist the user's continuation prompt BEFORE spawning the
    # orchestrator subprocess. If the subprocess never starts, or the
    # decomposer crashes (E2BIG, etc.), the prompt still survives so
    # the UI can render it as a node in the flow chart. before_phase_id
    # defaults to "next phase", so this is a QUEUED, not-yet-decomposed
    # continuation — exactly what a live engine drains. Detect when the
    # description matches a registered continuation_suggestion — the user
    # clicked-to-accept rather than typing, so source="suggestion_accepted"
    # hides it from the default chart view (where only "MY prompts" show).
    try:
        from okuro.orchestrator.state import record_intervention

        source = "user_typed"
        try:
            suggestions = task_data.get("continuation_suggestions") or []
            if isinstance(suggestions, list):
                for sugg in suggestions:
                    if (
                        isinstance(sugg, dict)
                        and sugg.get("suggestion_text") == request.description
                    ):
                        source = "suggestion_accepted"
                        break
        except Exception:
            pass

        record_intervention(
            task_id,
            request.description,
            TASKS_DIR,
            kind="continuation",
            source=source,
            deliberate=request.deliberate,
        )
    except Exception as exc:
        logger.warning(f"Failed to record continuation intervention for {task_id}: {exc}")

    # P-CONT-1 — task still running → QUEUE the continuation instead of
    # 409ing. The continuation is recorded above as a pending (not-yet-
    # decomposed) intervention; the live engine's work loop drains it at
    # its next idle checkpoint (engine._drain_pending_continuations, before
    # the completion check), so a second --continue engine would only race
    # the running one. Re-check liveness so a continuation does not strand
    # if the engine exited while we were recording — then fall through to
    # spawn a --continue engine as before.
    if is_running and _is_orchestrator_running(task_id):
        return {
            "status": "queued",
            "task_id": task_id,
            "pid": None,
            "description": request.description,
            "dry_run": request.dry_run,
        }

    cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--continue", task_id]

    if request.auto_approve:
        cmd.append("--yes")
    if request.dry_run:
        cmd.append("--dry-run")
    if request.preferred_cli:
        cmd.extend(["--preferred-cli", request.preferred_cli])
    if request.intelligence:
        cmd.extend(["--intelligence", request.intelligence])

    cmd.append(request.description)

    pid = spawn_orchestrator(cmd, task_id)
    if not pid:
        raise HTTPException(500, "Failed to spawn task orchestrator")

    return {
        "status": "accepted",
        "task_id": task_id,
        "pid": pid,
        "description": request.description,
        "dry_run": request.dry_run,
    }


def _refuse_revive(task_dir: Path, verb: str) -> None:
    """409 with a plain reason when ``verb`` may not start this task again.

    The single API-side gate for every revive path (retry, resume, continue,
    approve, gate, override, restore); the rule itself is
    ``state.revive_refusal``, which the engine CLI asks too. Called BEFORE a
    path writes anything — a refused Retry used to reset plan.yaml first.
    """
    from okuro.orchestrator.state import revive_refusal

    try:
        with open(task_dir / "task.yaml") as f:
            data = yload(f) or {}
    except Exception:  # noqa: BLE001 — missing or half-written yaml
        return  # unreadable: each path's own read reports it
    if not isinstance(data, dict):
        return
    reason = revive_refusal(data, verb)
    if reason:
        raise HTTPException(409, {"error": reason, "task_id": task_dir.name,
                                  "verb": verb, "closed": True})


def _refuse_past_failed_check(task_dir: Path, verb: str, *, retry_resets: bool = False) -> None:
    """B3 (I01) — 409 when ``verb`` would clear or skip past a failed quality
    check (``state.quality_check_refusal``). Resume, retry and continue clear
    a park record; they never settle its cause. A task-level retry is let
    through only when it re-runs EVERY failed check's own failed step
    (``retry_resets``) — that is trying again, not skipping. Called before the
    path writes anything; a task that cannot be loaded is left to the path's
    own read."""
    from okuro.orchestrator.state import failed_quality_checks, load_task, quality_check_refusal

    try:
        task = load_task(task_dir.name, task_dir.parent)
    except Exception:  # noqa: BLE001 — missing / half-written plan
        return
    checks = failed_quality_checks(task)
    if not checks:
        return
    if retry_resets and all(
            any(st.status == "failed"
                for p in task.phases if p.id == c["phase_id"] for st in p.subtasks)
            for c in checks):
        return
    reason = quality_check_refusal(task, verb)
    c = checks[0]
    raise HTTPException(409, {
        "error": reason, "task_id": task_dir.name, "verb": verb,
        "quality_check": {"phase_id": c["phase_id"], "issue": c["issue"],
                          "subtask_ids": c["subtask_ids"]},
        "answers": {
            "try_again": f"/api/tasks/{task_dir.name}/phases/{c['phase_id']}"
                         "/override-blocked-review (action retry or decide)",
            "accept_anyway": f"/api/tasks/{task_dir.name}/phases/{c['phase_id']}"
                             "/override-blocked-review (action override, owner only)",
            "stop": f"/api/tasks/{task_dir.name}/cancel"},
    })


def _resume_task_locked(task_id: str, task_dir: Path) -> int:
    """Synchronous body of POST /resume. Runs in a worker thread.

    See :func:`_get_spawn_lock` for why this is split out.
    """
    task_yaml = task_dir / "task.yaml"
    try:
        with open(task_yaml) as f:
            task_data = yload(f)
        current_status = (task_data.get("status") or "").lower()

        # Done and cancelled never resume — state.revive_refusal, the rule
        # every revive path shares (a cancel is halted + halt_reason, so the
        # old `status == "cancelled"` check never matched one).
        _refuse_revive(task_dir, "resume")
        # B3 (I01) — resume never clears a failed quality check.
        _refuse_past_failed_check(task_dir, "resume")

        # Any status + a live engine → refuse. The live engine
        # owns the task; a second engine would race over plan.yaml
        # writes. Covers the prior 'active/planning + alive' guard
        # plus the rare 'blocked + alive' case (engine flipped
        # status but hasn't exited yet).
        if _is_orchestrator_running(task_id):
            raise HTTPException(
                409,
                f"Task {task_id} is currently {current_status or 'unknown'} "
                "with a running orchestrator. Wait for it to exit or "
                "cancel the task first.",
            )

        # All other statuses (halted, blocked, failed, active,
        # planning, pending) are accepted — the caller is
        # responsible for having resolved any blockers (FE flow:
        # /override-blocked-review or /retry before /resume for
        # blocked, or just /resume directly for halted/failed).
        task_data["status"] = "active"
        # The status flip MUST clear any awaiting block. get_ready_subtasks
        # short-circuits to [] whenever task.awaiting is a halt-kind (via
        # deliberation._task_halt_reason), so leaving a stale awaiting here
        # makes the respawned engine re-park on no_subtasks_ready instead of
        # dispatching — resume becomes a silent no-op. Mirrors the
        # canonical writer invariant (status != waiting_user ⇒ awaiting None).
        task_data.pop("awaiting", None)
        from okuro.orchestrator.state import atomic_dump_yaml
        atomic_dump_yaml(task_yaml, task_data, default_flow_style=False)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Failed to read/update task.yaml for resume of {task_id}: {e}")
        raise HTTPException(500, f"Failed to read task state: {e}")

    cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--resume", task_id]

    pid = spawn_orchestrator(cmd, task_id)
    if not pid:
        raise HTTPException(500, "Failed to spawn task orchestrator")
    return pid


@app.post("/api/tasks/{task_id}/resume", status_code=202)
async def resume_task(task_id: str):
    """Resume execution of an existing task.

    Theme G — accept ``current_status ∈ {halted, blocked, failed,
    active, planning}`` as long as no orchestrator process is alive
    for the task. Pre-fix the endpoint only short-circuited the
    ``active/planning + alive`` case explicitly; an orphan ``active``
    status with a dead engine + the user's intent to resume worked,
    BUT the FE flow for ``blocked`` (post override-blocked-review)
    required a manual ``task.yaml status='halted'`` flip first because
    operators had been trained that 'blocked' meant "needs reset
    first". Making the contract explicit removes that workaround.

    Rejection criteria:
      - status='done' or 'cancelled' → 409 (terminal, use a new task).
      - any status + engine alive → 409 (let the live engine finish).
      - missing task → 404.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    lock = _get_spawn_lock(task_id)
    async with lock:
        pid = await asyncio.to_thread(_resume_task_locked, task_id, task_dir)

    return {
        "status": "accepted",
        "task_id": task_id,
        "pid": pid,
    }


def _retry_task_locked(task_id: str, task_dir: Path) -> tuple[int, int]:
    """Synchronous body of POST /retry. Runs in a worker thread.

    See :func:`_get_spawn_lock` for why this is split out. Returns
    ``(pid, reset_count)``; raises HTTPException, which ``asyncio.to_thread``
    propagates to the caller unchanged.
    """

    task_yaml = task_dir / "task.yaml"
    plan_path = task_dir / "plan.yaml"
    log_path = task_dir / "log.jsonl"

    with open(task_yaml) as f:
        task_data = yload(f)

    # F3 — a cancelled task stays closed, a done one has nothing to retry.
    # Asked BEFORE plan.yaml is touched: run 1 of MoGe (task-20261004-090903)
    # was cancelled, then this path reset its failed step and revived it.
    _refuse_revive(task_dir, "retry")
    # B3 (I01) — a task retry may re-run a failed check's failed step (that is
    # trying again), never clear a check whose steps it would not re-run.
    _refuse_past_failed_check(task_dir, "retry", retry_resets=True)

    # P4.7 — liveness-check EVERY status, not just active/planning. A task
    # sitting in waiting_user / blocked / halted can still have a live engine
    # (a park is engineless, but a wedged or mid-shutdown one is not), and
    # retrying underneath it is how two engines end up on one task.
    if _is_orchestrator_running(task_id):
        raise HTTPException(409, f"Task {task_id} is currently running. Cannot retry.")

    # P4.7 — retry on a PARKED task is about clearing the gate, not resetting
    # failures. Recorded before the plan is touched because the reset branch
    # below 400s when it finds nothing failed, which is the normal shape of a
    # task parked on a decision.
    _was_parked = bool(task_data.get("awaiting")) or (
        task_data.get("status") == "waiting_user"
    )

    # Reset failed subtasks in plan.yaml
    reset_count = 0
    if plan_path.exists():
        with open(plan_path) as f:
            plan = yload(f)

        for phase in plan.get("phases", []):
            phase_had_failures = False
            for st in phase.get("subtasks", []):
                if st["status"] == "failed":
                    st["status"] = "pending"
                    st["retries"] = 0
                    st["error"] = ""
                    # Clear the review lock — get_ready_subtasks skips any
                    # subtask with review_state == "failed", so resetting
                    # status alone would leave it pending-but-undispatchable
                    # and this endpoint would report N subtasks reset while
                    # the engine made no progress. Same reasoning as
                    # _reset_phase_for_retry; see also the class note in
                    # tests/orchestrator/correctness/test_review_lock_release.py.
                    st["review_state"] = "not_reviewed"
                    reset_count += 1
                    phase_had_failures = True
            # A phase parked in blocked_review (or failed) must reopen with
            # its subtask, as _retry_reset_phase does for the phase-scoped
            # retry — otherwise the reset step is pending inside a phase
            # get_ready_subtasks will not enter, and the engine parks again on
            # "no subtasks ready" (task-20261004-090903, 13:27:09).
            if phase_had_failures and phase.get("status") in (
                "done", "blocked_review", "failed",
            ):
                phase["status"] = "pending"

        if reset_count == 0 and not _was_parked:
            raise HTTPException(400, "No failed subtasks to retry")

        from okuro.orchestrator.state import atomic_dump_yaml
        atomic_dump_yaml(plan_path, plan, default_flow_style=False)

        event = {
            "type": "task_retry",
            "subtasks_reset": reset_count,
            "ts": utc_now_naive().isoformat(),
        }
        _append_task_log(log_path, event)

    # P4.7 — through the canonical writer, NOT a raw yaml dump.
    #
    # The raw dump set status="active" and left `awaiting` untouched, so a
    # parked task came back as active-with-a-gate. The engine's
    # `_is_human_park` sees `awaiting` and parks again on its first tick:
    # the endpoint returned 202, the user saw nothing change, and the retry
    # was a no-op. save_task_meta enforces the C8 coupling (status !=
    # waiting_user ⇒ awaiting = None) and `_clear_awaiting_resumable` writes
    # the `.resume.touch` marker FIRST, which is what stops the >5min
    # gate-answer force-halt race from eating the respawn.
    #
    # This is also one of P4.10's six raw writers, closed here rather than
    # left for a sweep that would have to re-derive why it mattered.
    from okuro.orchestrator.state import load_task as _load_task_state
    from okuro.orchestrator.state import save_task_meta as _save_task_meta

    _task_obj = _load_task_state(task_id, task_dir.parent)
    if getattr(_task_obj, "awaiting", None) is not None:
        _clear_awaiting_resumable(_task_obj, task_dir.parent, new_status="active")
    else:
        _task_obj.status = "active"
        _save_task_meta(_task_obj, task_dir.parent)

    cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--resume", task_id]

    pid = spawn_orchestrator(cmd, task_id)
    if not pid:
        raise HTTPException(500, "Failed to spawn task orchestrator")
    return pid, reset_count


@app.post("/api/tasks/{task_id}/retry", status_code=202)
async def retry_task(task_id: str):
    """Retry a failed/blocked task by resetting failed subtasks to pending."""
    _validate_task_id(task_id)

    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    lock = _get_spawn_lock(task_id)
    async with lock:
        pid, reset_count = await asyncio.to_thread(
            _retry_task_locked, task_id, task_dir
        )

    logger.info(f"Task {task_id} retried: {reset_count} subtasks reset")
    return {
        "status": "accepted",
        "task_id": task_id,
        "pid": pid,
        "subtasks_reset": reset_count,
    }


# Mirror of okuro.daemon._handlers._RECONCILE_MAX_ATTEMPTS — the daemon
# engine-reconciler respawns a dead-engine orphan up to this many times per
# progress signature before giving up.
_DAEMON_RECONCILE_MAX_ATTEMPTS = 3
# If the daemon never writes a backoff file (disabled/crashed), the GET-path
# reconciler must still terminalize an orphan rather than leave it spinning
# `active` invisibly — but only after a grace window long enough for ≥1
# daemon cycle (it runs every 2 min).
_DAEMON_RECONCILE_GRACE_S = 300

# How long a human's gate resolution shields the task from the GET-path
# reconciler. Covers the window between "awaiting cleared" and "the fresh
# engine has written its own life signals" — cold start is ~15-30 s, so 180 s
# is wide margin while still bounded: a spawn that genuinely fails is
# terminalized 3 minutes later, not left `active` invisibly forever.
_HUMAN_RESUME_GRACE_S = 180
# Written by _mark_human_resume, read ONLY by _daemon_respawn_exhausted.
# Deliberately NOT .heartbeat / .launcher.sh: those mtimes feed
# _is_orchestrator_running, so touching them would make the API believe a
# dead engine is alive — a far worse lie than the bug being fixed.
_HUMAN_RESUME_MARKER = ".resume.touch"


def _mark_human_resume(task_dir: Path) -> None:
    """Record that a human just resolved a gate and a respawn is imminent.

    THE RACE THIS CLOSES (found live 2026-07-30, task-20260730-233206).
    A `blocked_review` park exits the engine deliberately — park is
    engineless. From that moment `.heartbeat`, `.orchestrator.pid` and
    `.launcher.sh` stop being refreshed, so after _DAEMON_RECONCILE_GRACE_S
    the GET-path reconciler considers the task a dead orphan. It does not act,
    because `awaiting` is set — that flag is the task's ONLY protection while
    parked.

    Resolving the gate removes exactly that protection, before the new engine
    exists. Any UI poll landing in the gap force-halts the task; the fresh
    engine then loads `halted`, `get_ready_subtasks` returns [], and the user
    is handed a second gate saying no steps can run. Measured: parked 23:01:26,
    answered 23:14:18 (772 s later), two `task_halted_reconciled` in the same
    second, second gate at 23:14:18.

    The perverse property: the LONGER a human takes to answer, the more
    certain it is that answering halts the task. Under 5 minutes it works;
    over 5 minutes it does not.

    Widening _DAEMON_RECONCILE_GRACE_S is NOT the fix — a human can sit on a
    gate for hours, so any fixed window loses. The invariant is that a
    liveness signal must exist BEFORE the awaiting is cleared, which is why
    this is always called through _clear_awaiting_resumable.

    Best-effort: a task that cannot be marked is no worse off than before.
    """
    try:
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / _HUMAN_RESUME_MARKER).write_text(str(time.time()))
    except OSError as exc:
        logger.warning("human-resume marker not written for %s: %r", task_dir, exc)


def _clear_awaiting_resumable(task, tasks_dir: Path, *, new_status: str = "active") -> None:
    """clear_awaiting, with the liveness mark written FIRST.

    The order is the fix, so it is enforced here rather than trusted to six
    call sites (approve_subtask, approve_subtasks_batch, resolve_gate,
    override_blocked_review, override_blocked_review_task,
    resolve_subtask_timeout_cap). Every path that hands a parked task back to
    the engine goes through this function — a new gate kind added later
    inherits the fix instead of re-discovering the bug.
    """
    from okuro.orchestrator.state import clear_awaiting

    _mark_human_resume(Path(tasks_dir) / task.id)
    clear_awaiting(task, tasks_dir, new_status=new_status)


def _daemon_respawn_exhausted(task_id: str, base_dir: Path, task_data: dict) -> bool:
    """True when the GET path may end this orphan (see _daemon_respawn_state)."""
    return _daemon_respawn_state(task_id, base_dir, task_data) != "deferring"


def _daemon_respawn_state(task_id: str, base_dir: Path, task_data: dict) -> str:
    """Has the daemon engine-reconciler spent its respawn budget for this orphan?

    B8 — three answers, because the halt they lead to differs: ``deferring``
    (the daemon is on it, write nothing), ``exhausted`` (it restarted the run
    RESTART_BUDGET times at this progress point — halted, not restarted by
    itself) and ``daemon_down`` (no daemon has engaged and the engine is dead
    past the grace window — halted as a crash, which the daemon restarts once
    it is back).

    Single-controller liveness. The daemon engine-reconciler
    (``okuro.daemon._handlers.reconcile_orphaned_engines``, cron ``*/2m``)
    OWNS respawn of transient orphans (pending/active/planning with a dead
    engine). The GET-path reconciler force-halting such an orphan on a casual
    page load previously RACED that healer and won — flipping the task to
    terminal ``halted``, which the daemon then refuses to resume
    (``halted`` ∉ ``_RECONCILE_RESUMABLE``), wedging the task forever
    (continuation-halt bug, task-20260618-175644).

    So the GET path DEFERS terminalization to the daemon and only halts when
    the daemon has provably finished trying:
      * ``attempts >= MAX`` for the CURRENT progress signature (it respawned
        repeatedly with no new completed subtask and gave up), OR
      * no backoff file AND the engine has been dead past the grace window
        (daemon disabled/down — don't strand the task ``active`` invisibly).

    Best-effort: a read error => not exhausted => keep deferring, EXCEPT the
    no-file + stale/absent-heartbeat fallback so a dead daemon can't strand
    the task.
    """
    import json as _json
    import time as _time

    task_dir = base_dir / task_id

    # A human resolved a gate moments ago and a respawn is in flight. Checked
    # BEFORE the backoff branch, not folded into the mtime set below, because
    # an Override that resets nothing leaves the progress signature unchanged
    # — so a stale exhausted .reconcile.json would still return True and halt
    # the very task the user just unblocked. See _mark_human_resume.
    try:
        resumed_age = _time.time() - (task_dir / _HUMAN_RESUME_MARKER).stat().st_mtime
        if resumed_age <= _HUMAN_RESUME_GRACE_S:
            return "deferring"
    except OSError:
        pass

    backoff = task_dir / ".reconcile.json"
    if not backoff.is_file():
        # Daemon hasn't engaged. Use the FRESHEST sign of spawn/life, NOT
        # heartbeat-absence. A cold-starting engine (heavy in-process embed-model
        # init, ~15-30s) has written its launcher + pid but not yet a heartbeat;
        # halting on "no heartbeat" force-kills a healthy engine mid-init
        # (continuation cold-start wedge, found LIVE 2026-06-19). Defer until
        # the freshest of {heartbeat, pid, launcher} mtime is older than the
        # grace window; only then is it really dead with no daemon to heal it.
        newest = 0.0
        for fn in (".heartbeat", ".orchestrator.pid", ".launcher.sh"):
            try:
                newest = max(newest, (task_dir / fn).stat().st_mtime)
            except OSError:
                pass
        if newest == 0.0:
            return "daemon_down"  # no signal of life at all -> don't defer forever
        return ("daemon_down" if (_time.time() - newest) > _DAEMON_RECONCILE_GRACE_S
                else "deferring")

    try:
        state = _json.loads(backoff.read_text()) or {}
    except (OSError, ValueError):
        return "deferring"
    if int(state.get("attempts", 0) or 0) < _DAEMON_RECONCILE_MAX_ATTEMPTS:
        return "deferring"
    # Exhaustion counts only against the signature it was recorded for. If the
    # task advanced since, the daemon resets the counter and keeps trying, so
    # keep deferring. One signature definition: lifecycle.progress_sig (the
    # daemon counts against the same one).
    from okuro.orchestrator.lifecycle import progress_sig

    status = str(task_data.get("status") or "").lower()
    return "exhausted" if state.get("sig") == progress_sig(task_dir, status) else "deferring"


def _reconcile_task_state(task_id: str, tasks_dir: Path | None = None) -> bool:
    """If task.yaml says active/planning but no orchestrator is alive, mark halted.

    Heals state divergence after abnormal exits the engine couldn't catch
    (SIGKILL, OOM, parent process gone). Three layers reconciled together:
      1. task.yaml.status:    active|planning → halted
      2. plan.yaml subtasks:  running|waiting_approval → halted
      3. OkuroThinker:        broadcasts idle so the status bar disappears

    Returns True when any layer was healed so callers refresh their cache.
    Idempotent — only writes when in a transient state with no live PID.

    Gate 2 §C1 — mutations route through the canonical writers
    (``set_task_status`` + ``update_subtask``) so the reconciler joins the
    same lock cohort + closed-schema discipline as every other writer.
    Pre-fix this function rewrote ``task.yaml`` and ``plan.yaml`` directly,
    bypassing ``update_subtask`` / ``update_node`` (no mirror to graph,
    no ``subtask_failed`` event) and racing the engine's task.yaml writes
    (D2 root).
    """
    from okuro.orchestrator.state import update_subtask as _update_subtask

    base_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
    task_yaml = base_dir / task_id / "task.yaml"
    if not task_yaml.exists():
        return False
    try:
        with open(task_yaml) as f:
            data = yload(f) or {}

        # Decouple the two layer checks. task.yaml may already be halted
        # (e.g. healed by a prior pass) while plan.yaml subtasks are still
        # stuck — happens when the previous reconciler only touched the
        # task-level file. Reconcile plan.yaml whenever orchestrator is
        # gone, independent of the task-level status.
        # R8 — the one engine-driven set (a dead 'deliberating' task was
        # never reconciled by any controller).
        from okuro.orchestrator.state import DRIVEN_STATUSES
        task_transient = data.get("status") in DRIVEN_STATUSES
        # A task parked in a clean escalation — waiting_user, or an `awaiting`
        # surface set (e.g. a blocked_review review-cap awaiting your override) —
        # LEGITIMATELY has no live engine: the engine sets the awaiting surface
        # then exits. That is not a crash. Healing it here force-halts the task
        # and relabels its parked subtask "failed — task halted before subtask
        # completed", which clobbers the real CAP/blocked_review reason and reads
        # as a failure. Leave escalated tasks alone — they're correctly parked.
        if data.get("status") == "waiting_user" or data.get("awaiting"):
            return False
        # C4 — canonical liveness probe (fresh heartbeat trumps one-shot PID).
        orch_alive = _is_orchestrator_running(task_id, tasks_dir=base_dir)
        if orch_alive:
            return False
        # Either layer needs healing → orchestrator is gone.
        healed_anything = False

        # Single-controller liveness: a transient orphan (active/planning with
        # a dead engine) belongs to the daemon engine-reconciler, which
        # respawns it every 2 min. Force-halting it + failing its subtasks here
        # on a casual GET races and DEFEATS that healer — the halt is terminal
        # and the daemon refuses to resume `halted` (continuation-halt bug,
        # task-20260618-175644). Defer until the daemon has exhausted its
        # respawn budget (or is provably down past the grace window).
        respawn = _daemon_respawn_state(task_id, base_dir, data) if task_transient else ""
        if task_transient and respawn == "deferring":
            return False

        if task_transient:
            # B8 (I02/I03) — the ONE crash door. It wrote `halted` with no
            # reason here, which no controller ever restarted. Now: the daemon
            # gave up at this progress point → engine_restarts_exhausted (the
            # owner continues it); the daemon is not running → engine_crash
            # (restarted once it is back). Locked, C8-coupled, parts in flight
            # reset with the halt error, `.exited` written.
            from okuro.orchestrator import lifecycle

            try:
                halted = lifecycle.halt_dead_engine(
                    task_id, base_dir, source="get_reconciler",
                    reason=(lifecycle.RESTARTS_EXHAUSTED if respawn == "exhausted"
                            else lifecycle.CRASH),
                    error="orchestrator process not found at GET time",
                    log_type="task_halted_reconciled")
                if halted is not None:
                    try:
                        broadcast_orchestrator_state("idle", "", task_id)
                    except Exception:
                        pass
                    logger.info(f"Task {task_id} state reconciled: active → halted "
                                f"({halted['halt_reason']}, "
                                f"{len(halted['subtasks_reset'])} subtask(s) reset)")
                    return True
            except Exception as exc:
                logger.warning(f"task.yaml reconcile via the crash door failed for {task_id}: {exc}")

        # Heal plan.yaml subtasks — without this the timeline shows the last
        # subtask still spinning even though the parent task is halted.
        # Subtask schema (validation.VALID_SUBTASK_STATUSES) doesn't allow
        # "halted" so we land on "failed" with an explanatory error. Phase
        # schema only allows pending|active|done — no terminal state fits,
        # so leave phase status alone (the per-subtask render is what users
        # see ticking).
        # C1 — every per-subtask reset goes through update_subtask so the
        # plan.yaml mutation is locked, the graph-node mirror runs, and
        # subtask_failed events emit. Pre-fix this loop wrote plan.yaml
        # directly and emitted no events.
        plan_yaml = base_dir / task_id / "plan.yaml"
        reset_count = 0
        if plan_yaml.exists():
            try:
                with open(plan_yaml) as f:
                    plan_data = yload(f) or {}
                stuck_subtask_ids: list[str] = []
                for phase in plan_data.get("phases") or []:
                    for st in phase.get("subtasks") or []:
                        # Match transient states AND `halted` (a previous
                        # reconciler version wrote that schema-invalid value;
                        # self-heal those entries on the next pass).
                        if st.get("status") in ("running", "waiting_approval", "halted"):
                            sid = st.get("id")
                            if sid:
                                stuck_subtask_ids.append(str(sid))
                for sid in stuck_subtask_ids:
                    try:
                        _update_subtask(
                            task_id, sid,
                            {
                                "status": "failed",
                                "error": "task halted before subtask completed",
                            },
                            base_dir,
                        )
                        reset_count += 1
                    except Exception as exc:
                        logger.warning(
                            f"plan.yaml reconcile of subtask {sid} failed for {task_id}: {exc}"
                        )
                if reset_count:
                    healed_anything = True
            except Exception as e:
                logger.warning(f"plan.yaml reconcile failed for {task_id}: {e}")

        if not healed_anything:
            # Nothing to heal in task.yaml or plan.yaml, but the orchestrator
            # is gone. Check if log.jsonl's latest orchestrator_state event
            # is stale ("running" / "thinking" / etc.) — if so, append an
            # idle event so server-restart hydration + WS snapshot replay
            # serve the correct terminal state. Without this, task-scoped
            # OkuroThinker widgets keep showing the last running label
            # forever for terminal tasks.
            log_path = base_dir / task_id / "log.jsonl"
            try:
                if log_path.exists():
                    latest_state = None
                    with open(log_path, "rb") as f:
                        f.seek(0, 2)
                        size = f.tell()
                        f.seek(max(0, size - 16384))
                        for line in reversed(f.read().decode(errors="ignore").splitlines()):
                            if not line or "orchestrator_state" not in line:
                                continue
                            try:
                                ev = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if ev.get("type") == "orchestrator_state":
                                latest_state = ev.get("state")
                                break
                    if latest_state and latest_state != "idle":
                        ts_now = datetime.utcnow().isoformat()
                        _append_task_log(log_path, {
                            "type": "orchestrator_state",
                            "state": "idle",
                            "label": "",
                            "ts": ts_now,
                        })
                        try:
                            broadcast_orchestrator_state("idle", "", task_id)
                        except Exception:
                            pass
                        logger.info(
                            f"Task {task_id}: orchestrator_state idle event appended "
                            f"(was '{latest_state}')"
                        )
                        return True
            except Exception as e:
                logger.debug(f"orchestrator_state stale-check failed for {task_id}: {e}")
            return False

        log_path = base_dir / task_id / "log.jsonl"
        ts_now = datetime.utcnow().isoformat()
        try:
            _append_task_log(log_path, {
                "type": "task_halted_reconciled",
                "ts": ts_now,
                "reason": "orchestrator process not found at GET time",
                "subtasks_reset": reset_count,
            })
            # Persist orchestrator_state=idle so on server restart
            # _hydrate_orchestrator_state_snapshot scans log.jsonls and
            # finds idle as the LATEST orchestrator_state event for this
            # task — without this, the snapshot replay keeps serving the
            # stale "running" label to every fresh /ws/activity client.
            _append_task_log(log_path, {
                "type": "orchestrator_state",
                "state": "idle",
                "label": "",
                "ts": ts_now,
            })
        except OSError:
            pass

        # Wake OkuroThinker — push an idle event so the status bar
        # transitions out of "running" / "thinking" / etc.
        try:
            broadcast_orchestrator_state("idle", "", task_id)
        except Exception as e:
            logger.debug(f"orchestrator_state idle broadcast failed: {e}")

        logger.info(
            f"Task {task_id} state reconciled: active → halted "
            f"(no orchestrator, {reset_count} subtask(s) reset)"
        )
        return True
    except Exception as e:
        logger.warning(f"Failed to reconcile {task_id} state: {e}")
        return False


_HEARTBEAT_FRESH_S = 30.0
_SPAWN_GRACE_S = 15.0
# Pure-mtime trust window inside the spawn grace. The engine writes
# .engine.lease within ~1s of entry (checked above), but the bash launcher's
# pre-exec window shows no okuro.orchestrator process in a cmdline scan. For
# the first few seconds after launcher.sh is written we trust the mtime alone
# (true boot). Beyond it, a fresh launcher with NO lease/heartbeat/pid AND no
# matching process means the spawn already died (crash/kill before .exited, or
# a manual launcher-bypassing run) — so we must NOT report "alive" and 409 a
# legitimate /resume.
_PROC_BOOT_WINDOW_S = 3.0


def _is_orchestrator_running(task_id: str, tasks_dir: Path | None = None) -> bool:
    """Three-signal liveness check for the engine subprocess.

    Reliable across the whole spawn → run → exit lifecycle. Order matters:

      1. ``.heartbeat`` mtime within _HEARTBEAT_FRESH_S
         Engine writes a fresh timestamp every loop iteration (~1 Hz, see
         engine.orchestrator_loop). Authoritative WHILE running. The most
         reliable signal because it survives PID-file-write races and
         psutil cmdline-masking on macOS launcher.sh wrappers.

      2. ``.orchestrator.pid`` exists AND the PID is alive
         For the brief window between PID-write and first heartbeat, or
         when --dry-run / non-loop paths skip heartbeat altogether.

      3. Spawn grace via ``.launcher.sh`` mtime < _SPAWN_GRACE_S
         spawn_orchestrator writes launcher.sh at t=0 then Popens it.
         The engine takes ~200 ms – 2 s to reach the loop and write its
         first heartbeat / pid file. Without this grace window, callers
         (reconciler, /continue 409-guard, /resume etc.) see "no PID,
         no heartbeat" and conclude the task is dead — racing the
         spawn AND causing duplicate orchestrators on retry-clicks.

      4. psutil cmdline scan (last resort)
         Misses on macOS launcher.sh path; kept for non-launcher
         supervision (systemd-run scope).

    Reads only — never writes.
    """
    base_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
    task_dir = base_dir / task_id
    if not task_dir.exists():
        return False

    # 0. Engine exit sentinel — set by `state.mark_engine_exited` on every
    # graceful return path (panel wait, capability gap, blocked review,
    # decision gate, done/failed/halted). When present AND newer than the
    # most recent spawn (launcher.sh), the engine is provably dead. Honors
    # this over the spawn-grace heuristic so the deliberate-loop's panel-
    # wait branch doesn't leave a 15-second window where the API thinks
    # the engine is still booting when it has cleanly exited.
    exited = task_dir / ".exited"
    launcher_for_exit = task_dir / ".launcher.sh"
    if exited.exists():
        try:
            exit_age = time.time() - exited.stat().st_mtime
            launch_age = (
                time.time() - launcher_for_exit.stat().st_mtime
                if launcher_for_exit.exists() else float("inf")
            )
            if exit_age < launch_age:
                return False
        except OSError:
            pass

    # 0c. Engine lease — the ONLY liveness signal continuously refreshed
    # across the entire lifecycle, including the pre-loop agentic decompose
    # window. In auto-execute mode the engine blocks on a multi-minute
    # bridge_invoke decompose BEFORE it writes .heartbeat / .orchestrator.pid
    # (those land in the work loop). Once the 15s spawn grace expires the
    # only positive signal left was the flaky psutil cmdline scan, so a
    # GET-triggered reconcile force-halted a live decompose (the
    # "normal mode never continues after decomposition" bug). The heartbeat
    # thread refreshes .engine.lease every 3s (TTL 15s, PID-validated) from
    # engine entry onward in BOTH modes — honoring it here closes the gap
    # for every present and future decompose-before-loop path.
    try:
        from okuro.orchestrator.engine import is_engine_lease_alive
        if is_engine_lease_alive(task_id, base_dir):
            return True
    except Exception:
        pass

    # 1. Fresh heartbeat → unambiguously alive.
    heartbeat = task_dir / ".heartbeat"
    if heartbeat.exists():
        try:
            age = time.time() - heartbeat.stat().st_mtime
            if age < _HEARTBEAT_FRESH_S:
                return True
            # Stale heartbeat = engine died; do NOT short-circuit return False
            # yet — fall through to PID check, which is authoritative if it
            # disagrees (engine could have just been throttled).
        except OSError:
            pass

    # 2. PID file present → process check is authoritative.
    pid_path = task_dir / ".orchestrator.pid"
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text().strip())
            # pid_exists, never signal 0: on Windows os.kill ends the engine it probes.
            from okuro.system.pid import pid_exists

            return pid_exists(pid)  # False: PID written but process is gone → genuinely dead
        except (ValueError, OSError):
            pass

    # 3. Spawn grace — launcher.sh just touched, engine not yet at the loop.
    launcher = task_dir / ".launcher.sh"
    if launcher.exists():
        try:
            age = time.time() - launcher.stat().st_mtime
            if age < _SPAWN_GRACE_S:
                # Within the true pre-exec boot window, the engine process
                # may not yet appear in a cmdline scan — trust the mtime.
                if age < _PROC_BOOT_WINDOW_S:
                    return True
                # Past the boot window with no lease/heartbeat/pid: only
                # alive if a matching engine process actually exists. A fresh
                # launcher mtime alone is NOT proof of life (the spawn may
                # have died without writing .exited) — avoid the false-positive
                # that 409s a legitimate /resume.
                for joined in _orchestrator_cmdlines_cached():
                    if task_id in joined:
                        return True
                return False
        except OSError:
            pass

    # 4. psutil last-resort cmdline scan (catches systemd-run scope path).
    # CACHED: active_roles calls this per task (~140×) on every dashboard poll;
    # an un-cached full process_iter+cmdline scan per call pegged the event
    # loop at ~88% CPU and starved SSE (flow draw 90s + batched). The scan
    # result changes slowly — reuse it for a few seconds.
    for joined in _orchestrator_cmdlines_cached():
        if task_id in joined:
            return True
    return False


_PROC_SCAN_CACHE: dict = {"ts": 0.0, "cmds": []}
_PROC_SCAN_TTL = 3.0


def _orchestrator_cmdlines_cached() -> list[str]:
    """Cached list of process cmdlines containing 'okuro.orchestrator'.

    One full psutil scan per :data:`_PROC_SCAN_TTL` seconds, shared across all
    ``_is_orchestrator_running`` calls (and the ~140-task active_roles loop)."""
    now = time.time()
    if now - _PROC_SCAN_CACHE["ts"] < _PROC_SCAN_TTL and _PROC_SCAN_CACHE["cmds"] is not None:
        return _PROC_SCAN_CACHE["cmds"]
    cmds: list[str] = []
    try:
        import psutil

        for proc in psutil.process_iter(["cmdline"]):
            try:
                cl = proc.info.get("cmdline") or []
                joined = " ".join(str(c) for c in cl)
                if "okuro.orchestrator" in joined:
                    cmds.append(joined)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except ImportError:
        pass
    _PROC_SCAN_CACHE["ts"] = now
    _PROC_SCAN_CACHE["cmds"] = cmds
    return cmds


# C4 — phantom-event filter.
#
# After the engine writes node_done for (task_id, subtask_id), no further
# events from a subagent process for that subtask should surface to
# consumers. Duplicate dispatches from a concurrent-engine race (LF1/LF2),
# kill-request grace windows, dispatcher 600 s watchdog timeouts, and
# claude-cli session keepalives all keep writing to .activity.jsonl long
# after the engine has moved on. EventWatcher consults is_phantom_event
# on every line and drops phantoms before they reach /ws clients.

_TERMINAL_NODE_EVENTS = frozenset({
    "node_done", "node_failed",
    "subtask_done", "subtask_failed", "subtask_failed_permanently",
    "subtask_skipped", "subtask_cascade_skipped",
    "subtask_cascade_skipped_fallback",
})

_TERMINAL_SUBTASK_STATUSES = frozenset({
    "done", "failed", "skipped", "superseded", "cascade_skipped",
})


def is_phantom_event(
    task_id: str,
    subtask_id: str,
    phantom_ts: str,
    *,
    tasks_dir: Path | None = None,
) -> bool:
    """Return True iff (task_id, subtask_id) is already terminal at the
    time phantom_ts was emitted.

    Two signals consulted, in priority order:
      1. log.jsonl carries a terminal event with ts < phantom_ts (the
         append-only log is the most precise origin).
      2. plan.yaml has the subtask in a terminal status — fallback for
         rotated logs and test fixtures that inject state directly via
         make_task (plan.yaml is the SoT for execution nodes per Gate 2 §C3).

    Closes D11 (phantom subagent emissions for up to 40 min after
    node_done) by giving the EventWatcher a single canonical authority on
    "is this line stale". Best-effort: I/O failure returns False
    (fail-open — FE absorbs one extra row rather than silently swallowing
    a real event).
    """
    base_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
    if not phantom_ts:
        return False

    log_path = base_dir / task_id / "log.jsonl"
    if log_path.exists():
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line or '"subtask_id"' not in line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("subtask_id") != subtask_id:
                        continue
                    etype = ev.get("type") or ev.get("event_type")
                    if etype not in _TERMINAL_NODE_EVENTS:
                        continue
                    ev_ts = ev.get("ts") or ""
                    if ev_ts and ev_ts < phantom_ts:
                        return True
        except OSError:
            pass

    plan_path = base_dir / task_id / "plan.yaml"
    if plan_path.exists():
        try:
            with open(plan_path) as f:
                plan_data = yload(f) or {}
            for phase in plan_data.get("phases") or []:
                for st in phase.get("subtasks") or []:
                    if st.get("id") != subtask_id:
                        continue
                    if st.get("status") in _TERMINAL_SUBTASK_STATUSES:
                        return True
        except Exception:
            pass

    return False


#: The halt a parked task receives when a human cancels it. Same
#: ``halt_reason`` the live-engine branch writes ("cancelled" — never
#: auto-resumed, unlike ``state.CRASH_HALT_REASON``); the "while parked"
#: detail rides on the event, because ``halt_reason`` is read by
#: ``state.is_resumable`` and must stay a closed vocabulary.
_PARKED_CANCEL_NOTE = "cancelled by user while parked"


def _halt_parked_task(task_id: str, tasks_dir: Path | None = None) -> dict | None:
    """Halt a task that is parked on a human and has no engine. Or say why not.

    THE HOLE THIS CLOSES. ``_cancel_task`` keyed the whole decision on
    ``_is_orchestrator_running``. A parked task has no engine BY DESIGN
    (``engine.park_engine_exit`` — park = engineless), so every cancel of one
    took the graceful branch, delegated to ``_reconcile_task_state``, which
    correctly refuses to touch a parked task, and answered
    ``{"status": "cancelled", "note": "process already stopped"}`` while the
    task stayed exactly where it was. Measured 2026-09-30 on
    task-rolestruct-…-a8514a (memory 2f9da81e). Liveness answered
    "is a process running"; the caller had asked "did the task stop".

    Returns the response payload when this function OWNS the outcome — the
    task was parked (or halted) and is now stopped, or it was already finished
    and nothing is left to stop. Returns ``None`` for the transient orphan,
    which the caller stops itself.

    B8 — the effects are the stop door's (``lifecycle.stop_task``), the same
    for every cancel branch: pending questions skipped through the canonical
    resolver (no ADR, nothing approved), the run's machine work stopped,
    parts in flight Stopped, ``stopped`` + ``halt_reason`` cancelled (C8 drops
    the awaiting), ``.exited``, one ``task_cancelled`` row. A parked part that
    is ``done`` and its phase's ``blocked_review`` are left alone — they are
    the record of why the task stopped.
    """
    from okuro.orchestrator import lifecycle
    from okuro.orchestrator.api.projection import stop_effect
    from okuro.orchestrator.state import TERMINAL_TASK_STATUSES, is_cancelled, is_parked_task

    base_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
    task_yaml = base_dir / task_id / "task.yaml"
    if not task_yaml.exists():
        return None
    try:
        with open(task_yaml) as f:
            data = yload(f) or {}
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    status = str(data.get("status") or "").strip()
    # B8 — a HALTED run is not over: a crashed one is restarted by the daemon
    # (engine_crash), any other one by the owner. Cancelling it answered
    # "already halted; nothing to stop" and the daemon restarted the run the
    # owner had just stopped. Only a finished or already-stopped run is a no-op.
    if (status in TERMINAL_TASK_STATUSES and status != "halted") or is_cancelled(data):
        # Truthful no-op for the task — but a closed run owns no machine work.
        jobs = lifecycle.stop_machine_work(task_id, base_dir, note="the task had already ended")
        return {
            "status": "noop",
            "task_id": task_id,
            "killed_pids": [],
            "halted": False,
            "gates_skipped": [],
            "machine_work_stopped": jobs,
            "effect": stop_effect(jobs, noop=True),
            "note": f"task is already {status}; nothing to stop",
        }

    if not (is_parked_task(data) or status == "halted"):
        return None

    summary = lifecycle.stop_task(task_id, base_dir, note=_PARKED_CANCEL_NOTE, parked=True)
    note = f"task was {status} with no engine; stopped — {_PARKED_CANCEL_NOTE}"
    if summary["gates_skipped"]:
        note += f"; {len(summary['gates_skipped'])} decision gate(s) skipped"
    if summary["gate_errors"]:
        note += f"; gate skip FAILED: {'; '.join(summary['gate_errors'])}"
    logger.info(f"Task {task_id} stopped from {status} (no engine)")
    return _cancel_answer(task_id, [], summary, note)


def _cancel_answer(task_id: str, killed_pids: list, summary: dict, note: str = "") -> dict:
    """RQ31 — the stop answer states its full effect: the run stopped, its
    questions skipped, and the machine work it stopped (words from the feed)."""
    from okuro.orchestrator.api.projection import stop_effect

    jobs = summary.get("jobs_stopped") or []
    out = {
        "status": "cancelled",
        "task_id": task_id,
        "killed_pids": list(killed_pids),
        # `halted` is on every answer this endpoint gives, so a caller never
        # infers a state change from the word "cancelled" (B4: the run is
        # `stopped`; the key keeps its old name for existing callers).
        "halted": True,
        "gates_skipped": summary.get("gates_skipped") or [],
        "gate_errors": summary.get("gate_errors") or [],
        "parts_stopped": summary.get("parts_stopped") or [],
        "machine_work_stopped": jobs,
        "effect": stop_effect(jobs),
    }
    if note:
        out["note"] = note
    return out


def _cancel_task(task_id: str) -> dict:
    """Cancel a running task by killing the orchestrator and its process tree."""
    import yaml as _yaml

    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    if not _is_orchestrator_running(task_id):
        # No live process. That is THREE different states, and this branch
        # used to collapse them into one answer:
        #   parked on a human  -> halt it (_halt_parked_task)
        #   already terminal   -> truthful no-op (_halt_parked_task)
        #   transient orphan   -> the reconciler below, which is what it is for
        owned = _halt_parked_task(task_id)
        if owned is not None:
            return owned
        # B8 — the transient orphan (an engine-driven status, no engine). This
        # delegated to the GET reconciler, which wrote `halted` (a crash the
        # daemon then RESTARTED) or nothing at all while the daemon was
        # deferring. A cancel is an owner stop: the stop door, like every
        # other branch.
        from okuro.orchestrator import lifecycle

        summary = lifecycle.stop_task(task_id, TASKS_DIR,
                                      note="cancelled by user; no engine was running")
        return _cancel_answer(task_id, [], summary, "process already stopped; task stopped")

    # Find orchestrator PID
    pid = None
    pid_path = task_dir / ".orchestrator.pid"
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text().strip())
            from okuro.system.pid import pid_exists

            if not pid_exists(pid):   # never signal 0: it kills on Windows
                pid = None
        except (ValueError, OSError):
            pass

    # Fallback: find via psutil
    if pid is None:
        try:
            import psutil
            for proc in psutil.process_iter(['pid', 'cmdline']):
                try:
                    cmdline = proc.info.get('cmdline') or []
                    if any('okuro.orchestrator' in str(c) for c in cmdline) and task_id in str(cmdline):
                        pid = proc.info['pid']
                        break
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except ImportError:
            pass

    if pid is None:
        raise HTTPException(500, f"Cannot find orchestrator process for {task_id}")

    # The run is closed BEFORE anything is killed: `.exited` (the launcher
    # ends its loop the instant the engine dies) and `stopped` + cancelled
    # (a respawn that slipped through is refused, no write reopens it). Then
    # the launcher AND the engine tree. Kill-first let the launcher respawn
    # the engine into the stop (task-20261012-104210, 2026-10-12).
    from okuro.orchestrator import lifecycle

    prior_status = lifecycle.claim_stop(task_id, TASKS_DIR)
    try:
        killed_pids = lifecycle.kill_engine(task_id, pid)
    except (ProcessLookupError, PermissionError, AttributeError, OSError) as e:
        raise HTTPException(500, f"Failed to kill orchestrator: {e}")

    if pid_path.exists():
        pid_path.unlink(missing_ok=True)

    # B8 (I04) — the stop door: questions skipped, the run's machine work
    # (okuro-job-* units) stopped — killing the engine tree never reached them —
    # parts in flight Stopped, `stopped` + halt_reason cancelled (B4, never
    # auto-resumed), `.exited`, one task_cancelled row.
    summary = lifecycle.stop_task(task_id, task_dir.parent, note="cancelled by user",
                                  killed_pids=killed_pids, prior_status=prior_status)
    logger.info(f"Task {task_id} cancelled (killed PIDs: {killed_pids}, "
                f"machine work stopped: {[j['job_id'] for j in summary['jobs_stopped']]})")
    return _cancel_answer(task_id, killed_pids, summary)


@app.post("/api/tasks/{task_id}/cancel")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def cancel_task(task_id: str):
    """Cancel a running task by killing the orchestrator and its children."""
    _validate_task_id(task_id)
    return _cancel_task(task_id)


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str, force: bool = Query(False)):
    """Delete a task and all its files. Use ?force=true to cancel a running task first."""
    _validate_task_id(task_id)
    task_dir = (TASKS_DIR / task_id).resolve()
    if not str(task_dir).startswith(str(TASKS_DIR.resolve())):
        raise HTTPException(400, "Path traversal detected")
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    if _is_orchestrator_running(task_id):
        if not force:
            raise HTTPException(409, f"Task {task_id} is currently running. Use ?force=true to cancel and delete.")
        _cancel_task(task_id)
        await asyncio.sleep(1)

    # B8 (I04) — a deleted run owns no machine work. A run parked on its job
    # has no engine, so the branch above never ran and the okuro-job-* unit
    # kept going for a task that no longer exists.
    from okuro.orchestrator import lifecycle

    jobs = await asyncio.to_thread(lifecycle.stop_machine_work, task_id, TASKS_DIR,
                                   note="the task was deleted")

    try:
        shutil.rmtree(task_dir)
    except Exception as e:
        raise HTTPException(500, f"Failed to delete task: {e}")

    logger.info(f"Task {task_id} deleted")
    return {"status": "deleted", "task_id": task_id, "machine_work_stopped": jobs}


@app.delete("/api/tasks/{task_id}/interventions/{intervention_id}")
async def delete_intervention_endpoint(task_id: str, intervention_id: str):
    """Delete a queued, not-yet-started continuation prompt.

    Only trailing continuations (no plan ever materialized — the
    "queued" state) are removable, and only while no orchestrator is
    alive for the task. The state-layer guards enforce the rest:
    the initial prompt and already-materialized continuations are
    rejected with 409.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    if _is_orchestrator_running(task_id):
        raise HTTPException(
            409,
            f"Task {task_id} has a running orchestrator; stop it before "
            "deleting a queued prompt.",
        )

    from okuro.orchestrator.state import delete_intervention

    lock = _get_spawn_lock(task_id)
    async with lock:
        try:
            removed = await asyncio.to_thread(
                delete_intervention, task_id, intervention_id, TASKS_DIR
            )
        except KeyError:
            raise HTTPException(
                404, f"Intervention {intervention_id} not found on {task_id}"
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    logger.info(f"Intervention {intervention_id} deleted from {task_id}")
    return {
        "status": "deleted",
        "task_id": task_id,
        "intervention_id": removed.id,
    }


@app.patch("/api/tasks/{task_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def rename_task(task_id: str, body: TaskRenameRequest):
    """Rename a task's description."""
    _validate_task_id(task_id)

    task_path = TASKS_DIR / task_id / "task.yaml"
    if not task_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    with open(task_path) as f:
        task_data = yload(f)

    old_description = task_data["description"]
    from okuro.orchestrator.state import update_task_fields
    update_task_fields(task_id, TASKS_DIR, {"description": body.description})

    log_path = TASKS_DIR / task_id / "log.jsonl"
    event = {
        "type": "task_renamed",
        "old_description": old_description[:200],
        "new_description": body.description[:200],
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    logger.info(f"Task {task_id} renamed")
    return {"status": "ok", "task_id": task_id, "description": body.description}


class TaskIntelligenceRequest(BaseModel):
    intelligence: str  # "" or "max"


@app.put("/api/tasks/{task_id}/intelligence")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def set_task_intelligence(task_id: str, body: TaskIntelligenceRequest):
    """Toggle intelligence level on a task."""
    _validate_task_id(task_id)
    if body.intelligence not in ("", "max"):
        raise HTTPException(400, "intelligence must be '' or 'max'")

    task_path = TASKS_DIR / task_id / "task.yaml"
    if not task_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    # R1 — the toggle re-derives what create derives from the same value:
    # intelligence=max arms decision gates, '' disarms them.
    from okuro.orchestrator.run_options import gates_for
    from okuro.orchestrator.state import update_task_fields
    set_, unset = {}, []
    (set_.__setitem__("intelligence", body.intelligence) if body.intelligence
     else unset.append("intelligence"))
    # O1 — lowering the level must not disarm a gate the bound workflow DRAWS.
    try:
        _wf_id = str((yload(task_path.read_text()) or {}).get("workflow_id") or "")
    except Exception:  # noqa: BLE001 — unreadable task.yaml: derive as before
        _wf_id = ""
    (set_.__setitem__("gates_enabled", True)
     if gates_for(body.intelligence, workflow_id=_wf_id)
     else unset.append("gates_enabled"))
    update_task_fields(task_id, TASKS_DIR, set_, unset=tuple(unset))

    log_path = TASKS_DIR / task_id / "log.jsonl"
    event = {
        "type": "intelligence_changed",
        "intelligence": body.intelligence,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    logger.info(f"Task {task_id} intelligence set to '{body.intelligence}'")
    return {"status": "ok", "task_id": task_id, "intelligence": body.intelligence}


class TaskAutoReplanRequest(BaseModel):
    auto_replan: bool


@app.put("/api/tasks/{task_id}/auto-replan")
# Sync `def` — no awaits (see set_task_intelligence).
def set_task_auto_replan(task_id: str, body: TaskAutoReplanRequest):
    """Re-plan primitive — what a valid re-plan of the remaining work does on
    this task: True = applied automatically (owner invariants still
    enforced), False = posed to the owner as a gate first. Takes effect at
    the next phase review."""
    _validate_task_id(task_id)
    task_path = TASKS_DIR / task_id / "task.yaml"
    if not task_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    from okuro.orchestrator.state import update_task_fields
    # Default True is the ABSENCE of the key (state._meta_payload).
    if body.auto_replan:
        update_task_fields(task_id, TASKS_DIR, {}, unset=("auto_replan",))
    else:
        update_task_fields(task_id, TASKS_DIR, {"auto_replan": False})
    _append_task_log(TASKS_DIR / task_id / "log.jsonl", {
        "type": "auto_replan_changed",
        "auto_replan": body.auto_replan,
        "ts": utc_now_naive().isoformat(),
    })
    return {"status": "ok", "task_id": task_id, "auto_replan": body.auto_replan}


class TaskProjectPathRequest(BaseModel):
    project_path: str  # absolute path or "" to clear


@app.put("/api/tasks/{task_id}/project-path")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def set_task_project_path(task_id: str, body: TaskProjectPathRequest):
    """Set the realized-project path that the preview proposer scans.

    Empty string clears the field. Non-empty values must point at an
    existing directory — invalid paths are rejected up front so the
    preview button never starts a build against a vanished workspace
    and the user gets immediate feedback rather than a cryptic recipe
    error 30 s later.

    Engine-side declarative writes (``engine._adopt_declared_project_path``
    on task finalize) are the primary source of project_path; this
    endpoint is the user-edit path the SPA picker uses when no path
    was declared (legacy tasks) or when the declared path is wrong.
    """
    _validate_task_id(task_id)
    task_path = TASKS_DIR / task_id / "task.yaml"
    if not task_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    raw = (body.project_path or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise HTTPException(400, "project_path must be an absolute path")
        if not candidate.exists() or not candidate.is_dir():
            raise HTTPException(400, f"project_path is not an existing directory: {candidate}")
        raw = str(candidate.resolve())

    # Drop the legacy negative-cache sentinel if present. The auto-
    # inference machinery that wrote it is gone; this just keeps
    # task.yaml clean for migrated tasks.
    from okuro.orchestrator.state import update_task_fields
    update_task_fields(
        task_id, TASKS_DIR, {"project_path": raw} if raw else {},
        unset=(("project_path_inferred_none",) if raw
               else ("project_path", "project_path_inferred_none")),
    )

    log_path = TASKS_DIR / task_id / "log.jsonl"
    event = {
        "type": "project_path_changed",
        "project_path": raw,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    logger.info(f"Task {task_id} project_path set to {raw!r}")
    return {"status": "ok", "task_id": task_id, "project_path": raw}


@app.get("/api/tasks/{task_id}/project-path/suggestions")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_project_path_suggestions(task_id: str, top_n: int = 3):
    """Return ranked candidate ``project_path`` values for a task.

    Backs the SPA's project-path picker for legacy tasks (or any task
    whose subagents did not declare ``brief['project_path']``). The
    candidates come from mining ``plan.yaml`` + ``.activity.jsonl`` +
    the user's task description; each carries hits + build_markers +
    has_git so the UI can render an informed pick. NEVER auto-applied —
    the user picks via PUT /api/tasks/{id}/project-path.

    Returns ``{"suggestions": [...]}`` (always a list, possibly empty
    for research-only tasks where no realized project exists).
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    from okuro.orchestrator.preview import suggest_project_paths
    bounded = max(1, min(int(top_n), 10))
    suggestions = suggest_project_paths(task_dir, top_n=bounded)
    return {"suggestions": suggestions}


class SubtaskModelOverrideRequest(BaseModel):
    model: str  # a model exposed by the active CLI's tier_map, or a tier name


@app.patch("/api/tasks/{task_id}/subtasks/{subtask_id}/model")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def set_subtask_model_override(task_id: str, subtask_id: str, body: SubtaskModelOverrideRequest):
    """Override the model for a pending subtask.

    Provider-agnostic: the model must be one the ACTIVE CLI exposes (a value in
    its config tier_map) or a tier name (fast|standard|strategic) — NOT a
    claude-only allowlist, so gemini/codex models are accepted too.
    """
    _validate_task_id(task_id)
    _model = (body.model or "").strip()
    if not _model:
        raise HTTPException(400, "model is required")
    _valid: set = set()
    try:
        from okuro.orchestrator.config import load_config
        _cfg = load_config()
        _cli = getattr(_cfg, "cli_default", "") or ""
        _tool = (getattr(_cfg, "cli_tools", {}) or {}).get(_cli)
        _valid = {v for v in (getattr(_tool, "tier_map", {}) or {}).values() if v}
    except Exception:
        _valid = set()
    _valid |= {"fast", "standard", "strategic"}
    if _model not in _valid:
        raise HTTPException(
            400, f"model {_model!r} not available for the active CLI — choose one of {sorted(_valid)}"
        )
    body.model = _model

    import yaml as _yaml
    plan_path = TASKS_DIR / task_id / "plan.yaml"
    if not plan_path.exists():
        raise HTTPException(404, f"Task {task_id} has no plan")

    with open(plan_path) as f:
        plan_data = yload(f)

    found = False
    for phase in plan_data.get("phases", []):
        for st in phase.get("subtasks", []):
            if st.get("id") == subtask_id:
                if st.get("status", "pending") != "pending":
                    raise HTTPException(409, f"Subtask {subtask_id} is {st.get('status')} — can only override pending subtasks")
                st["model_override"] = body.model
                found = True
                break
        if found:
            break

    if not found:
        raise HTTPException(404, f"Subtask {subtask_id} not found in task {task_id}")

    with open(plan_path, "w") as f:
        _yaml.dump(plan_data, f, default_flow_style=False)

    log_path = TASKS_DIR / task_id / "log.jsonl"
    event = {
        "type": "model_override",
        "subtask_id": subtask_id,
        "model": body.model,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    logger.info(f"Task {task_id} subtask {subtask_id} model override set to '{body.model}'")
    return {"status": "ok", "task_id": task_id, "subtask_id": subtask_id, "model": body.model}


@app.get("/api/tasks")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def list_tasks(
    status: str | None = Query(None, description="Filter by status"),
    limit: int = Query(50, ge=1, le=200),
):
    """List all tasks, optionally filtered by status.

    Reconciles transient-state tasks first so abandoned-active tasks roll
    over to halted instead of haunting the list.
    """
    tasks = list_all_tasks(TASKS_DIR)
    reconciled = False
    for t in tasks:
        if t.status in ("active", "planning") and _reconcile_task_state(t.id):
            reconciled = True
    if reconciled:
        tasks = list_all_tasks(TASKS_DIR)
    if status:
        tasks = [t for t in tasks if t.status == status]
    return {"tasks": [t.model_dump() for t in tasks[:limit]], "total": len(tasks)}


@app.get("/api/tasks/{task_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task(task_id: str):
    """Get detailed task information."""
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _reconcile_task_state(task_id)
    detail = read_task_detail(task_dir)
    if not detail:
        raise HTTPException(404, f"Could not read task {task_id}")
    return detail.model_dump()


@app.get("/api/tasks/{task_id}/state")
def get_task_state_endpoint(task_id: str):
    """Get real-time task state for UI display.

    Sync `def`: _reconcile_task_state + read_task_state are blocking I/O
    (yaml + file stats + _is_orchestrator_running), polled per-task every
    cycle. Kept off the event loop (threadpool) so it can't starve /mcp/v1.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _reconcile_task_state(task_id)
    state = read_task_state(task_dir)
    if not state:
        raise HTTPException(404, f"Could not read state for {task_id}")
    return state.model_dump()


@app.get("/api/tasks/{task_id}/snapshot")
def get_task_snapshot(task_id: str):
    """Canonical task snapshot — single SoT for the FE.

    Sync `def`: blocking read path (plan/task yaml + derivation), polled
    per-task every cycle. Runs in the threadpool so the event loop stays
    free for the inline /mcp/v1 mount subagents depend on.

    Replaces the constellation of polling endpoints (taskState, gates,
    awaiting, capabilityGap, positions, discussion, graph) that the FE
    composed with up to 5 s cross-slice skew. See
    docs/audit-2026-05-26/02-frontend-state-audit.md §6.

    Step 1 of the canonical-state migration. Steps 2-5 add color_class +
    label + parallel-phase layout signals + WS patch stream subscription.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _reconcile_task_state(task_id)
    try:
        snap = read_task_snapshot(task_dir)
    except Exception as exc:  # noqa: BLE001
        # B6 / C05 — a task whose saved state cannot be read says why
        # instead of a bare 500 that leaves the page "Loading task..."
        # forever (RQ21). 422 + a projection the page can render.
        from okuro.orchestrator.api.projection import unreadable_projection

        logger.warning("snapshot unreadable for %s: %r", task_id, exc)
        raise HTTPException(422, {"task_id": task_id, "cannot_open": True,
                                  "projection": unreadable_projection(task_id, repr(exc))})
    if snap is None:
        raise HTTPException(404, f"Could not read snapshot for {task_id}")
    return snap


@app.get("/api/tasks/{task_id}/awaiting")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_awaiting(task_id: str):
    """Return the awaiting block (or null) — what user input the engine is
    blocked on. Cheap and stable; safe to poll from the UI to drive the
    foreground call-to-action card on every task page.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    task_yaml = task_dir / "task.yaml"
    if not task_yaml.exists():
        return {"task_id": task_id, "awaiting": None}
    try:
        with open(task_yaml) as f:
            td = yload(f) or {}
    except Exception as exc:
        raise HTTPException(500, f"Failed to read task.yaml: {exc}")
    aw = td.get("awaiting")
    if not isinstance(aw, dict) or not aw.get("kind"):
        return {"task_id": task_id, "status": td.get("status", ""), "awaiting": None}
    # The stored payload is frozen at park time; the owner's page words its
    # question at read time. Every reader of this route (orchestrator_inspect
    # view=awaiting) also gets that question (projection.waiting_question).
    from okuro.orchestrator.api.projection import PAYLOAD_NOTE, waiting_question

    try:
        snap = read_task_snapshot(task_dir) or {}
        question = waiting_question(snap.get("projection") or {})
    except Exception as exc:  # noqa: BLE001 — the payload still answers
        logger.warning("awaiting %s: the page's question could not be read: %r", task_id, exc)
        question = None
    return {
        "task_id": task_id,
        "status": td.get("status", ""),
        "awaiting": {
            "kind": str(aw.get("kind", "")),
            "message": str(aw.get("message", "")),
            "endpoint": str(aw.get("endpoint", "")),
            "method": str(aw.get("method", "POST")),
            "payload": dict(aw.get("payload") or {}),
            "since": str(aw.get("since", "")),
        },
        "question": question,
        "payload_note": PAYLOAD_NOTE,
    }


class RefreshAwaitingRequest(BaseModel):
    """``reset_since`` restarts the "waiting N min" clock. Default False —
    re-wording a card does not restart the wait, and P2.2's TTL staleness
    reads ``since``. Pass True only for a genuine re-park."""
    reset_since: bool = False


@app.post("/api/tasks/{task_id}/awaiting/refresh")
# Sync `def`: this body has ZERO awaits — see the note on get_task_awaiting.
def refresh_task_awaiting(task_id: str, body: RefreshAwaitingRequest | None = None):
    """Re-author the open gate's card from the inputs it was built with (P2.4).

    Gate copy is frozen at park time and the park is engineless, so a card
    written by older copy sits on screen until the user answers it. Every
    wording fix in this plan therefore reached new gates only — never the
    ones a person was actually looking at. This is the correction path: it
    changes what the card SAYS, never what it means or what answering it
    does. Kind, endpoint, method and options all come back identical; only
    the rendered text is re-derived.

    409 rather than 404 when nothing is open: the task exists, the request
    just does not apply to its current state.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    from okuro.orchestrator.state import (
        load_task as _load_task,
        refresh_awaiting_presentation,
    )

    task = _load_task(task_id, TASKS_DIR)
    if getattr(task, "awaiting", None) is None:
        raise HTTPException(409, f"Task {task_id} has no open gate to refresh")

    result = refresh_awaiting_presentation(
        task, TASKS_DIR, reset_since=bool(body and body.reset_since),
    )
    if not result.get("rebuilt"):
        # Not an error: an old gate that predates `source` is a legitimate
        # state, and the honest answer is "this one cannot be re-authored"
        # rather than a guessed rebuild or a 500.
        return {"task_id": task_id, "refreshed": False, "reason": result.get("reason", "")}

    reloaded = _load_task(task_id, TASKS_DIR)
    return {
        "task_id": task_id,
        "refreshed": True,
        "changed": bool(result.get("changed")),
        "since": getattr(reloaded.awaiting, "since", ""),
        "presentation": (reloaded.awaiting.payload or {}).get("presentation", {}),
    }


@app.get("/api/tasks/{task_id}/logs")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_logs(task_id: str, limit: int = Query(100, ge=1, le=1000)):
    """Get task execution log entries."""
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    logs = read_task_logs(task_dir, limit=limit)
    return {"task_id": task_id, "logs": [l.model_dump() for l in logs]}


@app.get("/api/tasks/{task_id}/artifacts")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_artifacts(task_id: str):
    """List task artifacts."""
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    artifacts = read_task_artifacts(task_dir)
    return {"task_id": task_id, "artifacts": [a.model_dump() for a in artifacts]}


@app.get("/api/tasks/{task_id}/deliveries")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_deliveries(task_id: str):
    """List Stream C deliveries (audience-adapted renders) for a task.

    Joins via artifact_id -> task_id since deliveries don't carry the
    task_id directly (they live alongside the artifact, the artifact is
    the task-tagged row). Body-free; call /api/deliveries/{id} for the
    rendered payload.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    try:
        from okuro.sense.artifacts import artifact_list
        from okuro.peer.delivery.store import delivery_list
    except Exception as exc:
        logger.warning("delivery API imports failed: %s", exc)
        return {"task_id": task_id, "deliveries": []}

    rows = artifact_list(task_id=task_id, limit=200)
    artifact_ids = [r.get("id") for r in rows if r.get("id")]
    deliveries: list[dict] = []
    for aid in artifact_ids:
        deliveries.extend(delivery_list(artifact_id=aid, limit=50))
    return {"task_id": task_id, "deliveries": deliveries}


@app.get("/api/deliveries/{delivery_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_delivery(delivery_id: str, include_blob: bool = False):
    """Fetch a single delivery row (with body) for ArtifactsViewer rendering.

    include_blob=true returns the binary payload (PPTX, audio); default
    omits it for cheap downloads.
    """
    try:
        from okuro.peer.delivery.store import delivery_get
        row = delivery_get(delivery_id, include_body=True, include_blob=include_blob)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, f"Delivery {delivery_id} not found")
    return row


_BRAIN_ARTIFACT_ID_RE = _re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def _content_disposition_inline(filename: str) -> str:
    """RFC 5987 inline disposition that survives non-ASCII filenames.

    HTTP headers are latin-1 only; subagent titles routinely contain
    em-dashes, German umlauts, etc. A naive ``filename="<title>"`` raises
    UnicodeEncodeError inside Starlette and the response 500s — the body
    never reaches the browser, so the preview panel renders as empty
    even though the artifact body is fully populated. RFC 5987's
    ``filename*=UTF-8''<percent-encoded>`` is the standard escape; we
    keep an ASCII ``filename=`` fallback (with non-ASCII stripped) for
    legacy clients.
    """
    import urllib.parse
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii") or "artifact"
    encoded = urllib.parse.quote(filename, safe="")
    return f"inline; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


@app.get("/api/tours")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def list_tours(project: str | None = None, limit: int = 20):
    """Return recent code-tour artifacts with their parsed bodies.

    Tours are stored as ``kind=report`` artifacts whose title starts with
    ``"tour: "`` (artifact schema only allows evidence/plan/report — see
    sense/artifacts.py). The tour-builder role enforces this prefix.
    Body is JSON; we parse it server-side so the client only sees
    structured TourBody objects.
    """
    import json as _json

    try:
        from okuro.sense.artifacts import artifact_list, artifact_get
    except Exception as exc:
        logger.warning("tours API imports failed: %s", exc)
        return {"tours": []}

    # Over-fetch reports, then filter to tour-prefixed titles. Plain reports
    # outnumber tours; the limit is what the caller cares about post-filter.
    rows = artifact_list(kind="report", project=project, limit=limit * 5)
    tours: list[dict] = []
    for row in rows:
        title = row.get("title") or ""
        if not title.lower().startswith("tour:"):
            continue
        full = artifact_get(row["id"], include_body=True)
        if not full or not full.get("body"):
            continue
        try:
            body = _json.loads(full["body"])
        except (ValueError, TypeError):
            continue
        if not isinstance(body, dict) or not isinstance(body.get("steps"), list):
            continue
        tours.append({
            "id": full["id"],
            "title": full.get("title") or body.get("project") or "tour",
            "created_at": full.get("created_at"),
            "project": full.get("project"),
            "body": body,
        })
        if len(tours) >= limit:
            break
    return {"tours": tours}


@app.get("/api/tasks/{task_id}/artifacts/{artifact_name}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_artifact_content(task_id: str, artifact_name: str):
    """Serve an artifact for inline rendering.

    Two storage backends:
      * Brain — ``artifact_name`` is a UUID; body comes from the
        artifacts table via ``artifact_get``. Stream B reports go here.
      * Disk — ``artifact_name`` is a filename under
        tasks/{id}/artifacts/. Used for binaries / screenshots / .stdout
        fallbacks the dispatcher does not route through artifact_write.

    Images / video / audio / PDF stream as binary with the correct
    Content-Type so the browser can render them natively via <img>/<video>
    /<iframe>. Markdown and other text types stream as text/* with a UTF-8
    charset so the frontend can still fetch as text when it chooses.
    """
    _validate_task_id(task_id)

    # Brain path — artifact_name is a UUID and resolves to a brain row
    # tagged with this task_id. Reject cross-task fetches so a leaked id
    # cannot read another task's artifact through this endpoint.
    if _BRAIN_ARTIFACT_ID_RE.match(artifact_name):
        try:
            from okuro.sense.artifacts import artifact_get
            row = artifact_get(artifact_name, include_body=True)
        except Exception:
            row = None
        if row is None:
            raise HTTPException(404, f"Artifact {artifact_name} not found")
        if row.get("task_id") and row.get("task_id") != task_id:
            raise HTTPException(404, f"Artifact {artifact_name} not found in task {task_id}")
        body = row.get("body") or ""
        media_type = row.get("media_type") or "text/markdown"
        if media_type.startswith("text/") and "charset" not in media_type:
            media_type = f"{media_type}; charset=utf-8"
        title = row.get("title") or artifact_name
        return Response(
            content=body if isinstance(body, str) else str(body),
            media_type=media_type,
            headers={"Content-Disposition": _content_disposition_inline(title)},
        )

    artifact_path = _validate_artifact_name(artifact_name, task_id)
    if not artifact_path.exists():
        raise HTTPException(404, f"Artifact {artifact_name} not found")

    import mimetypes
    guessed, _ = mimetypes.guess_type(artifact_path.name)
    media_type = guessed or "application/octet-stream"

    # Ensure text formats advertise utf-8 so the browser/ReactMarkdown
    # doesn't mis-decode non-ASCII content.
    if media_type.startswith("text/") and "charset" not in media_type:
        media_type = f"{media_type}; charset=utf-8"

    # "inline" lets the browser render rather than forcing a download.
    return FileResponse(
        artifact_path,
        media_type=media_type,
        headers={"Content-Disposition": _content_disposition_inline(artifact_path.name)},
    )


@app.get("/api/tasks/{task_id}/activity")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_activity(task_id: str, limit: int = Query(20000, ge=1, le=50000)):
    """Get recent agent activity events (for HUD reconnection).

    Default + cap raised in 2026-04 — long-running orchestrations (60+ subtasks,
    4k+ events) were silently truncated to the last 500 events, which made
    every subtask earlier than the last few render as "no activity" in the
    feed when selected. Cap holds raw response under ~10 MB at typical event
    sizes; pagination is the next step if real tasks ever exceed that.
    """
    _validate_task_id(task_id)
    activity_path = TASKS_DIR / task_id / ".activity.jsonl"
    if not activity_path.exists():
        return {"task_id": task_id, "events": []}
    events = []
    try:
        with open(activity_path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except Exception:
        pass
    return {"task_id": task_id, "events": events[-limit:]}


@app.get("/api/tasks/{task_id}/review")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_task_review(task_id: str, limit: int = Query(50, ge=1, le=500)):
    """Structured M3 review history from the authoritative ``task_events`` store.

    The activity feed (``.activity.jsonl``) is a lossy, best-effort streaming
    surface — if the reviewer's emit helpers resolve the wrong tasks_dir the
    rows silently vanish and the user is left with "reviewing…" and no outcome.
    This serves the durable ``verdict`` events (VerdictBody: verdict, det
    counts, load_bearing_critic_findings with file/line/summary, scorer_rubric,
    short_circuited) for EVERY verdict — not just the blocked_review case the
    BlockerCard already renders. Newest verdict last (seq ASC), one per review
    pass. Best-effort: a missing table / import error returns an empty list
    rather than 500-ing the task view.
    """
    _validate_task_id(task_id)
    try:
        from okuro.sense.task_events import list_events
        verdicts = list_events(task_id=task_id, event_type="verdict", limit=limit)
    except Exception:
        verdicts = []
    return {"task_id": task_id, "verdicts": verdicts}


def _review_max_attempts() -> int:
    """The review round budget, from the single place that defines it."""
    try:
        from okuro.orchestrator.api.state_reader import _REVIEW_MAX_ATTEMPTS
        return int(_REVIEW_MAX_ATTEMPTS)
    except Exception:
        return 5


@app.get("/api/tasks/{task_id}/review-rounds")
# Sync `def`: this body has ZERO awaits — see the note on get_task_review.
def get_task_review_rounds(task_id: str, limit: int = Query(500, ge=1, le=2000)):
    """Per-subtask, per-ROUND review history (ROCK-SOLID v5 P3.9).

    The plan expected this to come from the already-emitted log rows
    (review_started / critic_finding / scorer_decision / verdict_published /
    review_complete_event). It cannot: those carry ``phase_id`` only —
    reviewer/pipeline.py's ``_emit_log_event`` adds nothing beyond the fields
    passed, and the durable ``verdict`` events are filed under a SYNTHETIC
    ``reviewer-phase-N`` subtask id. Neither can key a per-subtask timeline.

    ``convergence_telemetry`` can, and already does: one row per (subtask,
    attempt) carrying verdict, findings counts, the loop-control reason, and —
    since this plan's own P0.5 — ``stage_timings`` (queue_wait / deterministic
    / critic / scorer). ``state_reader`` already reads these rows and keeps
    only the LATEST attempt for the tile badge; this returns the history it
    discards.

    Grouped by subtask, rounds ascending, so a 30 ms deterministic round and a
    4-minute LLM round leave the same shaped trace — the plan's requirement
    that a fast round still be visible.

    Best-effort: a missing table or import error returns an empty map rather
    than 500-ing the task view.
    """
    _validate_task_id(task_id)
    try:
        from okuro.sense.task_events import list_events
        rows = list_events(
            task_id=task_id, event_type="convergence_telemetry", limit=limit,
        )
    except Exception:
        rows = []

    by_subtask: dict[str, list[dict]] = {}
    for ev in rows:
        body = ev.get("body") or {}
        sid = str(body.get("subtask_id") or "")
        if not sid:
            continue
        timings = body.get("stage_timings") or {}
        by_subtask.setdefault(sid, []).append({
            "attempt": int(body.get("attempt") or 0),
            "verdict": str(body.get("verdict") or ""),
            "findings_count": int(body.get("findings_count") or 0),
            "open_findings": int(body.get("open_findings") or 0),
            "resolved_findings": int(body.get("resolved_findings") or 0),
            # WHY the round ended when the verdict alone does not say it
            # (converged / budget exhausted). Empty for an ordinary round.
            "reason": str(body.get("reason") or ""),
            "artifact_id": str(body.get("artifact_id") or ""),
            "ts": str(body.get("ts") or ""),
            "stage_timings": {
                k: timings.get(k)
                for k in ("queue_wait_s", "deterministic_s", "critic_s", "scorer_s")
                if timings.get(k) is not None
            },
        })

    # Ascending by round. A duplicate attempt number (a re-publish) keeps both
    # rather than being silently deduped — losing a row here would understate
    # how much reviewing actually happened, which is the opposite of the point.
    for sid in by_subtask:
        by_subtask[sid].sort(key=lambda r: (r["attempt"], r["ts"]))

    return {
        "task_id": task_id,
        # One budget, defined where the tile badge already reads it, so the
        # timeline and the badge can never disagree about M in "round N of M".
        "max_attempts": _review_max_attempts(),
        "subtasks": by_subtask,
    }


@app.post("/api/tasks/{task_id}/suggest")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def generate_suggestion(task_id: str):
    """Generate continuation suggestions via the workforce-reviewer role.

    Uses the same generator as the engine's completion hook — one prompt,
    one schema, one set of bugs. The role owns the prompt + output contract
    (the `workforce-reviewer` row in the roles table); tune there, no code
    change needed.
    """
    _validate_task_id(task_id)
    if not _rate_limiter.check("llm_calls", max_calls=5, window_seconds=60):
        raise HTTPException(429, "Rate limited — max 5 LLM suggestion calls per minute")
    task_dir = TASKS_DIR / task_id
    task_yaml = task_dir / "task.yaml"
    if not task_yaml.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    import yaml as _yaml
    try:
        with open(task_yaml) as f:
            task_data = yload(f)
    except Exception as e:
        raise HTTPException(500, f"Failed to read task: {e}")

    if task_data.get("status") != "done":
        raise HTTPException(400, "Task is not done")

    try:
        from okuro.orchestrator.config import load_config
        from okuro.orchestrator.suggestions import (
            generate_continuation_suggestions,
        )
        config = load_config(OKURO_ROOT / "config.yaml")
    except Exception as e:
        raise HTTPException(500, f"Config load failed: {e}")

    artifacts_dir = task_dir / "artifacts"
    phases = task_data.get("phases") or []

    # Surface the long LLM call on the OkuroThinker widget so the user
    # sees immediate feedback after clicking "Suggest next steps".
    broadcast_orchestrator_state(
        state="generating",
        label="Generating 3 next steps…",
        task_id=task_id,
    )
    try:
        structured = generate_continuation_suggestions(
            task_id=task_id,
            task_description=task_data.get("description", "") or "",
            phase_count=len(phases),
            artifacts_dir=artifacts_dir,
            config=config,
        )
    finally:
        broadcast_orchestrator_state(
            state="idle",
            label="",
            task_id=task_id,
        )

    if not structured:
        raise HTTPException(502, "No suggestions generated — workforce-reviewer returned empty (check orchestrator logs)")

    # Persist alongside the existing completion-time shape so the state
    # reader and UI render consistently regardless of origin.
    # R7 — write only these two keys, locked and atomic. The old code dumped
    # the whole task.yaml it had read BEFORE the multi-second LLM call, so
    # anything written meanwhile (a status flip, a continuation) was erased.
    # Legacy single-string field kept for backward compat with old clients.
    from okuro.orchestrator.state import update_task_fields
    update_task_fields(task_id, task_yaml.parent.parent, {
        "continuation_suggestions": structured,
        "continuation_suggestion": structured[0]["suggestion_text"],
    })

    return {
        "task_id": task_id,
        "suggestion": structured[0]["suggestion_text"],
        "suggestions": structured,
    }


@app.post("/api/tasks/{task_id}/suggestions/{sugg_id}/spawn", status_code=202)
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def spawn_task_from_suggestion(task_id: str, sugg_id: str):
    """Promote a continuation suggestion into a real task in one click.

    Audit finding #24 — suggestions used to be passive text in
    ``task.yaml.continuation_suggestions[]``; the user had to copy-paste the
    text into a new task. This endpoint reads the named suggestion, spawns a
    new orchestrator with the suggestion text as the description, and inherits
    the parent's preferred_cli, required_roles, intelligence and
    auto_approve_risk so the new task starts pre-configured for the same
    operator profile.

    Returns 404 with the list of valid suggestion IDs when ``sugg_id`` is not
    found — caller can re-render the picker without another GET round-trip.
    """
    _validate_task_id(task_id)

    parent_dir = TASKS_DIR / task_id
    parent_yaml = parent_dir / "task.yaml"
    if not parent_yaml.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    try:
        with open(parent_yaml) as f:
            parent_data = yload(f) or {}
    except Exception as e:
        raise HTTPException(500, f"Failed to read parent task: {e}")

    suggestions = parent_data.get("continuation_suggestions") or []
    match = next((s for s in suggestions if s.get("id") == sugg_id), None)
    if not match:
        valid = [s.get("id") for s in suggestions if s.get("id")]
        raise HTTPException(
            404,
            f"Suggestion {sugg_id} not found in {task_id}. Valid IDs: {valid}",
        )

    # Compose the new task description: action verb prefix lifted from the
    # suggestion's category when present so the decomposer gets a clear
    # imperative ("Build X" / "Research Y" / "Validate Z" / "Followup on W").
    sugg_text = (match.get("suggestion_text") or "").strip()
    if not sugg_text:
        raise HTTPException(400, f"Suggestion {sugg_id} has no description")
    category = (match.get("category") or "followup").strip().lower()
    verb_map = {
        "build": "Build",
        "business": "Plan",
        "research": "Research",
        "validate": "Validate",
        "followup": "Follow up on",
    }
    verb = verb_map.get(category, "Follow up on")
    description = f"{verb}: {sugg_text}"

    # Inherit the parent's operator profile so the spawned task hits the same
    # CLI / roles / intelligence / approval ceiling without a second prompt —
    # and (B9) its safety keys: the same gates, invariants and auto_replan.
    # RunOptions.from_task_data names what is inherited and why the rest is not.
    from okuro.orchestrator.run_options import RunOptions

    new_task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    run_opts = RunOptions.from_task_data(parent_data, source=f"suggestion:{task_id}")
    cmd = run_opts.engine_argv(new_task_id, description)

    pid = spawn_orchestrator(cmd, new_task_id)
    if not pid:
        raise HTTPException(500, "Failed to spawn task orchestrator")

    logger.info(
        "Spawned task %s from suggestion %s of parent %s",
        new_task_id, sugg_id, task_id,
    )
    return {
        "status": "accepted",
        "task_id": new_task_id,
        "parent_task_id": task_id,
        "suggestion_id": sugg_id,
        "description": description,
        "pid": pid,
        "inherited": {
            "preferred_cli": run_opts.preferred_cli or None,
            "required_roles": list(run_opts.required_roles) or None,
            "intelligence": run_opts.intelligence or None,
            "auto_approve_risk": run_opts.auto_approve_risk,
            "gates_enabled": run_opts.gates(),
            "auto_replan": run_opts.auto_replan,
            "invariants": dict(run_opts.invariants),
        },
    }


@app.get("/api/capabilities")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def list_capabilities():
    """Return all capabilities in the registry."""
    try:
        from okuro.orchestrator.capabilities.registry import CapabilityRegistry
        registry = CapabilityRegistry(OKURO_ROOT / "capabilities.yaml")
        caps = [c.to_dict() for c in registry.all()]
        return {"capabilities": caps, "count": len(caps)}
    except Exception as e:
        raise HTTPException(500, f"Failed to load capabilities: {e}")


@app.get("/api/capabilities/{cap_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_capability(cap_id: str):
    """Return a single capability by ID."""
    try:
        from okuro.orchestrator.capabilities.registry import CapabilityRegistry
        registry = CapabilityRegistry(OKURO_ROOT / "capabilities.yaml")
        cap = registry.get(cap_id)
        if not cap:
            raise HTTPException(404, f"Capability {cap_id} not found")
        return cap.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Failed to load capability: {e}")


# Approval decision → resulting subtask status. "reject" maps to the
# engine's distinct decline branch (wait_for_approval handles "rejected"
# separately from "skipped"); "skip" is the non-destructive pass.
_APPROVAL_ACTIONS = {
    "approve": "approved",
    "skip": "skipped",
    "reject": "rejected",
}

# Approval decision → log event type. Derived from the status map so the two
# can never drift, and every value is registered in _STATE_CHANGE_EVENTS.
_APPROVAL_EVENT_TYPES = {
    action: f"approval_{status}" for action, status in _APPROVAL_ACTIONS.items()
}


class ApprovalRequest(BaseModel):
    subtask_id: str
    action: str  # "approve" | "skip" | "reject"


@app.post("/api/tasks/{task_id}/approve")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def approve_subtask(task_id: str, body: ApprovalRequest):
    """Approve, skip, or reject a subtask that is waiting for approval."""
    _validate_task_id(task_id)
    import yaml as _yaml

    task_dir = TASKS_DIR / task_id
    plan_path = task_dir / "plan.yaml"
    log_path = task_dir / "log.jsonl"

    if not plan_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "approve")  # F3 — closed tasks stay closed

    if body.action not in _APPROVAL_ACTIONS:
        raise HTTPException(
            400, "action must be 'approve', 'skip', or 'reject'"
        )

    with open(plan_path) as f:
        plan = yload(f)

    found = False
    for phase in plan.get("phases", []):
        for st in phase.get("subtasks", []):
            if st["id"] == body.subtask_id:
                if st["status"] != "waiting_approval":
                    raise HTTPException(
                        409,
                        f"Subtask {body.subtask_id} is '{st['status']}', not 'waiting_approval'"
                    )
                new_status = _APPROVAL_ACTIONS[body.action]
                st["status"] = new_status
                found = True
                break
        if found:
            break

    if not found:
        raise HTTPException(404, f"Subtask {body.subtask_id} not found")

    with open(plan_path, "w") as f:
        _yaml.dump(plan, f, default_flow_style=False)

    # Explicit map, not `action + "d"`: that f-string produced the malformed
    # "approval_skipd" / "approval_rejectd" for two of the three actions, and
    # an event type only reaches the FE if it matches _STATE_CHANGE_EVENTS
    # byte-for-byte.
    event = {
        "type": _APPROVAL_EVENT_TYPES[body.action],
        "subtask": body.subtask_id,
        "action": body.action,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    # Park = engineless: wait_for_approval now persists a ``subtask_approval``
    # awaiting + exits the engine instead of polling. Clear the awaiting and
    # respawn a fresh --resume engine that re-evaluates the resolved subtask.
    # Idempotent — _resume_engine_if_idle no-ops when an engine is alive (the
    # legacy poll path, if any engine is still running).
    pid = None
    try:
        from okuro.orchestrator.state import load_task as _load_task, clear_awaiting
        task_reloaded = _load_task(task_id, TASKS_DIR)
        if getattr(task_reloaded, "awaiting", None) is not None and \
                task_reloaded.awaiting.kind == "subtask_approval":
            _clear_awaiting_resumable(task_reloaded, TASKS_DIR, new_status="active")
        pid = _resume_engine_if_idle(task_id, task_dir)
    except Exception as exc:
        logger.warning("approve respawn skipped: %r", exc)

    logger.info(f"Subtask {body.subtask_id} in {task_id}: {body.action}d")
    return {
        "status": "ok", "subtask_id": body.subtask_id,
        "action": body.action, "engine_pid": pid,
    }


class BatchApprovalRequest(BaseModel):
    """Audit finding #23 — clear all pending approvals in one round-trip.

    Two modes (mutually exclusive — pick one per request):
      - approve_all: True/False — bulk approve or skip every subtask currently
        in waiting_approval state.
      - approvals: {subtask_id: "approve" | "skip"} — fine-grained per-subtask
        decisions. Subtasks not present in the dict are left as-is.
    """
    approve_all: Optional[bool] = None
    approvals: Optional[Dict[str, str]] = None


@app.post("/api/tasks/{task_id}/approve-batch")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def approve_subtasks_batch(task_id: str, body: BatchApprovalRequest):
    """Resolve every pending HIGH/MED approval for a task in one call.

    Audit #23 — previously each blocked subtask required its own POST
    /api/tasks/{id}/approve round-trip, so a 5-subtask plan with 3 HIGH-risk
    items took 3 user turns to clear. This endpoint writes all decisions to
    plan.yaml at once; the engine's wait_for_approval loop polls plan.yaml
    every 2s and finds its decision already set.

    Bearer auth is enforced by the global BearerAuthMiddleware on /api/*.
    """
    _validate_task_id(task_id)
    import yaml as _yaml

    task_dir = TASKS_DIR / task_id
    plan_path = task_dir / "plan.yaml"
    log_path = task_dir / "log.jsonl"

    if not plan_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "approve")  # F3 — closed tasks stay closed

    if body.approve_all is None and not body.approvals:
        raise HTTPException(400, "Provide either approve_all (bool) or approvals (dict)")
    if body.approve_all is not None and body.approvals:
        raise HTTPException(400, "approve_all and approvals are mutually exclusive — pick one")

    with open(plan_path) as f:
        plan = yload(f)

    cleared: list[dict[str, str]] = []
    unknown: list[str] = []

    if body.approve_all is not None:
        new_status = "approved" if body.approve_all else "skipped"
        action_label = "approve" if body.approve_all else "skip"
        for phase in plan.get("phases", []):
            for st in phase.get("subtasks", []):
                if st.get("status") == "waiting_approval":
                    st["status"] = new_status
                    cleared.append({"subtask_id": st["id"], "action": action_label})
    else:
        # Per-subtask mode. Validate every action up-front so a typo doesn't
        # leave the plan half-mutated.
        for sub_id, act in body.approvals.items():
            if act not in ("approve", "skip"):
                raise HTTPException(400, f"Action for {sub_id} must be 'approve' or 'skip', got {act!r}")

        # Build a quick lookup so we can report unknown ids back to the caller
        # instead of silently dropping them — matches the dispatcher's general
        # "fail loud, don't ghost-succeed" rule.
        all_ids = {st["id"] for ph in plan.get("phases", []) for st in ph.get("subtasks", [])}
        for sub_id in body.approvals:
            if sub_id not in all_ids:
                unknown.append(sub_id)
        if unknown:
            raise HTTPException(404, f"Unknown subtask_id(s): {unknown}")

        for phase in plan.get("phases", []):
            for st in phase.get("subtasks", []):
                if st["id"] in body.approvals and st.get("status") == "waiting_approval":
                    act = body.approvals[st["id"]]
                    new_status = "approved" if act == "approve" else "skipped"
                    st["status"] = new_status
                    cleared.append({"subtask_id": st["id"], "action": act})

    with open(plan_path, "w") as f:
        _yaml.dump(plan, f, default_flow_style=False)

    event = {
        "type": "approval_batch",
        "cleared": cleared,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    # Park = engineless: respawn a fresh --resume engine to consume the
    # resolved approvals (the parked engine exited rather than polling).
    pid = None
    try:
        from okuro.orchestrator.state import load_task as _load_task, clear_awaiting
        task_reloaded = _load_task(task_id, TASKS_DIR)
        if getattr(task_reloaded, "awaiting", None) is not None and \
                task_reloaded.awaiting.kind == "subtask_approval":
            _clear_awaiting_resumable(task_reloaded, TASKS_DIR, new_status="active")
        pid = _resume_engine_if_idle(task_id, task_dir)
    except Exception as exc:
        logger.warning("approve-batch respawn skipped: %r", exc)

    logger.info(f"Batch approval on {task_id}: cleared {len(cleared)} subtask(s)")
    return {
        "status": "ok", "task_id": task_id, "cleared": cleared,
        "count": len(cleared), "engine_pid": pid,
    }


# -- M1 Decision Gate Endpoints --


class GateQualifyRequest(BaseModel):
    """Body for PUT /api/tasks/{id}/gates/{gate_id}/qualify — the owner's
    rating and comment of one comparison of okuro's test (golive.qualify)."""
    recipe_id: str
    version: int
    key: str
    rating: str = ""
    comment: str = ""


class GateResolveRequest(BaseModel):
    """Body for POST /api/tasks/{id}/gates/{gate_id}/resolve.

    Exactly one of `selected_option_id` or `skipped=True` is required.
    F1: `skipped=True` on a gate with a stop option resolves AS that option
    (response status "stopped"); only the gate the run is waiting on can be
    answered (409 otherwise). `rationale` is optional and stored in the ADR + injected into the
    Locked Decisions block of every downstream subagent brief.
    """
    selected_option_id: Optional[str] = None
    rationale: Optional[str] = ""
    skipped: bool = False
    #: Levers W2 — with a keep answer: the owner's curation of the kept
    #: version's levers {keep|drop: [ids], rename|says: {id: text}}.
    levers: Optional[dict] = None
    #: O9 = A — with an "allow up to M GB more" answer: M (a positive number).
    amount_gb: Optional[float] = None
    #: Go-live per Recipe — the Recipe (and version) a live / improve / drop
    #: answer is about; omitted = the Recipe asked now.
    recipe_id: Optional[str] = None
    recipe_version: Optional[int] = None


@app.get("/api/tasks/{task_id}/gates")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def list_gates(task_id: str):
    """List every decision gate on a task with its current status."""
    _validate_task_id(task_id)
    from okuro.orchestrator import golive
    from okuro.orchestrator.gate_effects import (
        gate_levers_view, gate_recipe_view, gate_review_aid, stop_option,
    )
    from okuro.orchestrator.gate_identity import adrs_of
    from okuro.orchestrator.gate_subject import basis_moved, subject_info
    from okuro.orchestrator.state import REPLAN_GATE_PREFIX, current_decision_gate, load_task
    if not (TASKS_DIR / task_id).exists():
        raise HTTPException(404, f"Task {task_id} not found")
    task = load_task(task_id, TASKS_DIR)
    # F1 — the one gate an owner may answer now (the engine's own pick).
    cur = current_decision_gate(task)
    current_gate_id = cur[1].id if cur else ""
    gates = []
    for phase in task.phases:
        gate = getattr(phase, "decision_gate", None)
        if gate is None:
            continue
        # Who answered, from the decision record (the last ADR of THIS gate:
        # an id can name several gates of a re-planned task).
        _adr = (adrs_of(task, gate.id, phase.id) or [{}])[-1]
        _stop = stop_option(gate)
        _subject = (subject_info(gate.subject_artifact_id)
                    if gate.subject_artifact_id else {"title": "", "summary": ""})
        gates.append({
            "gate_id": gate.id,
            "phase_id": phase.id,
            "phase_name": phase.name,
            "status": gate.status,
            "prompt": gate.prompt,
            "options": [
                {
                    "id": o.id, "label": o.label, "description": o.description,
                    "pros": o.pros, "cons": o.cons, "risk": o.risk,
                    "recommended": o.recommended,
                    "effect": o.effect,
                    # Levers W2 — the option that moves live also curates
                    "sets_recipe_live": bool(getattr(o, "sets_recipe_live", False)),
                    # O9 = A — "gb": the answer carries the owner's number
                    "amount": str(getattr(o, "amount", "") or ""),
                }
                for o in gate.options
            ],
            # F1 — whether the run is waiting on THIS gate (only that one is
            # answerable), and what a skip does on it: "stop" (resolves as
            # skip_option_id) or "continue" (the gated step runs undecided).
            "current": cur is not None and cur[0] == phase.id,
            "skip_effect": "stop" if _stop is not None else "continue",
            "skip_option_id": _stop.id if _stop is not None else "",
            # B3 (D3=B) — a plan-change question has no Skip (the resolver
            # refuses one); every other question may be skipped.
            "skippable": not str(gate.id).startswith(REPLAN_GATE_PREFIX),
            "selected_option_id": gate.selected_option_id,
            "selected_rationale": gate.selected_rationale,
            "resolved_at": gate.resolved_at,
            # S2 — the artifact this decision is made against. Empty for
            # every gate that has none, which is every legacy gate.
            "subject_artifact_id": gate.subject_artifact_id,
            "subject_sha256": gate.subject_sha256,
            # Resolved here rather than in the browser: the panel needs a
            # NAME to render "Basis: …", and a second round trip per gate
            # to fetch one title would be the more expensive answer.
            "subject_title": _subject["title"],
            # The evidence line the process view prints under the title —
            # the subject artifact's own summary, capped.
            "subject_summary": _subject["summary"],
            # The phase whose deliverable a late-bound gate will rest on —
            # lets a FUTURE gate say what it will be decided against.
            "subject_from_phase": str(getattr(gate, "subject_from_phase", "") or ""),
            # The Recipe version(s) a review / go-live gate judges: pinned,
            # or every version its basis phase tested ("keep variant K").
            "subject_recipe": gate_recipe_view(task, gate),
            # The automatic REVIEW AID of a review gate (comparison sheet,
            # checks, measured differences, a recommendation mapped to one
            # option) — None for every gate whose basis ran no test batch.
            "review_aid": gate_review_aid(task, gate),
            # Levers W2 — the levers each tested version proposes, with the
            # sweep's measured effect: what a keep answer curates. None for
            # a gate whose versions carry no levers.
            "levers": gate_levers_view(task, gate),
            # Whether resolving would be refused right now. The panel that
            # polls this IS the resolver, so without it the UI offers an
            # approve button for a decision the backend will reject.
            # PENDING only: a resolved gate's basis is history, and
            # re-checking it would make a locked decision start reporting
            # a problem nobody can act on.
            "basis_moved": (
                basis_moved(gate.subject_artifact_id, gate.subject_sha256)
                if gate.subject_artifact_id and gate.status == "pending"
                else False
            ),
            # Who answered, read off the ADR's decision record (B1): owner |
            # autopilot | policy | agent; "unknown" for an answer recorded
            # before answers were bound to who gave them — never assumed to
            # be the owner's. "" while unanswered or skipped without a record.
            "resolved_by": _gate_answered_by(_adr) if _adr else "",
            # B1 — the surface the answer came through (api | tty | mcp |
            # pre-consent | policy | engine), "" when not recorded.
            "resolved_surface": str(((_adr or {}).get("decision") or {}).get("surface")
                                    or ""),
            "resolved_via": str(_adr.get("resolved_via") or ""),
        })
        if golive.applies(gate):
            # Go-live per Recipe: the question about the Recipe asked NOW,
            # its three answers, that Recipe's evidence and every answer so
            # far — never the plan's live/stop about all Recipes at once.
            gates[-1].update(golive.gate_view(task, gate))
    return {"task_id": task_id, "gates_enabled": task.gates_enabled,
            "current_gate_id": current_gate_id, "gates": gates}


def _gate_pending(task_id: str, phase_id: int) -> bool:
    from okuro.orchestrator.state import load_task

    try:
        t = load_task(task_id, TASKS_DIR)
    except Exception:  # noqa: BLE001 — a status word only
        return False
    g = next((p.decision_gate for p in t.phases if p.id == phase_id), None)
    return g is not None and g.status == "pending"


def _gate_answered_by(adr: dict) -> str:
    """Who locked a gate's ADR — ``authority.answered_by``: the decision
    record's actor (B1), the legacy "policy"/"autopilot" markers, else
    "unknown". Never "owner" by default: before B1 the web UI and an agent's
    MCP approve wrote the same record."""
    from okuro.orchestrator.authority import answered_by

    return answered_by(adr)


@app.get("/api/tasks/{task_id}/gates/{gate_id}/comparisons")
def gate_comparisons(task_id: str, gate_id: str, recipe_id: str, version: int,
                     request: Request):
    """The rating deck of one Recipe question, read for THIS request
    (golive.deck): ``{comparisons, qualify, ratings}``, ``{locked}`` or {}.
    The projection is broadcast too and never carries an isolated run's
    results (isolated-try-deck-2); this route runs in the caller's own scope — an
    unlocked session of the run's isolation reads its store. Only the owner."""
    from okuro.orchestrator import golive
    from okuro.orchestrator.api.recipes_api import _is_master, _presented_token
    from okuro.orchestrator.authority import OWNER, answer_surface
    from okuro.orchestrator.gate_identity import phase_of

    _validate_task_id(task_id)
    if not (TASKS_DIR / task_id).exists():
        raise HTTPException(404, f"Task {task_id} not found")
    actor, _surface = answer_surface(request.headers,
                                     is_master=_is_master(_presented_token(request)))
    if actor != OWNER:
        raise HTTPException(409, "only the owner sees the results of okuro's test")
    from okuro.orchestrator.state import load_task as _load

    task = _load(task_id, TASKS_DIR)
    phase = phase_of(task, gate_id)
    gate = getattr(phase, "decision_gate", None) if phase is not None else None
    if gate is None or not golive.applies(gate):
        raise HTTPException(404, f"Gate {gate_id} asks about no Recipe")
    out = golive.deck(task, gate, recipe_id, version)
    from okuro.orchestrator.api.projection import MESSAGES

    same = MESSAGES["recipe.result.same"]
    for c in out.get("comparisons") or []:
        for r in c["results"]:
            r["model_words"] = same if r.pop("same", False) else (r["model_words"] or "")
    return out


@app.put("/api/tasks/{task_id}/gates/{gate_id}/qualify")
def qualify_gate(task_id: str, gate_id: str, body: GateQualifyRequest, request: Request):
    """The owner's rating and comment of ONE comparison (one test input with
    every result) of the Recipe a go-live question asks about — saved as the
    owner types, read back by the question, handed to the next round with
    "improve it" (golive.round_words). Only the owner rates (B1); a question
    already answered is a 409."""
    from okuro.orchestrator import golive
    from okuro.orchestrator.api.recipes_api import _is_master, _presented_token
    from okuro.orchestrator.authority import OWNER, answer_surface

    _validate_task_id(task_id)
    if not (TASKS_DIR / task_id).exists():
        raise HTTPException(404, f"Task {task_id} not found")
    actor, _surface = answer_surface(request.headers,
                                     is_master=_is_master(_presented_token(request)))
    if actor != OWNER:
        raise HTTPException(409, "only the owner rates the results of okuro's test")
    try:
        done = golive.record_qualify(task_id, gate_id, TASKS_DIR, recipe_id=body.recipe_id,
                                     version=body.version, key=body.key, rating=body.rating,
                                     comment=body.comment, actor=actor)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {"task_id": task_id, "gate_id": gate_id, "qualify": done}


@app.post("/api/tasks/{task_id}/gates/{gate_id}/resolve")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def resolve_gate(task_id: str, gate_id: str, body: GateResolveRequest, request: Request):
    """Lock a user decision into a pending decision gate.

    The engine's headless wait_for_decision poll picks up the resolution
    on its next 2s tick. ADR (when not skipped) is appended to task.adrs
    and injected into every downstream subagent brief.

    S2 — 409 now has a second cause. A gate carrying a subject artifact
    is refused when that artifact's body no longer hashes to what the
    gate recorded, or when it is gone; the message names the artifact and
    the gate stays pending. `skipped=true` is never refused for that
    reason — a skip is not an approval. No new code path here: the
    ValueError → 409 mapping below already carries the message the
    resolver raises.

    B1 — the ACTOR is bound here, from the credential that authenticated
    the request (``authority.answer_surface``): the master token without the
    MCP shim's mark is the owner (web UI / owner's own script); a call the
    MCP shim marks (``X-Okuro-Surface: mcp``) or any other credential is an
    agent. A download / make-live question answered by anyone but the owner
    is a 409 and stays open.
    """
    from okuro.orchestrator.api.recipes_api import _is_master, _presented_token
    from okuro.orchestrator.authority import answer_surface

    actor, surface = answer_surface(request.headers,
                                    is_master=_is_master(_presented_token(request)))
    return resolve_gate_as(task_id, gate_id, body, actor=actor, surface=surface)


def resolve_gate_as(task_id: str, gate_id: str, body: GateResolveRequest, *,
                    actor: str, surface: str) -> dict:
    """The resolve route's body for an answer whose actor the CALLER already
    bound from its own authenticated request (B1) — the HTTP route above and
    the health bell's plan answer. Same refusals, same respawn."""
    _validate_task_id(task_id)
    from okuro.orchestrator.state import load_task, resolve_decision_gate

    if not (TASKS_DIR / task_id).exists():
        raise HTTPException(404, f"Task {task_id} not found")

    if not body.skipped and not body.selected_option_id:
        raise HTTPException(
            400,
            "Either selected_option_id or skipped=true is required",
        )

    from okuro.orchestrator.gate_identity import phase_of

    task = load_task(task_id, TASKS_DIR)
    # The gate the id names now — the pending one, not the first phase with
    # that id (a re-plan before 2026-10-21 left retired gates under it).
    target = phase_of(task, gate_id)
    if target is None:
        raise HTTPException(404, f"Gate {gate_id} not found on task {task_id}")
    target_phase_id: int = target.id

    try:
        # F1 — an owner answers only the gate the run is waiting on, and a
        # skip on a gate with a stop option IS that stop (resolver docstring).
        adr = resolve_decision_gate(
            task_id, target_phase_id,
            body.selected_option_id or "",
            body.rationale or "",
            TASKS_DIR,
            skipped=body.skipped,
            require_current=True,
            actor=actor, surface=surface,
            levers=body.levers,
            amount_gb=body.amount_gb,
            recipe_id=body.recipe_id or "",
            recipe_version=body.recipe_version,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc))

    try:
        task_reloaded = load_task(task_id, TASKS_DIR)
        still = next((p.decision_gate for p in task_reloaded.phases
                      if p.id == target_phase_id), None)
        if still is not None and still.status == "pending":
            # Go-live per Recipe: one Recipe answered, the question still
            # waits on the next — the run stays parked on it.
            pass
        elif task_reloaded.awaiting is not None and task_reloaded.awaiting.kind == "decision_gate":
            _clear_awaiting_resumable(task_reloaded, TASKS_DIR, new_status="active")
            # C8 — if the engine DIED while parked at the decision gate, the
            # in-loop poll that normally wakes on resolve is gone. Respawn so
            # recovery doesn't depend on the daemon cron (≤2 min) or the daemon
            # being alive. Idempotent: a no-op when an engine is already running
            # (the happy path — its own poll loop picks up the resolution).
            _resume_engine_if_idle(task_id, TASKS_DIR)
    except Exception as exc:
        logger.warning("gate.resolve clear_awaiting skipped: %r", exc)

    skip_as_stop = adr.get("resolved_via") == "skip"
    # Go-live per Recipe: "answered" = this Recipe has its answer and the
    # question goes on with the next one.
    one_of_many = bool(adr.get("recipe_question")) and adr.get("decision", {}).get(
        "gate") == gate_id and _gate_pending(task_id, target_phase_id)
    return {
        "status": ("stopped" if skip_as_stop
                   else "answered" if one_of_many
                   else "resolved" if not body.skipped else "skipped"),
        "task_id": task_id,
        "gate_id": gate_id,
        "phase_id": target_phase_id,
        "selected_option_id": adr.get("selected_option_id", ""),
        "adr": adr,
    }


class OwnerQuestionAnswerRequest(BaseModel):
    """Body for POST /api/tasks/{id}/owner-questions/{qid}/answer: one of the
    question's options, your own words, or both."""
    option_id: Optional[str] = ""
    text: Optional[str] = ""


@app.post("/api/tasks/{task_id}/owner-questions/{question_id}/answer")
# Sync `def` like the other answer routes: file-locked writes, a spawn.
def answer_owner_question(task_id: str, question_id: str, body: OwnerQuestionAnswerRequest,
                          request: Request):
    """Owner decision A (2026-10-12) — answer a question a part's AI put to
    the owner (``owner_questions``). The OWNER's alone: the actor is bound
    from the request's credential (B1); an MCP call or any other credential
    is an agent → 409, and the question stays open. The answer is recorded
    on the task; what it does next is ``effect`` (see
    ``owner_questions.answer``)."""
    actor, surface = _actor_of(request)
    return answer_owner_question_as(task_id, question_id, body, actor=actor, surface=surface)


def answer_owner_question_as(task_id: str, question_id: str, body: OwnerQuestionAnswerRequest,
                             *, actor: str, surface: str) -> dict:
    _validate_task_id(task_id)
    from okuro.orchestrator import owner_questions as oq
    from okuro.orchestrator.authority import AuthorityRefused
    from okuro.orchestrator.state import load_task

    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    try:
        out = oq.answer(task_id, question_id, TASKS_DIR, option_id=body.option_id or "",
                        text=body.text or "", actor=actor, surface=surface,
                        recurring_dir=OKURO_ROOT / "recurring")
    except KeyError:
        raise HTTPException(404, f"Question {question_id} not found on task {task_id}")
    except (AuthorityRefused, oq.QuestionNotOpen) as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if out["effect"] == "retry_with_answer":
        # Retries = A — the step waits on this question: the answer runs the
        # part again (the same retry the owner's "try again" makes; its brief
        # carries "Owner decided: …").
        part_id = str(out["question"].get("part_id") or "")
        override_blocked_review_as(
            task_id, int(out["phase_id"]),
            BlockedReviewActionRequest(action="retry", subtask_ids=[part_id]),
            actor=actor, surface=surface)
    elif out["effect"] == "redispatch_queued":
        # The run is open: an idle engine picks the follow-up up. Only an
        # engine that is not parked on another question is woken here — a
        # resume would clear that wait (it stays the owner's to answer).
        try:
            t = load_task(task_id, TASKS_DIR)
            if t.awaiting is None and str(t.status) in ("active", "pending", "running"):
                _resume_engine_if_idle(task_id, task_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning("owner-question answer: wake skipped: %r", exc)
    return {"status": "answered", "task_id": task_id, "question_id": question_id,
            "effect": out["effect"],
            **({"follow_up": out["follow_up"]} if out.get("follow_up") else {})}


class BlockedReviewActionRequest(BaseModel):
    """Body for the override-blocked-review endpoints.

    The reviewer parks a phase in blocked_review when M3 FAILs and the
    implicated work is at the round cap. The user needs MORE than a single
    "acknowledge & move on" — they may want to re-run the flagged work so it
    can fix the finding (the reviewer re-judges the fresh artifact):

      - ``action="override"`` (default, backward-compat): mark the capped
        subtask ``skipped`` / the phase ``done`` and move on.
      - ``action="retry"``: reset the implicated subtasks (and their phase)
        to ``pending`` so the engine re-dispatches + re-reviews them.

      - ``action="replan"``: a failure no retry can fix (gate_messages offers
        it for such a failure) — the failed steps become step signals the
        planner plans again (``_replan_blocked_steps``).

      - ``action="decide"``: the user ADJUDICATES a NEEDS_USER finding. The
        decision is locked as an ADR (durable + enforced by the deterministic
        term check) and injected into a SCOPED re-dispatch as authoritative
        guidance, so the agent applies the call instead of re-inventing one
        each round. Requires ``decision``; ``subtask_id`` scopes it (defaults
        to the first capped subtask). ``chosen_label``/``rejected_labels``
        (optional) make the ADR drive the deterministic drift check.

    ``subtask_ids`` scopes a retry to specific subtasks (the FE passes the
    blocker payload's ``capped_subtasks``). Empty → every done/failed/skipped
    subtask in the blocked phase is reset.
    """
    action: str = "override"
    subtask_ids: list[str] = []
    # decide-action fields
    decision: str = ""
    rationale: str = ""
    subtask_id: str = ""
    chosen_label: str = ""
    rejected_labels: list[str] = []


# Error markers a review/CAP escalation stamps on a parked subtask. Shared by
# the override + retry paths so both recognise the same "this was blocked by
# review, not by a real failure" subtasks (DP10 — one matcher, not three copies).
_OVERRIDE_ACCEPT_NOTE = (
    "[review overridden by user — reviewer FAIL accepted; "
    "deliverable retained as-is]"
)
_OVERRIDE_FAILURE_ACCEPTED_NOTE = (
    "[failure accepted by user — no deliverable was produced; task continued]"
)


def _subtask_has_deliverable(task_id: str, subtask_id: str) -> bool:
    """True when the subagent shipped at least one Stream B artifact.

    This is the EVIDENCE the override path branches on. It replaces
    _is_review_cap_error, which guessed whether a deliverable existed by
    substring-matching the error text for markers like "review cap". That guess
    was wrong in both directions, and its failure was silent: on
    task-20260724-110216 subtask 4.2 the error read "Subagent self-reported
    outcome='partial'", matched no marker, and the user's Override therefore
    discarded a subtask that HAD shipped both an artifact and a handover. The
    reconciler even logged the contradiction ("status='skipped' on disk but
    Stream B row present") and could do nothing about it.

    Asking the artifact store is the same question, answered instead of
    guessed. Reuses the engine's helper so the ghost-completion check and the
    override agree by construction.
    """
    try:
        from okuro.orchestrator.engine import _has_brain_artifact
        return _has_brain_artifact(task_id, subtask_id)
    except Exception as exc:
        # Conservative: unknown evidence means we do NOT claim a deliverable
        # exists, so the subtask terminalizes as `failed` (honest) rather than
        # being falsely promoted to `done`.
        logger.warning(
            "override deliverable check failed for %s/%s: %r", task_id, subtask_id, exc,
        )
        return False


def _retry_reset_phase(
    phase, only_ids: set, *, task_id: str = "", findings: Optional[list] = None,
) -> list:
    """Reset a blocked_review phase + its flagged subtasks to ``pending`` for a
    SURGICAL re-run.

    Operates on the in-memory ``Phase`` dataclass (NOT a raw plan.yaml dict) so
    the caller persists via ``save_plan`` — which re-derives every execution
    node in ``task.graph`` from the mutated subtask/phase. Raw-yaml writes here
    previously bypassed that derivation, leaving deliberate-mode DAG nodes stale
    so the override silently re-dispatched the resolved subtask.

    Review-ledger (Phase A): the reset is no longer context-destroying. Each
    reset subtask gets the reviewer's ``findings`` stamped onto
    ``review_findings`` so ``build_role_prompt`` leads the next brief with a
    fix-these-exactly worklist (surgical patch, not blind regeneration — the
    root cause of identical findings recurring on every retry). We also
    supersede the subtask's prior brain artifacts + role handovers so the
    re-run is not flagged for contradicting its own stale output — the same
    loop-hygiene the engine's automatic retry already runs.

    Returns the list of subtask ids reset. ``only_ids`` (possibly empty) scopes
    which subtasks are reset; empty means every terminal subtask in the phase.
    """
    phase.status = "pending"
    findings = list(findings or [])
    reset: list = []
    for st in phase.subtasks or []:
        sid = str(st.id)
        if only_ids and sid not in only_ids:
            continue
        if st.status in ("done", "failed", "skipped") or (
            getattr(st, "review_state", "") == "failed"
        ):
            st.status = "pending"
            st.retries = 0
            st.error = ""
            # Clear the review lock — the re-run is entitled to a fresh
            # verdict, and leaving it `failed` would hold the dispatch guard
            # shut against the very retry the user just asked for.
            st.review_state = "not_reviewed"
            # Carry the reviewer findings into the next dispatch (surgical fix).
            # Only OVERWRITE when this block actually carried findings — a
            # NEEDS_USER re-block has no critic_findings in its payload, so an
            # empty list here must PRESERVE the worklist already stamped from
            # the prior cap (else the next retry goes blind again).
            if findings:
                st.review_findings = list(findings)
            reset.append(sid)
            # Loop-hygiene: supersede prior artifacts + handovers so the re-run
            # is not flagged for contradicting its own stale output.
            if task_id:
                try:
                    from okuro.sense.artifacts import artifact_supersede_subtask
                    artifact_supersede_subtask(task_id, sid)
                except Exception as exc:
                    logger.warning(
                        "retry-supersede artifacts failed for %s/%s: %s",
                        task_id, sid, exc,
                    )
                try:
                    from okuro.sense.role_handover import (
                        supersede_role_handovers_for_subtask,
                    )
                    supersede_role_handovers_for_subtask(task_id, sid)
                except Exception as exc:
                    logger.warning(
                        "retry-supersede handovers failed for %s/%s: %s",
                        task_id, sid, exc,
                    )
    return reset


def _override_accept_capped_subtasks(phase, task_id: str = "") -> list:
    """Override: accept a parked subtask as-is, branching on EVIDENCE.

    The UI's Override button promises "accept it as-is and continue". This now
    means that in both branches:

      * a deliverable exists  → ``done`` + review-overridden note. The work ran
        and shipped; only the REVIEW is being overridden.
      * no deliverable exists → stays ``failed`` + failure-accepted note. The
        work genuinely did not succeed, and the plan says so.

    Neither branch writes ``skipped``. Pre-split it had to: ``failed`` was not
    terminal, so leaving it failed wedged is_task_complete forever, and
    ``skipped`` was the only terminal status available. Now ``failed`` is in
    FINISHED_STATUSES, so honesty is free — and ``skipped`` stops meaning three
    incompatible things, which is what made the whole class unrecoverable.

    A no-op for M3-capped subtasks already ``done``. Operates on the ``Phase``
    dataclass; caller persists via ``save_plan`` to re-derive the DAG node.
    Returns the accepted subtask ids.
    """
    from okuro.orchestrator.state import accept_capped_subtasks

    # One core with the engine's autopilot accept (state.accept_capped_subtasks).
    return accept_capped_subtasks(
        phase, lambda sid: _subtask_has_deliverable(task_id, sid), by="user")


def _resume_engine_if_idle(task_id: str, task_dir: Path):
    """Flip task.yaml to active + spawn a fresh --resume engine when none is
    alive. Shared by the override/retry paths. Returns the spawned pid or None.
    """
    import yaml as _yaml
    if _is_orchestrator_running(task_id):
        return None
    # F3 — the shared respawn of the gate, approval, override and job-watch
    # paths. A closed task is never respawned, whichever of them asked.
    try:
        _refuse_revive(task_dir, "resume")
    except HTTPException as exc:
        logger.info("not respawning %s: %s", task_id, exc.detail)
        return None
    # Second guard, for the paths that reach here with `awaiting` already None
    # (nothing to clear, so _clear_awaiting_resumable never ran) but a spawn
    # still in flight. Flipping task.yaml to `active` below is precisely what
    # makes the task eligible for the GET-path force-halt, so mark first.
    _mark_human_resume(task_dir)
    try:
        # P4.10 — flipping to active while `awaiting` survives is the
        # resume-is-a-no-op shape; update_task_fields applies the coupling.
        # R7 — locked + atomic, on the respawn path every gate resolve takes.
        from okuro.orchestrator.state import update_task_fields
        update_task_fields(task_id, task_dir.parent, {"status": "active"})
    except Exception:
        pass
    cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--resume", task_id]
    return spawn_orchestrator(cmd, task_id)


@app.post("/api/tasks/{task_id}/phases/{phase_id}/override-blocked-review")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def override_blocked_review(
    task_id: str,
    phase_id: int,
    body: Optional[BlockedReviewActionRequest] = None,
    request: Request = None,
):
    """Resolve a phase parked in blocked_review — override (skip) OR retry.

    The engine flips a phase to blocked_review when M3 returns FAIL and
    every implicated subtask is at max_retries. The audit playbook P0-A
    requires an explicit user surface. ``action="override"`` flips the phase
    to done (acknowledge the FAIL, move on); ``action="retry"`` resets the
    flagged subtasks to pending so the work re-runs and is re-reviewed.

    B3 (I01) — ``override`` is "accept anyway", the one explicit override of
    a failed quality check, and it is the OWNER's alone: the actor is bound
    from the request's credential exactly as the gate resolve binds it (B1);
    an MCP call or any other credential is an agent and gets a 409. An
    in-process call without a request is an unidentified caller.
    """
    actor, surface = _actor_of(request)
    return override_blocked_review_as(task_id, phase_id, body, actor=actor, surface=surface)


def _actor_of(request) -> tuple[str, str]:
    """B1/B3 — ``(actor, surface)`` from an HTTP request's credential; an
    in-process call that brings no request is ``unknown`` (never the owner)."""
    from okuro.orchestrator.authority import UNKNOWN, answer_surface

    if request is None:
        return UNKNOWN, ""
    from okuro.orchestrator.api.recipes_api import _is_master, _presented_token

    return answer_surface(request.headers, is_master=_is_master(_presented_token(request)))


def _accept_anyway_or_refuse(task, phase_ids: list, subtask_ids: list, *, actor: str,
                             surface: str, findings: list) -> dict:
    """B3 (I01) — check the owner and build the accept-anyway ADR (409 when
    the caller is not the owner; nothing has been written yet)."""
    from okuro.orchestrator.authority import (
        AuthorityRefused, accept_anyway_adr, check_accept_anyway,
    )

    try:
        check_accept_anyway(actor, surface)
    except AuthorityRefused as exc:
        raise HTTPException(409, str(exc))
    pid = phase_ids[0] if phase_ids else 0
    # What is accepted: a failed quality check only with its evidence (a
    # failed review, gate_messages.check_failed); anything else that parked
    # the step (a failed part, a failure no retry fixes) is a failed part.
    from okuro.orchestrator.gate_messages import check_failed

    aw = getattr(task, "awaiting", None)
    pl = ((getattr(aw, "payload", None) or {}) if aw is not None else {})
    failed_check = check_failed(verdict=str(pl.get("verdict") or ""),
                                cause=str(pl.get("cause") or ""),
                                reason=str(pl.get("reason") or ""),
                                findings=pl.get("critic_findings") or findings)
    return accept_anyway_adr(task, pid, subtask_ids, actor=actor, surface=surface,
                             findings=findings,
                             cause="quality_check" if failed_check else "part_failed")


def override_blocked_review_as(
    task_id: str,
    phase_id: int,
    body: Optional[BlockedReviewActionRequest] = None,
    *,
    actor: str,
    surface: str,
):
    """The phase-scoped override route's body for a caller whose actor is
    already bound (B1/B3). Same refusals, same respawn."""
    _validate_task_id(task_id)
    from okuro.orchestrator.state import (
        load_task as _load, save_plan as _save_plan, clear_awaiting,
    )

    req = body or BlockedReviewActionRequest()
    action = (req.action or "override").lower()

    task_dir = TASKS_DIR / task_id
    if not task_dir.exists() or not (task_dir / "plan.yaml").exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "override")  # F3 — closed tasks stay closed

    task = _load(task_id, TASKS_DIR)
    target_phase = next(
        (ph for ph in task.phases if int(getattr(ph, "id", 0)) == int(phase_id)),
        None,
    )
    if target_phase is None:
        raise HTTPException(404, f"Phase {phase_id} not on task {task_id}")
    if target_phase.status != "blocked_review":
        raise HTTPException(
            409,
            f"Phase {phase_id} status is {target_phase.status!r}, "
            "expected 'blocked_review'",
        )

    # Review-ledger: the reviewer's structured findings live on the awaiting
    # payload — carry them into the surgical retry instead of discarding them.
    _aw_findings: list = []
    try:
        if getattr(task, "awaiting", None) is not None:
            _aw_findings = list((task.awaiting.payload or {}).get("critic_findings") or [])
    except Exception:
        _aw_findings = []

    # WP A4 — an EXIT card (budget / stuck / infra) answers Continue or Stop,
    # nothing else; no other card takes those two.
    _exit = _exit_class_of(task)
    _exit_answer(task, task_dir, action, _exit, actor=actor, surface=surface,
                 phase_id=phase_id)
    if action == "stop":
        return {**_cancel_task(task_id), "phase_id": phase_id}

    reset_subtasks: list = []
    _persisted_by_helper = False
    if action == "continue":
        reset_subtasks = _continue_exit_steps(task, [target_phase], set(req.subtask_ids),
                                              _exit)
        event_type = "phase_continue_exit"
    elif action == "retry":
        reset_subtasks = _retry_reset_phase(
            target_phase, set(req.subtask_ids),
            task_id=task_id, findings=_aw_findings,
        )
        event_type = "phase_retry_blocked_review"
    elif action == "decide":
        from okuro.orchestrator.state import lock_blocked_review_decision
        if not (req.decision or "").strip():
            raise HTTPException(422, "action='decide' requires a non-empty 'decision'")
        _cap = []
        if getattr(task, "awaiting", None) is not None:
            _cap = list((task.awaiting.payload or {}).get("capped_subtasks") or [])
        # P3 (#11) — the decision targets the subtask the FINDINGS concern, not
        # roster order. Pre-fix this silently fell back to _cap[0], so on a
        # multi-subtask phase a free-text decision landed on the first capped
        # subtask (e.g. people-registration 1.1) while the findings were about a
        # different one (1.3) — the user's steering hit the wrong author. Now
        # that critic + term findings carry subtask_id (P3 #9/#10), derive the
        # owner from the carried findings: explicit request wins; else the unique
        # finding-owner; else a single capped subtask; else the most-implicated
        # finding-owner (LOGGED, never a silent roster guess).
        _finding_owner_counts: dict[str, int] = {}
        for _f in _aw_findings:
            _sid = (_f or {}).get("subtask_id")
            if _sid:
                _finding_owner_counts[str(_sid)] = _finding_owner_counts.get(str(_sid), 0) + 1
        _owners = list(_finding_owner_counts)
        _decide_sid = (
            req.subtask_id
            or (req.subtask_ids[0] if req.subtask_ids else "")
            or (_owners[0] if len(_owners) == 1 else "")
            or (_cap[0] if len(_cap) == 1 else "")
        )
        if not _decide_sid and _owners:
            # Genuinely ambiguous (multiple finding-owners, no explicit target):
            # pick the most-implicated owner and LOG it — never silent.
            _decide_sid = max(_finding_owner_counts, key=_finding_owner_counts.get)
            logger.warning(
                "decide: no explicit target on multi-owner phase %s task=%s; "
                "routing to most-implicated subtask %s (owners=%s). FE should "
                "send 'subtask_id' to disambiguate.",
                phase_id, task_id, _decide_sid, _finding_owner_counts,
            )
        elif not _decide_sid and len(_cap) > 1:
            # No finding owners AND multiple capped — last-resort roster guess,
            # logged so a wrong-subtask decision is never silent.
            _decide_sid = _cap[0]
            logger.warning(
                "decide: no explicit target and no finding owners on multi-capped "
                "phase %s task=%s; falling back to first capped subtask %s "
                "(capped=%s). FE should send 'subtask_id'.",
                phase_id, task_id, _decide_sid, _cap,
            )
        if not _decide_sid:
            raise HTTPException(422, "action='decide' could not resolve a target subtask_id")
        # lock_blocked_review_decision persists plan + meta under the task lock
        # (ADR → task.yaml, decision_guidance + scoped reset → plan.yaml).
        lock_blocked_review_decision(
            task_id, int(phase_id), _decide_sid, req.decision, TASKS_DIR,
            rationale=req.rationale, chosen_label=req.chosen_label,
            rejected_labels=req.rejected_labels, findings=_aw_findings,
            actor=actor, surface=surface,
        )
        # Loop-hygiene: supersede the subtask's stale artifacts + handovers so
        # the decided re-run is not flagged for contradicting its own old output.
        try:
            from okuro.sense.artifacts import artifact_supersede_subtask
            artifact_supersede_subtask(task_id, _decide_sid)
        except Exception as exc:
            logger.warning("decide-supersede artifacts failed for %s/%s: %s", task_id, _decide_sid, exc)
        try:
            from okuro.sense.role_handover import supersede_role_handovers_for_subtask
            supersede_role_handovers_for_subtask(task_id, _decide_sid)
        except Exception as exc:
            logger.warning("decide-supersede handovers failed for %s/%s: %s", task_id, _decide_sid, exc)
        reset_subtasks = [_decide_sid]
        event_type = "phase_decide_blocked_review"
        _persisted_by_helper = True
        # Reload so the awaiting-clear below operates on the helper's fresh state.
        task = _load(task_id, TASKS_DIR)
    elif action == "replan":
        reset_subtasks = _replan_blocked_steps(task, target_phase, set(req.subtask_ids))
        event_type = "phase_replan_blocked_review"
        _persisted_by_helper = True
        task = _load(task_id, TASKS_DIR)
    else:
        # B3 (I01) — "accept anyway": the owner's alone, recorded as an ADR
        # with the decision record (who, surface, plan rev, steps, findings).
        _adr = _accept_anyway_or_refuse(
            task, [int(phase_id)],
            [str(st.id) for st in target_phase.subtasks
             if st.status == "failed" or getattr(st, "review_state", "") == "failed"],
            actor=actor, surface=surface, findings=_aw_findings)
        target_phase.status = "done"
        reset_subtasks = _override_accept_capped_subtasks(target_phase, task_id)
        event_type = "phase_override_blocked_review"
        task.adrs = list(task.adrs or []) + [_adr]

    # Persist via save_plan — the canonical write boundary. It validates the
    # status enums AND re-derives every execution-node status in task.graph
    # from the mutated subtasks/phase, so deliberate-mode dispatch does not
    # re-pick the resolved node (the desync that re-ran the subtask after an
    # override). Replaces the prior raw-yaml dump, which skipped derivation.
    # Skipped for `decide` — lock_blocked_review_decision already persisted
    # under the task lock; a second save here would clobber it with stale state.
    if not _persisted_by_helper:
        _save_plan(task, TASKS_DIR)
    if event_type == "phase_override_blocked_review":
        from okuro.orchestrator.state import save_task_meta as _save_meta
        _save_meta(task, TASKS_DIR)   # the accept-anyway ADR lives in task.yaml

    log_path = task_dir / "log.jsonl"
    try:
        _append_task_log(log_path, {
            "type": event_type,
            "phase_id": phase_id,
            "reset_subtasks": reset_subtasks,
            # Who answered — every answer, not only accept anyway: the feed's
            # answer record (projection.answered_quality_checks) reads it.
            "actor": actor, "surface": surface,
            "ts": utc_now_naive().isoformat(),
        })
    except Exception:
        pass

    if task.awaiting is not None and task.awaiting.kind == "blocked_review":
        try:
            _clear_awaiting_resumable(task, TASKS_DIR, new_status="active")
        except Exception as exc:
            logger.warning("blocked_review resolve clear_awaiting skipped: %r", exc)

    pid = _resume_engine_if_idle(task_id, task_dir)

    return {
        "status": ("retrying" if action == "retry" else "replanning" if action == "replan"
                   else "continuing" if action == "continue" else "advanced"),
        "task_id": task_id,
        "phase_id": phase_id,
        "reset_subtasks": reset_subtasks,
        "engine_pid": pid,
    }


def _exit_class_of(task) -> str:
    """WP A4 — the reason class of the exit card the task waits on
    (budget / stuck / infra), or "" for any other card."""
    from okuro.orchestrator.gate_messages import EXIT_CLASSES

    aw = getattr(task, "awaiting", None)
    if aw is None or getattr(aw, "kind", "") != "blocked_review":
        return ""
    from okuro.resolve import coerce

    cls = str((aw.payload or {}).get("reason_class") or "")
    return coerce(cls, EXIT_CLASSES, "", what="task.exit_card.reason_class")


def _exit_answer(task, task_dir, action: str, exit_class: str, *, actor: str,
                 surface: str, phase_id=None) -> None:
    """WP A4 — an exit card answers continue / stop and nothing else; no
    other card takes those two (409). A stop is logged here; the caller ends
    the run through the cancel door."""
    if action in ("continue", "stop") and not exit_class:
        raise HTTPException(
            409, f"action={action!r} answers only a run that cannot go on "
                 "(a spent time budget, a stuck plan, the AI service down)")
    if exit_class and action not in ("continue", "stop"):
        raise HTTPException(
            409, f"this card ({exit_class}) is answered with continue or stop")
    if action == "stop":
        try:
            _append_task_log(task_dir / "log.jsonl", {
                "type": "exit_stopped", "reason_class": exit_class,
                "phase_id": phase_id, "actor": actor, "surface": surface,
                "ts": utc_now_naive().isoformat(),
            })
        except Exception:
            pass


def _continue_exit_steps(task, phases, only_ids: set, exit_class: str) -> list:
    """WP A4 — ``action="continue"`` on an exit card. Each step it re-opens
    starts again in a new session and KEEPS THE NOTES of the try it ends: its
    artifacts and role handovers are not superseded (``_retry_reset_phase``
    supersedes them), its retries stay (Continue is not a retry), and it is
    stamped ``continued_from`` so the dispatcher hands its last handover to
    the new session. A spent budget keeps its ``exhausted_at`` stamp, so the
    dispatcher gives exactly the same budget again. In memory; the caller
    saves.

    Which steps: the card's capped steps (budget / infra), or every failed
    step in scope (stuck); a blocked phase goes back to pending."""
    capped = set()
    if getattr(task, "awaiting", None) is not None:
        capped = {str(x) for x in (task.awaiting.payload or {}).get("capped_subtasks") or []}
    wanted = only_ids or capped
    stamp = {"reason_class": exit_class, "at": utc_now_naive().isoformat()}
    out: list = []
    for phase in phases:
        if phase.status == "blocked_review":
            phase.status = "pending"
        for st in phase.subtasks or []:
            if wanted and str(st.id) not in wanted:
                continue
            if exit_class == "budget" and not (
                    getattr(st, "budget_run", None) or {}).get("exhausted_at"):
                continue
            if exit_class == "stuck" and st.status != "failed":
                continue
            if exit_class == "infra" and not (
                    st.status == "failed" or getattr(st, "review_state", "") == "failed"):
                continue
            st.status = "pending"
            st.error = ""
            st.review_state = "not_reviewed"
            st.started_at = ""
            st.completed_at = ""
            st.continued_from = dict(stamp)
            out.append(str(st.id))
    if not out and exit_class != "stuck":
        raise HTTPException(409, "no step on this card can continue")
    return out


def _replan_blocked_steps(task, phase, only_ids: set) -> list:
    """``action="replan"`` — the plan change a failure no retry can fix needs
    (the card's recommendation for such a failure, gate_messages). Each
    failed step of the parked phase becomes a ``blocked`` step signal
    (replan.capture: the step is superseded, its reason goes to the planner,
    which plans it again — D3), and the phase leaves blocked_review so the
    engine's re-plan review runs. A changed download still asks the owner
    (the plan keeps its consent invariant). Persists; returns the step ids."""
    from okuro.orchestrator import replan as _replan
    from okuro.orchestrator.state import load_task as _load, save_plan as _save_plan

    capped = set()
    if getattr(task, "awaiting", None) is not None:
        capped = {str(x) for x in (task.awaiting.payload or {}).get("capped_subtasks") or []}
    wanted = only_ids or capped
    steps = [st for st in phase.subtasks or []
             if (not wanted or str(st.id) in wanted)
             and (st.status == "failed" or getattr(st, "review_state", "") == "failed")]
    if not steps:
        raise HTTPException(409, f"Phase {phase.id} has no failed step to plan again")
    refused = [str(st.id) for st in steps if not _replan.allowed(task, st)]
    if refused:
        raise HTTPException(409, f"step(s) {', '.join(refused)} belong to a drawn workflow "
                                 "that does not take plan changes — change the workflow")
    for st in steps:
        why = str(st.error or "it failed and trying again cannot fix it").strip()
        _replan.capture(task, st, _replan.normalize_request({
            "kind": "blocked",
            "reason": why,
            "instruction": (f"Step {st.id} cannot run as planned: {why}. Plan it again so "
                            "it can run — change what it is asked to do (for a download: "
                            "name a file exactly as the source's file list names it), not "
                            "how often it is tried."),
        }), TASKS_DIR)
    fresh = _load(task.id, TASKS_DIR)
    ph = next(p for p in fresh.phases if int(p.id) == int(phase.id))
    ph.status = "pending"
    _save_plan(fresh, TASKS_DIR)
    return [str(st.id) for st in steps]


@app.post("/api/tasks/{task_id}/override-blocked-review")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def override_blocked_review_task(
    task_id: str,
    body: Optional[BlockedReviewActionRequest] = None,
    request: Request = None,
):
    """Task-level blocked_review resolve — the route (B3: actor bound from the
    request; see :func:`override_blocked_review_task_as`)."""
    actor, surface = _actor_of(request)
    return override_blocked_review_task_as(task_id, body, actor=actor, surface=surface)


def override_blocked_review_task_as(
    task_id: str,
    body: Optional[BlockedReviewActionRequest] = None,
    *,
    actor: str,
    surface: str,
):
    """Task-level blocked_review resolve (auto-locates the block).

    B3 (I01) — ``override`` on a failed quality check is "accept anyway":
    owner only, recorded as an ADR (409 for anyone else, nothing written).

    The phase-scoped variant above needs the exact phase id. But escalation
    paths write the awaiting `endpoint` in two shapes — phase-scoped
    (M3 phase-gate) and task-level (session-loop CAP / genuinely-stuck) — so
    a task-level POST must also work or the UI's CTA 405s. This finds every
    blocked_review phase AND every subtask parked by a review/CAP escalation
    and resolves them per ``action``:
      - ``override``: accept the deliverable despite the FAIL (P0-A) —
        phase→done, capped subtask→done with an output_summary audit note
        (the work ran; only the REVIEW is overridden, NOT silently passed).
      - ``retry``: reset the blocked phase(s) + their flagged subtasks to
        pending so the work re-runs and is re-reviewed.
    """
    _validate_task_id(task_id)
    from okuro.orchestrator.state import (
        load_task as _load, save_plan as _save_plan, clear_awaiting,
    )

    req = body or BlockedReviewActionRequest()
    action = (req.action or "override").lower()
    only_ids = set(req.subtask_ids)
    if action == "replan":
        # never read as "override" (this route's default): a plan change is
        # per step — the phase-scoped route implements it
        raise HTTPException(422, "action 'replan' is answered on "
                                 "/phases/{phase_id}/override-blocked-review")

    task_dir = TASKS_DIR / task_id
    if not task_dir.exists() or not (task_dir / "plan.yaml").exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "override")  # F3 — closed tasks stay closed

    task = _load(task_id, TASKS_DIR)

    # WP A4 — an exit card (e.g. a stuck plan) answers Continue or Stop.
    _exit = _exit_class_of(task)
    _exit_answer(task, task_dir, action, _exit, actor=actor, surface=surface)
    if action == "stop":
        return _cancel_task(task_id)

    advanced_phases: list = []
    overridden_subtasks: list = []
    if action == "continue":
        overridden_subtasks = _continue_exit_steps(task, list(task.phases), only_ids, _exit)
        advanced_phases = [ph.id for ph in task.phases
                           if any(str(st.id) in overridden_subtasks for st in ph.subtasks)]
        event_type = "phase_continue_exit"
    elif action == "retry":
        # Re-run flagged work: reset every blocked_review phase + its subtasks
        # (scoped by only_ids when given) to pending. Also revive subtasks a
        # CAP escalation parked as failed so the whole flagged unit re-runs.
        for ph in task.phases:
            if ph.status == "blocked_review":
                overridden_subtasks.extend(_retry_reset_phase(ph, only_ids))
                advanced_phases.append(ph.id)
            else:
                for st in ph.subtasks or []:
                    sid = str(st.id)
                    if only_ids and sid not in only_ids:
                        continue
                    # Retry revives ANY failed subtask in scope. Pre-split
                    # this was gated on _is_review_cap_error, so a plain
                    # content failure could not be retried from the task-level
                    # CTA at all — the same substring guess that mis-routed
                    # override. An explicit user retry needs no marker.
                    if st.status == "failed":
                        st.status = "pending"
                        st.retries = 0
                        st.error = ""
                        # Clear the review lock, same as _retry_reset_phase
                        # does for the blocked_review branch above. Without it
                        # a failed review holds the dispatch guard shut against
                        # the retry the user just asked for.
                        st.review_state = "not_reviewed"
                        overridden_subtasks.append(sid)
        event_type = "phase_retry_blocked_review"
    else:
        from okuro.orchestrator.state import failed_quality_checks as _fqc
        _checks = _fqc(task)
        _accept_adr = None
        if _checks:
            _accept_adr = _accept_anyway_or_refuse(
                task, [c["phase_id"] for c in _checks],
                [s for c in _checks for s in c["subtask_ids"]],
                actor=actor, surface=surface,
                findings=[f for c in _checks for f in c["findings"]])
        for ph in task.phases:
            if ph.status == "blocked_review":
                ph.status = "done"
                advanced_phases.append(ph.id)
            overridden_subtasks.extend(
                _override_accept_capped_subtasks(ph, task_id)
            )
        event_type = "phase_override_blocked_review"
        if _accept_adr is not None:
            task.adrs = list(task.adrs or []) + [_accept_adr]

    if not advanced_phases and not overridden_subtasks:
        # No blocked_review phase and no review-capped subtask — but the task
        # may still be parked on a genuine `blocked_review` awaiting that fires
        # on a dependency/orphan deadlock (no_subtasks_ready), NOT a review
        # FAIL. That awaiting names THIS endpoint as its only CTA, so 409-ing
        # here is the dead-end: the user's one button cannot clear the block.
        # Honour it — fall through to clear_awaiting + resume below. The
        # respawned engine's reconcile_on_startup revives any subtask orphaned
        # in 'running', so dispatch can proceed. Only 409 when there is truly
        # nothing to resolve (no such awaiting).
        aw = getattr(task, "awaiting", None)
        if aw is None or getattr(aw, "kind", "") != "blocked_review":
            raise HTTPException(
                409, f"Task {task_id} has no blocked_review phase or review-capped subtask to resolve",
            )
        event_type = ("phase_continue_exit" if action == "continue"
                      else "phase_override_blocked_review")

    # Canonical write boundary — validates enums AND re-derives task.graph
    # execution-node status from the mutated subtasks/phases (deliberate-mode
    # desync fix). Replaces the prior raw-yaml dump that skipped derivation.
    _save_plan(task, TASKS_DIR)
    if action != "retry":
        from okuro.orchestrator.state import save_task_meta as _save_meta
        _save_meta(task, TASKS_DIR)   # the accept-anyway ADR lives in task.yaml

    log_path = task_dir / "log.jsonl"
    try:
        _append_task_log(log_path, {
            "type": event_type,
            "scope": "task",
            "advanced_phases": advanced_phases,
            "overridden_subtasks": overridden_subtasks,
            "actor": actor, "surface": surface,      # who answered (feed)
            "ts": utc_now_naive().isoformat(),
        })
    except Exception:
        pass

    if task.awaiting is not None and task.awaiting.kind == "blocked_review":
        try:
            _clear_awaiting_resumable(task, TASKS_DIR, new_status="active")
        except Exception as exc:
            logger.warning("task-level blocked_review resolve clear_awaiting skipped: %r", exc)

    pid = _resume_engine_if_idle(task_id, task_dir)

    return {
        "status": ("retrying" if action == "retry" else "continuing" if action == "continue"
                   else "advanced"),
        "task_id": task_id,
        "advanced_phases": advanced_phases,
        "overridden_subtasks": overridden_subtasks,
        "engine_pid": pid,
    }


class TimeoutCapResolveRequest(BaseModel):
    """Body for /api/tasks/{id}/subtasks/{sub_id}/timeout-cap-resolve.

    ``action`` picks the resolution path; ``extended_timeout_s`` only
    matters for ``extend_and_retry``. The default extension is resolved
    from the per-role base (+ a large bump) instead of a hard-coded
    constant so the same endpoint serves a 600 s ``qa-engineer`` and a
    1200 s ``linux-audio-engineer`` proportionally (DP10).
    """
    action: str  # extend_and_retry | mark_done | skip | permanent_fail
    extended_timeout_s: Optional[int] = None


def _default_extended_timeout(role: str) -> int:
    """Resolve the default ``extend_and_retry`` wall-clock for a role.

    Uses the dispatcher's per-role base + a large bump (2 * cap) so the
    extension is meaningfully bigger than the legacy retry ladder. Falls
    back to 1800 s when the dispatcher helper is unavailable.
    """
    try:
        from okuro.orchestrator.dispatcher import (
            _PER_ROLE_TIMEOUT_BASE as _BASE,
            _DEFAULT_TIMEOUT_BASE as _DEF,
            _RETRY_TIMEOUT_BUMP_CAP as _CAP,
        )
        base = _BASE.get(role or "", _DEF)
        return int(base + 2 * _CAP)
    except Exception:
        return 1800


@app.post("/api/tasks/{task_id}/subtasks/{subtask_id}/timeout-cap-resolve")
# Sync `def`, deliberately: this body has ZERO awaits and does blocking
# work (yaml read-modify-write, file-locked task.yaml writes, a process
# spawn). Starlette runs `async def` path-ops ON the event loop, so as
# `async def` it stalled the same loop serving /api/tasks/{id}/state, the
# /ws push and the inline /mcp/v1 mount. Sync path-ops go to the
# threadpool instead. Same remedy already applied to the hot READ
# endpoints (active_roles / get_task_state_endpoint / get_task_snapshot);
# the write half was never swept.
def resolve_subtask_timeout_cap(
    task_id: str, subtask_id: str, body: TimeoutCapResolveRequest,
):
    """Resolve a subtask parked in the ``timeout_cap`` awaiting state.

    Four actions, one endpoint:
      * ``extend_and_retry`` — stage a one-shot wall-clock override in
        ``<task_dir>/.timeout-overrides.json`` (dispatcher reads + drops
        on next dispatch), then reset the subtask to ``pending`` with
        ``retries=0`` so the C5 guard releases it.
      * ``mark_done`` — flip to ``done`` immediately; downstream
        dependents proceed on their normal schedule.
      * ``skip`` — flip to ``skipped``. A SATISFIED status, so dependents
        stay dispatchable: an explicit skip means "proceed without this".
      * ``permanent_fail`` — mark ``failed`` and emit
        ``subtask_failed_permanently``. Dependents stay ``pending`` and are
        derived as blocked-upstream; retrying this subtask green revives them.

    All four clear the ``timeout_cap`` awaiting block (status flips back
    to ``active``) and respawn the engine if it has exited.
    """
    _validate_task_id(task_id)
    import yaml as _yaml

    task_dir = TASKS_DIR / task_id
    plan_path = task_dir / "plan.yaml"
    if not task_dir.exists() or not plan_path.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "override")  # F3 — closed tasks stay closed

    action = (body.action or "").strip().lower()
    if action not in {"extend_and_retry", "mark_done", "skip", "permanent_fail"}:
        raise HTTPException(
            422,
            f"action={body.action!r} not one of "
            "extend_and_retry / mark_done / skip / permanent_fail",
        )

    # Locate the subtask + its role (needed for the default extension).
    from okuro.orchestrator.state import (
        load_task as _load_task,
        update_subtask as _update_subtask,
        append_log as _append_log,
    )
    task = _load_task(task_id, TASKS_DIR)
    target_subtask = None
    for ph in task.phases:
        for st in ph.subtasks:
            if st.id == subtask_id:
                target_subtask = st
                break
        if target_subtask:
            break
    if target_subtask is None:
        raise HTTPException(404, f"Subtask {subtask_id} not on task {task_id}")

    now_iso = datetime.utcnow().isoformat()

    if action == "extend_and_retry":
        # Resolve the timeout: explicit value > per-role default.
        if body.extended_timeout_s and int(body.extended_timeout_s) > 0:
            new_timeout = int(body.extended_timeout_s)
        else:
            new_timeout = _default_extended_timeout(target_subtask.role or "")
        # Stage the sidecar override. Dispatcher one-shot-consumes on
        # next dispatch via _read_timeout_override / _consume_timeout_override.
        sidecar = task_dir / ".timeout-overrides.json"
        try:
            existing = {}
            if sidecar.exists():
                existing = json.loads(sidecar.read_text(encoding="utf-8") or "{}")
                if not isinstance(existing, dict):
                    existing = {}
            existing[subtask_id] = new_timeout
            sidecar.write_text(json.dumps(existing), encoding="utf-8")
        except Exception as exc:
            raise HTTPException(500, f"Failed to stage timeout override: {exc}")
        # Reset retries so C5's max_retries guard releases the subtask.
        _update_subtask(task_id, subtask_id, {
            "status": "pending",
            "retries": 0,
            "error": "",
            "started_at": "",
            "completed_at": "",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_timeout_cap_resolved",
            "subtask": subtask_id,
            "action": "extend_and_retry",
            "extended_timeout_s": new_timeout,
        }, TASKS_DIR)

    elif action == "mark_done":
        _update_subtask(task_id, subtask_id, {
            "status": "done",
            "completed_at": now_iso,
            "error": "",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_done",
            "subtask": subtask_id,
            "via": "timeout_cap_mark_done",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_timeout_cap_resolved",
            "subtask": subtask_id,
            "action": "mark_done",
        }, TASKS_DIR)

    elif action == "skip":
        _update_subtask(task_id, subtask_id, {
            "status": "skipped",
            "completed_at": now_iso,
            "error": "user skipped via timeout_cap resolve",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_skipped",
            "subtask": subtask_id,
            "via": "timeout_cap_skip",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_timeout_cap_resolved",
            "subtask": subtask_id,
            "action": "skip",
        }, TASKS_DIR)
        # No cascade write. `skipped` is a SATISFIED status, so dependents
        # remain dispatchable exactly as they were before — an explicit user
        # skip means "proceed without this", not "kill the subtree".

    else:  # permanent_fail
        _update_subtask(task_id, subtask_id, {
            "status": "failed",
            "completed_at": now_iso,
            "error": "user marked permanent_fail via timeout_cap resolve",
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_failed_permanently",
            "subtask": subtask_id,
            "via": "timeout_cap_permanent_fail",
            "retries": target_subtask.retries,
        }, TASKS_DIR)
        _append_log(task_id, {
            "type": "subtask_timeout_cap_resolved",
            "subtask": subtask_id,
            "action": "permanent_fail",
        }, TASKS_DIR)
        # Dependents stay `pending` and are derived as blocked-upstream. If the
        # user later retries this subtask green, they revive on their own.
        try:
            from okuro.orchestrator.state import blocked_upstream_ids
            _blocked = sorted(blocked_upstream_ids(_load_task(task_id, TASKS_DIR)))
            if _blocked:
                _append_log(task_id, {
                    "type": "subtasks_blocked_upstream",
                    "trigger": subtask_id,
                    "blocked_count": len(_blocked),
                    "blocked_ids": _blocked,
                    "note": "derived, not persisted — retrying the trigger revives these",
                }, TASKS_DIR)
        except Exception as exc:
            logger.warning(
                "timeout_cap permanent_fail blocked-upstream derive failed: %r", exc,
            )

    # Clear awaiting + flip status back to active so the engine resumes.
    try:
        task_reloaded = _load_task(task_id, TASKS_DIR)
        if task_reloaded.awaiting is not None and task_reloaded.awaiting.kind == "timeout_cap":
            _clear_awaiting_resumable(task_reloaded, TASKS_DIR, new_status="active")
    except Exception as exc:
        logger.warning("timeout_cap clear_awaiting skipped: %r", exc)

    pid = None
    if not _is_orchestrator_running(task_id):
        try:
            # P4.10 — coupled like the others (`_clear_awaiting_resumable`
            # above only warns on failure). R7 — locked + atomic.
            from okuro.orchestrator.state import update_task_fields
            update_task_fields(task_id, task_dir.parent, {"status": "active"})
        except Exception:
            pass
        cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--resume", task_id]
        pid = spawn_orchestrator(cmd, task_id)

    return {
        "status": "resolved",
        "task_id": task_id,
        "subtask_id": subtask_id,
        "action": action,
        "engine_pid": pid,
    }


# -- Checkpoint Endpoints --

@app.get("/api/tasks/{task_id}/checkpoints")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_checkpoints(task_id: str):
    """List all checkpoints for a task."""
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")

    from okuro.orchestrator.api.projection import restore_warning
    from okuro.orchestrator.checkpoint import list_checkpoints
    checkpoints = list_checkpoints(task_id, TASKS_DIR)
    rows = []
    for cp in checkpoints:
        row = cp.to_dict()
        row["restore_warning"] = restore_warning(row)   # B8 (X04)
        rows.append(row)
    return {
        "task_id": task_id,
        "checkpoints": rows,
        "count": len(checkpoints),
    }


@app.post("/api/tasks/{task_id}/restore/{checkpoint_id}")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def restore_task_checkpoint(task_id: str, checkpoint_id: str,
                            confirm: bool = Query(False)):
    """Restore task state from a checkpoint.

    B8 (X04) — a restore puts back the task's files only: documents in the
    brain, jobs that ran (downloads) and Recipes made live stay. The owner is
    told BEFORE it happens: without ``confirm=true`` the answer is a 409
    carrying the question and what is not undone (words from the feed). A
    run whose machine work still runs is refused — the job would outlive the
    plan it belongs to, and the restored plan would start it a second time.
    """
    _validate_task_id(task_id)
    task_dir = TASKS_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(404, f"Task {task_id} not found")
    _refuse_revive(task_dir, "restore")  # F3 — closed tasks stay closed

    if _is_orchestrator_running(task_id):
        raise HTTPException(409, f"Task {task_id} is currently running. Stop it before restoring.")

    from okuro.jobs import runner as _job_runner
    from okuro.orchestrator.api.projection import MESSAGES, restore_warning
    from okuro.orchestrator.checkpoint import list_checkpoints, restore_checkpoint

    if _job_runner.runner().unsettled_for_task(task_id):
        return JSONResponse(status_code=409, content={
            "code": "machine_running", "detail": MESSAGES["restore.machine_running"]})
    cp = next((c for c in list_checkpoints(task_id, TASKS_DIR) if c.id == checkpoint_id), None)
    if cp is None:
        raise HTTPException(400, f"Checkpoint {checkpoint_id} not found")
    warning = restore_warning(cp.to_dict())
    if not confirm:
        return JSONResponse(status_code=409, content={
            "code": "confirm_restore", "title": warning["title"], "detail": warning["text"],
            "confirm": f"/api/tasks/{task_id}/restore/{checkpoint_id}?confirm=true"})

    success, message = restore_checkpoint(task_id, checkpoint_id, TASKS_DIR)

    if not success:
        raise HTTPException(400, message)

    log_path = task_dir / "log.jsonl"
    event = {
        "type": "checkpoint_restored",
        "checkpoint_id": checkpoint_id,
        "message": message,
        "ts": datetime.utcnow().isoformat(),
    }
    _append_task_log(log_path, event)

    logger.info(f"Task {task_id} restored to checkpoint {checkpoint_id}")
    return {"status": "restored", "task_id": task_id, "checkpoint_id": checkpoint_id,
            "message": message, "not_undone": warning["text"]}


# -- Viewer Profile Endpoint --

@app.get("/api/viewer-profile")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def viewer_profile(recipient: str = Query(default="self"), context: str = Query(default="personal")):
    """Resolve the full rendering profile for an output."""
    try:
        from okuro.sense.rendering import resolve_output_profile
        return resolve_output_profile(recipient=recipient, context=context)
    except Exception as e:
        logger.warning(f"viewer-profile failed: {e}")
        return _VIEWER_PROFILE_FALLBACK


_VIEWER_PROFILE_FALLBACK = {
    "structure": {
        "preset": "focuser",
        "visual": {"font_scale": 1.0, "contrast": "standard", "animation": "reduced", "size_contrast": "extreme", "whitespace": "spacious"},
        "layout": {"content_pattern": "drill-down", "hierarchy": "progressive-disclosure", "items_per_level": 7, "one_focus_per_screen": True},
        "information": {"context_treatment": "on-demand", "truncation": "title-only", "show_ids": False, "section_numbering": False},
        "interaction": {"action_language": "soft", "max_options": 3, "consistency": "strict", "edit_before_act": True, "navigation": "drill-in-out"},
    },
    # The shipped design system. Was `architecture-noir`, a v0 profile, with a
    # `paint_path` beside it that nothing ever read.
    "paint": "okuro-ds",
    "recipient": "self",
    "context": "personal",
}


@app.get("/api/tools")
# Sync `def`: this body has ZERO awaits. Starlette runs `async def`
# path-ops ON the event loop, so a synchronous body there stalls the same
# loop serving the /ws push and the inline /mcp/v1 mount subagents call.
# Sync path-ops go to the threadpool instead. Swept 2026-07-27 by AST
# (`tests/orchestrator/api/test_no_blocking_async_handlers.py` re-derives
# the set, so a new handler cannot reintroduce the pattern unnoticed).
def get_tools():
    """Get the tool registry."""
    if not TOOLS_REGISTRY.exists():
        return {"tools": {}, "role_defaults": {}}
    with open(TOOLS_REGISTRY) as f:
        registry = yload(f)
    return registry


@app.get("/api/tools/catalog")
async def get_tools_catalog():
    """Rich tool catalog for the /agents Tools tab.

    Introspects the okuro MCP registry (`okuro.mcp._registry`) to return
    every tool's name, namespace, description, and input schema. Also
    returns a namespace→description map and a tool→[role_id] reverse
    lookup derived from each role's `tools` JSON column.

    Response shape:
    {
      "tools": [{"name", "namespace", "description", "input_schema"}, ...],
      "namespaces": {"sense": "...", "cortex": "...", ...},
      "tool_roles": {"write_memory": ["role_a", "role_b"], ...},
      "count": 78
    }
    """
    try:
        from okuro.mcp._registry import list_tools_impl, _dispatch
        tools = await list_tools_impl()
    except Exception as e:
        logger.warning(f"Tool catalog introspection failed: {e}")
        return {"tools": [], "namespaces": {}, "tool_roles": {}, "count": 0}

    # Namespace descriptions come from the canon yaml if available.
    ns_descriptions: dict[str, str] = {}
    try:
        from okuro.canon import registry as canon_registry
        canon_tools = canon_registry.list_tools()
        for entry in canon_tools:
            for mod_key, mod_info in (entry.get("modules") or {}).items():
                desc = mod_info.get("description", "")
                if desc and mod_key not in ns_descriptions:
                    ns_descriptions[mod_key] = desc
    except Exception as e:
        logger.debug(f"Canon namespace enrichment skipped: {e}")

    # Build tool→roles reverse lookup from okuro.db `roles` table.
    tool_roles: dict[str, list[str]] = {}
    try:
        from okuro.db import get_db
        db = get_db()
        rows = db.fetchall("SELECT role_id, tools FROM roles")
        for row in rows:
            role_id = row["role_id"]
            raw = row["tools"] or "[]"
            try:
                tool_list = json.loads(raw) if isinstance(raw, str) else (raw or [])
            except (json.JSONDecodeError, TypeError):
                tool_list = []
            if not isinstance(tool_list, list):
                continue
            for t in tool_list:
                if not isinstance(t, str):
                    continue
                tool_roles.setdefault(t, []).append(role_id)
    except Exception as e:
        logger.debug(f"Role→tools map skipped: {e}")

    # Assemble catalog list.
    catalog = []
    for t in tools:
        ns, _handler = _dispatch.get(t.name, ("unknown", None))
        catalog.append({
            "name": t.name,
            "namespace": ns,
            "description": t.description or "",
            "input_schema": t.inputSchema or {},
            "roles": sorted(tool_roles.get(t.name, [])),
        })

    catalog.sort(key=lambda e: (e["namespace"], e["name"]))

    return {
        "tools": catalog,
        "namespaces": ns_descriptions,
        "tool_roles": tool_roles,
        "count": len(catalog),
    }


# -- Roles Endpoints --
# Moved to okuro.orchestrator.api.roles (subagent #13). All list/detail/CRUD
# plus knowledge + maintenance live there now — this file only wires the router.


# -- WebSocket Endpoint --

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket for real-time task events.

    Joins the state pool: receives task-scoped events for tasks it has
    subscribed to, plus cross-task state_change notifications. Does NOT
    receive global agent_activity — that lives on /ws/activity.
    """
    if not _require_ws_auth(websocket):
        await websocket.close(code=1008, reason="bearer required")
        return
    await ws_manager.connect_state(websocket)

    try:
        await websocket.send_json({
            "type": _WS_ENVELOPE_CONNECTED,
            "timestamp": datetime.utcnow().isoformat(),
        })

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")

            if msg_type == "subscribe":
                task_id = data.get("task_id")
                channels = data.get("channels", [])
                # Replay-from-cursor: the client sends the highest snapshot
                # seq it has already applied. We skip pushing a snapshot it
                # already has (and any older one), so a reconnect replays
                # only what the client missed — no redundant payload, no
                # backwards push. Absent/0 → replay unconditionally.
                try:
                    client_last_seq = int(data.get("last_seq") or 0)
                except (TypeError, ValueError):
                    client_last_seq = 0

                if task_id:
                    await ws_manager.subscribe(websocket, task_id)

                for ch in channels:
                    if ch.startswith("task:"):
                        await ws_manager.subscribe(websocket, ch.split(":", 1)[1])

                await websocket.send_json({
                    "type": _WS_ENVELOPE_SUBSCRIBED,
                    "task_id": task_id,
                    "channels": channels,
                })

                # Subscribe-time state replay — push the current snapshot +
                # last-known orchestrator_state directly to this socket so a
                # fresh page load / reload during a mid-flight LLM call sees
                # current truth immediately instead of waiting for the next
                # broadcast (which may be minutes away during a long
                # decompose / critic / scorer call). DP10: structural — works
                # for ALL awaiting kinds + task states; the subscribe path is
                # a generic "give me current truth" handshake. Best-effort:
                # send failures here are logged but do not break the socket
                # loop.
                replay_targets = []
                if task_id:
                    replay_targets.append(task_id)
                for ch in channels:
                    if ch.startswith("task:"):
                        ch_task = ch.split(":", 1)[1]
                        if ch_task and ch_task not in replay_targets:
                            replay_targets.append(ch_task)

                for replay_task_id in replay_targets:
                    try:
                        # P3.5 — off the event loop. This is the WS handler (an
                        # async def), and read_task_snapshot is a sync function
                        # that re-reads task.yaml + plan.yaml + log.jsonl on a
                        # cache miss — once per replay target, on every
                        # subscribe. The sibling read at the /snapshot endpoint
                        # is a sync `def` path-op, so Starlette threadpools it
                        # already; this was the one site still on the loop.
                        snap = await asyncio.to_thread(
                            read_task_snapshot, Path(TASKS_DIR) / replay_task_id
                        )
                        # Honor the client cursor: only replay a snapshot
                        # strictly newer than what the client already applied.
                        if snap is not None and int(snap.get("seq") or 0) > client_last_seq:
                            await websocket.send_text(json.dumps({
                                "type": _WS_ENVELOPE_SNAPSHOT,
                                "task_id": replay_task_id,
                                "snapshot": snap,
                                "trigger": "subscribe_replay",
                                "timestamp": datetime.utcnow().isoformat(),
                            }, default=str))
                    except Exception as exc:
                        logger.debug(
                            f"subscribe-replay snapshot failed for {replay_task_id}: {exc}"
                        )

                    # Replay this task's cached last orchestrator_state envelope
                    # so the OkuroThinker activity pill is populated on connect
                    # — without this, a reload mid-LLM-call shows an idle
                    # widget even though the engine is actively thinking. The
                    # FE pill seq-guards it, so a stale frame is harmless.
                    cached_state = ws_manager._last_orchestrator_state_msg.get(replay_task_id)
                    if cached_state is not None:
                        try:
                            await websocket.send_text(json.dumps(cached_state, default=str))
                        except Exception as exc:
                            logger.debug(
                                f"subscribe-replay orchestrator_state failed for {replay_task_id}: {exc}"
                            )

            elif msg_type == "ping":
                await websocket.send_json({
                    "type": _WS_ENVELOPE_PONG,
                    "timestamp": datetime.utcnow().isoformat(),
                })

    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        await ws_manager.disconnect(websocket)


@app.websocket("/ws/activity")
async def websocket_activity(websocket: WebSocket):
    """Global activity stream — no subscribe handshake required.

    Emits everything broadcast_activity() touches: agent_activity (tool_use /
    text / mcp_tool_call from telemetry tail) and any event pushed through
    broadcast_agent_event. Intentionally isolated from the /ws state pool
    so task-detail pages cannot receive cross-task activity here.
    """
    if not _require_ws_auth(websocket):
        await websocket.close(code=1008, reason="bearer required")
        return
    await ws_manager.connect_activity(websocket)
    try:
        await websocket.send_json({
            "type": _WS_ENVELOPE_CONNECTED,
            "channel": "activity",
            "timestamp": datetime.utcnow().isoformat(),
        })
        while True:
            # We accept but ignore pings/other messages; this channel is read-only.
            data = await websocket.receive_json()
            if data.get("type") == "ping":
                await websocket.send_json({
                    "type": _WS_ENVELOPE_PONG,
                    "timestamp": datetime.utcnow().isoformat(),
                })
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception as e:
        logger.error(f"WebSocket /ws/activity error: {e}")
        await ws_manager.disconnect(websocket)


# -- Inline-session HTTP MCP mount (wave 3a) --
# Mounted under /mcp/v1 so CLI subprocesses spawned by bridge_stream_start
# can reach okuro's tool registry over loopback with a per-session bearer.
# The global BearerAuthMiddleware skips /mcp/* (exempt prefix) so the
# inline mount's own InlineMcpBearerMiddleware is the single auth point.
try:
    from okuro.mcp.inline_http import mount_inline_mcp

    mount_inline_mcp(app)
except Exception:
    logger.exception("inline MCP mount failed — inline web sessions disabled")


# -- Inline-session SSE + control routes (wave 3c) --
# Mounted under /api/sessions so the browser can stream events and
# resolve approvals over the per-session bearer. The global bearer
# middleware exempts /api/sessions/ (see _AUTH_EXEMPT_PREFIXES) so the
# sub-app's own _SessionBearerMiddleware is the single auth point.
try:
    from okuro.web.session_sse import mount_sessions_routes

    mount_sessions_routes(app)
except Exception:
    logger.exception("inline session SSE mount failed — browser approval flow disabled")


# -- Prism kit gallery (static) --
# Serve the prism component/layout kit (src/okuro/prism/kit/) at /prism-kit so
# the standalone specimen HTML (gallery/*.html) renders in-app with its relative
# ../board/*.css + component-manifest.json resolving as siblings. A non-/api path
# is bearer-exempt (see BearerAuthMiddleware), so it loads in the browser. MUST
# be registered before mount_spa so the SPA catch-all doesn't shadow it.
try:
    from fastapi.staticfiles import StaticFiles as _StaticFiles
    import okuro.prism as _prism_pkg

    _kit_dir = Path(_prism_pkg.__file__).resolve().parent / "kit"
    if _kit_dir.is_dir():
        app.mount(
            "/prism-kit",
            _StaticFiles(directory=_kit_dir, html=True),
            name="prism-kit",
        )
except Exception:
    logger.exception("prism kit gallery mount failed — /prism-kit disabled")


# -- SPA Static Mount (MUST be last: catch-all shadows any route added after it) --
mount_spa(app)


# -- Entrypoint --

if __name__ == "__main__":
    # The service runs ``-m okuro.orchestrator.api.serve``; see that module for
    # why. This block only covers a direct ``-m okuro.orchestrator.api.main``,
    # and it has to fix the same defect, or the old command keeps shipping it.
    #
    # runpy registered this file as ``__main__`` ONLY. Binding the canonical
    # name to the SAME module object first means serve.py's import of it is a
    # lookup, not a second execution — so there is one module object either
    # way, and every lazy ``from okuro.orchestrator.api.main import ...`` at
    # runtime resolves to the copy actually being served.
    sys.modules.setdefault("okuro.orchestrator.api.main", sys.modules["__main__"])

    from okuro.orchestrator.api.serve import main as _serve

    _serve()
