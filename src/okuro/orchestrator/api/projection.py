# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B6 shared status feed — the ONE server projection every surface
#   renders: honest task / step / part / question states from one word table,
#   the real model per part, documents per part, questions with answers, the
#   "now" line + heartbeat, what okuro needs, and owner vs operator level per
#   field. Additive: rides in the snapshot as `projection`; nothing existing
#   changes shape.
# index: STATE_TABLE + state_view | MESSAGES | lint (owner_text_problems,
#   quote) | task state (task_state_key) | job progress (part_progress,
#   job_progress_text) | steps + parts | worker | documents |
#   questions | permission (permission_view) | heartbeat (refresh_live_fields) |
#   build_projection |
#   unreadable_projection | summary_state
# AGENT_HEADER_END -->
"""The shared status feed (orchestrator fix plan B6; handover b41e093c §3, §4).

**Contract.** ``build_projection`` returns one dict, carried in the task
snapshot under ``projection``. Every surface (Pipeline, Process, phone, inbox,
list row) renders it; none counts or words state itself (RQ6, RQ34).

**Levels.** Every object keeps what an OWNER reads at its top level and puts
operator data (role ids, raw codes, CLI/provider names, endpoints, raw ids)
under an ``operator`` key, which is closed by default in the UI (RQ14). Keys in
:data:`MACHINE_KEYS` (ids, timestamps, tones, enum keys, urls) are never shown
as text. Owner text is either okuro's own words (:data:`OWNER_TEXT_KEYS`,
linted strictly by :func:`owner_text_problems`) or QUOTED content written by an
AI or a plan author (:data:`QUOTED_KEYS`: titles, issues, plan option labels),
which is cleaned of ids / JSON / placeholders by :func:`quote` but otherwise
shown as written.

**Honest states (R6).** A step whose parts were all skipped reads Skipped, not
Done; a step of a cancelled or owner-stopped task that never ran reads Stopped,
not Pending; a step whose parts were all superseded reads Replaced; a task the
owner stopped (``effect: stop`` ADR) or cancelled reads Stopped (W1), never
Done. B4 — the engine now PERSISTS these (task ``stopped``, phase ``replaced``
/ ``stopped`` / ``skipped``, a failed part holding its step, ``revisions``);
the feed reads the persisted word first and derives it only for tasks written
before B4. A plan-change question phase (``kind: plan_change``) is a plan
change, not a step: it never counts in progress; ``plan_changes`` lists every
revision.
"""

from __future__ import annotations

import contextvars
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from okuro.orchestrator.gate_messages import (
    NOT_A_FAILED_CHECK_REASONS, blocked_step_words, step_label,
)
from okuro.orchestrator.run_model import job_kind_word, model_display, role_name
from okuro.resolve import coerce

# ── one word table: element × state → word, tone, motion (§4b, §4c, W1) ───

#: (element, key) → (spec id, owner word, tone, motion when live).
#: Tones: neutral | accent | info | attention | warning | success | error.
#: Motion: none | pulse_status | pulse_focus | progress | elapsed | spinner —
#: a LIVE motion only; :func:`refresh_live_fields` drops it to none when no
#: event arrived for 2 min (MR1, MR9).
STATE_TABLE: dict[tuple[str, str], tuple[str, str, str, str]] = {
    # task — §4b, 12 states
    ("task", "not_started"): ("ST-not-started", "Not started", "neutral", "none"),
    ("task", "planning"): ("ST-planning", "Planning", "accent", "pulse_status"),
    ("task", "working"): ("ST-working", "Working", "accent", "pulse_focus"),
    ("task", "machine"): ("ST-machine", "okuro at work", "info", "progress"),
    ("task", "machine_queued"): ("ST-machine-queued", "Waiting for its turn", "info", "none"),
    ("task", "needs_you"): ("ST-needs-you", "Needs you", "attention", "none"),
    ("task", "retrying"): ("ST-retrying", "Trying again", "info", "none"),
    ("task", "interrupted"): ("ST-interrupted", "Interrupted", "warning", "none"),
    ("task", "done"): ("ST-done", "Done", "success", "none"),
    ("task", "partly_done"): ("ST-partly-done", "Partly done", "warning", "none"),
    ("task", "stopped"): ("ST-stopped", "Stopped", "neutral", "none"),
    ("task", "failed"): ("ST-failed", "Failed", "error", "none"),
    # step — §4c step card
    ("step", "not_started"): ("STEP-not-started", "Not started", "neutral", "none"),
    ("step", "working"): ("STEP-working", "Working", "accent", "pulse_focus"),
    ("step", "machine"): ("STEP-machine", "okuro at work", "info", "progress"),
    ("step", "machine_queued"): ("STEP-machine-queued", "Waiting for its turn", "info", "none"),
    ("step", "needs_you"): ("STEP-needs-you", "Needs you", "attention", "none"),
    ("step", "will_ask"): ("STEP-will-ask", "Will ask you here", "neutral", "none"),
    ("step", "done"): ("STEP-done", "Done", "success", "none"),
    ("step", "failed"): ("STEP-failed", "Failed", "error", "none"),
    ("step", "skipped"): ("STEP-skipped", "Skipped", "neutral", "none"),
    ("step", "replaced"): ("STEP-replaced", "Replaced", "neutral", "none"),
    ("step", "stopped"): ("STEP-stopped", "Stopped", "neutral", "none"),
    # B4 (P10) — a plan-change question phase is a plan change, not a step.
    ("step", "plan_change"): ("STEP-plan-change", "Plan change", "neutral", "none"),
    # B5 — a plan-change card (``plan_changes``): made, or waiting for you.
    ("plan_change", "applied"): ("PC-applied", "Applied", "neutral", "none"),
    ("plan_change", "proposed"): ("PC-proposed", "Proposed", "attention", "none"),
    # A plan change put to the owner and answered keep / stop: not made.
    ("plan_change", "kept"): ("PC-kept", "Kept", "neutral", "none"),
    ("plan_change", "stopped"): ("PC-stopped", "Stopped", "neutral", "none"),
    # A step asked for a plan change; the check runs when its step ends.
    ("plan_change", "pending"): ("PC-pending", "To be checked", "neutral", "none"),
    # B8 (P12) — an owner follow-up the planner could not plan.
    ("plan_change", "failed"): ("PC-failed", "Failed", "error", "none"),
    # part — §4c part row
    ("part", "not_started"): ("PART-not-started", "Not started", "neutral", "none"),
    ("part", "working"): ("PART-working", "AI working", "accent", "pulse_focus"),
    ("part", "quality_check"): ("PART-quality-check", "Quality check running", "accent", "pulse_focus"),
    ("part", "machine"): ("PART-machine", "okuro at work", "info", "progress"),
    ("part", "machine_queued"): ("PART-machine-queued", "Waiting for its turn", "info", "none"),
    ("part", "needs_you"): ("PART-needs-you", "Needs your approval", "attention", "none"),
    ("part", "quality_needs_you"): ("PART-quality-needs-you", "Quality check: needs you", "attention", "none"),
    # Owner decision 2026-10-12 — the part's AI put a question to the owner and
    # was not retried (retries = A).
    ("part", "asks_you"): ("PART-asks-you", "Asks you a question", "attention", "none"),
    ("part", "retrying"): ("PART-retrying", "Trying again", "info", "none"),
    ("part", "parked"): ("PART-parked", "Waiting for okuro's work", "info", "none"),
    ("part", "done"): ("PART-done", "Done", "success", "none"),
    ("part", "failed"): ("PART-failed", "Failed", "error", "none"),
    ("part", "skipped"): ("PART-skipped", "Skipped", "neutral", "none"),
    ("part", "replaced"): ("PART-replaced", "Replaced", "neutral", "none"),
    ("part", "stopped"): ("PART-stopped", "Stopped", "neutral", "none"),
    # question — §4c question card
    ("question", "open"): ("Q-open", "Open", "attention", "none"),
    ("question", "will_ask"): ("Q-will-ask", "Will ask", "neutral", "none"),
    ("question", "answered"): ("Q-answered", "Answered", "neutral", "none"),
    ("question", "skipped"): ("Q-skipped", "Skipped", "neutral", "none"),
    ("question", "no_longer_needed"): ("Q-no-longer-needed", "No longer needed", "neutral", "none"),
    ("question", "no_longer_valid"): ("Q-no-longer-valid", "No longer valid", "warning", "none"),
    ("question", "closed_with_task"): ("Q-closed", "Closed with the task", "neutral", "none"),
}


def state_view(element: str, key: str) -> dict:
    sid, word, tone, motion = STATE_TABLE[(element, key)]
    return {"key": key, "id": sid, "word": word, "tone": tone, "motion": motion}


# ── one sentence table (RQ34) ─────────────────────────────────────────────

MESSAGES: dict[str, str] = {
    "needs.nothing": "Nothing needed from you",
    "needs.answer": "Your answer: {subject}",
    "needs.decide": "Decide whether the gaps matter.",
    "needs.continue": "Continue when you are ready.",
    "needs.restarts": "Nothing — okuro restarts it by itself.",
    "needs.read": "Read why it failed.",
    "why.not_started": "Not started yet.",
    "why.planning": "okuro is planning the steps.",
    "why.working": "{worker} is working on {step}.",
    "why.working_plain": "Work is in progress on {step}.",
    "why.machine": "okuro is doing a {kind} for {step}.",
    "why.machine_queued": "The {kind} for {step} waits for its turn.",
    "why.retrying": "{step} broke off; okuro tries again at {time}.",
    "why.done": "All {n} steps finished.",
    "why.done_skipped": "{n} steps finished; {s} skipped by your answers.",
    "why.stopped_plan": "The plan was rejected, so nothing ran.",
    "why.stopped_answer": "Stopped by the answer at {step}; later steps did not run.",
    "why.cancelled": "The task was cancelled; later steps did not run.",
    "why.cancelled_machine": "The task was cancelled; later steps did not run. "
                             "okuro also stopped its work.",
    # B8 (I04, RQ31) — what a stop did, in the stop answer.
    "stop.title": "Stopped",
    "stop.title_machine": "Stopped — the {kind} stopped too",
    "stop.text": "Nothing else was running.",
    "stop.text_machine": "okuro also stopped its work.",
    "stop.noop_title": "Already ended",
    "stop.noop_text": "The task had already ended; nothing else was running.",
    "why.partly.failed": "{step} did not finish: {reason}",
    "why.partly.unreviewed": "{step} was accepted without a passed quality check.",
    "why.partly.findings": "{step} finished with open points from the quality check.",
    "why.partly.stranded": "Steps after a failure did not run.",
    "why.partly.generic": "Some work did not finish.",
    "why.failed": "{reason}",
    "why.failed_generic": "The run failed.",
    # B8 (I02) — a crash: when it broke, and which restart this is.
    "why.crash": "The run broke off at {time} UTC; okuro restarts it (try {n} of {budget}).",
    "why.crash_plain": "The run broke off; okuro restarts it (try {n} of {budget}).",
    "why.restarts_exhausted": "The run broke off at {time} UTC; okuro tried {budget} times "
                              "and stopped trying.",
    "why.restarts_exhausted_plain": "The run broke off; okuro tried {budget} times and "
                                    "stopped trying.",
    # B8 (I03) — okuro restarts under the run (new code): nothing is lost.
    "why.restart_in_progress": "Paused for an okuro update; it resumes by itself. "
                               "The restart does not count as a failed try.",
    "needs.resumes": "Nothing — okuro resumes by itself.",
    "why.interrupted": "The run was interrupted: {reason}",
    "why.interrupted_generic": "The run was interrupted.",
    "focus.working": "{worker} is working — {step}",
    "focus.machine": "{kind} — {step}",
    "focus.machine_progress": "{kind} — {step} · {progress}",
    "focus.needs_you": "Needs you: {subject}",
    "focus.closed": "{word} — {why}",
    "progress.running": "Step {k} of {n}",
    "progress.closed": "Ran {k} of {n} steps",
    "progress.closed_skipped": "Ran {k} of {n} steps · {s} skipped by your answers",
    # Owner report 2026-10-12 — a job's own progress (okuro.jobs.progress):
    # GB with a known total (MR5: a bar), else bytes so far and the time.
    "progress.bytes": "{done} of {total} GB",
    "progress.bytes_so_far": "{done} GB so far",
    "progress.bytes_elapsed": "{done} GB in {elapsed}",
    "job.downloading": "Downloading {what} · {progress}",
    "job.downloading_named": "Downloading the {what} · {progress}",
    "job.downloading_plain": "Downloading · {progress}",
    "heartbeat.no_news": "No news for {m} min — still running",
    "heartbeat.just_now": "Last update just now",
    "heartbeat.minutes": "Last update {n} min ago",
    "heartbeat.hours": "Last update {n} h ago",
    "heartbeat.days": "Last update {n} days ago",
    "worker.ai": "{role} · {model}",
    "worker.machine": "okuro · {kind}",
    "worker.quality_check": "Quality check",
    "model.alias_at_run": "{family} (version not recorded)",
    "model.none": "model not recorded",
    "question.why.open": "{step} waits for your answer before it runs.",
    "question.why.plan": "Nothing runs until you approve the plan.",
    "question.why.download": "The next step downloads files; only your answer allows it.",
    "question.why.reasked": "Asked again: {what}. Your earlier answer does not cover this "
                            "download; only your answer allows it.",
    # The owner's advance download permission from Try (P1 = A, P2 = A).
    "permission.text": "You allowed downloads up to {gb} GB",
    "permission.why": "Given on Try: covers the download of the model you tried and the "
                      "draft Module okuro makes for it. Going live always asks you.",
    "question.why.not_covered": "You allowed downloads up to {gb} GB without asking, but "
                                "{gap} — only your answer allows it.",
    "gap.over_budget": "this download is bigger",
    "gap.unknown_size": "the size of this download is unknown",
    "gap.other_model": "this is another model than the one you tried",
    "gap.nodes": "this adds node packs you did not allow",
    "gap.other": "this download is not covered",
    "question.why.live": "Going live changes what Make uses; only your answer allows it.",
    "question.why.will_ask": "Will ask you at {step}, once {basis} is finished.",
    "question.why.will_ask_plain": "Will ask you when the run reaches {step}.",
    "question.why.closed": "The task ended before this was asked.",
    "question.who.only_you": "Only you can answer this.",
    "question.who.you_or_rules": "You, or your run rules while you are away.",
    "question.reason.no_longer_needed": "An earlier answer made it unnecessary.",
    "question.reason.replaced": "Its step was replaced by a plan change.",
    "question.reason.no_longer_valid": "The plan changed after this answer, so it no longer covers the work.",
    "option.continue": "{step} runs next.",
    "option.stop": "The task stops here; later steps do not run.",
    "option.skip_to": "Skips ahead to {step}; the steps in between do not run.",
    "option.replan": "okuro uses the new plan.",
    "option.replan_revert": "okuro keeps the current plan.",
    "option.live": "This Recipe version goes live.",
    # Go-live per Recipe (owner, 2026-10-15): one Recipe at a time.
    "question.why.live_recipe": "Recipe {n} of {of}. Going live changes what Make uses; only "
                                "your answer allows it.",
    "option.recipe.live": "This version goes live now; Make uses it from then on.",
    "option.recipe.improve": "Your note, with your ratings in Made, goes to the run. This "
                             "question comes back for the new version.",
    "option.recipe.drop": "This Recipe does not go live. The other Recipes are not affected.",
    "option.recipe.note": "Your note — what should change (needed for improve it)",
    # Owner decision C (2026-10-15): each judged result shows both prompts.
    "recipe.result.your_words": "Your words",
    "recipe.result.model_words": "What the model got",
    "recipe.result.same": "The same words — the Recipe sent them as written.",
    "recipe.result.none": "Not recorded for this result.",
    # O9 = A — the number an "allow up to M GB more" answer carries.
    "option.amount_gb": "GB more okuro may download",
    # a step parked waiting on the owner: its subject / why come from
    # gate_messages.blocked_step_words (one source, claims only with evidence)
    "retry.again": "The step runs again.",
    # WP A4 — an exit card's Stop (its Continue words ride in the card data)
    "exit.stop": "End this run.",
    "failed.subject": "{step}: {nf} of {n} parts failed",
    "failed.why": "A part failed and was not retried further; the step waits for you.",
    "failed.accept": "The run goes on without this part; the failure stays recorded.",
    "stuck.why": "No step is ready to run and none is in progress.",
    "part.parked": "The AI continues by itself when okuro's work finishes.",
    "part.queued_gpu": "Waits for a free GPU since {time} UTC.",
    "part.queued": "Waits for its turn since {time} UTC.",
    "part.queued_plain": "Waits for its turn.",
    "review.running": "Quality check {k} of {n} running",
    "review.fixing": "Quality check {k} of {n} did not pass — the AI is fixing it",
    "review.passed": "Quality check passed",
    "review.needs_you": "Quality check {k} of {n}: needs you",
    "review.not_passed": "Quality check did not pass — round {k} of {n}",
    "review.accepted": "Quality check did not pass — accepted anyway",
    "review.accepted_by": "Quality check did not pass — accepted by {who}",
    "step.accepted": "Accepted without a passed quality check.",
    # The check waited for the owner's answer to the AI's own question — it
    # never reads "did not pass" (MEASURED task-20261015-114946: the score
    # was PASS).
    "review.answered_accepted": "Quality check needed your answer — accepted anyway",
    "review.answered_accepted_by": "Quality check needed your answer — accepted by {who}",
    "step.accepted_answer": "Accepted while the quality check waited for your answer.",
    "agent_q.why": "The AI on {step} asked you this. The step waits for your answer.",
    "agent_q.why_passed": "The AI on {step} asked you this. The quality check found "
                          "nothing to fix — the step waits only for your answer.",
    "agent_q.retry": "The part runs again without your answer; it may ask again.",
    "agent_q.accept": "The step counts as done with the work as it is; that counts as "
                      "your answer.",
    "agent_q.decide": "The part runs again with your note as the answer.",
    # Owner decision A (2026-10-12) — a question a part's AI put to the owner.
    "owner_q.why": "The AI on {step} needs your answer: {reason}",
    "owner_q.why_partial": "The AI on {step} reported its work as partial and needs your answer.",
    "owner_q.why_partial_ctx": "The AI on {step} reported its work as partial and needs your "
                               "answer — {reason}.",
    "owner_q.why_plain": "The AI on {step} needs your answer.",
    "owner_q.carried": "You answered this in an earlier run; this run works with your answer.",
    "owner_q.linked": "You answered this on another run of the same schedule.",
    "owner_q.replaced": "The AI asked this again in other words.",
    "owner_q.free": "Your own words",
    "owner_q.redispatch": "{step} runs again with your answer.",
    "owner_q.next_try": "The AI's next try on {step} works with your answer.",
    "owner_q.next_run": "The next run works with your answer.",
    "owner_q.recorded": "Your answer is kept with the task.",
    "owner_q.more_answers": "{step} runs again once you have answered its other questions.",
    "owner_q.waits": "{step} stays parked until an okuro release has the change and you "
                     "press Retry.",
    "owner_q.noted_finished": "Your answer is kept with the task. {step} is finished and "
                              "does not run again.",
    "owner_q.noted_running": "Your answer is kept with the task. {step} goes on with what "
                             "it can do now.",
    "partial.subject": "{step}: the AI reported its work as partial",
    "partial.why": "The AI says it could not finish this step without you; the step waits for you.",
    "partial.issue": "It asks: {subject}",
    "partial.why_asks": "The AI could not finish this step without your answer, so it was "
                        "not tried again. Answer its question to run it again, or accept "
                        "the work as it is.",
    "partial.accept": "The run goes on with the work as it is; your question stays open.",
    "review.partial_accepted": "The AI reported its work as partial — accepted anyway",
    "review.partial_accepted_by": "The AI reported its work as partial — accepted by {who}",
    "why.partly.partial": "The AI reported {step} as partial; it was accepted without your answer.",
    # B8 (X04) — going back to a checkpoint: what it does NOT undo.
    "restore.title": "Go back to {checkpoint}?",
    "restore.checkpoint": "the state of {date} {time} UTC",
    "restore.not_undone": "Not undone: downloads, live Recipes, documents.",
    "restore.machine_running": "okuro is still working on it — stop the task first, "
                               "then go back.",
    # B8 (X01) — a screen answered a question that had moved on.
    "answer.stale_other_screen": "Already answered on another screen — answered first "
                                 "at {time} UTC.",
    "answer.stale_changed": "This question changed before your answer arrived (at {time} "
                            "UTC); nothing was changed — look again.",
    "answer.retry": "Try again",
    "answer.override": "Accept anyway",
    "answer.decide": "Try again with your note",
    "awaiting.why": "The run waits for your answer.",
    "plan_change.text": "Plan changed by {who} — {replaced} replaced, {added} added.",
    "plan_change.open": "A plan change waits for your answer.",
    "plan_change.closed": "A plan change was put to you.",
    "plan_change.follow_up": "Your follow-up was added",
    "plan_change.follow_up_why": "It runs after {step}.",
    "plan_change.follow_up_first": "It runs first.",
    "plan_change.kept_follow_up": "Plan change kept your follow-up",
    "plan_change.kept_follow_up_why": "The plan check read your follow-up before changing the plan.",
    "plan_change.kept_parts": "Plan change kept the parallel parts",
    "plan_change.kept_parts_why": "The parts that run side by side were carried over.",
    "plan_change.fan_out": "The parts that run side by side were added",
    "plan_change.replan": "Plan changed by {who}",
    "plan_change.workflow_fix": "Workflow version {rev} runs the steps not started yet",
    "plan_change.proposed": "Plan change proposed — needs you",
    "plan_change.proposed_fix": "Workflow version {to_rev} has a fix — needs you",
    "plan_change.proposed_drawn_why": "Your drawn workflow is never changed without asking.",
    "plan_change.proposed_fix_why": "This run stays on version {rev} until you answer.",
    "plan_change.proposed_why": "Nothing changes until you answer.",
    # U3 r2 — a plan change says what was found AND what it changes.
    "plan_change.consequence": "{finding}. What this changes: {what}",
    "plan_change.plans": "Plan {rev} → Plan {to_rev}",
    "plan_change.plans_kept": "Plan {rev} stays",
    "plan_change.kept": "Plan change not made — the current plan stays",
    "plan_change.kept_fix": "Workflow version {to_rev} not used — this run stays on version {rev}",
    "plan_change.stopped": "Plan change not made — the task was stopped",
    "plan_change.plan": "Plan {rev}",
    "plan_change.declined": "Plan check after {step}: no change needed",
    "plan_change.refused": "Plan change after {step} not made",
    "plan_change.check_failed": "Plan check after {step} could not run",
    "plan_change.pending": "{step} asked for a plan change",
    "plan_change.stays": "The current plan stays.",
    "plan_change.pending_why": "It is checked when its step ends.",
    # B8 (P12) — a follow-up the planner could not plan (one retry, then you).
    "follow_up.failed": "Your follow-up could not be planned",
    "follow_up.failed_why": "{error}; nothing of it ran.",
    "follow_up.dropped_why": "{error}; you dropped it.",
    "follow_up.retry": "okuro plans your follow-up again.",
    "follow_up.drop": "Your follow-up is dropped; the plan runs as it is.",
    # B10 (O1) — a council (deliberate mode) the planner could not plan.
    "council.failed": "The council's decision could not be planned",
    "council.failed_why": "{error}; nothing of it ran.",
    "council.retry": "okuro plans the council's decision again.",
    "workflow.pinned": "From workflow {name}, version {rev}",
    "workflow.unpinned": "From workflow {name}",
    "workflow.why": "Edits you make now apply to the next run; this run asks you before it uses them.",
    "step.failed_needs_you": "{nf} of {n} parts failed — the run waits for your answer.",
}

#: Who changed the plan (a revision's ``by``).
REVISION_WHO = {"owner": "you", "okuro": "okuro", "autopilot": "your autopilot"}

#: Words for who answered (B1 actor) — "unknown" is never shown as "you".
WHO_WORDS = {
    "owner": "you",
    "autopilot": "your autopilot",
    "policy": "your run rules",
    "agent": "an AI agent",
    "unknown": "not recorded",
}
SURFACE_WORDS = {
    "api": "okuro app", "web": "okuro app", "cli": "command line", "tty": "terminal",
    "mcp": "an AI tool call", "pre-consent": "your permission at the start",
    "try": "your permission on Try",
    "policy": "run rules", "engine": "okuro", "test": "test",
}

#: Generic awaiting option ids → owner verb + consequence.
_AWAIT_OPTIONS = {
    "retry": ("Try again", "The step runs again against the flagged issue."),
    "override": ("Accept anyway", "The step counts as done; the issue stays recorded."),
    "approve": ("Approve", "The step runs."),
    "skip": ("Skip", "The run continues without this step."),
    "proceed": ("Continue", "The run continues."),
    "extend": ("Give it more time", "The step runs again with a longer time budget."),
    "decide": ("Try again with a note", "The part runs again with your note."),
    "replan": ("Change the plan", "okuro plans this step again around the problem; a new "
                                  "download still asks you first."),
    # WP A4 — the exit cards (budget / stuck / infra)
    "continue": ("Continue", "The step starts again and keeps the notes of its last try."),
    "stop": ("Stop", "End this run."),
}

# ── levels and the owner-text lint (RQ32, decision 3dc38379) ──────────────

#: Keys whose string values are okuro's own owner-level words (strict lint).
OWNER_TEXT_KEYS = frozenset({
    "word", "why", "text", "sentence", "headline", "consequence", "why_now",
    "who_word", "surface_word", "reason", "display", "since_text", "free_answer_label",
    "effect", "issue_word",
})
#: Keys whose values are QUOTED content (AI / plan author). Cleaned by quote().
QUOTED_KEYS = frozenset({"title", "subject", "label", "issue", "activity", "detail", "error",
                         "name"})
#: Never displayed as text.
MACHINE_KEYS = frozenset({
    "id", "key", "tone", "motion", "kind", "status", "source", "level", "url",
    "thumbnail_url", "media_type", "operator", "question_id", "step_id", "part_id",
    "option_id", "who", "surface", "audience", "version", "part_ids",
    # B8 (X01) — sent back with an answer, never shown.
    "answer_token",
})

#: §4a banned on the owner level, plus 3dc38379 (tier words, CLI names).
_BANNED_WORDS = (
    "phase", "phases", "subtask", "subtasks", "gate", "gates", "ADR", "handover",
    "override", "blocked_review", "orchestrator", "engine", "decompose",
    "deliberation", "artifact", "artifacts", "verdict", "critic", "scorer",
    "NEEDS_USER", "fast", "standard", "strategic", "critical", "claude", "codex", "agy",
)
_BANNED_CASED = ("CAP", "PASS", "FAIL", "Lock")
_BANNED_PHRASES = ("pick an option", "okuro is working", "sim=")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_PLACEHOLDER_RE = re.compile(r"\{[a-z_]+\}")
_JSON_RE = re.compile(r"\{\s*\"[^\"]+\"\s*:")
_SHA_RE = re.compile(r"\bsha(256)?\b|\b[0-9a-f]{40,64}\b", re.I)


def owner_text_problems(text: str, *, part_ids: Iterable[str] = (),
                        role_ids: Iterable[str] = (), allowed: Iterable[str] = (),
                        strict: bool = True) -> list[str]:
    """Why ``text`` may not be shown at owner level ([] = fine).

    ``allowed`` substrings (model display names such as "Opus 5.5") are
    removed first, so a model version is never read as a part number.
    ``strict=False`` is the quoted-content check: ids, JSON, placeholders.
    """
    s = str(text or "")
    for a in sorted({a for a in allowed if a}, key=len, reverse=True):
        s = s.replace(a, " ")
    out: list[str] = []
    if _UUID_RE.search(s):
        out.append("UUID")
    if _JSON_RE.search(s):
        out.append("JSON")
    if _PLACEHOLDER_RE.search(s):
        out.append("{kind} placeholder")
    if not strict:
        return out
    low = s.lower()
    for w in _BANNED_WORDS:
        if re.search(rf"(?<![\w-]){re.escape(w.lower())}(?![\w-])", low):
            out.append(f"banned word {w!r}")
    for w in _BANNED_CASED:
        if re.search(rf"\b{re.escape(w)}\b", s):
            out.append(f"banned word {w!r}")
    for ph in _BANNED_PHRASES:
        if ph in low:
            out.append(f"banned phrase {ph!r}")
    if _SHA_RE.search(s):
        out.append("sha")
    for rid in role_ids:
        if rid and "-" in rid and re.search(rf"(?<![\w-]){re.escape(rid)}(?![\w-])", s):
            out.append(f"role id {rid!r}")
    for pid in part_ids:
        if pid and "." in pid and re.search(rf"(?<![\w.]){re.escape(pid)}(?![\w.])", s):
            out.append(f"part number {pid!r}")
    return out


def quote(text: Any, cap: int = 200) -> str:
    """Quoted content made safe to show: ids, JSON objects, placeholders and
    surplus whitespace removed, first paragraph only, capped."""
    s = str(text or "")
    s = _UUID_RE.sub("", s)
    # Drop JSON objects (balanced on one level is enough for prompt budgets).
    s = re.sub(r"\{[^{}]*\"[^{}]*\}", "", s)
    s = _PLACEHOLDER_RE.sub("", s)
    s = s.strip().split("\n\n", 1)[0]
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r" +([,.;:!?])", r"\1", s)
    s = s.replace("()", "").replace("''", "").replace('""', "").strip()
    if len(s) > cap:
        s = s[: cap - 1].rstrip() + "…"
    return s


_MD_MARKERS_RE = re.compile(r"\*\*|__|`+|^#+\s*|^>\s*", re.M)


def quote_activity(text: Any, cap: int = 160) -> str:
    """AI activity text: quoted as written, without its markdown syntax
    (bold markers, code ticks, heading / quote prefixes)."""
    return quote(_MD_MARKERS_RE.sub("", str(text or "")), cap=cap)


def _part_number_prefix_stripped(title: str) -> str:
    return re.sub(r"^\d+(?:\.\d+)*\s*[—–-]\s*", "", title or "").strip()


# ── small helpers ─────────────────────────────────────────────────────────

def _g(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _parse_ts(ts: Any) -> Optional[float]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _iso(epoch: Optional[float]) -> str:
    if epoch is None:
        return ""
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_JOB_TURN_STATES = frozenset({"queued", "requeued", "waiting_gpu"})
_STOP_PREFIX = "stopped by owner"
_SKIP_PREFIX = "skipped by gate"


def _is_job(st: Any) -> bool:
    return bool(_g(st, "job") or _g(st, "job_run") or _g(st, "role") == "job")


def _job_kind(st: Any) -> str:
    return str((_g(st, "job_run") or {}).get("kind") or (_g(st, "job") or {}).get("kind") or "")


# ── task state (one derivation; list rows use it too) ─────────────────────

def stop_record(adrs: Iterable[dict]) -> Optional[dict]:
    """The ADR that stopped the task (``effect: stop``), or None — the same
    rule as gate_effects.stopped_by_owner, over plain dicts."""
    for adr in reversed(list(adrs or [])):
        if isinstance(adr, dict) and adr.get("effect") == "stop":
            return adr
    return None


def task_state_key(*, status: str, halt_reason: str = "", awaiting_kind: str = "",
                   awaiting_on: str = "", adrs: Iterable[dict] = (),
                   job_states: Iterable[str] = (), retrying: bool = False,
                   any_running: bool = False) -> str:
    """Persisted status → one of the 12 owner states (§4b, D6/W1 at read time)."""
    from okuro.orchestrator.state import CANCEL_HALT_REASON, CRASH_HALT_REASON

    status = (status or "").strip()
    hr = (halt_reason or "").strip()
    if status in ("cancelled", "stopped") or hr == CANCEL_HALT_REASON:
        return "stopped"
    # Read-time fallback for tasks finalized before B4 persisted ``stopped``.
    if status in ("done", "completed_partial") and stop_record(adrs) is not None:
        return "stopped"
    if status == "done":
        return "done"
    if status == "completed_partial":
        return "partly_done"
    if status == "failed":
        return "failed"
    if status == "halted":
        return "interrupted"
    if awaiting_kind:
        if awaiting_on == "machine":
            js = [s for s in job_states if s]
            return "machine_queued" if js and all(s in _JOB_TURN_STATES for s in js) else "machine"
        return "needs_you"
    if status in ("waiting_user", "awaiting_decision", "blocked_review", "blocked"):
        return "needs_you"
    if status in ("planning", "deliberating"):
        return "planning"
    if status in ("active", "executing", "reviewing"):
        if retrying and not any_running:
            return "retrying"
        return "working"
    if status == "waiting_job":
        return "machine"
    return "not_started"


# ── job progress (one shape for every kind: okuro.jobs.progress) ───────────

def _gb1(n_bytes: Any) -> str:
    """Decimal GB, as the model sources and the plan's sizes say them (a
    15,687,142,551-byte encoder is "15.69 GB" in its step's title)."""
    return f"{float(n_bytes) / 1e9:.1f}"


def bytes_progress_text(done: int, total: Optional[int]) -> str:
    """"6.2 of 15.7 GB" — or "6.2 GB so far" when the total is unknown."""
    if total:
        return MESSAGES["progress.bytes"].format(done=_gb1(done), total=_gb1(total))
    return MESSAGES["progress.bytes_so_far"].format(done=_gb1(done))


def job_progress_text(kind: str, progress: dict, *, label: Optional[str] = None) -> str:
    """The activity row of a job's progress: "Downloading the text encoder ·
    6.2 of 15.7 GB" with the step's ``job.label``, else the file / model name
    the job reports ("Downloading qwen3vl.safetensors · …")."""
    pr = (bytes_progress_text(int(progress.get("done") or 0), progress.get("total"))
          if progress.get("unit") == "bytes"
          else f"{int(progress.get('done') or 0)} of {progress.get('total')} "
               f"{progress.get('unit') or ''}".strip())
    if kind != "pull":
        return pr
    if label:
        return MESSAGES["job.downloading_named"].format(what=label, progress=pr)
    what = str(progress.get("label") or "").strip()
    return (MESSAGES["job.downloading"].format(what=what, progress=pr) if what
            else MESSAGES["job.downloading_plain"].format(progress=pr))


def part_progress(jp: Any, *, elapsed_s: Optional[float] = None) -> Optional[dict]:
    """A part's ``progress`` from its job's (MR5): a known total is a bar
    (``done`` of ``total`` — runs, or bytes shown in GB); bytes with no known
    total are the bytes so far and the elapsed time (``total`` None, no bar).
    None when nothing is known yet."""
    if not isinstance(jp, dict):
        return None
    done, total, unit = int(jp.get("done") or 0), jp.get("total"), str(jp.get("unit") or "")
    if unit == "bytes":
        if total:
            return {"done": done, "total": int(total), "unit": unit,
                    "text": bytes_progress_text(done, int(total))}
        if not done:
            return None
        from okuro.orchestrator.job_step import _took

        took = _took(elapsed_s)
        text = (MESSAGES["progress.bytes_elapsed"].format(done=_gb1(done), elapsed=took)
                if took else bytes_progress_text(done, None))
        return {"done": done, "total": None, "unit": unit, "text": text}
    if not total:
        return None
    # A count of events (a test batch's runs): a failed run is settled too —
    # the same figure as the job's activity row (job_step.activity_text).
    done += int(jp.get("failed") or 0)
    return {"done": done, "total": int(total), "unit": unit,
            "text": f"{done} of {int(total)} {unit}".strip()}


# ── steps and parts ───────────────────────────────────────────────────────

def _part_state(st: Any, *, task_key: str, now: float, review_active: bool) -> str:
    s = str(_g(st, "status") or "pending")
    summary = str(_g(st, "output_summary") or "")
    if s == "superseded":
        return "replaced"
    if s == "skipped":
        return "stopped" if summary.startswith(_STOP_PREFIX) else "skipped"
    if s == "failed":
        return "failed"
    if s == "done":
        return "quality_check" if review_active else "done"
    if s == "waiting_approval":
        return "needs_you"
    if s == "waiting_job":
        js = str((_g(st, "job_run") or {}).get("state") or "")
        return "machine_queued" if js in _JOB_TURN_STATES else "machine"
    if s == "running":
        return "quality_check" if review_active else ("machine" if _is_job(st) else "working")
    # pending / approved
    if task_key in ("stopped",):
        return "stopped"
    if _g(st, "parked_on_job"):
        return "parked"
    nb = _parse_ts(_g(st, "not_before"))
    if nb is not None and nb > now:
        return "retrying"
    return "not_started"


def _step_state(phase: Any, part_keys: list[str], *, task_key: str,
                question_status: str) -> str:
    keys = part_keys
    # B4 — the engine's persisted word wins; the derivation below stays for
    # tasks written before B4.
    declared = str(_g(phase, "status") or "")
    if declared in ("replaced", "stopped", "skipped"):
        return declared
    if keys and all(k == "replaced" for k in keys):
        return "replaced"
    if keys and all(k in ("skipped", "replaced", "stopped") for k in keys):
        if "stopped" in keys:
            return "stopped"
        return "skipped"
    if question_status == "open":
        return "needs_you"
    if str(_g(phase, "status") or "") == "blocked_review":
        # Parked on a quality check: the owner's call while the task is
        # open; on a stopped task the step never got past its check.
        if task_key == "stopped":
            return "stopped"
        # B4 (I07) — parked because a part FAILED: the step reads Failed
        # (the task, not the step, says it needs you).
        return "failed" if "failed" in keys else "needs_you"
    if "needs_you" in keys:
        return "needs_you"
    if "failed" in keys and not any(k in ("working", "machine", "machine_queued",
                                          "quality_check", "not_started", "retrying",
                                          "parked")
                                    for k in keys):
        return "failed"
    if "machine" in keys or "parked" in keys:
        return "machine"
    if "machine_queued" in keys:
        return "machine_queued"
    if any(k in ("working", "quality_check") for k in keys):
        return "working"
    if keys and all(k in ("done", "skipped", "replaced") for k in keys):
        return "done"
    if task_key == "stopped":
        return "stopped"
    if question_status == "will_ask":
        return "will_ask"
    if "failed" in keys:
        return "failed"
    return "not_started"


def _agent_job(kind: str) -> bool:
    """A job kind that runs an AI agent (jobs.kinds Kind.agent, e.g. research)."""
    try:
        from okuro.jobs.kinds import KINDS

        k = KINDS.get(kind)
    except Exception:  # noqa: BLE001 — a feed read never fails on the registry
        return False
    return bool(k is not None and getattr(k, "agent", False))


def _worker(st: Any, part_key: str) -> dict:
    agent_job = _is_job(st) and _agent_job(_job_kind(st))
    if _is_job(st) and not agent_job:
        kind = _job_kind(st)
        word = job_kind_word(kind)
        return {
            "kind": "machine",
            "text": MESSAGES["worker.machine"].format(kind=word),
            "role": {"name": "okuro"},
            "model": {"id": None, "display": "", "source": "machine"},
            "operator": {"role_id": str(_g(st, "role") or ""), "job_kind": kind},
        }
    rid = str(_g(st, "role") or "")
    rname = role_name(rid) or "AI"
    ran = _g(st, "model_ran") or {}
    used = str(_g(st, "model_used") or "")
    if agent_job and not used:
        # Started before it finished: the model the job was started with.
        used = str(((_g(st, "job_run") or {}).get("agent") or {}).get("model") or "")
    if isinstance(ran, dict) and ran.get("id"):
        disp = model_display(ran["id"])
        model = {"id": ran["id"], "display": disp, "source": "reported"}
    elif used:
        fam = model_display(used)
        model = {"id": None, "display": MESSAGES["model.alias_at_run"].format(family=fam),
                 "source": "alias_at_run"}
    else:
        model = {"id": None, "display": MESSAGES["model.none"], "source": "none"}
    return {
        "kind": "ai",
        "text": MESSAGES["worker.ai"].format(role=rname, model=model["display"]),
        "role": {"name": rname},
        "model": model,
        "operator": {
            "role_id": rid,
            "model_reported": (ran or {}).get("reported", "") if isinstance(ran, dict) else "",
            "provider": (ran or {}).get("provider", "") if isinstance(ran, dict) else "",
            "cli_used": str(_g(st, "cli_used") or ""),
            "model_used": used,
            "model_override": str(_g(st, "model_override") or ""),
            **({"job_kind": _job_kind(st)} if agent_job else {}),
        },
    }


#: ``review_outcome`` → the feed's words for one quality-check round.
_ROUND_WORDS = {"running": "review.running", "passed": "review.passed",
                "fixing": "review.fixing", "needs_you": "review.needs_you",
                "accepted": "review.accepted", "not_passed": "review.not_passed"}


def review_outcome(verdict: str, *, on_fail: str = "not_passed") -> str:
    """What one quality-check round came to, for the owner: ``passed``
    (PASS, or CONDITIONAL — notes only, never a retry), ``needs_you``
    (NEEDS_USER / CAP), else ``on_fail`` — what the run does next with a
    failed check (``fixing``: the AI is fixing it; ``needs_you``: it waits
    for the owner; ``accepted``: it went on anyway; ``not_passed``)."""
    v = str(verdict or "").upper()
    if v in ("PASS", "CONDITIONAL"):
        return "passed"
    if v in ("NEEDS_USER", "CAP"):
        return "needs_you"
    return coerce(on_fail, _ROUND_WORDS, "not_passed",
                  what="projection.review_outcome.on_fail")


def review_round_text(outcome: str, k: int, n: int) -> str:
    """One quality-check round in the feed's words — the activity row and the
    part's review text say the same (U3 r2: "review done" / "Reviewer
    verdict" read alike for a check that passed and one that failed and is
    being fixed)."""
    k = max(int(k or 0), 1)
    n = max(int(n or 0), k)
    return MESSAGES[_ROUND_WORDS.get(outcome, "review.not_passed")].format(k=k, n=n)


def review_view(sub: dict, part_key: str) -> Optional[dict]:
    """The quality-check round of one part in owner words ("Quality check 2
    of 5 running"), or None before its first check. ``sub`` is the part's
    snapshot row (review_attempt / review_max_attempts / review_verdict /
    review_in_progress, derived by state_reader); the raw verdict stays at
    operator level."""
    k = int((sub or {}).get("review_attempt") or 0)
    if k <= 0:
        return None
    n = int(sub.get("review_max_attempts") or 0) or k
    verdict = str(sub.get("review_verdict") or "").upper()
    if sub.get("review_in_progress"):
        text = MESSAGES["review.running"].format(k=k, n=n)
    elif part_key == "quality_needs_you":
        # Only the part an open question is about says "needs you" — the
        # node and the deck must agree (MEASURED 2.2 vs 2.5, 2026-10-10).
        text = MESSAGES["review.needs_you"].format(k=k, n=n)
    elif sub.get("review_state") == "overridden":
        # Accept anyway writes review_state "overridden"; who accepted comes
        # from the answer record of its step (S1 = B: "your autopilot").
        who = str(sub.get("accepted_by") or "")
        if sub.get("self_reported_partial") and verdict in ("", "PASS"):
            # Owner decision A — the check passed; what was accepted is the
            # AI's own "partial" (HR9). Never "did not pass".
            text = (MESSAGES["review.partial_accepted_by"].format(who=who) if who
                    else MESSAGES["review.partial_accepted"])
        elif sub.get("asked_owner"):
            # The check waited for the owner's answer to the AI's own
            # question — never "did not pass".
            text = (MESSAGES["review.answered_accepted_by"].format(who=who) if who
                    else MESSAGES["review.answered_accepted"])
        else:
            text = (MESSAGES["review.accepted_by"].format(who=who) if who
                    else MESSAGES["review.accepted"])
    elif review_outcome(verdict) == "passed":
        # CONDITIONAL is a pass with notes — never "did not pass".
        text = review_round_text("passed", k, n)
    elif verdict == "FAIL" and part_key in ("working", "quality_check", "retrying"):
        text = review_round_text("fixing", k, n)
    elif verdict == "NEEDS_USER" and sub.get("asked_owner"):
        text = MESSAGES["review.needs_you"].format(k=k, n=n)
    elif verdict in ("FAIL", "NEEDS_USER", "CAP"):
        text = review_round_text("not_passed", k, n)
    else:
        return None
    return {"attempt": k, "max": n, "text": text,
            "operator": {"verdict": verdict, "in_progress": bool(sub.get("review_in_progress"))}}


def _queued_why(st: Any) -> str:
    jr = _g(st, "job_run") or {}
    since = str(jr.get("since") or "")
    hhmm = since[11:16] if len(since) >= 16 else ""
    if jr.get("state") == "waiting_gpu" and hhmm:
        return MESSAGES["part.queued_gpu"].format(time=hhmm)
    if hhmm:
        return MESSAGES["part.queued"].format(time=hhmm)
    return MESSAGES["part.queued_plain"]


#: Quoted fragments embedded in okuro's own sentences during one build — the
#: lint removes them before the strict check (they are content, not words).
#: A ContextVar: snapshots are built concurrently in the API threadpool.
_QUOTED: contextvars.ContextVar = contextvars.ContextVar("b6_quoted", default=None)


def _note_quoted(q: str) -> None:
    sink = _QUOTED.get()
    if sink is not None and q:
        sink.append(q)


def _plain_error(text: str) -> str:
    q = quote(text, cap=140)
    _note_quoted(q)
    return q


# ── documents (same source as /api/tasks/{id}/artifacts) ──────────────────

_JOB_STUB_RE = re.compile(r"^Job step \S+ — (\w+) job done$")


def _media(media_type: str, name: str = "") -> str:
    mt = (media_type or "").lower()
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if mt.startswith("image/") or ext in ("png", "jpg", "jpeg", "webp", "gif", "avif"):
        return "picture"
    if mt.startswith("video/") or ext in ("mp4", "webm", "mov", "m4v"):
        return "video"
    if mt.startswith("audio/") or ext in ("mp3", "wav", "ogg", "flac", "m4a"):
        return "sound"
    if mt.startswith("model/") or ext in ("glb", "gltf", "obj", "ply", "stl"):
        return "3d"
    if mt == "application/pdf" or ext == "pdf":
        return "pdf"
    return "document"


def _doc_title(row: dict) -> str:
    raw = str(row.get("title") or "")
    m = _JOB_STUB_RE.match(raw)
    if m:
        return f"{job_kind_word(m.group(1)).capitalize()} result"
    return quote(_part_number_prefix_stripped(raw), cap=120) or "Untitled document"


def documents_by_part(task_id: str, artifacts: Iterable[Any]) -> dict[str, list[dict]]:
    """Brain + disk rows (``read_task_artifacts``) grouped by part, each
    supersede chain shown ONCE (newest head, older versions folded) — chains
    by artifact id, never collapsed by part.

    A job-step stub (``created_by: okuro-job-step``) that points ``supersedes``
    at a document an author wrote is NOT a newer version of it (MEASURED
    task-20261004-090903: the stub hid the research report); both are shown.
    Rows with no part (``compressor`` traces) land under "" at operator level.
    """
    rows = []
    for a in artifacts or []:
        r = a.model_dump() if hasattr(a, "model_dump") else dict(a)
        rows.append(r)
    brain = {str(r.get("id")): r for r in rows if r.get("source") == "brain" and r.get("id")}

    def _is_version_link(newer: dict, older: dict) -> bool:
        if newer.get("created_by") == "okuro-job-step" and older.get("created_by") != "okuro-job-step":
            return False
        return True

    folded_by: dict[str, str] = {}
    for rid, r in brain.items():
        tgt = str(r.get("supersedes") or "")
        if tgt and tgt in brain and _is_version_link(r, brain[tgt]):
            folded_by[tgt] = rid

    out: dict[str, list[dict]] = {}
    for rid, r in brain.items():
        if rid in folded_by:
            continue
        older: list[str] = []
        cur = r
        seen = {rid}
        while True:
            tgt = str(cur.get("supersedes") or "")
            if not tgt or tgt in seen or tgt not in brain or folded_by.get(tgt) != str(cur.get("id")):
                break
            older.append(tgt)
            seen.add(tgt)
            cur = brain[tgt]
        part = str(r.get("subtask_id") or "").split("#", 1)[0]
        media = _media(str(r.get("media_type") or ""))
        audience = str(r.get("audience") or "user")
        url = f"/api/tasks/{task_id}/artifacts/{rid}"
        doc = {
            "id": rid,
            "title": _doc_title(r),
            "kind": media,
            "level": "owner" if audience == "user" else "operator",
            "audience": audience,
            "version": 1 + len(older),
            "url": url,
            "thumbnail_url": url if media == "picture" else None,
            "created_at": str(r.get("modified_at") or ""),
            "operator": {
                "raw_title": str(r.get("title") or ""),
                "older_ids": older,
                "media_type": str(r.get("media_type") or ""),
                "doc_kind": str(r.get("kind") or ""),
                "created_by": str(r.get("created_by") or ""),
                "subtask_id": str(r.get("subtask_id") or ""),
            },
        }
        out.setdefault(part, []).append(doc)
    for r in rows:
        if r.get("source") != "disk":
            continue
        name = str(r.get("name") or "")
        media = _media("", name)
        url = f"/api/tasks/{task_id}/artifacts/{name}"
        part = str(r.get("subtask_id") or "")
        out.setdefault(part, []).append({
            "id": name,
            "title": quote(r.get("title") or name, cap=120),
            "kind": media,
            # Disk survivors are process output (.stdout fallbacks) unless a
            # produced picture / video / sound / 3D file.
            "level": "owner" if media in ("picture", "video", "sound", "3d") else "operator",
            "audience": "user" if media in ("picture", "video", "sound", "3d") else "process",
            "version": 1,
            "url": url,
            "thumbnail_url": url if media == "picture" else None,
            "created_at": str(r.get("modified_at") or ""),
            "operator": {"raw_title": str(r.get("title") or ""), "path": str(r.get("path") or "")},
        })
    for docs in out.values():
        docs.sort(key=lambda d: d["created_at"], reverse=True)
    return out


# ── questions ─────────────────────────────────────────────────────────────

def _option_consequence(option: Any, phase_id: int, phases_by_id: dict) -> str:
    from okuro.orchestrator.gate_effects import parse_effect

    try:
        kind, target = parse_effect(_g(option, "effect") or "")
    except ValueError:
        kind, target = "continue", ""
    if kind == "stop":
        text = MESSAGES["option.stop"]
    elif kind == "skip":
        text = MESSAGES["option.skip_to"].format(step=step_label(target))
    elif kind == "replan":
        text = MESSAGES["option.replan"]
    elif kind == "replan_revert":
        text = MESSAGES["option.replan_revert"]
    else:
        text = MESSAGES["option.continue"].format(step=step_label(phase_id))
    if _g(option, "sets_recipe_live"):
        text = MESSAGES["option.live"] + " " + text
    return text


def _awaiting_gate_id(awaiting: Optional[dict]) -> str:
    if not awaiting or awaiting.get("kind") != "decision_gate":
        return ""
    m = re.search(r"/gates/([^/]+)/", str(awaiting.get("endpoint") or ""))
    return m.group(1) if m else ""


def _parked_phase_id(task: Any, awaiting: Optional[dict]) -> Optional[int]:
    """The step of the question the run is parked on (the gate its endpoint's
    id names now — gate_identity.phase_of), or None."""
    from okuro.orchestrator.gate_identity import phase_of

    p = phase_of(task, _awaiting_gate_id(awaiting))
    return int(_g(p, "id") or 0) if p is not None else None


def _gb(value: Any) -> str:
    """15.0 -> "15", 7.5 -> "7.5"."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def permission_view(task_obj: Any) -> Optional[dict]:
    """The owner's advance download permission from Try, in owner words —
    None when the run has none (it asks at every download question)."""
    pc = _g(task_obj, "pre_consent") or {}
    if not isinstance(pc, dict) or not pc.get("budget_gb"):
        return None
    return {"text": MESSAGES["permission.text"].format(gb=_gb(pc["budget_gb"])),
            "why": MESSAGES["permission.why"],
            "operator": {"pre_consent_id": str(pc.get("id") or ""),
                         "budget_gb": pc.get("budget_gb"),
                         "surface": str(pc.get("surface") or "")}}


def _permission_gap(task: Any, phase_id: int, gate: Any) -> Optional[str]:
    """Why the permission does not answer this open download question
    (``authority.pre_consent_gap`` code), or None."""
    if not _g(task, "pre_consent"):
        return None
    from okuro.orchestrator import authority

    try:
        return authority.pre_consent_gap(task, phase_id, gate)
    except Exception:  # noqa: BLE001 — a size it cannot read: the plain why
        return None


def _gate_question(task: Any, phase: Any, gate: Any, *, task_key: str,
                   awaiting: Optional[dict], phases_by_id: dict,
                   current_phase_id: Optional[int]) -> dict:
    from okuro.orchestrator import authority
    from okuro.orchestrator.gate_identity import adrs_of, gate_key
    from okuro.orchestrator.state import PLAN_GATE_ID

    pid = int(_g(phase, "id") or 0)
    inv = authority.gate_invariant(gate)
    only_you = authority.owner_only(gate)
    status_raw = str(_g(gate, "status") or "pending")
    rationale = str(_g(gate, "selected_rationale") or "")
    # The last decision record of THIS gate — an id can name several gates
    # of a re-planned task, and another's answer is not this one's.
    adr = (adrs_of(task, gate.id, pid) or [{}])[-1]
    closed = task_key in ("stopped", "done", "partly_done", "failed")
    reason = ""
    if status_raw == "pending":
        parts = list(_g(phase, "subtasks") or [])
        if parts and all(str(_g(s, "status")) == "superseded" for s in parts):
            status, reason = "no_longer_needed", MESSAGES["question.reason.replaced"]
        elif closed:
            status = "closed_with_task"
        elif _parked_phase_id(task, awaiting) == pid or (
                not awaiting and current_phase_id == pid
                and str(_g(task, "status") or "") == "awaiting_decision"):
            status = "open"
        else:
            status = "will_ask"
    elif status_raw == "skipped" and (rationale.startswith(_SKIP_PREFIX)
                                      or rationale.startswith(_STOP_PREFIX)) and not adr:
        status, reason = "no_longer_needed", MESSAGES["question.reason.no_longer_needed"]
    elif status_raw == "retired":
        # B3 — pending on a step a plan change replaced.
        status, reason = "no_longer_needed", MESSAGES["question.reason.replaced"]
    elif status_raw == "void":
        # B3 — answered, then its step was replaced: the answer covers nothing.
        status, reason = "no_longer_valid", MESSAGES["question.reason.no_longer_valid"]
    elif status_raw == "skipped" or adr.get("resolved_via") == "skip":
        status = "skipped"
    else:
        status = "answered"
    if status == "answered" and only_you:
        d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
        # D2 = A refined (2026-10-12): a plan change voids the yes only when
        # what it was about changed — the same rule every effect checks.
        try:
            lapsed = bool(d and d.get("rev") and not d.get("stop")
                          and authority.answer_lapsed(task, d))
        except Exception:  # noqa: BLE001 — display path: an unreadable subject
            lapsed = bool(d and d.get("rev") and not d.get("stop")
                          and d.get("rev") != authority.plan_rev(task))
        if lapsed:
            status, reason = "no_longer_valid", MESSAGES["question.reason.no_longer_valid"]

    # why now
    if gate.id == PLAN_GATE_ID:
        why = MESSAGES["question.why.plan"]
    elif status == "will_ask":
        basis = str(_g(gate, "subject_from_phase") or "").strip()
        if basis:
            why = MESSAGES["question.why.will_ask"].format(
                step=step_label(pid), basis=step_label(basis))
        else:
            why = MESSAGES["question.why.will_ask_plain"].format(step=step_label(pid))
    elif status == "closed_with_task":
        why = MESSAGES["question.why.closed"]
    elif inv == authority.CONSENT and str(_g(gate, "reask") or ""):
        # Asked again (owner, 2026-10-12): the earlier answer no longer
        # covers the step — say what changed.
        why = MESSAGES["question.why.reasked"].format(what=quote(_g(gate, "reask"), cap=240))
    elif inv == authority.CONSENT:
        why = MESSAGES["question.why.download"]
        gap = _permission_gap(task, pid, gate) if status == "open" else None
        if gap:
            why = MESSAGES["question.why.not_covered"].format(
                gb=_gb(_g(task, "pre_consent")["budget_gb"]),
                gap=MESSAGES.get(f"gap.{gap}", MESSAGES["gap.other"]))
    elif inv == authority.MAKE_LIVE:
        why = MESSAGES["question.why.live"]
    else:
        why = MESSAGES["question.why.open"].format(step=step_label(pid))
    if status not in ("open", "will_ask", "closed_with_task"):
        # Answered / skipped / retired: "why now" is history; the card shows
        # who · when · based on (answer) or the reason it retired.
        why = ""

    options = []
    rec = None
    # B8 (P12) — the question about a follow-up that could not be planned:
    # its answers act on the follow-up, not on a new plan.
    follow_up = any(i.kind == "continuation" and (i.change or {}).get("gate_id") == gate.id
                    for i in (_g(task, "interventions") or []))
    # B10 (O1) — the same for a council the planner could not plan: its
    # "try again" plans the council again; no step runs next.
    council = _council_for_gate(task, gate.id) is not None
    for o in list(_g(gate, "options") or []):
        consequence = _option_consequence(o, pid, phases_by_id)
        if follow_up and str(_g(o, "effect") or "") in ("replan", "replan_revert"):
            consequence = MESSAGES["follow_up.drop" if o.effect == "replan_revert"
                                   else "follow_up.retry"]
        if council and str(_g(o, "effect") or "") in ("", "continue"):
            consequence = MESSAGES["council.retry"]
        opt = {
            "option_id": o.id,
            "label": quote(o.label, cap=80),
            "consequence": consequence,
            "detail": quote(o.description, cap=200),
            "recommended": bool(o.recommended),
            "operator": {"effect": o.effect, "sets_recipe_live": bool(o.sets_recipe_live)},
        }
        if str(_g(o, "amount") or "") == authority.AMOUNT_GB:
            opt["amount"] = {"kind": authority.AMOUNT_GB, "text": MESSAGES["option.amount_gb"]}
        options.append(opt)
        if o.recommended and rec is None:
            rec = {"option_id": o.id, "label": opt["label"],
                   "reason": quote(o.pros or o.description, cap=160)}
    reversible = not (inv or any(_g(o, "sets_recipe_live") for o in _g(gate, "options") or [])
                      or any(str(_g(o, "effect") or "") == "stop" for o in _g(gate, "options") or []))

    from okuro.orchestrator.api.state_reader import _gate_subject_title

    basis_title = quote(_gate_subject_title(gate), cap=120) if _g(gate, "subject_artifact_id") else ""
    since = str((awaiting or {}).get("since") or "") if status == "open" else ""
    q: dict = {
        # Unique on the task: an older gate under the same id is <id>@step-<n>.
        "id": gate_key(task, phase),
        "kind": "decision",
        "step_id": pid,
        "status": status,
        "state": state_view("question", status),
        "subject": quote(_g(gate, "prompt"), cap=200),
        "why_now": why,
        "reason": reason,
        "options": options,
        "recommendation": rec,
        "reversible": reversible,
        "since": since,
        "stalls_work": status == "open",
        "who_may_answer": {
            "key": "only_you" if only_you else "you_or_rules",
            "text": MESSAGES["question.who.only_you" if only_you else "question.who.you_or_rules"],
        },
        "based_on": {"title": basis_title} if basis_title else None,
        "answer": None,
        "operator": {
            "gate_id": str(gate.id), "invariant": inv, "raw_status": status_raw,
            # The exact gate: an older holder of the id answers under its key.
            "endpoint": f"/api/tasks/{_g(task, 'id')}/gates/{gate_key(task, phase)}/resolve",
            "subject_artifact_id": str(_g(gate, "subject_artifact_id") or ""),
            "selected_rationale": rationale,
        },
    }
    if status in ("answered", "skipped", "no_longer_valid"):
        who = authority.answered_by(adr) if adr else "unknown"
        d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
        surface = str(d.get("surface") or "")
        sel = str(_g(gate, "selected_option_id") or adr.get("selected_option_id") or "")
        label = next((o["label"] for o in options if o["option_id"] == sel), "")
        b_id = str(d.get("basis_artifact") or _g(gate, "subject_artifact_id") or "")
        q["answer"] = {
            "option_id": sel,
            "label": label or quote(adr.get("selected_label") or "", cap=80),
            "who": who,
            "who_word": WHO_WORDS.get(who, WHO_WORDS["unknown"]),
            "at": str(_g(gate, "resolved_at") or adr.get("resolved_at") or ""),
            "surface": surface,
            "surface_word": SURFACE_WORDS.get(surface, ""),
            "based_on": {"title": basis_title} if (basis_title and b_id) else None,
            "via": str(adr.get("resolved_via") or ""),
            "operator": {"basis_artifact": b_id, "rationale": rationale,
                         "rev": str(d.get("rev") or "")},
        }
    return q


def _recipe_options(mode: str = "") -> list[dict]:
    from okuro.orchestrator import golive

    return [{"option_id": o.id, "label": quote(o.label, cap=80), "detail": "",
             "consequence": (golive.APPEND_WORDS if (o.id, mode) == (golive.IMPROVE, "append")
                             else MESSAGES[f"option.recipe.{o.id}"]),
             "recommended": False, "needs_note": o.id == golive.IMPROVE,
             "operator": {"effect": "", "sets_recipe_live": bool(o.sets_recipe_live)}}
            for o in golive.answer_options()]


def _recipe_subject(gate: Any, a: dict) -> str:
    """The question's first line — the Recipe by name; the licence and why
    lines stay in the question's own text."""
    from okuro.orchestrator import golive

    return quote(golive.question_prompt(gate, a["recipe_id"], a["version"]).split("\n")[0],
                 cap=200)


def _recipe_results(recipe_id: str, version: int, assets_db=None) -> list[dict]:
    """Each judged result of one Recipe version: the owner's words and the
    words the model got, side by side under plain labels (owner decision C;
    ``golive.judged_results``). [] when the store cannot be read."""
    from okuro.orchestrator import golive

    try:
        rows = golive.judged_results(recipe_id, version, assets_db=assets_db)
    except Exception:  # noqa: BLE001 — display path: the question stays
        return []
    none = MESSAGES["recipe.result.none"]
    out = []
    for r in rows:
        mine = r["your_words"] or none
        got = (MESSAGES["recipe.result.same"] if r["same"]
               else r["model_words"] or none)
        out.append({"asset_id": r["asset_id"], "url": r["url"], "quality": r["quality"],
                    "seed": r["seed"], "format_label": r.get("format_label"),
                    "translated": r["translated"],
                    "words": [{"label": MESSAGES["recipe.result.your_words"], "text": mine},
                              {"label": MESSAGES["recipe.result.model_words"], "text": got}]})
    return out


def _recipe_comparisons(task: Any, gate: Any, a: dict) -> dict:
    """``{comparisons, qualify, ratings}`` — one comparison per test input of
    okuro's test (its files and words beside every result), the owner's
    rating and comment of each so far, and the ratings okuro knows (owner,
    2026-10-25: qualify every pair right under it). {} when the test made no
    result or the store cannot be read."""
    from okuro.orchestrator import golive

    entry = next((q for q in golive.questions(task, gate) if q["id"] == a["id"]), {})
    done = {k: {"rating": v.get("rating") or "", "comment": v.get("comment") or ""}
            for k, v in (entry.get("qualify") or {}).items()}
    iso = golive.run_isolation(task)
    if iso:
        # a Try made inside an isolation (isolated-try-deck-2): the projection is
        # also BROADCAST, built for no viewer — it never carries the results;
        # the page asks GET …/gates/{gate}/comparisons per request instead
        return {"isolated": iso, "qualify": done, "ratings": list(golive.QUALIFY_RATINGS)}
    try:
        comps = golive.comparisons(task, gate, a["recipe_id"], int(a["version"]))
    except Exception:  # noqa: BLE001 — display path: the question stays
        return {}
    if not comps:
        return {}
    same = MESSAGES["recipe.result.same"]
    for c in comps:
        for r in c["results"]:
            r["model_words"] = same if r.pop("same", False) else (r["model_words"] or "")
    return {"comparisons": comps, "qualify": done, "ratings": list(golive.QUALIFY_RATINGS)}


def _recipe_questions(task: Any, phase: Any, gate: Any, base: dict) -> list[dict]:
    """Go-live per Recipe (owner, 2026-10-15) — the feed's questions for a
    make-live question asked about each Recipe on its own (``golive``): one
    answered question per Recipe already answered (id ``<gate>:<recipe>@v<n>``,
    its answer, who, when and the note), then the Recipe asked NOW under the
    gate's own id, with its three answers and its test sheets. One question
    at a time: a Recipe not asked yet is not shown. [] for any other gate."""
    from okuro.orchestrator import authority, golive

    try:
        if not golive.applies(gate):
            return []
        answers = golive.answers_view(task, gate)
        # a Try made inside an isolation: no test sheet and no result in the
        # projection (it is broadcast too) — the deck is fetched per request
        isolated = bool(golive.run_isolation(task))
        sheets = [] if isolated else golive.test_sheets(task, gate)
    except Exception:  # noqa: BLE001 — display path: the plain question stays
        return []
    if not answers:
        return []
    from okuro.orchestrator.gate_identity import adrs_of

    adrs = {str(a.get("recipe_question")): a
            for a in adrs_of(task, gate.id, int(_g(phase, "id") or 0))
            if a.get("recipe_question")}
    labels = {o.id: o.label for o in golive.answer_options()}

    def recipe(a: dict, n: int) -> dict:
        return {"id": a["id"], "recipe_id": a["recipe_id"], "version": a["version"],
                "name": a["name"], "n": n, "of": len(answers), "test_sheets": sheets,
                "results": [] if isolated else _recipe_results(a["recipe_id"], a["version"]),
                **_recipe_comparisons(task, gate, a)}

    out: list[dict] = []
    for n, a in enumerate(answers, 1):
        if not a["answer"]:
            continue
        adr = adrs.get(a["id"]) or {}
        d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
        who = authority.answered_by(adr) if adr else "unknown"
        surface = str(d.get("surface") or a.get("surface") or "")
        out.append({
            **base, "id": f"{base['id']}:{a['id']}", "status": "answered",
            "state": state_view("question", "answered"),
            "subject": _recipe_subject(gate, a),
            "why_now": "", "reason": "", "since": "", "stalls_work": False,
            "options": _recipe_options(golive.improve_mode(task, gate)), "recommendation": None, "reversible": False,
            "recipe": recipe(a, n),
            "answer": {"option_id": a["answer"], "label": quote(labels.get(a["answer"], ""), cap=80),
                       "who": who, "who_word": WHO_WORDS.get(who, WHO_WORDS["unknown"]),
                       "at": a["at"], "surface": surface,
                       "surface_word": SURFACE_WORDS.get(surface, ""), "based_on": None,
                       "via": "", "note": quote(a["note"], cap=400),
                       "operator": {"basis_artifact": "", "rationale": a["note"],
                                    "rev": str(d.get("rev") or "")}},
            "operator": {**base["operator"], "recipe_id": a["recipe_id"],
                         "recipe_version": a["version"]},
        })
    cur = next(((n, a) for n, a in enumerate(answers, 1) if not a["answer"]), None)
    if cur is not None and str(_g(gate, "status") or "") == "pending":
        n, a = cur
        q = {**base,
             "subject": _recipe_subject(gate, a),
             "options": _recipe_options(golive.improve_mode(task, gate)), "recommendation": None, "reversible": False,
             "recipe": recipe(a, n),
             "note": {"text": MESSAGES["option.recipe.note"],
                      "required_for": [golive.IMPROVE]},
             "operator": {**base["operator"], "recipe_id": a["recipe_id"],
                          "recipe_version": a["version"]}}
        if q["status"] == "open":
            q["why_now"] = MESSAGES["question.why.live_recipe"].format(n=n, of=len(answers))
        out.append(q)
    elif str(_g(gate, "selected_option_id") or "") not in golive.ANSWERS:
        # Answered with the plan's own stop (or skipped): that answer too.
        out.append(base)
    return out


def _park_words(pid, payload: dict, pres: dict) -> dict:
    """``gate_messages.blocked_step_words`` for one blocked_review park: the
    evidence is the park's verdict, cause, reason and the review's findings."""
    return blocked_step_words(pid or None, verdict=str(payload.get("verdict") or ""),
                              cause=str(payload.get("cause") or ""),
                              reason=str(payload.get("reason") or ""),
                              findings=payload.get("critic_findings") or [],
                              presentation=pres)


def _awaiting_question(task_id: str, blocker: dict, *, task_key: str,
                       phases_by_id: dict, partial_parts: frozenset = frozenset(),
                       owner_qs: Iterable[dict] = ()) -> Optional[dict]:
    from okuro.orchestrator.owner_questions import asks_owner

    kind = str(blocker.get("kind") or "")
    if not kind or kind == "decision_gate":
        return None
    payload = blocker.get("payload") or {}
    pres = payload.get("presentation") or {}
    m = re.search(r"/phases/(\d+)/", str(blocker.get("endpoint") or ""))
    pid = int(m.group(1)) if m else 0
    issue = ""
    if kind == "blocked_review":
        findings = payload.get("critic_findings") or []
        if findings and isinstance(findings[0], dict):
            issue = quote(findings[0].get("summary") or "", cap=300)
        if (payload.get("cause") or "") == "agent_question":
            # The check waits for the owner's answer to the AI's own question
            # (an open_question in the event log): the question IS the subject.
            subject = quote(payload.get("question") or "", cap=400) or step_label(pid)
            _note_quoted(subject)
            why = MESSAGES["agent_q.why_passed" if payload.get("check_passed")
                           else "agent_q.why"].format(step=step_label(pid))
            if payload.get("check_passed"):
                issue = ""
        elif (payload.get("cause") or "") == "owner_question":
            # Retries = A — not a failed check: the AI reported its work as
            # partial and asks the owner; it was not retried.
            subject = MESSAGES["partial.subject"].format(step=step_label(pid))
            why = MESSAGES["partial.why_asks"]
            parts = {str(x) for x in payload.get("capped_subtasks") or []}
            asked = next((q for q in owner_qs if str(q.get("part_id")) in parts
                          and asks_owner(q)), None)
            issue = ""
            if asked:
                q_subj = quote(asked.get("subject"), cap=200)
                _note_quoted(q_subj)
                issue = MESSAGES["partial.issue"].format(subject=q_subj)
        elif (payload.get("reason") or "") == "no_subtasks_ready":
            subject = quote(pres.get("headline") or "", cap=120) or step_label(pid)
            why = MESSAGES["stuck.why"]
        elif (payload.get("reason") or "") == "part_failed":
            # B4 (I07) — a part failed for good: say so, not "quality check".
            ph = phases_by_id.get(pid)
            n = len(getattr(ph, "subtasks", None) or []) if ph is not None else 0
            failed = list(payload.get("capped_subtasks") or [])
            subject = MESSAGES["failed.subject"].format(step=step_label(pid), nf=len(failed),
                                                        n=n or len(failed))
            why = MESSAGES["failed.why"]
            errs = dict(payload.get("errors") or {})
            for st in (getattr(ph, "subtasks", None) or []) if ph is not None else []:
                errs.setdefault(str(st.id), str(getattr(st, "error", "") or ""))
            if failed and {str(x) for x in failed} <= set(partial_parts):
                # Owner decision A — the part did not fail a check: its AI
                # reported the work as partial (HR9) and asked you something.
                subject = MESSAGES["partial.subject"].format(step=step_label(pid))
                why = MESSAGES["partial.why"]
                asked = next((q for q in owner_qs if str(q.get("part_id")) in
                              {str(x) for x in failed} and asks_owner(q)), None)
                if asked:
                    q_subj = quote(asked.get("subject"), cap=200)
                    _note_quoted(q_subj)
                    issue = MESSAGES["partial.issue"].format(subject=q_subj)
            issue = issue or (_plain_error(errs.get(str(failed[0]), "")) if failed else "")
        else:
            # Everything else: the words the park's EVIDENCE allows — "quality
            # check" only for a failed review; else the engine's own card
            # (live task-20261016-092045: a failed pull read "did not pass
            # the quality check" from a default here).
            words = _park_words(pid, payload, pres)
            subject, why = words["subject"], words["why"]
            if words["from_engine"]:
                subject, why = quote(subject, cap=200), quote(why, cap=240)
                _note_quoted(subject)
                _note_quoted(why)
            if not words["check_failed"] and not issue:
                r = str(payload.get("reason") or "")
                if r and r not in NOT_A_FAILED_CHECK_REASONS:
                    issue = _plain_error(r)
    else:
        subject = quote(pres.get("headline") or blocker.get("summary") or "", cap=200)
        why = quote(pres.get("explanation") or "", cap=200) or MESSAGES["awaiting.why"]
    checked = kind == "blocked_review" and _park_words(pid, payload, pres)["check_failed"]
    opts = []
    for oid in (pres.get("options") or (["retry", "override"] if kind == "blocked_review" else [])):
        word, cons = _AWAIT_OPTIONS.get(str(oid), (str(oid).replace("_", " ").capitalize(), ""))
        if (payload.get("cause") or "") == "agent_question" and oid in ("retry", "override",
                                                                        "decide"):
            cons = MESSAGES[{"retry": "agent_q.retry", "override": "agent_q.accept",
                             "decide": "agent_q.decide"}[oid]]
        elif payload.get("reason_class") and oid in ("continue", "stop"):
            # WP A4 — an exit card: what Continue costs is the card's own
            # sentence (gate_messages.exit_continue_words), carried in its data
            words = str(payload.get("continue_words") or "").strip()
            cons = ((words[:1].upper() + words[1:] + ".") if (oid == "continue" and words)
                    else cons if oid == "continue" else MESSAGES["exit.stop"])
        elif oid == "override" and (payload.get("cause") or "") == "owner_question":
            cons = MESSAGES["partial.accept"]
        elif oid == "override" and (payload.get("reason") or "") == "part_failed":
            cons = (MESSAGES["partial.accept"]
                    if {str(x) for x in payload.get("capped_subtasks") or []} <= set(partial_parts)
                    and payload.get("capped_subtasks") else MESSAGES["failed.accept"])
        elif kind == "blocked_review" and not checked:
            # no failed review: Try again does not run "against the flagged
            # issue", and accepting accepts a failure, not a failed check
            if oid == "retry":
                cons = MESSAGES["retry.again"]
            elif oid == "override":
                cons = MESSAGES["failed.accept"]
        opts.append({"option_id": str(oid), "label": word, "consequence": cons,
                     "detail": "", "recommended": pres.get("recommended") == oid,
                     "operator": {}})
    rec_id = pres.get("recommended") or payload.get("recommended_action")
    if rec_id:
        for o in opts:
            o["recommended"] = o["option_id"] == str(rec_id)
    part_ids = sorted(_capped_parts(blocker))
    if not part_ids and payload.get("subtask_id"):
        # Approval / time-limit blockers name one part; its step is the
        # phase that holds it (the endpoint carries no phase).
        sid = str(payload["subtask_id"])
        part_ids = [sid]
        if not pid:
            pid = next((int(ph.id) for ph in phases_by_id.values()
                        if any(str(st.id) == sid for st in (ph.subtasks or []))), 0)
    rec = None
    if rec_id:
        word = _AWAIT_OPTIONS.get(str(rec_id), (str(rec_id), ""))[0]
        rec = {"option_id": str(rec_id), "label": word, "reason": ""}
    status = "open" if task_key == "needs_you" else "closed_with_task"
    return {
        "id": f"awaiting-{kind}",
        "kind": "quality_check" if kind == "blocked_review" else "approval",
        "step_id": pid or None,
        "part_ids": part_ids,
        "part_id": part_ids[0] if part_ids else None,
        "status": status,
        "state": state_view("question", status),
        "subject": subject,
        "why_now": why,
        "issue": issue,
        "reason": "",
        **({"check_failed": checked,
            "headline": _park_words(pid, payload, pres)["headline"],
            "issue_word": _park_words(pid, payload, pres)["issue_word"]}
           if kind == "blocked_review" else {}),
        "options": opts,
        "recommendation": rec,
        "reversible": True,
        "since": str(blocker.get("since") or ""),
        "stalls_work": status == "open",
        "who_may_answer": {"key": "you_or_rules", "text": MESSAGES["question.who.you_or_rules"]},
        "based_on": None,
        "answer": None,
        "operator": {"awaiting_kind": kind, "endpoint": blocker.get("endpoint"),
                     "method": blocker.get("method")},
    }


_ANSWER_EVENTS = {
    "phase_retry_blocked_review": "retry",
    "phase_override_blocked_review": "override",
    "phase_decide_blocked_review": "decide",
}
#: The rows the engine writes when it parks a step on its quality check.
_PARK_EVENTS = frozenset({"phase_blocked_by_review_cap", "phase_blocked_review"})


def answered_quality_checks(task_dir: Path, *, partial_parts: frozenset = frozenset()
                            ) -> list[dict]:
    """Every quality-check answer in the run's log, as an answered question:
    what was chosen, when, by whom. Both log shapes the override routes
    write (per step: phase_id + reset_subtasks; whole task: advanced_phases
    + overridden_subtasks). ``actor`` is read when the route records one;
    until then the answer says "not recorded" — never "you"."""
    out: list[dict] = []
    # The question each step's latest park waited for, when it was the AI's
    # own (the engine writes cause "agent_question" + the question on the
    # park row). A NEEDS_USER park row without a cause is not read as one: a
    # check the AI could not settle did not pass, and the row cannot tell.
    asked: dict = {}
    #: each step's latest park row: the evidence its answered words may claim
    parked: dict = {}
    for row in _tail_rows(task_dir / "log.jsonl"):
        if row.get("type") in _PARK_EVENTS:
            parked[str(row.get("phase_id"))] = row
            if row.get("cause") == "agent_question":
                asked[str(row.get("phase_id"))] = str(row.get("question") or "")
            else:
                asked.pop(str(row.get("phase_id")), None)
            continue
        verb = _ANSWER_EVENTS.get(str(row.get("type") or ""))
        if not verb:
            continue
        pids = row.get("advanced_phases") if row.get("scope") == "task" else [row.get("phase_id")]
        parts = row.get("overridden_subtasks") if row.get("scope") == "task" else row.get("reset_subtasks")
        who = str(row.get("actor") or "unknown")
        for pid in [p for p in (pids or []) if p not in (None, "")] or [None]:
            label = MESSAGES[f"answer.{verb}"]
            these = {str(x) for x in (parts or [])}
            cause = "agent_question" if str(pid) in asked else ""
            if cause:
                subject = quote(asked[str(pid)], cap=400) or step_label(pid)
            elif pid is not None and these and these <= set(partial_parts):
                # Owner decision A — what was answered is the AI's own
                # "partial", not a failed check.
                subject = MESSAGES["partial.subject"].format(step=step_label(pid))
            else:
                # the words the step's park EVIDENCE allows (a park row that
                # names a failed review says "quality check"; a failed part
                # never does) — gate_messages, the one source
                park = parked.get(str(pid), {})
                subject = blocked_step_words(
                    pid, verdict=str(park.get("verdict") or ""),
                    cause=str(park.get("cause") or ""), reason=str(park.get("reason") or ""),
                    findings=park.get("critic_findings") or [])["subject"]
            out.append({
                "id": f"quality-check-{pid}-{len(out)}",
                "kind": "quality_check",
                "step_id": int(pid) if pid is not None else None,
                "part_ids": sorted(str(x) for x in (parts or [])),
                "part_id": None,
                "status": "answered",
                "state": state_view("question", "answered"),
                "subject": subject,
                "why_now": "",
                "issue": "",
                "reason": "",
                "options": [],
                "recommendation": None,
                "reversible": True,
                "since": "",
                "stalls_work": False,
                "who_may_answer": {"key": "you_or_rules", "text": MESSAGES["question.who.you_or_rules"]},
                "based_on": None,
                "answer": {
                    "option_id": verb, "label": label, "who": who,
                    "who_word": WHO_WORDS.get(who, WHO_WORDS["unknown"]),
                    "at": str(row.get("ts") or ""), "surface": "", "surface_word": "",
                    "based_on": None, "via": "", "operator": {"event": row.get("type")},
                },
                "operator": {"event": row.get("type"), "cause": cause},
            })
    return out


def self_reported_partial(task_obj: Any, snap_subs: Optional[dict] = None) -> frozenset:
    """Parts whose AI reported its own work as partial / failed (HR9) while
    the quality check did NOT fail it (no verdict, or PASS). For these the
    feed names that cause — never a failed quality check."""
    from okuro.orchestrator.owner_questions import HR9_MARKER

    asked = {str(q.get("part_id")) for q in (_g(task_obj, "owner_questions") or [])
             if str(q.get("outcome") or "").lower() in ("partial", "failed")}
    out = set()
    for p in _g(task_obj, "phases") or []:
        for st in p.subtasks or []:
            sid = str(st.id)
            if sid in asked or HR9_MARKER in str(getattr(st, "error", "") or ""):
                verdict = str(((snap_subs or {}).get(sid) or {}).get("review_verdict") or "").upper()
                if verdict in ("", "PASS"):
                    out.add(sid)
    return frozenset(out)


#: What an answer does (owner_questions.answer_effect) → okuro's words.
_EFFECT_WORDS = {
    "retry_with_answer": "owner_q.redispatch", "redispatch_queued": "owner_q.redispatch",
    "more_answers_needed": "owner_q.more_answers", "next_try": "owner_q.next_try",
    "next_run": "owner_q.next_run", "recorded": "owner_q.recorded",
    "waits_for_release": "owner_q.waits",
}


def _effect_words(effect: str, step: str, *, finished: bool) -> str:
    if effect == "noted":
        key = "owner_q.noted_finished" if finished else "owner_q.noted_running"
    else:
        key = _EFFECT_WORDS.get(effect, "owner_q.recorded")
    return MESSAGES[key].format(step=step)


def owner_question_views(task_obj: Any, task_key: str) -> list[dict]:
    """Owner decision A — every question a part's AI put to the owner
    (``task.owner_questions``), in the shared question shape, kind
    ``owner_question``. Only the owner answers it; it never stalls the run;
    an open one stays open after the run ends (it is not "closed with the
    task").

    What each option does is worded NOW from the part's state, by the rule
    the answer acts on (``owner_questions.answer_effect``) — never a label
    stored when the question was raised (MEASURED task-20261016-092045: a
    platform request read "this step stays parked" 6 h after its part had
    finished, and its recommended answer would have run the part again)."""
    from okuro.orchestrator import owner_questions as oq

    closed = task_key in ("done", "partly_done", "stopped", "failed")
    recurring = bool(str(_g(task_obj, "recurring_def_id") or ""))
    parts = {str(st.id): (p.id, st) for p in (_g(task_obj, "phases") or [])
             for st in p.subtasks or []}
    # Owner, 2026-11-03: what okuro lacked (a platform request) is never a
    # card, in any run and whatever its status — open, answered or noted,
    # also a record written before the rule. The run's "What okuro lacked"
    # document and the maintainers' gap register list it.
    records = [r for r in _g(task_obj, "owner_questions") or []
               if isinstance(r, dict) and oq.kind_of(r) == oq.KIND_WORK]
    out: list[dict] = []
    for rec in records:
        if not rec.get("id"):
            continue
        raw_status = str(rec.get("status") or "open")
        if raw_status == "joined":
            continue          # it IS a download / make-live question: that card asks it
        if raw_status == oq.NOTED:
            continue          # a Try run's prose note beside its question: never a card
        part_id = str(rec.get("part_id") or "")
        pid = rec.get("step_id")
        if pid is None and part_id in parts:
            pid = parts[part_id][0]
        step = step_label(pid) if pid else "this run"
        kind = oq.KIND_WORK
        part_done = part_id in parts and str(parts[part_id][1].status) in oq.FINISHED_PART
        parked = bool(part_id) and oq.parked_phase(task_obj, part_id) is not None
        others_open = any(x is not rec and str(x.get("status") or "open") == "open"
                          and str(x.get("part_id") or "") == part_id for x in records)

        def effect_of(option_id: str) -> str:
            return oq.answer_effect(kind, option_id, closed=closed, recurring=recurring,
                                    parked=parked, finished=part_done, others_open=others_open)

        reason = ""
        if raw_status == "answered":
            status = "answered"
            via = str((rec.get("answer") or {}).get("via") or "")
            if rec.get("carried"):
                reason = MESSAGES["owner_q.carried"]
            elif via == "linked":
                reason = MESSAGES["owner_q.linked"]
        elif raw_status == "replaced":
            status, reason = "no_longer_needed", MESSAGES["owner_q.replaced"]
        else:
            status = "open"
        why = ""
        if status == "open":
            ai_why = quote(rec.get("why"), cap=200).rstrip(".")
            partial = str(rec.get("outcome") or "").lower() in ("partial", "failed")
            if ai_why:
                _note_quoted(ai_why)
            if ai_why and rec.get("source") == "structured":
                # The AI's own reason for asking.
                why = MESSAGES["owner_q.why"].format(step=step, reason=ai_why)
            elif partial and ai_why:
                # Prose: the context the AI added ("gap spans 4 cycles").
                why = MESSAGES["owner_q.why_partial_ctx"].format(step=step, reason=ai_why)
            elif ai_why:
                why = MESSAGES["owner_q.why"].format(step=step, reason=ai_why)
            elif partial:
                why = MESSAGES["owner_q.why_partial"].format(step=step)
            else:
                why = MESSAGES["owner_q.why_plain"].format(step=step)
        rec_id = str(rec.get("recommendation") or "")
        options = []
        rec_view = None
        for o in rec.get("options") or []:
            oid = str(o.get("id") or "")
            label = quote(o.get("label"), cap=160)
            eff = effect_of(oid)
            options.append({"option_id": oid, "label": label,
                            "consequence": _effect_words(eff, step, finished=part_done),
                            "detail": quote(o.get("detail") or "", cap=200),
                            "recommended": bool(rec_id) and oid == rec_id,
                            "operator": {"effect": eff}})
            if rec_id and oid == rec_id:
                rec_view = {"option_id": oid, "label": label, "reason": ""}
        # One line for the card: the same for every answer, or each answer's.
        free_effect = _effect_words(effect_of(""), step, finished=part_done)
        said = {o["consequence"] for o in options} or {free_effect}
        effect = (next(iter(said)) if len(said) == 1 else
                  " ".join(f"{o['label']}: {o['consequence']}" for o in options))
        answer = None
        a = rec.get("answer") if isinstance(rec.get("answer"), dict) else None
        if a and status == "answered":
            who = str(a.get("who") or "unknown")
            surface = str(a.get("surface") or "")
            answer = {
                "option_id": str(a.get("option_id") or ""),
                "label": quote(a.get("label") or a.get("text") or "", cap=160),
                # The owner's own words (quoted, never okuro's).
                "detail": quote(a.get("text") or "", cap=300),
                "who": who, "who_word": WHO_WORDS.get(who, WHO_WORDS["unknown"]),
                "at": str(a.get("at") or ""), "surface": surface,
                "surface_word": SURFACE_WORDS.get(surface, ""), "based_on": None,
                "via": str(a.get("via") or ""),
                "operator": {"from_task": str(a.get("from_task") or "")},
            }
        link = rec.get("recurring") if isinstance(rec.get("recurring"), dict) else {}
        out.append({
            "id": str(rec["id"]),
            "kind": "owner_question",
            "step_id": int(pid) if pid else None,
            "part_ids": [part_id] if part_id else [],
            "part_id": part_id or None,
            "status": status,
            "state": state_view("question", status),
            "subject": quote(rec.get("subject"), cap=240),
            "why_now": why,
            "issue": "",
            "reason": reason,
            "options": options,
            "free_answer": True,
            # What an answer does (okuro's words) — the same for every option.
            "effect": effect if status == "open" else "",
            "free_answer_label": MESSAGES["owner_q.free"],
            "recommendation": rec_view,
            "reversible": True,
            "since": str(rec.get("raised_at") or ""),
            # Nothing waits for it: the run goes on (S1 = B may accept the
            # work); the question stays the owner's.
            "stalls_work": False,
            "who_may_answer": {"key": "only_you", "text": MESSAGES["question.who.only_you"]},
            "based_on": None,
            "answer": answer,
            "operator": {
                "endpoint": f"/api/tasks/{_g(task_obj, 'id')}/owner-questions/{rec['id']}/answer",
                "source": str(rec.get("source") or ""), "raw": str(rec.get("raw") or ""),
                "outcome": str(rec.get("outcome") or ""),
                "times_raised": int(rec.get("times_raised") or 1),
                "recurring_key": str(link.get("key") or ""),
                "runs": int(link.get("runs") or 0),
            },
        })
    return out


def _capped_parts(blocker: Optional[dict]) -> set:
    """Parts a quality-check question is about (the blocker's own list)."""
    if not blocker or blocker.get("kind") != "blocked_review":
        return set()
    payload = blocker.get("payload") or {}
    ids = set(str(x) for x in payload.get("capped_subtasks") or [])
    for f in payload.get("critic_findings") or []:
        if isinstance(f, dict) and f.get("subtask_id"):
            ids.add(str(f["subtask_id"]))
    return ids


# ── heartbeat ─────────────────────────────────────────────────────────────

_TAIL_BYTES = 256 * 1024


def _tail_rows(path: Path) -> list[dict]:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > _TAIL_BYTES:
                f.seek(size - _TAIL_BYTES)
                f.readline()
            data = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in data.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def activity_by_part(task_dir: Path) -> tuple[Optional[float], dict[str, dict]]:
    """(last change epoch for the task, {part: {last_event_at, activity}})
    from the tails of log.jsonl and .activity.jsonl."""
    last: Optional[float] = None
    parts: dict[str, dict] = {}
    for name in ("log.jsonl", ".activity.jsonl"):
        for row in _tail_rows(task_dir / name):
            ts = _parse_ts(row.get("ts"))
            if ts is None:
                continue
            last = ts if last is None or ts > last else last
            sid = str(row.get("subtask_id") or row.get("subtask") or "")
            if not sid:
                continue
            p = parts.setdefault(sid, {"last_event_at": None, "activity": ""})
            if p["last_event_at"] is None or ts >= p["last_event_at"]:
                p["last_event_at"] = ts
            if row.get("type") == "text" and row.get("text"):
                p["activity"] = quote_activity(row["text"])
    return last, parts


def _since_text(age: Optional[int]) -> str:
    if age is None:
        return ""
    if age < 60:
        return MESSAGES["heartbeat.just_now"]
    m = age // 60
    if m < 60:
        return MESSAGES["heartbeat.minutes"].format(n=m)
    h = m // 60
    if h < 48:
        return MESSAGES["heartbeat.hours"].format(n=h)
    return MESSAGES["heartbeat.days"].format(n=h // 24)


_LIVE_TASK_KEYS = frozenset({"working", "machine", "planning", "retrying"})
NO_NEWS_AFTER_S = 120


def refresh_live_fields(proj: dict, *, now: Optional[float] = None) -> dict:
    """Clock-derived fields, recomputed on every read (cached snapshots too):
    age, "No news for N min", and the motion that depends on them (MR1, MR9)."""
    if not proj:
        return proj
    now = time.time() if now is None else now
    hb = proj.get("heartbeat") or {}
    last = _parse_ts(hb.get("last_change_at"))
    age = None if last is None else max(0, int(now - last))
    live = proj.get("state", {}).get("key") in _LIVE_TASK_KEYS
    no_news = bool(live and age is not None and age > NO_NEWS_AFTER_S)
    hb["age_s"] = age
    hb["no_news"] = no_news
    hb["text"] = MESSAGES["heartbeat.no_news"].format(m=max(2, age // 60)) if no_news else ""
    hb["since_text"] = _since_text(age)
    proj["heartbeat"] = hb
    moving = live and not no_news
    proj["state"]["motion"] = STATE_TABLE[("task", proj["state"]["key"])][3] if moving else "none"
    for step in proj.get("steps") or []:
        smotion = STATE_TABLE[("step", step["state"]["key"])][3]
        step["state"]["motion"] = smotion if moving else "none"
        for part in step.get("parts") or []:
            pm = STATE_TABLE[("part", part["state"]["key"])][3]
            part["state"]["motion"] = pm if moving else "none"
    return proj


# ── the projection ────────────────────────────────────────────────────────

def build_projection(snapshot: dict, task_obj: Any, task_dir: Path, artifacts: Iterable[Any],
                     *, now: Optional[float] = None) -> dict:
    """The shared status feed for one task (see module doc)."""
    from okuro.orchestrator.state import (
        PLAN_GATE_ID, current_decision_gate, is_resumable, revive_refusal, REVIVE_VERBS,
    )

    now = time.time() if now is None else now
    token = _QUOTED.set([])
    try:
        return _build(snapshot, task_obj, task_dir, artifacts, now)
    finally:
        _QUOTED.reset(token)


def _build(snapshot: dict, task_obj: Any, task_dir: Path, artifacts: Iterable[Any],
           now: float) -> dict:
    from okuro.orchestrator.state import (
        PLAN_GATE_ID, answer_token, current_decision_gate, is_resumable, revive_refusal,
        REVIVE_VERBS,
    )

    task_id = str(snapshot.get("task_id") or task_dir.name)
    phases = sorted(list(_g(task_obj, "phases") or []), key=lambda p: p.id)
    phases_by_id = {p.id: p for p in phases}
    snap_phases = {p["id"]: p for p in snapshot.get("phases") or []}
    adrs = list(_g(task_obj, "adrs") or [])
    status = str(_g(task_obj, "status") or "")
    halt_reason = str(_g(task_obj, "halt_reason") or "")
    aw = _g(task_obj, "awaiting")
    awaiting = None
    if aw is not None:
        awaiting = {k: _g(aw, k) for k in ("kind", "endpoint", "since", "message")}
    from okuro.orchestrator.state import waiting_on

    aw_on = waiting_on(aw) if aw is not None else ""
    all_parts = [st for p in phases for st in (p.subtasks or [])]
    review_active = {st["id"] for p in snapshot.get("phases") or [] for st in p["subtasks"]
                     if st.get("review_in_progress")}
    retrying = any(_part_state(st, task_key="working", now=now, review_active=False) == "retrying"
                   for st in all_parts)
    any_running = any(str(st.status) in ("running", "waiting_job") for st in all_parts)
    task_key = task_state_key(
        status=status, halt_reason=halt_reason,
        awaiting_kind=str((awaiting or {}).get("kind") or ""), awaiting_on=aw_on,
        adrs=adrs,
        job_states=[str((st.job_run or {}).get("state") or "") for st in all_parts
                    if st.status == "waiting_job"],
        retrying=retrying, any_running=any_running,
    )
    # B8 (I03) — the engine left for new code and its launcher holds the run
    # through the respawn gap: Interrupted, resuming by itself.
    restarting = (task_key in ("working", "planning", "retrying", "not_started")
                  and restart_in_progress(task_dir))
    if restarting:
        task_key = "interrupted"

    try:
        cur = current_decision_gate(task_obj)
    except Exception:  # noqa: BLE001 — display path
        cur = None
    current_phase_id = cur[0] if cur else None

    questions: list[dict] = []
    q_by_phase: dict[int, dict] = {}
    for p in phases:
        gate = getattr(p, "decision_gate", None)
        if gate is None:
            continue
        q = _gate_question(task_obj, p, gate, task_key=task_key, awaiting=awaiting,
                           phases_by_id=phases_by_id, current_phase_id=current_phase_id)
        per_recipe = _recipe_questions(task_obj, p, gate, q)
        if per_recipe:
            questions.extend(per_recipe)
            q_by_phase[p.id] = per_recipe[-1]
            continue
        questions.append(q)
        q_by_phase[p.id] = q
    snap_subs = {st["id"]: st for p in snapshot.get("phases") or [] for st in p.get("subtasks") or []}
    partial_parts = self_reported_partial(task_obj, snap_subs)
    answered_checks = answered_quality_checks(task_dir, partial_parts=partial_parts)
    questions.extend(answered_checks)
    # Who accepted each step's failed check (the last accept on record that
    # names someone) — the node says "accepted by your autopilot".
    accepted_by: dict = {}
    last_cause: dict = {}
    for q in answered_checks:
        a = q.get("answer") or {}
        if a.get("option_id") == "override" and a.get("who") not in (None, "", "unknown"):
            accepted_by[q.get("step_id")] = a.get("who_word")
        last_cause[q.get("step_id")] = (q.get("operator") or {}).get("cause") or ""
    asked_steps = {sid for sid, c in last_cause.items() if c == "agent_question"}
    blocker = snapshot.get("blocker")
    _bp = (blocker or {}).get("payload") or {}
    if (blocker or {}).get("kind") == "blocked_review" and _bp.get("cause") == "agent_question":
        # Parked now on the AI's question: the step's check lines say so.
        try:
            asked_steps.add(int(_bp.get("phase_id")))
        except (TypeError, ValueError):
            pass
    if blocker:
        aq = _awaiting_question(task_id, blocker, task_key=task_key, phases_by_id=phases_by_id,
                                partial_parts=partial_parts,
                                owner_qs=_g(task_obj, "owner_questions") or [])
        if aq:
            questions.append(aq)
    # Owner decision A — after the question the run waits on: these never stall it.
    owner_qs = owner_question_views(task_obj, task_key)
    questions.extend(owner_qs)

    docs = documents_by_part(task_id, artifacts)
    last_change, activity = activity_by_part(task_dir)
    part_ids = [st.id for st in all_parts]

    steps: list[dict] = []
    for p in phases:
        sp = snap_phases.get(p.id) or {}
        snap_sub = {s["id"]: s for s in sp.get("subtasks") or []}
        parts_out = []
        keys = []
        for st in p.subtasks or []:
            pk = _part_state(st, task_key=task_key, now=now, review_active=st.id in review_active)
            # The blocker the owner must answer is the truth for its parts —
            # the per-part verdict badge can still read PASS from an earlier
            # round (MEASURED structure-watch: "REVIEW 3 OF 5 · PASS" beside
            # "quality check didn't pass").
            if (pk in ("done", "failed") and sp.get("state") == "blocked_review"
                    and task_key != "stopped" and st.id in _capped_parts(blocker)
                    and ((blocker or {}).get("payload") or {}).get("cause") in (
                        "owner_question", "agent_question")):
                pk = "asks_you"
            elif (pk == "done" and sp.get("state") == "blocked_review" and task_key != "stopped"
                    and st.id in _capped_parts(blocker)):
                pk = "quality_needs_you"
            keys.append(pk)
            act = activity.get(st.id) or {}
            job = (snap_sub.get(st.id) or {}).get("job") or None
            jp = (job or {}).get("progress") if job else None
            started = _parse_ts((_g(st, "job_run") or {}).get("started_at"))
            progress = part_progress(jp, elapsed_s=(now - started) if started else None)
            why = ""
            if pk == "failed":
                why = _plain_error(st.error) or "It did not finish."
            elif pk == "stopped":
                why = ("Stopped by your answer."
                       if str(st.output_summary or "").startswith(_STOP_PREFIX)
                       else "Did not run — the task was stopped.")
            elif pk == "skipped":
                why = ("Skipped by an answer."
                       if str(st.output_summary or "").startswith(_SKIP_PREFIX) else "Skipped.")
            elif pk == "retrying":
                why = f"Tries again at {str(st.not_before)[11:16]} UTC."
            elif pk == "machine_queued":
                why = _queued_why(st)
            elif pk == "parked":
                why = MESSAGES["part.parked"]
            pdocs = docs.get(st.id, [])
            parts_out.append({
                "part_id": st.id,
                "state": state_view("part", pk),
                "why": why,
                "worker": _worker(st, pk),
                "title": quote(st.description, cap=140),
                "progress": progress,
                "review": review_view({**(snap_sub.get(st.id) or {}),
                                       "review_state": str(getattr(st, "review_state", "") or ""),
                                       "accepted_by": accepted_by.get(p.id, ""),
                                       "asked_owner": p.id in asked_steps,
                                       "self_reported_partial": str(st.id) in partial_parts}, pk),
                "activity": act.get("activity", "") if not _is_job(st) else "",
                "last_event_at": _iso(act.get("last_event_at")),
                "documents": [d for d in pdocs if d["level"] == "owner"],
                "document_count": sum(1 for d in pdocs if d["level"] == "owner"),
                "operator": {
                    "subtask_id": st.id, "raw_status": st.status, "retries": st.retries,
                    "error": st.error or "",
                    "documents": [d for d in pdocs if d["level"] != "owner"],
                },
            })
        q = q_by_phase.get(p.id)
        plan_change = str(getattr(p, "kind", "") or "") == "plan_change"
        sk = _step_state(p, keys, task_key=task_key,
                         question_status=(q or {}).get("status", ""))
        if plan_change and sk != "needs_you":
            sk = "plan_change"
        why = ""
        if sk == "plan_change":
            why = MESSAGES["plan_change.closed"]
        elif plan_change:
            why = MESSAGES["plan_change.open"]
        elif sk == "skipped":
            why = "Skipped by your answer." if any(
                str(st.output_summary or "").startswith(_SKIP_PREFIX) for st in p.subtasks or []
            ) else "Skipped."
        elif sk == "stopped":
            why = "Did not run — the task was stopped."
        elif sk == "replaced":
            why = "Replaced by a plan change."
        elif sk == "failed":
            nf = sum(1 for k in keys if k == "failed")
            why = (MESSAGES["step.failed_needs_you"].format(nf=nf, n=len(keys))
                   if str(p.status or "") == "blocked_review" and task_key == "needs_you"
                   else f"{nf} of {len(keys)} parts failed.")
        elif sk == "done" and any(str(getattr(st, "review_state", "") or "") == "overridden"
                                  for st in p.subtasks or []):
            why = MESSAGES["step.accepted_answer" if p.id in asked_steps else "step.accepted"]
        steps.append({
            "step_id": p.id,
            "kind": "plan_change" if plan_change else "step",
            "name": quote(p.name, cap=80),
            "label": step_label(p.id),
            "state": state_view("step", sk),
            "why": why,
            "question_id": (q or {}).get("id"),
            "parts": parts_out,
            "operator": {"phase_status": str(p.status or ""),
                         "aggregate": sp.get("state", "")},
        })

    # progress: one figure; replaced never counts, skipped never "done" (RQ7);
    # a plan change is not a step (B4, P10: "0/0 · Done").
    counted = [s for s in steps if s["state"]["key"] != "replaced" and s["kind"] == "step"]
    n = len(counted)
    k_done = sum(1 for s in counted if s["state"]["key"] == "done")
    k_skipped = sum(1 for s in counted if s["state"]["key"] == "skipped")
    focus_step = next((s for s in counted if s["state"]["key"] in
                       ("needs_you", "working", "machine", "machine_queued", "failed")), None)
    closed = task_key in ("done", "partly_done", "stopped", "failed")
    if closed or not counted:
        text = (MESSAGES["progress.closed_skipped"].format(k=k_done, n=n, s=k_skipped)
                if k_skipped else MESSAGES["progress.closed"].format(k=k_done, n=n))
        k_pos = k_done
    else:
        k_pos = (counted.index(focus_step) + 1) if focus_step else min(n, k_done + k_skipped + 1)
        text = MESSAGES["progress.running"].format(k=k_pos, n=n)
    progress = {"finished": k_done, "skipped": k_skipped,
                "replaced": sum(1 for s in steps if s["state"]["key"] == "replaced"),
                "total": n, "position": k_pos, "text": text}

    # focus + why + needs
    open_q = next((q for q in questions if q["status"] == "open"), None)
    focus_part = None
    if focus_step:
        focus_part = next((pt for pt in focus_step["parts"] if pt["state"]["key"] in
                           ("needs_you", "quality_needs_you", "asks_you", "working", "quality_check",
                            "machine", "machine_queued", "parked", "failed")), None)
    why, sentence = _why_and_focus(task_key, task_obj, steps, focus_step, focus_part, open_q,
                                   adrs, k_done, k_skipped, phases_by_id, task_dir=task_dir,
                                   restarting=restarting, partial_parts=partial_parts)
    owner_open = next((q for q in owner_qs if q["status"] == "open"), None)
    needs = _needs(task_key, open_q, task_obj, why, restarting=restarting, owner_open=owner_open)
    for q in (open_q, owner_open):
        if q and q.get("subject"):
            _note_quoted(q["subject"])

    # the actions the backend would accept (RQ2) — same rule as the routes
    td = {"status": status, "halt_reason": halt_reason}
    actions = [{"verb": v, "allowed": revive_refusal(td, v) is None} for v in REVIVE_VERBS]

    owner_docs = [d for part_docs in docs.values() for d in part_docs if d["level"] == "owner"]
    proj = {
        "version": 1,
        "state": state_view("task", task_key),
        "why": why,
        "needs": needs,
        "progress": progress,
        "focus": {"sentence": sentence,
                  "step_id": (focus_step or {}).get("step_id"),
                  "part_id": (focus_part or {}).get("part_id")},
        "heartbeat": {"last_change_at": _iso(last_change), "age_s": None, "no_news": False,
                      "text": "", "since_text": ""},
        "steps": steps,
        "plan_changes": plan_changes_view(_g(task_obj, "revisions") or [], task_obj),
        "workflow": workflow_view(task_obj),
        "permission": permission_view(task_obj),
        "questions": questions,
        "documents": sorted(owner_docs, key=lambda d: d["created_at"], reverse=True),
        "actions": actions,
        # B8 (X01) — the state this projection shows; an answer sends it back
        # (X-Okuro-Answer-Token) and a stale one is refused (api.answer_guard).
        "answer_token": answer_token({"status": status, "halt_reason": halt_reason,
                                      "awaiting": awaiting or {}}),
        "operator": {
            "status": status, "halt_reason": halt_reason,
            "lifecycle_state": (snapshot.get("lifecycle") or {}).get("state", ""),
            "unassigned_documents": docs.get("", []),
            "part_ids": part_ids,
            "role_ids": sorted({str(st.role) for st in all_parts if st.role}),
            "resumable": bool(is_resumable({"status": status, "halt_reason": halt_reason,
                                             "awaiting": bool(aw)})),
            "plan_gate": PLAN_GATE_ID,
            # quoted content inside okuro sentences (why / focus / needs)
            "quoted": sorted(set(_QUOTED.get() or [])),
        },
    }
    return refresh_live_fields(proj, now=now)


def _count(n: int) -> str:
    return f"{n} step" if n == 1 else f"{n} steps"


def plan_changes_view(revisions: Iterable[dict], task_obj: Any = None) -> list[dict]:
    """B4 — every recorded plan change (``task.revisions``), oldest first:
    who, when, why (quoted) and what it replaced / added.

    B5 — each card says what happened in the owner's words (``state`` Applied
    / Proposed, ``headline``, ``why``): a follow-up added and the step it runs
    after (P02), a re-plan that kept the owner's follow-up (P03, listed in
    ``kept_follow_ups``) or a waiting fan-out (P05), the parallel parts added,
    a newer workflow version taken. A plan change put to the owner and not
    answered yet is a Proposed card after the applied ones (P07), linked to
    its question; one answered keep / stop reads Kept / Stopped.

    Plan cards (Q1 = A) — every card says ``plans`` ("Plan 1 → Plan 2"; the
    initial plan is Plan 1) and ``at_step_id``, the step it sits on (a
    plan-change step) or just before; ``old_steps`` / ``new_steps`` under
    ``from_plan`` / ``to_plan`` are the two plans side by side. Re-plan
    signals no revision tells (before B4, or ones that changed nothing) are
    cards too (O-B = B)."""
    texts = {i.id: str(i.text or "") for i in (_g(task_obj, "interventions") or [])}
    step_ids = sorted(p.id for p in (_g(task_obj, "phases") or [])
                      if str(getattr(p, "kind", "") or "") != "plan_change")
    out: list[dict] = []
    for r in revisions or []:
        if not isinstance(r, dict):
            continue
        who = REVISION_WHO.get(str(r.get("by") or ""), "okuro")
        replaced = [int(x) for x in r.get("replaced_steps") or [] if str(x).isdigit()]
        added = [int(x) for x in r.get("added_steps") or [] if str(x).isdigit()]
        kind = str(r.get("kind") or "")
        kept = [x for x in r.get("kept_follow_ups") or [] if x in texts]
        why = ""
        if kind == "follow_up":
            headline = MESSAGES["plan_change.follow_up"]
            before = [sid for sid in step_ids if added and sid < added[0]]
            why = (MESSAGES["plan_change.follow_up_why"].format(step=step_label(before[-1]))
                   if before else MESSAGES["plan_change.follow_up_first"])
        elif kept:
            headline = MESSAGES["plan_change.kept_follow_up"]
            why = MESSAGES["plan_change.kept_follow_up_why"]
        elif r.get("kept_fanouts"):
            headline = MESSAGES["plan_change.kept_parts"]
            why = MESSAGES["plan_change.kept_parts_why"]
        elif kind == "fan_out":
            headline = MESSAGES["plan_change.fan_out"]
        elif kind == "workflow_fix":
            headline = MESSAGES["plan_change.workflow_fix"].format(rev=int(r.get("workflow_rev") or 0))
        else:
            headline = MESSAGES["plan_change.replan"].format(who=who)
        out.append({
            "rev": int(r.get("rev") or 0),
            "at": str(r.get("at") or ""),
            "state": state_view("plan_change", "applied"),
            "headline": headline,
            "why": why,
            "who_word": who,
            "text": MESSAGES["plan_change.text"].format(
                who=who, replaced=_count(len(replaced)), added=_count(len(added))),
            "detail": quote(r.get("why"), cap=300),
            "kept_follow_ups": [{"id": x, "detail": quote(texts[x], cap=300)} for x in kept],
            "replaced_step_ids": replaced,
            "added_step_ids": added,
            "question_id": None,
            "plans": MESSAGES["plan_change.plans"].format(
                rev=int(r.get("rev") or 0), to_rev=int(r.get("rev") or 0) + 1),
            "_cols": (replaced, added, str(r.get("at") or ""), int(r.get("rev") or 0), None),
            "operator": {"kind": kind, "by": str(r.get("by") or ""),
                         "replaced_parts": list(r.get("replaced") or []),
                         "signals": list(r.get("signals") or []),
                         "changes": list(r.get("changes") or []),
                         "rebased_from": r.get("rebased_from"),
                         "gate_id": str(r.get("gate_id") or "")},
        })
    out.sort(key=lambda x: x["rev"])
    out += (_proposed_changes(task_obj) + _answered_changes(task_obj)
            + _failed_follow_ups(task_obj) + _failed_councils(task_obj))
    # O-B = B — every re-plan signal no card above tells: one applied before
    # B4 recorded revisions, or one that changed nothing (declined, refused,
    # failed, still to be checked). The frontend no longer words them.
    told = {sig for c in out for sig in c["operator"].get("signals") or []}
    out += _signal_changes(task_obj, told)
    # Applied changes from before B4 have no revision number: the plans
    # count every applied change in time order.
    applied = [c for c in out if c["state"]["key"] == "applied"]
    if any(c["operator"]["kind"] == "pre_b4" for c in applied):
        for n, c in enumerate(sorted(applied, key=lambda c: c["at"]), start=1):
            c["plans"] = MESSAGES["plan_change.plans"].format(rev=n, to_rev=n + 1)
            if c.get("_cols"):
                c["_cols"] = (*c["_cols"][:3], n, c["_cols"][4])
    # Q1 = A — the old plan and the new plan, side by side.
    for c in out:
        cols = c.pop("_cols", None)
        c["old_steps"], c["new_steps"] = (
            _plan_columns(task_obj, cols[0], cols[1], cols[2], cols[4]) if cols else ([], []))
        c["from_plan"] = (MESSAGES["plan_change.plan"].format(rev=cols[3])
                          if cols and (c["old_steps"] or c["new_steps"]) else "")
        c["to_plan"] = (MESSAGES["plan_change.plan"].format(rev=cols[3] + 1)
                        if c["from_plan"] else "")
    # Where each card sits in the flow: on the plan-change step that asked
    # it (its question), else just before the first step it added; None =
    # after the last step.
    from okuro.orchestrator.gate_identity import phase_of

    for c in out:
        gid = str(c["operator"].get("gate_id") or c.get("question_id") or "")
        asked = phase_of(task_obj, gid) if task_obj is not None else None
        asked_on = (asked.id if asked is not None
                    and str(getattr(asked, "kind", "") or "") == "plan_change" else None)
        c["at_step_id"] = asked_on or (min(c["added_step_ids"])
                                       if c["added_step_ids"] else c.get("at_step_id"))
        c.setdefault("plans", "")
    return out


def _finished_by(st: Any, at: str) -> bool:
    """Had this part finished when the plan changed at ``at`` ("" = now)?
    A part with no recorded finish counts by its status (older tasks)."""
    if str(_g(st, "status") or "") not in ("done", "skipped", "failed"):
        return False
    done_at = str(_g(st, "completed_at") or "")[:19]
    return not (at and done_at and done_at > at[:19])


def _change_times(task_obj: Any) -> dict[str, str]:
    """When each plan change was made, by the mark it leaves on the parts it
    supersedes (state.replace_remaining: ``replan:<signal id>``)."""
    out: dict[str, str] = {}
    for r in _g(task_obj, "revisions") or []:
        if isinstance(r, dict):
            for sig in r.get("signals") or []:
                out[f"replan:{sig}"] = str(r.get("at") or "")
    for i in _g(task_obj, "interventions") or []:
        rp = getattr(i, "replan", None) or {}
        if rp.get("status") == "applied":
            out.setdefault(f"replan:{i.id}", str(rp.get("settled_at") or i.ts or ""))
    return out


def _out_of_plan(st: Any, at: str, times: dict[str, str]) -> bool:
    """Was this part no longer to come when the plan changed at ``at`` ("" =
    now)? Finished by then (``_finished_by``), or superseded by a change made
    BEFORE it — the rule closed_phase_status closes a phase with (superseded
    → replaced). A supersession of unknown time (a continuation's) counts as
    out of the plan."""
    if str(_g(st, "status") or "") != "superseded":
        return _finished_by(st, at)
    if not at:
        return True
    known = [w for w in (times.get(str(m), "") for m in _g(st, "superseded_by") or []) if w]
    return not known or min(known)[:19] < at[:19]


def _plan_columns(task_obj: Any, replaced, added, at: str = "", proposal=None):
    """Q1 = A — the plan before and after a change, as two step lists for
    side-by-side columns (row ``kind``): the steps still to come at ``at`` (``kept`` on both
    sides, ``replaced`` on the old side) and the new steps (``added``). A
    step that had finished before the change is history, not plan. A
    proposal's new steps are not steps yet: no id, no number."""
    phases = sorted((p for p in (_g(task_obj, "phases") or [])
                     if str(getattr(p, "kind", "") or "") != "plan_change"), key=lambda p: p.id)
    replaced, added = set(replaced or []), set(added or [])
    first_new = min(added) if added else None
    times = _change_times(task_obj)

    def row(p, change):
        return {"step_id": p.id, "label": step_label(p.id), "name": quote(p.name, cap=80),
                "kind": change}

    kept = [p for p in phases if p.id not in replaced and p.id not in added
            and (first_new is None or p.id < first_new) and p.subtasks
            and not all(_out_of_plan(st, at, times) for st in p.subtasks)]
    if not replaced and not added and not proposal:
        return [], []
    old = sorted([row(p, "kept") for p in kept]
                 + [row(p, "replaced") for p in phases if p.id in replaced],
                 key=lambda r: r["step_id"])
    new = [row(p, "kept") for p in kept] + [row(p, "added") for p in phases if p.id in added]
    for prop in proposal or []:
        new.append({"step_id": None, "label": "", "name": quote(prop.get("name"), cap=80),
                    "kind": "added"})
    return old, new


def _would_replace(task_obj: Any, parts) -> list[int]:
    """The steps a staged proposal would empty: every part still to run is
    one it supersedes."""
    gone = set(parts or [])
    times = _change_times(task_obj)
    return [p.id for p in (_g(task_obj, "phases") or [])
            if p.subtasks and any(st.id in gone for st in p.subtasks)
            and all(st.id in gone or _out_of_plan(st, "", times) for st in p.subtasks)]


def _change_why(req: dict, text: str = "") -> str:
    """The why of a plan change: the finding and what it changes for the plan
    (``replan.consequence``) — never the bare finding (MEASURED
    task-20261012-104210 09:01: "12 GB is the owner's earlier pre-consent
    figure", without that the downloads exceed it)."""
    from okuro.orchestrator.replan import consequence

    finding = str((req or {}).get("reason") or text or "").strip()
    what = consequence(req or {}, finding)
    if not what:
        return finding
    return MESSAGES["plan_change.consequence"].format(finding=finding.rstrip("."), what=what)


def _signal_changes(task_obj: Any, told: set) -> list[dict]:
    """O-B = B — a card for every re-plan signal no other card tells."""
    if task_obj is None:
        return []
    phases = [p for p in (_g(task_obj, "phases") or [])
              if str(getattr(p, "kind", "") or "") != "plan_change"]
    out = []
    for i in _g(task_obj, "interventions") or []:
        rp = getattr(i, "replan", None) or {}
        status = str(rp.get("status") or "pending")
        if i.kind != "replan" or i.id in told or status not in (
                "applied", "declined", "refused", "failed", "pending"):
            continue
        req = rp.get("request") or {}
        pid = rp.get("phase_id")
        step = step_label(pid) if pid is not None else "a step"
        after = sorted(p.id for p in phases if pid is not None and p.id > int(pid))
        at = str(rp.get("settled_at") or i.ts or "")
        entry = {"rev": None, "at": at, "who_word": "", "text": "",
                 "detail": quote(_change_why(req, i.text), cap=500),
                 "kept_follow_ups": [], "replaced_step_ids": [], "added_step_ids": [],
                 "question_id": None, "at_step_id": after[0] if after else None,
                 "operator": {"kind": status, "signals": [i.id],
                              "gate_id": str(rp.get("gate_id") or ""),
                              "note": str(rp.get("note") or "")}}
        note = quote(rp.get("note") or "", cap=200)
        if status == "applied":
            gone = set(rp.get("superseded") or [])
            # closed_phase_status — superseded (by this or an earlier
            # change) or skipped, and this change superseded some of it.
            replaced = [p.id for p in phases if p.subtasks
                        and any(st.id in gone for st in p.subtasks)
                        and all(st.id in gone or st.status in ("superseded", "skipped")
                                for st in p.subtasks)]
            added = [int(x) for x in rp.get("new_phases") or [] if str(x).isdigit()]
            who = "you" if rp.get("owner_choice") else "okuro"
            entry.update(
                state=state_view("plan_change", "applied"),
                headline=MESSAGES["plan_change.replan"].format(who=who), why="",
                who_word=who, replaced_step_ids=replaced, added_step_ids=added,
                text=MESSAGES["plan_change.text"].format(
                    who=who, replaced=_count(len(replaced)), added=_count(len(added))),
                _cols=(replaced, added, at, 1, None))
            entry["operator"]["kind"] = "pre_b4"
        elif status == "pending":
            entry.update(state=state_view("plan_change", "pending"),
                         headline=MESSAGES["plan_change.pending"].format(step=step),
                         why=MESSAGES["plan_change.pending_why"])
        else:
            key = {"declined": "plan_change.declined", "refused": "plan_change.refused",
                   "failed": "plan_change.check_failed"}[status]
            entry.update(state=state_view("plan_change", "failed" if status == "failed" else "kept"),
                         headline=MESSAGES[key].format(step=step),
                         why=note or MESSAGES["plan_change.stays"])
        out.append(entry)
    return out


def _proposal_base(rp: dict, task_obj: Any) -> int:
    """The plan revision a change was put to the owner against (0 = the
    initial plan, which the owner calls Plan 1)."""
    from okuro.orchestrator.state import current_plan_rev

    base = rp.get("proposal_rev")
    return int(base) if base is not None else current_plan_rev(task_obj)


def _answered_changes(task_obj: Any) -> list[dict]:
    """A plan change put to the owner and answered keep or stop: not made.
    Before, its card vanished with the answer."""
    if task_obj is None:
        return []
    from okuro.orchestrator.gate_identity import gate_of

    out = []
    for i in _g(task_obj, "interventions") or []:
        rp = getattr(i, "replan", None) or {}
        gid = str(rp.get("gate_id") or "")
        gate = gate_of(task_obj, gid)
        if i.kind != "replan" or rp.get("status") != "refused" or gate is None:
            continue
        chosen = next((o for o in gate.options or [] if o.id == gate.selected_option_id), None)
        effect = str(getattr(chosen, "effect", "") or "")
        if gate.status != "resolved" or effect not in ("replan_revert", "stop"):
            continue
        req = rp.get("request") or {}
        base = _proposal_base(rp, task_obj)
        if effect == "stop":
            key, headline = "stopped", MESSAGES["plan_change.stopped"]
        elif req.get("kind") == "workflow_fix":
            key, headline = "kept", MESSAGES["plan_change.kept_fix"].format(
                to_rev=int(rp.get("workflow_rev") or 0),
                rev=int(rp.get("workflow_from_rev") or 0))
        else:
            key, headline = "kept", MESSAGES["plan_change.kept"]
        out.append({
            "rev": None, "at": str(gate.resolved_at or i.ts or ""),
            "state": state_view("plan_change", key),
            "headline": headline, "why": "", "who_word": "", "text": "",
            "detail": quote(_change_why(req, i.text), cap=500),
            "kept_follow_ups": [], "replaced_step_ids": [], "added_step_ids": [],
            "question_id": None,
            "plans": MESSAGES["plan_change.plans_kept"].format(rev=base + 1),
            "operator": {"kind": key, "signals": [i.id], "gate_id": gid},
        })
    return out


def _failed_follow_ups(task_obj: Any) -> list[dict]:
    """B8 (P12) — owner follow-ups the planner could not plan: put to the
    owner (linked to the question), dropped by the owner, or (WP A4) closed
    because the planner failed again after the owner's "try again"."""
    if task_obj is None:
        return []
    out = []
    for i in _g(task_obj, "interventions") or []:
        ch = getattr(i, "change", None) or {}
        if i.kind != "continuation" or ch.get("status") not in ("needs_owner", "dropped",
                                                                "failed"):
            continue
        error = quote(ch.get("plan_error") or "", cap=200) or "The planner failed"
        asked = ch.get("status") == "needs_owner"
        # WP A4 — "failed": not planned even after the owner's "try again"
        # (plan_queue._close_unplannable); nothing of it ran, nothing is asked.
        dropped = ch.get("status") == "dropped"
        out.append({
            "rev": None, "at": str(ch.get("last_attempt_at") or i.ts or ""),
            "state": state_view("plan_change", "failed"),
            "headline": MESSAGES["follow_up.failed"],
            "why": MESSAGES["follow_up.dropped_why" if dropped else "follow_up.failed_why"].format(
                error=error),
            "who_word": "", "text": "", "detail": quote(i.text, cap=300),
            "kept_follow_ups": [], "replaced_step_ids": [], "added_step_ids": [],
            "question_id": _question_id(task_obj, str(ch.get("gate_id") or "")) if asked else None,
            "operator": {"kind": "follow_up_failed", "changes": [i.id],
                         "attempts": int(ch.get("plan_attempts") or 0),
                         "gate_id": str(ch.get("gate_id") or "")},
        })
    return out


def _question_id(task_obj: Any, gate_id: str) -> str:
    """The id of the owner's question a record's ``gate_id`` names — the one
    the question list carries (gate_identity.gate_key of the gate the id
    names now)."""
    from okuro.orchestrator.gate_identity import gate_key, phase_of

    p = phase_of(task_obj, gate_id) if gate_id else None
    return gate_key(task_obj, p) if p is not None else str(gate_id or "")


def _open_gate(task_obj: Any, gate_id: str) -> bool:
    """The gate ``gate_id`` names is still open (pending)."""
    from okuro.orchestrator.gate_identity import gate_of

    g = gate_of(task_obj, gate_id) if gate_id else None
    return g is not None and str(getattr(g, "status", "") or "") == "pending"


def _council_for_gate(task_obj: Any, gate_id: str) -> Optional[Any]:
    """The discussion node whose planning question ``gate_id`` is (B10, O1)."""
    graph = _g(task_obj, "graph")
    for n in (_g(graph, "nodes") or []) if graph is not None else []:
        if str(_g(n, "plan_gate") or "") == str(gate_id or "") and gate_id:
            return n
    return None


def _failed_councils(task_obj: Any) -> list[dict]:
    """B10 (O1) — a council the planner could not plan, put to the owner
    (its question still open)."""
    if task_obj is None:
        return []
    graph = _g(task_obj, "graph")
    out = []
    for n in (_g(graph, "nodes") or []) if graph is not None else []:
        gid = str(_g(n, "plan_gate") or "")
        if not gid or not _open_gate(task_obj, gid):
            continue
        error = quote(_g(n, "plan_error") or "", cap=200) or "The planner failed"
        out.append({
            "rev": None, "at": "",
            "state": state_view("plan_change", "failed"),
            "headline": MESSAGES["council.failed"],
            "why": MESSAGES["council.failed_why"].format(error=error),
            "who_word": "", "text": "", "detail": "",
            "kept_follow_ups": [], "replaced_step_ids": [], "added_step_ids": [],
            "question_id": _question_id(task_obj, gid),
            "operator": {"kind": "council_failed", "discussion": str(_g(n, "id") or ""),
                         "attempts": int(_g(n, "plan_attempts") or 0), "gate_id": gid},
        })
    return out


def _proposed_changes(task_obj: Any) -> list[dict]:
    """B5 (P07) — plan changes put to the owner, not answered yet."""
    if task_obj is None:
        return []
    drawn = bool(str(_g(task_obj, "workflow_id") or "").strip())
    out = []
    for i in _g(task_obj, "interventions") or []:
        rp = getattr(i, "replan", None) or {}
        gid = str(rp.get("gate_id") or "")
        if i.kind != "replan" or rp.get("status") != "needs_owner" \
                or not _open_gate(task_obj, gid):
            continue
        if (rp.get("request") or {}).get("kind") == "workflow_fix":
            headline = MESSAGES["plan_change.proposed_fix"].format(
                to_rev=int(rp.get("workflow_rev") or 0))
            why = MESSAGES["plan_change.proposed_fix_why"].format(
                rev=int(rp.get("workflow_from_rev") or 0))
        else:
            headline = MESSAGES["plan_change.proposed"]
            why = (MESSAGES["plan_change.proposed_drawn_why"] if drawn
                   else MESSAGES["plan_change.proposed_why"])
        out.append({
            "rev": None, "at": str(i.ts or ""),
            "state": state_view("plan_change", "proposed"),
            "headline": headline, "why": why, "who_word": "",
            "text": "", "detail": quote(_change_why(rp.get("request") or {}, i.text), cap=500),
            "kept_follow_ups": [], "replaced_step_ids": [], "added_step_ids": [],
            "question_id": _question_id(task_obj, gid),
            "plans": MESSAGES["plan_change.plans"].format(
                rev=_proposal_base(rp, task_obj) + 1, to_rev=_proposal_base(rp, task_obj) + 2),
            "_cols": (_would_replace(task_obj, rp.get("would_supersede")), [], "",
                      _proposal_base(rp, task_obj) + 1, rp.get("proposal") or None),
            "operator": {"kind": "proposed", "signals": [i.id], "gate_id": gid},
        })
    return out


def workflow_view(task_obj: Any) -> Optional[dict]:
    """B5 (P06) — the drawn workflow this run comes from and the version it is
    pinned to, for the header; None for a task the LLM planned."""
    wf_id = str(_g(task_obj, "workflow_id") or "").strip()
    if not wf_id:
        return None
    name = str(_g(task_obj, "workflow_name") or "").strip() or wf_id
    rev = int(_g(task_obj, "workflow_rev") or 0)
    if str(_g(task_obj, "workflow_pin_basis") or "") == "unknown":
        rev = 0          # pinned late without proof — never claim a version
    _note_quoted(name)
    text = (MESSAGES["workflow.pinned"].format(name=name, rev=rev) if rev
            else MESSAGES["workflow.unpinned"].format(name=name))
    return {"id": wf_id, "name": quote(name, cap=80), "rev": rev or None, "text": text,
            "why": MESSAGES["workflow.why"]}


def _first_gap(task_obj: Any, partial_parts: frozenset = frozenset()) -> str:
    from okuro.orchestrator.state import completion_caveats

    try:
        cav = completion_caveats(task_obj)
    except Exception:  # noqa: BLE001
        return MESSAGES["why.partly.generic"]
    by_id = {st.id: (p.id, st) for p in task_obj.phases for st in p.subtasks}
    if cav.get("failed_ids"):
        pid, st = by_id[cav["failed_ids"][0]]
        return MESSAGES["why.partly.failed"].format(
            step=step_label(pid), reason=_plain_error(st.error) or "no reason recorded")
    if cav.get("unreviewed_ids"):
        first = cav["unreviewed_ids"][0]
        if str(first) in partial_parts:
            return MESSAGES["why.partly.partial"].format(step=step_label(by_id[first][0]))
        return MESSAGES["why.partly.unreviewed"].format(step=step_label(by_id[cav["unreviewed_ids"][0]][0]))
    if cav.get("open_finding_ids"):
        return MESSAGES["why.partly.findings"].format(step=step_label(by_id[cav["open_finding_ids"][0]][0]))
    if cav.get("blocked_upstream_ids"):
        return MESSAGES["why.partly.stranded"]
    return MESSAGES["why.partly.generic"]


def _crash_why(task_obj: Any, task_dir: Optional[Path]) -> Optional[str]:
    """B8 (I02) — a run that broke off: when, and which restart this is (the
    daemon's count at this progress point), or that okuro stopped trying."""
    from okuro.orchestrator import lifecycle

    halt = str(_g(task_obj, "halt_reason") or "")
    if halt not in (lifecycle.CRASH, lifecycle.RESTARTS_EXHAUSTED):
        return None
    at = str(_g(task_obj, "halted_at") or "")[11:16]
    budget = lifecycle.RESTART_BUDGET
    if halt == lifecycle.RESTARTS_EXHAUSTED:
        key = "why.restarts_exhausted" if at else "why.restarts_exhausted_plain"
        return MESSAGES[key].format(time=at, budget=budget)
    done = lifecycle.crash_restarts(task_dir, "halted") if task_dir is not None else None
    n = min((done or 0) + 1, budget)
    return MESSAGES["why.crash" if at else "why.crash_plain"].format(time=at, n=n, budget=budget)


def restore_warning(checkpoint: dict) -> dict:
    """B8 (X04) — the question before going back to a checkpoint, and what a
    restore does NOT undo (brain documents, jobs that ran, live Recipes)."""
    ts = str(checkpoint.get("timestamp") or "")
    label = (MESSAGES["restore.checkpoint"].format(date=ts[:10], time=ts[11:16]) if ts[11:16]
             else "this checkpoint")
    return {"title": MESSAGES["restore.title"].format(checkpoint=label),
            "text": MESSAGES["restore.not_undone"]}


def stop_effect(jobs: Iterable[dict], *, noop: bool = False) -> dict:
    """B8 (RQ31) — a stop states its full effect, including the machine work
    it stopped: ``{title, text}`` in owner words for the stop answer."""
    jobs = list(jobs or [])
    if jobs:
        kinds = {job_kind_word(str(j.get("kind") or "")) for j in jobs}
        kind = kinds.pop() if len(kinds) == 1 else "jobs"
        title = (MESSAGES["stop.noop_title"] if noop
                 else MESSAGES["stop.title_machine"].format(kind=kind))
        return {"title": title, "text": MESSAGES["stop.text_machine"]}
    if noop:
        return {"title": MESSAGES["stop.noop_title"], "text": MESSAGES["stop.noop_text"]}
    return {"title": MESSAGES["stop.title"], "text": MESSAGES["stop.text"]}


def _stopped_machine_work(task_obj: Any) -> bool:
    """A job step of this run was stopped with it (``job_step.stop_jobs``)."""
    for p in _g(task_obj, "phases") or []:
        for st in p.subtasks or []:
            run = _g(st, "job_run") or {}
            if run.get("state") == "cancelled" and str(run.get("reason") or "").startswith(
                    "stopped with the task"):
                return True
    return False


def restart_in_progress(task_dir: Optional[Path]) -> bool:
    """B8 (I03) — a restarting engine handed the run to its launcher (a live
    ``restart`` lease, ``engine._hand_lease_to_launcher``)."""
    from okuro.system.pid import pid_exists

    if task_dir is None:
        return False
    try:
        lease = json.loads((Path(task_dir) / ".engine.lease").read_text() or "{}")
        if not lease.get("restart") or float(lease.get("expires_at") or 0) < time.time():
            return False
        return pid_exists(lease["pid"])   # never signal 0: it kills on Windows
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _why_and_focus(task_key, task_obj, steps, focus_step, focus_part, open_q, adrs,
                   k_done, k_skipped, phases_by_id, *, task_dir: Optional[Path] = None,
                   restarting: bool = False,
                   partial_parts: frozenset = frozenset()) -> tuple[str, str]:
    from okuro.orchestrator.state import PLAN_GATE_ID

    step = (focus_step or {}).get("label") or "the next step"
    halt = str(_g(task_obj, "halt_reason") or "")
    if task_key == "stopped":
        stop = stop_record(adrs)
        if stop and stop.get("gate_id") == PLAN_GATE_ID:
            why = MESSAGES["why.stopped_plan"]
        elif stop:
            why = MESSAGES["why.stopped_answer"].format(step=step_label(stop.get("phase_id")))
        else:
            why = MESSAGES["why.cancelled_machine" if _stopped_machine_work(task_obj)
                           else "why.cancelled"]
    elif task_key == "done":
        why = (MESSAGES["why.done_skipped"].format(n=k_done, s=k_skipped) if k_skipped
               else MESSAGES["why.done"].format(n=k_done))
    elif task_key == "partly_done":
        why = _first_gap(task_obj, partial_parts)
    elif task_key == "failed":
        errs = [st.error for p in task_obj.phases for st in p.subtasks if st.status == "failed" and st.error]
        reason = _plain_error(halt or (errs[0] if errs else ""))
        why = MESSAGES["why.failed"].format(reason=reason) if reason else MESSAGES["why.failed_generic"]
    elif task_key == "interrupted":
        crash = None if restarting else _crash_why(task_obj, task_dir)
        if restarting:
            why = MESSAGES["why.restart_in_progress"]
        elif crash is not None:
            why = crash
        elif halt:
            why = MESSAGES["why.interrupted"].format(reason=_plain_error(halt))
        else:
            why = MESSAGES["why.interrupted_generic"]
    elif task_key == "needs_you":
        why = (open_q or {}).get("why_now") or MESSAGES["awaiting.why"]
    elif task_key in ("machine", "machine_queued"):
        kind = ((focus_part or {}).get("worker") or {}).get("text", "okuro · job").split(" · ", 1)[-1]
        why = MESSAGES["why.machine" if task_key == "machine" else "why.machine_queued"].format(
            kind=kind, step=step)
    elif task_key == "working":
        worker = ((focus_part or {}).get("worker") or {}).get("role", {}).get("name")
        why = (MESSAGES["why.working"].format(worker=worker, step=step) if worker
               else MESSAGES["why.working_plain"].format(step=step))
    elif task_key == "retrying":
        why = MESSAGES["why.retrying"].format(step=step, time="the next try")
    elif task_key == "planning":
        why = MESSAGES["why.planning"]
    else:
        why = MESSAGES["why.not_started"]

    if task_key == "needs_you" and open_q:
        sentence = MESSAGES["focus.needs_you"].format(subject=open_q["subject"])
    elif (task_key == "working" and focus_part
          and focus_part["worker"]["kind"] != "machine"):
        sentence = MESSAGES["focus.working"].format(worker=focus_part["worker"]["text"], step=step)
    elif task_key in ("machine", "machine_queued", "working") and focus_part:
        kind = focus_part["worker"]["text"]
        pr = focus_part.get("progress")
        sentence = (MESSAGES["focus.machine_progress"].format(kind=kind, step=step, progress=pr["text"])
                    if pr else MESSAGES["focus.machine"].format(kind=kind, step=step))
    else:
        sentence = MESSAGES["focus.closed"].format(word=STATE_TABLE[("task", task_key)][1], why=why)
    return why, sentence


def _needs(task_key: str, open_q: Optional[dict], task_obj: Any, why: str, *,
           restarting: bool = False, owner_open: Optional[dict] = None) -> dict:
    from okuro.orchestrator.state import CRASH_HALT_REASON

    if task_key == "needs_you":
        subj = (open_q or {}).get("subject") or "a question is open"
        return {"kind": "answer", "text": MESSAGES["needs.answer"].format(subject=subj),
                "question_id": (open_q or {}).get("id")}
    if owner_open is not None:
        # Owner decision A — a question an AI put to you is what okuro needs,
        # running or ended (it stays open after the run).
        return {"kind": "answer",
                "text": MESSAGES["needs.answer"].format(subject=owner_open["subject"]),
                "question_id": owner_open["id"]}
    if task_key == "partly_done":
        return {"kind": "decide", "text": MESSAGES["needs.decide"], "question_id": None}
    if task_key == "interrupted":
        if restarting:
            return {"kind": "nothing", "text": MESSAGES["needs.resumes"], "question_id": None}
        if str(_g(task_obj, "halt_reason") or "") == CRASH_HALT_REASON:
            return {"kind": "nothing", "text": MESSAGES["needs.restarts"], "question_id": None}
        return {"kind": "continue", "text": MESSAGES["needs.continue"], "question_id": None}
    if task_key == "failed":
        return {"kind": "read", "text": MESSAGES["needs.read"], "question_id": None}
    return {"kind": "nothing", "text": MESSAGES["needs.nothing"], "question_id": None}


#: Said beside a parked run's stored payload wherever it is read.
PAYLOAD_NOTE = ("awaiting.payload was stored when the run parked and is not updated; "
                "`question` is what the owner's task page asks now — read that one.")


def waiting_question(proj: dict) -> Optional[dict]:
    """The question a parked run waits on, exactly as the owner's page shows
    it: the one the feed's ``needs`` names, else the first open question
    that holds the work. For every reader of the STORED awaiting payload
    (the /awaiting route, orchestrator_inspect view=awaiting): that payload
    is frozen when the run parks, while the page words its question at read
    time — a per-Recipe make-live question is an overlay (MEASURED
    task-20261016-092045: payload [live, stop] with live recommended, page
    live / improve it / drop)."""
    qs = [q for q in (proj or {}).get("questions") or [] if isinstance(q, dict)]
    qid = ((proj or {}).get("needs") or {}).get("question_id")
    hit = next((q for q in qs if qid and q.get("id") == qid), None)
    return hit or next((q for q in qs if q.get("status") == "open" and q.get("stalls_work")),
                       None)


def unreadable_projection(task_id: str, reason: str) -> dict:
    """C05 — a listed task whose state cannot be read says why (RQ21)."""
    return {
        "version": 1,
        "state": {"key": "unreadable", "id": "ST-unreadable", "word": "Cannot be opened",
                  "tone": "error", "motion": "none"},
        "why": "This task cannot be opened: its saved state is damaged.",
        "needs": {"kind": "nothing", "text": MESSAGES["needs.nothing"], "question_id": None},
        "operator": {"task_id": task_id, "error": str(reason)[:2000]},
    }


def summary_state(task_data: dict, plan_phases: list) -> dict:
    """The list row's state — the SAME derivation as the page (RQ20): key,
    word, tone, and since when it needs you (RQ1)."""
    from okuro.orchestrator.state import waiting_on

    aw = task_data.get("awaiting") if isinstance(task_data.get("awaiting"), dict) else None
    parts = [st for ph in plan_phases or [] for st in (ph.get("subtasks") or [])]
    key = task_state_key(
        status=str(task_data.get("status") or ""),
        halt_reason=str(task_data.get("halt_reason") or ""),
        awaiting_kind=str((aw or {}).get("kind") or ""),
        awaiting_on=waiting_on(aw) if aw and aw.get("kind") else "",
        adrs=task_data.get("adrs") or [],
        job_states=[str((st.get("job_run") or {}).get("state") or "") for st in parts
                    if st.get("status") == "waiting_job"],
        any_running=any(st.get("status") in ("running", "waiting_job") for st in parts),
    )
    v = state_view("task", key)
    return {"state_key": key, "state_word": v["word"], "state_tone": v["tone"],
            "needs_you_since": str((aw or {}).get("since") or "") if key == "needs_you" else ""}
