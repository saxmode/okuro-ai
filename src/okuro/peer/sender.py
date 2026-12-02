# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.sender — everything about the SENDER side. v1: P5 sender
#   symmetry (axes derived from the owner's global profile; blind check only).
#   v2: the sender STANCE an owner hat's role class gives a channel line, and
#   who the sender IS (the self-form's sender line and contact defaults).
# index: UNMEASURABLE_AXES | sender_format_preferences | sender_axes |
#   sender_block | SENDER_STANCE | stance_lines | stance_voices | sender_stance |
#   SENDER_GAPS | owner_hat_for | owner_sender
# AGENT_HEADER_END -->
"""The sender side of a translation, in two generations that do not mix.

v1 — AXES (``sender_axes`` / ``sender_block``). Derived from the owner's
GLOBAL profile, never per hat. Its only consumer is v1
``translate._compose_prompt``, which only the blind check still reaches (on
hold). The live v2 path has no sender block on purpose: the source already
carries the sender's shape (translate.py, the v2 docstring), and
tests/peer/test_profile_v2_compile.py pins "SENDER" out of the prompt.
Inference, not decided: ``sender_block`` retires when the blind check is
rebuilt on v2.

v2 — STANCE (``SENDER_STANCE`` / ``sender_stance``). PEOPLE-PORT W3b, owner
decision 2026-11-18 (memory b27442c3), wording APPROVED 2026-11-19 (memory
13c739b5): the OWNER hat's role class — or the channel's relation, which
outranks it — picks one protective line ("keep X", never "add X") that
travels as a channel line through ``cognitive_profile.channel_ops_for_llm``
into ``compile.compile_spec``. The lines are label-free: no role word reaches
a prompt (Q5). See ``sender_stance`` for the precedence.

The rest of this docstring is v1's.

``person_translate`` adapts FROM the user TO a recipient. The recipient was a
17-axis vector; the user was five free-text strings. Half of a translation
had coordinates and the other half had adjectives.

THE RULE THAT GOVERNS EVERY MAPPING BELOW: derive only what a field actually
evidences. An axis with no source stays UNMEASURED and surfaces as a prior —
inventing a sender value would reproduce, on the sender side, the exact
defect P1.2 fixed on the recipient side: a manufactured neutral carrying the
authority of an answer.

COMPUTED AT READ, NEVER PERSISTED. ``yu.profile.update_profile`` accepts any
path and any value with no validation, so a stored sender vector would have
no guard at all and would drift from the profile that justifies it. The
derivation is cheap and the profile is the source of truth.

THE NEUROTYPE LABEL NEVER REACHES THE MODEL. Naming a neurotype in a prompt
makes the model write a persona rather than apply a constraint, and measurably
degrades rewrite fidelity (Q1 schema research :95). It is a SOURCE for the
derivation here — "monotropic attention" is why ``pace`` is 1 — and it stops
at this module.
"""

from __future__ import annotations

from typing import Any

# Axes no field in the user profile evidences. Named rather than silently
# absent, so "why is the sender neutral on numeracy" has an answer that is not
# "somebody forgot".
UNMEASURABLE_AXES: frozenset[str] = frozenset({
    # Nothing in the profile speaks to comfort with figures or charts. The
    # honest move is to leave them unmeasured and let them read as priors.
    "numeracy",
    "graph_literacy",
    # The profile evidences the RATIONAL pole (evidence_over_assumptions) and
    # says nothing about intuition reliance. REI's two poles are orthogonal —
    # high rational does NOT imply low experiential — so deriving one from
    # the other would be an invention.
    "experiential",
    # Per-area, never one global number: expertise reversal is per-topic, and
    # a single sender jargon level would flatten "strong in architecture,
    # working on frontend" into a meaningless average.
    "jargon",
    # usage='prohibited' in the registry. Deriving them would revive axes the
    # registry deliberately retired.
    "certainty",
    "risk_framing",
})


def _rules(items: Any) -> list[str]:
    """Flatten a profile list that mixes bare strings and {rule, rationale}."""
    out: list[str] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("rule"), str):
            out.append(item["rule"])
    return out


def _dict(profile: Any, key: str) -> dict:
    val = profile.get(key) if isinstance(profile, dict) else None
    return val if isinstance(val, dict) else {}


def sender_format_preferences(profile: dict) -> list[str]:
    """The user's PREFERRED formats, as strings.

    ``communication.format_preferences`` is a dict of
    ``{preferred: [...], avoid: [...]}`` on the live profile, and was a plain
    list on older ones. The shipped prompt builder did
    ``', '.join(prefs or [])`` over it — which iterates a dict's KEYS, so
    every translate prompt carried the literal string ``"avoid, preferred"``
    as the sender's format preference. Measured, not inferred.

    The ``avoid`` list is deliberately NOT included: an avoid rendered as a
    preference is worse than no preference at all.
    """
    prefs = _dict(profile, "communication").get("format_preferences")
    if isinstance(prefs, list):
        return _rules(prefs) or [p for p in prefs if isinstance(p, str)]
    if isinstance(prefs, dict):
        return _rules(prefs.get("preferred"))
    return []


def sender_axes(profile: dict) -> dict[str, int]:
    """Derive the sender's axis vector. Never raises, never writes.

    Every entry cites the field that justifies it. An unrecognised value
    derives NOTHING for that axis rather than falling through to a neutral —
    a default here would be indistinguishable from a measurement.
    """
    if not isinstance(profile, dict):
        return {}

    comm = _dict(profile, "communication")
    decision = _dict(profile, "decision_style")
    cognitive = _dict(profile, "cognitive_style")

    axes: dict[str, int] = {}
    patterns = " ".join(_rules(comm.get("patterns"))).lower()
    implications = " ".join(_rules(cognitive.get("implications"))).lower()

    # format ← communication.format_preferences
    prefs = " ".join(sender_format_preferences(profile)).lower()
    if prefs:
        axes["format"] = 5 if ("bullet" in prefs or "table" in prefs) else 1

    # decision_framing ← decision_style.framing
    framing = str(decision.get("framing") or "").lower()
    if "recommendation" in framing:
        axes["decision_framing"] = 5
    elif "option" in framing:
        axes["decision_framing"] = 1

    # lead_with ← the communication rules themselves
    if "lead with answer" in patterns:
        axes["lead_with"] = 5
    elif "lead with context" in patterns:
        axes["lead_with"] = 1

    # density ← "needs short, focused communication blocks"
    if "short" in implications and "block" in implications:
        axes["density"] = 2

    # pace ← monotropic attention: one deep thread, not a parallel scan
    if "monotropic" in implications or "monotropic" in patterns:
        axes["pace"] = 1

    # need_for_cognition ← research_first AND evidence_over_assumptions.
    # BOTH, deliberately: wanting evidence is not the same as wanting the
    # full chain of reasoning, and only the pair evidences the pole.
    if decision.get("research_first") and decision.get("evidence_over_assumptions"):
        axes["need_for_cognition"] = 5

    # rational ← evidence_over_assumptions
    if decision.get("evidence_over_assumptions"):
        axes["rational"] = 5

    # construal ← abstraction, or the systems-thinker implication
    abstraction = str(cognitive.get("abstraction") or "").lower()
    if abstraction == "abstract" or "systems thinker" in implications:
        axes["construal"] = 5
    elif abstraction == "concrete":
        axes["construal"] = 1

    # time_horizon ← construal. Never asked directly; the registry says as
    # much ("derived from construal"), and asking it separately would invite
    # the two to disagree.
    if "construal" in axes:
        axes["time_horizon"] = axes["construal"]

    # information_depth ← response_length, pulled back by an explicit rule.
    # Registry polarity: 1 = detailed, 5 = high-level concept. "concise"
    # alone would say 5, but "a short vague answer is worse than a slightly
    # longer precise one" is a stated constraint, so concision stops at 4.
    length = str(comm.get("response_length") or "").lower()
    if length in ("concise", "short"):
        axes["information_depth"] = 4
    elif length in ("long", "thorough", "detailed"):
        axes["information_depth"] = 1

    # regulatory_focus ← decision_style.risk_tolerance
    risk = str(decision.get("risk_tolerance") or "").lower()
    axes["regulatory_focus"] = {"low": 1, "moderate": 3, "high": 5}.get(risk, 0)
    if not axes["regulatory_focus"]:
        del axes["regulatory_focus"]

    return {k: v for k, v in axes.items() if k not in UNMEASURABLE_AXES}


def sender_block(profile: dict) -> str:
    """The SENDER section of the translate prompt, in axis coordinates.

    Empty string when the profile evidences nothing — an empty heading tells
    the model there is a sender it knows nothing about, which is worse than
    silence.
    """
    axes = sender_axes(profile)
    prefs = sender_format_preferences(profile)
    comm = _dict(profile, "communication")

    lines: list[str] = []
    if comm.get("formality"):
        lines.append(f"- formality: {comm['formality']}")
    if comm.get("style"):
        lines.append(f"- style: {comm['style']}")
    if comm.get("response_length"):
        lines.append(f"- response length: {comm['response_length']}")
    if prefs:
        lines.append(f"- format preferences: {', '.join(prefs)}")
    if axes:
        rendered = ", ".join(f"{a} {axes[a]}/5" for a in sorted(axes))
        lines.append(f"- axes: {rendered}")
        unmeasured = sorted(UNMEASURABLE_AXES - {"certainty", "risk_framing"})
        lines.append(
            f"- not measured for the sender: {', '.join(unmeasured)} — treat "
            "as unknown, not as neutral."
        )
    if not lines:
        return ""
    return "\n".join(["## SENDER (the user)", *lines])


# ── v2: the sender stance (PEOPLE-PORT W3b) ─────────────────────────────────
#
# THE APPROVED WORDING (memory 13c739b5) — verbatim; editing a line is an
# owner decision AND a contract change (compile.contract_text lists every
# line, so every L1 allowlist row turns stale until the probe re-runs).
#
# Keys: every role class of the one catalog (crm.role_class_catalog) and every
# channels.ROLE_REQUIREMENTS key — tests/peer/test_sender_stance.py pins both.
# ``None`` is an explicit "no line defined", never a forgotten key.
# ``register`` is the default that fills ONLY a channel without a relation
# (Q3 B, channels._register); None = no default.
_GOVERNANCE_ASKS = ("Keep the sender's asks as requests or questions; do not turn them into "
                    "operational instructions.")
_DECISIONS = "Keep decisions the source states as decisions; do not soften them into suggestions."
_TECHNICAL = ("Keep technical decisions as decisions and technical terms exact, unless a reader "
              "instruction asks for plain terms.")

SENDER_STANCE: dict[str, dict[str, str | None] | None] = {
    "board": {"line": _GOVERNANCE_ASKS, "register": "formal"},
    "board_president": {"line": _GOVERNANCE_ASKS, "register": "formal"},
    "investor": {"line": "Keep the sender's asks as requests for information; do not turn them "
                         "into instructions.", "register": "formal"},
    "ceo": {"line": _DECISIONS, "register": None},
    "top_management": {"line": _DECISIONS, "register": None},
    "cto": {"line": _TECHNICAL, "register": None},
    "engineer": {"line": _TECHNICAL, "register": None},
    "client": {"line": "Keep the sender's requirements stated as requirements, not as wishes.",
               "register": None},
    "sales": {"line": "Keep the offer and the next step explicit.", "register": None},
    "designer": None,
    "marketer": None,
    "product_manager": None,
    "co_lead": None,
    "evaluator": None,
}


def stance_lines() -> tuple[str, ...]:
    """Every distinct stance line, in table order — the only text a channel's
    ``sender`` op may carry (the firewall and compile both check it)."""
    out: list[str] = []
    for entry in SENDER_STANCE.values():
        if entry and entry["line"] not in out:
            out.append(entry["line"])
    return tuple(out)


def stance_voices() -> dict[str, str | None]:
    """{role class: its line, or None} — what HATS shows per owner hat."""
    return {k: (v["line"] if v else None) for k, v in SENDER_STANCE.items()}


def sender_stance(owner_hat: dict, relation: dict | None,
                  capacity: str) -> tuple[dict[str, str | None] | None, str]:
    """(stance, why line) for a channel — the mirror of
    ``channels._role_requirements``, with ONE label map for both sides:

    1. a private capacity, or a private owner hat → none;
    2. the relation's ``label_a`` (the owner's end) found in
       ``channels._REQUIREMENT_BY_LABEL`` → that key: the relation is the
       channel's explicit context and outranks the hat's role class;
    3. else the owner hat's ``role_class``, when the table has it;
    4. else none.

    The stance is ``{role_class, line, register, via}``; ``line`` is None for
    a key whose entry is an explicit None ("none defined"). Only enums drive
    it (role_class, relation key, capacity, context) — never role text or
    notes (privacy model 6c6f0dc6). An unknown class is never echoed into
    the why line. Owner-facing; the model gets only ``line``, re-looked-up
    by key in ``cognitive_profile.channel_ops_for_llm``.
    """
    from okuro.peer.channels import _REQUIREMENT_BY_LABEL

    if capacity == "private":
        return None, "sender stance: none, private capacity"
    if (owner_hat or {}).get("context") == "private":
        return None, "sender stance: none, the owner hat is private"
    key, via = None, None
    if relation and relation.get("label_a") in _REQUIREMENT_BY_LABEL:
        key, via = _REQUIREMENT_BY_LABEL[relation["label_a"]], f"relation {relation['key']}"
    elif (owner_hat or {}).get("role_class") in SENDER_STANCE:
        key, via = owner_hat["role_class"], "your hat's role class"
    if key is None:
        if (owner_hat or {}).get("role_class"):
            return None, "sender stance: none, your hat's role class has no stance"
        return None, "sender stance: none (no role class on your hat, no governing relation)"
    entry = SENDER_STANCE[key]
    stance = {"role_class": key, "line": entry["line"] if entry else None,
              "register": entry["register"] if entry else None, "via": via}
    if not entry:
        return stance, f"sender stance: none defined for role class {key}, from {via}"
    return stance, f"sender stance: {key}, from {via}"


# ── v2: who the sender IS (the self-form's sender and Responsible line) ─────
#
# Owner decision 2026-11-29 (memory 6a3c4062, "you know who i am and what i
# do"): the self-form's names and contact come from what okuro already holds
# about the owner, never typed per form. Lead ruling the same day: {sender} is
# his full name only (it appears ~17 times in a form); his role and company go
# ONLY into {controller}, the "Responsible:" line, once. No new store:
#
#   name            user_profile identity.name (Settings › Identity, Name)
#   role, company   the owner hat ``owner_hat_for`` picks (owner_hats.role,
#                   companies.name; People › Hats). Never a role from one
#                   source and a company from another: with no hat, the
#                   profile's role (the You card's role line) and no company.
#   email           that hat's email (owner_hats.email, migration 294) — his
#                   WORK email for a work hat. Never the profile: identity
#                   renders into every agent bootstrap.
#
# A first name alone does not say who is responsible (nFADP Art. 19(2)(a)), so
# a one-word name is reported as a gap. The owner edits each value per form in
# the dialog; nothing here writes.

#: What ``owner_sender`` can report missing, for the dialog to say where to add it.
SENDER_GAPS: tuple[str, ...] = ("name", "hat", "role", "company", "email")


def owner_hat_for(person_id: str | None) -> tuple[dict | None, str]:
    """(owner hat, via) — the hat the owner speaks to ``person_id`` in:

    1. the owner hats of the person's ACTIVE channels (active hats only): the
       one hat, or the default hat when it is among several;
    2. else the default (primary) hat, when active;
    3. else the only active hat;
    4. else none.

    ``via`` says which rule picked it ("" for none). Reads only, through the
    record function (owner_hats.owner_hat_list): the hat is OWNER level.
    """
    from okuro.db import get_db
    from okuro.peer.owner_hats import owner_hat_list

    active = [h for h in owner_hat_list() if h["status"] == "active"]
    if person_id:
        on_channels = {r["owner_hat_id"] for r in get_db().fetchall(
            "SELECT owner_hat_id FROM person_channels WHERE person_id = ? AND status = 'active'",
            (person_id,))}
        hats = [h for h in active if h["id"] in on_channels]
        if len(hats) == 1:
            return hats[0], "your channel to this person"
        default = [h for h in hats if h["is_default"]]
        if default:
            return default[0], "your default hat, one of your channels to this person"
    default = [h for h in active if h["is_default"]]
    if default:
        return default[0], "your default hat"
    if len(active) == 1:
        return active[0], "your only hat"
    return None, ""


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def owner_sender(person_id: str | None = None) -> dict[str, Any]:
    """What the self-form's names and contact default to, for a form to
    ``person_id`` (None = a blank form): ``{sender, responsible, email, name,
    role, company, hat, via, missing}``. OWNER level (it carries his email).

    ``sender`` = his full name ({sender}); ``responsible`` = "<name>, <role>,
    <company>" over the parts okuro has (the controller line's person; "" with
    no name); ``email`` = the chosen hat's email or None; ``hat`` = {id, label,
    context} or None; ``missing`` ⊆ SENDER_GAPS, in that order. A private hat
    speaks as a private person: no role or company, and none is missing.
    Never raises for absent data, never writes.
    """
    from okuro.yu.profile import get_profile_raw

    try:
        identity = (get_profile_raw() or {}).get("identity") or {}
    except Exception:  # noqa: BLE001 — no profile is "nothing known", not an error
        identity = {}
    if not isinstance(identity, dict):
        identity = {}
    name = _text(identity.get("name"))

    hat, via = owner_hat_for(person_id)
    missing: list[str] = []
    if not name or len(name.split()) < 2:
        missing.append("name")
    role = company = None
    if hat is None:
        role = _text(identity.get("role")) or _text(identity.get("profession"))
        missing.append("hat")
    elif hat["context"] != "private":
        role, company = _text(hat.get("role")), _text(hat.get("company_name"))
        missing += [k for k, v in (("role", role), ("company", company)) if not v]
    email = _text((hat or {}).get("email"))
    if not email:
        missing.append("email")
    responsible = ", ".join(p for p in (name, role, company) if p) if name else ""
    return {
        "sender": (name or "")[:120], "responsible": responsible[:200], "email": email,
        "name": name, "role": role, "company": company,
        "hat": ({"id": hat["id"], "label": hat["label"], "context": hat["context"]}
                if hat else None),
        "via": via, "missing": missing,
    }


__all__ = [
    "SENDER_GAPS",
    "SENDER_STANCE",
    "UNMEASURABLE_AXES",
    "owner_hat_for",
    "owner_sender",
    "sender_axes",
    "sender_block",
    "sender_format_preferences",
    "sender_stance",
    "stance_lines",
    "stance_voices",
]
