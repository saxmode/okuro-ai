# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Translate text from the user's cognitive shape to a communication partner's profile via bridge_invoke.
# index:
#   imports
#   def _new_id
#   def _channel_lines
#   def _compose_prompt
#   def _log_translation
#   def recipient_lens | def channel_context
#   def person_translate
#   ADAPTED_SQL | def translation_stats | def adapted_total
# AGENT_HEADER_END -->
"""Translate text from the user's cognitive shape to a person's profile.

`person_translate(person_id, source, context?)` is the load-bearing function
behind /people edges — click an edge, paste what you were going to send,
get it reformatted for the recipient's cognitive + communication profile.

Flow (Cognitive Profile v2, draft r3 / contract §5):
    1. Channel (optional): refusals first; its hat is the profile LENS, its
       firewalled ops give language, register, container, role requirements.
    2. Reader view (person_view): the knowledge map's per-topic lines, the
       profile stamp, and the fail-closed constraint gate.
    3. Claim ledger (profile_v2.ledger): must / may_demote, one cached call.
    4. TranslationSpec (profile_v2.compile): the person's v2 ops and practical
       lines through the firewall (profile_ops_for_llm), conflicts resolved,
       guarantees and the universal floor in the translator's system prompt.
       No v1 ``axis=v/5`` slider line and no sender block: the source already
       carries the sender's shape, and a third party's render is built from
       the reader's side only.
    5. Render on the isolated route (bridge.invoke_isolated) → post-checks →
       at most one repair → receipt (profile_v2.checks).
    6. Log the outcome to translation_log (powers edge stats on the graph).

We never raise. Failures return a dict with success=False and log an error
row so the edge stats still reflect attempts.

``_compose_prompt`` is the v1 prompt. Only the blind check still renders
through it (on hold until it is rebuilt on v2).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

log = logging.getLogger("okuro.peer.translate")


# Safety-constraint kinds person_translate can HONOUR. Empty: the prompt has
# no mechanism for any of them yet, so a recipient who forbade something gets
# a refusal instead of a rewrite that ignores it.
SUPPORTED_CONSTRAINTS: frozenset[str] = frozenset()

# The translator's base system prompt. It REPLACES the CLI's default agent
# prompt (bridge.invoke_isolated); the instructions live in the user prompt.
# person_translate sends profile_v2.compile.translator_system(): this base
# plus the guarantees, the universal floor and the conflict order. The v1
# blind check sends this base alone.
TRANSLATOR_SYSTEM = (
    "You rewrite one message for one reader. Follow the instructions in the "
    "user message exactly. You have no tools and no other context. Output only "
    "the rewritten message."
)


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


# How each per-topic mode reads to the translator. ``skip`` removes
# SCAFFOLDING only — "compress the scaffolding, preserve the payload".
_MODE_WORDS = {
    "explain": "explain — define its terms, add one plain example",
    "skip": "skip the basics — no background or definitions, keep every fact",
    "default": "normal depth",
}


# The per-topic block's fixed wording — part of the render template the L1
# allowlist is measured under (profile_v2.compile.contract_text).
_TOPIC_HEAD = ("- per topic this text touches (apply a line ONLY to passages about that "
               "topic; if none, ignore it; never add content, never drop a fact):")
_TOPIC_LINE = "  - {label}: {mode}; jargon {jargon}/5 ({note})"
_TOPIC_UNKNOWN = "nothing known about them here"


def _topic_lines(topics: list) -> list[str]:
    """The reader view's per-topic guidance as prompt lines.

    Only the topic's label, mode, jargon and basis travel — never the
    matched area's free-text ``detail``, which is the person's own words.
    """
    lines: list[str] = []
    for t in topics:
        if not isinstance(t, dict) or not t.get("label"):
            continue
        basis = t.get("basis") or "unknown"
        note = _TOPIC_UNKNOWN if basis == "unknown" else basis
        lines.append(_TOPIC_LINE.format(
            label=t["label"], mode=_MODE_WORDS.get(t.get("mode"), _MODE_WORDS["default"]),
            jargon=t.get("jargon"), note=note))
    if not lines:
        return []
    return [_TOPIC_HEAD, *lines]


# How a channel's container reads to the translator. Stored values are keys
# (comm_needs.MODALITIES); the prompt reads these phrases.
_CONTAINER_WORDS = {
    "page": "a single page: headline, short sections, scannable",
    "long_doc": "a long document meant to be reviewed: complete, sectioned, referenceable",
    "deck": "slide-ready sections: one idea per section, short lines",
    "audio": "text meant to be listened to: spoken rhythm, no tables, no visual layout",
    "video": "a script for a short video: spoken rhythm, one point per scene",
    "chat": "a short chat message: a few lines, no headings",
    "call": "talking points for a call: short bullets in speaking order",
}


def _channel_lines(ops: dict) -> list[str]:
    """A channel's ops (cognitive_profile.channel_ops_for_llm) as OUTPUT
    CONSTRAINTS — stated as instructions about the text, never as a label
    about the reader."""
    lines: list[str] = []
    if ops.get("language"):
        lines.append(f"- write in this language: {ops['language']}")
    if ops.get("register"):
        lines.append(f"- register: {ops['register']}")
    if ops.get("container") in _CONTAINER_WORDS:
        lines.append(f"- shape it as {_CONTAINER_WORDS[ops['container']]}")
    req = ops.get("role_requirements") or {}
    if req.get("decides"):
        lines.append(f"- lead with what the reader has to decide ({req['decides']})")
    if req.get("information_need"):
        lines.append(f"- make sure it covers what the reader needs: {req['information_need']}")
    if req.get("format"):
        lines.append(f"- the form that works for this reader: {req['format']}")
    if not lines:
        return []
    return ["## OUTPUT CONSTRAINTS (from the channel — apply them; do not mention them)", *lines]


def _compose_prompt(user_profile: dict, recipient_cognitive: dict, source: str, context: str | None,
                    channel_ops: dict | None = None) -> str:
    """Build the translate prompt from the user's profile + recipient's
    ANONYMIZED reader view.

    The recipient is read through ``peer.reader_view.person_view`` upstream —
    the firewall projection plus per-topic guidance — so this function never
    sees the recipient's name, organization, email, or any free-text relation,
    only the cognitive shape (sliders, format prefs, jargon tolerance, decision
    style, relation archetype, topic interests, per-topic knowledge). PII
    firewall is enforced by construction: nothing here can leak what isn't
    passed in.

    The sender's identity stays in the prompt — it's the user's own
    profile, not a third party's.
    """
    from okuro.peer.cognitive_profile import format_sliders_for_prompt

    from okuro.peer.sender import sender_block

    parts: list[str] = [
        "You are a TRANSLATOR from sender to recipient.",
        "Preserve every fact and every ask. Change ONLY format, tone, length, and vocabulary to fit the recipient.",
        "The recipient is anonymous to you — you only see their cognitive shape.",
        "",
    ]

    # Sender block — the user's own profile (their data, no firewall needed),
    # rendered on the SAME axis registry as the recipient so both halves of
    # the translation share coordinates instead of one side having adjectives.
    #
    # THE NEUROTYPE LABEL IS GONE, DELIBERATELY. This used to emit
    # "Sender neurotype: ...", which makes the model write a persona rather
    # than apply a constraint and measurably degrades rewrite fidelity
    # (Q1 :95). peer.sender still READS it — "monotropic attention" is why
    # pace derives to 1 — and the label stops there.
    #
    # It also fixes a live defect: communication.format_preferences is a dict
    # of {preferred, avoid}, and the previous `', '.join(prefs or [])`
    # iterated its KEYS, so every prompt carried the literal string
    # "avoid, preferred" as the sender's format preference.
    block = sender_block(user_profile)
    if block:
        parts.append(block)
        parts.append("")

    # Recipient block — fed only the anonymized cognitive projection.
    recipient_lines = ["## RECIPIENT (anonymous cognitive profile)"]
    archetype = recipient_cognitive.get("relation_archetype")
    if archetype and archetype != "unknown":
        recipient_lines.append(f"- relation archetype: {archetype}")
    if recipient_cognitive.get("formality_baseline"):
        recipient_lines.append(f"- formality baseline: {recipient_cognitive['formality_baseline']}")
    if recipient_cognitive.get("jargon_tolerance"):
        recipient_lines.append(f"- jargon: {recipient_cognitive['jargon_tolerance']}")
    if recipient_cognitive.get("decision_style"):
        recipient_lines.append(f"- decision style: {recipient_cognitive['decision_style']}")
    if recipient_cognitive.get("attention_span"):
        recipient_lines.append(f"- attention span: {recipient_cognitive['attention_span']}")
    them_fmt = recipient_cognitive.get("format_preferences") or []
    if them_fmt:
        recipient_lines.append(f"- format preferences: {', '.join(map(str, them_fmt))}")
    avoid = recipient_cognitive.get("avoid_structural") or []
    if avoid:
        recipient_lines.append(f"- avoid structurally: {', '.join(map(str, avoid))}")
    slider_text = format_sliders_for_prompt(recipient_cognitive)
    if slider_text:
        recipient_lines.append(f"- sliders: {slider_text}")
        if "(prior)" in slider_text:
            recipient_lines.append(
                "- axes marked (prior) are assumptions from a role default, "
                "not this person's stated preference — weight them lightly."
            )
    topics = recipient_cognitive.get("topic_interests") or []
    if topics:
        from okuro.peer.survey_topics import topic_label

        # Stored topics are keys ("data_analytics"); the prompt reads labels.
        topic_labels = [topic_label(t["topic"]) for t in topics if isinstance(t, dict) and t.get("topic")]
        if topic_labels:
            recipient_lines.append(f"- topics they care about: {', '.join(topic_labels[:5])}")
    recipient_lines.extend(_topic_lines(recipient_cognitive.get("topics") or []))
    parts.extend(recipient_lines)
    parts.append("")

    if channel_ops:
        channel_lines = _channel_lines(channel_ops)
        if channel_lines:
            parts.extend(channel_lines)
            parts.append("")

    if context:
        parts.append(f"Channel / situation: {context}")
        parts.append("")
    parts.append("---")
    parts.append("SOURCE TEXT (from SENDER, raw):")
    parts.append(source.strip())
    parts.append("---")
    parts.append("")
    parts.append(
        "Output ONLY the translated message as the recipient would best receive it. "
        "No preamble, no explanation, no code fences. Preserve facts exactly."
    )
    return "\n".join(parts)


def _log_translation(
    person_id: str,
    source: str,
    translated: str | None,
    context: str | None,
    provider: str | None,
    model: str | None,
    duration_ms: int,
    success: bool,
    error: str | None = None,
    capability: str = "translate",
) -> str:
    """Insert a row into translation_log and return its id.

    ``capability`` is ``translate`` for a translation the owner asked for and
    ``compose_draft`` for a COMPOSE render (a draft: never counted as an
    interaction — translation_stats skips it).
    """
    from okuro.db import get_db

    db = get_db()
    log_id = _new_id()
    db.execute(
        """INSERT INTO translation_log (
               id, person_id, source_text, translated_text, context,
               capability, provider, model, duration_ms, success, error
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            log_id,
            person_id,
            source,
            translated,
            context,
            capability,
            provider,
            model,
            duration_ms,
            1 if success else 0,
            error,
        ),
    )
    db.conn.commit()
    return log_id


def recipient_lens(resolution: dict[str, Any]) -> str:
    """The profile v2 lens a channel selects: the recipient hat it was opened
    for (an affiliations.id), or 'all' for a private or hat-less channel."""
    hat = (resolution.get("recipient") or {}).get("hat") or {}
    return hat.get("id") or "all"


#: The ``refusal`` codes channel_context returns: the caller fixes them on the
#: channel itself (reactivate it, or its owner hat). Any other refusal — a
#: blocked render, an unhonourable constraint — is a failed translation.
CHANNEL_REFUSALS = frozenset({"channel_archived", "owner_hat_retired"})


def channel_context(person_id: str, channel_id: str) -> dict[str, Any]:
    """What a channel contributes to a render for ``person_id`` — THE rule
    for every caller (person_translate, COMPOSE, anything later).

    The resolution names people and companies, so only these leave it: the
    knowledge lens key and the hat lens (both passed into the firewall, never
    into a prompt), channel_ops_for_llm's enumerated values, and the why trace
    (``via``) at the agent level — agent_view.agent_why: every caller's
    envelope reaches an agent (MCP, the open HTTP routes), so the modality
    reasons built from profile values stay in the owner's channel_resolve
    (review m-1). An archived channel is history (R3 R12) and a retired owner
    hat speaks for nobody (V1 M3): both are refusals.

    Returns ``{lens_key, hat_lens, channel_ops, via}`` or ``{error, refused?,
    refusal?}``. Never raises.
    """
    from okuro.peer.agent_view import agent_why
    from okuro.peer.channels import ARCHIVED_REFUSAL, RETIRED_HAT_REFUSAL, channel_resolve
    from okuro.peer.cognitive_profile import channel_ops_for_llm

    try:
        resolution = channel_resolve(channel_id)
    except LookupError as exc:
        return {"error": str(exc)}
    if resolution["recipient"]["person"]["id"] != person_id:
        return {"error": f"Channel {channel_id} does not address {person_id}."}
    refusal = None
    if resolution["channel"]["status"] == "archived":
        refusal = ("channel_archived", ARCHIVED_REFUSAL)
    elif resolution["channel"]["owner_hat"]["status"] != "active":
        refusal = ("owner_hat_retired", RETIRED_HAT_REFUSAL)
    if refusal:
        return {"error": refusal[1], "refused": True, "refusal": refusal[0]}
    return {"lens_key": resolution["lens_key"], "hat_lens": recipient_lens(resolution),
            "channel_ops": channel_ops_for_llm(channel_id),
            "via": {"channel_id": channel_id, "resolution_why": agent_why(resolution["why"])}}


def person_translate(
    person_id: str,
    source: str,
    context: str | None = None,
    provider: str | None = None,
    channel_id: str | None = None,
) -> dict[str, Any]:
    """Translate `source` for `person_id`, log the attempt, return the result.

    With ``channel_id`` (PEOPLE-NG) the channel is resolved first — an
    archived channel is refused before anything else runs —
    (peer.channels.channel_resolve): its recipient HAT is the profile v2
    lens (the person's values for that hat, over their 'all' values), its
    ``lens_key`` still selects the knowledge lens in the reader view, and its
    firewalled ops (cognitive_profile.channel_ops_for_llm — language,
    register, container, the role's requirements) shape the spec. Every
    envelope then also carries ``channel_id`` and ``resolution_why``. The
    channel must belong to ``person_id``. Without ``channel_id`` the lens is
    'all'.

    Returns:
        {
            success: bool,
            translated: str | None,
            log_id: str,
            provider: str | None,
            model: str | None,
            duration_ms: int,
            error: str | None,
            equivalence: dict | None,
            person: {id, display_name},
            profile_version: str,   # peer.cognitive_profile.profile_stamp of
            profile_hash: str,      # the reader view the prompt was built from
            spec_hash: str,         # the TranslationSpec rendered (profile v2)
            receipt: {spec_hash, checks, repaired, flags, missing_must,
                      missing_may_demote, dropped, conflicts},
        }
    """
    from okuro.db import get_db

    if not source or not source.strip():
        return {"success": False, "error": "source is empty", "person_id": person_id}

    db = get_db()
    row = db.fetchone(
        "SELECT id, display_name FROM persons WHERE id = ? AND active = 1", (person_id,)
    )
    if not row:
        return {"success": False, "error": f"Person not found: {person_id}", "person_id": person_id}

    # The channel, when one is named (channel_context: the refusal rules and
    # what may leave the resolution).
    lens_key = None
    hat_lens = "all"
    channel_ops = None
    via: dict[str, Any] = {}
    if channel_id:
        ctx = channel_context(person_id, channel_id)
        if ctx.get("error"):
            return {"success": False, "person_id": person_id, "channel_id": channel_id,
                    **{k: v for k, v in ctx.items() if k in ("error", "refused", "refusal")}}
        lens_key, hat_lens, channel_ops, via = (ctx["lens_key"], ctx["hat_lens"],
                                                ctx["channel_ops"], ctx["via"])

    # PII firewall — the reader view supplies the per-topic guidance for the
    # topics this source touches (found by an embed scan, no extra LLM call),
    # the stamp and the constraint gate. Display name stays in this scope
    # (for the return envelope + telemetry) but never reaches a prompt.
    # person_view, not reader_view: this surface can only address a person,
    # and its seam should cover exactly what it can run.
    from okuro.peer.reader_view import person_view

    recipient_cognitive = person_view(person_id, text=source, lens_key=lens_key)
    display_name = row["display_name"]
    # Which profile shaped this attempt, on every envelope from here on —
    # a refusal consumed the profile as surely as a success did.
    from okuro.peer.cognitive_profile import profile_stamp

    stamp = profile_stamp(recipient_cognitive)

    def failed(error: str, *, log_id: str, duration_ms: int = 0, provider_id=None,
               model_name=None, **extra: Any) -> dict[str, Any]:
        return {"success": False, "translated": None, "log_id": log_id,
                "provider": provider_id, "model": model_name, "duration_ms": duration_ms,
                "error": error, **extra, "person": {"id": person_id, "display_name": display_name},
                **stamp, **via}

    # Fail closed on a constraint this path cannot honour — before the model
    # sees anything. A refused translation is logged like any failed attempt,
    # so the edge stats still count it.
    from okuro.peer.cognitive_profile import UnsupportedConstraintError, enforce_constraints

    try:
        enforce_constraints(recipient_cognitive, SUPPORTED_CONSTRAINTS, surface="person_translate")
    except UnsupportedConstraintError as exc:
        log_id = _log_translation(person_id, source, None, context, None, None, 0, False, str(exc))
        return failed(str(exc), log_id=log_id, refused=True)

    # Profile v2: ledger → spec → isolated render → checks → one repair.
    from okuro.peer.profile_v2.checks import render_checked
    from okuro.peer.profile_v2.compile import spec_for_person
    from okuro.peer.profile_v2.ledger import build_ledger

    ledger = build_ledger(source, provider=provider)
    spec = spec_for_person(person_id, source, ledger, lens=hat_lens, channel_ops=channel_ops,
                           topics=recipient_cognitive.get("topics") or [], context=context)
    render = render_checked(spec, source, provider=provider)
    provider_id, model_name = render.get("provider"), render.get("model")
    duration_ms = int(render.get("duration_ms") or 0)
    v2 = {"spec_hash": spec["spec_hash"], "receipt": render["receipt"]}
    # From here the render was shaped by the v2 spec (V2 review m5): the
    # stamp names it — profile_version fingerprints the person's v2
    # operations, profile_hash is the spec the render saw.
    stamp = {"profile_version": spec["profile_stamp"]["profile_version"],
             "profile_hash": spec["spec_hash"]}

    if not render["success"]:
        # THE OUTPUT MAY NOT DESCRIBE THE READER (the owner, 2026-09-23):
        # render_checked refuses a text that restates the reader's profile
        # (peer.privacy), so a refusal there is a refusal here.
        log_id = _log_translation(person_id, source, None, context, provider_id, model_name,
                                  duration_ms, False, render.get("error"))
        extra = {"refused": True} if render.get("refused") else {}
        return failed(render.get("error") or "translation failed", log_id=log_id,
                      duration_ms=duration_ms, provider_id=provider_id, model_name=model_name,
                      **extra, **v2)

    # A BLOCKED render (missing must claim, failed access need, dropped
    # number) is not a translation: the owner gets it as a draft with the
    # reasons, and no caller can deliver it as ``translated``.
    reasons = render["receipt"].get("blocked_reasons") or []
    if "blocked" in render["receipt"].get("flags", []):
        error = "blocked: " + "; ".join(reasons)
        log_id = _log_translation(person_id, source, None, context, provider_id, model_name,
                                  duration_ms, False, error)
        return failed(error, log_id=log_id, duration_ms=duration_ms, provider_id=provider_id,
                      model_name=model_name, refused=True, refusal="blocked",
                      draft=render["text"], **v2)

    translated = render["text"]
    log_id = _log_translation(person_id, source, translated, context, provider_id, model_name,
                              duration_ms, True, None)

    # Informational equivalence (the strict-mode atom report). The receipt's
    # checks already carry number retention and the must-claims; this stays
    # for callers that read ``equivalence``.
    equivalence = None
    from okuro.peer.equivalence import equivalence_clause, equivalence_report
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    if people_strict_enabled():
        equivalence = equivalence_report(source, translated)
        clause = equivalence_clause(equivalence)
        if clause:
            log.warning("person_translate %s: %s", person_id, clause)
    else:
        warn_lenient(
            "peer.translate.equivalence",
            "rewrites are not checked for dropped facts",
        )

    return {
        "success": True,
        "translated": translated,
        "log_id": log_id,
        "provider": provider_id,
        "model": model_name,
        "duration_ms": duration_ms,
        "error": None,
        "equivalence": equivalence,
        "person": {"id": person_id, "display_name": display_name},
        **stamp,
        **via,
        **v2,
    }


# ── Audience focus words ─────────────────────────────────────────────
#
# The slider vector in words ("answer first", "expert vocabulary"): what a
# text would focus on for this audience. Deterministic, no LLM. Its one
# consumer is target_groups' embedded description of an audience (the
# People-graph edge label that also used it — translation_intent — retired
# with GET /api/people/graph, owner decision 2026-11-20).
#
# An axis at 3 is neutral and says nothing, so phrases are ranked by
# distance from centre — the axis a person is most extreme on is the one
# worth naming. Ties break on _AXIS_PRIORITY so the words are stable.

# axis -> (phrase when low (1-2), phrase when high (4-5)).
_AXIS_PHRASES: dict[str, tuple[str, str]] = {
    "lead_with": ("context first", "answer first"),
    "format": ("flowing prose", "bullet points"),
    "information_depth": ("full detail", "high-level only"),
    "decision_framing": ("options laid out", "recommendation first"),
    "jargon": ("plain language", "expert vocabulary"),
    "risk_framing": ("upside first", "risks up front"),
    "time_horizon": ("tactical specifics", "strategic framing"),
    "pace": ("one deep thread", "scannable blocks"),
    "certainty": ("caveated claims", "definitive claims"),
    "need_for_cognition": ("conclusion only", "show the reasoning"),
    "density": ("one idea at a time", "dense and packed"),
    "construal": ("concrete steps", "the why, not the how"),
    "numeracy": ("gist over numbers", "numbers welcome"),
    "graph_literacy": ("no charts", "charts land well"),
    "rational": ("intuition-friendly", "analysis-backed"),
    "regulatory_focus": ("risk-guarded framing", "opportunity framing"),
    "experiential": ("data over anecdote", "story over data"),
}

# Which axis to name first when several are equally extreme. Ordered by how
# much each changes the SHAPE of a message: where it opens and how it is
# laid out matter more to a reader than tone-level nuance.
_AXIS_PRIORITY: tuple[str, ...] = (
    "lead_with",
    "format",
    "information_depth",
    "decision_framing",
    "jargon",
    "risk_framing",
    "time_horizon",
    "pace",
    "need_for_cognition",
    "density",
    "certainty",
    "construal",
    "numeracy",
    "graph_literacy",
    "rational",
    "regulatory_focus",
    "experiential",
)

_MAX_PHRASES = 3


def audience_focus_phrases(
    sliders: dict[str, Any] | None, limit: int = _MAX_PHRASES
) -> list[str]:
    """Public name for the slider→words mapping.

    target_groups embeds an audience partly as prose, and this vocabulary
    ("answer first", "expert vocabulary") is exactly the language a search
    query would use.
    """
    return _slider_phrases(sliders, limit=limit)


def _slider_phrases(
    sliders: dict[str, Any] | None, limit: int = _MAX_PHRASES
) -> list[str]:
    """Focus phrases for the axes this person is most extreme on.

    Only axes a prompt may carry (cognitive_profile.prompt_axes). The table
    still holds phrases for the two the registry prohibits — "risks up front",
    "definitive claims" — and the registry, not the table, keeps them out: a
    group's embedding text must not promise a focus that no output applies
    any more.
    """
    if not isinstance(sliders, dict):
        return []

    from okuro.peer.cognitive_profile import prompt_axes

    scored: list[tuple[int, int, str]] = []
    for axis, raw in prompt_axes(sliders).items():
        phrases = _AXIS_PHRASES.get(axis)
        if phrases is None:
            continue
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            continue
        value = int(raw)
        if value < 1 or value > 5:
            continue
        distance = abs(value - 3)
        if distance == 0:
            continue  # neutral — naming it would say nothing
        try:
            rank = _AXIS_PRIORITY.index(axis)
        except ValueError:
            rank = len(_AXIS_PRIORITY)
        scored.append((-distance, rank, phrases[0] if value < 3 else phrases[1]))

    scored.sort()
    return [phrase for _, _, phrase in scored[:limit]]


#: THE definition of an ADAPTED text (PEOPLE-PORT M5), a SQL predicate over a
#: translation_log row: the render succeeded and it is not a COMPOSE draft
#: (capability ``compose_draft`` — a draft is not an interaction). Spelled
#: here ONCE: translation_stats counts with it (the MAP's "N adapted" badge)
#: and the person 360 timeline labels its rows with it, so the two surfaces
#: cannot count differently. A second copy of this rule is a bug.
ADAPTED_SQL = "(success = 1 AND COALESCE(capability, 'translate') != 'compose_draft')"


def translation_stats(person_id: str | None = None, *,
                      person_ids: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    """THE adapted count (ADAPTED_SQL), per person: {person_id: {count, last_at}}.

    Every person, one (``person_id``) or a set (``person_ids``). ``last_at`` is
    the stored timestamp; a route formats it. A person with none is absent.
    """
    from okuro.db import get_db

    db = get_db()
    sql = ("SELECT person_id, COUNT(*) AS n, MAX(created_at) AS last_at "
           f"FROM translation_log WHERE {ADAPTED_SQL}")
    ids = [person_id] if person_id else list(person_ids or [])
    params: tuple = ()
    if person_id or person_ids is not None:
        if not ids:
            return {}
        sql += f" AND person_id IN ({', '.join('?' for _ in ids)})"
        params = tuple(ids)
    sql += " GROUP BY person_id"

    rows = db.fetchall(sql, params)
    return {r["person_id"]: {"count": int(r["n"]), "last_at": r["last_at"]} for r in rows}


def adapted_total(stats: dict[str, Any], person_ids: list[str] | tuple[str, ...]) -> dict | None:
    """One person's adapted texts over their record and every duplicate merged
    into it (``persons.person_ids``): {count, last_at}, or None for none.
    Folds translation_stats' answer; it counts nothing itself."""
    rows = [stats[i] for i in person_ids if i in stats]
    if not rows:
        return None
    return {"count": sum(r["count"] for r in rows),
            "last_at": max((r["last_at"] for r in rows if r["last_at"]), default=None)}
