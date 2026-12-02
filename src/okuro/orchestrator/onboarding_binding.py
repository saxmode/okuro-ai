# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The onboarding REQUEST BINDING (Onboarding v2 P4) — the one answer to
#   "is this task an onboarding run, and for which request?". A Try starts a
#   normal PLANNED task that carries ``Task.onboarding_request_id``; every
#   reader that used to compare ``workflow_id == "model-onboarding"`` (Start
#   again, the audit, the artifact project, the consumer) asks here instead.
#   Runs of the retired drawn flow keep answering through their
#   ``workflow_params.request_id`` so they stay auditable.
# index: LEGACY_WORKFLOW | PROJECT | RESEARCH_TITLE | RUN_POLICY |
#   request_id_of | is_onboarding | drawn_legacy | WORKFLOW (v3) | WORKFLOW_SERVED |
#   is_try_run
# AGENT_HEADER_END -->
"""The onboarding request binding.

Before P4 an onboarding run was recognised by its drawn workflow's id. D3
(owner 2026-10-13, memory 21aa2c35) retired that flow: onboarding is a normal
planned task, so the id no longer exists for a new run and every check keyed
on it went silent (critic 1e01eef0, wall W3). The binding is a TASK field,
set by the one task creator from the request the Try wrote — it says which
request the run serves, whatever plan the planner writes.

Reads take a ``Task`` or a raw task.yaml dict, so the snapshot reader and the
audit (which reads task.yaml as text) share the same rule.
"""

from __future__ import annotations

from typing import Any

#: The drawn workflow onboarding runs were bound to before P4. READ ONLY: a
#: run started before P4 still names it, and its records stay auditable.
#: Nothing starts it any more and the bundle no longer ships it.
LEGACY_WORKFLOW = "model-onboarding"

#: The project an onboarding run files its artifacts under (the retired
#: flow's ``graph.project``; sense.progress resolve_write_project).
PROJECT = "okuro-produce"

#: The title every onboarding research report starts with. The prompt asks
#: for it (ai_models.onboarding_prompt) and the audit finds research by it
#: (onboarding_audit check a) — one constant, so the two cannot drift.
RESEARCH_TITLE = "Onboarding research"

#: The autonomy every onboarding run gets: MED steps run unasked, HIGH asks,
#: owner invariants always ask (the retired flow's ``run_policy``, F5).
RUN_POLICY: dict[str, str] = {"auto_approve_risk": "medium"}


def _get(task: Any, key: str, default: Any = None) -> Any:
    if isinstance(task, dict):
        return task.get(key, default)
    return getattr(task, key, default)


def drawn_legacy(task: Any) -> bool:
    """A run of the retired drawn onboarding flow."""
    return str(_get(task, "workflow_id", "") or "").strip() == LEGACY_WORKFLOW


def request_id_of(task: Any) -> str:
    """The onboarding request this task serves, or "" for any other task.

    ``onboarding_request_id`` (set at creation, P4) first; a run of the
    retired drawn flow answers through its ``workflow_params.request_id``."""
    if task is None:
        return ""
    rid = str(_get(task, "onboarding_request_id", "") or "").strip()
    if rid:
        return rid
    if drawn_legacy(task):
        params = _get(task, "workflow_params", None) or {}
        return str(params.get("request_id") or "").strip()
    return ""


def is_onboarding(task: Any) -> bool:
    return bool(request_id_of(task))


#: The drawn onboarding workflow a Try starts for a produce kind (WP A1:
#: fit -> one agent loop -> okuro's test -> the owner's verdict). Shipped in
#: workflow_defs/; started by the onboarding consumer (ai_models.onboarding).
WORKFLOW = "model-onboarding-v3"

#: The drawn onboarding workflow a Try starts for a kind okuro serves ITSELF
#: (a language, vision-language or speech model: fit -> one agent loop ->
#: okuro's own activation of what it pulled; no Recipe, no verdict card —
#: owner c3724cfd, 2026-10-15). Shipped beside :data:`WORKFLOW`.
WORKFLOW_SERVED = "model-onboarding-served"


def is_try_run(task: Any) -> bool:
    """A run a Try started on a v3 workflow: bound to a request AND drawn
    from :data:`WORKFLOW` or :data:`WORKFLOW_SERVED` (owner D1(a): its Try
    covers the run's own downloads and installs — authority.try_covers)."""
    return is_onboarding(task) and str(_get(task, "workflow_id", "") or "") in (
        WORKFLOW, WORKFLOW_SERVED)


__all__ = ["LEGACY_WORKFLOW", "PROJECT", "RESEARCH_TITLE", "RUN_POLICY", "WORKFLOW",
           "WORKFLOW_SERVED",
           "drawn_legacy", "request_id_of", "is_onboarding", "is_try_run"]
