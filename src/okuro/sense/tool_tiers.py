# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Tier matrix for okuro MCP tools — defaults + YAML override loader.
# index:
#   imports
#   TIER vocabulary
#   DEFAULT POLICY map
#   DEFAULT_TIER_RULES
#   _SHELL_SAFE_BASH_ALLOWLIST
#   def classify_tool
#   def default_policy_for_tier
#   def load_tier_overrides
#   def merge_tier_rules
#   def resolve_tool_policy
# AGENT_HEADER_END -->
"""Tier matrix for okuro MCP tools.

Contract: every gated tool call resolves to exactly one tier and one
default policy. The tier matrix lives in two layers:

  A. **Built-in defaults** declared in :data:`DEFAULT_TIER_RULES`. These are
     pattern-based — a tool is matched by exact-name or prefix so we don't
     have to enumerate the 64-tool registry exhaustively.
  B. **User overrides** at ``~/.okuro/inline/tool_tiers.yaml``. The file is
     optional; when present it merges on top of the defaults.

Tiers (canonical for wave 3a — sourced from
``docs/research/cli-streaming-contract.md`` §4.1):

  read           — auto-approved; cortex_*, get_*, list_*, search_*,
                   sysinfo_*, read_memory, todo_get, …
  write          — ask-once-per-session; write_memory, todo_update,
                   todo_done, todo_add, log_progress, capture_thought,
                   set_reminder.
  shell-safe     — auto-approved; reserved for the subset of Bash that
                   only invokes the explicit allowlist.
  shell-write    — ask-every-call; the catch-all for any other Bash use.
  secrets        — deny by default; keyring_get is the only built-in
                   member.
  destructive    — deny by default; keyring_delete, artifact_delete,
                   delivery_delete, anything matching the destructive
                   pattern list.

Default policy per tier (matches the contract):

  auto           — execute immediately, audit as 'auto'.
  ask-once       — first call this session prompts; cached approvals let
                   subsequent calls auto-approve.
  ask-every      — every call prompts.
  deny           — refuse; the dispatcher returns an 'approval_denied'
                   error and never executes the handler.

This module is intentionally a pure data + lookup layer. The async
approval-wait machinery lives in :mod:`okuro.sense.approval_gate` —
keeping the two split means tests for the matrix can run without an
event loop.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Optional
from okuro.db.engine import okuro_home

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

Tier = Literal["read", "write", "shell-safe", "shell-write", "secrets", "destructive"]
Policy = Literal["auto", "ask-once", "ask-every", "deny"]

TIERS: tuple[Tier, ...] = (
    "read",
    "write",
    "shell-safe",
    "shell-write",
    "secrets",
    "destructive",
)

DEFAULT_POLICY: dict[Tier, Policy] = {
    "read": "auto",
    "write": "ask-once",
    "shell-safe": "auto",
    "shell-write": "ask-every",
    "secrets": "deny",
    "destructive": "deny",
}


# ---------------------------------------------------------------------------
# Built-in classification rules
# ---------------------------------------------------------------------------
#
# Each entry maps a tool name OR a name-prefix (ending in '*') to a tier.
# Exact-name wins over prefix; the longest matching prefix wins for prefixes.
# Tools that don't match any rule fall back to :data:`UNMATCHED_TIER`.

#: Tier for a tool no rule names. ``write`` (ask-once) — FAIL CLOSED. It was
#: ``read`` (auto) until 2026-10-13, which auto-approved every write verb
#: nobody had classified yet. An unknown verb might change something.
UNMATCHED_TIER: Tier = "write"

DEFAULT_TIER_RULES: dict[str, Tier] = {
    # ----- read tier — codebase + memory + sysinfo, all auto -----
    "cortex_*": "read",
    "read_memory": "read",
    "read_role_handover": "read",
    "list_role_handovers": "read",
    "await_review": "read",  # long-poll wait; no DB write from the await side
    # Reads one job row; its own audit row is the park record. A write tier
    # would put an approval wait in front of the one call a headless agent
    # makes instead of ending its turn (orchestrator/job_park.py).
    "subtask_wait_for_job": "read",
    "sysinfo_*": "read",
    "todo_get": "read",
    "todo_list": "read",
    "get_progress": "read",
    "get_project": "read",
    "get_profile": "read",
    "get_principles": "read",
    "list_projects": "read",
    "list_reminders": "read",
    "search_thoughts": "read",
    "session_history": "read",
    "session_score": "read",
    "session_list": "read",
    "session_trace": "read",
    "session_report": "read",  # auditing your own session is read-shaped
    "session_closeout": "write",  # writes memories + progress, then ends the session
    "closeout_confirm": "write",  # confirms / corrects a provisional closeout (lesson 676)
    "daily_digest": "read",
    "tool_performance": "read",
    "compliance_scorecard": "read",
    "bridge_providers": "read",
    "bridge_status": "read",
    "bridge_quota": "read",  # refresh=True only re-reads the providers' own counters
    "bridge_stream_event": "read",  # polling reads, never executes a tool
    "canon_list_*": "read",
    "canon_get_*": "read",
    "canon_validate": "read",
    "roles_list": "read",
    "roles_get": "read",
    "roles_match": "read",
    "roles_domains": "read",
    "roles_knowledge": "read",
    "artifact_get": "read",
    "artifact_list": "read",
    "artifact_search": "read",
    "delivery_get": "read",
    "delivery_list": "read",
    "person_get": "read",
    "person_list": "read",
    "person_match": "read",
    "person_lens": "read",
    # Semantic search over audiences — same shape as person_match. An
    # explicit rule is what the audit reads (the fallback is write since
    # 2026-10-13, so a read tool without one would ask).
    "target_group_match": "read",
    "principle_set_get": "read",
    "principle_set_list": "read",
    "stack_*": "read",  # all current stack_* are read-shaped query tools
    "trace_*": "read",
    "keyring_list": "read",  # returns key names only (no values per docstring)
    "mcp_health": "read",
    "bootstrap": "read",
    "brain_advise": "read",
    "list_tool_invocations": "read",
    "memory_audit": "read",
    "memory_stale": "read",
    "memory_utility": "read",
    "kg_query": "read",
    "kg_resolve": "read",
    "kg_stats": "read",
    "kg_timeline": "read",
    "tunnel_find": "read",
    "tunnel_concepts": "read",
    "tunnel_link": "read",
    "tunnel_bridge": "read",
    "turn_search": "read",
    "behavioral_rules": "read",
    "role_diary_read": "read",
    "role_diary_search": "read",
    "role_diary_stats": "read",
    "preview_status": "read",
    "preview_logs": "read",
    # Enumeration over one project slug — never writes.
    "project_inventory": "read",
    # Assembles from existing tables; never writes.
    "project_status": "read",
    # Outbound reads of the public web. Neither writes okuro state; web_fetch
    # refuses loopback/private/metadata targets itself (okuro.websearch.fetch),
    # which is what makes an auto-approved fetch acceptable. SearXNG is never
    # installed by either — an installed-but-stopped instance may be started.
    "web_search": "read",
    "web_fetch": "read",
    # ----- write tier — ask-once-per-session, audited -----
    # Tools proxied from an MCP server that is NOT okuro's
    # (`okuro.mcp.external_servers`, name shape `ext__<server>__<tool>`).
    # okuro cannot know what somebody else's verb does, and the safe reading
    # of an unknown verb is "it might change something" — so the whole prefix
    # asks. A server may declare its own tier in config, and an exact-name
    # entry in tool_tiers.yaml still wins over both.
    "ext__*": "write",
    # project_envelope defaults to dry_run=True, but the tier describes what a
    # tool CAN do, not what its defaults do — it rewrites the project column on
    # arbitrary rows once dry_run=False. Classified by capability. Not
    # destructive: it never deletes, never touches content, and every apply
    # writes an undo file consumed by project_envelope_undo.
    "project_envelope": "write",
    "project_envelope_undo": "write",
    # Writes the declared phase plan. `replace=True` deletes phases omitted
    # from the list, but only within one project's own plan and only rows this
    # tool created — no content, no cross-project reach. Write, not destructive.
    "project_phases_set": "write",
    # Runs an ability (a GPU load, or a cloud picture) and files the result in
    # Made — it creates things, so it asks once per conversation. The media
    # siblings (illustrate, narrate) fall through to read by omission today.
    "make": "write",
    # Recipe store writes (okuro-produce R1): a new draft version, a test-run
    # row, and the live switch — which the store itself refuses without a
    # resolved orchestrator gate. Writes, not destructive (nothing deleted).
    "recipes_write": "write",
    "recipes_add_test_run": "write",
    "recipes_set_live": "write",
    # New-Module path (okuro-produce R7): a DRAFT Module row and its live
    # switch — the store refuses both without a resolved gate (MCP never
    # speaks for the owner). Writes, not destructive.
    "modules_create": "write",
    "modules_set_live": "write",
    # Recipe levers W1: a harvest may write a new draft version; the lever
    # vocabulary draft and its confirmation (store refuses confirm without a
    # resolved gate). Writes, not destructive. modules_lever_vocab = read.
    "recipes_harvest": "write",
    "recipes_dry_check": "read",          # WP A6a: advice from a stored snapshot
    # WP A6b: a translator dry run spends one language-model call and seeds a
    # memo row — the class of bridge_invoke / bridge_decide (lead decision S2)
    "recipes_translate": "write",
    "modules_lever_vocab_write": "write",
    "modules_lever_vocab_confirm": "write",
    "modules_lever_vocab": "read",
    # Runtimes as data (Onboarding v2 P2): a proposal runs nothing; register
    # is refused by the store without the owner's register-runtime answer.
    "runtimes_propose": "write",
    "runtimes_register": "write",
    "write_memory": "write",
    "log_progress": "write",
    "capture_thought": "write",
    "update_thought": "write",
    "set_reminder": "write",
    "snooze_reminder": "write",
    "dismiss_reminder": "write",
    "acknowledge_reminder": "write",
    "accept_suggestion": "write",
    "reject_suggestion": "write",
    "todo_add": "write",
    "todo_update": "write",
    "todo_done": "write",
    "update_profile": "write",
    "artifact_write": "write",
    "artifact_supersede": "write",
    "write_role_handover": "write",
    "session_checkpoint": "write",
    "delivery_send": "write",
    "person_add": "write",
    "person_update": "write",
    "person_update_sliders": "write",
    "person_translate": "write",
    "principle_set_upsert": "write",
    "role_diary_write": "write",
    "roles_learn": "write",
    # Before 2026-10-13 an unlisted tool fell through to `read` (auto), so a
    # verb that inserts a role row would have been classified as a read purely
    # by omission. It creates a draft, never overwrites, and refuses an id
    # that exists, so it is a write and not destructive.
    "roles_create": "write",
    # Promotion is what makes a role reachable by matching, so it changes what
    # every later dispatch can resolve to. Gated on the structure audit, never
    # destructive — it cannot remove or overwrite a role.
    "roles_promote": "write",
    # Role shelves: add/remove change what roles_get cites to every later
    # adopter (an association, never a file — remove keeps the file, so not
    # destructive); learn spends one LLM call and writes KG triples.
    "roles_shelf_add": "write",
    "roles_shelf_remove": "write",
    "roles_shelf_learn": "write",
    "roles_shelf_list": "read",
    "roles_shelf_search": "read",
    # ----- the structural update pipeline -----
    #
    # S5 (2026-09-30) deleted the nine roles_actions_*/roles_update_* verbs
    # with the engine behind them, so their tiers went too. The pipeline
    # itself survives as plain functions in `roles/structural_update.py`,
    # entered with a plan artifact id and driven by a flow rather than by an
    # agent calling a verb.
    #
    # THESE TWO ENTRIES STAY, AND THEY ARE THE ONLY REASON THIS COMMENT IS
    # HERE. An unlisted tool now falls through to `write` (ask-once), which
    # is still too weak for restore. So the day somebody exposes the pipeline as MCP verbs
    # again, the two that touch role bodies must already be classified or
    # they arrive auto-approved by omission:
    #
    #   implement — a WRITE and not destructive. It cannot delete a role and
    #     the approval sits in front of it as a decision gate; what it
    #     changes is bodies it was authorised to change. Denying it by
    #     default would put a prompt in front of carrying out a decision
    #     that has already been made.
    #   restore — DESTRUCTIVE. It overwrites CURRENT role bodies with older
    #     ones and no approval stands behind it: the approval was for the
    #     change it undoes.
    "roles_update_implement": "write",
    "roles_update_restore": "destructive",
    "run_maintenance": "write",
    "keyring_set": "write",  # storing a new secret is a normal write
    "bridge_stream_start": "write",  # spawning a CLI is a state change
    "bridge_stream_input": "write",
    "bridge_stream_cancel": "write",
    "bridge_stream_approve": "write",
    "bridge_invoke": "write",
    # Runs an agent loop on a local model: GPU time, a session row, and the
    # tools its caller allowlisted. Classified like bridge_invoke.
    "local_agent_run": "write",
    # Runs the native CODING agent on a local model: GPU time plus file + shell
    # tools confined to a throwaway workdir (bash runs as the user). Classified
    # like bridge_invoke / local_agent_run.
    "coding_agent_run": "write",
    # Starts (or reuses) a local decision engine under a GPU lease, or calls
    # an LLM as fallback: GPU time and provider spend, like bridge_invoke.
    "bridge_decide": "write",
    "preview_start": "write",
    "preview_stop": "write",
    "kg_add": "write",
    "kg_assert": "write",
    "orchestrator_create": "write",
    "orchestrator_continue": "write",
    "orchestrator_approve": "write",
    "orchestrator_status": "read",  # status-only read
    # =====================================================================
    # FAIL-CLOSED SWEEP (2026-10-13, chat side panel P0).
    #
    # The unmatched fallback used to be ``read`` = auto, so 169 registered
    # tools — the flow_designer_*, file_*, note_*, library_*, corpus_*,
    # slides_*, repo_* families among them — ran without approval purely by
    # omission. The fallback is now ``write`` (ask-once) and every tool the
    # registry serves carries an explicit rule here;
    # tests/sense/test_tool_tiers_coverage.py walks the live catalogue and
    # fails on any tool that reaches the fallback. Classified by CAPABILITY,
    # not by default arguments (same rule as project_envelope above).
    # =====================================================================
    # ----- read: lookups, listings, plans, local computation -----
    "affiliation_list": "read",
    "channel_list": "read",
    "channel_resolve": "read",  # read-only JSON resolution, no model call
    "relation_list": "read",
    "artifact_stats": "read",
    "assets_icon_get": "read",
    "assets_icon_search": "read",
    "assets_icon_sets": "read",
    "assets_icon_stats": "read",
    "assets_icon_tags": "read",
    "assets_list": "read",
    "made_folders": "read",  # the user's Made folders + Tries; never writes
    "best_engine": "read",
    "bootstrap_project": "read",  # same shape as bootstrap
    "codegraph_audit": "read",
    "codegraph_insights": "read",
    "comfy_workflow_status": "read",
    "company_get": "read",
    "company_list": "read",
    "connection_list": "read",
    "corpus_list": "read",
    "cross_repo_connections": "read",
    "cross_repo_insights": "read",
    "cross_repo_search": "read",
    "engagement_list": "read",
    "file_claims_list": "read",
    "file_diff": "read",
    "file_list": "read",
    "file_read": "read",
    "file_search": "read",
    "file_versions": "read",
    "flow_designer_get": "read",
    "flow_designer_history": "read",
    "flow_designer_list": "read",
    "get_project_charter": "read",
    "handover_targets": "read",
    # job_start dispatches the named tool through the same call_tool_impl,
    # so the INNER tool meets the gate itself (okuro/mcp/jobs.py docstring).
    # Gating the wrapper too would ask twice for one action.
    "job_start": "read",
    "job_status": "read",
    "job_result": "read",
    "library_consensus_runs": "read",
    "library_discover_candidates": "read",
    "library_gaps_latest": "read",
    "library_watch_list": "read",
    "list_task_events": "read",
    "mcp_catalog": "read",
    "memory_census": "read",
    "memory_stats": "read",
    # the installation map: reads the machine, writes only its own immutable
    # infra_images rows (a new reading is a new row) — never a start or lease
    "infra_map": "read",
    "infra_provides": "read",
    "infra_snapshot": "read",
    "model_consumers": "read",
    "model_discoveries": "read",
    "model_fit": "read",
    "model_inventory": "read",
    "model_lineage": "read",
    "model_swap_plan": "read",  # plans a swap, never performs one
    "note_backlinks": "read",
    "note_folders": "read",
    "note_get": "read",
    "note_list": "read",
    "note_search": "read",
    "orchestrator_inspect": "read",
    "person_sources_list": "read",
    "precheck_deliverable": "read",
    "prism_get": "read",
    "prism_library": "read",
    "prism_list": "read",
    "projects_overview": "read",
    "human_queue": "read",
    "hygiene_scan": "read",
    "redline_list": "read",
    "redline_versions": "read",
    "repo_discover": "read",
    "repo_list": "read",
    "resonance_actuality_check": "read",
    "resonance_session_get": "read",
    "resonance_session_list": "read",
    "retro_list": "read",
    "review_list": "read",
    "review_loop_stats": "read",
    "review_surfaces": "read",
    "roles_maintenance": "read",  # returns a research mandate
    "slides_get": "read",
    "slides_list": "read",
    "sparring_list": "read",
    "sparring_state": "read",
    "target_group_get": "read",
    "target_group_list": "read",
    # The chat side panel's pull half: returns the calling session's own
    # last view packet (ids + titles only). Plain DB read.
    "ui_context": "read",
    # Display-only: streams into the open page, persists nothing (the save
    # goes through note_create / flow_designer_save at their own tier).
    "ui_stream": "read",
    # Co-presence: points the blob at a control or item on the open page. Display only.
    "ui_point": "read",
    # Co-presence: the blob walks the open page's parts (opens disclosures only). Display only.
    "ui_walk": "read",
    # okuro's manual of its own app (web/ui_manual.json): pages, controls, how-tos. Pure read.
    "ui_manual": "read",
    # Co-presence: the page guides the user through a how-to, waiting for THEIR clicks. Display only.
    "ui_guide": "read",
    # ----- write: creates, edits, spends an LLM / GPU / network fetch -----
    "affiliation_add": "write",
    "relation_add": "write",
    "affiliation_remove": "write",
    "affiliation_set_primary": "write",
    "assets_tag": "write",
    # Files results into the user's Made folders (makes missing folders on the
    # path). Never deletes or renames; a refile is reversible. Write.
    "made_folder_file": "write",
    "comfy_generate": "write",
    "comfy_install": "write",
    "comfy_install_nodes": "write",
    "company_add": "write",
    "company_set_brand": "write",
    "connection_add": "write",
    "connection_remove": "write",
    "corpus_add": "write",
    "corpus_sync": "write",
    "critique": "write",  # spends a model call, like bridge_invoke
    "cross_repo_build": "write",
    "emit_task_event": "write",
    "engagement_add": "write",
    "engagement_resolve": "write",
    "fetch_record": "write",  # stores the fetched body as evidence
    "file_ingest": "write",
    "file_link_version": "write",
    "file_rebuild": "write",
    "file_rename": "write",
    "flow_designer_restore": "write",
    "flow_designer_save": "write",
    # status reads; mark re-points a link and records the sync point
    "flow_designer_sync": "write",
    "gpu_reclaim": "write",  # stops idle runtimes / engines; dry_run is the default
    "handover_send": "write",
    "illustrate": "write",
    "narrate": "write",
    "library_attach": "write",
    "library_consensus": "write",
    "library_discover": "write",
    "library_enrich": "write",
    "library_fetch": "write",
    "library_gaps": "write",
    "library_intents": "write",  # patch= edits an intent
    "library_watch_add": "write",
    "library_watch_run": "write",
    "memory_recall_eval": "write",  # runs the eval harness; side effects unverified
    "model_pull": "write",
    "note_create": "write",
    "note_update": "write",
    "note_folder_create": "write",
    "note_folder_delete": "write",  # children reparent, nothing is lost
    "note_folder_move": "write",
    "note_folder_rename": "write",
    "person_merge": "write",  # soft: the duplicate is deactivated
    "person_source_add": "write",
    "prism_build_from_artifact": "write",
    "prism_deck_*": "write",  # every step spends a model call and persists
    # prism stage (prism/stage/mcp_tools.py) — every one writes into the run
    # folder; none is read-only. Named one by one so a NEW stage verb still
    # meets the fail-closed fallback instead of inheriting a prefix.
    "prism_stage_open": "write",  # creates the run folder (run.json, source/brief)
    "prism_stage_reader": "write",  # rewrites <reader>/reader.json with topics
    "prism_stage_cleanroom": "write",  # model call; writes the beat sheet
    "prism_stage_build": "write",  # writes <reader>/deck/index.html
    "prism_stage_check": "write",  # headless render; writes deck/check/*
    "prism_stage_factcheck": "write",  # two model calls; appends a round
    "prism_stage_rule": "write",  # appends rulings to the fact-check file
    "prism_stage_page": "write",  # writes the run's index.html
    "prism_stage_import": "write",  # copies decks into a new run folder
    "prism_stage_launch": "write",  # starts an orchestrator task
    "recheck_disk_health": "write",
    "redline_open": "write",
    "redline_resolve": "write",
    "register_project": "write",
    "repo_add": "write",
    "repo_credentials": "write",
    "repo_sync": "write",
    "repo_update": "write",
    "resonance_actuality_refresh": "write",
    "resonance_analyze": "write",
    "resonance_answer": "write",
    "resonance_ingest": "write",
    "resonance_interview": "write",
    "resonance_render": "write",
    "resonance_research": "write",
    "resonance_session_answer": "write",
    "resonance_session_create": "write",
    "resonance_session_next": "write",
    "retro_run": "write",
    "review_add": "write",
    "seed_standard_groups": "write",
    "set_project_charter": "write",
    "slides_apply_ops": "write",
    "slides_edit": "write",
    "slides_generate": "write",
    "slides_retailor": "write",
    "sparring_move": "write",
    "sparring_start": "write",
    "target_group_add": "write",
    "target_group_add_member": "write",
    "target_group_remove_member": "write",
    "update_project": "write",
    # tunnel_link writes a concept tag on a memory row; it sat under read.
    "tunnel_link": "write",
    # The stack_* prefix above says "all read-shaped"; these six are not.
    "stack_assign_profile": "write",
    "stack_brand_assign": "write",
    "stack_brand_upsert": "write",
    "stack_decide_proposal": "write",
    "stack_design_rule_set": "write",
    "stack_propose": "write",
    "stack_set_status": "write",
    # Feature-withheld today (okuro.features) but still registered code —
    # classified so they arrive gated the day their feature switches on.
    "distill_lessons_review": "read",
    "distill_lesson_approve": "write",
    "distill_lesson_reject": "write",
    "source_list": "read",
    "source_status": "read",
    "source_briefing": "write",  # action=configure / send
    "source_add": "write",
    "source_update": "write",
    "source_scan_now": "write",
    "trace_index": "write",  # under the trace_* read prefix, but it indexes
    # ----- destructive: deletes, or leaves this machine -----
    "flow_designer_delete": "destructive",
    "note_delete": "destructive",
    "stack_brand_delete": "destructive",
    # delete_files=true removes the checkout; classified by capability.
    "repo_remove": "destructive",
    "corpus_remove": "destructive",
    # Deletes a file's original, text, vectors and artifact — owner only.
    "file_delete": "destructive",
    # A push hands code to another machine — the charter gates it behind
    # the push audit and the owner's explicit word, never an agent's ask.
    "repo_push": "destructive",
    # ----- claude's OWN file tools in a chat session (owner ruling 1,
    # 2026-10-13: behind okuro's approval, not bypassed). They reach the gate
    # through the CLI's stdio permission prompt (bridge/streaming/
    # native_approval.py), never through /mcp/v1. `Bash` is sub-classified by
    # its command below (shell-safe / shell-write). Named so they are a
    # decision, not the UNMATCHED fallback.
    "Edit": "write",
    "Write": "write",
    "NotebookEdit": "write",
    # ----- secrets tier — deny unless explicitly overridden -----
    "keyring_get": "secrets",
    # ----- destructive tier — deny by default -----
    "keyring_delete": "destructive",
    "artifact_delete": "destructive",
    "delivery_delete": "destructive",
    "principle_set_delete": "destructive",
    "kg_invalidate": "destructive",
}


# Bash-tool sub-classification: when the dispatched tool is a generic
# Bash/shell wrapper, look at the command string to decide between
# 'shell-safe' (read-only inspection) and 'shell-write' (any other use).
# Mirrors the contract's "subset of bash that hits only ls/ps/cat/df/free/
# journalctl/uptime/uname/which/id" description.
_SHELL_SAFE_BASH_ALLOWLIST: frozenset[str] = frozenset(
    {
        "ls",
        "ps",
        "cat",
        "df",
        "free",
        "journalctl",
        "uptime",
        "uname",
        "which",
        "id",
    }
)


# Destructive-pattern regex. Applied to (tool_name + " " + serialised args)
# as a final safety net so a freshly-added tool whose name pattern doesn't
# match anything else can't slip past the gate on a literal "rm -rf" arg.
_DESTRUCTIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\brm\s+-rf\b", re.IGNORECASE),
    re.compile(r"\bDROP\s+TABLE\b", re.IGNORECASE),
    re.compile(r"\bTRUNCATE\b", re.IGNORECASE),
    re.compile(r"\bDELETE\s+FROM\b\s+[^W]", re.IGNORECASE),  # DELETE w/o WHERE
)


# ---------------------------------------------------------------------------
# Built-in classifier
# ---------------------------------------------------------------------------


def _match_rule(tool_name: str, rules: Mapping[str, Tier]) -> Optional[Tier]:
    """Return the tier from ``rules`` that best matches ``tool_name``.

    Match order:
      1. Exact name match.
      2. Longest prefix match (rule ends in '*').
      3. None if nothing matches.
    """
    if tool_name in rules:
        return rules[tool_name]
    best: tuple[int, Optional[Tier]] = (0, None)
    for pattern, tier in rules.items():
        if not pattern.endswith("*"):
            continue
        prefix = pattern[:-1]
        if tool_name.startswith(prefix) and len(prefix) > best[0]:
            best = (len(prefix), tier)
    return best[1]


def _sniff_bash(args: Mapping[str, Any]) -> Tier:
    """Sub-classify a bash tool call by its command string."""
    cmd = ""
    for key in ("command", "cmd", "shell", "script"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            cmd = value.strip()
            break
    if not cmd:
        return "shell-write"
    first_token = cmd.split()[0]
    # Strip absolute paths so /usr/bin/ls still classifies as safe.
    binary = first_token.rsplit("/", 1)[-1]
    if binary in _SHELL_SAFE_BASH_ALLOWLIST:
        return "shell-safe"
    return "shell-write"


def _destructive_args(tool_name: str, args: Mapping[str, Any]) -> bool:
    """Return True iff serialised args trip a destructive regex."""
    try:
        import json

        haystack = tool_name + " " + json.dumps(args, default=str)
    except Exception:
        haystack = tool_name + " " + str(args)
    return any(pat.search(haystack) for pat in _DESTRUCTIVE_PATTERNS)


def classify_tool(
    tool_name: str,
    args: Optional[Mapping[str, Any]] = None,
    *,
    overrides: Optional[Mapping[str, Tier]] = None,
) -> Tier:
    """Classify ``tool_name`` into one of :data:`TIERS`.

    The order of precedence is:

      1. ``overrides`` (from a loaded YAML) — exact-name then longest prefix.
      2. :data:`DEFAULT_TIER_RULES` — same matching shape.
      3. Bash / shell sub-classification (when ``tool_name`` looks like a
         generic shell tool).
      4. Destructive-pattern regex on the serialised args.
      5. Fallback to :data:`UNMATCHED_TIER` (``write`` — ask-once, fail closed).
    """
    args = args or {}
    if overrides:
        tier = _match_rule(tool_name, overrides)
        if tier is not None:
            return tier

    tier = _match_rule(tool_name, DEFAULT_TIER_RULES)

    # Generic bash / shell wrappers carry a "command" argument — refine
    # the tier based on the first token of the command. Only kick in when
    # the rule lookup left us at ``write`` or returned None (so an
    # explicit override beats this heuristic).
    lowered = tool_name.lower()
    if lowered in {"bash", "shell", "run_shell", "exec_command"} or lowered.endswith(
        "_bash"
    ):
        bash_tier = _sniff_bash(args)
        # Bash defaults to shell-write; only relax to shell-safe when the
        # command is in the allowlist.
        return bash_tier

    if _destructive_args(tool_name, args):
        return "destructive"

    return tier or UNMATCHED_TIER


def default_policy_for_tier(tier: Tier) -> Policy:
    """Return the default approval policy for ``tier``."""
    return DEFAULT_POLICY.get(tier, "deny")


# ---------------------------------------------------------------------------
# YAML override loader
# ---------------------------------------------------------------------------


def _override_path() -> Path:
    """Return the canonical override path; honours ``$OKURO_HOME``."""
    home = os.environ.get("OKURO_HOME")
    base = Path(home) if home else okuro_home()
    return base / "inline" / "tool_tiers.yaml"


_VALID_TIERS = frozenset(TIERS)
_VALID_POLICIES = frozenset(("auto", "ask-once", "ask-every", "deny"))


def load_tier_overrides(
    path: Optional[Path] = None,
) -> tuple[dict[str, Tier], dict[Tier, Policy]]:
    """Load + validate the YAML override.

    Schema:

    ```yaml
    rules:
      <tool_name_or_prefix>: <tier>
    policies:
      <tier>: <policy>   # override the default policy for a tier
    ```

    Returns ``({}, {})`` if the file is absent / unreadable / invalid;
    invalid entries are dropped with a warning, valid ones are merged.
    """
    target = path or _override_path()
    if not target.is_file():
        return {}, {}

    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        logger.warning(
            "tool_tiers: pyyaml unavailable — skipping overrides at %s", target
        )
        return {}, {}

    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("tool_tiers: failed to parse %s: %s", target, exc)
        return {}, {}

    if not isinstance(raw, dict):
        logger.warning("tool_tiers: %s root must be a mapping", target)
        return {}, {}

    rules_out: dict[str, Tier] = {}
    rules = raw.get("rules") or {}
    if isinstance(rules, dict):
        for key, value in rules.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if value not in _VALID_TIERS:
                logger.warning(
                    "tool_tiers: rule %r=%r drops (unknown tier)", key, value
                )
                continue
            rules_out[key] = value  # type: ignore[assignment]

    policies_out: dict[Tier, Policy] = {}
    policies = raw.get("policies") or {}
    if isinstance(policies, dict):
        for key, value in policies.items():
            if (
                not isinstance(key, str)
                or not isinstance(value, str)
                or key not in _VALID_TIERS
                or value not in _VALID_POLICIES
            ):
                logger.warning(
                    "tool_tiers: policy %r=%r drops (invalid)", key, value
                )
                continue
            policies_out[key] = value  # type: ignore[assignment, index]

    return rules_out, policies_out


def merge_tier_rules(
    overrides: Mapping[str, Tier],
) -> dict[str, Tier]:
    """Return the effective rules table: defaults overlaid with ``overrides``.

    Overrides win on key collision — this is the documented merge order.
    """
    merged = dict(DEFAULT_TIER_RULES)
    merged.update(overrides)
    return merged


def resolve_tool_policy(
    tool_name: str,
    args: Optional[Mapping[str, Any]] = None,
    *,
    rule_overrides: Optional[Mapping[str, Tier]] = None,
    policy_overrides: Optional[Mapping[Tier, Policy]] = None,
) -> tuple[Tier, Policy]:
    """One-call helper: classify + look up policy in one go.

    Tests use this directly; the approval gate uses it via
    :func:`okuro.sense.approval_gate.classify_for_session`, which also
    folds in session-level ``approval_overrides`` from the
    ``sessions_inline`` row.
    """
    tier = classify_tool(tool_name, args, overrides=rule_overrides)
    if policy_overrides and tier in policy_overrides:
        return tier, policy_overrides[tier]
    return tier, default_policy_for_tier(tier)


# ---------------------------------------------------------------------------
# Session-level overrides — sessions_inline.approval_overrides
# ---------------------------------------------------------------------------
#
# Migration 042 declared the column as "a JSON map of {tool_name:
# approval_mode} that overrides [the default] for specific tools" and nothing
# ever read it. It is the per-SESSION layer the matrix was missing: the YAML
# above is per-install, and a caller that starts a session with no human at
# the gate (``local_agent_run`` — an MCP client asking a local model to work
# unattended) needs "every ask becomes a deny, except these tools" for THAT
# session only. ``is_agentic`` is the wrong tool for it: it skips the gate
# entirely, deny tier included.
#
# Shape (all keys optional):
#
#   {"<tool_name>": "<policy>", "<prefix>*": "<policy>", "@ask": "<policy>"}
#
# Two rules make the column safe to hand to a caller:
#
#   * A session override NEVER lifts ``deny``. Secrets and destructive tiers
#     stay denied whatever the row says — only the install owner's YAML can
#     re-tier them.
#   * ``@ask`` — the policy that replaces any ask-once / ask-every left after
#     the named rules — may only TIGHTEN (ask-once, ask-every, deny). It cannot
#     be ``auto``, so no row can turn a gated session into an ungated one; a
#     tool is lifted to ``auto`` only by naming it.

ASK_FALLBACK_KEY = "@ask"
_ASK_POLICIES = frozenset(("ask-once", "ask-every"))
_ASK_FALLBACK_POLICIES = frozenset(("ask-once", "ask-every", "deny"))


def parse_session_overrides(raw: Any) -> dict[str, Policy]:
    """Validate an ``approval_overrides`` value (JSON text or dict).

    Invalid entries are dropped, never guessed at: an unknown policy string
    must not silently become ``auto``. Returns ``{}`` for anything unusable.
    """
    data: Any = raw
    if isinstance(raw, (str, bytes)):
        try:
            import json

            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            logger.warning("tool_tiers: approval_overrides is not JSON — ignored")
            return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Policy] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if key == ASK_FALLBACK_KEY:
            if value in _ASK_FALLBACK_POLICIES:
                out[key] = value  # type: ignore[assignment]
            else:
                logger.warning(
                    "tool_tiers: approval_overrides %s=%r dropped (may only tighten)",
                    key, value,
                )
            continue
        if key.startswith("@") or value not in _VALID_POLICIES:
            continue
        out[key] = value  # type: ignore[assignment]
    return out


def apply_session_overrides(
    tool_name: str,
    policy: Policy,
    overrides: Optional[Mapping[str, Policy]],
) -> Policy:
    """Fold a session's ``approval_overrides`` into an already-resolved policy.

    Order: ``deny`` is final → a named rule (exact name, then longest
    ``prefix*``) → the ``@ask`` fallback for whatever ask policy remains.
    """
    if not overrides or policy == "deny":
        return policy
    named = {k: v for k, v in overrides.items() if not k.startswith("@")}
    if named:
        rule = _match_rule(tool_name, named)  # type: ignore[arg-type]
        if rule is not None:
            policy = rule  # type: ignore[assignment]
    fallback = overrides.get(ASK_FALLBACK_KEY)
    if policy in _ASK_POLICIES and fallback in _ASK_FALLBACK_POLICIES:
        policy = fallback  # type: ignore[assignment]
    return policy


# ---------------------------------------------------------------------------
# Chat sessions — okuro's own tools allowed by default
# ---------------------------------------------------------------------------
#
# OWNER RULING 2026-10-14 (memory 5c334874, "CHAT APPROVAL + COMMANDS"):
# in a chat okuro's OWN MCP tools run WITHOUT an approval card. It supersedes,
# for chat sessions only, the fail-closed ask the first chat-panel slice gave
# every write-tier tool.
#
# THE EXCEPTION IS THE LEAD'S STATED INTERPRETATION, made explicit here
# because the ruling's words alone ("allowed by default") would also wave
# through the irreversible: a tool that DELETES, leaves this machine, writes a
# credential, or decides an approval / gate on the owner's behalf keeps
# ASKING — every call — instead of being denied outright as the matrix does
# for the destructive tier. Claude's native Bash/Edit/Write/NotebookEdit are
# not okuro tools and are untouched (ruling 03fba544: behind approval).
#
# SCOPE: sessions whose ``session_type`` is a chat (``chat`` = the chat page,
# ``panel`` = the side panel; ``chat_sessions.create_chat_session``). Solve,
# ``bridge_stream_start``, ``local_agent_run`` and orchestrator subagents carry
# another (or no) session type and keep the matrix exactly as it is.

#: ``sessions_inline.session_type`` values that are a chat.
CHAT_SESSION_TYPES: frozenset[str] = frozenset({"chat", "panel"})

#: okuro tools that keep asking in a chat although their tier is not
#: destructive — each named for WHY (the destructive tier and the
#: delete/remove verbs below are the rest of the ask-set).
CHAT_ASK_TOOLS: dict[str, str] = {
    "keyring_set": "writes a credential",
    "repo_credentials": "re-points the credential of every repo sharing it",
    "repo_push": "hands code to another machine",
    "source_briefing": "action=send mails people outside okuro",
    "bridge_stream_approve": "would let the agent approve its OWN pending calls",
    "orchestrator_approve": "decides an orchestrator gate on the owner's behalf",
    "update_profile": "rewrites the owner's profile, which drives every session",
}

#: Secrets-tier tools that, in a chat, answer with metadata instead of the
#: value (see :func:`chat_tool_policy`).
CHAT_METADATA_ONLY_TOOLS: frozenset[str] = frozenset({"keyring_get"})

#: A delete / remove verb anywhere in the name (``note_delete``,
#: ``affiliation_remove``, ``target_group_remove_member``) — irreversible, or
#: close enough that the user should see it before it happens.
_CHAT_ASK_VERB = re.compile(r"(^|_)(delete|remove)(_|$)")


def is_chat_session_type(session_type: Optional[str]) -> bool:
    return (session_type or "") in CHAT_SESSION_TYPES


def chat_asks(tool_name: str, tier: Tier) -> bool:
    """True when an okuro tool keeps its approval card in a chat."""
    return (
        tier == "destructive"
        or tool_name in CHAT_ASK_TOOLS
        or bool(_CHAT_ASK_VERB.search(tool_name))
    )


def chat_tool_policy(tool_name: str, tier: Tier, policy: Policy) -> Policy:
    """The policy for one of okuro's OWN tools inside a chat session.

    * ``keyring_get`` runs (``auto``) because in a chat it returns NO value —
      only ``{name, exists, updated_at}`` (``okuro.mcp._registry`` routes it
      to ``keyring.mcp_tools.handle_metadata``). OWNER RULE 2026-10-14
      (memory 98357b4c): no secret value may end up in a transcript; it
      supersedes the "ask, then return the value" ruling 94e33308.
    * any OTHER secrets-tier tool keeps the matrix's word (denied).
    * the ask-set (:func:`chat_asks`) asks on EVERY call;
    * everything else runs (``auto``).
    Never called for a native tool or an external server's tool.
    """
    if tier == "secrets":
        return "auto" if tool_name in CHAT_METADATA_ONLY_TOOLS else policy
    if chat_asks(tool_name, tier):
        return "ask-every"
    return "auto"


def unattended_overrides(allow_tools: Iterable[str] = ()) -> dict[str, Policy]:
    """``approval_overrides`` for a session no human watches.

    Every tool that would ASK is denied instead of waiting out the 300 s
    approval timeout for a click that cannot come; the ``allow_tools`` the
    caller named explicitly run without asking. Read-tier tools are ``auto``
    already and deny-tier tools stay denied (see :func:`apply_session_overrides`).
    """
    out: dict[str, Policy] = {ASK_FALLBACK_KEY: "deny"}
    for name in allow_tools:
        if isinstance(name, str) and name and not name.endswith("*") \
                and not name.startswith("@"):
            out[name] = "auto"
    return out


__all__ = [
    "ASK_FALLBACK_KEY",
    "CHAT_ASK_TOOLS",
    "CHAT_METADATA_ONLY_TOOLS",
    "CHAT_SESSION_TYPES",
    "chat_asks",
    "chat_tool_policy",
    "is_chat_session_type",
    "UNMATCHED_TIER",
    "DEFAULT_POLICY",
    "DEFAULT_TIER_RULES",
    "Policy",
    "Tier",
    "TIERS",
    "apply_session_overrides",
    "classify_tool",
    "default_policy_for_tier",
    "load_tier_overrides",
    "merge_tier_rules",
    "parse_session_overrides",
    "resolve_tool_policy",
    "unattended_overrides",
]
