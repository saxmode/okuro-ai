# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: profile_v2.compile — profile ops + practical lines + claim ledger →
#   TranslationSpec (hashed, deterministic, zero LLM calls) → the isolated
#   translator's system prompt and the render prompt.
# index: GUARANTEES | PRECEDENCE | translator_system | reverse maps |
#   compile_spec (conflicts, budget, container, checks plan, hash) |
#   spec_for_person | build_prompt | strip_tags
# AGENT_HEADER_END -->
"""TranslationSpec: everything a render may be told, decided before it runs.

Draft r3 §4 and contract §5, as code:

  selection   the firewall (cognitive_profile.profile_ops_for_llm) returns the
              slider instructions that apply — value ≠ 3/unset, pole active
              in the L1 allowlist, ranked, capped at 6 — and the fixed
              practical lines (access, language, address form, length). Every
              string is registry text; this module never writes profile text.
  precedence  access > must-claims > floor > length > depth > other sliders.
  conflicts   Shape 5 + Pace 5 → pace for prose only · Depth 1 + Reasoning 5
              → reasons to Details · Vocabulary 1 + Depth 1 → the budget wins
              · length budget + Depth 5 → the budget wins. Decisions without
              options, Framing without both sides and Visuals outside a deck
              are dropped as not applicable, with the reason on the receipt.
  guarantees  in the system prompt, every render: numbers, uncertainty, no
              invention, both framing sides, must-claims.

THE FLOOR AND A SLIDER ON THE SAME POINT (decision, 2026-10-29, X2b). Read
literally, "floor > sliders" would make Start with 1, Depth 5, Shape 1,
Vocabulary 5 and Numbers 4/5 dead letters: each restates a floor point the
other way ("answer first" vs "context first"). r3 defines those instructions,
so the floor here is split: its rules are the DEFAULT on each point and a
reader instruction on the same point replaces them; the guarantees — what
the floor protects (numbers, nothing deleted, uncertainty, must-claims) —
outrank every reader instruction. The precedence lines below say exactly this
to the model.

spec_hash covers everything that reaches the prompt and nothing that
identifies a person, so two recipients with the same spec share one render.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable, Mapping

from okuro.peer.profile_v2 import registry as R

SPEC_VERSION = "spec-1"
# Slider instructions per render (r3 §4.2) — select owns the number.
from okuro.peer.profile_v2.select import CAP  # noqa: E402

GUARANTEES: tuple[str, ...] = (
    "Keep every number, date and amount — inline or in Details.",
    "Never remove uncertainty: keep every range, condition and caveat, inline or in Details.",
    "Never invent a claim, figure, ask, deadline or example. A plain comparison "
    "that only explains a term is allowed.",
    "When the message names risks and opportunities, keep both, with the same weight.",
    "Keep every claim marked must. Move a claim marked may-move to Details rather than delete it.",
)

PRECEDENCE: tuple[str, ...] = (
    "Access needs first, then the must claims, then the guarantees: these are never broken.",
    "A reader instruction replaces the rule for everyone on the same point "
    "(where to start, prose or lists, terms, what stays inline, gists).",
    "The length budget beats depth; depth beats the other reader instructions.",
)


def translator_system() -> str:
    """The isolated translator's whole system prompt (v2): X1's base contract
    (translate.TRANSLATOR_SYSTEM, which replaces the CLI's agent prompt) plus
    the guarantees, the universal floor and the conflict order."""
    from okuro.peer.translate import TRANSLATOR_SYSTEM

    return "\n".join([
        TRANSLATOR_SYSTEM, "",
        "GUARANTEES (every message, never overridden):", *[f"- {g}" for g in GUARANTEES], "",
        "RULES FOR EVERYONE (the default on each point):", *[f"- {f}" for f in R.FLOOR], "",
        "WHEN INSTRUCTIONS CONFLICT:", *[f"- {p}" for p in PRECEDENCE],
    ])


# ── reverse maps: registry text → (key, value) for the checks ─────────────

def slider_value(key: str, instruction: str) -> int | None:
    spec = R.SLIDER_BY_KEY.get(key)
    if not spec:
        return None
    for v, text in spec.instructions.items():
        if text == instruction:
            return int(v)
    return None


_ACCESS_BY_LINE = {line: need for need, line in R.ACCESS_LINES.items()}
_LENGTH_BY_LINE = {line: length for length, line in R.LENGTH_LINES.items()}


def _template_arg(template: str, line: str) -> str | None:
    head, _, tail = template.partition("{lang}")
    if line.startswith(head) and line.endswith(tail) and len(line) > len(head) + len(tail):
        tag = line[len(head):len(line) - len(tail)]
        return tag if R.LANGUAGE_PATTERN.fullmatch(tag) else None
    return None


def fixed_value(line: str) -> tuple[str, Any] | None:
    """(key, value) a registry fixed line encodes, or None."""
    if line in _ACCESS_BY_LINE:
        return "access_needs", _ACCESS_BY_LINE[line]
    if line in _LENGTH_BY_LINE:
        return "length", _LENGTH_BY_LINE[line]
    if line == R.LANGUAGE_EFFORT_LINE:
        return "language_effort", True
    tag = _template_arg(R.LANGUAGE_LINE, line)
    if tag:
        return "language", tag
    for form, template in R.ADDRESS_LINES.items():
        tag = _template_arg(template, line)
        if tag:
            return "address_form", {"lang": tag, "form": form}
    return None


# ── compile-owned lines (merge and conflict vocabulary, never profile text) ─

NOTE_PACE_PROSE = ("Apply the sentence-length instruction to prose paragraphs only; "
                   "bullets stay short.")
NOTE_REASONS_DETAILS = "Keep each conclusion inline and move its reasons to Details."
NOTE_PLAIN_IN_BUDGET = "Plain words must fit inside the word budget; the budget wins."
NOTE_BUDGET_OVER_DEPTH = ("Keep detail inline only as far as the word budget allows; "
                          "the rest goes to Details.")
# General mode, when some reader's form of address is unknown: never borrow
# another reader's form (absence is not an assumption).
NOTE_NEUTRAL_ADDRESS = ("Use a neutral greeting; where the language allows, avoid choosing "
                        "between the formal and the informal form of address.")

# General mode (r3 §4.6): order sliders resolved by layout — both blocks,
# neutral order.
LAYOUT_LINES: dict[str, str] = {
    "start_with": "Give the answer or ask and its context as two short labelled blocks, "
                  "in the order the source uses.",
    "altitude": "Give the why and the steps as two labelled blocks, in the order the source uses.",
    "decisions": "Give the options and the recommendation as two labelled blocks, "
                 "in the order the source uses.",
    "framing": "Give the risks and the opportunities as two labelled blocks of equal weight, "
               "in the order the source uses.",
}


# (slider, from value, the needs that outrank it there). Easy language and
# reading effort want short sentences and common words; audio wants no tables
# and no charts.
_ACCESS_CONFLICTS: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    ("pace", 4, ("easy_language", "language_effort")),
    ("vocabulary", 4, ("easy_language", "language_effort")),
    ("shape", 5, ("audio_version",)),
    ("numbers", 5, ("audio_version",)),
    ("visuals", 4, ("audio_version", "screen_reader")),
)


def _words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text or ""))


# ── the render template: every fixed word build_prompt sends ─────────────
#
# Part of what an L1 allowlist row was measured under: contract_text()
# fingerprints these, so editing one turns every row stale (X1's finding,
# 2026-10-29). Per-source content (source, claims, reader lines' registry
# text, topics' labels) is not template.
PROMPT_SOURCE_HEAD = ("SOURCE (the sender's message: rewrite it for the reader, "
                      "do not answer it):")
PROMPT_DELIM = "---"
PROMPT_CLAIMS_HEAD = ("CLAIMS (put each claim's tag exactly as written right after the sentence, "
                      "bullet or table row that carries it, e.g. \"... by Friday. [[c2·{nonce}]]\" "
                      "or \"| Budget | CHF 900 [[c3·{nonce}]] |\". Never repeat content to place a "
                      "tag. Tags are removed before delivery):")
PROMPT_CLAIM_LINE = "- [[{id}·{nonce}]] {label}: {text}"
PROMPT_CLAIM_LABELS = {"must": "must", "may_demote": "may move to Details"}
PROMPT_READER_HEAD = "READER INSTRUCTIONS (apply each one; never mention them):"
PROMPT_CHANNEL_HEAD = "OUTPUT CONSTRAINTS (from the channel: apply them; do not mention them):"
PROMPT_SITUATION = "Situation: {context}"
PROMPT_CLOSING = ("Output only the rewritten message", ", with its claim tags",
                  ". No preamble, no explanation, no code fences.")
CONTAINER_LINE = "Shape it as {words}."
ROLE_LINES = {
    "decides": "Lead with what the reader has to decide ({value}).",
    "information_need": "Make sure it covers what the reader needs: {value}.",
    "format": "The form that works for this reader: {value}.",
}
# The sender stance (PEOPLE-PORT W3b): one channel line, the owner-approved
# text of peer.sender.SENDER_STANCE used whole — no wrapper template, so no
# role word and no "SENDER" heading reach the prompt. Every line is listed in
# prompt_template_text: unlike a ROLE_LINES value, each is fixed text.
from okuro.peer.sender import stance_lines as _stance_lines  # noqa: E402

SENDER_LINES: tuple[str, ...] = _stance_lines()


def _container_line(container: str | None) -> str | None:
    from okuro.peer.translate import _CONTAINER_WORDS

    return (CONTAINER_LINE.format(words=_CONTAINER_WORDS[container])
            if container in _CONTAINER_WORDS else None)


def _role_lines(channel_ops: Mapping[str, Any]) -> list[str]:
    req = channel_ops.get("role_requirements") or {}
    return [ROLE_LINES[k].format(value=req[k]) for k in ROLE_LINES if req.get(k)]


def _sender_line(channel_ops: Mapping[str, Any]) -> str | None:
    """The stance line, only when it is one of SENDER_LINES verbatim."""
    line = channel_ops.get("sender")
    return line if line in SENDER_LINES else None


def _claim_kinds(ledger: Mapping[str, Any]) -> set[str]:
    return {c.get("kind") for c in ledger.get("claims") or []}


def compile_spec(
    source: str,
    ledger: Mapping[str, Any],
    *,
    ops: Iterable[Mapping[str, str]] = (),
    fixed: Iterable[Mapping[str, str]] = (),
    max_words: int | None = None,
    dropped: Iterable[Mapping[str, Any]] = (),
    channel_ops: Mapping[str, Any] | None = None,
    container: str | None = None,
    language_comfort: Mapping[str, str] | None = None,
    topics: Iterable[Mapping[str, Any]] | None = None,
    context: str | None = None,
    layout: Iterable[str] = (),
    neutral_address: bool = False,
) -> dict[str, Any]:
    """The TranslationSpec. Pure: no DB, no model.

    ``ops`` / ``fixed`` / ``max_words`` are the firewall's output
    (profile_ops_for_llm or profile_ops_for_values). ``dropped`` is select's
    owner-facing drop list (receipt only). ``channel_ops`` is
    cognitive_profile.channel_ops_for_llm. ``container`` is the container
    already resolved for this reader (comm_needs.modality_resolve, or
    COMPOSE's merge); when None the channel's container applies.
    ``language_comfort`` maps a primary language tag to the reader's comfort
    in it, for a channel language other than their first.
    ``layout`` names order sliders General mode resolves by layout;
    ``neutral_address`` is General mode's "some reader's form is unknown".
    """
    channel_ops = dict(channel_ops or {})
    kinds = _claim_kinds(ledger)
    known = not ledger.get("partial")
    source_words = _words(source)

    # ── slider ops: verbatim registry text, value read back for the checks
    applied: list[dict[str, Any]] = []
    for o in ops:
        key, text = o.get("key"), o.get("instruction")
        value = slider_value(key, text)
        if value is None:
            continue  # not registry text — never reaches a prompt
        applied.append({"key": key, "value": value, "instruction": text,
                        "check": R.SLIDER_BY_KEY[key].check_id})
    drops: list[dict[str, Any]] = [dict(d) for d in dropped]
    conflicts: list[dict[str, str]] = []
    notes: list[str] = []
    by_key = {o["key"]: o for o in applied}

    def drop(key: str, reason: str, detail: str) -> None:
        applied[:] = [o for o in applied if o["key"] != key]
        by_key.pop(key, None)
        drops.append({"key": key, "reason": reason, "detail": detail})

    # ── practical lines: language (channel > person), address, access, length
    practical: list[dict[str, Any]] = []
    person_lang = None
    for f in fixed:
        line = f.get("instruction") or ""
        decoded = fixed_value(line)
        if not decoded:
            continue
        key, value = decoded
        if key == "language":
            person_lang = value
        practical.append({"key": key, "value": value, "instruction": line})
    language = channel_ops.get("language") or person_lang
    if channel_ops.get("language") and channel_ops["language"] != person_lang:
        if person_lang:
            conflicts.append({"rule": "language_channel_over_person",
                              "resolution": f"the channel writes {channel_ops['language']}; "
                                            f"the reader's first language is {person_lang}"})
        practical = [p for p in practical if p["key"] not in ("language", "language_effort")]
        practical.insert(0, {"key": "language", "value": channel_ops["language"],
                             "instruction": R.LANGUAGE_LINE.format(lang=channel_ops["language"])})
        # The reader's comfort IN the channel's language (same rule as
        # COMPOSE): effort there keeps the plain-reading line.
        primary = channel_ops["language"].split("-")[0].lower()
        if (language_comfort or {}).get(primary) == "effort":
            practical.insert(1, {"key": "language_effort", "value": True,
                                 "instruction": R.LANGUAGE_EFFORT_LINE})
    # Access needs and reading effort outrank every slider (precedence: access
    # first; r2 puts language above the dials). A slider asking for the
    # opposite is dropped, not sent as a contradiction.
    access = {p["value"] for p in practical if p["key"] == "access_needs"}
    effort = any(p["key"] == "language_effort" for p in practical)
    for key, minimum, needs in _ACCESS_CONFLICTS:
        if key in by_key and by_key[key]["value"] >= minimum:
            hit = sorted(n for n in needs if n in access or (n == "language_effort" and effort))
            if hit:
                drop(key, "conflict", f"{' and '.join(hit).replace('_', ' ')} wins")
                conflicts.append({"rule": f"{hit[0]}+{key}_high",
                                  "resolution": f"{key} dropped: {', '.join(hit)} outranks it"})

    # ── container (routing), then sliders the source gives nothing to act on
    # The container is decided by the one container rule (comm_needs:
    # formats never/required/preferred + access needs), never re-derived here.
    container = container or channel_ops.get("container")

    if "visuals" in by_key and container != "deck":
        drop("visuals", "not_applicable", "charts apply to decks only")
    if "decisions" in by_key and known and not kinds & {"option", "recommendation"}:
        drop("decisions", "not_applicable", "the source has no options")
    if "framing" in by_key and known and not {"risk", "opportunity"} <= kinds:
        drop("framing", "not_applicable", "the source does not name both risks and opportunities")

    # ── slider × slider conflicts (r3 §4.4) and length over depth
    depth = by_key.get("depth", {}).get("value")
    if depth is not None and depth <= 2 and by_key.get("reasoning", {}).get("value", 0) >= 4:
        drop("reasoning", "conflict", "Depth essentials wins: conclusion inline, reasons in Details")
        conflicts.append({"rule": "depth_low+reasoning_high", "resolution": NOTE_REASONS_DETAILS})
        notes.append(NOTE_REASONS_DETAILS)

    # ── the cap counts what is SENT (V2 review m3): applied after every drop
    # above, over the firewall's uncapped ranked list.
    for o in list(applied[CAP:]):
        drop(o["key"], "cap", f"over the cap of {CAP} instructions per render")
    depth = by_key.get("depth", {}).get("value")

    if by_key.get("shape", {}).get("value", 0) >= 4 and by_key.get("pace", {}).get("value", 0) >= 4:
        conflicts.append({"rule": "shape_high+pace_high", "resolution": NOTE_PACE_PROSE})
        notes.append(NOTE_PACE_PROSE)
    if depth is not None and depth <= 2 and by_key.get("vocabulary", {}).get("value", 9) <= 2:
        conflicts.append({"rule": "vocabulary_low+depth_low", "resolution": NOTE_PLAIN_IN_BUDGET})
        notes.append(NOTE_PLAIN_IN_BUDGET)
    if depth is not None and depth >= 4 and max_words and source_words > max_words:
        conflicts.append({"rule": "length+depth_high", "resolution": NOTE_BUDGET_OVER_DEPTH})
        notes.append(NOTE_BUDGET_OVER_DEPTH)

    address_langs = {p["value"]["lang"].split("-")[0].lower()
                     for p in practical if p["key"] == "address_form"}
    target = (language or ledger.get("lang") or "")
    register = channel_ops.get("register")
    if register in R.ADDRESS_LINES and target and \
            target.split("-")[0].lower() not in address_langs and R.LANGUAGE_PATTERN.fullmatch(target):
        practical.append({"key": "address_form", "value": {"lang": target, "form": register},
                          "instruction": R.ADDRESS_LINES[register].format(lang=target),
                          "from": "channel"})
    if neutral_address:
        practical = [p for p in practical if p["key"] != "address_form"]
        notes.append(NOTE_NEUTRAL_ADDRESS)
    order = {"access_needs": 0, "language": 1, "language_effort": 1, "address_form": 2, "length": 3}
    practical.sort(key=lambda p: order.get(p["key"], 9))

    # ── budget: length owns it; depth sets a ratio inside it
    budget = {"max_words": max_words, "source_words": source_words,
              "ratio_max": {1: 0.5, 2: 0.8}.get(depth) if depth else None,
              "ratio_min": {4: 0.6, 5: 0.8}.get(depth) if depth else None}

    # ── channel lines (hat = content) and topic lines (the knowledge map)
    channel_lines = [x for x in [_container_line(container), *_role_lines(channel_ops),
                                 _sender_line(channel_ops)] if x]
    from okuro.peer.translate import _topic_lines

    topic_lines = _topic_lines(list(topics or []))
    layout_lines = [LAYOUT_LINES[k] for k in layout if k in LAYOUT_LINES]

    reader_lines = ([p["instruction"] for p in practical] + [o["instruction"] for o in applied]
                    + layout_lines + notes)
    claims = [{"id": c["id"], "text": c["text"], "tier": c["tier"], "kind": c.get("kind"),
               "source": c.get("source"), "atoms": c.get("atoms") or []}
              for c in ledger.get("claims") or []]
    # What checks.py verifies after the render. Access needs are hard (they block).
    checks_plan = [{"id": o["check"], "key": o["key"], "value": o["value"], "hard": False}
                   for o in applied]
    for p in practical:
        if p["key"] == "access_needs":
            checks_plan.append({"id": f"access:{p['value']}", "key": "access_needs",
                                "value": p["value"], "hard": True})
        elif p["key"] == "address_form":
            checks_plan.append({"id": "address_form", "key": "address_form",
                                "value": p["value"], "hard": False})
    if language:
        checks_plan.append({"id": "language", "key": "language", "value": language, "hard": False})
    if max_words:
        checks_plan.append({"id": "length", "key": "length", "value": max_words, "hard": False})
    spec = {
        "version": SPEC_VERSION,
        "floor": list(R.FLOOR),
        "guarantees": list(GUARANTEES),
        "precedence": list(PRECEDENCE),
        "ops": [{"key": o["key"], "value": o["value"], "instruction": o["instruction"]}
                for o in applied],
        "dropped": drops,
        "practical": practical,
        "notes": notes,
        "layout": [k for k in layout if k in LAYOUT_LINES],
        "conflicts": conflicts,
        "topics": topic_lines,
        "channel_lines": channel_lines,
        "reader_lines": reader_lines,
        "language": language,
        "container": container,
        "budget": budget,
        "ledger": {"source_hash": ledger.get("source_hash"), "claims": claims,
                   "partial": bool(ledger.get("partial")),
                   "confirmed": bool(ledger.get("confirmed")), "lang": ledger.get("lang")},
        "context": context or None,
        "checks_plan": checks_plan,
    }
    spec["spec_hash"] = _hash(spec)
    return spec


def _hash(spec: Mapping[str, Any]) -> str:
    material = {
        "v": SPEC_VERSION,
        "system": hashlib.sha256(translator_system().encode()).hexdigest(),
        "source": spec["ledger"]["source_hash"],
        "claims": [(c["id"], c["tier"], c["kind"], c["text"]) for c in spec["ledger"]["claims"]],
        "reader": spec["reader_lines"], "topics": spec["topics"],
        "channel": spec["channel_lines"], "context": spec["context"],
        "budget": spec["budget"], "checks": spec["checks_plan"],
    }
    blob = json.dumps(material, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


# ── reading a person (the firewall) ──────────────────────────────────────

def person_profile_ops(person_id: str, lens: str = "all") -> dict[str, Any]:
    """{ops, fixed, max_words, dropped, values, practical} for
    (person, lens).

    ops/fixed/max_words come through the firewall (profile_ops_for_llm);
    dropped/values/practical are owner-facing (receipt, routing,
    General merge) and never reach a prompt as values.
    """
    from okuro.peer.cognitive_profile import profile_ops_for_llm
    from okuro.peer.profile_v2 import select as S

    # Uncapped: compile_spec drops what the source gives nothing to act on,
    # then applies the cap to what is sent (V2 review m3).
    llm = profile_ops_for_llm(person_id, lens or "all", capped=False) or {}
    # Which v2 profile shaped the render (A4.4, V2 review m5): a stamp of the
    # firewall's output — not of the v1 reader view.
    from okuro.peer.cognitive_profile import profile_stamp

    fw = profile_stamp(llm)
    try:
        rows = S.merged_rows(person_id, lens or "all")
        # compile_spec caps; a held-out key is the owner's preview only — the
        # receipt and every output built from the spec never name it (n-3).
        dropped = [d for d in S.effective(person_id, lens or "all").get("dropped") or []
                   if d.get("reason") not in (S.OVER_CAP, S.HELD_OUT)]
    except Exception:  # noqa: BLE001 — unreadable rows: nothing stated, nothing dropped
        rows, dropped = {}, []
    values = {k: r["value"] for k, r in rows.items() if k in R.SLIDER_BY_KEY}
    practical = {k: r["value"] for k, r in rows.items() if k in R.PRACTICAL_KEYS}
    return {"ops": llm.get("ops") or [], "fixed": llm.get("fixed") or [],
            "max_words": llm.get("max_words"), "dropped": dropped,
            "stamp": {"profile_version": "v2." + fw["profile_hash"][:12],
                      "profile_hash": fw["profile_hash"]},
            "values": values,
            "practical": practical}


def ops_for_values(values: Mapping[str, int | None], practical: Mapping[str, Any],
                   allow=None) -> dict[str, Any]:
    """The firewall's pure gate (profile_ops_for_values) for merged
    General-mode values, plus select's owner-facing drop list."""
    from okuro.peer.cognitive_profile import profile_ops_for_values
    from okuro.peer.profile_v2 import select as S

    allow = S.allowlist() if allow is None else allow
    out = profile_ops_for_values(dict(values), dict(practical), allow, capped=False)
    out["dropped"] = S.select_ops(values, allow, cap=None)["dropped"]   # compile_spec caps
    return out


def spec_for_person(
    person_id: str,
    source: str,
    ledger: Mapping[str, Any],
    *,
    lens: str = "all",
    channel_ops: Mapping[str, Any] | None = None,
    topics: Iterable[Mapping[str, Any]] | None = None,
    context: str | None = None,
) -> dict[str, Any]:
    p = person_profile_ops(person_id, lens)
    # Without a channel, the person's own container rule decides (V2 review
    # M6): formats never/required/preferred and the container-deciding access
    # needs, through the same function channel_resolve uses. Unknown stays
    # unknown — no container line.
    container = None
    if not (channel_ops or {}).get("container"):
        from okuro.peer.comm_needs import modality_resolve

        m = modality_resolve(person_id, lens or "all")
        container = m["container"] if m["tolerance"] is not None else None
    comfort = {str(i.get("lang")).split("-")[0].lower(): i.get("comfort")
               for i in p["practical"].get("language") or [] if isinstance(i, dict)}
    spec = compile_spec(source, ledger, ops=p["ops"], fixed=p["fixed"],
                        max_words=p["max_words"], dropped=p["dropped"],
                        channel_ops=channel_ops, container=container,
                        language_comfort=comfort, topics=topics, context=context)
    # Owner-facing, outside the hash: the person's v2 fingerprint.
    spec["profile_stamp"] = p["stamp"]
    return spec


# ── the render prompt ────────────────────────────────────────────────────

# ── claim tags: [[<claim id>·<nonce>]] (V2 review m4) ─────────────────────
#
# Every render gets its own nonce, so a tag-shaped string in the SOURCE
# ("[[c1]]", or a guessed "[[c1·abcd]]") is text, never a tag: it cannot mark
# a claim present and it is never stripped. Only exact tags are removed; a
# "[[word]]" in the message stays. The separator is tolerant (a model may
# write "c1.k3f9"); the nonce is not.
_ID = r"[A-Za-z0-9_-]{1,32}"
_SEP = r"\s*[·.:_-]\s*"
_NONCE_ANY = r"[a-z0-9]{4}"
_NONCE_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"


def new_nonce() -> str:
    """A 4-character nonce for one render's claim tags."""
    import secrets

    return "".join(secrets.choice(_NONCE_CHARS) for _ in range(4))


def tag_re(nonce: str | None = None) -> re.Pattern[str]:
    """One tag (or a comma list of them) with this render's nonce. Without a
    nonce: any nonce-shaped tag, plus the legacy "[[c3]]" form — only for
    stored renders made before nonces (the L1 probe's replay)."""
    n = re.escape(nonce) if nonce else _NONCE_ANY
    one = rf"{_ID}{_SEP}{n}"
    alts = [rf"\[\[?\s*{one}(?:\s*,\s*{one})*\s*\]\]?"]
    if not nonce:
        alts.append(r"\[\[\s*c\d{1,3}(?:\s*,\s*c\d{1,3})*\s*\]\]")
    return re.compile(r"\s?(?:" + "|".join(alts) + ")")


def tag_ids(tag: str, nonce: str | None = None) -> list[str]:
    """The claim ids one matched tag names."""
    n = re.escape(nonce) if nonce else _NONCE_ANY
    ids = re.findall(rf"({_ID}){_SEP}{n}", tag)
    return ids or re.findall(r"c\d{1,3}", tag)


def tag_pattern(ids: list[str], nonce: str | None = None) -> str:
    """A regex finding the tag of any of ``ids`` (for positions)."""
    n = re.escape(nonce) if nonce else _NONCE_ANY
    alt = "|".join(re.escape(i) for i in ids)
    legacy = "" if nonce else rf"|\[\[[^\]]*\b(?:{alt})\b[^\]]*\]\]"
    return rf"\[\[?[^\]]*?\b(?:{alt}){_SEP}{n}\b[^\]]*\]\]?{legacy}"


# Kept for callers that only need "any tag": the generic pattern.
TAG_RE = tag_re()


def statement_claims(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Claims the render tags — every non-atom claim (atoms are checked by value)."""
    return [c for c in spec["ledger"]["claims"] if c.get("source") != "atom"]


def build_prompt(spec: Mapping[str, Any], source: str, nonce: str | None = None) -> str:
    """User prompt. Shared prefix first (source + claims) so renders of one
    source can share a cached prefix; the reader's lines come last.
    ``nonce`` is this render's tag nonce (a fresh one when None)."""
    nonce = nonce or new_nonce()
    parts = [PROMPT_SOURCE_HEAD, PROMPT_DELIM, source.strip(), PROMPT_DELIM, ""]
    claims = statement_claims(spec)
    if claims:
        parts.append(PROMPT_CLAIMS_HEAD.format(nonce=nonce))
        for c in claims:
            label = PROMPT_CLAIM_LABELS["must" if c["tier"] == "must" else "may_demote"]
            parts.append(PROMPT_CLAIM_LINE.format(id=c["id"], nonce=nonce, label=label,
                                                  text=c["text"]))
        parts.append("")
    if spec["reader_lines"]:
        parts += [PROMPT_READER_HEAD, *[f"- {x}" for x in spec["reader_lines"]], ""]
    if spec["topics"]:
        parts += [*spec["topics"], ""]
    if spec["channel_lines"]:
        parts += [PROMPT_CHANNEL_HEAD, *[f"- {x}" for x in spec["channel_lines"]], ""]
    if spec.get("context"):
        parts += [PROMPT_SITUATION.format(context=spec["context"]), ""]
    parts.append(PROMPT_CLOSING[0] + (PROMPT_CLOSING[1] if claims else "") + PROMPT_CLOSING[2])
    return "\n".join(parts)


def prompt_template_text() -> str:
    """Every fixed word a render prompt can carry, in one text: build_prompt's
    headings, delimiter, claim line and closing; the compile-owned lines
    (conflict notes, General-mode layout, container, role and sender stance
    lines); the
    translate-owned per-topic and container vocabulary; and the registry's
    practical-line templates (access, language, address form, length).
    tests/peer/test_profile_v2_compile.py's guard renders prompts down every
    branch and fails on any fixed line missing here."""
    from okuro.peer.translate import (
        _CONTAINER_WORDS, _MODE_WORDS, _TOPIC_HEAD, _TOPIC_LINE, _TOPIC_UNKNOWN,
    )

    parts = [PROMPT_SOURCE_HEAD, PROMPT_DELIM, PROMPT_CLAIMS_HEAD, PROMPT_CLAIM_LINE,
             *PROMPT_CLAIM_LABELS.values(), PROMPT_READER_HEAD, PROMPT_CHANNEL_HEAD,
             PROMPT_SITUATION, *PROMPT_CLOSING, CONTAINER_LINE, *ROLE_LINES.values(),
             *SENDER_LINES, NOTE_PACE_PROSE, NOTE_REASONS_DETAILS, NOTE_PLAIN_IN_BUDGET,
             NOTE_BUDGET_OVER_DEPTH, NOTE_NEUTRAL_ADDRESS, *LAYOUT_LINES.values(),
             _TOPIC_HEAD, _TOPIC_LINE, _TOPIC_UNKNOWN,
             *[f"{k}={v}" for k, v in sorted(_MODE_WORDS.items())],
             *[f"{k}={v}" for k, v in sorted(_CONTAINER_WORDS.items())],
             *sorted(R.all_fixed_texts())]
    return "\n".join(parts)


def contract_text() -> str:
    """What an L1 allowlist row was measured under: the translator's system
    text AND the render template's fixed wording. select and the L1 probe both
    hash this (registry.op_prompt_hash), so a change to either turns every
    measured row stale — fail closed until re-measured. Deterministic, no
    arguments (select reads it at every selection)."""
    return translator_system() + "\n\n--- render template ---\n" + prompt_template_text()


def strip_tags(text: str, nonce: str | None = None) -> str:
    """The delivered text: this render's claim tags removed (only exact tags;
    a "[[word]]" stays), spacing repaired."""
    out = tag_re(nonce).sub("", text or "")
    out = re.sub(r"[ \t]+([.,;:!?])", r"\1", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return "\n".join(line.rstrip() for line in out.splitlines()).strip()


def tags_in(text: str, nonce: str | None = None) -> list[tuple[str, int]]:
    """[(claim_id, char offset)] for every tag of this render."""
    return [(cid, m.start()) for m in tag_re(nonce).finditer(text or "")
            for cid in tag_ids(m.group(0), nonce)]
