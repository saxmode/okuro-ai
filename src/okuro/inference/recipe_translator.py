# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The Recipe's translator (okuro-produce; owner decisions ccaee1b0,
#          2b79910e, 012c044f): when a Recipe carries a translator
#          (prompt.rewrite.llm true) a user's words never reach its model as
#          written — ONE call to the language model okuro.bridge routes to,
#          with the Recipe's own prompt block as the instruction, turns them
#          into the prompt that model reads best. Quick and Best alike. Generic:
#          okuro carries no model knowledge here — what a model needs is the
#          Recipe's data, researched by the onboarding run. prompt_step is THE
#          prompt step of every Recipe run (Make and test batches through
#          media/module_runner; the generation facade): the translator, then
#          the Recipe's deterministic rewrite (recipe_graph.rewrite_positive).
#          Translations are REMEMBERED (okuro.db recipe_translations,
#          migration 214): the same words under an unchanged translator and
#          route get the same model words back — Quick and Best, a seed pair,
#          Recipe versions that did not change the prompt block.
#          "Change it" (owner decision C, 2026-10-18): the owner's notes on a
#          Made result travel WITH the original words in the message, under one
#          generic change instruction (CHANGE) — the memo keys on them.
#          Package B (owner decision 1d8e7d64): the words the model got for
#          that result ride along as the BASE the change edits (CHANGE_ON_BASE),
#          so pose, framing and background text stay; no base -> the message
#          of before.
#          Model shelf M1 (owner decision 53352c1a): given the Module's
#          CONFIRMED kinds (data), the answer carries ONE more line naming
#          the kind of the person's words (KIND_ANSWER); it is read strictly
#          (split_kind_line) and taken off before the model gets the words,
#          and remembered beside the translation (kind_guesses, migration 218).
#          Without kinds the instruction and the memo key are exactly as before.
#          Isolated work (okuro.extensions.isolation): the translator NAMES the
#          isolation's local model (provider and model named, so the bridge
#          never routes or falls back; its guard refuses anything not on this
#          computer), the instruction carries the isolation's line, its refusal
#          word refuses the run, and the memo rows live in its own store.
#          WP A6b (gaps b7, a4): after the prompt the answer MAY carry the
#          translator's own lines — ASPECT (W:H), PARAMS (a one-line JSON
#          object) and WORDS TOO WEAK (a notice for the person) — read by a
#          strict text contract (split_structured; any provider, no
#          response_format), always taken off the words, kept in the memo row
#          (migration 229). Anything malformed is words only, never an error.
#          The memo's key stays the instruction WITHOUT that contract, so every
#          translation remembered before it is still reused. dry_run: one
#          version + words -> what its test batch would send; it only SEEDS
#          the memo (remembered words come back, never replaced — review B1);
#          no lease, no GPU; MCP recipes_translate, CLI `okuro recipes translate`.
# index:
#   class TranslatorFailed  (the run fails — the words are never sent as written)
#   def has_translator      (prompt block -> does the Recipe translate?)
#   KIND_MARKER / KIND_ANSWER / def kinds_text / def split_kind_line (the kind line:
#                            asked only with a Module's confirmed kinds; strict read;
#                            never left in the words the model gets)
#   ASPECT_MARKER / PARAMS_MARKER / WEAK_MARKER / STRUCTURED_ANSWER / def split_structured
#                            (WP A6b: the translator's own lines after the prompt; strict
#                            read; a notice may wrap; never left in the words; malformed =
#                            words only)
#   class Translation       (translate's answer: the dict of before + .text / .aspect /
#                            .params / .notice)
#   def instruction         (prompt block [+ kinds] -> the memo's identity; structured=True
#                            -> the system prompt the language model gets)
#   def route               (the bridge's (provider, model) for the capability, BEFORE the call)
#   def deterministic       (did / can that route honour temperature 0? the bridge says)
#   def memo_key            (instruction + message + route -> the memo's key)
#   def memo_key_of / recall (Studio v2 translate preview: the key a translation of these
#                            words sits under on the route that answered; that row, read only)
#   CHANGE / def notes_of   (the generic change instruction; the notes a run carries)
#   CHANGE_ON_BASE / def base_of (the instruction with a base; a result's prompt step -> (base, why))
#   def translate           (words [+ notes [+ base]] + prompt block [+ kinds] -> the model's prompt
#                            [+ the kind]; memo or one bridge call; ``pinned``: a preview
#                            ticket's memo row, when it holds these words)
#   def recall_kind / remember_kind (the kind memo, kind_guesses — also the short guess call's)
#   def recalled_kind       (read-only: the kind translate would answer these words from the memo)
#   HELD_FOR_LIVE / def live_reads (the owner-only rule: a live or tested version carries
#                            this prompt block, so fresh=True only seeds — never replaces what
#                            it reuses or what its verdict saw)
#   def remembered          (read-only: would translate answer these words from the memo? —
#                            Prompt Sets P3 counts a run's fresh translations before the yes)
#   VARIANT / VARIANT_SET / def variant_of ("More of this" with a count: a take's place in
#                            the message and the memo key — every result its own prompt from the
#                            same words; "new prompts": a new set, its name in the message too)
#   def prompt_step         (Recipe + quality + words [+ notes [+ base]] -> {words, sent, translated, reuse,
#                            translator[, translation][, changes, base[, base_why]]
#                            [, aspect][, params][, notice]}; a note on a Recipe without a
#                            translator refused)
#   def dry_run             (WP A6b, gap a4: Recipe version + words [+ quality, mode] -> the
#                            prompt step its test batch would run; remembered words come
#                            back, new ones are seeded, nothing is replaced — memo:
#                            remembered | seeded | none; no lease, no GPU, no model run)
# AGENT_HEADER_END -->
"""Translate a user's words into the prompt a Recipe's model reads best.

**Where the knowledge lives.** In the Recipe: its ``prompt`` block holds the
dialect, the researched rules (each with its source and grade), the template,
examples and — optionally — a researched system prompt (``rewrite.system``,
e.g. the one a model's makers ship with their prompt upsampler). This module
only hands that block to a language model and keeps the answer.

**One call, the bridge decides the model.** ``okuro.bridge.invoke`` with the
capability name only — no provider pinned. The owner's routing table says
which provider serves ``prompt-translation`` (owner, 2026-10-16: "Translation
can go through cloud until i have a model that is fitting for such a task").
Moving it to a local model later is one config line (``routing`` or
``prefer_local`` in the inference block), never a code change — or, for Make
alone, the person's own switch: an activated text model registered as the local
prompt assistant (inference/prompt_assistant) is then NAMED on Make's calls.

**Failure is a failure.** A translator that cannot answer (no local model, an
error, an empty answer) raises :class:`TranslatorFailed`; the caller fails the
run with that message. The words are never sent to the model as written when
the Recipe says they must be translated (owner rule ccaee1b0).

**The same input gets the same words.** Every comparison of fixed inputs —
Quick vs Best, seed A vs seed B, Recipe vN vs vN+1 in an improve round —
needs the translation to hold still. Temperature cannot promise that: the
bridge hands it to a local-http model only, and the cloud route (the claude
CLI) has no temperature flag (MEASURED 2026-10-16: the same words twice gave
132 vs 129 words). So a translation is remembered under
:func:`memo_key` — the translator's instruction text (the Recipe's whole
prompt block as the translator sees it), the message (mode name + the exact
words) and the route that answered — and the next run with the same key
reuses it. A Recipe version that changed its prompt block, another route or
another mode translates fresh; ``fresh=True`` re-translates on purpose (an
onboarding agent's matrix test) and keeps the new words — but never over the
words a LIVE Recipe reuses. The key carries no version, so a draft, a test
batch or a dry run whose prompt block is a live version's reads that live
Recipe's rows; only the owner's own action on the live Recipe (a Make with new
words, Change it, an improve round — each a NEW key) may change what it gets.
Every write here is first-write-wins except ``fresh=True`` on a prompt block
no live version carries (:func:`live_reads`). The quality is not
part of the message: Quick and Best translate alike, so one translation
serves both; a Recipe's per-quality verbatim fields apply after it. The run
record says ``reuse: fresh | reused`` and whether the route can be
deterministic at all (``translator.deterministic``).

**A change of a result ("Change it").** The owner looks at a Made result and
writes a note ("make the fox white"). The note goes to the SAME translator
with the ORIGINAL words, under one generic instruction (:data:`CHANGE`) that
says nothing about any model: work the change into the description, keep the
rest. It rides in the message, so the memo keys on it — the same note gets the
same model words back, a new note translates fresh. Several notes (a change of
a change) go in order, oldest first. Only a Recipe that translates can take a
note: without a translator there is no one to work it in, and appending it
verbatim would send words the Recipe never researched — refused.

**The change edits the last description (package B).** From the person's
short words alone the translator re-invents everything the note does not name
(MEASURED on the first GPU proof: the scarf landed, pose, framing and
background drifted). So a change also carries a BASE: the words the model got
for the result being changed (:func:`base_of` reads them from that result's
prompt step). The message then has three blocks — the person's words, the
words the model got last time, the note(s) — and :data:`CHANGE_ON_BASE` says
to start from that description and merge in only what the note names. The
base rides in the message, so the memo keys on it: the same base and note
reuse, another base translates fresh. A result whose words cannot serve as a
base (no translator made them, none were kept, or they carry the Recipe's
fixed words and the translator's own were not kept apart) gives no base: the
change runs as before, and the record says ``base: null`` with the reason.

**The kind of the words (model shelf M1).** A Module may have a list of
kinds — data the owner confirmed, never code. Make picks the model by kind,
so the kind is read from the words on the call that already happens: given
the kinds, the instruction asks for ONE more line at the end of the answer,
:data:`KIND_MARKER` and one id of the list (or :data:`KIND_UNSURE`). The
answer contract is this module's (:data:`ANSWER`), so the kind line is
asked here too, generic: the ids come from the Module's data. The line is
read strictly (:func:`split_kind_line` — one line, last, a listed id; else
no kind) and every line that looks like it is taken off: the model never
gets it. The kinds are part of the instruction, so the memo keys on them:
without kinds the instruction and the key are byte-identical to before; a
Module whose list is confirmed or edited translates its words once afresh.

**The translator's own lines (WP A6b).** Words alone cannot say "these words
want a wide frame" or "these words are too weak for this model". So the
language model may add, after the prompt, up to three lines of its own
(:data:`STRUCTURED_ANSWER`): :data:`ASPECT_MARKER` ``W:H``,
:data:`PARAMS_MARKER` a one-line JSON object of setting names and values, and
:data:`WEAK_MARKER` a notice for the person — what their words miss and what
the model needs instead. It is information, never a refusal: the prompt is
still written and sent. The contract is TEXT, read the same way whichever
provider answered (only a local-http route honours ``response_format``, so a
structured reply format would bind one provider). :func:`split_structured`
reads it strictly — a part is read only from the trailing lines and only when
its marker appears once with a well-formed value — and takes every line that
looks like one off the words, wherever it stands, so the model never gets it.
A notice may run over several lines: it owns every line after its marker up to
the next marker, kind line or the end, and none of them reaches the model —
unless that would leave no prompt at all (a notice written BEFORE the prompt):
then the notice is its own line only and the rest is the prompt.
Anything else is words only; nothing here raises. The parts ride in the memo
row (migration 229) and in the run's prompt step.

The memo's key is :func:`instruction` WITHOUT that contract: the contract is
okuro's answer format, not the Recipe's translator, and every translation
remembered before it existed must keep coming back unchanged (the memo is the
determinism). A row from before has no parts; a ``fresh=True`` translation
asks again and keeps them.

**A dry run (WP A6b, gap a4).** :func:`dry_run` runs the prompt step a test
batch of one Recipe version would run — the same view of the version, the same
mode, no kinds — and only SEEDS the memo: words that already have remembered
words under that key (a live Recipe's, a test batch's — the key carries no
version) get those back and nobody is asked; other words are translated once
and remembered with the first-write-wins insert, so the batch gets exactly
these words. A dry run never replaces remembered words: that would change what
a live Recipe's next Make sends. It takes no lease and starts nothing on a
GPU; the model never runs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import Callable, Iterable, Optional

from okuro.inference.recipe_graph import rewrite_positive

log = logging.getLogger(__name__)

#: No provider is pinned: the bridge's routing table for the capability
#: decides (owner decision acde8bdd, 2026-10-16 — cloud until a fitting local
#: model exists; then ``routing: {prompt-translation: local}`` in config).
PROVIDER = None
#: The capability NAME picks the model tier (bridge/providers.tier_for): no
#: prefix -> "standard". Deliberate (convention c31de4df): translating a
#: person's words under a Recipe's researched rules is the product's quality
#: core — every fine rule must land — and it runs once per Make, so the
#: standard tier is the money-efficient floor; "fast-" was measured to miss a
#: rule (quotation marks around text to draw, 2026-10-16).
CAPABILITY = "prompt-translation"
#: Greedy decoding, sent on every call. Whether the route honoured it is the
#: bridge's report (result["params"]); the claude CLI has no temperature flag
#: and says so. What keeps the words still on every route is the memo.
TEMPERATURE = 0.0
#: The GENERATION bound of one translation (a cloud CLI spawns a process).
#: Waiting for a local writer's GPU grant is NOT in it: at okuro's gateway that
#: is phase 1 (bridge.local.wait_ready — patient, the broker's deadline, kept
#: alive). Measured 2026-11-15: as one socket timeout for both, 180 s cut the
#: translator while the broker still waited for a render to end (HTTP 503 /
#: client timeout -> the Make job failed).
TIMEOUT_S = 180
#: why the translator asks okuro's gateway (GET /okuro/callers, the GPU page)
PURPOSE = "Make · translating"

#: The generic frame around a Recipe's prompt block. Says what the job is and
#: the shape of the answer — nothing about any model.
FRAME = (
    "You translate a person's words into the prompt one generative model works best "
    "with. The model's Recipe below says how this model reads words: its dialect, its "
    "rules (each with its source), its template, its examples. Apply them to these "
    "words. Keep everything the person asked for — the subject, the intent, every "
    "detail they named — and add only what the Recipe's rules call for. Never "
    "contradict the person's words.")
#: Shared semantics are mandatory even when a Recipe supplies its own system.
FIDELITY = (
    "Request fidelity: the Recipe defines HOW to express the request, not a different "
    "request. Preserve the subject, actions, relationships, named details, negations, "
    "and degree of specificity. Do not silently omit, generalize, soften, or substitute "
    "requested details. Defaults and reference-preservation rules fill only unspecified "
    "parts; they must not undo an explicitly requested change. Research and examples "
    "are guidance, not permission to replace the person's intent. Before answering, "
    "compare the complete request (including change notes) with your prompt. If you "
    "cannot preserve a secondary detail, still translate the main instructions and add "
    "a PROMPT CHANGES: line explaining exactly what changed or was omitted and why. "
    "Do not block a usable translation for a fidelity difference. Never claim that "
    "a changed detail was preserved. Existing safety and refusal instructions still apply.")

#: The answer contract: the prompt alone, because it is sent to the model as is.
ANSWER = ("Reply with the prompt only, exactly as the model should receive it: no "
          "title, no quotation marks, no explanation, no notes.")
_UNFULFILLED_LINE = re.compile(
    r"^[\s>*_`\"'#-]*request\s+not\s+preserved[\s*_`\"']*[:=](?P<value>.*)$",
    re.IGNORECASE)
#: The generic change instruction of "Change it" (owner decision C): the
#: person saw what their words made and asks for a change. Nothing about any
#: model or Module — the Recipe's own rules still say how its model reads.
CHANGE = ("They saw the result of these words and ask for this change. Merge the change "
          "into the original description; keep everything else as it was.")
#: Package B (owner decision 1d8e7d64): the head of the base block — the
#: words the model got for the result being changed.
BASE_HEAD = "The words the model got last time:"
#: The change instruction when a base rides along: start from the last
#: description, merge only the change. Generic — no model or Module.
CHANGE_ON_BASE = ("They saw the result of the words the model got last time and ask for this "
                  "change. Start from those words: merge in only what the change names and "
                  "keep everything else exactly as it was.")
#: Why a change has no base (recorded as ``base_why`` beside ``base: null``).
NO_BASE_TRANSLATED = "the last result's words were not written by its Recipe's translator"
NO_BASE_KEPT = "the last result kept no record of the words its model got"
NO_BASE_FIXED = ("the words the last result's model got include its Recipe's fixed words, "
                 "and its record does not keep the translator's own words apart")
NO_BASE_GIVEN = "no words from the last result were given"
#: A note on a Recipe that cannot work it into the words (no translator).
NO_TRANSLATOR = ("has no translator, so a change note cannot be worked into its words "
                 "(nothing was sent to the model)")
#: Model shelf M1: the head of the kind line, and the answer when no listed
#: kind clearly fits. Generic — the ids are the Module's data.
KIND_MARKER = "KIND:"
KIND_UNSURE = "unsure"
#: The kind line's contract, after :data:`ANSWER` (asked only with kinds).
KIND_ANSWER = ("Then add one last line of its own: {marker} followed by the one id from the "
               "list below that fits the person's words best, or {marker} {unsure} when no "
               "id clearly fits. That line is taken off before the model gets the prompt.")
#: Any line that looks like a kind line, however it is dressed (markdown,
#: quotes, a bullet, another case, "=" for ":"). Every such line is taken off.
_KIND_LINE = re.compile(r"^[\s>*_`\"'#-]*kind[\s*_`\"']*[:=](?P<value>.*)$", re.IGNORECASE)
#: What may dress the id itself; stripped before the id is compared.
_KIND_DRESS = " \t*_`\"'.,;:!()[]"

#: WP A6b: the markers of the translator's own lines after the prompt.
#: Generic — nothing about any model; the values come from the Recipe's rules.
ASPECT_MARKER = "ASPECT:"
PARAMS_MARKER = "PARAMS:"
WEAK_MARKER = "WORDS TOO WEAK:"
CHANGES_MARKER = "PROMPT CHANGES:"
#: The contract of those lines, after :data:`ANSWER` and before the kind line's.
STRUCTURED_ANSWER = (
    "After the prompt you may add up to four lines of your own. Each is ONE line that "
    "starts with its marker exactly as written here. Add one only when it applies; "
    "they are taken off before the model gets the prompt.\n"
    f"{ASPECT_MARKER} W:H — the frame shape the person's words or the Recipe's rules call "
    "for, as two numbers (for example 16:9).\n"
    f"{PARAMS_MARKER} a JSON object on one line, setting name to value — only for a setting "
    "the Recipe's rules say these words need.\n"
    f"{WEAK_MARKER} one or two plain sentences to the person when their words cannot steer "
    "this model to what they ask: what is missing and what the model needs instead. Still "
    "write the best prompt you can above it.\n"
    f"{CHANGES_MARKER} plain sentences explaining meaningful changes, omissions or "
    "approximations in the translation. Still write the usable prompt above it; "
    "these comments are shown with the generation, never sent as model instructions.")
#: The parts a structured answer can carry (the record's and the result's keys).
PARTS = ("aspect", "params", "notice")
#: Any line that looks like one of those lines, however it is dressed (markdown,
#: quotes, a bullet, another case, "=" for ":"). Every such line is taken off.
_PART_LINE = re.compile(
    r"^[\s>*_`\"'#-]*(?P<marker>aspect|params|words\s+too\s+weak|prompt\s+changes)[\s*_`\"']*[:=](?P<value>.*)$",
    re.IGNORECASE)
#: ASPECT's value: two positive numbers, W:H (ASCII digits only).
_ASPECT = re.compile(r"^([0-9]{1,5}(?:\.[0-9]{1,3})?)\s*:\s*([0-9]{1,5}(?:\.[0-9]{1,3})?)$")
#: PARAMS' value is one JSON object of at most this many characters.
PARAMS_MAX = 2000
#: What may dress a value; stripped before it is read (a JSON value keeps its quotes).
_VALUE_DRESS = " \t*_`"
#: A notice that says there is nothing to say is no notice.
_NO_NOTICE = {"", "none", "no", "n/a", "na", "-", "nothing", "null"}


def _part_name(marker: str) -> str:
    m = " ".join(marker.lower().split())
    return "notice" if m in ("words too weak", "prompt changes") else m


def _read_aspect(value: str) -> Optional[str]:
    m = _ASPECT.match(value.strip(_VALUE_DRESS + "\"'.,;()[]"))
    if not m or float(m.group(1)) <= 0 or float(m.group(2)) <= 0:
        return None
    return f"{m.group(1)}:{m.group(2)}"


def _read_params(value: str) -> Optional[dict]:
    raw = value.strip(_VALUE_DRESS)
    if len(raw) > PARAMS_MAX:
        return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(got, dict) or not got:
        return None
    for k, v in got.items():
        if not str(k).strip() or isinstance(v, (dict, list)) or v is None:
            return None
        if isinstance(v, float) and not math.isfinite(v):     # NaN / Infinity
            return None
    return got


def _read_notice(value: str) -> Optional[str]:
    out = value.strip(_VALUE_DRESS + "\"'")
    return None if out.lower().strip(" .!") in _NO_NOTICE else out


_READ = {"aspect": _read_aspect, "params": _read_params, "notice": _read_notice}


def split_structured(text: str, kinds: Optional[Iterable[dict]] = None) -> tuple[str, dict]:
    """``(the answer without any of the translator's own lines, {part: value})``.

    STRICT, in the style of :func:`split_kind_line`: a part (``aspect``,
    ``params``, ``notice``) is read only from a line in the TRAILER — after
    the last line of the prompt (a non-blank line that is none of these lines
    nor, given ``kinds``, a kind line) — only when its marker appears exactly
    once in the whole answer (the distinct weak-input and prompt-change notices
    may be combined), and only when its value is well formed
    (:data:`ASPECT_MARKER` two positive numbers ``W:H``; :data:`PARAMS_MARKER`
    a non-empty JSON object of finite scalar values, at most
    :data:`PARAMS_MAX` characters; :data:`WEAK_MARKER` any text but "none").
    Anything else is that part absent. Every line that looks like one of them
    is taken off the answer either way, so it never reaches the model.

    A notice may wrap: it OWNS every line after its marker up to the next
    marker line, kind line (given ``kinds``) or the end — read as one text,
    taken off the answer. Only when that would leave no prompt line at all (a
    notice written before the prompt) is the notice its own line alone and
    the lines after it the prompt. Never raises: a malformed answer is words
    only."""
    lines = str(text or "").splitlines()
    marked: dict[int, re.Match] = {}
    for i, line in enumerate(lines):
        m = _PART_LINE.match(line)
        if m:
            marked[i] = m
    if not marked:
        return str(text or ""), {}

    def is_kind(line: str) -> bool:
        return bool(kinds and _KIND_LINE.match(line))

    owned: dict[int, int] = {}       # a wrapped notice line -> its notice's marker line
    for i, m in marked.items():
        if _part_name(m.group("marker")) != "notice":
            continue
        j = i + 1
        while j < len(lines) and j not in marked and not is_kind(lines[j]):
            owned[j] = i
            j += 1

    def prompt_lines(taken) -> list[int]:
        return [i for i, line in enumerate(lines)
                if i not in taken and line.strip() and not is_kind(line)]

    if owned and not prompt_lines(set(marked) | set(owned)):
        owned = {}                   # a notice never takes the whole prompt
    taken = set(marked) | set(owned)
    rest = "\n".join(line for i, line in enumerate(lines) if i not in taken)
    last = max(prompt_lines(taken), default=-1)
    names = [_part_name(m.group("marker")) for m in marked.values()]
    notice_markers = [" ".join(m.group("marker").lower().split())
                      for m in marked.values() if _part_name(m.group("marker")) == "notice"]
    parts: dict = {}
    for i, m in marked.items():
        name = _part_name(m.group("marker"))
        unique = (len(notice_markers) == len(set(notice_markers))) if name == "notice" else names.count(name) == 1
        if i < last or not unique:
            continue
        said = m.group("value")
        if name == "notice":
            said = " ".join([said.strip()] + [lines[j].strip() for j in sorted(owned)
                                              if owned[j] == i and lines[j].strip()])
        value = _READ[name](said)
        if value is not None:
            parts[name] = "\n".join([parts[name], value]) if name == "notice" and name in parts else value
    return rest, parts


class Translation(dict):
    """:func:`translate`'s answer — the same dict every caller already reads
    (``text``, ``provider``, ``model``, ``duration_s``, ``reuse``,
    ``deterministic`` [, ``kind``]) plus, only when the translator gave them,
    ``aspect`` / ``params`` / ``notice``. Attribute access for the new reader:
    ``.text`` is the words the model gets, as before; ``.aspect``,
    ``.params``, ``.notice`` are None when absent."""

    @property
    def text(self) -> str:
        return self.get("text") or ""

    @property
    def aspect(self) -> Optional[str]:
        return self.get("aspect")

    @property
    def params(self) -> Optional[dict]:
        return self.get("params")

    @property
    def notice(self) -> Optional[str]:
        return self.get("notice")

#: Test seam: the bridge call (``okuro.bridge.invoke``'s signature).
INVOKE: Optional[Callable[..., dict]] = None
#: Test seam: ``() -> (provider, model) | None`` — the route, resolved before
#: the call without asking the real bridge config.
ROUTE: Optional[Callable[[], Optional[tuple]]] = None


class TranslatorFailed(RuntimeError):
    """The Recipe's translator could not translate the words: the run fails
    rather than send them to the model as written."""


def has_translator(prompt_policy: Optional[dict]) -> bool:
    """Does this Recipe prompt block carry a translator (``rewrite.llm``)?"""
    rewrite = (prompt_policy or {}).get("rewrite")
    return isinstance(rewrite, dict) and bool(rewrite.get("llm"))


def kinds_text(kinds: Optional[Iterable[dict]]) -> str:
    """The kinds as an instruction lists them: one line per kind,
    ``id — name: description``, in the list's order. Data in, text out."""
    lines = []
    for k in kinds or ():
        desc = str(k.get("description") or "").strip()
        lines.append(f"{k['id']} — {str(k.get('name') or k['id']).strip()}"
                     + (f": {desc}" if desc else ""))
    return "\n".join(lines)


def kind_answer(kinds: Optional[Iterable[dict]]) -> str:
    """:data:`KIND_ANSWER` with the list it asks about ("" without kinds)."""
    listed = kinds_text(kinds)
    if not listed:
        return ""
    return (KIND_ANSWER.format(marker=KIND_MARKER, unsure=KIND_UNSURE)
            + "\nThe kinds (id — name: description):\n" + listed)


def split_kind_line(text: str, kinds: Optional[Iterable[dict]]) -> tuple[str, Optional[str]]:
    """``(the answer without any kind line, the kind id or None)``.

    STRICT: a kind is read only from exactly ONE kind line that is the last
    non-blank line of the answer and names, once its dressing is stripped,
    an id of ``kinds`` (any case). Anything else — no line, two lines, a line
    in the middle, :data:`KIND_UNSURE`, an id not in the list — is no kind
    (the caller says "unsure"). Every line that looks like a kind line is
    taken off the answer either way, so it never reaches the model."""
    ids = {str(k["id"]).lower(): str(k["id"]) for k in kinds or ()}
    lines = str(text or "").splitlines()
    marked = [i for i, line in enumerate(lines) if _KIND_LINE.match(line)]
    if not marked:
        return str(text or ""), None
    off = set(marked)
    rest = "\n".join(line for i, line in enumerate(lines) if i not in off).strip()
    filled = [i for i, line in enumerate(lines) if line.strip()]
    if len(marked) != 1 or marked[0] != filled[-1]:
        return rest, None
    value = _KIND_LINE.match(lines[marked[0]]).group("value").strip(_KIND_DRESS).lower()
    return rest, ids.get(value)


def instruction(prompt_policy: Optional[dict], kinds: Optional[Iterable[dict]] = None, *,
                structured: bool = False) -> str:
    """The translator's instruction: the Recipe's researched system prompt
    when it has one (``rewrite.system``), else the generic frame; then the
    Recipe's whole prompt block, the unconditional request-fidelity contract,
    and the answer contract — plus, given the
    Module's confirmed ``kinds`` (model shelf M1), the kind line's contract
    and the list. Without kinds: exactly the text of before — the memo's
    identity (:func:`memo_key`). ``structured=True`` (WP A6b) is the system
    prompt the language model GETS: the same text with
    :data:`STRUCTURED_ANSWER` after the answer contract, before the kind
    line's (which stays the last line asked for) — and the Recipe's own
    researched system prompt only ONCE, as the lead: the block below it
    carries everything else of the Recipe. Measured 2026-11-18: one Recipe's
    50,710-char instruction went out twice (25,151 tokens per translation),
    and two at once overflowed the writer's shared context. The
    memo's identity (``structured=False``) keeps the text of before, so every
    remembered translation — and every live Recipe's read — still matches."""
    block = dict(prompt_policy or {})
    rewrite = block.get("rewrite") if isinstance(block.get("rewrite"), dict) else {}
    head = rewrite.get("system") if isinstance(rewrite.get("system"), str) else ""
    shown = block
    if structured and head.strip():
        shown = {**block, "rewrite": {k: v for k, v in rewrite.items() if k != "system"}}
    parts = [
        head.strip() or FRAME,
        "The model's Recipe — its prompt block:\n"
        + json.dumps(shown, indent=1, ensure_ascii=False, default=str),
        FIDELITY,
        ANSWER,
    ]
    if structured:
        parts.append(STRUCTURED_ANSWER)
    extra = kind_answer(kinds)
    if extra:
        parts.append(extra)
    from okuro.extensions.isolation import current

    iso = current()
    if iso is not None and iso.instruction:
        parts.append(iso.instruction)
    return "\n\n".join(parts)


_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _clean(text: str) -> str:
    out = _THINKING.sub("", str(text or "")).strip()
    if len(out) >= 2 and out[0] == out[-1] and out[0] in "\"'“”":
        out = out[1:-1].strip()
    if len(out) >= 2 and out[0] == "“" and out[-1] == "”":
        out = out[1:-1].strip()
    return out


def _bridge_invoke(*args, **kwargs) -> dict:
    from okuro.bridge import invoke

    return invoke(*args, **kwargs)


def named_writer() -> Optional[tuple[str, str]]:
    """``(provider, model)`` this step must NAME, so the bridge neither routes
    nor falls back: an isolation's effective local writer, or the local prompt assistant
    Make's switch turned on (inference/prompt_assistant, only inside its
    ``for_make``). Isolated work uses the registered helper or its mode's
    default. None = the bridge's routing table decides."""
    from okuro.extensions.isolation import current
    from okuro.inference.prompt_assistant import isolation_writer, route as assistant

    iso = current()
    return assistant() or (isolation_writer(iso) if iso is not None else None)


def route() -> Optional[tuple[str, str]]:
    """``(provider, model)`` this step's call will go to — a named writer, or
    the resolution ``okuro.bridge.invoke`` does first
    (``bridge.providers.resolve_provider``), done here BEFORE the call so the
    memo can be read. None when nothing resolves; the call itself then fails
    with the bridge's own message."""
    named = named_writer()
    if named is not None:
        return named
    try:
        if ROUTE is not None:
            got = ROUTE()
        else:
            from okuro.bridge.providers import resolve_provider

            got = resolve_provider(CAPABILITY, PROVIDER)
    except Exception:  # noqa: BLE001 — no route: translate without the memo
        return None
    if not got or not got[0]:
        return None
    return str(got[0]), str(got[1] or "")


def deterministic(provider: Optional[str], report: Optional[dict] = None) -> bool:
    """Did this route honour :data:`TEMPERATURE`? The bridge says, never this
    module: a fresh call's ``report`` is the bridge's own ``result["params"]``
    (okuro.bridge.params — honoured or dropped, per call); a reused
    translation made no call, so the bridge's parameter table for its route
    answers. A route that drops temperature (the claude CLI has none) samples
    freely — its fresh translations differ run to run; the memo keeps them
    still."""
    if isinstance(report, dict):
        return "temperature" in (report.get("honoured") or [])
    try:
        from okuro.bridge.params import honours

        return honours(provider or "", temperature=TEMPERATURE)
    except Exception:  # noqa: BLE001
        return False


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def memo_key(system: str, message: str, provider: str, model: str) -> str:
    """The memo's key: the translator's identity (sha256 of its instruction
    text — the Recipe's whole prompt block as the translator sees it), the
    message (mode name + the exact words) and the route (provider, model)."""
    return _sha(json.dumps({"instruction": _sha(system), "message": message,
                            "provider": provider, "model": model or ""},
                           sort_keys=True, ensure_ascii=False))


def notes_of(changes) -> list[str]:
    """The change notes a run carries, in order — blank ones are no change."""
    if not changes:
        return []
    if isinstance(changes, str):
        changes = [changes]
    return [str(c).strip() for c in changes if str(c or "").strip()]


#: "More of this" with a count (owner 2026-11-03): every result gets its OWN
#: prompt from the same words — the take's place rides in the message, so the
#: memo keys on it (the same words and take: the same prompt again).
VARIANT = ("This is take {index} of {total} of the same words. Write a prompt that "
           "differs from the other takes — another composition, pose, angle, light or "
           "setting, wherever the words leave it open — and still gives everything "
           "the words ask for.")


#: "More of this" with "new prompts" (owner 2026-11-04): the takes are a NEW
#: set — its name rides in the message, so the memo keys on it: new prompts,
#: and the set of before is kept for the next plain "More of this".
VARIANT_SET = ("These takes are a new set ({set}): write a prompt unlike the takes of any "
               "earlier set of these words, still giving everything they ask for.")
_SET_NAME = re.compile(r"^[0-9a-z]{1,16}$")


def variant_of(variant) -> Optional[dict]:
    """``{"index", "total"[, "set"]}`` of a take (1-based), else None. One
    result is no take of several and its message is the plain one — unless
    it is of a new set (``set``: "new prompts")."""
    if not isinstance(variant, dict):
        return None
    try:
        index, total = int(variant.get("index")), int(variant.get("total"))
    except (TypeError, ValueError):
        return None
    if not 1 <= index <= total:
        return None
    name = str(variant.get("set") or "").strip().lower()
    out = {"index": index, "total": total}
    if _SET_NAME.match(name):
        out["set"] = name
    return out if total > 1 or "set" in out else None


#: What the writer is told about research notes (media/prompt_sets/research).
FACTS_HEAD = ("Reference notes — what a web search says about terms in the person's "
              "words. Use them only to get how something looks right; never add "
              "anything the words do not ask for:")


def _message(words: str, mode: Optional[str], changes=None, base: Optional[str] = None,
             facts=None, variant=None, camera: Optional[str] = None,
             camera_retry: Optional[str] = None) -> str:
    """What the language model is asked: the mode name and the words — plus,
    for "Change it", the words the model got last time (``base``, package B:
    :data:`BASE_HEAD`), the person's notes (oldest first) and
    :data:`CHANGE_ON_BASE` — or :data:`CHANGE` when there is no base (the
    message of before). A base without a note is no change and not sent.
    Not the quality — Quick and Best translate alike."""
    head = f"Mode: {mode}\n\n" if mode else ""
    out = head + "The person's words:\n" + str(words)
    notes = notes_of(changes)
    last = str(base or "").strip() if notes else ""
    if last:
        out += "\n\n" + BASE_HEAD + "\n" + last
    if len(notes) == 1:
        out += "\n\nThe change they ask for:\n" + notes[0]
    elif notes:
        out += "\n\nThe changes they ask for, oldest first:\n" + "\n".join(
            f"{i}. {n}" for i, n in enumerate(notes, 1))
    if notes:
        out += "\n\n" + (CHANGE_ON_BASE if last else CHANGE)
    take = variant_of(variant)
    if take and take["total"] > 1:
        out += "\n\n" + VARIANT.format(**take)
    if take and take.get("set"):
        out += "\n\n" + VARIANT_SET.format(**take)
    said = [str(f).strip() for f in facts or () if str(f or "").strip()]
    if said:
        out += "\n\n" + FACTS_HEAD + "\n" + "\n".join(f"- {f}" for f in said)
    # camera slice: the locked clauses of a camera the person set — the message
    # only grows when one is set, so every other message (and memo key) is the
    # message of before. The retry note rides after it: another key, so a retry
    # is a new answer and is remembered like any other.
    if camera:
        out += "\n\n" + camera
        if camera_retry:
            out += "\n\n" + camera_retry
    return out


#: A word the Recipe's fixed rewrite would wrap if it adds anything.
_PROBE = "words"


def base_of(step: Optional[dict], prompt_policy: Optional[dict],
            quality: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``(base, why)`` for "Change it" (package B): the description the
    translator starts from — the words the model got for the result being
    changed, read from that result's prompt step (``meta.run.prompt``) — or
    ``(None, why not)``; never raises, a change without a base runs as before.

    The base is the TRANSLATOR's own words: ``sent`` passes through the
    Recipe's fixed rewrite (template / prefix / suffix / add) after the
    translator, and a base carrying those would get them twice. So: the step's
    ``translation`` when it kept one (it does when the fixed rewrite changed
    the words); else ``sent`` when this Recipe version's fixed rewrite adds
    nothing for ``quality`` (then ``sent`` IS the translator's words); else no
    base."""
    if not isinstance(step, dict) or not step.get("translated"):
        return None, NO_BASE_TRANSLATED
    own = step.get("translation")
    if isinstance(own, str) and own.strip():
        return own.strip(), None
    sent = step.get("sent")
    if not isinstance(sent, str) or not sent.strip():
        return None, NO_BASE_KEPT
    q = "best" if quality == "best" else "quick"
    if rewrite_positive(prompt_policy, q, _PROBE) != _PROBE:
        return None, NO_BASE_FIXED
    return sent.strip(), None


def _store():
    from okuro.extensions.isolation import current

    iso = current()
    if iso is not None:
        return iso.db()
    from okuro.db import get_db

    return get_db()


def _recall(key: str) -> Optional[dict]:
    # every column: a store from before migration 229 has no part columns,
    # and its rows still answer (with no parts)
    try:
        return _store().fetchone("SELECT * FROM recipe_translations WHERE key = ?", (key,))
    except Exception as exc:  # noqa: BLE001 — a memo that cannot answer never fails a run
        log.warning("recipe translator: the translation memo could not be read (%s); "
                    "translating fresh", exc)
        return None


def _parts_of(row: Optional[dict]) -> dict:
    """The parts a memo row kept (WP A6b) — read as strictly as an answer:
    a value that does not read back is absent, never an error."""
    out: dict = {}
    if not row:
        return out
    aspect = _read_aspect(str(row.get("aspect") or ""))
    params = _read_params(str(row.get("params") or "")) if row.get("params") else None
    notice = _read_notice(str(row.get("notice") or ""))
    for name, value in (("aspect", aspect), ("params", params), ("notice", notice)):
        if value is not None:
            out[name] = value
    return out


#: The memo row's columns before migration 229 (a store not yet migrated).
_WORDS_ONLY = "(key, words, sent, provider, model) VALUES (?, ?, ?, ?, ?)"


def _remember(key: str, words: str, out: dict, *, replace: bool) -> Optional[str]:
    """Keep a fresh translation — and the parts it gave (WP A6b) — in ONE
    row; return the words now stored under ``key``. The first translation
    written wins (two runs racing on the same words end with one translation)
    unless ``replace`` (a fresh=True call). A store from before migration 229
    keeps the words without the parts."""
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    base = (key, words, out["text"], out["provider"], out["model"] or "")
    params = out.get("params")
    try:
        d = _store()
        try:
            d.execute(f"{verb} INTO recipe_translations (key, words, sent, provider, model, "
                      "aspect, params, notice, structured) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                      base + (out.get("aspect"),
                              json.dumps(params, ensure_ascii=False) if params else None,
                              out.get("notice")))
        except Exception as exc:  # noqa: BLE001
            if "no column named" not in str(exc):
                raise
            d.execute(f"{verb} INTO recipe_translations {_WORDS_ONLY}", base)
        row = d.fetchone("SELECT sent FROM recipe_translations WHERE key = ?", (key,))
        return row["sent"] if row else None
    except Exception as exc:  # noqa: BLE001
        log.warning("recipe translator: the translation could not be remembered (%s)", exc)
        return None


def recall_kind(key: str) -> tuple[bool, Optional[str]]:
    """``(remembered?, kind id or None)`` of a kind memo row (kind_guesses,
    migration 218). A store that cannot answer is "not remembered"."""
    try:
        row = _store().fetchone("SELECT kind FROM kind_guesses WHERE key = ?", (key,))
    except Exception as exc:  # noqa: BLE001 — a memo that cannot answer never fails a make
        log.warning("kind guess: the memo could not be read (%s)", exc)
        return False, None
    return (True, row["kind"]) if row else (False, None)


def recalled_kind(words: str, prompt_policy: Optional[dict], *, mode: Optional[str] = None,
                  kinds: Optional[list[dict]] = None) -> tuple[bool, Optional[str]]:
    """``(remembered?, kind id or None)``: the kind :func:`translate` with
    these ``kinds`` would answer for ``words`` from the memo — READ ONLY: no
    language model is asked, nothing is stored (class A11: the pick preview of
    words the person did not type only reads). The same key translate reads
    (instruction with the kinds, message, the route resolved now)."""
    kinds = list(kinds or []) or None
    planned = route()
    if not planned or not kinds or not str(words or "").strip():
        return False, None
    key = memo_key(instruction(prompt_policy, kinds), _message(words, mode), *planned)
    if _recall(key) is None:
        return False, None
    return recall_kind(key)


def remember_kind(key: str, words: str, kind: Optional[str], *, via: str, provider: str,
                  model: str, replace: bool = False) -> Optional[str]:
    """Keep one kind answer under ``key``; return the kind now stored there
    (the first answer wins unless ``replace``, like :func:`_remember`)."""
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    try:
        d = _store()
        d.execute(f"{verb} INTO kind_guesses (key, words, kind, via, provider, model) "
                  "VALUES (?, ?, ?, ?, ?, ?)", (key, words, kind, via, provider, model or ""))
        row = d.fetchone("SELECT kind FROM kind_guesses WHERE key = ?", (key,))
        return row["kind"] if row else kind
    except Exception as exc:  # noqa: BLE001
        log.warning("kind guess: the answer could not be remembered (%s)", exc)
        return kind


#: Why a fresh=True call kept the remembered words (``held`` on its answer).
HELD_FOR_LIVE = ("a live Recipe reuses these remembered words, or a tested version's owner "
                 "verdict saw them, and only the owner's own action changes what a Recipe "
                 "gets: they were kept, not replaced")


def _canon(prompt_policy: Optional[dict]) -> str:
    return json.dumps(prompt_policy or {}, sort_keys=True, ensure_ascii=False, default=str)


def live_reads(prompt_policy: Optional[dict]) -> bool:
    """Does a LIVE or TESTED Recipe version carry this prompt block — so its
    Makes read, or its promotion will make live, the memo rows this
    translator's keys name (the key carries no version)? A tested version's
    rows are the words its owner verdict saw; they never change before
    promotion (review R1). Compared as canonical JSON, which is wider than
    the key's own text: a wrong "yes" only keeps a row. A store that cannot
    answer is "yes" too — such a row is never replaced on a guess."""
    try:
        from okuro.ai_models import recipes as R

        mine = _canon(prompt_policy)
        return any(_canon(r.get("prompt")) == mine for r in R.list_recipes()
                   if r.get("status") in (R.LIVE, R.TESTED))
    except Exception as exc:  # noqa: BLE001
        log.warning("recipe translator: the live Recipes could not be read (%s); "
                    "keeping every remembered translation", exc)
        return True


def remembered(words: Iterable[str], prompt_policy: Optional[dict], *,
               mode: Optional[str] = None) -> Optional[set[str]]:
    """Which of ``words`` (no change notes) :func:`translate` would answer
    from the memo, without a language-model call. Read-only — the same key
    :func:`translate` reads (instruction, message, the route resolved now,
    once). None when no route resolves (the call itself would decide)."""
    planned = route()
    if not planned:
        return None
    system = instruction(prompt_policy)
    return {w for w in set(words)
            if _recall(memo_key(system, _message(w, mode), *planned)) is not None}


def remembered_with_camera(words: Iterable[str], recipe: dict, camera: dict, *,
                           mode: Optional[str] = None) -> Optional[set[str]]:
    """Which of ``words`` the CAMERA prompt step of ``recipe`` (a Recipe view) would answer
    from the memo with no language-model call at all: the first answer must be remembered
    under the key of a message that carries the camera section and, when the lint fails that
    answer, the retry's too (its key carries the lint's note). Read-only, the same keys
    :func:`prompt_step` reads. None when no route resolves (the call itself would decide).
    A camera the Recipe ignores entirely adds no section: then it is :func:`remembered`."""
    from okuro.inference import camera as C

    policy = (recipe or {}).get("prompt") or {}
    block = C.check_block((recipe or {}).get("camera"))
    rendered = C.render(camera, block)
    locked = C.section(rendered, block.get("translator_rule"))
    if not locked:
        return remembered(words, policy, mode=mode)
    planned = route()
    if not planned:
        return None
    system = instruction(policy)
    out: set[str] = set()
    for w in set(words):
        row = _recall(memo_key(system, _message(w, mode, camera=locked), *planned))
        if row is None:
            continue
        verdict = C.lint(row["sent"], rendered, camera, block, words=w)
        if verdict["ok"]:
            out.add(w)
            continue
        again = _recall(memo_key(system, _message(w, mode, camera=locked,
                                                  camera_retry=C.retry_note(verdict, w)), *planned))
        if again is not None:
            out.add(w)
    return out


def memo_key_of(words: str, prompt_policy: Optional[dict], *, provider: str,
                model: Optional[str], mode: Optional[str] = None,
                kinds: Optional[list[dict]] = None, facts=None, variant=None,
                camera: Optional[str] = None, camera_retry: Optional[str] = None) -> str:
    """The memo key :func:`translate` keeps ``words`` under on the route
    ``(provider, model)`` that answered — the same instruction (with the
    kinds) and message (mode, research notes, take) it builds; no change
    notes, no base. What a translate preview's ticket names (Studio v2)."""
    kinds = list(kinds or []) or None
    return memo_key(instruction(prompt_policy, kinds),
                    _message(words, mode, None, None, facts, variant, camera, camera_retry),
                    provider, model or "")


def recall(key: str) -> Optional[dict]:
    """The memo row kept under ``key`` in the running scope's store — its
    ``words``, ``sent`` and parts — or None. Read only."""
    return _recall(str(key or "")) if key else None


def translate(words: str, prompt_policy: Optional[dict], *, quality: Optional[str] = None,
              mode: Optional[str] = None, recipe: str = "the Recipe",
              invoke_fn: Optional[Callable[..., dict]] = None, fresh: bool = False,
              changes=None, base: Optional[str] = None,
              kinds: Optional[list[dict]] = None,
              timeout: Optional[float] = None, facts=None, variant=None,
              pinned: Optional[dict] = None, camera: Optional[str] = None,
              camera_retry: Optional[str] = None) -> Translation:
    """``words`` -> :class:`Translation` ``{"text", "provider", "model",
    "duration_s", "reuse", "deterministic"}`` (a dict, as before; ``.text``
    = the words the model gets) plus ``aspect`` / ``params`` / ``notice``
    when the translator gave them (WP A6b, :func:`split_structured`; a
    reused translation carries the parts its memo row kept — none for a row
    from before). The words this translator already made for the same
    input on the same route (``reuse: "reused"``), else one call to the
    language model the bridge routes ``prompt-translation`` to, with the
    Recipe's prompt block as its instruction (``reuse: "fresh"``), remembered
    under the route that answered. ``fresh=True`` skips the stored words and
    replaces them — unless a LIVE Recipe version carries this prompt block
    (:func:`live_reads`): its Makes read these keys, and only the owner's own
    action on it may change what it gets, so the call then only seeds (the
    remembered words come back, with ``held`` = :data:`HELD_FOR_LIVE`; a
    missing row is translated and inserted, never over another).
    ``quality`` is accepted and not sent: Quick and Best
    translate alike. ``changes`` = the person's notes on a result of these
    words ("Change it"): they ride in the message, so the memo keys on them;
    ``base`` = the words the model got last time (package B), the description
    the notes edit — in the message too, so another base translates fresh.
    ``kinds`` (model shelf M1) = the Module's CONFIRMED kinds: the answer
    then carries the kind line, taken off the prompt (:func:`split_kind_line`)
    and returned as ``"kind"`` (an id, or None = unsure), remembered beside
    the translation; the kinds are part of the instruction, so the memo keys
    on them. ``timeout`` = seconds the call may take (default
    :data:`TIMEOUT_S`; Make's kind guess at submit waits less). Raises
    :class:`TranslatorFailed` when no prompt comes back (a notice given
    without a prompt is named in the message); a failed call is never
    remembered. The language model gets :func:`instruction` with
    ``structured=True``; the memo keys on the instruction without it, so a
    translation remembered before WP A6b is still the one reused.

    ``pinned`` (Studio v2 translate preview): ``{"key", "text"}`` of a
    SERVER-side preview ticket the Make's request still matches
    (media/translate_preview.accepted) — the memo key the preview showed its
    words under and those words. When that row holds these very person's
    words AND exactly that text it is the answer — even if the bridge's route
    changed since (the key carries the route) — so the Make sends exactly
    what the preview showed. Not for a fresh call or a change; anything else
    is ignored and the call goes on as without it.

    ``camera`` (camera slice): the translator's binding "Camera, set by the
    person" section (inference/camera.section) — part of the message, so of the
    memo key; ``camera_retry`` is the lint's note on the first answer (the one
    retry). Neither set: exactly the message and key of before. A preview
    ticket never answers a request with a camera."""
    call = invoke_fn or INVOKE or _bridge_invoke
    message = _message(words, mode, changes, base, facts, variant, camera, camera_retry)
    kinds = list(kinds or []) or None
    system = instruction(prompt_policy, kinds)
    key = (pinned or {}).get("key") if isinstance(pinned, dict) else None
    if key and not fresh and not changes and base is None and not camera:
        hit = _recall(key)
        named = named_writer()
        if (hit and (named is None or (hit.get("provider"), hit.get("model")) == named)
                and key == memo_key(system, message, hit["provider"], hit["model"])
                and hit.get("words") == str(words)
                and hit.get("sent") == pinned.get("text")):
            out = Translation(text=hit["sent"], provider=hit["provider"], model=hit["model"],
                              duration_s=0.0, reuse="reused",
                              deterministic=deterministic(hit["provider"]))
            out.update(_parts_of(hit))
            if kinds:
                out["kind"] = recall_kind(key)[1]
            return out
    # the owner-only rule: a live Recipe reads the rows of this prompt block's
    # keys, so fresh=True may only seed them — never replace what it reuses
    held = bool(fresh) and live_reads(prompt_policy)
    fresh = bool(fresh) and not held
    planned = route()
    if planned and not fresh:
        key = memo_key(system, message, *planned)
        hit = _recall(key)
        if hit:
            out = Translation(text=hit["sent"], provider=hit["provider"], model=hit["model"],
                              duration_s=0.0, reuse="reused",
                              deterministic=deterministic(hit["provider"]))
            out.update(_parts_of(hit))
            if kinds:
                out["kind"] = recall_kind(key)[1]
            if held:
                out["held"] = HELD_FOR_LIVE
            return out
    why = f"{recipe}'s translator could not translate your words"
    kwargs = {"provider": PROVIDER} if PROVIDER else {}
    from okuro.extensions.isolation import current

    iso = current()
    named = named_writer()
    if named is not None:
        kwargs = dict(zip(("provider", "model"), named))
    # A writer that runs away — a plan instead of a prompt, cut at the token
    # limit (measured 2026-11-03: 1 of 16 rows of a 12B writer) — is asked once
    # more; a second runaway fails the run, never sends a fragment.
    from okuro.bridge.local import asking_for

    for attempt in (1, 2):
        try:
            with asking_for(PURPOSE):   # why it asks okuro's gateway (GPU page)
                r = call(message, capability=CAPABILITY,
                         system_prompt=instruction(prompt_policy, kinds, structured=True),
                         temperature=TEMPERATURE, timeout=timeout or TIMEOUT_S, tool=True,
                         **kwargs)
        except Exception as exc:  # noqa: BLE001 — every failure fails the run, loudly
            raise TranslatorFailed(f"{why} ({type(exc).__name__}: {exc}). "
                                   "Nothing was sent to the model.") from exc
        if not r.get("success"):
            raise TranslatorFailed(f"{why} (the language model: "
                                   f"{r.get('error') or 'no answer'}). Nothing was sent to the model.")
        if r.get("finish_reason") != "length":
            break
        if attempt == 2:
            raise TranslatorFailed(f"{why} (the language model ran out of room twice before it "
                                   "finished a prompt). Nothing was sent to the model.")
    # the translator's own lines (WP A6b) and the kind line come off BEFORE
    # anything else reads the answer — the model never gets them
    said = _THINKING.sub("", str(r.get("output") or ""))
    if "<think>" in said.lower():               # an unclosed thinking block: never prompt text
        said = said[:said.lower().index("<think>")]
    # Older writers may still use the previous fidelity marker. It is a
    # comment when a usable prompt accompanies it, never a safety refusal.
    legacy = [m.group("value").strip() for line in said.splitlines()
              if (m := _UNFULFILLED_LINE.match(line))]
    said = "\n".join(line for line in said.splitlines() if not _UNFULFILLED_LINE.match(line))
    raw, parts = split_structured(said, kinds)
    comments = [parts.get("notice"), *legacy]
    if any(comments):
        parts["notice"] = "\n".join(x for x in comments if x)
    kind = None
    if kinds:
        raw, kind = split_kind_line(raw, kinds)
    text = _clean(raw)
    if not text and parts.get("notice"):
        detail = "no usable translation" if iso else parts["notice"]
        raise TranslatorFailed(f"{why} (the language model wrote no prompt; it reported: "
                               f"{detail}). Nothing was sent to the model.")
    if not text:
        raise TranslatorFailed(f"{why} (the language model answered nothing). "
                               "Nothing was sent to the model.")
    if (iso is not None and iso.refused_word
            and text.strip(" .!\"'").upper() == iso.refused_word.upper()):
        if iso.on_refused is not None:
            from okuro.extensions.isolation import checking

            with checking(writer_provider=r.get("provider") or (named or (None, None))[0],
                          writer_model=r.get("model") or (named or (None, None))[1]):
                iso.on_refused()
        raise TranslatorFailed(f"{why} (the isolated writer refused). "
                               "Nothing was sent to the model.")
    out = Translation(text=text, provider=r.get("provider"), model=r.get("model"),
                      duration_s=round(float(r.get("duration") or 0.0), 2), reuse="fresh",
                      deterministic=deterministic(r.get("provider"), r.get("params")))
    out.update(parts)
    if kinds:
        out["kind"] = kind
    if held:
        out["held"] = HELD_FOR_LIVE
    if out["provider"]:
        key = memo_key(system, message, out["provider"], out["model"] or "")
        kept = _remember(key, str(words), out, replace=fresh)
        if kept is not None and kept != text:   # another run's translation came first
            out.update(text=kept, reuse="reused")
            for name in PARTS:                   # ... and its parts with it
                out.pop(name, None)
            out.update(_parts_of(_recall(key)))
        if kinds:
            out["kind"] = remember_kind(key, str(words), kind, via="translator",
                                        provider=out["provider"], model=out["model"] or "",
                                        replace=fresh)
    return out


def prompt_step(recipe: dict, quality: Optional[str], words: Optional[str], *,
                mode: Optional[str] = None,
                invoke_fn: Optional[Callable[..., dict]] = None,
                fresh: bool = False, changes=None, base: Optional[str] = None,
                base_why: Optional[str] = None,
                kinds: Optional[list[dict]] = None, facts=None, variant=None,
                pinned: Optional[dict] = None, camera: Optional[dict] = None,
                camera_plain: bool = False, camera_shared: bool = False) -> dict:
    """THE prompt step of one Recipe run. ``facts``: research notes for the
    writer (media/prompt_sets/research; part of its message, so of its memo
    key too). ``variant`` ({"index", "total"}, "More of this" with a count):
    this result's take — its own prompt from the same words (:data:`VARIANT`,
    in the message and the memo key), recorded as ``variant``.

    Returns ``{"words": the user's words, "sent": what the model gets,
    "translated": bool}`` plus, when the translator ran, ``"reuse": "fresh" |
    "reused"`` and ``"translator": {provider, model, duration_s,
    deterministic}`` (``deterministic`` false: the route cannot take
    temperature 0, so only the memo keeps its words still). A Recipe with a
    translator and words to translate: the translator (or its remembered
    words, see :func:`translate`; ``fresh`` re-translates), then the Recipe's
    deterministic rewrite (``rewrite_positive``'s hook order). Otherwise the
    deterministic rewrite alone — exactly what a Recipe run did before
    translators existed. Raises :class:`TranslatorFailed` when the translator
    fails.

    ``changes`` ("Change it"): the person's notes on a result of these words,
    oldest first — the translator works them into the words
    (:func:`translate`) and the record names them (``changes``). Raises
    ``ValueError`` for a note on a Recipe without a translator: nobody could
    work it in, and it is never appended or dropped.

    ``base`` (package B): the words the model got last time, the description
    the notes edit (:func:`base_of`). A step with notes records ``base`` —
    the text, or None with ``base_why`` (the caller's reason, else
    :data:`NO_BASE_GIVEN`). A base without a note is no change: not sent, not
    recorded. ``translation`` = the translator's own words, recorded when the
    Recipe's fixed rewrite made ``sent`` differ from them — so a later change
    of this result has a base without those fixed words twice.

    ``kinds`` (model shelf M1): the Module's confirmed kinds when Make's
    kind guess rode on THIS translator's call at submit — the same
    instruction, so the run reads the remembered words; the kind line is
    taken off in :func:`translate` and never reaches ``sent``.

    WP A6b: the translator's own lines (``aspect``, ``params``, ``notice``)
    are recorded in the step when it gave them — never in ``sent``. A step
    without them is exactly the step of before.

    ``camera`` (camera slice, inference/camera.py): the VALIDATED camera of the
    request. The Recipe's own ``camera`` group (a group of its own, never part
    of ``prompt``) turns it into locked clauses, or the shared generic English
    when it has none. The translator's message carries them as binding; its
    answer is linted (locked clause present, no competing phrase); a failing
    answer is asked once more, with the lint's note; a second failure is
    settled by the fixed rewrite (a ``{camera}`` placeholder, else the clause is
    put in at its place). The step then records ``camera`` = ``{requested,
    sent, checked}``. No camera: nothing above runs, and the step is the step
    of before.

    ``camera_shared`` (Make views, media/views: one view of a SET whose
    prompt is shared — mechanism repeat or chain): the writer is told
    :data:`okuro.inference.camera.VIEWS_SECTION` instead of this view's own
    clauses, so every view of the set sends the writer the SAME message (one
    translation, the other views reuse it from the memo), and the view's own
    clause is put in after (the Recipe's ``{camera}`` placeholder, else at its
    place) — "translate once, vary only the camera clause". No retry: a retry's
    note would be this view's own. ``checked`` then says ``shared: true`` and
    the outcome is "placed" (okuro put the clause in by design) unless the
    writer still wrote a competing camera phrase (a conflict, as always)."""
    q = "best" if quality == "best" else "quick"
    policy = (recipe or {}).get("prompt") or {}
    said = words or ""
    if camera:
        return _camera_step(recipe, q, said, camera, mode=mode, invoke_fn=invoke_fn,
                            fresh=fresh, changes=changes, base=base, base_why=base_why,
                            kinds=kinds, facts=facts, variant=variant, plain=camera_plain,
                            shared=camera_shared)
    name = f"{recipe.get('id') or 'the Recipe'} v{recipe.get('version')}" \
        if (recipe or {}).get("id") else "the Recipe"
    notes = notes_of(changes)
    if notes and not has_translator(policy):
        raise ValueError(f"{name} {NO_TRANSLATOR}")
    if not (has_translator(policy) and (said.strip() or notes)):
        return {"words": said, "sent": rewrite_positive(policy, q, said), "translated": False}
    last = (str(base or "").strip() or None) if notes else None
    ran: dict = {}

    take = variant_of(variant)

    def llm(text: str, _rewrite: dict) -> str:
        out = translate(text, policy, mode=mode, recipe=name, invoke_fn=invoke_fn, fresh=fresh,
                        changes=notes, base=last, kinds=kinds, facts=facts, variant=take,
                        pinned=pinned)
        ran.update(out)
        return out["text"]

    sent = rewrite_positive(policy, q, said, llm=llm)
    change = {}
    if notes:
        change = {"changes": notes, "base": last,
                  **({} if last else {"base_why": base_why or NO_BASE_GIVEN})}
    own = ran.get("text")
    return {"words": said, **change, **({"variant": take} if take else {}),
            "sent": sent, "translated": True,
            **({"translation": own} if isinstance(own, str) and own != sent else {}),
            "reuse": ran.get("reuse") or "fresh",
            "translator": {k: ran.get(k)
                           for k in ("provider", "model", "duration_s", "deterministic")},
            **{k: ran[k] for k in PARTS if ran.get(k) is not None},
            **({"held": ran["held"]} if ran.get("held") else {})}


def _camera_step(recipe: dict, q: str, said: str, camera: dict, *, mode, invoke_fn, fresh,
                 changes, base, base_why, kinds, facts, variant, plain: bool = False,
                 shared: bool = False) -> dict:
    """The prompt step of a request that set a camera (see :func:`prompt_step`)."""
    from okuro.inference import camera as C
    from okuro.inference.recipe_graph import uses_camera

    policy = (recipe or {}).get("prompt") or {}
    block = C.check_block((recipe or {}).get("camera"))
    rendered = C.render(camera, block)

    def lint(text: str) -> dict:           # what the WRITER did: the person's own words are not counted
        return C.lint(text, rendered, camera, block, words=said)

    locked = C.section(rendered, block.get("translator_rule"))
    name = f"{recipe.get('id') or 'the Recipe'} v{recipe.get('version')}" \
        if (recipe or {}).get("id") else "the Recipe"
    notes = notes_of(changes)
    if notes and not has_translator(policy):
        raise ValueError(f"{name} {NO_TRANSLATOR}")
    translates = has_translator(policy) and bool(said.strip() or notes)
    take = variant_of(variant)
    last = (str(base or "").strip() or None) if notes else None
    ran: dict = {}
    tries: list[dict] = []
    left: dict = {"attrs": [c["attr"] for c in rendered["clauses"]]}

    # a view of a set with a shared prompt: the same note for every view (one memo key)
    told = C.VIEWS_SECTION if shared and locked else locked

    def ask(text: str, retry: Optional[str] = None) -> dict:
        return translate(text, policy, mode=mode, recipe=name, invoke_fn=invoke_fn, fresh=fresh,
                         changes=notes, base=last, kinds=kinds, facts=facts, variant=take,
                         camera=told or None, camera_retry=retry)

    def llm(text: str, _rewrite: dict) -> str:
        out = ask(text)
        verdict = lint(out["text"]) if locked else {"ok": True}
        tries.append(verdict)
        if locked and not verdict["ok"] and not shared:
            out = ask(text, C.retry_note(verdict, said))     # the one retry, with the lint's note
            verdict = lint(out["text"])
            tries.append(verdict)
        ran.update(out)
        text_out = out["text"]
        left["attrs"] = [] if verdict["ok"] else list(verdict["missing"])
        if locked and not verdict["ok"] and verdict["missing"] and not uses_camera(policy):
            # settled by the fixed rewrite: the clause goes into the WRITER's text, so the
            # Recipe's own prefix / template / suffix still wrap it (a trigger word stays first)
            text_out = C.force(text_out, rendered, verdict["missing"])
            left["attrs"] = []
        return text_out

    def placed() -> str:
        return ", ".join(c["text"] for c in rendered["clauses"] if c["attr"] in left["attrs"])

    if translates:
        sent = rewrite_positive(policy, q, said, llm=llm, camera=placed)
    else:
        if locked:
            first = lint(said)
            left["attrs"] = list(first["missing"])
            left["initial"] = list(first["missing"])      # what okuro had to put in (the outcome)
        # ``plain``: this route sends the words as given (a runtime request never applied
        # the fixed rewrite) — the clause goes into THE WORDS, so what is sent holds it
        body = (C.force(said, rendered, left["attrs"])
                if left["attrs"] and not uses_camera(policy) else said)
        sent = body if plain else rewrite_positive(policy, q, body, camera=placed)
        if body != said:
            left["attrs"] = []
    final = lint(sent) if locked else {"ok": True, "missing": [],
                                                                 "competing": []}
    if final["missing"]:                                # not placed by the Recipe's own rewrite
        sent = C.force(sent, rendered, final["missing"])
        final = lint(sent)
    # the camera the PERSON'S words state is checked on the words, whatever the writer did with it
    # (kept, moved or dropped); the writer cannot fix it, so it never earned a retry — it is a notice
    own = C.own_conflicts(said, rendered, camera, block) if locked else []
    if own:
        final = {**final, "ok": False, "competing": [*final["competing"], *own]}
    # the outcome says what HAPPENED: a competing phrase that survives is a conflict (the
    # words and the camera disagree) — never "forced" or "placed" with ok false
    if not locked:
        outcome = "ignored"
    elif not final["ok"]:
        outcome = "conflict"
    elif translates and shared:
        outcome = "placed"                  # the shared words, this view's clause put in
    elif translates:
        outcome = ("passed" if tries[0]["ok"] else "retried" if len(tries) > 1 and tries[1]["ok"]
                   else "forced")
    else:
        outcome = "placed" if left.get("initial") else "passed"
    checked = {"outcome": outcome, "tries": len(tries), "ok": final["ok"],
               **({"shared": True} if shared and locked else {}),
               "missing": final["missing"], "competing": final["competing"],
               **({"notice": C.conflict_notice(final)} if outcome == "conflict" else {}),
               **({"first": tries[0]} if tries and not tries[0]["ok"] else {})}
    record = {"requested": camera,
              "sent": [{k: a[k] for k in ("attr", "sent", "badge", "note", "text")}
                       for a in rendered["attrs"]],
              "checked": checked}
    change = ({"changes": notes, "base": last,
               **({} if last else {"base_why": base_why or NO_BASE_GIVEN})} if notes else {})
    own = ran.get("text")
    out = {"words": said, **change, **({"variant": take} if take else {}),
           "sent": sent, "translated": translates,
           **({"translation": own} if isinstance(own, str) and own != sent else {}),
           **({"reuse": ran.get("reuse") or "fresh",
               "translator": {k: ran.get(k)
                              for k in ("provider", "model", "duration_s", "deterministic")}}
              if translates else {}),
           **({k: ran[k] for k in PARTS if ran.get(k) is not None} if translates else {}),
           **({"held": ran["held"]} if ran.get("held") else {}),
           "camera": record}
    return out


def dry_run(recipe_id: str, words: str, *, version: Optional[int] = None,
            quality: Optional[str] = None, mode: Optional[str] = None,
            invoke_fn: Optional[Callable[..., dict]] = None) -> dict:
    """A DRY RUN of one Recipe version's translator (WP A6b, gap a4): the
    prompt step a test batch of that version would run on ``words`` —
    ``{"recipe", "version", "status", "mode", "quality", "memo"}`` plus
    :func:`prompt_step`'s answer (``words``, ``sent``, ``translated``,
    ``reuse``, ``translator`` and ``aspect`` / ``params`` / ``notice`` when
    the translator gave them).

    The view is the run's own (:func:`okuro.media.module_runner.recipe_of_job`
    with the version pinned): ``mode`` when given (the mode a test item with a
    picture runs), else the mode a request of words alone runs. No kinds — a
    pinned test run guesses none — so the key is the batch's key.

    It only SEEDS (review B1): the memo key carries no version, so remembered
    words under it may be what a LIVE Recipe's Makes reuse. Words that have
    them get them back, nobody is asked and nothing is written
    (``memo: remembered``); other words are translated once and kept with the
    first-write-wins insert (``memo: seeded``), so the batch then gets exactly
    these words. ``memo: none`` = nothing is remembered for the batch (no
    translator, a driver, or the store could not keep it). It never replaces
    remembered words. A Recipe whose driver makes the words says so
    (``by: driver``); one without a translator gives its fixed rewrite. No
    lease is taken, nothing starts on a GPU, the model never runs. Raises
    ``RecipeError`` / ``RunRefused`` for a version that cannot run,
    :class:`TranslatorFailed` when the translator fails, ``ValueError``
    without words or for a quality that is not quick / best."""
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_driver import handles_prompt
    from okuro.media.module_runner import recipe_of_job

    said = str(words or "")
    if not said.strip():
        raise ValueError("a dry run needs the words to translate")
    if quality not in (None, "", "quick", "best"):
        raise ValueError(f"quality is quick or best, not {quality!r}")
    rec = R.get(str(recipe_id), int(version) if version is not None else None)
    if rec is None:
        raise R.RecipeError(f"no recipe {recipe_id!r}"
                            + (f" v{version}" if version is not None else ""))
    pin = {"id": rec["id"], "version": rec["version"]}
    view = recipe_of_job(rec["module"], rec["model_ref"], pin, mode=mode or None,
                         settings=None if mode else {})
    served = view.get("served_mode")
    q = "best" if quality == "best" else "quick"
    out = {"recipe": rec["id"], "version": rec["version"], "status": rec["status"],
           "mode": served, "quality": q}
    if handles_prompt(view):
        # the run's prompt step (module_runner.prompt_of): the driver makes the
        # model's words at run time — nothing a dry run of the translator can show
        return {**out, "words": said, "sent": None, "translated": False, "by": "driver",
                "memo": MEMO_NONE, "why": DRIVER_WORDS}
    # fresh=False: the memo first, and a new translation is inserted only
    # where no row is — never INSERT OR REPLACE (review B1)
    step = prompt_step(view, q, said, mode=served, invoke_fn=invoke_fn)
    if view.get("runner") == "runtime-http" and not step["translated"]:
        step["sent"] = step["words"]      # as the run's prompt step (module_runner.prompt_of)
    if not step["translated"]:
        memo = MEMO_NONE
    elif step.get("reuse") == "reused":
        memo = MEMO_REMEMBERED
    elif said in (remembered([said], view.get("prompt"), mode=served) or set()):
        memo = MEMO_SEEDED
    else:
        memo = MEMO_NONE
    return {**out, **step, "memo": memo}


#: What a dry run did to the memo (``memo``): it already held these words'
#: translation and gave it back / it kept a new one / nothing is remembered.
MEMO_REMEMBERED, MEMO_SEEDED, MEMO_NONE = "remembered", "seeded", "none"
#: Why a dry run of a Recipe whose driver makes the words shows none.
DRIVER_WORDS = ("this Recipe's driver makes the model's words when it runs; okuro's translator "
                "does not run for it, so a dry run has no words to show")

__all__ = ["ANSWER", "ASPECT_MARKER", "BASE_HEAD", "CAPABILITY", "CHANGE", "CHANGE_ON_BASE",
           "DRIVER_WORDS", "FRAME", "HELD_FOR_LIVE", "INVOKE", "KIND_ANSWER", "KIND_MARKER",
           "KIND_UNSURE", "MEMO_NONE", "MEMO_REMEMBERED", "MEMO_SEEDED", "NO_BASE_FIXED",
           "NO_BASE_GIVEN", "NO_BASE_KEPT", "NO_BASE_TRANSLATED", "NO_TRANSLATOR",
           "PARAMS_MARKER", "PARAMS_MAX", "PARTS", "PROVIDER", "ROUTE", "STRUCTURED_ANSWER",
           "TEMPERATURE", "TIMEOUT_S", "Translation", "TranslatorFailed", "WEAK_MARKER",
           "base_of", "deterministic", "dry_run", "has_translator", "instruction",
           "kind_answer", "kinds_text", "live_reads", "memo_key", "memo_key_of", "named_writer", "notes_of",
           "prompt_step", "recall", "recall_kind", "remember_kind", "remembered",
           "remembered_with_camera", "route",
           "split_kind_line",
           "split_structured", "translate"]
