# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 4 (gather) — for each topic in the TopicMap,
#   pull the artifact material that topic needs. Runs PER TOPIC over the VERBATIM
#   TEXT of the sections the topic references (full body when it references none
#   or one cannot be located), so a fact may be gathered for several topics.
#   Evidence spans are resolved to literal source slices. A markdown table in
#   that material becomes ONE fact, parsed in code, every cell verbatim (P1.8).
#   Emits TopicGathering.
# index: gather_topic | gather_all | _GATHER_SYSTEM | _read_plan | _material_for_topic | _table_facts |
#   table_keys
# AGENT_HEADER_END -->
"""Node 4 — gather: TopicMap x artifact -> per-topic material.

Step 4 of the design loop, and the inverse of mining. Mining ran ONCE over the
whole document and produced claims that then had to be dealt out into topics.
Gathering runs ONCE PER TOPIC and asks a different question: *this topic needs
to answer this reader's question — what in the document serves it?*

Two consequences of that inversion:

* **Sharing is free.** A fact that serves three topics is gathered three times,
  once per topic, and each copy records ``for_topics``. There is no ownership to
  arbitrate because nothing is being partitioned.
* **A topic with no resolved sections is still gatherable.** ``topicmap`` keeps
  such topics on purpose (see its ``unresolved_refs``); here they fall back to
  the FULL body rather than being skipped, which is what makes keeping them
  meaningful rather than decorative.

**The model reads the source, not the understand-stage gists.** Until P1.1 a
topic whose section refs resolved was handed ``heading + gist + covers`` — a
paraphrase — so its "verbatim" evidence spans were rewrites (4.9 % traced to the
source on the 2026-09-21 rack-NAS run) and a 6x12 ranked table never reached a
slide. Sections are now located in the body (``workflow.source``) and their text
is what the model reads. Material over the per-call budget is read in several
calls, never truncated.

Facts carry an ``evidence`` span that is a LITERAL slice of the source, resolved
in code from the model's quote; a quote that is not in the source leaves the slot
empty. Grounding is measured and reported, never used to silently drop material.

**A table is one fact, read in code (P1.8).** The model returns facts as
``(label, detail, meta)`` triples, so a table passed through it came back as
one-row facts cut to three cells: the 6x12 ranked table never reached a slide as
a table. Every markdown table in the material a topic reads is now parsed by
``workflow.source`` and appended as ONE fact — its headers in ``columns``, every
row at full width, every cell the source's own text.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.prism.compiler import llm
from okuro.prism.compiler.ir import SHAPES
from okuro.prism.compiler.mine import fetch_artifact_body
from okuro.prism.text_chunk import chunk_body
from okuro.prism.workflow.source import SourceTable, SourceText
from okuro.prism.workflow.types import (
    GatheredFact,
    RecipientBrief,
    TopicGathering,
    Understanding,
    WorkflowTopic,
)

logger = logging.getLogger(__name__)

#: Below this share of facts tracing VERBATIM to the source, a topic's evidence
#: spans are paraphrases. Kept at the value the original log line used so the
#: threshold is unchanged — what changed is that the signal now survives the
#: cache and reaches the deck instead of dying in a logger.
GROUNDING_FLOOR = 0.6

_MAX_CHARS = 120_000

# No `maxItems`: how much material a topic needs is the topic's business.
_GATHER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["facts"],
    "properties": {
        "facts": {
            "type": "array", "minItems": 1,
            "items": {
                "type": "object",
                "required": ["text", "shape"],
                "properties": {
                    "text": {"type": "string", "minLength": 1},
                    "shape": {"type": "string", "enum": list(SHAPES)},
                    "items_content": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                    "evidence": {"type": "string"},
                    "salience": {"type": "number"},
                    "source_refs": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "coverage_note": {"type": "string"},
    },
}

_GATHER_SYSTEM = f"""You are the GATHER node of the prism deck workflow. You are \
given ONE topic — a question a specific reader has — and the stretch of source \
document that topic draws on. Pull out everything in that material which SERVES \
this topic.

You are not summarizing the document and not cataloguing it. You are answering: \
what does this source give me that helps answer this reader's question?

For each piece of material, emit:
- text: one self-contained sentence stating it. Specific, not a label. "Costs fell \
92% after the migration" — never "information about costs".
- shape: the data shape, exactly one of: {", ".join(SHAPES)}.
- items_content: the REAL per-item content as [label, detail, meta] triples — the \
actual numbers, names, and steps from the source. A 4-option comparison gives 4 \
triples. A single metric gives 1. Leave empty ONLY when the material genuinely has \
no item structure (a bare assertion). Never invent a value to fill a slot; if the \
source does not give a detail, use an empty string in that position.
- evidence: a VERBATIM span copied from the SOURCE TEXT that supports it (>= 12 \
chars) — the exact words, in order, as they appear there. Code checks it against the \
document and discards any span that is not in it, so never paraphrase, summarize or \
stitch pieces together; for a table row, copy a run of that row's cells.
- salience: 0..1 — how much this matters TO THIS TOPIC (not to the document).
- source_refs: which of the given section ids it came from.

Take everything that serves the topic, at whatever volume the material warrants. \
Material that serves this topic AND others is still taken here — you are not \
dividing the document up, you are serving one topic.
Markdown TABLES in the source text are captured whole by code — every row and \
every column, verbatim — as one table fact. Do not transcribe a table's rows into \
items_content; emit a fact about a table only for a specific point it makes that \
serves this topic.
Return ONLY {{"facts": [...], "coverage_note": "..."}}."""


def _batches(pieces: list[str]) -> list[str]:
    """Pack source pieces into per-call batches of at most ``_MAX_CHARS``.

    A piece over the budget is split on paragraph/line boundaries rather than
    cut: material over the budget is read in more calls, never truncated.
    """
    out: list[str] = []
    cur = ""
    for piece in pieces:
        for part in chunk_body(piece, _MAX_CHARS):
            if cur and len(cur) + 2 + len(part) > _MAX_CHARS:
                out.append(cur)
                cur = ""
            cur = f"{cur}\n\n{part}" if cur else part
    if cur:
        out.append(cur)
    return out or [""]


def _read_plan(
    topic: WorkflowTopic, understanding: Understanding, src: SourceText,
    *, quiet: bool = False,
) -> tuple[list[str], list[str], str, list[tuple[int, int]]]:
    """What this topic reads: ``(pieces, refs, source_view, spans)``.

    ``pieces`` is the VERBATIM source text, ``spans`` the body ranges it came
    from — so the tables inside them can be taken whole. A topic's sections are
    located in the body and their text — not their gists — is what the model
    reads.

    The WHOLE body is read instead when the topic references no section
    (topicmap keeps such topics deliberately, so gather has to actually try) or
    when a referenced section cannot be located: its text is somewhere in the
    body, and reading all of it is the only way to be sure the model sees it.
    ``source_view`` records which of the three happened. ``quiet`` skips the
    log lines, for a caller that only PLANS (``table_keys``) and gathers nothing.
    """
    by_id = {s.id: s for s in understanding.sections}
    refs = [r for r in topic.section_refs if r in by_id]
    whole = [(0, len(src.body))]
    if not refs:
        if not quiet:
            logger.info("gather: topic %r has no resolved section refs — gathering "
                        "from the full body", topic.id)
        return [src.body], [], "full body (topic references no section)", whole
    spans = src.section_spans(understanding.sections)
    lost = [r for r in refs if r not in spans]
    if lost:
        if not quiet:
            logger.warning("gather: topic %r — section(s) %s not located in the source; "
                           "gathering from the full body", topic.id, lost)
        return ([src.body], refs,
                f"full body (sections {', '.join(lost)} not located in the source)", whole)
    # Document order, so the model reads the source as it was written.
    ordered = sorted(refs, key=lambda r: spans[r][0])
    pieces = [f"=== section {r}: {by_id[r].heading} ===\n"
              f"{src.body[spans[r][0]:spans[r][1]].strip()}" for r in ordered]
    chars = sum(spans[r][1] - spans[r][0] for r in ordered)
    return (pieces, refs, f"sections {', '.join(ordered)} ({chars} chars verbatim)",
            [spans[r] for r in ordered])


def _material_for_topic(topic: WorkflowTopic, understanding: Understanding,
                        src: SourceText) -> tuple[list[str], list[str], str]:
    """The VERBATIM source text this topic draws on, as per-call batches:
    ``(batches, refs, source_view)`` — see ``_read_plan``."""
    pieces, refs, view, _spans = _read_plan(topic, understanding, src)
    return _batches(pieces), refs, view


def _table_facts(tables: list[SourceTable], topic: WorkflowTopic,
                 understanding: Understanding, src: SourceText,
                 first_index: int) -> list[GatheredFact]:
    """One fact per source table: headers + every row, every cell verbatim.

    The fact's sentence is built from the table's own structure (its section and
    column names), so nothing in it is a model's wording. ``evidence`` is the
    literal header row — the quote that identifies this table in the source.
    """
    spans = src.section_spans(understanding.sections)
    by_id = {s.id: s for s in understanding.sections}
    out: list[GatheredFact] = []
    for n, t in enumerate(tables):
        sid = next((sid for sid, (a, b) in spans.items() if a <= t.start < b), "")
        where = by_id[sid].heading if sid in by_id else "the source"
        out.append(GatheredFact(
            id=f"{topic.id}.f{first_index + n}",
            text=(f"{where}: a table of {len(t.rows)} rows and {len(t.columns)} columns "
                  f"({', '.join(c for c in t.columns if c)})."),
            shape="comparison",
            columns=list(t.columns),
            items_content=[list(r) for r in t.rows],
            source_refs=[sid] if sid else [],
            evidence=t.header_line,
            # The source's own structured data: which rows and columns a level
            # shows is the author's call, not gather's, so it is offered high.
            salience=0.8,
            for_topics=[topic.id],
        ))
    return out


def table_keys(topic: WorkflowTopic, understanding: Understanding,
               src: SourceText) -> set[tuple[str, tuple[str, ...]]]:
    """The source tables gathering ``topic`` takes whole, keyed the way
    ``tables.place_tables`` keys a table fact: ``(header line, columns)``.

    Code only, before and without a model call: the read plan ``gather_topic``
    reads and the evidence and columns ``_table_facts`` writes. A topic's
    gathering may end up holding fewer of them (a failed gather holds none),
    never more — which is what lets a caller scope work on it up front.
    """
    if not src.tables:
        return set()
    *_, read = _read_plan(topic, understanding, src, quiet=True)
    return {(t.header_line, tuple(t.columns)) for t in src.tables_within(read)}


def gather_topic(
    topic: WorkflowTopic,
    understanding: Understanding,
    brief: RecipientBrief,
    body: str,
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
) -> TopicGathering:
    """Pull the artifact material that serves ONE topic."""
    src = SourceText(body)
    pieces, refs, source_view, read = _read_plan(topic, understanding, src)
    batches = _batches(pieces)
    label = (f"sections {', '.join(refs)}" if source_view.startswith("sections")
             else "full document")
    raw_facts: list[dict[str, Any]] = []
    notes: list[str] = []
    for n, view in enumerate(batches, 1):
        part = f", part {n} of {len(batches)}" if len(batches) > 1 else ""
        user = (
            f"TOPIC: {topic.title!r}\n"
            f"THE READER'S QUESTION: {topic.question_it_answers}\n"
            f"WHY IT MATTERS TO THEM: {topic.why_this_recipient}\n"
            f"READER: {llm.dumps(brief.project_for_prompt())}\n\n"
            f"SOURCE TEXT ({label}{part}) — the document's own words:\n"
            f"{view}\n\n"
            "Pull everything here that serves this topic. Return ONLY the JSON."
        )
        data = llm.call_json(
            system_prompt=_GATHER_SYSTEM, user_prompt=user, schema=_GATHER_SCHEMA,
            stage="wf.gather", provider=provider, capability="standard",
            timeout=600, thinking_tokens=4000, invoke_fn=invoke_fn,
        )
        raw_facts.extend(data.get("facts") or [])
        if (data.get("coverage_note") or "").strip():
            notes.append(data["coverage_note"].strip())

    facts: list[GatheredFact] = []
    for i, f in enumerate(raw_facts, 1):
        raw_ev = (f.get("evidence") or "").strip()
        # The slot the deck labels "verbatim quote" holds a literal slice of the
        # source or nothing — resolved here, not trusted from the model.
        ev = src.quote(raw_ev)
        items = [[str(x) for x in (row or [])][:3] for row in (f.get("items_content") or [])]
        items = [row + [""] * (3 - len(row)) for row in items if any(str(c).strip() for c in row)]
        # The shape default is no longer SILENT. `narrative`'s fit-set is 8/10
        # pure text, so a defaulted shape is a block that will render as prose
        # whatever the agent reasons — and until now nothing recorded that it
        # had happened. It stays a substitution (a hard raise arrives in P3,
        # where a claim can be typed correctly instead of merely refused).
        raw_shape = str(f.get("shape") or "").strip()
        defaulted = raw_shape not in SHAPES
        facts.append(GatheredFact(
            id=f"{topic.id}.f{i}",
            text=(f.get("text") or "").strip(),
            shape="narrative" if defaulted else raw_shape,
            shape_defaulted=defaulted,
            shape_raw=raw_shape if defaulted else "",
            items_content=items,
            source_refs=[str(r).strip() for r in (f.get("source_refs") or refs) if str(r).strip()],
            evidence=ev,
            evidence_raw=raw_ev if raw_ev != ev else "",
            salience=float(f.get("salience", 0.5) or 0.5),
            for_topics=[topic.id],
        ))
    # Tables are taken whole, in code — never through the model's triples. Their
    # evidence is the literal header line, so their provenance is proven by
    # construction; they go through the same partition so the rule has one gate.
    facts.extend(_table_facts(src.tables_within(read), topic, understanding, src,
                              first_index=len(facts) + 1))

    # THE RULE: a fact that cannot be traced to a verbatim span of the source does
    # not travel. Enforced HERE because gather is the last stage holding the source
    # body — assemble's l4-coverage gate catches the same fact two nodes later,
    # where the span cannot be resolved and no prism_deck_* tool can re-run this
    # stage, so its "re-author these levels" advice cannot supply what is missing.
    grounded = [f for f in facts if f.evidence.strip()]
    dropped = [{"id": f.id, "text": f.text, "quote": f.evidence_raw,
                "source_refs": list(f.source_refs)}
               for f in facts if not f.evidence.strip()]
    # Rate over what the MODEL produced, not over what survives: measured on the
    # kept facts it would read 100 % by construction and stop meaning anything.
    rate = (len(grounded) / len(facts)) if facts else 1.0
    if dropped:
        logger.warning("gather: topic %r — %d of %d fact(s) resolved to no verbatim "
                       "span and were dropped: %s", topic.id, len(dropped), len(facts),
                       [d["id"] for d in dropped])
    defaulted = [f.id for f in grounded if f.shape_defaulted]
    if defaulted:
        logger.warning("gather: topic %r — %d fact(s) had no usable shape, "
                       "substituted 'narrative': %s", topic.id, len(defaulted), defaulted)
    return TopicGathering(topic_id=topic.id, facts=grounded, grounding_rate=rate,
                          coverage_note=" / ".join(notes), source_view=source_view,
                          dropped=dropped)


def gather_all(
    topics: list[WorkflowTopic],
    understanding: Understanding,
    brief: RecipientBrief,
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
    body: Optional[str] = None,
) -> dict[str, TopicGathering]:
    """Gather material for every topic. Fail-soft per topic, never silently empty.

    A topic whose gather fails keeps an EMPTY gathering rather than disappearing —
    the authoring node then reports a topic it could not source, which is a visible
    deficit instead of a deck that is quietly short a topic.
    """
    from okuro.prism.config import PrismStrictError

    if body is None:
        _, body = fetch_artifact_body(understanding.source_artifact_id)
    out: dict[str, TopicGathering] = {}
    for t in topics:
        try:
            out[t.id] = gather_topic(t, understanding, brief, body,
                                     provider=provider, invoke_fn=invoke_fn)
        except PrismStrictError:
            raise                        # a refusal is not a topic that failed
        except Exception as exc:  # noqa: BLE001 — one topic must not sink the deck
            logger.warning("gather: topic %r failed, emitting empty gathering: %s",
                           t.id, exc)
            out[t.id] = TopicGathering(topic_id=t.id, facts=[],
                                       coverage_note=f"gather failed: {exc}")
    _refuse_ungrounded(out)
    shared = sum(1 for t in topics for f in out[t.id].facts if len(f.source_refs) > 1)
    logger.info("gather: %d topics, %d facts total (%d span >1 section)",
                len(topics), sum(len(g.facts) for g in out.values()), shared)
    return out


def _refuse_ungrounded(gatherings: dict[str, TopicGathering]) -> None:
    """Refuse under ``prism.strict`` when a topic's grounding has broken down.

    Dropping is unconditional — no flag lets an ungrounded fact travel. What the
    flag decides is whether the LOSS is tolerable. :data:`GROUNDING_FLOOR` has
    existed since P1.1 as the line below which a topic's spans are paraphrases,
    and has only ever reached a ``logger.warning`` from inside a cached stage.
    It is the threshold here, so the rule gains teeth without inventing a second
    number: an isolated model slip ships as a counted warning, a topic that is
    mostly paraphrase refuses AT GATHER, where the source is still in hand.

    ONE refusal naming every dropped fact and the section it was read from —
    the same shape as ``drift.refuse_drift``, not one refusal per topic.
    """
    from okuro.prism.config import warn_or_fail

    lost = [(tid, d) for tid, g in gatherings.items() for d in g.dropped]
    if not lost:
        return
    broken = sorted(tid for tid, g in gatherings.items()
                    if g.dropped and g.grounding_rate < GROUNDING_FLOOR)
    facts = [{"topic_id": tid, "fact_id": d["id"], "quote": d["quote"],
              "sections": d["source_refs"]} for tid, d in lost]
    detail = "\n".join(
        f"  {tid}/{d['id']} [{', '.join(d['source_refs']) or 'whole body'}] "
        f"quoted {d['quote'][:80]!r}" for tid, d in lost)
    if not broken:
        # No refusal, but not silence either: the drop rides the IR on
        # ``TopicGathering.dropped`` and assemble reports it on the deck, because
        # a log line from a cached stage is gone by the time a deck exists.
        logger.warning(
            "gather: %d fact(s) dropped for having no verbatim span, every topic "
            "still above the grounding floor:\n%s", len(lost), detail)
        return
    warn_or_fail(
        "gather_ungrounded",
        f"{len(lost)} fact(s) could not be traced to a verbatim span of the source "
        f"and were dropped; grounding has broken down in {len(broken)} topic(s) "
        f"({', '.join(broken)}) — under {GROUNDING_FLOOR:.0%} of their facts trace "
        f"to the source. Re-gather those topics against the sections named below, "
        f"or narrow the topic so the source actually answers it:\n" + detail,
        topics=broken, facts=facts,
    )
