# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Canonical cognitive-profile schema + PII firewall projection.
# index:
#   constants
#   class Sliders
#   class CognitiveProfile
#   def cognitive_profile_for_llm
#   def profile_stamp | def combine_profile_stamps
#   def knowledge_provenance_for_llm
#   def channel_ops_for_llm
#   def profile_ops_for_values | def profile_ops_for_llm (Cognitive Profile v2) |
#   def presentation_ops_for_values | def presentation_ops_for_llm (presentation, drawing surfaces)
#   def reader_operations_for_llm (every operation, uncapped — for a renderer that measures its own effect)
#   def resolve_role_key | def role_default_sliders
# AGENT_HEADER_END -->
"""Cognitive profile — canonical shape used to translate sender content for a recipient.

Two responsibilities:

1. Define the schema written by Mode A (questionnaire), Mode B (sliders),
   Mode C (pairwise) — same shape regardless of input mode.

2. Provide ``cognitive_profile_for_llm(person_id)`` — the **PII firewall**.
   Every prompt sent to a model that translates content for a person MUST
   read the recipient through this function. It strips identifying fields
   (name, organization, email/phone, free-text relation, notes) and emits
   only the cognitive shape. The model never sees who the person is.

The ``persons.cognitive`` JSON column carries this shape (plus legacy
fields for back-compat). New writers should populate the keys defined
here; legacy keys remain readable so existing rows keep working.

THE FIREWALL CONTRACT
=====================

Written down because this function is the one place a redesign is likely to
"clean up", and three of its behaviours look accidental while being the
reason it works. Every clause below is enforced by
``tests/peer/test_pii_firewall.py`` — this section says WHY, the tests say
whether it still holds.

WHAT IT EXPOSES
    The cognitive shape only: the 17-axis slider vector, per-axis
    ``slider_confidence``, format preferences, jargon tolerance, decision
    style, relation archetype, topic interests, knowledge areas, and typed
    safety constraints. Nothing here identifies anybody.

WHAT IT HIDES
    Name, organization, email, phone, any free-text relation, and notes.
    Filtering is by KEY, over a denylist of name segments (``_PII_PARTS``),
    applied recursively — which is why registry fields are ``axis_id`` /
    ``label_low`` and never ``name``: a field called ``name`` would be
    silently deleted from every projection. Free-text VALUES are not
    scrubbed by the key filter, which is why ``safety_constraints`` is typed
    ``{kind, target_ref}`` rather than a string: it would otherwise have
    been an unfiltered PII channel straight into every prompt.

    The lens MAP never leaves this function. Its keys are company ids and
    project slugs, so shipping it would tell the model which organisations
    the person is affiliated with — exactly the identity the rest of this
    withholds. The lens is resolved here and only merged VALUES travel.

TWO INVARIANTS
    *Never raises.* Every path is wrapped; a broken row, a malformed JSON
    blob or a missing DB yields ``{}``. A firewall that crashes takes the
    translation path down with it, and the failure mode of a translation
    that did not happen is worse than one that ran on defaults.

    *``{}`` on miss.* An absent or inactive person is an empty projection,
    not an error and not a partial dict.

THE THREE BEHAVIOURS A REDESIGN MUST NOT LOSE
    They read like leftovers. They are not.

    1. LEGACY COERCION (``_normalize_legacy_cognitive``). Rows predate this
       schema. Dropping the coercion would not throw — it would silently
       project ``{}`` for the oldest and most-used profiles, and every
       consumer would carry on with neutral defaults, reporting nothing
       wrong.

    2. COMMUNICATION-COLUMN PULL. ``format_preferences``,
       ``decision_style`` and ``formality`` historically live in the
       ``communication`` column, not ``cognitive``. They are cognitive
       shape, not identity, so they are pulled across — and only when
       ``cognitive`` has not already supplied them, so a newer write always
       wins. Remove this and profiles written before the split go
       format-blind.

    3. ROLE SEEDING AT READ. A row with no stored sliders is seeded from
       ``role_default_sliders(role)`` at projection time, never persisted.
       The ROLE STRING is not shipped — only the vector derived from it —
       because "CEO at X" identifies, while a slider vector does not. Seeded
       axes are rated as priors by the confidence loop, so a seeded profile
       is honestly labelled rather than passed off as measured. Persisting
       the seed instead would make an assumption indistinguishable from an
       answer on the next read.

CONFIDENCE IS DERIVED OVER THE PROJECTED AXIS SET, NOT THE STORED ONE.
    The Pydantic gate manufactures a neutral 3 for every axis a row lacks.
    Rating only the stored axes left those manufactured neutrals with no
    confidence entry, so a partially profiled person looked MORE confident
    than an empty one. Verified live: a partial profile now reports exactly
    the axes it never measured as ``(prior)``.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

from pydantic import BaseModel, Field, create_model

from okuro.peer.axis_registry import axis_defaults, axis_ids, axis_labels, prohibited_axes


# ── slider dimensions (Mode B) ─────────────────────────────────────────
#
# Seventeen 5-step sliders. Pole 1 = LEFT label, pole 5 = RIGHT label. Order
# of definition is the canonical order — UI renderers and Mode-C posterior
# vectors both use this order. New axes are APPENDED (never inserted) so the
# ordinal positions of existing axes — and any stored posterior vectors —
# stay stable.
#
# The last three axes (certainty / rational / experiential) are DEFINED against
# validated instruments and added by the People-survey redesign. The survey
# core asks one card per construct (stored at 0.75, not a validated score);
# the instruments themselves are the optional module in peer.instruments:
#   - certainty    ← MSTAT-II ambiguity tolerance (McLain 2009)
#   - rational     ← REI rationality (Pacini & Epstein 1999, JPSP)
#   - experiential ← REI experientiality (orthogonal to rational — both can be high)
#
# People-survey v2 (profession-agnostic lens) appends four research-backed
# axes and DERIVES/MERGES others:
#   - need_for_cognition ← NCS-6 (Coelho 2020): how much justification survives
#   - density            ← Cognitive Load Theory (Sweller 2019): chunking
#   - construal          ← Trope & Liberman 2010: why/strategy ↔ how/steps (also derives time_horizon)
#   - regulatory_focus   ← Higgins 1997: opportunity ↔ risk-guard framing (absorbs risk_framing)
# certainty + risk_framing are RETAINED for back-compat (existing rows) but v2
# scoring no longer sets them: certainty merges into decision_framing, risk_framing
# into regulatory_focus. lead_with + time_horizon are DERIVED, not asked.
# Both derived from peer.axis_registry, which is now the single definition.
# They keep their names and shapes so no call site changes — the registry
# replaced the hand-written literals underneath, not the interface above.
SLIDER_NAMES = axis_ids()
SLIDER_LABELS = axis_labels()


# ── role defaults — Mode B seeds the sliders from these on Add Person ──
#
# Numbers are 1-5. Edit when feedback shows a default mis-fits in practice.
# Add a new role by extending the dict; missing roles fall back to "default".
ROLE_DEFAULT_SLIDERS: dict[str, dict[str, int]] = {
    "default": {
        "information_depth": 3, "format": 3, "decision_framing": 3,
        "time_horizon": 3, "risk_framing": 3, "jargon": 3,
        "lead_with": 4, "pace": 3,
    },
    "ceo": {
        "information_depth": 5, "format": 3, "decision_framing": 5,
        "time_horizon": 5, "risk_framing": 3, "jargon": 2,
        "lead_with": 4, "pace": 4,
    },
    # Governance lens: strategy + risk + long horizon, low jargon, decision-led.
    # A board reads for oversight, not execution — concise, outcome-framed.
    "board": {
        "information_depth": 4, "format": 3, "decision_framing": 5,
        "time_horizon": 5, "risk_framing": 4, "jargon": 2,
        "lead_with": 4, "pace": 4,
    },
    # Top management: like ceo but a touch more operational detail tolerance.
    "top_management": {
        "information_depth": 4, "format": 3, "decision_framing": 5,
        "time_horizon": 4, "risk_framing": 3, "jargon": 2,
        "lead_with": 4, "pace": 4,
    },
    "cto": {
        "information_depth": 4, "format": 4, "decision_framing": 4,
        "time_horizon": 4, "risk_framing": 4, "jargon": 5,
        "lead_with": 5, "pace": 4,
    },
    "engineer": {
        "information_depth": 2, "format": 4, "decision_framing": 3,
        "time_horizon": 2, "risk_framing": 4, "jargon": 5,
        "lead_with": 4, "pace": 3,
    },
    "designer": {
        "information_depth": 3, "format": 4, "decision_framing": 4,
        "time_horizon": 3, "risk_framing": 3, "jargon": 4,
        "lead_with": 4, "pace": 4,
    },
    "product_manager": {
        "information_depth": 3, "format": 4, "decision_framing": 5,
        "time_horizon": 4, "risk_framing": 3, "jargon": 4,
        "lead_with": 5, "pace": 4,
    },
    "marketer": {
        "information_depth": 4, "format": 3, "decision_framing": 4,
        "time_horizon": 3, "risk_framing": 2, "jargon": 2,
        "lead_with": 4, "pace": 3,
    },
    "sales": {
        "information_depth": 4, "format": 3, "decision_framing": 5,
        "time_horizon": 3, "risk_framing": 2, "jargon": 2,
        "lead_with": 5, "pace": 4,
    },
    "client": {
        "information_depth": 4, "format": 3, "decision_framing": 5,
        "time_horizon": 3, "risk_framing": 3, "jargon": 2,
        "lead_with": 4, "pace": 3,
    },
}


# ── relation archetype — anonymized stand-in for free-text relation ────
#
# Free-text ``relation_to_user`` ("my CTO at Acme") leaks identity by
# implication. The archetype is a closed set that conveys the relational
# tone without naming entities.
RELATION_ARCHETYPES = (
    "peer", "boss", "report", "client", "vendor",
    "external", "family", "friend", "unknown",
)


def _fill_missing_axes(seed: dict[str, int]) -> dict[str, int]:
    """Overlay a role seed onto a neutral (3) base for EVERY canonical axis.

    Lets ``ROLE_DEFAULT_SLIDERS`` stay terse — a role dict only lists the
    axes it has an opinion about; axes added later (e.g. certainty / rational
    / experiential) auto-default to neutral 3 without touching nine role
    dicts. No assumptions are baked into the new axes — they start neutral
    and are set by the survey, not guessed from role.
    """
    return {**{axis: 3 for axis in SLIDER_NAMES}, **seed}


# crude alias pass for common verbose titles
_ROLE_ALIASES: dict[str, str] = {
    "chief executive officer": "ceo",
    "chief technology officer": "cto",
    "software engineer": "engineer",
    "developer": "engineer",
    "product manager": "product_manager",
    "pm": "product_manager",
    "board member": "board",
    "verwaltungsrat": "board",
    "board of directors": "board",
    "top management": "top_management",
    "executive board": "top_management",
    "geschäftsleitung": "top_management",
}


def resolve_role_key(role: Optional[str]) -> Optional[str]:
    """The ROLE_DEFAULT_SLIDERS key a role string names, or None when it names
    none. ``"default"`` is never returned: it is the fallback, not a role — a
    caller that must tell "this is a CEO prior" from "we know nothing" (the
    profile v2 suggestion chip) needs the difference."""
    if not role:
        return None
    key = role.lower().strip()
    if key in ROLE_DEFAULT_SLIDERS:
        return None if key == "default" else key
    return _ROLE_ALIASES.get(key)


def role_default_sliders(role: Optional[str]) -> dict[str, int]:
    """Return the slider seed for a role. Falls back to ``default`` for unknowns.

    Lookup is case-insensitive and tolerant of common variants
    (``"CEO"`` / ``"Chief Executive Officer"`` / ``"ceo"`` all match). Every
    returned vector covers all canonical axes (missing axes neutral-filled).
    """
    return _fill_missing_axes(ROLE_DEFAULT_SLIDERS[resolve_role_key(role) or "default"])


# ── pydantic models ────────────────────────────────────────────────────


# GENERATED from the registry, not hand-declared.
#
# This model is the LLM-read gate: cognitive_profile_for_llm builds it and
# Pydantic drops any key the model does not declare. A hand-written mirror
# therefore fails SILENTLY — an axis appended to the vocabulary and forgotten
# here is swallowed on the recipient-read path with no error anywhere. That
# has already happened once (commit 9bcb06bb added a guard test; a test
# catches drift, generation prevents it).
#
# Defaults stay INT, never Optional[int] = None. See axis_registry.axis_defaults
# for why: exclude_none would delete unmeasured axes from every consumer's
# dict, and the honesty signal belongs in slider_confidence instead.
Sliders = create_model(  # type: ignore[call-overload]
    "Sliders",
    __doc__=(
        f"{len(axis_ids())}-axis 5-step slider vector, generated from "
        "peer.axis_registry. Pole 1 = low label, pole 5 = high label."
    ),
    **{
        axis_id: (
            int,
            Field(default=default, ge=1, le=5,
                  description="1={}, 5={}".format(*axis_labels()[axis_id])),
        )
        for axis_id, default in axis_defaults().items()
    },
)


class CognitiveProfile(BaseModel):
    """Canonical shape of ``persons.cognitive``.

    All fields optional: a partial profile is valid (Mode B might fill
    only sliders; Mode A might fill only free fields). Renderers must
    skip absent fields gracefully.
    """

    sliders: Sliders = Field(default_factory=Sliders)
    relation_archetype: str = Field(default="unknown")  # closed set, see RELATION_ARCHETYPES
    formality_baseline: Optional[str] = None  # informal / neutral / formal
    format_preferences: list[str] = Field(default_factory=list)
    avoid_structural: list[str] = Field(default_factory=list)
    jargon_tolerance: Optional[str] = None  # layman / business / expert
    decision_style: Optional[str] = None
    attention_span: Optional[str] = None  # short / medium / long

    # `learning_style` left the PROJECTION on 2026-10-29 (PEOPLE-NG plan v2,
    # the Q5 precedent below). "learning style: visual" is the debunked
    # meshing construct (Pashler 2008; Rogowsky 2015/2020): a model reads it
    # as a persona trait and writes to it. The survey still STORES it in
    # persons.cognitive; rendering.py still reads it raw as a last-resort
    # visual preset. How a person takes information now travels as routing
    # data (person_modality, peer.comm_needs), never as prompt text.

    # `mode_c_posterior` was removed 2026-08-03. It had zero readers anywhere
    # while its comment asserted a reconciliation ("Mode-C wins for axes it
    # observed; Mode-B fills the rest") that nothing implemented — a field
    # whose documentation promised a guarantee the code never made. Fable's
    # v1 plan called it out under DP09; it survived v1->v7 untouched.
    # Stored rows may still carry the key; it is simply not projected.

    # Topic interests — used by translation to flag relevance ("recipient
    # also cares about Y, weave it in"). Each entry: {"topic": str, "weight": float}.
    # Topic strings must be GENERIC ("AI infrastructure") not personal
    # ("Anna's startup") — the firewall enforces this on read.
    topic_interests: list[dict[str, Any]] = Field(default_factory=list)

    # Per-axis confidence derived from slider_provenance (or a role-seed prior).
    # 1.0 = user-set; ~0.4 = role default not yet confirmed. Lets the lens flag
    # priors so the agent treats them as assumptions, not observations. Carries
    # no PII (axis name → float), so it passes the firewall untouched.
    slider_confidence: dict[str, float] = Field(default_factory=dict)

    # People-survey v2 — profession-agnostic knowledge map. Per-area depth +
    # detail drives PER-AREA jargon/explain-level (expertise-reversal, Kalyuga
    # 2003): jargon is topic-relative, not one global number. Weaknesses tell
    # the rewriter what to expand-with-examples vs compress/omit. Area names are
    # generic capability labels, not identity — they pass the firewall.
    knowledge_areas: list[dict[str, Any]] = Field(default_factory=list)
    weaknesses: list[dict[str, Any]] = Field(default_factory=list)

    # `profession`, `function` and `seniority` were removed from the
    # PROJECTION on 2026-09-23 (the owner, Q5, revising D1 of 2026-09-21).
    # They are still collected by the survey and still STORED — the People
    # page shows them, and seniority still seeds the lead_with + pace priors
    # in peer.survey.score_survey, which reads the survey RESPONSE, not this
    # projection. What ended is the trip to a model: a role label makes the
    # model write to a PERSONA rather than apply a constraint, which is the
    # same failure that got the sender's neurotype label removed from the
    # translate prompt (peer.translate._compose_prompt). Engine B rendered
    # them into its lens line; nothing else ever read them.
    #
    # The slider vector is the firewalled way a role reaches a prompt:
    # role_default_sliders() maps a role to numbers, and numbers cannot be
    # written to.

    # PER-VALUE usage: what this PERSON says about an axis of their own
    # profile — {axis_id: required|preferred|optionally_use|prohibited}.
    #
    # Distinct from the axis-level `usage` in axis_registry, which says what a
    # CONSUMER must do with an axis in general. This one is a personal
    # declaration: "expert vocabulary is not a preference for me, it is a
    # requirement". It is the thing that makes "required never floors" in
    # group aggregation implementable — without it there is no way to tell a
    # non-negotiable from a leaning, so a group merge silently lowers both.
    #
    # Axis name -> enum. Carries no PII, passes the firewall untouched.
    value_usage: dict[str, str] = Field(default_factory=dict)

    # Hard constraints on what the output may say. TYPED, never free text.
    #
    # The firewall strips KEYS, never VALUES (_strip_pii below). A free-text
    # constraint like "don't mention the Acme lawsuit" therefore travels
    # verbatim into every prompt builder that reads this profile — the field
    # meant to protect the person becomes a new PII channel pointed straight
    # at an LLM. So the shape is {kind, target_ref} where target_ref is an
    # opaque id resolved renderer-side, and a phrase cannot be expressed at
    # all. Enforced on read by _scrub_safety_constraints, not by convention.
    safety_constraints: list[dict[str, Any]] = Field(default_factory=list)


# ── PII firewall ───────────────────────────────────────────────────────


# Two-layer PII denylist:
#  - FULL keys: exact, case-insensitive ("id" must NOT match "sliders").
#  - PARTS:    word-segment match ("display_name" splits to {"display",
#              "name"}; "name" in PARTS triggers the strip). Catches
#              future variants like ``email_v2`` / ``contact_info`` /
#              ``user_phone`` without re-listing every shape.
_PII_FULL_KEYS = frozenset({
    "id", "display_name", "relation_to_user", "notes",
})
_PII_PARTS = frozenset({
    "name", "email", "phone", "address", "handle",
    "organization", "org", "company", "employer",
    "contact",
})


def _key_has_pii(key: str) -> bool:
    """True when the key names an identifying field (exact or part match)."""
    kl = str(key).lower()
    if kl in _PII_FULL_KEYS:
        return True
    parts = kl.replace("-", "_").split("_")
    return any(p in _PII_PARTS for p in parts)


# ── safety constraints — typed, so a phrase cannot be expressed ────────

# The closed set of things a person can forbid. A kind a renderer does not
# understand must make that renderer REFUSE, not proceed — see
# unsupported_constraints().
SAFETY_CONSTRAINT_KINDS = frozenset({
    "do_not_mention",     # a topic/entity, by ref
    "do_not_raise",       # a decision/ask, by ref
    "do_not_compare",     # a comparison against a ref
    "no_attribution",     # do not name who said it
    "no_numbers",         # no raw figures for this ref
})

# An opaque id: either a namespaced handle (`topic:pricing`) or a bare hex
# row id. A sentence, a person's name, or "the Acme lawsuit" cannot match —
# which is the entire point of typing this field.
_TARGET_REF_RE = re.compile(
    r"^(?:[a-z][a-z0-9]{0,15}:[a-z0-9][a-z0-9_.-]{0,63}|[a-f0-9]{8,32})$"
)

# Namespaces that name a PERSON or ORG. A constraint may still travel — the
# renderer must know it exists — but its ref is redacted, because resolving
# identity is the renderer's job and the LLM has no business seeing it.
_IDENTITY_NAMESPACES = frozenset({"person", "people", "company", "org", "contact"})

_REDACTED_REF = "redacted"

# Markers for a constraint the person SET but the firewall cannot express.
# They carry no text from the stored item — an unknown kind string is exactly
# the free-text channel this field was typed to close — only the fact that
# something was forbidden, which is what a renderer needs in order to refuse.
UNKNOWN_CONSTRAINT_KIND = "unknown"
_INVALID_REF = "invalid"


def _scrub_safety_constraints(items: Any) -> list[dict[str, Any]]:
    """Reduce constraints to {kind, target_ref}, never letting one vanish.

    Every item survives as SOMETHING (HL7 FHIR modifierExtension semantics:
    an element that changes the output's meaning must not be dropped by a
    reader that does not understand it):

      * a known kind with a well-formed ref      -> itself
      * a known kind with a malformed ref        -> {kind, target_ref: "invalid"}
      * an unknown kind, or a non-dict item      -> {kind: "unknown", target_ref: "redacted"}

    None of those markers copies text out of the stored item, so the PII
    property (a phrase cannot reach a prompt) holds exactly as before. What
    changed is that an unexpressible constraint no longer DISAPPEARS: the old
    scrubber `continue`d past it, so the renderers never saw that the person
    had forbidden anything and could not refuse. Behind ``people.strict``;
    the OFF path keeps the silent drop.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    strict = people_strict_enabled()
    if not strict:
        warn_lenient(
            "cognitive_profile.safety_constraints",
            "an unknown kind or a malformed ref is dropped, so no renderer can refuse on it",
        )
    if not isinstance(items, list):
        # A lone string or dict is still a constraint somebody wrote.
        items = [items] if (strict and items) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if item is None or item == "":
            continue
        kind = item.get("kind") if isinstance(item, dict) else None
        ref = item.get("target_ref") if isinstance(item, dict) else None
        if kind not in SAFETY_CONSTRAINT_KINDS:
            if strict:
                out.append({"kind": UNKNOWN_CONSTRAINT_KIND, "target_ref": _REDACTED_REF})
            continue
        if not isinstance(ref, str) or not _TARGET_REF_RE.match(ref):
            if strict:
                out.append({"kind": kind, "target_ref": _INVALID_REF})
            continue
        namespace = ref.split(":", 1)[0] if ":" in ref else ""
        if namespace in _IDENTITY_NAMESPACES:
            ref = _REDACTED_REF
        out.append({"kind": kind, "target_ref": ref})
    return out


def unsupported_constraints(
    profile: dict[str, Any] | None, supported: set[str] | frozenset[str]
) -> list[str]:
    """Constraints on ``profile`` that ``supported`` cannot honour.

    Fail-closed contract: a renderer calls this and REFUSES when the list is
    non-empty. Proceeding while ignoring a constraint the person set is worse
    than producing nothing — the person was told it would be respected.

    Returns kinds, plus ``"<kind>:invalid_ref"`` for a supported kind whose
    target could not be expressed — a renderer that cannot resolve WHAT is
    forbidden cannot honour the prohibition either.
    """
    constraints = (profile or {}).get("safety_constraints") or []
    out: set[str] = set()
    for c in constraints:
        if not isinstance(c, dict) or not c.get("kind"):
            continue
        kind = c.get("kind")
        if kind not in supported:
            out.add(kind)
        elif c.get("target_ref") == _INVALID_REF:
            out.add(f"{kind}:invalid_ref")
    return sorted(out)


class UnsupportedConstraintError(ValueError):
    """A renderer met a safety constraint it cannot honour, and refused.

    The message names the surface and the constraint KINDS, never a target:
    a ref may be an identity the renderer is meant to resolve privately.
    """

    def __init__(self, surface: str, kinds: list[str]):
        self.surface = surface
        self.kinds = list(kinds)
        super().__init__(
            f"{surface} refused: the recipient set safety constraint(s) "
            f"{', '.join(self.kinds)} that this renderer cannot honour. Rendering "
            "anyway would break a promise made to that person."
        )


#: EVERY render gate, as (surface, the module whose SUPPORTED_CONSTRAINTS it
#: applies) — the one list of what refuses on a constraint. The owner's
#: disclosure reads it (reader_view.render_disclosure);
#: tests/peer/test_render_disclosure.py fails when a module calls
#: enforce_constraints with a set that is not listed here.
RENDER_GATES: tuple[tuple[str, str], ...] = (
    ("text", "okuro.peer.translate"),                # person_translate, COMPOSE, channel translate, blind check
    ("deck", "okuro.peer.profile_v2.reader_ops"),    # deck renderers and the agent lens
    # prism engine B: its reader is the seam's (reader_ops.deck_reader), so it
    # refuses on reader_ops' set, under the surface name "prism engine B".
    ("prism", "okuro.peer.profile_v2.reader_ops"),
    ("resonance", "okuro.resonance.render"),         # resonance renders
)


def enforce_constraints(
    profile: dict[str, Any] | None,
    supported: set[str] | frozenset[str],
    *,
    surface: str,
) -> None:
    """THE renderer-entry gate: refuse when a constraint cannot be honoured.

    Every surface that renders for a person calls this with the constraint
    kinds it actually implements, before any model sees the content. Under
    ``people.strict`` (the default) an unhonourable constraint raises
    :class:`UnsupportedConstraintError`; with ``people.strict: false`` the
    render proceeds and the lenient path is logged — the documented rollback,
    never a silent one.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    missing = unsupported_constraints(profile, supported)
    if not missing:
        return
    if not people_strict_enabled():
        warn_lenient(f"{surface}.safety_constraints",
                     "rendering despite constraints the renderer cannot honour")
        return
    raise UnsupportedConstraintError(surface, missing)


def _strip_pii(obj: Any) -> Any:
    """Recursively drop any dict key whose name matches the denylist."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for key, value in obj.items():
            if _key_has_pii(key):
                continue
            out[key] = _strip_pii(value)
        return out
    if isinstance(obj, list):
        return [_strip_pii(v) for v in obj]
    return obj


def _normalize_legacy_cognitive(cog_raw: Any) -> dict[str, Any]:
    """Coerce legacy ``persons.cognitive`` shapes into CognitiveProfile-compatible.

    Legacy shape (pre-2026-05-01): free-form dict with keys like
    ``learning_style``, ``attention_span``, ``pet_peeves``, ``expertise_level``.
    The new shape adds ``sliders`` + ``relation_archetype``.
    Missing keys default; extras are dropped via the model's strict schema.
    """
    if not isinstance(cog_raw, dict):
        return {}
    return {
        # learning_style is deliberately NOT carried over (withdrawn, see
        # CognitiveProfile); the stored key stays in the column.
        "attention_span": cog_raw.get("attention_span"),
        "avoid_structural": cog_raw.get("pet_peeves") or cog_raw.get("avoid_structural") or [],
        # Pass through new keys when present.
        "sliders": cog_raw.get("sliders") or {},
        "relation_archetype": cog_raw.get("relation_archetype") or "unknown",
        "formality_baseline": cog_raw.get("formality_baseline"),
        "format_preferences": cog_raw.get("format_preferences") or [],
        "jargon_tolerance": cog_raw.get("jargon_tolerance"),
        "decision_style": cog_raw.get("decision_style"),
        "topic_interests": cog_raw.get("topic_interests") or [],
        "knowledge_areas": cog_raw.get("knowledge_areas") or [],
        "weaknesses": cog_raw.get("weaknesses") or [],
        "value_usage": cog_raw.get("value_usage") or {},
        # Scrubbed HERE, on the read path, not trusted from storage: the
        # column is schemaless JSON that several writers touch.
        "safety_constraints": _scrub_safety_constraints(
            cog_raw.get("safety_constraints")
        ),
        # profession / function / seniority are deliberately NOT carried over:
        # they leave the projection (see CognitiveProfile). The stored keys stay
        # in the column and are read straight from `persons.cognitive` by the
        # People page and by the survey scorer.
        # Provenance is read here to DERIVE slider_confidence; it is not a model
        # field, so pydantic drops the raw map after the derivation below.
        "slider_provenance": cog_raw.get("slider_provenance") or {},
    }


def slider(source: Any, axis: str, default: int = 3) -> int:
    """Read ONE axis by name. The single typed way in.

    Every wrong-axis defect in this codebase was a string literal handed to
    an untyped ``.get()``: ``info_depth`` (never existed, killed the depth
    lever for the life of the module), ``information_depth`` read where
    ``jargon`` was meant, ``.sliders`` read off a preset that has no such
    key. A ``.get()`` cannot tell a typo from a legitimate absence — it
    returns the default for both, which is exactly why those three ran
    undetected.

    This one refuses an axis that is not in ``SLIDER_NAMES``. A typo is a
    ValueError at the call site instead of a plausible default three stages
    downstream. The AST guard in tests/peer/test_axis_literal_scanner.py
    catches the same class statically; this catches what reaches runtime by
    a path the scanner cannot see.

    ``source`` may be a firewalled profile (``{"sliders": {...}}``) or a
    bare slider dict — both shapes are passed around today.

    Validation delegates to ``axis_registry.axis()``, so the accessor and
    the registry cannot disagree about what an axis is.
    """
    from okuro.peer.axis_registry import axis as _axis_entry

    _axis_entry(axis)  # raises ValueError on an unknown id
    if not isinstance(source, dict):
        return default
    sliders = source.get("sliders") if isinstance(source.get("sliders"), dict) else source
    value = sliders.get(axis)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return int(value) if 1 <= value <= 5 else default


def slider_json_schema_properties() -> dict[str, dict[str, Any]]:
    """JSON-Schema properties for every canonical axis, generated.

    The MCP contract for ``person_update_sliders`` hand-listed eight axes
    while the function validated seventeen. The nine newer ones worked and
    were invisible — which is precisely why they sat at zero coverage
    across every real person: no agent could discover them.

    Generated from ``SLIDER_NAMES`` + ``SLIDER_LABELS`` so an appended axis
    reaches the contract by construction. Hand-maintained mirrors of this
    vocabulary drift; this one cannot.

    Lists the prohibited axes too, on purpose: this is a write path
    (:data:`PROHIBITED_AXIS_WRITE_PATHS`), not a reader.
    """
    props: dict[str, dict[str, Any]] = {}
    for axis in SLIDER_NAMES:
        low, high = SLIDER_LABELS.get(axis, ("low", "high"))
        props[axis] = {
            "type": "integer",
            "minimum": 1,
            "maximum": 5,
            "description": f"1={low}, 5={high}",
        }
    return props


# Below this, an axis is a prior rather than an observation. Matches the
# threshold person_lens has always used for its "unconfirmed axes" list.
PRIOR_CONFIDENCE_THRESHOLD = 0.6

# SOFT decay (D-PM3). A profile is a claim about a person, and people change
# jobs, seniority and subject matter. An axis nobody has re-confirmed in a
# year is not wrong — it is UNVERIFIED, and the honest response is to trust
# it less, not to delete it. Over-retention is the measured failure mode of
# every profile store; silent deletion is the failure mode of the systems
# built to fix that, and it is worse, because the person cannot see what was
# lost. So: multiply, floor, never remove.
DECAY_AFTER_DAYS = 365
DECAY_FACTOR = 0.7
DECAY_FLOOR = 0.3


def decay_confidence(
    confidence: float, last_confirmed_at: Any, now: Any = None
) -> float:
    """Discount a confidence that has gone unconfirmed past the window.

    Returns ``confidence`` unchanged when it is fresh, when the timestamp is
    missing or unparseable (absence of evidence about age is not evidence of
    staleness), or when it already sits at or below the floor.
    """
    from datetime import datetime, timezone

    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        return 0.0
    if confidence <= DECAY_FLOOR or not last_confirmed_at:
        return float(confidence)
    try:
        stamp = last_confirmed_at
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return float(confidence)
    current = now or datetime.now(timezone.utc)
    if getattr(current, "tzinfo", None) is None:
        current = current.replace(tzinfo=timezone.utc)
    if (current - stamp).days < DECAY_AFTER_DAYS:
        return float(confidence)
    return max(DECAY_FLOOR, float(confidence) * DECAY_FACTOR)


def _ledger_confidence(db: Any, person_id: str) -> dict[str, tuple[float, Any]]:
    """``{axis: (confidence, last_confirmed_at)}`` from person_sources.

    person_sources is meant to be THE provenance ledger, and until now no
    generation path read it for anything — it recorded who claimed what and
    then no decision ever consulted it. This is the read side: per-axis rows
    (migration 123) carry both the confidence a source was trusted with and
    when it last said so, which is exactly what a decay policy needs.

    Never raises: a missing column on an un-migrated DB must not break the
    firewall, whose whole contract is that it cannot fail a translation.
    """
    try:
        rows = db.fetchall(
            "SELECT axis, confidence, created_at FROM person_sources "
            "WHERE person_id = ? AND applied = 1 AND axis IS NOT NULL "
            "AND field_path = 'cognitive.sliders' "
            "ORDER BY created_at ASC, rowid ASC",
            (person_id,),
        )
    except Exception:  # noqa: BLE001 — un-migrated DB, or no table at all
        return {}
    out: dict[str, tuple[float, Any]] = {}
    for row in rows or []:
        try:
            out[row["axis"]] = (float(row["confidence"]), row["created_at"])
        except (TypeError, ValueError, KeyError):
            continue
    return out


def prompt_axes(axis_map: dict[str, Any]) -> dict[str, Any]:
    """The entries of an axis-keyed map a prompt may carry.

    Drops every axis the registry marks ``usage='prohibited'`` (today
    risk_framing and certainty): kept in stored rows for back-compat, but
    they "must NOT drive output", and a projection that walks every axis
    into text used to hand both to every translate and resonance prompt.

    Every function that ITERATES axes into model-bound text goes through
    here — the slider line, and the "unconfirmed axes" line of person_lens
    and engagement_resolve. tests/peer/test_seam_contract.py counts such a
    walk as reading every axis it walks and derives what survives this
    filter by calling it, so a projection that skips it fails there.

    Deliberately NOT behind people.strict: a registry prohibition is a
    contract, not a behaviour change to roll back.
    """
    banned = prohibited_axes()
    return {axis: value for axis, value in axis_map.items() if axis not in banned}


# WHERE A PROHIBITED AXIS MAY STILL APPEAR — the write paths, and only those.
# risk_framing and certainty stay in stored rows for back-compat, so the two
# surfaces that SET sliders keep listing them: a stored value stays visible and
# settable where it is written, instead of becoming a value nobody can see or
# clear. Neither renders a profile for anyone; every reader goes through
# prompt_axes. tests/peer/test_prohibited_axes_outside_prompts.py pins this
# list, its reason, and that no other function walks the full axis vocabulary
# unfiltered.
PROHIBITED_AXIS_WRITE_PATHS: dict[str, str] = {
    "okuro.peer.cognitive_profile.slider_json_schema_properties":
        "the person_update_sliders MCP input schema — the back-compat write "
        "path the registry keeps both axes for",
    "okuro.orchestrator.api.people.get_slider_meta":
        "the People-page slider panel — it writes through person_update_sliders, "
        "so a stored value stays visible and correctable",
}


def format_sliders_for_prompt(profile: dict[str, Any]) -> str:
    """Render a firewalled profile's sliders as one prompt-ready string.

    THE point of this function: an axis nobody ever measured must not read
    like a value the person chose. Five call sites independently emitted
    ``f"{k}={v}/5"``, so `slider_confidence` — the only signal separating
    an observation from a manufactured neutral — reached person_lens and
    nothing else. Priors travelled into every translate, prism, delivery
    and resonance prompt wearing the costume of facts.

    Under ``people.strict`` an axis whose confidence is below
    :data:`PRIOR_CONFIDENCE_THRESHOLD` is marked ``(prior)``. A profile
    with no ``slider_confidence`` (a group aggregate, a legacy row) is
    rendered unannotated — absence of the signal is not evidence against
    an axis.

    Prohibited axes never appear, on either path (:func:`prompt_axes`).

    Returns "" when there are no sliders, so callers can test truthiness.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    sliders = profile.get("sliders") if isinstance(profile, dict) else None
    if not isinstance(sliders, dict):
        return ""
    sliders = prompt_axes(sliders)
    if not sliders:
        return ""

    if not people_strict_enabled():
        warn_lenient(
            "cognitive_profile.format_sliders_for_prompt",
            "priors enter prompts unlabelled, indistinguishable from observations",
        )
        return ", ".join(f"{k}={v}/5" for k, v in sliders.items())

    conf = profile.get("slider_confidence")
    conf = conf if isinstance(conf, dict) else {}
    bits: list[str] = []
    for axis, value in sliders.items():
        rating = conf.get(axis)
        is_prior = isinstance(rating, (int, float)) and rating < PRIOR_CONFIDENCE_THRESHOLD
        bits.append(f"{axis}={value}/5 (prior)" if is_prior else f"{axis}={value}/5")
    return ", ".join(bits)


def _resolve_lens(cog_raw: dict[str, Any], lens_key: str | None) -> dict[str, int]:
    """Slider overrides for one context, from the person's lens sets.

    A person is not one shape in every room: the same CTO wants depth from
    engineering and altitude on a board seat. Context-scoped sets express
    that — ``cognitive.lenses.<lens_key>`` holds only the axes that DIFFER
    in that context, layered over the base vector.

    ``lens_key`` is any context id: a company id, a project slug, a target
    group. The legacy ``cognitive.overlays.<company_id>`` map is read as a
    lens under the same key, so the one orphaned consumer keeps working and
    old rows need no migration.

    Returns ``{}`` for no key, an unknown key, or a malformed set.
    """
    if not lens_key or not isinstance(cog_raw, dict):
        return {}
    merged: dict[str, int] = {}
    # overlays first, so a lens set written under the new name wins.
    for bucket in ("overlays", "lenses"):
        entries = cog_raw.get(bucket)
        if not isinstance(entries, dict):
            continue
        overrides = entries.get(lens_key)
        if not isinstance(overrides, dict):
            continue
        for axis, value in overrides.items():
            if axis in SLIDER_NAMES and isinstance(value, int) \
                    and not isinstance(value, bool) and 1 <= value <= 5:
                merged[axis] = value
    return merged


def cognitive_profile_for_llm(
    person_id: str, lens_key: str | None = None
) -> dict[str, Any]:
    """Return the ANONYMIZED cognitive profile for ``person_id``.

    THIS is the only function any LLM-bound prompt builder may call to
    read a recipient. Returns sliders + format prefs + jargon tolerance +
    decision style + relation archetype + topic interests — never name,
    org, contact, free-text relation, or notes.

    Returns ``{}`` when the person is missing or has no cognitive data.
    Raises nothing — the firewall must never crash a translation path.
    """
    try:
        from okuro.db import get_db

        db = get_db()
        row = db.fetchone(
            "SELECT cognitive, communication, role FROM persons "
            "WHERE id = ? AND active = 1",
            (person_id,),
        )
        if not row:
            return {}

        cog_raw = row["cognitive"]
        if isinstance(cog_raw, str) and cog_raw:
            try:
                cog_raw = json.loads(cog_raw)
            except json.JSONDecodeError:
                cog_raw = {}

        comm_raw = row["communication"]
        if isinstance(comm_raw, str) and comm_raw:
            try:
                comm_raw = json.loads(comm_raw)
            except json.JSONDecodeError:
                comm_raw = {}

        normalized = _normalize_legacy_cognitive(cog_raw)
        # Pull format / decision / jargon from the communication column too —
        # these are cognitive-shape, not identity, but historically lived under
        # ``communication``. Safe to surface to the LLM.
        if isinstance(comm_raw, dict):
            if not normalized.get("format_preferences") and comm_raw.get("format_preferences"):
                normalized["format_preferences"] = comm_raw["format_preferences"]
            if not normalized.get("decision_style") and comm_raw.get("decision_style"):
                normalized["decision_style"] = comm_raw["decision_style"]
            if not normalized.get("formality_baseline") and comm_raw.get("formality"):
                normalized["formality_baseline"] = comm_raw["formality"]

        # Seed sliders from role default if the row didn't store them yet.
        # Role itself is generic ("CEO" — not identifying) but we don't
        # ship it; we ship the SLIDER VECTOR derived from it.
        role_seeded = False
        if not normalized.get("sliders"):
            normalized["sliders"] = role_default_sliders(row["role"])
            role_seeded = True

        # Context-scoped lens, layered over the base vector.
        #
        # Resolved HERE rather than by the caller, because the lens MAP must
        # never leave this function: its keys are company ids and project
        # slugs, so shipping the map would tell the LLM which organisations
        # the person is affiliated with — precisely the identity the rest of
        # this firewall exists to withhold. Only the merged VALUES travel.
        #
        # crm.engagement_resolve used to do this itself by re-reading
        # persons.cognitive raw, which was a second read path around the
        # firewall and the only consumer of a field nothing ever wrote.
        lens = _resolve_lens(cog_raw if isinstance(cog_raw, dict) else {}, lens_key)
        if lens:
            normalized["sliders"] = {**(normalized.get("sliders") or {}), **lens}
            # A lens value is a deliberate statement about this context, so
            # it is an observation, not a prior — recorded after the
            # confidence loop below via `lens_axes`.
        lens_axes = set(lens)

        # Derive per-axis confidence over the PROJECTED axis set, not the
        # stored one. The Pydantic gate below manufactures a neutral 3 for
        # every axis the row does not carry; iterating only the stored keys
        # left those manufactured neutrals with no confidence entry at all,
        # so person_lens could not name them — and a partially profiled
        # person looked MORE confident than an unprofiled one. More data
        # made the honesty signal worse.
        #
        # Rules, in order:
        #   role-seeded row      -> every axis is a prior (0.4)
        #   stored provenance    -> its recorded confidence
        #   stored, no provenance-> UNRATED (the legacy carve-out: these are
        #                           real user-set values from before the
        #                           ledger existed; flagging them would be a
        #                           false accusation)
        #   not stored at all    -> 0.4, because Pydantic is about to invent
        #                           a value for it
        from okuro.peer.flags import people_strict_enabled, warn_lenient

        prov = normalized.get("slider_provenance") or {}
        stored_axes = set(normalized.get("sliders") or {})
        # The ledger is the preferred source: it covers every write path and
        # carries WHEN a source last said so, which the inline
        # slider_provenance map cannot (it is last-write-wins with no age).
        ledger = _ledger_confidence(db, person_id)
        confidence: dict[str, float] = {}

        if people_strict_enabled():
            axes_to_rate: tuple[str, ...] | set[str] = SLIDER_NAMES
        else:
            warn_lenient(
                "cognitive_profile.slider_confidence",
                "rating only stored axes, so manufactured neutrals stay unflagged",
            )
            axes_to_rate = stored_axes

        for axis in axes_to_rate:
            if axis in lens_axes:
                # Someone set this axis FOR THIS CONTEXT. That is a
                # deliberate statement, not a role prior — even on a person
                # whose base vector is entirely role-seeded.
                confidence[axis] = 1.0
            elif role_seeded:
                confidence[axis] = 0.4
            elif axis in ledger:
                rated, confirmed_at = ledger[axis]
                confidence[axis] = decay_confidence(rated, confirmed_at)
            elif isinstance(prov.get(axis), dict) and "confidence" in prov[axis]:
                try:
                    confidence[axis] = decay_confidence(
                        float(prov[axis]["confidence"]), prov[axis].get("updated_at")
                    )
                except (TypeError, ValueError):
                    pass
            elif axis not in stored_axes:
                confidence[axis] = 0.4
        if confidence:
            normalized["slider_confidence"] = confidence

        profile = CognitiveProfile(**normalized).model_dump(exclude_none=True)
        return _strip_pii(profile)

    except Exception:
        # PII firewall must never break translate. On any error: empty
        # profile → bridge gets a generic prompt, no leak.
        return {}


# ── the render stamp — WHICH profile shaped an output ──────────────────────
#
# Change a slider and last month's deck becomes unexplainable: nothing kept a
# record of the profile that shaped it. So every render carries two
# fingerprints of what it consumed, computed HERE and nowhere else — the one
# renderer that had its own (peer/delivery/outline.py) fingerprinted only the
# axis vocabulary, and nothing read it.


def _digest(obj: Any) -> str:
    """sha256 of canonical JSON.

    NOT builtins.hash(): str hashing is salted per process (PYTHONHASHSEED),
    so that value would differ between two runs of the same code — the
    opposite of a fingerprint.
    """
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _vocabulary_version() -> str:
    """``axes-<n>-<digest>`` — the exact string deliveries recorded before the
    values were added, so old and new stamps still compare on vocabulary."""
    ids = axis_ids()
    digest = hashlib.sha256("\n".join(ids).encode()).hexdigest()[:8]
    return f"axes-{len(ids)}-{digest}"


def profile_stamp(consumed: Any) -> dict[str, str]:
    """``{profile_version, profile_hash}`` for the firewalled value a render consumed.

    ``consumed`` is exactly what the renderer read — a projection, a reader
    view, a group audience — or a list of them, one per reader.

    * ``profile_version`` fingerprints the PERSON: the axis vocabulary in
      force plus the projected values (the :class:`CognitiveProfile` fields)
      and nothing else. The same person therefore carries the same version on
      every surface and for every document, until their profile changes.
      Shape: ``axes-<n>-<vocabulary>.<values>``.
    * ``profile_hash`` is the sha256 of the WHOLE consumed value, per-call
      extras included — a reader view's topics depend on the document — so it
      answers "did this render see exactly what that one saw".

    A fingerprint is not a read: it consumes no field, it only records which
    ones were there. tests/peer/_seam_graph.py treats this body as opaque and
    instead requires every render surface to call it on the people-typed
    value it consumed.
    """
    readers = consumed if isinstance(consumed, list) else [consumed]
    fields = set(CognitiveProfile.model_fields)
    values = [{k: r[k] for k in sorted(fields & set(r))} if isinstance(r, dict) else r
              for r in readers]
    return {
        "profile_version": f"{_vocabulary_version()}.{_digest(values)[:12]}",
        "profile_hash": _digest(readers),
    }


def combine_profile_stamps(stamps: list[dict[str, str]]) -> dict[str, str]:
    """One stamp for a render that several readers shaped (a composite deck).

    One reader: that reader's stamp, unchanged, so a deck for one person
    carries the version a translation for them carries. Several: each field
    digests the readers' own, in reader order. A reader stamped ``""`` (a
    profile cached before the stamp existed) stays in the digest, so a
    composite never claims to account for a reader it cannot.
    """
    if len(stamps) == 1:
        return {"profile_version": stamps[0].get("profile_version") or "",
                "profile_hash": stamps[0].get("profile_hash") or ""}
    if not stamps:
        return {"profile_version": "", "profile_hash": ""}
    versions = [s.get("profile_version") or "" for s in stamps]
    return {
        "profile_version": f"{_vocabulary_version()}.{_digest(versions)[:12]}",
        "profile_hash": _digest([s.get("profile_hash") or "" for s in stamps]),
    }


# ── knowledge provenance — HOW each knowledge value was obtained ───────────
#
# The projection above says WHAT a person knows. A reader of it cannot tell a
# survey answer from a PDF guess from a job-title preset, and expertise
# reversal punishes a wrong "expert" far more than a wrong "novice". So the
# basis travels next to the value, derived from the ledger's source_type —
# never asserted by a caller.

BASIS_BY_SOURCE: dict[str, str] = {
    "negotiated": "measured",        # T3 — survived a blind check
    "questionnaire": "self-reported",
    "pdf": "extracted", "eml": "extracted", "notes": "extracted",
    "web": "extracted", "url": "extracted",
    "preset": "assumed", "manual": "assumed", "inferred": "assumed",
}
# T0's ceiling (peer.sources.SOURCE_TIERS["preset"]): an assumption is never
# worth more than this, whatever number its writer recorded.
ASSUMED_CONFIDENCE_CEILING = 0.3
# The closed set a level may take. A free-text level would be a phrase channel
# into every prompt, the same reason safety_constraints is typed.
_EXPERTISE_LEVELS = frozenset({"expert", "working", "variable"})
_KNOWLEDGE_FIELDS = ("knowledge_areas", "weaknesses", "expertise_level")


def knowledge_provenance_for_llm(person_id: str) -> dict[str, Any]:
    """Per knowledge field: its basis and confidence. The firewall's second read.

    Returns ``{"knowledge_areas": {"basis", "confidence"}, "weaknesses": {...},
    "expertise_level": {"basis", "confidence", "levels": {domain: level}}}`` —
    each key present only when the person carries that field. ``{}`` on miss.
    Never raises, same contract as :func:`cognitive_profile_for_llm`.

    ``expertise_level`` is NOT in the projection (it is not a CognitiveProfile
    field). It is read here, typed to its closed level set and key-filtered,
    and it is ALWAYS ``assumed``: no writer of it asks the person. The preset
    writes it from a job title, and the file extractor used to be shown the
    stored snapshot and repeat it — measured 2026-09-22, one of the two persons
    whose latest expertise_level row is a PDF extraction carries the preset's
    three domains and levels verbatim plus one new key. A position prior
    re-recorded by an extractor is still a position prior, so the owner ruled it
    out of the extractor entirely (2026-09-23, peer.extract._NEVER_EXTRACTED).
    Position-derived expertise stays, and stays an assumption: the rows already
    written keep working, at T0, and nothing new launders one upward.

    A value with no ledger row at all is ``assumed``: nothing says where it
    came from, and "someone typed it" is T0.
    """
    try:
        from okuro.db import get_db

        db = get_db()
        row = db.fetchone(
            "SELECT cognitive FROM persons WHERE id = ? AND active = 1", (person_id,))
        if not row:
            return {}
        cog = row["cognitive"]
        if isinstance(cog, str):
            try:
                cog = json.loads(cog) if cog else {}
            except json.JSONDecodeError:
                cog = {}
        if not isinstance(cog, dict):
            return {}

        latest: dict[str, tuple[str, float, Any]] = {}
        try:
            rows = db.fetchall(
                "SELECT field_path, source_type, confidence, created_at FROM person_sources "
                "WHERE person_id = ? AND applied = 1 AND field_path IN (?, ?, ?) "
                "ORDER BY created_at ASC, rowid ASC",
                (person_id, *(f"cognitive.{f}" for f in _KNOWLEDGE_FIELDS)),
            )
        except Exception:  # noqa: BLE001 — un-migrated DB: no ledger, all assumed
            rows = []
        for r in rows or []:
            try:
                latest[r["field_path"].split(".", 1)[1]] = (
                    r["source_type"], float(r["confidence"]), r["created_at"])
            except (TypeError, ValueError, KeyError, IndexError):
                continue

        def rated(field: str, basis: str | None = None) -> dict[str, Any]:
            source, conf, at = latest.get(field, (None, ASSUMED_CONFIDENCE_CEILING, None))
            basis = basis or BASIS_BY_SOURCE.get(source or "", "assumed")
            value = decay_confidence(conf, at)
            if basis == "assumed":
                value = min(value, ASSUMED_CONFIDENCE_CEILING)
            return {"basis": basis, "confidence": round(value, 3)}

        out: dict[str, Any] = {}
        for field in ("knowledge_areas", "weaknesses"):
            if isinstance(cog.get(field), list) and cog[field]:
                out[field] = rated(field)
        raw_levels = cog.get("expertise_level")
        if isinstance(raw_levels, dict):
            levels = _strip_pii({
                str(k).strip(): v for k, v in raw_levels.items()
                if isinstance(k, str) and k.strip() and v in _EXPERTISE_LEVELS
            })
            if levels:
                out["expertise_level"] = {**rated("expertise_level", "assumed"), "levels": levels}
        return out
    except Exception:
        return {}


# The only keys a channel may contribute to a prompt, and the only
# role-requirement fields. Everything else in a resolution names someone.
CHANNEL_OPS_KEYS = frozenset({"language", "register", "container", "role_requirements", "sender"})
CHANNEL_ROLE_FIELDS = ("decides", "information_need", "format")


def channel_ops_for_llm(channel_id: str) -> dict[str, Any]:
    """The firewall's third read: what a CHANNEL may tell a model.

    ``peer.channels.channel_resolve`` names the sender, the recipient, their
    companies, the purpose and the brand — none of which may reach a prompt.
    This keeps exactly the values that are enumerated or come from code
    vocabulary, each re-checked against its vocabulary HERE rather than
    trusted from the resolution:

      language          a language tag matching channels.LANGUAGE_RE
      register          one of channels.REGISTERS
      container         one of comm_needs.MODALITIES
      role_requirements decides / information_need / format, looked up in
                        channels.ROLE_REQUIREMENTS by the resolved key
      sender            the sender stance's line (W3b), looked up in
                        sender.SENDER_STANCE by the resolved key — never the
                        resolution's text

    Deliberately NOT shipped:
      * ``lens_key`` — a company id. Same reason as the lens map above: the
        caller passes it to ``cognitive_profile_for_llm`` and only the merged
        slider values travel.
      * the role class itself ("investor", "board"), on either side — a role
        LABEL invites a persona (Q5, 2026-09-23); the requirement and the
        stance travel as constraints.
      * ``cadence`` and ``rights_note`` — about the relationship, not about
        this text; the owner sees them on the resolution card.

    Same two invariants as the profile: never raises, ``{}`` on miss.
    """
    try:
        from okuro.peer.channels import LANGUAGE_RE, REGISTERS, ROLE_REQUIREMENTS, channel_resolve
        from okuro.peer.comm_needs import MODALITIES
        from okuro.peer.sender import SENDER_STANCE

        res = channel_resolve(channel_id)
        ops: dict[str, Any] = {}
        lang = res.get("language")
        if isinstance(lang, str) and LANGUAGE_RE.fullmatch(lang):
            ops["language"] = lang
        if res.get("register") in REGISTERS:
            ops["register"] = res["register"]
        container = (res.get("modality") or {}).get("container")
        if container in MODALITIES:
            ops["container"] = container
        key = (res.get("role_requirements") or {}).get("role_class")
        if key in ROLE_REQUIREMENTS:
            ops["role_requirements"] = {f: ROLE_REQUIREMENTS[key][f] for f in CHANNEL_ROLE_FIELDS}
        stance_key = (res.get("sender_stance") or {}).get("role_class")
        stance = SENDER_STANCE.get(stance_key) if isinstance(stance_key, str) else None
        if stance:
            ops["sender"] = stance["line"]
        return ops
    except Exception:
        return {}


PROFILE_OPS_KEYS = frozenset({"ops", "fixed", "max_words"})


def _is_fixed_line(line: str) -> bool:
    """A practical line is a registry template, its ``{lang}`` (if any) filled
    with a tag that fullmatches the language pattern — nothing else."""
    from okuro.peer.profile_v2 import registry as R

    for template in R.all_fixed_texts():
        if "{lang}" not in template:
            if line == template:
                return True
            continue
        head, tail = template.split("{lang}", 1)
        if line.startswith(head) and line.endswith(tail) and len(line) > len(head) + len(tail):
            if R.LANGUAGE_PATTERN.fullmatch(line[len(head):len(line) - len(tail)]):
                return True
    return False


def profile_ops_for_values(
    values: dict[str, Any],
    practical: dict[str, Any],
    allow: dict | None = None,
    *,
    capped: bool = True,
) -> dict[str, Any]:
    """Profile v2 operations for a set of VALUES — the pure core of the
    fourth firewall read, so General mode (1→n, values merged across members
    in op space) passes the same gate as one person.

    ``values`` = {slider_key: int|None}; ``practical`` = {practical_key:
    value}; ``allow`` = select.allowlist() rows (read from the DB when None).
    Returns ``{"ops": [{key, instruction}], "fixed": [{key, instruction}],
    "max_words": int|None}``:

      ops        the slider instructions that apply (peer.profile_v2.select:
                 value not 3/unset, pole active AND current in the L1
                 allowlist, rank by |v−3| then group, cap 6) — each string is
                 re-checked HERE to be one of that slider's registry texts
      fixed      access needs, language, address form, length — closed-enum
                 registry text; the only variable is a language tag that
                 fullmatches the registry pattern
      max_words  the main-text budget from ``length``

    ``capped=False`` returns every active instruction in rank order, uncapped:
    the compiler drops the ones a source gives nothing to act on, then caps
    (V2 review m3). Same verbatim checks either way.

    Unknown keys and out-of-range values produce no text. Never raises: on
    any error the result is empty, never partial free text.
    """
    empty: dict[str, Any] = {"ops": [], "fixed": [], "max_words": None}
    try:
        from okuro.peer.profile_v2 import registry as R
        from okuro.peer.profile_v2 import select as S

        values = values if isinstance(values, dict) else {}
        practical = practical if isinstance(practical, dict) else {}
        sel = S.select_ops(values, S.allowlist() if allow is None else allow,
                           cap=S.CAP if capped else None)
        ops = [{"key": o["key"], "instruction": o["instruction"]}
               for o in S.applied_ops(sel)
               if o.get("key") in R.SLIDER_BY_KEY
               and o.get("instruction") in R.slider_spec(o["key"]).instructions.values()]
        fixed = [{"key": f["key"], "instruction": f["instruction"]}
                 for f in S.fixed_lines(practical)
                 if f.get("key") in R.FIXED_LINE_KEYS
                 and isinstance(f.get("instruction"), str) and _is_fixed_line(f["instruction"])]
        budget = S.max_words(practical)
        if budget not in R.LENGTH_MAX_WORDS.values():
            budget = None
        return {"ops": ops, "fixed": fixed, "max_words": budget}
    except Exception:
        return empty


def profile_ops_for_llm(person_id: str, lens: str = "all", *,
                        capped: bool = True) -> dict[str, Any]:
    """The firewall's fourth read: Cognitive Profile v2 as OPERATIONS.

    The person's stored values for (person, lens) — 'all' with the hat on top,
    a removed hat ignored — through :func:`profile_ops_for_values`. Same
    return shape.

    Never shipped: values, sources, confidences, writers, the lens (an
    affiliation id names a company relationship), names, orgs, any v1 number.
    No sender block either — that is the caller's rule (contract §5).

    Same two invariants as the projection: never raises, ``{}`` on miss.
    """
    try:
        from okuro.db import get_db
        from okuro.peer.profile_v2 import registry as R
        from okuro.peer.profile_v2 import select as S

        db = get_db()
        if not db.fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,)):
            return {}
        rows = S.merged_rows(person_id, lens or "all", db=db)
        return profile_ops_for_values(
            {k: r["value"] for k, r in rows.items() if k in R.SLIDER_BY_KEY},
            {k: r["value"] for k, r in rows.items() if k in R.PRACTICAL_KEYS},
            S.allowlist(db),
            capped=capped,
        )
    except Exception:
        return {}

def presentation_ops_for_values(practical: dict[str, Any]) -> list[dict[str, str]]:
    """The presentation lines for a set of practical values — ``[{key,
    instruction}]``, every string re-checked to be registry presentation
    text. For surfaces that can draw, play or lay out (decks, decision pages,
    an agent building one). NOT part of :func:`profile_ops_for_values`: the
    text translator writes words only and never receives these.
    Never raises; ``[]`` on any error."""
    try:
        from okuro.peer.profile_v2 import registry as R
        from okuro.peer.profile_v2 import select as S

        allowed = R.all_presentation_texts()
        return [{"key": "presentation", "instruction": line["instruction"]}
                for line in S.presentation_lines(practical if isinstance(practical, dict) else {})
                if line.get("instruction") in allowed]
    except Exception:
        return []


def presentation_ops_for_llm(person_id: str, lens: str = "all") -> list[dict[str, str]]:
    """The person's stored presentation (person, lens — 'all' with the hat on
    top, hold-out applied) as :func:`presentation_ops_for_values` lines.
    Never a value, source or writer. Never raises; ``[]`` on miss."""
    try:
        from okuro.db import get_db
        from okuro.peer.profile_v2 import select as S

        db = get_db()
        if not db.fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,)):
            return []
        rows = S.merged_rows(person_id, lens or "all", db=db)
        pres = rows.get("presentation")
        return presentation_ops_for_values({"presentation": pres["value"]} if pres else {})
    except Exception:
        return []


def reader_operations_for_llm(person_id: str, lens: str = "all") -> dict[str, Any]:
    """Every operation the person's v2 values ask for — uncapped and whatever
    the text translator's probe found — each with its guarantee.

    For a consumer that MEASURES its own effect per slider (prism's
    two-reader proof): the L1 allowlist says which instructions moved the
    TEXT translator beyond noise, which is no evidence about another
    renderer, so applying it here would decide the experiment before it
    runs. Everything else is :func:`profile_ops_for_llm`: the same merged
    rows (hold-out applied), the same verbatim registry texts, the same
    fixed lines, the same firewall — never values, sources, writers, names.

    Returns ``{"ops": [{key, instruction, guarantee}], "fixed": [...],
    "max_words": int|None}``. Never raises, ``{}`` on miss.
    """
    try:
        from okuro.db import get_db
        from okuro.peer.profile_v2 import registry as R
        from okuro.peer.profile_v2 import select as S

        db = get_db()
        if not db.fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,)):
            return {}
        rows = S.merged_rows(person_id, lens or "all", db=db)
        values = {k: r["value"] for k, r in rows.items() if k in R.SLIDER_BY_KEY}
        ops = []
        for spec in R.SLIDERS:
            v = values.get(spec.key)
            if isinstance(v, bool) or not isinstance(v, int) or v == 3 or not 1 <= v <= 5:
                continue
            text = R.instruction_for(spec.key, v)
            if text in spec.instructions.values():
                ops.append({"key": spec.key, "instruction": text, "guarantee": spec.guarantee or ""})
        practical = profile_ops_for_values(
            {}, {k: r["value"] for k, r in rows.items() if k in R.PRACTICAL_KEYS}, {})
        return {"ops": ops, "fixed": practical["fixed"], "max_words": practical["max_words"]}
    except Exception:
        return {}

__all__ = [
    "SLIDER_NAMES",
    "SLIDER_LABELS",
    "PROHIBITED_AXIS_WRITE_PATHS",
    "ROLE_DEFAULT_SLIDERS",
    "RELATION_ARCHETYPES",
    "Sliders",
    "CognitiveProfile",
    "channel_ops_for_llm",
    "cognitive_profile_for_llm",
    "combine_profile_stamps",
    "knowledge_provenance_for_llm",
    "profile_ops_for_llm",
    "profile_ops_for_values",
    "presentation_ops_for_llm",
    "presentation_ops_for_values",
    "profile_stamp",
    "reader_operations_for_llm",
    "resolve_role_key",
    "role_default_sliders",
]
