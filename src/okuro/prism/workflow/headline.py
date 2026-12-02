# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 8 (headline) — P3.1. Every slide leads with
#   an ASSERTION, not a topic label. One short claim per level, compressed from
#   that level's own already-verified blocks and judged by the same entailment
#   machine, so a headline can never carry a fact the slide does not.
# index: GATE | MAX_CHARS | headline_all | headline_topic | level_source
# AGENT_HEADER_END -->
"""Node 8 — headline: the slide's own claim, in the title band.

Measured on the live strict deck of 2026-09-23 (run ``b95c9469d39a``): 0 of 17
slides led with an assertion. A slide opened straight into a verdict box, and
the only sentence above it was the topic's QUESTION in the breadcrumb — "Should
you buy the RS2211RP+ or go new?". The gold reference decks open every slide
with the ANSWER instead ("Northwind has a public API. Agents can't use it.").

**Why this is its own node and not the author's prompt, nor the composer's
code.** Three candidates, one of them measured out:

* *The composer could split the level's lead block.* Measured on the same run:
  the FIRST SENTENCE of each level's lead block runs 49-283 characters, median
  171, and only 2 of 17 fit under 90. A title band takes a compressed claim, not
  a sentence that happens to come first, and truncating "RS2211RP+ (CHF 210,
  Saxon VS) is the pick if it clears inspection — 10 bays give more headroom…"
  destroys the claim (memory 744bf86f, the same defect on the legacy path).
  Compression needs a writer.
* *The author's prompt could ask for one.* It cannot be PROVEN on an existing
  run: ``StageCache`` keys the author node on its inputs, not on its prompt
  (memory 0660e14a), so a widened prompt reaches only a deck that re-authors
  from scratch — and it would re-author the whole ladder to add one sentence.
* *A node of its own* writes the headline from the FINAL text (after verify and
  the re-author loop, which both rewrite blocks), caches on its own inputs so
  every earlier stage stays a hit, and costs one call per topic.

**The truth rule.** A headline is a sentence the reader reads, so it passes the
same gate as every other one (P1.3). It is judged against the level's OWN
blocks, not against the whole artifact: the blocks are already entailed by the
source, so entailment through them is entailment through the source, and a
headline that says something the SLIDE does not is exactly the failure to
catch — a true claim about the document that the slide in front of the reader
does not support is still a headline that lies about its slide.

A headline that fails after one bounded repair is DROPPED, not softened. The
level then renders under the topic title as before, and the deck's
``headline`` record says which levels lost one and why.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.prism.authoring.audience import Statement, check_statements
from okuro.prism.compiler import llm
from okuro.prism.workflow.entail import _block_text
from okuro.prism.workflow.types import AuthoredTopic, RecipientBrief

logger = logging.getLogger(__name__)

#: Part of the headline node's cache key: a changed rule rewrites cached decks.
GATE = "headline-v4"

#: The title band's budget. The kit manifest calls statement-title "<=22ch" and
#: the numeric gate flags a title over 34 — both were written for a band with
#: `max-width: 22ch`, which the composed path overrides to `none`
#: (kit/gallery/composed.css). The gold reference deck's own headlines measure
#: 40-48 characters, so the budget is the one the bar was set by, rounded to a
#: round number — not the CSS's.
MAX_CHARS = 64

#: The subhead under it — the gold anatomy is headline + one supporting line.
MAX_SUB_CHARS = 110

LEVELS = ("L1", "L2", "L3")

_SYSTEM = f"""You write the HEADLINE that opens a slide.

You are given one topic and, for each of its depth levels, the blocks that are
already on that slide. Write the slide's own claim as a headline.

RULES, all of them binding:
1. AN ASSERTION, NEVER A LABEL. "Buy it used, if it inspects clean" — not
   "The buying decision", not "Should you buy used?". A question is never a
   headline. A noun phrase is never a headline.
2. ONLY WHAT THE SLIDE SAYS. The headline must follow from the blocks you were
   given for THAT level. Never a fact from another level, never a number the
   blocks do not carry, never an implication the reader has to take on trust.
   If a level's blocks do not add up to one claim, return an empty headline for
   it — that is a correct answer, not a failure.
3. DIFFERENT PER LEVEL. The levels say different things; their headlines must
   too. Repeating one headline across levels tells the reader the slide did not
   change.
4. SHORT — COUNT THE CHARACTERS. The headline is at most {MAX_CHARS}, and that
   is a hard limit: one over and it is thrown away whole, because a truncated
   claim is a different claim. Most first drafts run 75-95 and have to be cut.
   Cut the model number, the qualifier, the second clause — put what you cut in
   the subhead. "RS2211RP+ (CHF 210) is the pick if it clears a manual
   inspection of bays and PSU" (81) becomes "Buy it used, if it inspects
   clean" (32). The optional subhead is ONE supporting line, at most
   {MAX_SUB_CHARS} characters, and it must also follow from the same blocks.
   No subhead is better than a padded one.
5. NO PIPELINE WORDS. No level codes (L1, L2), no ids, no component names, no
   "this slide" / "below" / "as shown".
6. DO NOT COPY A BLOCK'S OPENING CLAUSE. The blocks are on the slide already;
   a headline that repeats one word for word makes the reader read it twice.
   Say the same point in your own, shorter words.

Return ONLY JSON."""

#: Deliberately permissive. The prompt asks for ``{"levels": [...]}``, and the
#: model answers with that, with a BARE ARRAY, or with ``{"L1": {...}}`` —
#: measured on run b95c9469d39a, where a strict schema rejected three good
#: headlines three times and cost topic t2 its whole set. Shape belongs in
#: :func:`_rows`, which can normalise; a schema can only refuse.
_SCHEMA: dict[str, Any] = {"type": ["object", "array"]}


def _rows(data: Any) -> list[dict[str, Any]]:
    """Whatever the model returned -> ``[{level, headline, subhead}]``."""
    if isinstance(data, dict):
        inner = data.get("levels")
        if isinstance(inner, (list, dict)):
            return _rows(inner)
        # A level-keyed object: {"L1": {"headline": …}, …}
        return [{"level": k, **v} for k, v in data.items() if isinstance(v, dict)]
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    return []


def level_source(level: Any) -> str:
    """What a headline for ``level`` must be entailed by: that level's blocks.

    The same rendering ``entail`` judges a block by, so the headline is measured
    against exactly the text the reader has in front of them.
    """
    return "\n\n".join(t for t in (_block_text(b) for b in (getattr(level, "blocks", None) or []))
                       if t).strip()


def _norm(text: str) -> str:
    return " ".join((text or "").split()).strip().strip('"')


def within_budget(
    written: dict[str, dict[str, str]],
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """``(kept, rejected)``. What the title band cannot carry is dropped WHOLE.

    Half a claim is a different claim — the defect memory 744bf86f records on
    the legacy path, where a 240-character "title" reached a 56px display band.
    An over-long headline loses its level; an over-long subhead loses only
    itself, because the headline still stands without one.

    ``rejected`` maps level -> why, and it is the half that was missing: a
    silent drop here looks exactly like a model that chose not to write one,
    and the two need different fixes.

    Applied here rather than while parsing the model's answer, so the budget
    holds for every source of a headline, not only the one call site.
    """
    out: dict[str, dict[str, str]] = {}
    bad: dict[str, str] = {}
    for lv, v in written.items():
        head = _norm(v.get("headline", ""))
        if not head:
            bad[lv] = "the model wrote no headline for this level"
            continue
        if len(head) > MAX_CHARS:
            bad[lv] = f"headline is {len(head)} characters, the band takes {MAX_CHARS}"
            continue
        sub = _norm(v.get("subhead", ""))
        out[lv] = {"headline": head,
                   "subhead": sub if len(sub) <= MAX_SUB_CHARS else ""}
    return out, bad


def _ask(topic: AuthoredTopic, brief: Optional[RecipientBrief], note: str,
         provider: Optional[str], invoke_fn) -> dict[str, dict[str, str]]:
    """One call: a headline (and optional subhead) per level of one topic."""
    slides = [{"level": lv, "blocks": [{"job": b.job, "text": b.text,
                                        "emphasis": b.emphasis}
                                       for b in topic.levels[lv].blocks]}
              for lv in LEVELS if lv in topic.levels]
    if not slides:
        return {}
    reader = brief.project_for_prompt() if brief is not None else {}
    data = llm.call_json(
        system_prompt=_SYSTEM,
        user_prompt=(f"TOPIC: {topic.title!r}\n\n"
                     f"READER: {llm.dumps(reader)}\n\n"
                     f"THE SLIDES:\n{llm.dumps(slides)}\n\n"
                     + note +
                     "Write one headline per level. Return ONLY the JSON."),
        schema=_SCHEMA, stage="wf.headline", provider=provider,
        capability="standard", timeout=300, thinking_tokens=4000, invoke_fn=invoke_fn,
    )
    return {lv: {"headline": str(row.get("headline") or ""),
                 "subhead": str(row.get("subhead") or "")}
            for row in _rows(data)
            for lv in [str(row.get("level") or "").strip().upper()]
            if lv in topic.levels}


def headline_topic(
    topic: AuthoredTopic,
    brief: Optional[RecipientBrief] = None,
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
    check_fn=None,
) -> AuthoredTopic:
    """Write and verify one topic's headlines, in place on its levels.

    ``check_fn(statements)`` is the entailment judge (default
    ``authoring.audience.check_statements``), injected in tests.
    """
    judge = check_fn or check_statements
    want = [lv for lv in LEVELS if lv in topic.levels]
    sources = {lv: level_source(topic.levels[lv]) for lv in want}
    record: dict[str, Any] = {"gate": GATE, "written": {}, "dropped": {}, "repaired": []}

    #: Every level's best surviving answer. A repair round is asked to rewrite
    #: ONLY the offending levels, so it comes back partial — replacing this map
    #: with the round's answer silently lost the levels that had already
    #: passed. Measured on run b95c9469d39a: 5 of 17 levels went missing with
    #: no entry in `dropped`, which read as "the model declined" and was not.
    kept: dict[str, dict[str, str]] = {}
    #: level -> why it has no headline. Merged, never overwritten wholesale.
    why: dict[str, str] = {}

    answer, rejected = within_budget(_ask(topic, brief, "", provider, invoke_fn))
    kept.update(answer)
    why.update(rejected)
    for lv in want:
        if lv not in answer and lv not in rejected:
            why[lv] = "the model returned no headline for this level"

    for round_no in (1, 2):
        # JUDGE what survived the budget. A level with nothing to judge is not
        # settled — it is still owed a headline, and the retry list below is
        # built from that, NOT from this round's verdicts. Building it from the
        # verdicts meant a topic whose every headline was over-budget had
        # nothing to judge, so the loop broke before the repair round that
        # exists for exactly that case: measured on run b95c9469d39a, 8 of 8
        # drops were length, and 0 of them were ever re-asked.
        pending = {lv: v for lv, v in kept.items() if lv not in record["written"]}
        if pending:
            stmts = [Statement(f"{topic.topic_id}/{lv}/headline",
                               " ".join(x for x in (v["headline"], v["subhead"]) if x),
                               sources.get(lv, ""), ())
                     for lv, v in sorted(pending.items())]
            report = judge(stmts)
            bad = {c.path.rsplit("/", 2)[1]: c for c in report.checks
                   if not c.passed or c.unverified}
            for lv in pending:
                if lv not in bad:
                    record["written"][lv] = kept[lv]["headline"]
                    why.pop(lv, None)
            for lv, check in bad.items():
                why[lv] = "; ".join(a.get("fact", "") for a in (check.added or [])) \
                    or check.note or "not entailed by this slide"
                kept.pop(lv, None)
        # ONE bounded repair, naming BOTH kinds of offence — a claim the slide
        # does not support, and a claim too long for the band. Both are "write
        # it again, smaller".
        retry = [lv for lv in want if lv not in record["written"]]
        if not retry or round_no == 2:
            break
        record["repaired"] = retry
        offences = "; ".join(f"{lv}: {why.get(lv, 'no headline yet')}" for lv in retry)
        answer, rejected = within_budget(_ask(
            topic, brief,
            f"YOUR PREVIOUS HEADLINES DID NOT LAND:\n{offences}\n"
            f"Rewrite ONLY those levels' headlines. Every word must follow from "
            f"that level's own blocks, and the headline MUST fit "
            f"{MAX_CHARS} characters — count them. Cut the qualifier, cut the "
            f"model number, cut the second clause; move what you cut into the "
            f"subhead or drop it. Prefer a weaker, shorter claim over a bolder "
            f"one.\n\n",
            provider, invoke_fn))
        kept.update(answer)
        why.update(rejected)

    for lv in record["written"]:
        topic.levels[lv].headline = kept[lv]["headline"]
        topic.levels[lv].subhead = kept[lv]["subhead"]
    record["dropped"] = {lv: r for lv, r in sorted(why.items())
                         if lv not in record["written"]}
    topic.headline = record
    return topic


def headline_all(
    authored: list[AuthoredTopic],
    brief: Optional[RecipientBrief] = None,
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
    check_fn=None,
) -> list[AuthoredTopic]:
    """Headlines for every topic. One topic's failure never sinks the deck —
    it ships without a headline, exactly as a deck built before this node does."""
    out: list[AuthoredTopic] = []
    for t in authored:
        try:
            out.append(headline_topic(t, brief, provider=provider,
                                      invoke_fn=invoke_fn, check_fn=check_fn))
        except Exception as exc:  # noqa: BLE001 — a missing headline is not a lost topic
            logger.warning("headline: topic %r kept its topic title — %s", t.topic_id, exc)
            t.headline = {"gate": GATE, "written": {}, "dropped": {}, "error": str(exc)}
            out.append(t)
    return out


__all__ = ["GATE", "MAX_CHARS", "MAX_SUB_CHARS", "headline_all", "headline_topic",
           "level_source", "within_budget"]
