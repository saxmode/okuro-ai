# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Per-artifact-kind review profiles. The reviewer historically judged
#   every deliverable by one code-shaped bar (bash-evidence per AC, all
#   deterministic checks). A `plan`/`report` artifact (architecture proposal,
#   audit — no code, no executable ACs) cannot produce captured stdout, so it
#   FAILed forever and looped to CAP. The profile keyed by artifact kind makes
#   the bar a function of WHAT the deliverable is — one registry, resolved once,
#   read by the three review stages (deterministic / critic / verdict).
# index: ReviewProfile | resolve_profile | resolve_phase_profile |
#   QUOTE_VERIFICATION | with_quote_verification |
#   WP A4 review modes: REVIEW_MODES | review_mode_of | phase_review_mode
# AGENT_HEADER_END -->
"""Kind-aware review profiles (defect #1 + #2 fix)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Optional

# The full deterministic Check-kind set (deterministic.generate_checks).
_ALL_DET_CHECKS = frozenset({
    "term_consistency", "file_exists", "link_integrity",
    "schema_assert", "secret_name", "ac_evidence_shape",
    # Phase B — recompute a ```numbers ledger deterministically. Harmless when
    # no ledger is present (passes), so it is safe in every profile; bites only
    # when a number-heavy deliverable declares totals that don't reconcile.
    "numeric_consistency",
})

#: S1 — verify every ``{source, quote}`` pair in a ```citations fence against a
#: body THIS TASK fetched and stored.
#:
#: DELIBERATELY NOT IN ``_ALL_DET_CHECKS``, and not in any profile below. Every
#: other check reached its profiles by being added to that set, and doing the
#: same here would turn the gate on for code, plan and report deliverables in
#: one commit — for every task in flight, against a store that holds no
#: task-scoped fetches yet. So it is opt-in: a profile acquires it only through
#: :func:`with_quote_verification`, and the shipped three are byte-identical to
#: what they were.
QUOTE_VERIFICATION = "quote_verification"


@dataclass(frozen=True)
class ReviewProfile:
    """How a given artifact kind should be reviewed.

    det_checks       — deterministic Check kinds that apply; others dropped.
    critic_ac_mode   — "auto" keeps the legacy declared/none binary (code);
                       "conceptual" judges ACs against the body's reasoning,
                       NOT captured shell evidence (plan/report).
    allow_needs_user — may the verdict be NEEDS_USER when the deliverable
                       carries an unresolved open_question, routing to the
                       user instead of FAIL → CAP.
    """

    det_checks: frozenset
    critic_ac_mode: str
    allow_needs_user: bool


# Code / raw evidence — unchanged from legacy: full bar, executable AC mode.
_PROFILE_CODE = ReviewProfile(_ALL_DET_CHECKS, "auto", False)
# Pre-execution design docs — drop executable-evidence + secret-name checks,
# judge ACs conceptually, allow routing a genuine open question to the user.
_PROFILE_PLAN = ReviewProfile(
    _ALL_DET_CHECKS - {"ac_evidence_shape", "secret_name"}, "conceptual", True,
)
# Narrative synthesis — also drop schema_assert (no typed outputs to shape).
_PROFILE_REPORT = ReviewProfile(
    _ALL_DET_CHECKS - {"ac_evidence_shape", "secret_name", "schema_assert"},
    "conceptual", True,
)

#: The report profile, by name, so a caller can ask "is this phase report-only"
#: without reaching for a private module attribute or re-deriving it from the
#: check set. ``pipeline`` needs exactly that to decide where the opt-in gate
#: may apply.
PROFILE_REPORT = _PROFILE_REPORT

_BY_KIND = {
    "plan": _PROFILE_PLAN,
    "report": _PROFILE_REPORT,
    "evidence": _PROFILE_CODE,
}

# Unknown / None / code — the strict default preserves legacy behaviour exactly.
DEFAULT_PROFILE = _PROFILE_CODE


def resolve_profile(kind: Optional[str]) -> ReviewProfile:
    """Profile for a single artifact kind. None/unknown → strict default."""
    if not kind:
        return DEFAULT_PROFILE
    return _BY_KIND.get(str(kind).lower(), DEFAULT_PROFILE)


def with_quote_verification(profile: ReviewProfile) -> ReviewProfile:
    """``profile`` plus the opt-in citation gate. Idempotent.

    The ONLY way :data:`QUOTE_VERIFICATION` enters a profile. Returns a new
    frozen profile — the module-level three are shared objects read by the
    deterministic filter, the critic AC mode and the verdict branch, and
    mutating one would turn the gate on for every task in the process.
    """
    if QUOTE_VERIFICATION in profile.det_checks:
        return profile
    return replace(
        profile, det_checks=profile.det_checks | {QUOTE_VERIFICATION},
    )


def resolve_phase_profile(kinds: Optional[Iterable[str]]) -> ReviewProfile:
    """Strictest profile across a phase's deliverable kinds.

    If ANY deliverable is code/evidence/unknown, the strict default applies — a
    code subtask must never be relaxed because a sibling is a plan. Only when
    EVERY deliverable is plan/report does the relaxed bar apply; among those the
    one with the MOST checks wins (the stricter of plan vs report).
    """
    present = [k for k in (kinds or []) if k]
    if not present:
        return DEFAULT_PROFILE
    if any(str(k).lower() not in ("plan", "report") for k in present):
        return DEFAULT_PROFILE
    profiles = [resolve_profile(k) for k in present]
    return max(profiles, key=lambda p: len(p.det_checks))


# ── WP A4 — the review MODE a drawn node sets (``review:`` on the node) ─────
#
# The profile above decides HOW a deliverable is judged. The mode decides what
# the judgement may DO. Set per node by the workflow's author (flow_compiler
# validates it, plan_to_phases carries it onto ``Subtask.review_mode``); a
# subtask that sets nothing keeps today's reviewer exactly.
#
#   ""        today: findings go back to the agent, and a check that cannot
#             settle (CAP / NEEDS_USER / reviewer down) parks on the owner
#   advisory  the reviewer runs and its findings go back to the agent as
#             context, but it NEVER parks on the owner: a check that cannot
#             settle ends the subtask with the findings carried as caveats
#   off       no reviewer on this subtask at all

REVIEW_ADVISORY = "advisory"
REVIEW_OFF = "off"
#: Every mode a node may set ("" = not set, today's reviewer).
REVIEW_MODES: tuple[str, ...] = ("", REVIEW_ADVISORY, REVIEW_OFF)


def review_mode_of(subtask) -> str:
    """The review mode of one subtask; "" (today's reviewer) when unset or
    unknown — an unreadable value never weakens the check."""
    mode = str(getattr(subtask, "review_mode", "") or "").strip().lower()
    from okuro.resolve import coerce

    return coerce(mode, REVIEW_MODES, "", what="reviewer.review_mode")


def phase_review_mode(subtasks: Optional[Iterable]) -> str:
    """The mode a PHASE-level check runs in: the strictest of its subtasks'.

    Same rule as :func:`resolve_phase_profile`: one subtask with today's
    reviewer keeps today's reviewer for the phase. Only when every subtask
    is ``off`` is the phase check off; any ``advisory`` left makes it
    advisory. No subtasks → today's reviewer.

    A JOB STEP takes no part: it is settled by its exit code, never judged
    on its own (a phase of only jobs is never due), so its unset mode must
    not force today's reviewer onto the agent step it sits beside. A phase
    of only job steps keeps today's rule ("").
    """
    agents = [st for st in (subtasks or []) if not getattr(st, "job", None)]
    modes = [review_mode_of(st) for st in agents]
    if not modes or "" in modes:
        return ""
    if REVIEW_ADVISORY in modes:
        return REVIEW_ADVISORY
    return REVIEW_OFF
