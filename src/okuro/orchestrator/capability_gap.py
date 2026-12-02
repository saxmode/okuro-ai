# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Capability-gap escalation primitive — detect missing prerequisites and route them to creator roles instead of stalling.
# index: imports | dataclass CapabilityGap | CREATORS_BY_KIND | def _llm_confirm_fit | def _parse_fit_ids | def detect_capability_gap_from_panel | def build_phase0_subtasks | def _phase0_description
# AGENT_HEADER_END -->
"""Capability-gap escalation primitive.

When a discovery step in the orchestrator detects that something needed
to make progress is missing — a role, a tool, a data source, a migration —
the engine must NOT stall silently. It must escalate: emit an
``open_question(blocking=true)`` event AND inject a Phase 0 sub-graph
that calls the appropriate creator roles, gated on user approval.

This module is decision-pure: it returns ``CapabilityGap`` descriptors
and Phase 0 subtask shapes. The engine performs side effects (event
emission, state mutation, DAG node creation) using the descriptors.

New gap kinds plug in by extending ``CREATORS_BY_KIND`` and adding a
branch in :func:`_phase0_description`. The engine never grows
kind-specific code — per DP10 SYSTEMATIC-NOT-SPECIFIC.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Literal, Optional

logger = logging.getLogger("okuro.orchestrator.capability_gap")

Kind = Literal["missing_role", "missing_tool", "missing_data", "missing_migration"]


@dataclass
class CapabilityGap:
    """A discovered prerequisite the orchestrator cannot fill on its own."""

    kind: Kind
    summary: str
    slot_descriptions: list[str] = field(default_factory=list)
    creator_roles: list[str] = field(default_factory=list)
    payload: dict = field(default_factory=dict)


CREATORS_BY_KIND: dict[str, list[str]] = {
    "missing_role": ["role-researcher", "role-designer"],
    # Future kinds plug in here without engine changes:
    # "missing_tool":      ["tool-author"],
    # "missing_data":      ["data-fetcher"],
    # "missing_migration": ["migration-author"],
}


# P2-2 — keyword-driven role-class hints. Audio task showed the gap card
# said "2 missing roles" because only the initial deliberation panel was
# inspected; the eventual plan also needed qa-engineer + license-auditor.
# Honest gap reporting surfaces every role-class the task description
# references so the user sees the full surface, and so role-researcher
# knows to enumerate beyond the initial panel slots.
#
# Keyword → role-class id mapping. Add hints incident-driven, same DP10
# discipline as _PER_ROLE_TIMEOUT_BASE and _ROLE_PREREQUISITES. Lower-case
# substring match on the task description; word boundaries are not
# enforced because "performance benchmark", "test coverage", "license
# audit" all read fine as substrings.
_ROLE_CLASS_KEYWORDS: dict[str, list[str]] = {
    "qa-engineer": ["qa ", "quality assurance", "acceptance criteria", "test plan", "regression"],
    "security-auditor": ["security", "vulnerab", "threat model", "penetrat"],
    "license-auditor": ["license", "licensing", "licence", "third-party", "dependency audit"],
    "reviewer": ["code review", "peer review", "design review"],
    "performance-engineer": ["performance benchmark", "latency budget", "throughput target"],
    "documentation-engineer": ["readme", "documentation", "doc site", "developer guide"],
}


def _detect_expected_role_classes(task_description: str) -> list[str]:
    """Return the role-class ids whose keyword hits the task description.

    Order matches _ROLE_CLASS_KEYWORDS insertion order so the gap card
    renders the same shape every time. Hits are de-duplicated implicitly
    (one entry per role-class id).
    """
    if not task_description:
        return []
    lower = task_description.lower()
    found: list[str] = []
    for role_id, keywords in _ROLE_CLASS_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            found.append(role_id)
    return found


# P-ROLE-1 — quality floor for the deliberate panel. The match_type="matched"
# threshold (resolver.SIMILARITY_THRESHOLD = 0.40) is low: a finance/strategy
# task can get a 0.55–0.61 panel of off-target roles that read as "matched" and
# seed a weak deliberation (no CFO/financial-strategist role exists). When the
# BEST match is below this floor, the engine offers the create-role gap card
# instead — the user can still decline and proceed. The function default is 0.0
# (back-compat for unit tests); the engine passes PANEL_QUALITY_FLOOR.
PANEL_QUALITY_FLOOR = 0.62


# P-ROLE-2 — LLM precision gate. Embedding cosine saturates ~0.6 for
# instruction-tuned models: an off-target role and the right role both read
# as "matched", and PANEL_QUALITY_FLOOR (an absolute bar) cannot separate
# them — a semantically wrong role at 0.634 clears a 0.62 floor. After the
# score filter keeps recall high, a single bridge LLM call decides precision:
# which score-qualified roles GENUINELY fit the task. Judge confirms none →
# capability gap → the role-research/create card appears. Embedding handles
# recall; the judge handles precision.
#
# The judge is the bridge's DECIDE mode: one yes/no per candidate role, all in
# one request — on okuro's local decision model when one is installed (one
# prefill per role, calibrated, no subscription spend), else one cloud call
# that answers every candidate at once. Degrades to score-only when nothing
# answers — never blocks task launch.
ROLE_MATCH_LLM_GATE_ENV = "OKURO_ROLE_MATCH_LLM_GATE"
# Cloud fallback tier: FAST. The gate is infrastructure that runs on every
# orchestrator panel proposal, it is a binary fit check, and it can only
# DEMOTE a role the embedding already matched — a cheaper model being wrong
# costs one missed role card, not a wrong action. (the owner, 2026-10-01: infra
# calls pick their tier deliberately and stay cost-efficient.)
from okuro.bridge.decide import FAST_FALLBACK_CAPABILITY as _LLM_GATE_CAPABILITY  # noqa: E402
_LLM_GATE_TIMEOUT_SECONDS = 90


def _gate_disabled() -> bool:
    """True when the ops kill-switch env var disables the LLM gate."""
    import os

    return os.environ.get(ROLE_MATCH_LLM_GATE_ENV, "1").strip().lower() in {
        "0", "false", "no", "off",
    }


FIT_SCHEMA: dict = {
    "type": "object", "required": ["fit"],
    "properties": {"fit": {"type": "array", "items": {"type": "string"}}},
}


def _fit_ids_from(data: dict, *, valid_ids: set[str]) -> set[str]:
    """Confirmed ids, intersected with ``valid_ids`` — the judge cannot invent roles."""
    return {str(x).strip() for x in (data.get("fit") or []) if str(x).strip() in valid_ids}


def _parse_fit_ids(raw: str, *, valid_ids: set[str]) -> Optional[set[str]]:
    """Extract confirmed role ids from the judge's JSON reply.

    Tolerant of fenced code blocks and surrounding prose: grabs the first
    ``{...}`` object. The returned set is intersected with ``valid_ids`` —
    the judge cannot invent roles. A VALID but empty ``fit`` list returns an
    empty set (judge says "none fit" → triggers the gap). An UNPARSEABLE
    reply returns ``None`` (judge unavailable → keep the score decision), so
    a malformed response never silently nukes a good panel.
    """
    from okuro.bridge.structured import extract_json, validate

    found, data = extract_json(raw)
    if not found or validate(data, FIT_SCHEMA) is not None:
        return None
    return _fit_ids_from(data, valid_ids=valid_ids)


def _llm_confirm_fit(
    task_description: str,
    candidates: list[dict],
    *,
    timeout: int = _LLM_GATE_TIMEOUT_SECONDS,
) -> Optional[set[str]]:
    """Ask the bridge's decide mode which candidate roles genuinely fit the task.

    ``candidates`` are the score-qualified panel items (each carries
    ``role_id``/``id``, ``domain``, ``description``). Returns the set of role
    ids the judge confirms as a real expertise fit (possibly empty). Returns
    ``None`` — meaning "judge unavailable, keep the score-based decision" — on
    any failure: kill-switch set, no usable candidates, no provider reachable,
    timeout, or unparseable output. NEVER raises; role matching must not break
    on a flaky judge.

    One :func:`okuro.bridge.decide.decide` request, one yes/no per candidate
    (P(fit) >= 0.5 keeps it): the local decision model when installed, else
    the default provider at the FAST tier (:data:`_LLM_GATE_CAPABILITY`).
    """
    if _gate_disabled():
        return None

    valid_ids = {
        (c.get("role_id") or c.get("id") or "").strip()
        for c in candidates
    }
    valid_ids.discard("")
    if not valid_ids:
        return None

    questions: dict = {}
    for c in candidates:
        rid = (c.get("role_id") or c.get("id") or "").strip()
        if not rid or rid in questions:
            continue
        domain = c.get("domain", "")
        desc = " ".join((c.get("description") or c.get("why") or "").split())[:240]
        questions[rid] = {
            "type": "noul",
            "instructions": (
                f"The expert role '{rid}' (domain: {domain}; {desc}) can lead or "
                "substantively contribute to the actual work this task requires. "
                "Shared vocabulary or topical overlap alone is not a fit."),
        }

    try:
        from okuro.bridge.decide import decide

        res = decide(task_description[:1500], questions, capability=_LLM_GATE_CAPABILITY,
                     timeout=timeout)
    except Exception:
        return None
    if not res.get("ok"):
        # Judge unavailable → keep the score-based decision (policy).
        logger.info("role-fit judge gave no judgement: %s", res.get("error"))
        return None
    answers = res.get("answers") or {}
    fit = {rid for rid, a in answers.items() if float(a.get("noul", 0.0)) >= 0.5}
    return fit & valid_ids


def detect_capability_gap_from_panel(
    panel_proposal: list[dict],
    *,
    task_description: str,
    min_matched_required: int = 1,
    quality_floor: float = 0.0,
    llm_gate: bool = False,
) -> Optional[CapabilityGap]:
    """Inspect a panel proposal and return a gap if it cannot be filled.

    A gap is raised when fewer than ``min_matched_required`` items carry
    ``match_type == "matched"`` AND similarity ``>= quality_floor``. The
    remaining sub-threshold matches are attached to the payload as ``closest``
    so the role-researcher can use them as inspiration. ``quality_floor=0.0``
    (default) preserves the legacy match_type-only behavior; the engine passes
    :data:`PANEL_QUALITY_FLOOR` so a weak-but-above-0.40 panel still triggers
    the create-role card (P-ROLE-1).

    P2-2 — payload also carries ``expected_role_classes`` derived from
    keyword hits in the task description. The summary cites the count so
    the user sees an honest estimate instead of one inferred from the
    panel size alone. The role-researcher consumes this list as a
    starting checklist when enumerating slots to fill.

    P-ROLE-2 — when ``llm_gate`` is True, the score-qualified ``matched`` set
    is further filtered by an LLM judge (:func:`_llm_confirm_fit`, routed via
    the bridge to the best available provider) that keeps only roles whose
    expertise genuinely fits the task. This catches the
    "wrong role at 0.634 clears a 0.62 floor" case the absolute threshold
    cannot. The judge can only DEMOTE (precision); recall stays with the
    embedding score. Default ``False`` preserves score-only behavior for unit
    tests; the engine passes ``llm_gate=True``.

    Returns ``None`` when the panel is good enough to proceed.
    """
    matched = [
        p for p in panel_proposal
        if p.get("match_type") == "matched"
        and float(p.get("similarity") or 0.0) >= quality_floor
    ]
    # P-ROLE-2 precision gate. None return = judge unavailable → keep the
    # score-based matched set unchanged (graceful degradation).
    if llm_gate and matched:
        confirmed = _llm_confirm_fit(task_description, matched)
        if confirmed is not None:
            matched = [
                m for m in matched
                if (m.get("role_id") or m.get("id")) in confirmed
            ]
    if len(matched) >= min_matched_required:
        return None

    closest = [
        {
            "id": p.get("role_id") or p.get("id"),
            "domain": p.get("domain", ""),
            "similarity": p.get("similarity", 0.0),
        }
        for p in panel_proposal[:5]
    ]
    expected_classes = _detect_expected_role_classes(task_description)
    if expected_classes:
        summary = (
            f"No role in the registry matches this task above the similarity "
            f"threshold. The task description references at least "
            f"{len(expected_classes)} role-class(es) "
            f"({', '.join(expected_classes)}) — role-researcher will "
            f"enumerate ALL slots needed, not just the panel proposal."
        )
    else:
        summary = (
            "No role in the registry matches this task above the similarity "
            "threshold. User approval needed to create the missing role(s) "
            "via role-researcher + role-designer before deliberation can "
            "continue."
        )
    return CapabilityGap(
        kind="missing_role",
        summary=summary,
        slot_descriptions=[task_description[:200]],
        creator_roles=CREATORS_BY_KIND["missing_role"],
        payload={
            "closest": closest,
            "task_description": task_description,
            "expected_role_classes": expected_classes,
        },
    )


_NAMED_ROLE_TIMEOUT_SECONDS = 60


def _canonical_tiers() -> tuple[str, ...]:
    """The tier vocabulary — one helper, in the vocabulary module.

    Lazy, because this module is otherwise import-light on purpose: it is
    decision-pure and gets imported by the engine on paths that have no
    reason to pull in the provider/tier machinery.
    """
    from okuro.roles.vocabulary import canonical_tiers

    return canonical_tiers()


def _build_named_role_prompt(description: str, role_index_text: str) -> str:
    # Rendered, never retyped. A hand-written tier list in this prompt
    # ("specialist|standard|support|fast") is where the live table's
    # non-canonical tiers came from: two of those four words are not tiers,
    # and `resolve_unit_tier` falls back to standard while logging a value
    # every surface then displays as if okuro recognised it.
    tiers = "|".join(_canonical_tiers())
    return (
        "You identify roles a user EXPLICITLY demands for a task and decide "
        "whether the existing roles table can fill each one.\n\n"
        "## Existing roles (id — domain — purpose)\n"
        f"{role_index_text or '(none)'}\n\n"
        "## Task\n"
        f"{description}\n\n"
        "## Instructions\n"
        "1. Extract ONLY roles the user explicitly asks for — phrases like "
        "'use a X', 'I need a X', 'an X specialist', 'a beast in X', 'a X "
        "advisor'. Do NOT invent roles the user did not request.\n"
        "2. For each demanded role, decide whether an existing role in the table "
        "genuinely fills it (same domain AND expertise). A loose keyword "
        "overlap is NOT a fill — a security-auditor does NOT fill a 'legal "
        "advisor'.\n"
        "3. Return ONLY the demanded roles that have NO adequate existing "
        "role.\n\n"
        "Respond with STRICT JSON, no prose, no code fence:\n"
        '{"missing_roles": [{"name": "<kebab-case-id>", "why": "<one line>", '
        '"domain": "<one of: c-level, content, design, documentation, '
        'engineering, marketing, planning, quality, research, system>", '
        f'"tier": "<{tiers}>"}}]}}\n'
        "If every demanded role is already covered, or the user demanded no "
        'specific role, return {"missing_roles": []}.'
    )


NAMED_ROLES_SCHEMA: dict = {
    "type": "object", "required": ["missing_roles"],
    "properties": {"missing_roles": {"type": "array", "items": {
        "type": "object", "required": ["name"],
        "properties": {k: {"type": "string"} for k in ("name", "why", "domain", "tier")},
    }}},
}


def _named_roles_from(data: dict) -> list[dict]:
    out: list[dict] = []
    for r in (data.get("missing_roles") or []):
        if isinstance(r, dict) and str(r.get("name", "")).strip():
            out.append({
                "name": str(r["name"]).strip(),
                "why": str(r.get("why", "")).strip(),
                "domain": str(r.get("domain", "")).strip(),
                "tier": str(r.get("tier", "")).strip(),
            })
    return out


def _parse_named_roles(raw: str) -> list[dict]:
    from okuro.bridge.structured import extract_json

    found, data = extract_json(raw)
    return _named_roles_from(data) if found and isinstance(data, dict) else []


def detect_named_role_gaps(
    task_description: str,
    *,
    role_index_text: str,
    capability: str = "fast-draft",
) -> Optional[CapabilityGap]:
    """Detect roles the user EXPLICITLY demands that the registry cannot fill.

    Unlike :func:`detect_capability_gap_from_panel` (whole-task zero-match),
    this fires per explicitly-named role even when other roles match. One LLM
    call reads the task plus the existing roles table and returns demanded
    roles that have no adequate existing role — judged against the real
    rows, not an embedding threshold (a short "legal advisor" query would
    otherwise spuriously match security-auditor).

    FAIL-OPEN: any LLM/parse failure returns ``None`` so an availability
    hiccup never blocks a task. Returns ``None`` when nothing is demanded or
    every demand is already covered.
    """
    desc = (task_description or "").strip()
    if not desc:
        return None
    prompt = _build_named_role_prompt(desc, role_index_text)
    try:
        from okuro.bridge.structured import invoke_structured
        res = invoke_structured(
            prompt, NAMED_ROLES_SCHEMA, allowed_tools=[], reasks=1,
            transport_retries=0, capability=capability,
            timeout=_NAMED_ROLE_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if not res.ok:
        # R2 — re-asked once above; a judge that still gives no judgement is
        # an availability failure, and the fail-open policy applies. It used
        # to read a prose reply as "nothing missing" with no re-ask at all.
        logger.warning("named-role judge gave no judgement (%s): %s",
                       res.failure, res.error)
        return None
    missing = _named_roles_from(res.data)
    if not missing:
        return None
    names = [m["name"] for m in missing]
    summary = (
        f"The task explicitly demands {len(names)} role(s) the registry "
        f"cannot fill: {', '.join(names)}. Approve Phase 0 to research and "
        f"design them (role-researcher + role-designer) before work continues."
    )
    return CapabilityGap(
        kind="missing_role",
        summary=summary,
        slot_descriptions=names,
        creator_roles=CREATORS_BY_KIND["missing_role"],
        payload={
            "demanded_roles": missing,
            "task_description": desc,
            "trigger": "named_role_demand",
        },
    )


def build_phase0_subtasks(gap: CapabilityGap) -> list[dict]:
    """Render a ``CapabilityGap`` into Phase 0 subtask descriptors.

    The output shape matches the dicts the engine already feeds into
    ``create_execution_nodes`` (id, role, description, risk, complexity,
    artifact_name, dependencies), so no engine-side adapter is needed.
    Steps are serialised — each depends on the previous one — because
    creator-role pipelines are not embarrassingly parallel.
    """
    subs: list[dict] = []
    prev_id: Optional[str] = None
    for i, role in enumerate(gap.creator_roles):
        sub_id = f"phase0-{gap.kind}-{i + 1}"
        subs.append({
            "id": sub_id,
            "role": role,
            "description": _phase0_description(gap, role, step=i + 1),
            "risk": "medium",
            "complexity": "medium",
            "artifact_name": f"phase0-{gap.kind}-step-{i + 1}",
            "dependencies": [prev_id] if prev_id else [],
        })
        prev_id = sub_id
    return subs


def _phase0_description(gap: CapabilityGap, role: str, *, step: int) -> str:
    if gap.kind == "missing_role":
        # When the gap was raised by an explicit user demand (named_role_demand
        # trigger), the creator roles must build EXACTLY the demanded slots —
        # not infer the domain from scratch. Surface them in both steps.
        demanded = gap.payload.get("demanded_roles") or []
        demand_note = ""
        if demanded:
            lines = "\n".join(
                f"- {d.get('name', '?')} (domain={d.get('domain', '?')}, "
                f"tier={d.get('tier', '?')}): {d.get('why', '')}"
                for d in demanded
            )
            demand_note = (
                "\n\nThe user EXPLICITLY demanded these role(s) — create "
                "exactly these, do not substitute an existing role. Persist "
                "each with its role_id set VERBATIM to the kebab-case name "
                "below (the panel re-includes the task by that exact id):\n"
                + lines
            )
        # The tier list is RENDERED from CANONICAL_TIERS, never retyped here.
        # The previous literal offered "specialist" and "support", neither of
        # which is a tier, and that prompt is the documented origin of the
        # non-canonical tiers sitting in the live roles table.
        tiers = "/".join(_canonical_tiers())
        if role == "role-researcher":
            return (
                "Research the domain implied by the user's task description "
                "and identify the role(s) the registry is missing. For each "
                "missing slot deliver: purpose, expertise list, tier "
                f"({tiers}), model tier "
                "(sonnet/haiku), tool requirements, and ≥3 evidence "
                "citations (frameworks / specs / canonical libraries).\n\n"
                f"Original task:\n{gap.payload.get('task_description', '')}\n\n"
                "Closest existing roles (sub-threshold — use as "
                "negative examples for what does NOT fit):\n"
                f"{gap.payload.get('closest', [])}\n\n"
                "Persist the draft as an artifact (kind=plan); the next "
                "step (role-designer) reads it directly."
            ) + demand_note
        if role == "role-designer":
            # Names the verb that can actually perform the act. The previous
            # wording said "persist via okuro.roles.registry", and that module
            # has no INSERT — list_roles, get_role, get_role_info,
            # update_role_info, get_domains and nothing else. The step could
            # not be carried out as written by any agent that obeyed it.
            return (
                "Consume the role-researcher draft from the previous "
                "Phase 0 step. Author production-ready role definitions and "
                "persist each one with the `roles_create` MCP verb.\n\n"
                "roles_create requires role_id (kebab-case), domain and "
                f"description, and takes tier ({tiers}), model, tools, "
                "prompt, lean_prompt, micro_prompt, panel_eligible and "
                "maintenance_schedule. Roles are born maturity='draft' by "
                "default — keep that default. A draft is invisible to "
                "roles_match and to the panel until it is promoted, which "
                "is what makes an unreviewed role safe to write.\n\n"
                "WRITE THE DESCRIPTION FOR MATCHING. `description` is its own "
                "required argument and is the ONLY text that gets embedded, "
                "so it alone decides whether roles_match ever finds this "
                "role. Name the purpose and the expertise in the words a "
                "future task would be phrased in — not a label, and not a "
                "restatement of the role_id.\n\n"
                "AUTHOR ALL THREE GRADES. The role is audited against the "
                "canonical structure per grade "
                "(okuro.roles.designer.validate_role_structure):\n"
                "- prompt (FULL) — IDENTITY, Personality with **Archetype:**, "
                "a `### Traits (0-100)` table, Neurotype Balance, COGNITIVE "
                "PROFILE, EXPERTISE, PROTOCOL, TOOLS.\n"
                "- lean_prompt (LEAN) — CORE and PROTOCOL; no persona block.\n"
                "- micro_prompt (MICRO) — flat YAML with `purpose` and "
                "`expertise`.\n\n"
                "A draft may be incomplete: roles_create returns the missing "
                "required sections as `structure_missing`. Close them before "
                "the role is promoted — a role only ships when it passes the "
                "structure audit, and roles_promote REFUSES a role that does "
                "not, naming what is absent. After the user approves them in "
                "the deliberation panel they promote to 'active' (via "
                "roles_promote, or the promote button in the web UI) and the "
                "original task's role-match is re-run."
            ) + demand_note
    return f"Phase 0 step {step}: gap={gap.kind}"
