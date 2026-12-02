# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Owner decision A (2026-10-12) — a question a part's AI addresses to
#   the owner in its role handover becomes ONE owner-only question on the task
#   (task.owner_questions), with its options and recommendation, instead of a
#   sentence buried in the part's error. Structured `owner_questions` field +
#   best-effort parse of the prose `open_questions`; one record per question
#   (a re-dispatch that asks again updates it); a recurring definition keeps a
#   registry so a later run links to the same question and an answer carries
#   into the next run's brief. Only the owner answers; nothing waits for it.
# index: parse_prose | questions_from_brief | similar | joins_gate (a question
#   that IS the plan's download / make-live question) | record_from_handover |
#   kinds + THE answer rule (kind_of / answer_effect / parked_phase — the
#   feed words each option from it) | registry (_registry_* / link /
#   carry_into_run) | answer | owner_decided_lines | the run's ONE platform
#   list (platform_requests_of / platform_list_body / refresh_platform_list) |
#   waits_on_owner | redispatch_phase | an AI's open_question event closed by
#   the owner's answer on its step (owner_answers / answer_closing /
#   open_agent_questions)
# AGENT_HEADER_END -->
"""Questions a part's AI addresses to the owner (owner decision A, 2026-10-12).

**Where they come from.** A role handover (Stream A) carries them:

* ``brief.owner_questions`` — structured: ``[{question, options: [{id,
  label}], recommendation: <option id>, why, key?}]``. Always an owner
  question, whatever the outcome.
* ``brief.open_questions`` — prose. From a handover whose outcome is NOT
  ``success`` (HR9: the AI reported its work as partial or failed and names
  what blocks it), a line that asks the OWNER is an owner question (D1 = B:
  it contains "?" or the owner's words, :func:`is_owner_question`; any other
  line stays agent context in the handover): options are parsed
  best-effort from lettered forms ("decision A/B/C: x, y, or z", "x (A) or y
  (B)?"); a line that does not parse is still a question, answered in free
  text. A success handover's prose lines stay agent-to-agent context.

**Not retried blind** (retries = A): a ``partial`` whose every open question
is an owner question (:func:`asks_only_the_owner`) is put to the owner at
once (engine ``_put_to_owner``); answering it runs the part again.

**One record per question.** ``record_from_handover`` keeps the part's
questions in ``task.owner_questions``: a question asked again (the same words,
or nearly — :func:`similar`) updates its record; an open question the part's
NEWER handover no longer asks becomes ``replaced``.

**Not a second card** (owner, 2026-10-12). A question that asks what the
plan's own download (consent-download) or make-live question asks — same
intent, and about that question's step or subject (:func:`joins_gate`) —
JOINS that question instead of becoming a second card: status ``joined``,
``joined = {gate_id, invariant, step_id}``. It shows no card, and answering
it changes nothing — never a re-dispatch, never a plan change; the plan's
question is the one place the owner says yes (MEASURED task-20261012-104210:
a duplicate's answer appended a step, the plan rev moved and the download
yes given a second later no longer counted).

**Who answers.** Only the owner (:func:`okuro.orchestrator.authority.
check_owner_question`). The autopilot never sees these records — they are not
gates and not the engine's ``awaiting``; nothing waits for them, so a run
still ends (``completed_partial`` when its work was accepted) and the question
stays open after it.

**What an answer does** (:func:`answer`): it is recorded on the task and every
later subagent brief of the task carries it ("Owner decided: …",
:func:`owner_decided_lines`). What runs is :func:`answer_effect`'s, and the
feed words each option from the same rule at the moment it shows the card.
A WORK question of a running task whose asking part has finished gets that
part again as a follow-up through the B5 plan-change queue
(``change.redispatch``); a part not finished yet simply carries it on its next
try. A PLATFORM request (:func:`kind_of`) is never a card, in any run (owner,
2026-11-03): it is noted for the run's list of what okuro lacked and the
maintainers' gap register, and :func:`asks_owner` — the one test every card,
park and queue reads — says no to it, also for a record written before that
rule. A recurring run's question is linked to the definition's registry: a
later run asking the same question links to it instead of asking again, and
the answer is carried into the next run.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from okuro.orchestrator.yamlfast import yload

logger = logging.getLogger("okuro.orchestrator.owner_questions")

#: THE one way an agent brief tells the agent to read the owner's words —
#: every channel they arrive through uses it: a question's answer and reason
#: (ADRs), a note on a quality check (decision_guidance), an answer to an AI's
#: question, "improve it" on a Recipe. Owner, 2026-10-15: a note about a
#: mistake must make the AI understand where the work is wrong. Each channel
#: used to say "apply exactly / do NOT re-litigate", so a complaint became a
#: rule and no agent looked for its cause.
OWNER_WORDS_RULE = (
    "These are the owner's own words. A choice the owner made is binding. Where the "
    "owner says a result is wrong, the words name a symptom: find its root cause in "
    "what produced the result — the model, the workflow, its settings or its "
    "prompting — and fix it there, not in this one case. Show the fix on that case "
    "and on other inputs, or say why it cannot be fixed."
)

OPEN = "open"
ANSWERED = "answered"
REPLACED = "replaced"
#: The question is the plan's own download / make-live question (joins_gate).
JOINED = "joined"
#: A platform request (any run, owner 2026-11-03; a Try run since 2026-10-24),
#: or a Try run's prose line beside its agent's question: kept for the run's
#: list of what okuro lacked, the maintainers' gap register and the verdict
#: card — never a card of its own.
NOTED = "noted"
STATUSES = (OPEN, ANSWERED, REPLACED, JOINED, NOTED)

#: The marker of an HR9 self-report in a part's error (engine
#: ``_finalize_subtask`` check 3) — the feed words that cause, never "did not
#: pass the quality check".
HR9_MARKER = "Subagent self-reported outcome="

#: Task statuses after which a part is never dispatched again.
CLOSED_STATUSES = frozenset({"done", "failed", "completed_partial", "stopped", "cancelled"})
#: Part statuses after which it does not run again by itself.
FINISHED_PART = frozenset({"done", "failed", "skipped", "superseded", "stopped"})

_CAP_SUBJECT = 240
_CAP_LABEL = 160
_MAX_OPTIONS = 6

# ── parsing a prose line ──────────────────────────────────────────────────

_LETTERS = "ABCDEF"
# "User decision A/B/C: x, y, or z (context)."  /  "Option A/B: x or y"
_LIST_RE = re.compile(
    r"^\s*(?P<label>[^:]{0,40}?)\b\(?(?P<letters>[A-F](?:\s*/\s*[A-F]){1,5})\)?\s*[:\-—]\s*(?P<body>.+)$",
    re.S)
# "... x (A) or y (B)?"  /  "x (option A), or y (B)"
_INLINE_RE = re.compile(r"\((?:option\s+)?(?P<l>[A-F])\)", re.I)
# "(A) x; (B) y"  /  "A) x  B) y"
_LEAD_RE = re.compile(r"(?:^|[\s;,])\(?(?P<l>[A-F])\)\s+")
_TRAIL_CTX_RE = re.compile(r"\s*\((?P<ctx>[^()]*)\)\s*[.?!]*\s*$")
_LABEL_PREFIX_RE = re.compile(r"^\s*(?:[A-Za-z][\w\- ]{0,30}):\s+")


def _clean(text: Any, cap: int) -> str:
    s = " ".join(str(text or "").split()).strip()
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


def _cap_first(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def _strip_joiners(s: str) -> str:
    s = s.strip().strip(",;")
    s = re.sub(r"^(?:or|and|either)\s+", "", s.strip(), flags=re.I)
    return s.strip().rstrip(".?!,;").strip()


def _split_list(body: str, n: int) -> Optional[list[str]]:
    parts = [p for p in (_strip_joiners(x) for x in re.split(r",\s+(?:or\s+)?", body)) if p]
    if len(parts) == n:
        return parts
    parts = [p for p in (_strip_joiners(x)
                         for x in re.split(r",\s+(?:or\s+)?|\s+or\s+", body)) if p]
    return parts if len(parts) == n else None


def parse_prose(text: str) -> dict:
    """One prose question → ``{subject, options, why, parsed}``.

    ``options`` is ``[{"id": "A", "label": ...}]`` when the line names its
    choices with letters, else ``[]`` (a free answer). ``why`` is trailing
    context the AI gave ("gap spans 4 cycles"). Never raises."""
    raw = " ".join(str(text or "").split())
    out = {"subject": _clean(raw, _CAP_SUBJECT), "options": [], "why": "", "parsed": False}
    if not raw:
        return out
    try:
        m = _LIST_RE.match(raw)
        if m:
            letters = [x.strip() for x in m.group("letters").split("/")]
            body = m.group("body").strip()
            why = ""
            c = _TRAIL_CTX_RE.search(body)
            if c:
                why = c.group("ctx").strip()
                body = body[: c.start()]
            body = body.strip().rstrip(".?!")
            items = _split_list(body, len(letters))
            if items:
                return {
                    "subject": _clean(_cap_first(body) + "?", _CAP_SUBJECT),
                    "options": [{"id": l, "label": _clean(_cap_first(t), _CAP_LABEL)}
                                for l, t in zip(letters, items)],
                    "why": _clean(why, _CAP_SUBJECT), "parsed": True,
                }
        marks = list(_INLINE_RE.finditer(raw))
        if len(marks) >= 2 and [x.group("l").upper() for x in marks] == list(_LETTERS[:len(marks)]):
            opts, start = [], 0
            for x in marks:
                seg = raw[start:x.start()]
                if not opts:
                    seg = _LABEL_PREFIX_RE.sub("", seg)
                opts.append(_strip_joiners(seg))
                start = x.end()
            tail = raw[start:].lstrip("?.!,; ").strip()
            if all(opts):
                subject = " or ".join(opts)
                return {
                    "subject": _clean(_cap_first(subject) + "?", _CAP_SUBJECT),
                    "options": [{"id": _LETTERS[i], "label": _clean(_cap_first(t), _CAP_LABEL)}
                                for i, t in enumerate(opts)],
                    "why": _clean(tail, _CAP_SUBJECT), "parsed": True,
                }
        lead = list(_LEAD_RE.finditer(raw))
        if len(lead) >= 2 and [x.group("l").upper() for x in lead] == list(_LETTERS[:len(lead)]):
            head = raw[: lead[0].start()].strip()
            opts = []
            for i, x in enumerate(lead):
                end = lead[i + 1].start() if i + 1 < len(lead) else len(raw)
                opts.append(_strip_joiners(raw[x.end():end]))
            if all(opts):
                return {
                    "subject": _clean(head.rstrip(":") or raw, _CAP_SUBJECT),
                    "options": [{"id": _LETTERS[i], "label": _clean(_cap_first(t), _CAP_LABEL)}
                                for i, t in enumerate(opts)],
                    "why": "", "parsed": True,
                }
    except Exception as exc:  # noqa: BLE001 — a line that cannot be parsed is a free answer
        logger.debug("owner question parse failed for %r: %r", raw[:80], exc)
    return out


def _structured(item: dict) -> Optional[dict]:
    q = _clean(item.get("question") or item.get("subject") or "", _CAP_SUBJECT)
    if not q:
        return None
    options = []
    for n, o in enumerate(list(item.get("options") or [])[:_MAX_OPTIONS]):
        if isinstance(o, dict):
            oid = str(o.get("id") or _LETTERS[n]).strip()[:24] or _LETTERS[n]
            label = _clean(o.get("label") or o.get("text") or "", _CAP_LABEL)
            detail = _clean(o.get("detail") or "", _CAP_SUBJECT)
        else:
            oid, label, detail = _LETTERS[n], _clean(o, _CAP_LABEL), ""
        if label:
            options.append({"id": oid, "label": label, **({"detail": detail} if detail else {})})
    rec = str(item.get("recommendation") or "").strip()
    ids = {o["id"] for o in options}
    if rec and rec not in ids:
        # A recommendation given by its label.
        rec = next((o["id"] for o in options if o["label"].lower() == rec.lower()), "")
    return {"subject": q, "options": options, "recommendation": rec,
            "why": _clean(item.get("why") or "", _CAP_SUBJECT),
            "raw": q, "source": "structured", "key": str(item.get("key") or "")[:80]}


#: Owner decision D1 = B (2026-10-12): a prose line is a question TO THE OWNER
#: when it asks ("?") or uses the owner's words. Every other line stays in the
#: handover as agent context ("M3 review hit its cap…" is a note, not a card).
_OWNER_WORDS_RE = re.compile(
    r"\b(?:decide[sd]?|deciding|decisions?|confirm\w*|approv\w*|provid\w*|grant\w*|"
    r"users?|owners?|choose|choosing)\b", re.I)


def is_owner_question(line: str) -> bool:
    """D1 = B — does this prose line ask the owner something?"""
    text = str(line or "")
    return "?" in text or bool(_OWNER_WORDS_RE.search(text))


def asks_only_the_owner(brief: Optional[dict]) -> bool:
    """Retries = A (2026-10-12): the part reported ``partial`` and EVERY open
    question of its handover is an owner question (structured, or prose by
    :func:`is_owner_question`) — trying again without the answer cannot
    change the outcome, so the engine puts it to the owner at once."""
    brief = brief or {}
    if str(brief.get("outcome") or "").strip().lower() != "partial":
        return False
    prose = [x for x in (brief.get("open_questions") or []) if isinstance(x, str) and x.strip()]
    structured = [x for x in (brief.get("owner_questions") or []) if isinstance(x, dict)]
    structured += _platform_items(brief)
    if not prose and not structured:
        return False
    return all(is_owner_question(x) for x in prose)


def _platform_items(brief: dict) -> list[dict]:
    return [x for x in (brief.get("platform_requests") or [])
            if isinstance(x, dict) and str(x.get("summary") or "").strip()]


#: The option of a platform question that never re-runs the part.
PLATFORM_WAIT = "wait"

#: The two kinds of owner question (2026-10-17). A PLATFORM request tells the
#: owner what okuro itself lacks: it informs and never runs a part again — a
#: re-run cannot give okuro what it lacks (MEASURED task-20261016-092045: the
#: request part 7.2 filed would have re-run the translator writer while its
#: Recipe was live). A WORK question is one whose answer the part's work needs.
KIND_PLATFORM = "platform"
KIND_WORK = "work"


#: The key every platform request carries (:func:`platform_question`); a
#: recurring registry row keeps it as ``struct_key`` and a carried answer as
#: ``key`` — the only mark such a row has.
PLATFORM_KEY_PREFIX = "platform:"


def kind_of(q: dict) -> str:
    """:data:`KIND_PLATFORM` for a platform request (also a record written
    before the kinds, by its ``source``, and an answer carried from a
    recurring registry, by its ``key``), else :data:`KIND_WORK`."""
    q = q or {}
    if q.get("platform") or q.get("source") == "platform" or \
            str(q.get("key") or "").startswith(PLATFORM_KEY_PREFIX):
        return KIND_PLATFORM
    return KIND_WORK


def asks_owner(q: dict) -> bool:
    """THE test for "the owner has this to answer" — every card, park and
    queue reads it. An OPEN work question; never a platform request (owner,
    2026-11-03: what okuro lacked is never a card, in any run). A record left
    open by the earlier rule (a run before 2026-11-03, or not a Try run) reads
    as noted here, so it follows without a data change (MEASURED
    task-20261017-133028: 8 open platform cards, 4 filed after the Try-only
    rule landed)."""
    return isinstance(q, dict) and q.get("status") == OPEN and kind_of(q) == KIND_WORK


def answer_effect(kind: str, option_id: str, *, closed: bool, recurring: bool, parked: bool,
                  finished: bool, others_open: bool = False) -> str:
    """THE rule for what an answer does — :func:`answer` acts on it and the
    feed words each option's consequence from it, both from the part's state
    at that moment, so the card says what the answer does.

    ``parked``: the part's step waits on this part's questions (retries = A).
    ``finished``: the part is in :data:`FINISHED_PART`. ``closed``: the task
    is in :data:`CLOSED_STATUSES`. A platform request never re-runs a part
    that is not parked on it; ``noted`` = recorded on the task, nothing runs.
    """
    if parked:
        if kind == KIND_PLATFORM and option_id == PLATFORM_WAIT:
            return "waits_for_release"
        return "more_answers_needed" if others_open else "retry_with_answer"
    if closed:
        return "next_run" if recurring else "recorded"
    if kind == KIND_PLATFORM:
        return "noted" if (finished or option_id == PLATFORM_WAIT) else "next_try"
    return "redispatch_queued" if finished else "next_try"


def parked_phase(task, part_id) -> Optional[int]:
    """The step that waits on ``part_id``'s questions (the engine parked it
    on them, ``cause: owner_question``), or None."""
    aw = getattr(task, "awaiting", None)
    if aw is None or getattr(aw, "kind", "") != "blocked_review":
        return None
    pay = getattr(aw, "payload", None) or {}
    if (pay.get("cause") == "owner_question"
            and str(part_id) in {str(x) for x in pay.get("capped_subtasks") or []}):
        return int(pay.get("phase_id") or 0) or None
    return None


def part_finished(task, part_id) -> bool:
    return any(str(st.id) == str(part_id) and str(st.status) in FINISHED_PART
               for p in getattr(task, "phases", None) or [] for st in p.subtasks or [])


def platform_question(item: dict) -> dict:
    """A platform request (owner rule 2026-10-12, memory 90460cf4) as an owner
    question: okuro's own wording and options, never the agent's — so no
    option can read "change okuro's code". ``platform`` marks the record
    (:func:`kind_of`); what each answer does is :func:`answer_effect`'s."""
    from okuro.orchestrator.product_guard import PLATFORM_OPTIONS

    summary = _clean(item.get("summary") or "", _CAP_SUBJECT)
    needed = _clean(item.get("needed_for") or "", _CAP_SUBJECT)
    workaround = _clean(item.get("workaround") or "", _CAP_SUBJECT)
    options = [dict(o) for o in PLATFORM_OPTIONS]
    if workaround:
        options[0]["detail"] = workaround
    subject = _clean(f"Platform request — okuro lacks: {summary}", _CAP_SUBJECT)
    why = needed or "okuro's own code changes only through its maintainers' releases."
    key = PLATFORM_KEY_PREFIX + hashlib.sha1(summary.lower().encode()).hexdigest()[:12]
    return {"subject": subject, "options": options,
            "recommendation": "narrow" if workaround else PLATFORM_WAIT,
            "why": why, "raw": subject, "source": "platform", "key": key,
            "platform": {"summary": summary, "needed_for": needed, "workaround": workaround}}


def questions_from_brief(brief: Optional[dict]) -> list[dict]:
    """The owner questions one handover brief asks (see module doc)."""
    brief = brief or {}
    out: list[dict] = []
    for item in brief.get("owner_questions") or []:
        if isinstance(item, dict):
            q = _structured(item)
            if q:
                out.append(q)
    out += [platform_question(item) for item in _platform_items(brief)]
    outcome = str(brief.get("outcome") or "").strip().lower()
    if outcome != "success":
        for line in brief.get("open_questions") or []:
            if not isinstance(line, str) or not line.strip() or not is_owner_question(line):
                continue
            # The prose restating a structured question carries its choices,
            # not its words (MEASURED task-20261012-104210 15:07:57: "How to
            # unblock the Film Recipe draft…?" + A/B/C, and "Film Recipe draft
            # blocked: add 10 backend classes… (option A), hand-build the
            # graph (B), or stop (C)?" became two cards for one question).
            if any(similar(line, q["raw"]) or similar(line, _with_choices(q)) for q in out):
                continue
            p = parse_prose(line)
            out.append({"subject": p["subject"], "options": p["options"], "recommendation": "",
                        "why": p["why"], "raw": " ".join(line.split()), "source": "prose",
                        "key": ""})
    return out


# ── "the same question" ───────────────────────────────────────────────────

_STOP = frozenset(
    "the a an and or of to for in on is are be by it its this that with as at from do does "
    "need needs can should will would which what who whose not no yes user owner decision "
    "option options choose pick confirm".split())
_CTX_RE = re.compile(r"\([^)]*\b(?:cycles?|attempts?|retry|runs?|days?|weeks?)\b[^)]*\)", re.I)


def _tokens(text: str) -> set[str]:
    s = _CTX_RE.sub(" ", str(text or "").lower())
    return {w for w in re.findall(r"[a-z][a-z0-9_\-]{2,}", s) if w not in _STOP}


def score(a: str, b: str) -> float:
    """How alike two wordings are, 0..1 — 0 below the link threshold.
    Conservative on purpose: a false link would hide a NEW question behind an
    old answer, a missed link only asks twice. Jaccard >= 0.5 on content
    words, or one wording nearly inside the other (>= 0.8 of the shorter one,
    at least 4 words)."""
    if not a or not b:
        return 0.0
    if " ".join(a.split()).lower() == " ".join(b.split()).lower():
        return 1.0
    A, B = _tokens(a), _tokens(b)
    if not A or not B:
        return 0.0
    inter = len(A & B)
    jac = inter / len(A | B)
    if jac >= 0.5:
        return jac
    small = min(len(A), len(B))
    if small >= 4 and inter / small >= 0.8:
        return 0.5
    return 0.0


def similar(a: str, b: str) -> bool:
    """Two wordings of the same question (see :func:`score`)."""
    return score(a, b) > 0


def _with_choices(q: dict) -> str:
    """A question with the labels of its choices — the words a prose line
    that restates it shares with it."""
    labels = " ".join(str(o.get("label") or "") for o in q.get("options") or [])
    return f"{q.get('raw') or q.get('subject') or ''} {labels}".strip()


def _wordings(q: dict) -> list[str]:
    return [w for w in [str(q.get("raw") or q.get("subject") or "")] + list(q.get("wordings") or []) if w]


def _match(r: dict, candidates: Iterable[dict], skip: set = frozenset()) -> Optional[dict]:
    """The candidate that is best the same question as ``r`` (its explicit
    key first, else the highest :func:`score` over every wording it had)."""
    best, best_s = None, 0.0
    for c in candidates:
        if c.get("id", c.get("key")) in skip:
            continue
        if r.get("key") and r["key"] in (c.get("key"), c.get("struct_key")):
            return c
        s = max((score(w, r["raw"]) for w in _wordings(c)), default=0.0)
        if s > best_s:
            best, best_s = c, s
    return best


# ── "the plan's own download / make-live question" ────────────────────────

_DOWNLOAD_RE = re.compile(
    r"\b(?:download\w*|pull(?:s|ing|ed)?|fetch\w*|install\w*|\d+(?:[.,]\d+)?\s*gb)\b", re.I)
_LIVE_RE = re.compile(r"\b(?:make|makes|making|set|go|goes|going|put)\s+(?:it\s+|this\s+|them\s+)?"
                      r"live\b|\bgo[- ]live\b", re.I)
#: Words in a model id / file name that say nothing about WHICH model.
_GENERIC = frozenset(
    "huggingface civitai comfy comfyui org safetensors gguf ckpt bin pth model models "
    "checkpoint checkpoints diffusion diffusers vae vaes text encoder encoders unet lora loras "
    "fp16 fp32 bf16 fp8 int8 int4 nf4 main the and for with".split())


def _intent(text: str) -> str:
    """``consent-download`` / ``make-live`` when the words ask that, else ""."""
    if _LIVE_RE.search(text or ""):
        return "make-live"
    if _DOWNLOAD_RE.search(text or ""):
        return "consent-download"
    return ""


def _name_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9]{2,}", str(text or "").lower())
            if w not in _GENERIC and w not in _STOP}


def _gate_subject_tokens(task, phase_id: int, gate) -> set[str]:
    """The names a download / make-live question is about: the models and
    files of the downloads it covers, its Recipe."""
    from okuro.orchestrator import authority

    out = _name_tokens(str(getattr(gate, "subject_recipe_id", "") or ""))
    try:
        for st in authority.guarded_parts(task, phase_id, gate):
            subj = authority.job_subject(authority.effective_args(st))
            out |= _name_tokens(f"{subj['catalog_id'].split(':', 1)[-1]} {subj['file']}")
    except Exception as exc:  # noqa: BLE001 — an unreadable args file: no names
        logger.debug("subject names of %s unreadable: %r", getattr(gate, "id", "?"), exc)
    return out


def joins_gate(task, q: dict) -> Optional[dict]:
    """The plan's own download / make-live question that ``q`` duplicates, as
    ``{gate_id, invariant, step_id}``, or None. A match needs the SAME intent
    (download / install, or make live — by the question's words) and the same
    step (``q.step_id`` = the question's step) or the same subject (a model /
    file / Recipe name of that question in ``q``'s words). Only a question
    still in force counts: open (pending) or answered (resolved), and the
    gate its id names (``gate_identity.is_live`` — not an older gate a
    re-plan left under the same id)."""
    from okuro.orchestrator import authority
    from okuro.orchestrator.gate_identity import is_live

    words = f"{q.get('subject') or ''} {q.get('raw') or ''}"
    intent = _intent(words)
    if not intent:
        return None
    names = _name_tokens(f"{words} {q.get('why') or ''}")
    step = q.get("step_id")
    for p in sorted(getattr(task, "phases", None) or [], key=lambda p: p.id):
        g = getattr(p, "decision_gate", None)
        if g is None or str(getattr(g, "status", "") or "") not in ("pending", "resolved"):
            continue
        if not is_live(task, p):
            continue
        if authority.gate_invariant(g) != intent:
            continue
        if p.subtasks and all(getattr(s, "status", "") == "superseded" for s in p.subtasks):
            continue                                # a replaced step's question
        if (step is not None and str(step) == str(p.id)) or \
                names & _gate_subject_tokens(task, p.id, g):
            return {"gate_id": str(g.id), "invariant": intent, "step_id": int(p.id)}
    return None


def _joined_words(q: dict) -> str:
    j = q.get("joined") or {}
    what = "make-live" if j.get("invariant") == "make-live" else "download"
    return (f"This is the {what} question at step {j.get('step_id')} ({j.get('gate_id')}) — "
            "answer it there. Nothing was answered here.")


def _remember_wording(q: dict, raw: str) -> None:
    ws = [w for w in (q.get("wordings") or []) if w != raw]
    q["wordings"] = (ws + [raw])[-5:]


# ── the task record ───────────────────────────────────────────────────────


def _now() -> str:
    from okuro import clock

    return clock.utc_now_naive().isoformat()


def _qid(task_id: str, part_id: str, raw: str) -> str:
    h = hashlib.sha1(f"{task_id}|{part_id}|{raw}".encode("utf-8")).hexdigest()[:10]
    return f"oq-{h}"


def _step_of(task, part_id: str) -> tuple[Optional[int], str]:
    for p in getattr(task, "phases", None) or []:
        for st in p.subtasks or []:
            if str(st.id) == str(part_id):
                return int(p.id), str(st.role or "")
    return None, ""


def _try_run(task) -> bool:
    try:
        from okuro.orchestrator.onboarding_binding import is_try_run

        return is_try_run(task)
    except Exception:  # noqa: BLE001 — unreadable: the ordinary rule
        return False


def recurring_dir_for(tasks_dir: Path) -> Path:
    """``recurring/`` beside ``tasks/`` (api.main OKURO_ROOT, config default)."""
    return Path(tasks_dir).parent / "recurring"


def record_from_handover(task_id: str, part_id: str, tasks_dir: Path, *,
                         handover: Optional[dict],
                         recurring_dir: Optional[Path] = None) -> list[dict]:
    """Record the owner questions ``handover`` (a role_handovers row) asks
    for ``part_id``. Idempotent per handover. Returns the records it created
    or updated. Best-effort for the caller: raises only on a broken task."""
    from okuro.orchestrator.state import _locked_task_dir, append_log, load_task, save_task_meta

    if not handover:
        return []
    brief = handover.get("brief") or {}
    raised = questions_from_brief(brief)
    hid = str(handover.get("id") or "")
    if not raised and str(brief.get("outcome") or "").lower() == "success":
        return []
    touched: list[dict] = []
    new_ids: list[str] = []
    joined_ids: list[str] = []
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        step_id, role = _step_of(task, part_id)
        recs = [dict(q) for q in (task.owner_questions or [])]
        mine = [q for q in recs if str(q.get("part_id")) == str(part_id)]
        if hid and mine and all(q.get("handover_id") == hid for q in mine) and \
                len(raised) <= len(mine):
            return []  # the same handover read again (a re-finalize)
        now = _now()
        matched: set[str] = set()
        for r in raised:
            hit = _match(r, mine, skip=matched)
            if hit is not None:
                matched.add(hit["id"])
                hit["times_raised"] = int(hit.get("times_raised") or 1) + (
                    0 if hit.get("handover_id") == hid else 1)
                hit["handover_id"] = hid
                hit["updated_at"] = now
                if hit.get("status") == REPLACED:
                    hit["status"] = OPEN
                _remember_wording(hit, r["raw"])
                if hit.get("status") == OPEN:
                    # The newest wording is what the owner reads; options a
                    # newer handover parsed are never thrown away.
                    hit.update({"subject": r["subject"], "raw": r["raw"], "why": r["why"] or hit.get("why", ""),
                                "source": r["source"]})
                    if r["options"] or not hit.get("options"):
                        hit["options"] = r["options"]
                        hit["recommendation"] = r["recommendation"]
                    if r.get("key"):
                        hit["key"] = r["key"]
                touched.append(hit)
                continue
            q = {
                "id": _qid(task_id, part_id, r["raw"]),
                "part_id": str(part_id), "step_id": step_id, "role": role,
                "subject": r["subject"], "options": r["options"],
                "recommendation": r["recommendation"], "why": r["why"], "raw": r["raw"],
                "source": r["source"], "key": r.get("key", ""),
                **({"platform": r["platform"]} if r.get("platform") else {}),
                "outcome": str(brief.get("outcome") or ""),
                "status": OPEN, "raised_at": now, "updated_at": now,
                "handover_id": hid, "times_raised": 1,
            }
            if any(x["id"] == q["id"] for x in recs):
                q["id"] = _qid(task_id, part_id, r["raw"] + now)
            recs.append(q)
            mine.append(q)
            matched.add(q["id"])
            touched.append(q)
            new_ids.append(q["id"])
        # What okuro itself lacked is noted, never asked — in EVERY run (owner,
        # 2026-11-03; a Try run only since 2026-10-24): no answer can give
        # okuro what it lacks.
        for q in touched:
            if q.get("status") == OPEN and kind_of(q) == KIND_PLATFORM:
                q["status"] = NOTED
        # A run a Try started reaches the owner at four moments only. Its
        # agent asks in ``owner_questions`` (the honest exit's channel);
        # a prose line beside such a question is the agent's note — kept, never
        # a card of its own (MEASURED task-20261025-002930: two option-less
        # cards beside the one question, one restating it, one a scope note).
        # Prose alone still asks: the agent may have missed the channel.
        if _try_run(task):
            asked = any(r.get("source") == "structured" for r in raised)
            for q in touched:
                if q.get("status") == OPEN and asked and q.get("source") == "prose":
                    q["status"] = NOTED
        # Owner, 2026-10-12 — a question the plan's own download / make-live
        # question already asks joins it: no second card, no answer path.
        for q in touched:
            if q.get("status") == OPEN:
                j = joins_gate(task, q)
                if j:
                    q["status"], q["joined"] = JOINED, j
                    joined_ids.append(q["id"])
        # A newer handover of this part that no longer asks a question:
        # the AI moved on — the old wording is not shown as open any more.
        for q in mine:
            if (q["id"] not in matched and q.get("status") == OPEN
                    and q.get("handover_id") != hid):
                q["status"] = REPLACED
                q["replaced_at"] = now
                touched.append(q)
        task.owner_questions = recs
        save_task_meta(task, tasks_dir)
        def_id = str(getattr(task, "recurring_def_id", "") or "")
    for q in touched:
        if q["id"] in joined_ids:
            append_log(task_id, {"type": "owner_question_joined", "question_id": q["id"],
                                 "subtask": str(part_id), **q["joined"]}, tasks_dir)
        elif q["id"] in new_ids:
            if q.get("status") != NOTED:
                append_log(task_id, {"type": "owner_question_raised", "question_id": q["id"],
                                     "subtask": str(part_id),
                                     "options": len(q.get("options") or []),
                                     "source": q.get("source")}, tasks_dir)
            if q.get("platform"):
                append_log(task_id, {"type": "platform_request", "question_id": q["id"],
                                     "subtask": str(part_id), **q["platform"]}, tasks_dir)
    fresh = [q["platform"] for q in touched if q.get("platform") and q["id"] in new_ids]
    if fresh:
        # one register across runs: the same gap met again is counted, not re-filed
        try:
            from okuro.orchestrator import platform_gaps as G

            G.link(task_id, str(part_id), fresh, tasks_dir)
            G.refresh_register_doc(tasks_dir)
        except Exception as exc:  # noqa: BLE001 — the run's own record stands
            logger.warning("platform gap register not updated for %s: %r", task_id, exc)
    if any(q.get("platform") for q in touched):
        refresh_platform_list(task_id, tasks_dir)
    if def_id:
        rdir = recurring_dir or recurring_dir_for(tasks_dir)
        _link_recurring(task_id, def_id, [q for q in touched if q.get("status") == OPEN],
                        tasks_dir, rdir)
        _retire_recurring(def_id, [q for q in touched if q.get("status") == REPLACED], rdir)
    return touched


# ── the recurring definition's registry ───────────────────────────────────


def _registry_path(recurring_dir: Path, def_id: str) -> Path:
    return Path(recurring_dir) / "owner_questions" / f"{def_id}.yaml"


@contextlib.contextmanager
def _registry_lock(path: Path):
    from okuro.system import file_lock

    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f".{path.name}.lock")
    with open(lock, "a") as fh:
        file_lock.lock(fh)
        try:
            yield
        finally:
            file_lock.unlock(fh)


def _registry_read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = yload(path.read_text()) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("owner-question registry %s unreadable: %r", path, exc)
        return []
    return [q for q in (data.get("questions") or []) if isinstance(q, dict) and q.get("key")]


def _registry_write(path: Path, rows: list[dict]) -> None:
    from okuro.orchestrator.state import _atomic_write

    _atomic_write(path, yaml.safe_dump({"questions": rows}, default_flow_style=False,
                                       sort_keys=False, allow_unicode=True))


def registry(recurring_dir: Path, def_id: str) -> list[dict]:
    return _registry_read(_registry_path(recurring_dir, def_id))


def _link_recurring(task_id: str, def_id: str, records: list[dict], tasks_dir: Path,
                    recurring_dir: Path) -> None:
    """Link each open record to the definition's registry: the same question
    raised by an earlier run is ONE entry (its runs listed); one the owner
    already answered is closed on this task with that answer."""
    from okuro.orchestrator.state import _locked_task_dir, append_log, load_task, save_task_meta

    if not records:
        return
    path = _registry_path(recurring_dir, def_id)
    links: dict[str, dict] = {}
    with _registry_lock(path):
        rows = _registry_read(path)
        now = _now()
        for q in records:
            row = next((x for x in rows if x["key"] == (q.get("recurring") or {}).get("key")), None)
            if row is None:
                row = _match({"raw": q["raw"], "key": q.get("key") or ""}, rows)
            if row is not None and row.get("status") == REPLACED:
                row["status"] = OPEN  # asked again by a later run
            if row is None:
                row = {"key": "rq-" + hashlib.sha1(f"{def_id}|{q['raw']}".encode()).hexdigest()[:10],
                       "status": OPEN, "first_task": task_id, "tasks": [],
                       "first_raised_at": now}
                rows.append(row)
            _remember_wording(row, q["raw"])
            row.update({"subject": q["subject"], "raw": q["raw"], "why": q.get("why") or "",
                        "struct_key": q.get("key") or row.get("struct_key", ""), "updated_at": now})
            if q.get("options") or not row.get("options"):
                row["options"] = q.get("options") or []
                row["recommendation"] = q.get("recommendation") or ""
            if task_id not in row["tasks"]:
                row["tasks"] = (list(row.get("tasks") or []) + [task_id])[-50:]
            links[q["id"]] = {"key": row["key"], "status": row.get("status", OPEN),
                              "answer": row.get("answer"), "runs": len(row["tasks"])}
        _registry_write(path, rows)
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        recs = [dict(q) for q in task.owner_questions or []]
        for q in recs:
            ln = links.get(q["id"])
            if not ln:
                continue
            q["recurring"] = {"def_id": def_id, "key": ln["key"], "runs": ln["runs"]}
            if ln["status"] == ANSWERED and ln.get("answer") and q.get("status") == OPEN:
                q["status"] = ANSWERED
                q["answer"] = {**ln["answer"], "via": "recurring"}
                append_log(task_id, {"type": "owner_question_already_answered",
                                     "question_id": q["id"], "key": ln["key"]}, tasks_dir)
        task.owner_questions = recs
        save_task_meta(task, tasks_dir)


def _retire_recurring(def_id: str, records: list[dict], recurring_dir: Path) -> None:
    """A question the AI no longer asks (replaced on its task) is no longer
    open on the definition either — unless the owner already answered it."""
    keys = {(q.get("recurring") or {}).get("key") for q in records} - {None, ""}
    if not keys:
        return
    path = _registry_path(recurring_dir, def_id)
    with _registry_lock(path):
        rows = _registry_read(path)
        for x in rows:
            if x["key"] in keys and x.get("status") == OPEN:
                x["status"] = REPLACED
        _registry_write(path, rows)


def carry_into_run(task_id: str, def_id: str, tasks_dir: Path,
                   recurring_dir: Optional[Path] = None) -> list[dict]:
    """A new run of ``def_id`` starts with every answer the owner gave to a
    question of an earlier run: recorded as answered on the task (``via:
    "recurring"``), so its brief says "Owner decided: …" and the question is
    not asked again while the answer stands."""
    from okuro.orchestrator.state import _locked_task_dir, load_task, save_task_meta

    rows = registry(recurring_dir or recurring_dir_for(tasks_dir), def_id)
    answered = [r for r in rows if r.get("status") == ANSWERED and r.get("answer")]
    if not answered:
        return []
    out = []
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        recs = [dict(q) for q in task.owner_questions or []]
        have = {(q.get("recurring") or {}).get("key") for q in recs}
        for r in answered:
            if r["key"] in have:
                continue
            q = {"id": "oq-" + r["key"][3:], "part_id": "", "step_id": None, "role": "",
                 "subject": r.get("subject", ""), "options": r.get("options") or [],
                 "recommendation": r.get("recommendation", ""), "why": r.get("why", ""),
                 "raw": r.get("raw", ""), "source": "carried", "key": r.get("struct_key", ""),
                 "status": ANSWERED, "raised_at": r.get("first_raised_at", ""),
                 "updated_at": _now(), "carried": True,
                 "recurring": {"def_id": def_id, "key": r["key"], "runs": len(r.get("tasks") or [])},
                 "answer": {**r["answer"], "via": "recurring"}}
            recs.append(q)
            out.append(q)
        task.owner_questions = recs
        save_task_meta(task, tasks_dir)
    return out


# ── the answer ────────────────────────────────────────────────────────────


class QuestionNotOpen(ValueError):
    """The question was answered already, replaced, or is the plan's own
    download / make-live question (joined) — nothing changed."""


def answer(task_id: str, question_id: str, tasks_dir: Path, *, option_id: str = "",
           text: str = "", actor: str, surface: str = "",
           recurring_dir: Optional[Path] = None) -> dict:
    """The owner answers one question. Returns ``{question, effect}``;
    ``effect`` (decided by :func:`answer_effect`) ∈ ``retry_with_answer`` (the
    step was parked on this question: the caller re-runs the part,
    ``phase_id`` given), ``more_answers_needed`` (parked, another question of
    the part is still open), ``redispatch_queued`` (a work question of a
    finished part: the part runs again with the answer), ``next_try`` (the
    part has not finished; its next try carries it), ``next_run`` (a closed
    recurring run: the next run carries it), ``waits_for_release`` (a
    platform request answered "wait" on a step parked on it: nothing runs,
    the step stays parked until the owner's Retry after a release),
    ``noted`` (a platform request on a part not parked on it: recorded,
    nothing runs), ``recorded`` (a closed one-off task: kept on the task; for
    a work question ``follow_up`` is the text the owner may send as a
    follow-up — D2 = B, nothing runs by itself).

    Raises :class:`~okuro.orchestrator.authority.AuthorityRefused` for anyone
    but the owner, :class:`QuestionNotOpen` for an answered / replaced one,
    ``KeyError`` for an unknown id and ``ValueError`` for a bad option."""
    from okuro.orchestrator import authority
    from okuro.orchestrator.state import (
        _locked_task_dir, append_log, load_task, record_intervention, save_task_meta,
    )

    authority.check_owner_question(actor, surface)
    text = _clean(text, 2000)
    # The plan's own download / make-live question may have come after this
    # one was raised (a re-plan added it): it joins now and is NOT answered —
    # its answer would re-dispatch a part and change the plan under the yes.
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        recs = [dict(q) for q in task.owner_questions or []]
        q = next((x for x in recs if x.get("id") == question_id), None)
        joined_now = joins_gate(task, q) if q is not None and q.get("status") == OPEN else None
        if joined_now:
            q["status"], q["joined"] = JOINED, joined_now
            task.owner_questions = recs
            save_task_meta(task, tasks_dir)
    if joined_now:
        append_log(task_id, {"type": "owner_question_joined", "question_id": question_id,
                             "subtask": str(q.get("part_id") or ""), **joined_now}, tasks_dir)
        raise QuestionNotOpen(_joined_words(q))
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        recs = [dict(q) for q in task.owner_questions or []]
        q = next((x for x in recs if x.get("id") == question_id), None)
        if q is None:
            raise KeyError(question_id)
        if q.get("status") == JOINED:
            raise QuestionNotOpen(_joined_words(q))
        if q.get("status") != OPEN:
            raise QuestionNotOpen(
                f"This question is {q.get('status')} — nothing was changed.")
        options = q.get("options") or []
        label = ""
        if option_id:
            opt = next((o for o in options if str(o.get("id")) == str(option_id)), None)
            if opt is None:
                raise ValueError(f"{option_id!r} is not one of this question's options")
            label = str(opt.get("label") or "")
        elif not text:
            raise ValueError("An answer needs an option or your own words.")
        ans = {"option_id": str(option_id or ""), "label": label, "text": text,
               "who": authority.OWNER, "surface": surface, "at": _now(), "via": ""}
        q["status"] = ANSWERED
        q["answer"] = ans
        task.owner_questions = recs
        save_task_meta(task, tasks_dir)
        status = str(task.status or "")
        def_id = str(task.recurring_def_id or "")
        part = next((st for p in task.phases for st in p.subtasks
                     if str(st.id) == str(q.get("part_id"))), None)
        # Retries = A — the step is parked on this part's question: the
        # answer (once the part has no other open question) runs it again.
        park = parked_phase(task, q.get("part_id"))
        others_open = any(x.get("status") == OPEN and str(x.get("part_id")) == str(q.get("part_id"))
                          for x in recs)
    append_log(task_id, {"type": "owner_question_answered", "question_id": question_id,
                         "option_id": ans["option_id"], "actor": actor, "surface": surface},
               tasks_dir)
    link = q.get("recurring") or {}
    if def_id and link.get("key"):
        _answer_registry(def_id, link["key"], ans, task_id, tasks_dir,
                         recurring_dir or recurring_dir_for(tasks_dir))
    kind = kind_of(q)
    effect = answer_effect(kind, ans["option_id"], closed=status in CLOSED_STATUSES,
                           recurring=bool(def_id), parked=park is not None,
                           finished=part is not None and str(part.status) in FINISHED_PART,
                           others_open=others_open)
    if effect == "redispatch_queued":
        entry = record_intervention(
            task_id, _redispatch_text(q, ans), tasks_dir, kind="continuation",
            source="owner_answer",
            change={"status": "queued",
                    "redispatch": {"part_id": str(part.id), "question_id": question_id}})
        with _locked_task_dir(task_id, tasks_dir):
            task = load_task(task_id, tasks_dir)
            recs = [dict(x) for x in task.owner_questions or []]
            for x in recs:
                if x.get("id") == question_id:
                    x["redispatch"] = {"entry_id": entry.id}
            task.owner_questions = recs
            save_task_meta(task, tasks_dir)
    out = {"question": q, "effect": effect}
    if park is not None:
        out["phase_id"] = park
    if effect == "recorded" and kind == KIND_WORK:
        # D2 = B — a closed one-off task: the owner may run the work again
        # with the answer (Continue, pre-filled; nothing runs until they send).
        out["follow_up"] = _follow_up_text(q, ans)
    return out


def _answer_words(ans: dict) -> str:
    label = str(ans.get("label") or "")
    text = str(ans.get("text") or "")
    if label and text:
        return f"{label} — “{text}”"
    return label or f"“{text}”"


def _follow_up_text(q: dict, ans: dict) -> str:
    return (f"Owner decided: {q.get('subject')} \u2192 {_answer_words(ans)}. "
            f"Run the work again against this answer.")


def _redispatch_text(q: dict, ans: dict) -> str:
    return (f"Owner decided: {q.get('subject')} → {_answer_words(ans)}. "
            f"Run part {q.get('part_id')} again against this answer.")


def _answer_registry(def_id: str, key: str, ans: dict, task_id: str, tasks_dir: Path,
                     recurring_dir: Path) -> None:
    """The answer stands for the definition: later runs carry it, and every
    run that asked the same question shows it answered (linked)."""
    from okuro.orchestrator.state import _locked_task_dir, load_task, save_task_meta

    path = _registry_path(recurring_dir, def_id)
    with _registry_lock(path):
        rows = _registry_read(path)
        row = next((x for x in rows if x["key"] == key), None)
        if row is None:
            return
        row["status"] = ANSWERED
        row["answer"] = {**ans, "from_task": task_id}
        _registry_write(path, rows)
        others = [t for t in row.get("tasks") or [] if t != task_id]
    for other in others:
        if not (Path(tasks_dir) / other / "task.yaml").exists():
            continue
        try:
            with _locked_task_dir(other, tasks_dir):
                t = load_task(other, tasks_dir)
                recs = [dict(x) for x in t.owner_questions or []]
                changed = False
                for x in recs:
                    if (x.get("recurring") or {}).get("key") == key and x.get("status") == OPEN:
                        x["status"] = ANSWERED
                        x["answer"] = {**ans, "via": "linked", "from_task": task_id}
                        changed = True
                if changed:
                    t.owner_questions = recs
                    save_task_meta(t, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — another run's card, best-effort
            logger.warning("linking the answer into %s failed: %r", other, exc)


# ── what later briefs carry ───────────────────────────────────────────────


def owner_decided_lines(task) -> list[str]:
    """One line per answered owner question of ``task`` (incl. answers carried
    from an earlier recurring run) — the dispatcher's "Owner decided" block."""
    out = []
    for q in getattr(task, "owner_questions", None) or []:
        if q.get("status") != ANSWERED or not q.get("answer"):
            continue
        out.append(f"Owner decided: {q.get('subject')} → {_answer_words(q['answer'])}")
    return out


def waits_on_owner(task, part_id: str) -> bool:
    """Does ``part_id`` have an OPEN question only the owner answers? A part
    whose every question joined the plan's own download / make-live question
    does not (that question is asked when the run reaches it), and neither
    does a part that only noted what okuro lacked (:func:`asks_owner`)."""
    return any(asks_owner(q) and str(q.get("part_id")) == str(part_id)
               for q in getattr(task, "owner_questions", None) or [])


def asked_again(task, part_id: str) -> bool:
    """Has a later attempt of ``part_id`` asked the owner the SAME open
    question again (``times_raised`` ≥ 2)? A retry exists to close what the AI
    can close; one that comes back with the owner's question unanswered could
    not answer it, and the next one cannot either (MEASURED task-20261025-
    002930: three attempts, the same question each time, notes beside it kept
    every retry going — about 8 minutes each, then the cap ended the part)."""
    return any(asks_owner(q) and str(q.get("part_id")) == str(part_id)
               and int(q.get("times_raised") or 1) >= 2
               for q in getattr(task, "owner_questions", None) or [])


def open_questions_of(task) -> list[dict]:
    """The questions the owner has to answer on ``task`` (:func:`asks_owner`)."""
    return [q for q in getattr(task, "owner_questions", None) or [] if asks_owner(q)]


# ── every platform request of a run, in ONE owner-visible list ────────────
#
# 2026-10-17 (silent workarounds, class c): the owner sees what okuro itself
# lacked without reading any part's reasons and without waiting for each
# request's question in the one-at-a-time deck. One task-level document in
# the task's Documents, rewritten whenever a request is recorded; it holds
# only what does not change after filing (no answer state to go stale).

PLATFORM_LIST_TITLE = "What okuro lacked in this run"
PLATFORM_LIST_AUTHOR = "okuro-platform-list"


def agent_notes_of(task) -> list[str]:
    """The prose lines a Try-started run's agent wrote beside its question
    (status NOTED, no platform request), newest wording, in the order raised."""
    return [str(q.get("subject") or q.get("raw") or "")
            for q in getattr(task, "owner_questions", None) or []
            if q.get("status") == NOTED and not q.get("platform")
            and str(q.get("subject") or q.get("raw") or "").strip()]


def platform_requests_of(task) -> list[dict]:
    """Every platform request of ``task`` still on record (open or answered),
    one row per request (its key), in the order first raised:
    ``{summary, needed_for, workaround, steps, parts, raised_at}``."""
    rows: dict[str, dict] = {}
    for q in getattr(task, "owner_questions", None) or []:
        p = q.get("platform") if isinstance(q, dict) else None
        if not p or q.get("status") not in (OPEN, ANSWERED, NOTED):
            continue
        key = str(q.get("key") or p.get("summary") or "")
        row = rows.setdefault(key, {
            "summary": str(p.get("summary") or ""), "needed_for": str(p.get("needed_for") or ""),
            "workaround": str(p.get("workaround") or ""), "steps": [], "parts": [],
            "raised_at": str(q.get("raised_at") or "")})
        step = q.get("step_id") if q.get("step_id") is not None else _step_of_part(
            task, q.get("part_id"))
        if step is not None and step not in row["steps"]:
            row["steps"].append(step)
        if q.get("part_id") and str(q["part_id"]) not in row["parts"]:
            row["parts"].append(str(q["part_id"]))
        if not row["workaround"] and p.get("workaround"):
            row["workaround"] = str(p["workaround"])
    return sorted(rows.values(), key=lambda r: (min(r["steps"], default=0), r["raised_at"]))


def _cell(text: str) -> str:
    return " ".join(str(text or "").split()).replace("|", "/") or "—"


def platform_list_body(task, register: Optional[list[dict]] = None) -> str:
    """The list in okuro's words; each request in the AI's own words, with how
    many runs met the same gap (``register``: platform_gaps.gaps)."""
    from okuro.orchestrator.gate_messages import step_label
    from okuro.orchestrator.platform_gaps import _find

    rows = platform_requests_of(task)
    if not rows:
        return "No gap in okuro itself is on record for this run any more."
    lines = [
        "okuro itself lacked what is listed below while this run worked. Each one is kept "
        "for okuro's maintainers; the run did what it could without it.",
        "",
        "| Step | What okuro lacked | Needed for | What the run did instead | Runs that met it |",
        "|---|---|---|---|---:|",
    ]
    for r in rows:
        steps = ", ".join(step_label(s) for s in r["steps"]) or "This run"
        gap = _find(register or [], r["summary"]) if register else None
        runs = str(len(gap.get("tasks") or [])) if gap else "—"
        lines.append(f"| {steps} | {_cell(r['summary'])} | {_cell(r['needed_for'])} | "
                     f"{_cell(r['workaround'])} | {runs} |")
    return "\n".join(lines)


def refresh_platform_list(task_id: str, tasks_dir: Path) -> Optional[str]:
    """Write the run's platform list again (the new version supersedes the
    last). No document while the run has none. Returns the new id or None;
    never raises — the question on the task is the record that counts."""
    from okuro.orchestrator.state import load_task

    try:
        task = load_task(task_id, tasks_dir)
        rows = platform_requests_of(task)
        from okuro.db import get_db
        from okuro.sense import artifacts as arts

        prev = get_db().fetchone(
            "SELECT id FROM artifacts WHERE task_id = ? AND created_by = ? "
            "AND (subtask_id IS NULL OR subtask_id = '') AND confidence > 0.1 "
            "ORDER BY created_at DESC LIMIT 1", (task_id, PLATFORM_LIST_AUTHOR))
        prev_id = (prev.get("id") if isinstance(prev, dict) else prev[0]) if prev else None
        if not rows and not prev_id:
            return None
        n = len(rows)
        try:
            from okuro.orchestrator.platform_gaps import gaps as _gaps

            register = _gaps(tasks_dir)
        except Exception:  # noqa: BLE001 — the run's list stands without the counts
            register = None
        return arts.artifact_write(
            kind="report", title=PLATFORM_LIST_TITLE,
            body=platform_list_body(task, register),
            summary=f"{n} gap{'s' if n != 1 else ''} in okuro itself met by this run",
            media_type="text/markdown", audience="user", created_by=PLATFORM_LIST_AUTHOR,
            task_id=task_id, supersedes=prev_id)
    except Exception as exc:  # noqa: BLE001 — best-effort: the record is the question
        logger.warning("platform list of %s not written: %r", task_id, exc)
        return None


# ── the follow-up that runs the part again (B5 queue) ─────────────────────


def redispatch_phase(task, entry) -> Optional[Any]:
    """The step a queued ``redispatch`` follow-up adds: the asking part again
    (same role, same work), numbered after the plan's last step. Its brief
    carries the answer through :func:`owner_decided_lines`. None when the
    part is gone."""
    from okuro.orchestrator.state import Phase, Subtask

    rd = (getattr(entry, "change", None) or {}).get("redispatch") or {}
    pid = str(rd.get("part_id") or "")
    src_phase, src = None, None
    for p in task.phases:
        for st in p.subtasks:
            if str(st.id) == pid:
                src_phase, src = p, st
    if src is None:
        return None
    new_id = max((p.id for p in task.phases), default=0) + 1
    st = Subtask(
        id=f"{new_id}.1", role=src.role, description=src.description,
        risk=src.risk or "LOW", complexity=src.complexity or "standard", status="pending",
        artifact_name=f"{new_id}.1-{(src.artifact_name or 'findings').split('-', 1)[-1]}",
        phase=new_id,
    )
    return Phase(id=new_id, name=f"{src_phase.name} — with your answer", subtasks=[st])


def questions_for_parts(task, part_ids: Iterable[str]) -> list[dict]:
    ids = {str(x) for x in part_ids}
    return [q for q in getattr(task, "owner_questions", None) or []
            if str(q.get("part_id")) in ids]


# ── an AI's question in the event log, closed by the owner's answer ───────
#
# A part's AI also asks through the task's event log (an ``open_question``
# event, emit_task_event). While one is open, the quality check of its step
# routes to the owner (reviewer NEEDS_USER) instead of passing. The event is
# never marked answered: the owner answers on the STEP — accept anyway, try
# again with a note, a question of that step (download, go-live, plan
# change), or the part's own owner question. MEASURED task-20261015-114946
# step 9: answered twice (12:29 note, 12:51 accept anyway), every later
# check of the step still parked on the 12:23 question.


def _step_of_part(task, part_id) -> Optional[int]:
    step, _ = _step_of(task, str(part_id or ""))
    if step is not None:
        return step
    m = re.match(r"^(\d+)\.\d+", str(part_id or ""))
    return int(m.group(1)) if m else None


def _same_step(a, b) -> bool:
    try:
        return a is not None and b is not None and int(a) == int(b)
    except (TypeError, ValueError):
        return False


def _instant(value):
    """``value`` as an aware UTC datetime to the whole second (one writer,
    authority._now, keeps whole seconds), or None when unreadable."""
    from okuro import clock

    try:
        return clock.parse_to_utc(str(value)).replace(microsecond=0) if value else None
    except (TypeError, ValueError):
        return None


def owner_answers(task, step_id) -> list[dict]:
    """Every answer the OWNER gave on step ``step_id``, oldest first, as
    ``{at, how, text}``. From the task's own record: ``task.adrs`` (accept
    anyway, try again with a note, a question of the step) and
    ``task.owner_questions`` (an answer to a part's own question). Only a
    record that names the owner counts (:func:`authority.answered_by`): the
    autopilot may accept the work but never answers a question put to the
    owner (owner decision A, 2026-10-12), and a record with no actor is never
    assumed to be the owner's."""
    from okuro import clock
    from okuro.orchestrator import authority

    found = []
    for adr in getattr(task, "adrs", None) or []:
        if not isinstance(adr, dict) or authority.answered_by(adr) != authority.OWNER:
            continue
        d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
        # A task-wide accept records its first step and every part it accepted.
        parts = [str(p.get("subtask_id")) for p in d.get("parts") or [] if isinstance(p, dict)]
        if not (_same_step(adr.get("phase_id"), step_id)
                or any(_same_step(_step_of_part(task, p), step_id) for p in parts)):
            continue
        at = _instant(adr.get("resolved_at") or d.get("at"))
        if at is None:
            continue
        source = str(adr.get("source") or "")
        if source == "accept_anyway":
            how, text = "accept anyway", "accept anyway"
        elif source == "blocked_review_decide":
            how = "your note"
            text = str(adr.get("selected_rationale") or adr.get("selected_label") or "").strip()
        else:
            how, text = "your answer", str(adr.get("selected_label") or "").strip()
        found.append((at, {"at": clock.utc_iso(at), "how": how, "text": text}))
    for q in getattr(task, "owner_questions", None) or []:
        ans = q.get("answer") or {}
        if q.get("status") != ANSWERED or ans.get("who") != authority.OWNER:
            continue
        step = q.get("step_id") if q.get("step_id") is not None else _step_of_part(
            task, q.get("part_id"))
        at = _instant(ans.get("at"))
        if not _same_step(step, step_id) or at is None:
            continue
        found.append((at, {"at": clock.utc_iso(at), "how": "your answer",
                           "text": _answer_words(ans)}))
    return [a for _, a in sorted(found, key=lambda x: x[0])]


def answer_closing(task, part_id, asked_at) -> Optional[dict]:
    """THE rule for an AI's question in the event log: the owner answer that
    closed the question part ``part_id`` asked at ``asked_at`` — the first
    owner answer on that part's step at or after it — or None while it is
    open. A question asked after the owner's last answer stays open. A
    question with no readable time is closed by any owner answer on its step:
    read as open it could never close."""
    step = _step_of_part(task, part_id)
    if step is None:
        return None
    asked = _instant(asked_at)
    for a in owner_answers(task, step):
        if asked is None or _instant(a["at"]) >= asked:
            return a
    return None


def agent_questions(task, events, part_ids=None) -> list[dict]:
    """The ``open_question`` events of ``events`` (of ``part_ids`` when given),
    each ``{event_id, part_id, step_id, question, blocking, asked_at, answer}``
    — ``answer`` is :func:`answer_closing`'s, None while the question is open."""
    want = None if part_ids is None else {str(p) for p in part_ids}
    out = []
    for e in events or []:
        if str(e.get("event_type") or e.get("type") or "").lower() != "open_question":
            continue
        sid = str(e.get("subtask_id") or "")
        if want is not None and sid not in want:
            continue
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        out.append({
            "event_id": str(e.get("id") or ""), "part_id": sid,
            "step_id": _step_of_part(task, sid),
            "question": str(body.get("question") or "").strip(),
            "blocking": bool(body.get("blocking")),
            "asked_at": str(e.get("created_at") or ""),
            "answer": answer_closing(task, sid, e.get("created_at")),
        })
    return out


def open_agent_questions(task, events, part_ids=None) -> list[dict]:
    """The AI's questions of ``events`` the owner has not answered yet."""
    return [q for q in agent_questions(task, events, part_ids) if q["answer"] is None]


def question_state_words(q: dict) -> str:
    """How an agent-facing prompt (critic, decision trace) marks one AI
    question: answered (how, when, what) or open."""
    a = q.get("answer")
    if not a:
        return "[OPEN — not answered by the owner yet]"
    text = f": {a['text']}" if a.get("text") else ""
    return f"[ANSWERED by the owner — {a['how']} at {a['at']}{text}]"
