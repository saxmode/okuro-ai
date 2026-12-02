# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.registry — THE catalogue of Cognitive Profile v2.
#   14 sliders (key, group, label, poles, v1 origin, instruction per value,
#   check), the practical choices with closed option sets, the fixed-line
#   templates and the universal floor. API meta, store validation, selection,
#   the firewall and the v1 migration all derive from here.
# index: V1Origin | Slider | GROUPS | SLIDERS | SLIDER_BY_KEY | slider_keys |
#   slider_spec | instruction_for | all_instruction_texts | op_prompt_hash | from_v1 | to_v1 |
#   PRACTICAL | LENGTH_* | length_for_minutes | LANGUAGE_* | ADDRESS_FORMS | FORMATS |
#   ACCESS_NEEDS | ACCESS_LINES | PRESENTATION_* | DECISION_* | all_presentation_texts |
#   SELFFORM_PRACTICAL_KEYS | IMPORT_KEYS | FLOOR | all_fixed_texts
# AGENT_HEADER_END -->
"""Cognitive Profile v2 registry (draft r3 §2, build contract §3).

ONE DEFINITION. v1 restated its axis vocabulary in five places and every
mirror drifted (see peer.axis_registry). v2 starts from the same rule: the
API meta, the store's validation, ``select``, the firewall's verbatim check
and the v1 migration all read this module.

THE INSTRUCTION TEXT IS THE CONTRACT. Values 1 and 5 carry the draft r3 §2
table text verbatim; 2 and 4 are the softer "lean" wording of the same pole.
3 and unset carry NO instruction — the rules for everyone (``FLOOR``) apply.
``profile_ops_for_llm`` emits only strings that exist here, and
tests/peer/test_pii_firewall.py asserts exactly that.

NAMING IS A FIREWALL CONSTRAINT. The PII key filter in cognitive_profile
deletes any dict KEY with a segment such as ``name`` or ``address``. The
practical key ``address_form`` therefore never travels as a dict key into a
projection — it travels as a value (``{"key": "address_form", ...}``).
Field names here avoid those segments for the same reason.

AXIS HELPERS ARE SCANNED. tests/peer/test_axis_literal_scanner.py treats a
literal argument to any function called ``slider``/``_slider`` as a v1 axis
name, so the accessor here is ``slider_spec``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Mapping

from okuro.peer.channels import LANGUAGE_RE
from okuro.peer.comm_needs import MODALITIES

Group = Literal["structure", "style", "tone"]
# How General mode (1→n) resolves a slider across members (draft r3 §4.6).
#   most_accessible — the lowest member value (1 is the accessible pole)
#   layout          — both blocks, neutral order; no member value wins
#   median          — the group median
#   None            — r3 does not rule it; the compiler decides and says so
GeneralMode = Literal["most_accessible", "layout", "median"]

# Values that carry an instruction. 3 and unset carry none.
INSTRUCTION_VALUES: tuple[str, ...] = ("1", "2", "4", "5")


@dataclass(frozen=True)
class V1Origin:
    """One v1 axis this slider descends from.

    ``inverted`` is True when v1's pole 1 means this slider's pole 5 — the
    mapping is then ``6 - v``. Getting this wrong silently flips a person's
    stated preference, so every origin states it explicitly.
    """

    axis_id: str
    inverted: bool = False

    def to_v2(self, v1_value: int) -> int:
        return 6 - v1_value if self.inverted else v1_value


@dataclass(frozen=True, eq=False)
class Slider:
    """One v2 slider, completely described."""

    key: str
    group: Group
    label: str
    left: str                       # what value 1 means
    right: str                      # what value 5 means
    v1_origin: tuple[V1Origin, ...]
    instructions: Mapping[str, str]  # {"1","2","4","5"} → exact instruction text
    check_id: str                   # the post-check X2b's checks.py implements
    check: str                      # the check, in words (r3 §2 "Check" column)
    guarantee: str = ""             # what the instruction may never do
    general_mode: GeneralMode | None = None
    v1_note: str = field(default="")


def _ins(one: str, two: str, four: str, five: str) -> Mapping[str, str]:
    return MappingProxyType({"1": one, "2": two, "4": four, "5": five})


# ── groups, in display and tie-break order ─────────────────────────────────
GROUPS: tuple[tuple[Group, str], ...] = (
    ("structure", "Structure"),
    ("style", "Style"),
    ("tone", "Tone"),
)
GROUP_ORDER: dict[str, int] = {g: i for i, (g, _) in enumerate(GROUPS)}


# ── the 14 sliders (draft r3 §2) ───────────────────────────────────────────
#
# 1 / 5 text: r3 §2 verbatim. 2 / 4 text: the same pole, leaning — it must
# never contradict the guarantees (every number kept, uncertainty kept, no
# invented example, both framing sides present).
SLIDERS: tuple[Slider, ...] = (
    # Structure ---------------------------------------------------------------
    Slider(
        "focus", "structure", "Focus",
        "one topic in depth", "the map: topics and how they connect",
        (V1Origin("pace"),),
        _ins(
            "Cover the main topic fully; mention related topics in one closing line.",
            "Lean toward the main topic: cover it first and fully; keep related "
            "topics to a short closing paragraph.",
            "Lean toward the map: open with one or two lines on how the topics "
            "connect, then cover each topic.",
            "Open with a 3–5 line map of the topics and how they connect; then "
            "one short block per topic.",
        ),
        "topic_map", "map block present / number of topic blocks",
        general_mode="median",
        v1_note="v1 pace: 1 one deep thread ↔ 5 parallel scan (same direction)",
    ),
    Slider(
        "depth", "structure", "Depth",
        "essentials only", "every detail",
        (V1Origin("information_depth", inverted=True),),
        _ins(
            "Bottom line and key points only (≈40% of source length); move the "
            "rest to Details.",
            "Lean toward the essentials: keep the key points inline; move "
            "secondary detail to Details.",
            "Lean toward detail: keep most supporting detail inline; move only "
            "side notes to Details.",
            "Keep all supporting detail inline.",
        ),
        "word_ratio", "word ratio; Details block",
        guarantee="nothing is deleted; what leaves the body goes to Details",
        general_mode="median",
        v1_note="v1 information_depth: 1 detailed ↔ 5 high-level concept (INVERTED)",
    ),
    Slider(
        "reasoning", "structure", "Reasoning",
        "just the conclusion", "the full reasoning",
        (V1Origin("need_for_cognition"),),
        _ins(
            "State conclusions; move the reasons to Details.",
            "Lean toward conclusions: give each conclusion with its main reason "
            "in one clause; move the rest of the reasoning to Details.",
            "Lean toward the reasoning: keep the key reasons inline after their "
            "claims; move minor ones to Details.",
            "Keep each reason inline right after its claim.",
        ),
        "reasons_placement", "reasons inline vs Details",
        guarantee="reasons move, they are never deleted",
    ),
    Slider(
        "start_with", "structure", "Start with",
        "the context", "the answer",
        (V1Origin("lead_with"),),
        _ins(
            "Open with 1–2 sentences of context, then the answer.",
            "Lean toward context first: one sentence of context, then the answer.",
            "Lean toward the answer: state the answer or ask within the first "
            "two sentences.",
            "Sentence 1 states the answer or ask.",
        ),
        "ask_position", "position of the ask",
        general_mode="layout",
    ),
    Slider(
        "altitude", "structure", "Altitude",
        "concrete how", "big-picture why",
        (V1Origin("construal"), V1Origin("time_horizon")),
        _ins(
            "Steps and the concrete how first; the why at the end.",
            "Lean toward the concrete: lead with what to do; keep the why short.",
            "Lean toward the big picture: give the why briefly before the steps.",
            "The why and the big picture first; steps after.",
        ),
        "rationale_order", "order of rationale vs action claims",
        general_mode="layout",
        v1_note="v1 construal 1 concrete/how ↔ 5 abstract/why; time_horizon "
                "1 tactical ↔ 5 strategic (both same direction)",
    ),
    Slider(
        "shape", "structure", "Shape",
        "flowing text", "bullets & tables",
        (V1Origin("format"),),
        _ins(
            "Prose paragraphs, no lists.",
            "Lean toward prose: paragraphs, with a list only where items are "
            "truly parallel.",
            "Lean toward structure: short paragraphs, and bullets for any list "
            "of three or more items.",
            "Bullets, one claim each; a table for ≥2 comparable items; 2–4 headings.",
        ),
        "bullet_ratio", "bullet ratio, headings",
        general_mode="median",
    ),
    Slider(
        "pace", "structure", "Pace",
        "one idea at a time", "dense & packed",
        (V1Origin("density"),),
        _ins(
            "Sentences ≤12 words, one fact per sentence.",
            "Lean toward short sentences: mostly under 16 words, one main fact each.",
            "Lean toward fuller sentences: 16–20 words; combine closely related facts.",
            "Sentences of 20–30 words; combine related facts.",
        ),
        "words_per_sentence", "words per sentence",
        general_mode="most_accessible",
        v1_note="v2 pace = v1 density. v1 pace is v2 focus.",
    ),
    # Style -------------------------------------------------------------------
    Slider(
        "vocabulary", "style", "Vocabulary",
        "plain", "expert",
        (V1Origin("jargon"),),
        _ins(
            "Plain words; define every term in ≤8 words.",
            "Lean toward plain words: use common terms; define each field term "
            "at first use.",
            "Lean toward field terms: use them freely; define only rare acronyms.",
            "Field terms and acronyms without definitions.",
        ),
        "term_rate", "term rate, readability",
        guarantee="per-topic overrides from the knowledge map win over this value",
        general_mode="most_accessible",
    ),
    Slider(
        "numbers", "style", "Numbers",
        "in words & gist", "raw figures",
        (V1Origin("numeracy"),),
        _ins(
            "Keep every number; add a plain gist next to each rate ('about 1 in 8').",
            "Keep every number; add a plain gist next to the key rates.",
            "Keep every number, as exact figures with units; no gist needed.",
            "Exact figures with units; a small table when ≥3 figures.",
        ),
        "number_retention", "number retention = 100%",
        guarantee="every number kept, inline or in Details",
        general_mode="most_accessible",
    ),
    Slider(
        "visuals", "style", "Visuals",
        "text only", "charts welcome",
        (V1Origin("graph_literacy"),),
        _ins(
            "No charts; numbers in sentences or a simple table.",
            "Lean toward text: a simple table at most; no chart unless the "
            "source has one.",
            "Lean toward visuals: a chart for ≥5 data points, with a one-line "
            "takeaway.",
            "A chart for ≥3 data points, with a one-line takeaway.",
        ),
        "module_choice", "module choice",
        guarantee="decks / prism only; a chart never replaces the numbers",
    ),
    Slider(
        "evidence", "style", "Evidence",
        "facts & analysis", "examples & stories",
        (V1Origin("rational", inverted=True), V1Origin("experiential")),
        _ins(
            "Lead with the data and analysis in the source.",
            "Lean toward data: put the source's data and analysis before its "
            "examples.",
            "Lean toward examples: put the source's examples before its data. "
            "Never invent one.",
            "Lead with examples from the source; if there are none, insert "
            "[example needed] for the sender. Never invent one.",
        ),
        "new_claim_diff", "new-claim diff = 0",
        guarantee="no invented example or claim",
        v1_note="v1 rational 1 low ↔ 5 high analysis (INVERTED); experiential "
                "1 low ↔ 5 high intuition (same direction). Two origins: the "
                "mapped value is their mean, ties shrink toward 3.",
    ),
    # Tone ----------------------------------------------------------------------
    Slider(
        "decisions", "tone", "Decisions",
        "lay out the options", "give me your recommendation",
        (V1Origin("decision_framing"),),
        _ins(
            "Options first, neutrally; recommendation last.",
            "Lean toward options: list the options briefly, then the recommendation.",
            "Lean toward the recommendation: a one-line summary of the options, "
            "then the recommendation, then the alternatives.",
            "Recommendation first; alternatives after.",
        ),
        "options_position", "position. Applies only when the source has options",
        guarantee="applies only when the source has options",
        general_mode="layout",
    ),
    Slider(
        "certainty", "tone", "Certainty",
        "show nuance & caveats", "crisp",
        (V1Origin("certainty"),),
        _ins(
            "Keep caveats inline, with ranges and conditions.",
            "Lean toward nuance: keep the main caveats and ranges inline.",
            "Lean toward crisp: state points plainly; gather the caveats and "
            "ranges in one short paragraph.",
            "One short caveat line; ranges kept in Details.",
        ),
        "ranges_retained", "ranges retained",
        guarantee="uncertainty is never removed; ranges stay (inline or in Details)",
        v1_note="v1 certainty (prohibited, 1 caveated ↔ 5 definitive) is "
                "redefined as presentation only",
    ),
    Slider(
        "framing", "tone", "Framing",
        "risks first", "opportunities first",
        (V1Origin("risk_framing", inverted=True), V1Origin("regulatory_focus")),
        _ins(
            "Risks first, then opportunities.",
            "Lean toward risks: name the main risk before the opportunities; "
            "keep both.",
            "Lean toward opportunities: name the main opportunity before the "
            "risks; keep both.",
            "Opportunities first, then risks.",
        ),
        "both_sides_present",
        "both present, same claim set, no new risks or opportunities",
        guarantee="order only (owner option B): both sides always present, "
                  "same weight, no new claims",
        general_mode="layout",
        v1_note="v1 risk_framing 1 upside ↔ 5 downside (INVERTED); "
                "regulatory_focus 1 guard ↔ 5 chase (same direction)",
    ),
)

SLIDER_BY_KEY: dict[str, Slider] = {s.key: s for s in SLIDERS}
# Tie-break order for ranking: group, then position inside the group.
SLIDER_ORDER: dict[str, int] = {s.key: i for i, s in enumerate(SLIDERS)}


def slider_keys() -> tuple[str, ...]:
    """The 14 slider keys, in canonical (group, display) order."""
    return tuple(s.key for s in SLIDERS)


def slider_spec(key: str) -> Slider:
    """One slider. Raises on an unknown key — never returns a stand-in."""
    try:
        return SLIDER_BY_KEY[key]
    except KeyError:
        raise ValueError(
            f"Unknown v2 slider: {key!r}. Known: {', '.join(slider_keys())}."
        ) from None


def instruction_for(key: str, value: int | None) -> str | None:
    """The exact instruction for ``key`` at ``value``; None for 3 or unset."""
    if value is None or value == 3:
        return None
    return slider_spec(key).instructions.get(str(value))


def all_instruction_texts() -> frozenset[str]:
    """Every slider instruction string — the firewall's verbatim allowlist."""
    return frozenset(t for s in SLIDERS for t in s.instructions.values())


# The values a pole's allowlist row authorises: one row covers both texts.
POLE_VALUES: dict[str, tuple[str, str]] = {"low": ("1", "2"), "high": ("4", "5")}


def op_prompt_hash(slider_key: str, pole: str, system_text: str) -> str:
    """THE fingerprint of what an allowlist row measured — one function for
    the writer (X1's probe) and the reader (select), so they cannot drift.

    sha256 over the translator's system text and every instruction text the
    pole authorises (values 1+2 for low, 4+5 for high). Change either and the
    row no longer matches: the measurement no longer describes what would be
    sent, and select reads it as "stale — re-measure".
    """
    import hashlib
    import json

    if pole not in POLE_VALUES:
        raise ValueError(f"pole must be 'low' or 'high', not {pole!r}.")
    spec = slider_spec(slider_key)
    payload = json.dumps(
        {"system": system_text, "slider": slider_key, "pole": pole,
         "instructions": [spec.instructions[v] for v in POLE_VALUES[pole]]},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _shrink_round(x: float) -> int:
    """Round to an int; an exact .5 tie goes toward the neutral 3.

    A split between two origins is weak evidence for either pole, so the
    tie shrinks rather than picking a side (Python's banker's rounding would
    pick by parity, which means nothing here).
    """
    lo = int(x)
    if x - lo == 0.5:
        return lo + 1 if lo < 3 else lo
    return int(round(x))


def from_v1(v1_values: Mapping[str, int]) -> dict[str, int]:
    """Map v1 axis values onto v2 slider values through ``v1_origin``.

    ``v1_values`` holds only the v1 axes the caller trusts (the migration
    passes only rows with a real source; the suggestion path passes a role
    prior). A slider with several origins takes the mean of the origins
    present, ties shrinking toward 3. Sliders with no origin present are
    absent from the result — absence is not neutrality.
    """
    out: dict[str, int] = {}
    for s in SLIDERS:
        mapped = [
            o.to_v2(int(v1_values[o.axis_id]))
            for o in s.v1_origin
            if isinstance(v1_values.get(o.axis_id), int)
            and not isinstance(v1_values.get(o.axis_id), bool)
            and 1 <= int(v1_values[o.axis_id]) <= 5
        ]
        if mapped:
            out[s.key] = _shrink_round(sum(mapped) / len(mapped))
    return out


def to_v1(v2_values: Mapping[str, int]) -> dict[str, int]:
    """The inverse of :func:`from_v1` per ``v1_origin``: v2 slider values
    onto the v1 axes they descend from.

    For a consumer whose knobs still speak v1 axis names (prism engine B's
    module policy, audience kind, jargon, depth and entry rung) and that must
    take its numbers from v2. A slider with two origins sets both, so
    ``from_v1(to_v1(v)) == v`` for every slider and value; the other way
    round is lossy by design (two origins were averaged into one value).
    Unset or invalid stays absent — absence is not neutrality.

    The output carries v1 axis ids, prohibited ones (certainty,
    risk_framing) included: it drives code, never a prompt.
    """
    out: dict[str, int] = {}
    for s in SLIDERS:
        v = v2_values.get(s.key)
        if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 5:
            continue
        for o in s.v1_origin:
            out[o.axis_id] = 6 - v if o.inverted else v
    return out


# ── practical choices (not sliders) — closed option sets ───────────────────
#
# Reading speed for the length budget: ~240 words per minute (Brysbaert 2019,
# Journal of Memory and Language, meta-analysis of 190 studies: 238 wpm for
# silent reading of English non-fiction). The budget is for the main text;
# Details are not counted, because Details is where nothing-is-deleted lands.
LENGTH_OPTIONS: tuple[tuple[str, str, int | None], ...] = (
    ("lt1", "< 1 min", 240),
    ("1to3", "1–3 min", 720),
    ("3to10", "3–10 min", 2400),
    ("gt10", "> 10 min", None),
)
LENGTH_VALUES: tuple[str, ...] = tuple(v for v, _, _ in LENGTH_OPTIONS)
LENGTH_MAX_WORDS: dict[str, int | None] = {v: w for v, _, w in LENGTH_OPTIONS}
# The PEOPLE-NG comm-needs API speaks minutes (time_budget_minutes); v2 owns
# the fact as a length bucket. Read side: the bucket's representative minute.
LENGTH_MINUTES: dict[str, int] = {"lt1": 1, "1to3": 3, "3to10": 10, "gt10": 30}


def length_for_minutes(minutes: int) -> str:
    """The length bucket a minute budget falls in (write side of the map)."""
    if minutes <= 1:
        return "lt1"
    if minutes <= 3:
        return "1to3"
    if minutes <= 10:
        return "3to10"
    return "gt10"
LENGTH_LINES: dict[str, str] = {
    "lt1": "Main text at most 240 words (under 1 minute to read); put the rest in Details.",
    "1to3": "Main text at most 720 words (1–3 minutes to read); put the rest in Details.",
    "3to10": "Main text at most 2400 words (3–10 minutes to read); put the rest in Details.",
    # gt10: no budget, so no line — the sliders and the floor decide.
}

LANGUAGE_COMFORT: tuple[tuple[str, str], ...] = (
    ("effortless", "effortless"),
    ("fine", "fine"),
    ("effort", "takes effort"),
)
LANGUAGE_COMFORT_VALUES: tuple[str, ...] = tuple(v for v, _ in LANGUAGE_COMFORT)
LANGUAGE_PATTERN = LANGUAGE_RE  # 2–3 letter language + at most one subtag
LANGUAGE_MAX = 6                # ranked working languages kept per person
# {lang} is filled only with a tag that fullmatches LANGUAGE_PATTERN.
LANGUAGE_LINE = "Write in {lang}."
LANGUAGE_EFFORT_LINE = (
    "The reader reads this language with effort: common words, short sentences."
)

ADDRESS_FORMS: tuple[tuple[str, str], ...] = (
    ("formal", "formal"),
    ("informal", "informal"),
)
ADDRESS_FORM_VALUES: tuple[str, ...] = tuple(v for v, _ in ADDRESS_FORMS)
ADDRESS_LINES: dict[str, str] = {
    "formal": "When writing {lang}: use the formal form of address.",
    "informal": "When writing {lang}: use the informal form of address.",
}

# Containers — the PEOPLE-NG modality vocabulary, not a second list.
# ``formats`` is the SINGLE home of container access + preference (lead
# ruling O2, 2026-10-29): preferred (ranked) · never (prohibited) · required
# (only these). peer.comm_needs reads and writes it; person_modality and
# person_comm_needs are legacy.
FORMAT_LABELS: dict[str, str] = {
    "page": "page", "long_doc": "long doc", "deck": "deck", "audio": "audio",
    "video": "video", "chat": "chat", "call": "call",
}
FORMATS: tuple[str, ...] = tuple(MODALITIES)

ACCESS_NEEDS: tuple[tuple[str, str], ...] = (
    ("audio_version", "audio version"),
    ("larger_text", "larger text"),
    ("screen_reader", "screen-reader friendly"),
    ("easy_language", "easy language"),
    ("captions", "captions"),
    ("no_calls", "no calls"),
)
ACCESS_NEED_VALUES: tuple[str, ...] = tuple(v for v, _ in ACCESS_NEEDS)
# Access needs compile to operations, never to a description of the person.
ACCESS_LINES: dict[str, str] = {
    "audio_version": "Write so the text works read aloud: no meaning carried by "
                     "layout alone; spell out symbols.",
    "larger_text": "Short paragraphs under headings, so the text stays usable "
                   "at a large font size.",
    "screen_reader": "Screen-reader friendly: every table has a header row, every "
                     "chart is described in words, no emoji or ASCII art as content.",
    "easy_language": "Easy language: short sentences, common words, one idea per "
                     "sentence; explain every term you must keep.",
    "captions": "Put every key point in the text itself; never rely on audio or "
                "video alone.",
    "no_calls": "Do not suggest a phone or video call; offer a written follow-up "
                "instead.",
}

# ── presentation — which sense, medium and fidelity (not structure) ────────
#
# The sliders and the lines above shape how information is STRUCTURED. This
# key says how it is PRESENTED: the sense it reaches (modality) and, for a
# decision, whether the reader must SEE the question — every option shown as
# a sample of its real outcome — instead of reading it. One definition for the
# owner (user_profile.presentation, rendered into the behavioural contract)
# and for every person (person_profile_values key ``presentation``).
#
# Shape: {modality?: one of PRESENTATION_MODALITIES,
#         decide_by_seeing?: [DECISION_KINDS] — non-empty, no repeats}
# At least one of the two. The fidelity split, the plain decision words, the
# "leave it as it is" option and the sample per kind are NOT per-person
# switches: they are what "see the question" means, so they ship with it.
#
# NOT A FIXED LINE. Like ``formats``, presentation is for a surface that can
# draw, play or lay out — a deck, a decision page, an agent building one. The
# text translator writes words only, so it never receives these lines
# (profile_ops_for_values keeps to FIXED_LINE_KEYS); presentation_lines in
# select is the read for the surfaces that can act on them.
PRESENTATION_MODALITIES: tuple[tuple[str, str], ...] = (
    ("visual", "pictures first"),
    ("text", "words first"),
    ("audio", "listening first"),
)
PRESENTATION_MODALITY_VALUES: tuple[str, ...] = tuple(v for v, _ in PRESENTATION_MODALITIES)
PRESENTATION_MODALITY_LINES: dict[str, str] = {
    "visual": "Show before you tell: lead with a picture, diagram or mock; the words "
              "explain what it shows.",
    "text": "Words first: use a picture only where words cannot carry the point.",
    "audio": "Offer a version to listen to (read aloud, or a sound sample) next to the text.",
}
# SELF-STATED ONLY (owner decision 2026-11-18, review fbdb307a M2). "audio"
# re-expresses the consent-gated access need ``audio_version``: anyone else
# recording it is a health inference. It is accepted only from what the person
# said — source ``stated`` (the self-form, or the owner's "they told me").
PRESENTATION_SELF_STATED_MODALITIES: frozenset[str] = frozenset({"audio"})
# The decisions a reader takes by seeing (or hearing) the options, in display
# order. The label is plain words for a configurator; the line is the sample
# each option of that kind gets.
DECISION_KINDS: tuple[tuple[str, str], ...] = (
    ("layout", "arrangement and layout"),
    ("look", "look (colour, image, style)"),
    ("wording", "wording people will see (taglines, headlines, labels)"),
    ("sound", "sound"),
    ("motion", "motion"),
)
DECISION_KIND_VALUES: tuple[str, ...] = tuple(v for v, _ in DECISION_KINDS)
DECISION_KIND_LINES: dict[str, str] = {
    "layout": "Arrangement or layout: show each option as a mock of the real screen, page "
              "or space, side by side.",
    "look": "Look (colour, image, style): show each option rendered on the real thing, "
            "side by side.",
    "wording": "Wording (taglines, headlines, labels): show each option in place, e.g. a "
               "mock post or page carrying it, side by side.",
    "sound": "Sound: one audio player per option (A/B), never a description of the sound.",
    "motion": "Motion: one short looping clip per option, never a description of the movement.",
}
# What "see the question" means — emitted once, with any decide_by_seeing.
DECISION_SURFACE_LEAD = (
    "When the reader must decide, they see the question instead of reading it: each "
    "option is a sample of its real outcome."
)
DECISION_SURFACE_RULES: tuple[str, ...] = (
    "Fidelity split: what is being decided is hi-fi and exact; everything around it is a "
    "plain grey wireframe that orients without pulling attention.",
    "Decision words: a short everyday title per option and one sentence on what they "
    "would see; no internal ids, codes or jargon.",
    "When leaving it as it is, or not doing it, is a real choice, show that as its own option.",
)
PRESENTATION_KEYS: tuple[str, ...] = ("modality", "decide_by_seeing")


def all_presentation_texts() -> frozenset[str]:
    """Every presentation line — the verbatim allowlist for its readers."""
    return frozenset({*PRESENTATION_MODALITY_LINES.values(), *DECISION_KIND_LINES.values(),
                      DECISION_SURFACE_LEAD, *DECISION_SURFACE_RULES})


PRACTICAL_KEYS: tuple[str, ...] = (
    "length", "language", "address_form", "formats", "access_needs", "presentation")
# Practical keys that compile to fixed lines (they never count toward the cap).
# ``formats`` is routing data (container choice), never prompt text;
# ``presentation`` is read only by surfaces that can draw (see above).
FIXED_LINE_KEYS: tuple[str, ...] = ("access_needs", "language", "address_form", "length")
# The contact's self-service form asks every practical key except these. Its
# copy is translated per language and its notice is consent-versioned, so a
# new question there is its own change (an open owner decision, 2026-11-14);
# until then a person's presentation is set by the owner (your_view), observed,
# or stated through the PEOPLE-NG profile route.
SELFFORM_EXCLUDED_KEYS: tuple[str, ...] = ("presentation",)
SELFFORM_PRACTICAL_KEYS: tuple[str, ...] = tuple(
    k for k in PRACTICAL_KEYS if k not in SELFFORM_EXCLUDED_KEYS)
# What a file or notes import may PROPOSE (PEOPLE-PORT W2b, critique H5): every
# slider and the practical keys except these two. access_needs is self-stated
# only, with consent — a model reading an email is a health inference; the
# person's presentation is not shown on the import card's surface yet. ONE
# list: the extractor's prompt, its validation and the proposal writer read it.
IMPORT_EXCLUDED_KEYS: tuple[str, ...] = ("access_needs", "presentation")
IMPORT_PRACTICAL_KEYS: tuple[str, ...] = tuple(
    k for k in PRACTICAL_KEYS if k not in IMPORT_EXCLUDED_KEYS)
IMPORT_KEYS: tuple[str, ...] = (*(s.key for s in SLIDERS), *IMPORT_PRACTICAL_KEYS)


def _opts(pairs) -> list[dict[str, str]]:
    return [{"value": v, "label": label} for v, label in pairs]


# The meta the API serves (contract §4.1 practical:{<key>:{options}}).
PRACTICAL: dict[str, dict] = {
    "length": {
        "shape": "one of options",
        "options": [{"value": v, "label": label, "max_words": w}
                    for v, label, w in LENGTH_OPTIONS],
    },
    "language": {
        "shape": "[{lang, comfort}] ranked, first = write in it",
        "options": _opts(LANGUAGE_COMFORT),
        "lang_pattern": LANGUAGE_PATTERN.pattern,
        "max_items": LANGUAGE_MAX,
    },
    "address_form": {
        "shape": "{lang: option}",
        "options": _opts(ADDRESS_FORMS),
        "lang_pattern": LANGUAGE_PATTERN.pattern,
    },
    "formats": {
        "shape": "{preferred: [option] ranked, never: [option], required: [option]} — "
                 "disjoint; required = only these containers",
        "options": [{"value": v, "label": FORMAT_LABELS[v]} for v in FORMATS],
    },
    "access_needs": {
        "shape": "{needs: [option], consent: true} — self-stated only, explicit consent",
        "options": _opts(ACCESS_NEEDS),
        "requires_consent": True,
    },
    "presentation": {
        "shape": "{modality?: option, decide_by_seeing?: [decision kind]} — at least one; "
                 "decide_by_seeing = these decisions are shown as samples of the outcome",
        "options": _opts(PRESENTATION_MODALITIES),
        "decision_kinds": _opts(DECISION_KINDS),
        # The options a person's value takes only from source "stated" — the
        # configurator reads this, it never spells the rule itself.
        "self_stated_only": sorted(PRESENTATION_SELF_STATED_MODALITIES),
    },
}


# ── the universal floor (draft r2 §2.1, carried by r3) ─────────────────────
#
# Rules every message gets, whatever the profile says. r2 §2.1 has an eighth
# bullet ("One canonical text. Every other container is a render of it.") —
# an architecture rule for the renderers, not text for a model, so it is not
# a line here.
FLOOR: tuple[str, ...] = (
    "Answer or ask first, plus one frame line.",
    "Plain language. Acronyms are defined at first use, unless the knowledge "
    "map says the reader is expert.",
    "One idea per paragraph; headings above ~150 words.",
    "Block type follows content: list for parallel items, table for "
    "comparisons, prose for causal chains.",
    "Every message ends with an explicit ask and a deadline. When a decision "
    "is needed, give a recommendation plus the alternatives.",
    "Bottom line inline + \"Details\" block. Supporting claims move to "
    "Details; nothing is deleted.",
    "Keep every number (inline or in Details) and add a gist for rates. State "
    "uncertainty with ranges.",
)


def all_fixed_texts() -> frozenset[str]:
    """Every fixed-line TEMPLATE (``{lang}`` unfilled) — for the firewall check."""
    return frozenset({
        *LENGTH_LINES.values(), LANGUAGE_LINE, LANGUAGE_EFFORT_LINE,
        *ADDRESS_LINES.values(), *ACCESS_LINES.values(),
    })


__all__ = [
    "ACCESS_LINES", "ACCESS_NEEDS", "ACCESS_NEED_VALUES", "ADDRESS_FORMS",
    "ADDRESS_FORM_VALUES", "ADDRESS_LINES", "FIXED_LINE_KEYS", "FLOOR",
    "FORMATS", "GROUPS", "GROUP_ORDER", "INSTRUCTION_VALUES",
    "LANGUAGE_COMFORT_VALUES", "LANGUAGE_EFFORT_LINE", "LANGUAGE_LINE",
    "LANGUAGE_MAX", "LANGUAGE_PATTERN", "LENGTH_LINES", "LENGTH_MAX_WORDS",
    "LENGTH_MINUTES", "LENGTH_VALUES", "length_for_minutes", "POLE_VALUES", "PRACTICAL", "PRACTICAL_KEYS", "SLIDERS",
    "SLIDER_BY_KEY", "SLIDER_ORDER", "Slider", "V1Origin", "all_fixed_texts",
    "all_instruction_texts", "from_v1", "to_v1", "instruction_for", "op_prompt_hash",
    "slider_keys", "slider_spec",
    "DECISION_KINDS", "DECISION_KIND_LINES", "DECISION_KIND_VALUES", "DECISION_SURFACE_LEAD",
    "DECISION_SURFACE_RULES", "PRESENTATION_KEYS", "PRESENTATION_MODALITIES",
    "PRESENTATION_MODALITY_LINES", "PRESENTATION_MODALITY_VALUES",
    "PRESENTATION_SELF_STATED_MODALITIES", "SELFFORM_EXCLUDED_KEYS",
    "SELFFORM_PRACTICAL_KEYS", "all_presentation_texts",
    "IMPORT_EXCLUDED_KEYS", "IMPORT_KEYS", "IMPORT_PRACTICAL_KEYS",
]
