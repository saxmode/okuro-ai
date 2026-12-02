# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 5 (author) — write each topic's four depth
#   levels BY JOB, not by claim density. L1-L3 in one call (they must cohere: L2
#   explains L1's elements), L4 prose in its own call so length is never squeezed.
#   Replaces authoring/ladder.py select_kept_levels, whose density rule collapsed
#   levels. Emits AuthoredTopic; picks NO components (that is Phase D).
#   reauthor_levels rewrites only the levels the ladder gate names (P2.5).
# index: author_topic | author_all | author_each | reauthor_levels | LEVEL_JOBS | _repair_level | _one_focal
# AGENT_HEADER_END -->
"""Node 5 — author: gathered material -> four levels, each doing its own job.

The old ladder decided depth by INFORMATION LOAD: L2 was admitted only if it
carried strictly more than L1 and composed differently, else the topic emitted a
shorter ladder (``ladder.py`` ``select_kept_levels``). A thin topic therefore lost
its deep levels — the deck went quiet exactly where a reader was digging in.

Here the levels are DEFINED BY THEIR JOB, and each deeper level is a superset of
the one above: it keeps every fact that level cites and adds source information.
L1 always exists; a deeper level exists only when it adds (ruling K3, 2026-09-22:
a thin topic shows fewer levels, never padded ones):

===  ============================================================================
L1   What this topic IS, plus its 3-5 key elements. Hero-short — lands in seconds.
L2   Explains those key elements. Still short.
L3   Adds every relevant factor. A readable slide; verbosity is held down.
L4   Full prose. A navigable book-entry, not a slide.
===  ============================================================================

From ANY level the reader can open the full original artifact as an overlay, so
no level has to be complete on its own — ``L4Doc.artifact_id`` carries that link.

**The 3-5 in L1's job is a JOB SPEC, not an output cap.** It says what L1 is for —
an overview a reader takes in at a glance — and it is stated in the prompt. It is
deliberately NOT a schema ``maxItems``: caps belong nowhere in this workflow, and
a topic that genuinely has six key elements must be able to say so.

Two solver constraints are repaired in code rather than trusted from the model,
because ``solver/schema.py:assert_valid`` rejects a plan that breaks them and the
failure would only surface in Phase D: exactly ONE focal block at L1/L2 (line 128),
and that focal must be tier-0 (line 148).

**A table block is filled in code (P1.8).** A fact with ``columns`` is a source
table. The author names the columns (and optionally the rows) a level shows; the
cells are then copied from the fact, never retyped, so every value on the slide
is the source's own text (``_table_block``). A table the levels cite but show as
a table nowhere is asked about once more, then shown whole at L3
(``_flattened_tables``): measured 2026-09-22, the author cited the ranked table
twice and retyped its data as triples and prose.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.prism.compiler import llm
from okuro.prism.compiler.ir import SHAPES
from okuro.prism.solver.schema import EMPHASIS
from okuro.prism.workflow.kit_budget import budget_prose, unrenderable
from okuro.prism.workflow.types import (
    READER_FORM_RULE,
    AuthoredBlock,
    AuthoredLevel,
    AuthoredTopic,
    GatheredFact,
    L4Doc,
    L4Section,
    RecipientBrief,
    TopicGathering,
    WorkflowTopic,
)

logger = logging.getLogger(__name__)

SLIDE_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")

LEVEL_JOBS: dict[str, str] = {
    "L1": "Say what this topic IS and name its key elements — the 3-5 things this "
          "topic is made of. Hero-short: a reader takes it in at a glance. Name the "
          "elements; do not explain them yet.",
    "L2": "Explain the key elements L1 named — what each one means and why it "
          "matters to this reader. Still short. Do not introduce new elements.",
    "L3": "Add every factor that is genuinely relevant: conditions, caveats, "
          "numbers, trade-offs, exceptions. A slide a reader STUDIES — so it must "
          "still be readable. Hold verbosity down; density is fine, waffle is not.",
}

# No `maxItems` anywhere: block counts follow the material and the level's job.
_LEVELS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["levels"],
    "properties": {
        "levels": {
            # K3: L1 is required (checked in code); L2/L3 only when they add.
            "type": "array", "minItems": 1,
            "items": {
                "type": "object",
                "required": ["level", "blocks"],
                "properties": {
                    "level": {"type": "string", "enum": list(SLIDE_LEVELS)},
                    "job": {"type": "string"},
                    "blocks": {
                        "type": "array", "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["text", "shape"],
                            "properties": {
                                "job": {"type": "string"},
                                "text": {"type": "string", "minLength": 1},
                                "shape": {"type": "string", "enum": list(SHAPES)},
                                "emphasis": {"type": "string", "enum": list(EMPHASIS)},
                                "tier": {"type": "integer"},
                                "items_content": {
                                    "type": "array",
                                    "items": {"type": "array", "items": {"type": "string"}},
                                },
                                "columns": {"type": "array", "items": {"type": "string"}},
                                "rows": {"type": "array", "items": {"type": "integer"}},
                                "fact_ids": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
            },
        },
    },
}

_L4_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["sections"],
    "properties": {
        "sections": {
            "type": "array", "minItems": 1,
            "items": {
                "type": "object",
                "required": ["heading", "body"],
                "properties": {
                    "heading": {"type": "string", "minLength": 1},
                    "body": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}

_LEVELS_RULES = f"""You are the AUTHOR node of the prism deck workflow. You write \
ONE topic across up to three slide levels. Each level has a JOB, and you write to the job \
— not to a word count and not to how much material happens to exist.

L1 — {LEVEL_JOBS['L1']}
L2 — {LEVEL_JOBS['L2']}
L3 — {LEVEL_JOBS['L3']}

The levels are one continuous zoom, not three summaries of different lengths. L2 \
must explain the SAME elements L1 named, in the same order. L3 must deepen what L2 \
explained. A reader moving L1 -> L2 -> L3 should feel resolution INCREASE, never a \
change of subject.

Each deeper level is a SUPERSET of the one above it. It keeps EVERY fact the level \
above cites — states it again, at higher resolution, and cites it again in fact_ids \
— and adds source information that level does not show: further facts from the \
gathered material, their numbers, names, conditions and caveats. A deeper level \
that drops a fact the level above shows, or swaps the subject, breaks the zoom.

L1 always exists — every topic opens on its hook. A deeper level exists only when \
it shows MORE of the source than the level above. When the material has nothing \
more for a depth, OMIT that level: a thin topic shows fewer levels, never a level \
that restates the one above in more words.

Each level is a list of BLOCKS. For each block:
- job: what this block does on this level, in a few words.
- text: the actual authored sentence(s). This is deck copy — write it properly.
- shape: the data shape, one of: {", ".join(SHAPES)}.
- items_content: the REAL per-item [label, detail, meta] triples. Carry the actual \
numbers and names through from the gathered facts. Never invent a value; use an \
empty string where the source gives none.
- emphasis: one of focal | primary | supporting | aside. EXACTLY ONE block on L1 \
and exactly one on L2 must be "focal" — the thing the eye lands on first. Give the \
focal block tier 0.
- tier: 0 for the most important block on the level, 1 otherwise.
- fact_ids: which gathered facts this block draws on.

TABLES. A fact that has "columns" is a TABLE from the source, every cell verbatim. \
To show it, write ONE block that cites it in fact_ids, give that block shape \
"comparison", and set "columns" to the column names this level needs, copied \
exactly from the fact, in the order the reader should read them — at L3 the key \
columns a reader studies; the full table is always in L4. Optionally set "rows" to \
the 1-based row numbers to show; omit "rows" to show every row. Do NOT retype the \
table's cells in items_content — code copies them from the fact, so every value \
stays the source's own. A table the reader needs belongs on a slide as a table, \
not scattered into sentences: a table fact you cite MUST appear as a table block \
at least at L3.
{READER_FORM_RULE}

WHAT EACH RUNG CAN ACTUALLY RENDER. The component kit is not uniform across \
depths, and a block the kit cannot carry is a block that ships as fallback text \
however well it is written. Per rung, the shapes available and the item counts \
they hold:

{budget_prose(SHAPES)}

Write inside that. If a topic's L1 idea is a comparison or a relationship, \
either express it at L2/L3 or reframe it for L1 — a verdict or a set of named \
elements usually carries the same point at a glance. If a set has more items \
than the rung holds, that is a signal the rung is being asked to do L2's job: \
name the grouping at L1 and enumerate deeper.

Every statement must be supported by the gathered facts. A fact's `source` is the \
document's own words behind it — take numbers, names and qualifiers from there. You \
are writing them up for this reader, not adding to them."""

_LEVELS_SYSTEM = _LEVELS_RULES + """
Return ONLY {"levels": [{"level","job","blocks"}]} — L1 always, L2 and L3 when \
they add source information."""

_L4_SYSTEM = """You are the AUTHOR node of the prism deck workflow, writing level \
L4 — the full-resolution reading level. This is NOT a slide. It is a navigable \
book-entry the reader opens when they want the whole thing.

Write the topic out in full prose, in titled sections a reader can navigate. Cover \
everything the gathered material holds for this topic — L4 is where nothing is \
held back. Write properly: paragraphs, not bullet fragments. A fact's `source` is \
the document's own words: numbers, ranges and qualifiers come from there, and \
nothing is stated that the material does not support.

Do not pad and do not repeat the shallower levels verbatim; this is the same topic \
at full resolution, written to be READ. Length follows the material.
Return ONLY {"sections": [{"heading", "body"}]}."""

# P2.5: the levels the ladder gate names, rewritten. Same block schema; a level
# may come back as {"level", "omit": true} where the breach allows omitting it.
_REAUTHOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["levels"],
    "properties": {
        "levels": {
            "type": "array", "minItems": 1,
            "items": {
                "type": "object",
                "required": ["level"],
                "properties": {
                    "level": {"type": "string", "enum": list(SLIDE_LEVELS)},
                    "omit": {"type": "boolean"},
                    "job": {"type": "string"},
                    "blocks": _LEVELS_SCHEMA["properties"]["levels"]["items"]
                                            ["properties"]["blocks"],
                },
            },
        },
    },
}

_REAUTHOR_SYSTEM = _LEVELS_RULES + """

REPAIRING THE LADDER. You wrote this topic's levels before. A code gate compared \
them level by level against the gathered material and found the breaks listed \
under LADDER BREACHES. Rewrite ONLY the levels named there. Every other level stays \
exactly as it is; it is shown to you so the zoom stays continuous.

For each level you rewrite:
- MUST KEEP lists the facts the levels above it cite. Every one of them appears on \
this level: stated at this level's resolution AND cited in the fact_ids of the \
block that states it. Nothing the level above shows is dropped on the way down.
- Add source information the level above does not show — further facts from the \
GATHERED MATERIAL, their numbers, names, conditions. Never a fact the material \
does not hold.
- Keep the level's job and the topic's subject.
- A block that states something cites the fact(s) it comes from.
- Only where a breach says the level may be omitted (it restates the level above) \
and the gathered material has nothing more for this depth, return \
{"level": "<level>", "omit": true} instead of blocks. L1 is never omitted.
Return ONLY {"levels": [{"level","job","blocks"} or {"level","omit": true}]} — one \
entry per level named under LADDER BREACHES."""


def _facts_view(facts: list[GatheredFact]) -> list[dict[str, Any]]:
    """What the author sees of each fact. ``source`` is the fact's verbatim
    evidence span — the document's own words behind a gathered sentence — so the
    levels (and L4 above all) are written against the source, not only against
    gather's rewording of it. Omitted when gather could not ground the fact."""
    out: list[dict[str, Any]] = []
    for f in facts:
        view: dict[str, Any] = {"id": f.id, "text": f.text, "shape": f.shape,
                                "items_content": f.items_content, "salience": f.salience}
        if f.columns:
            view["columns"] = f.columns
        if f.evidence:
            view["source"] = f.evidence
        out.append(view)
    return out


def _col_key(name: str) -> str:
    return " ".join(str(name).lower().split())


def _table_block(b: dict[str, Any], facts: dict[str, GatheredFact],
                 cited: list[str], where: str) -> Optional[tuple[list[str], list[list[str]]]]:
    """``(columns, rows)`` for a block that shows a cited source table, or None.

    The cells are COPIED from the fact: the author only names which columns (and
    optionally which 1-based rows) this level shows. A column name that is not
    one of the table's is dropped loudly — it cannot be filled verbatim. Rows keep
    the source's order, which for a ranked table is the ranking.
    """
    names = [str(c) for c in (b.get("columns") or []) if str(c).strip()]
    table = next((facts[f] for f in cited if f in facts and facts[f].columns), None)
    if not names or table is None:
        return None
    index = {_col_key(c): i for i, c in enumerate(table.columns)}
    picked: list[int] = []
    for name in names:
        i = index.get(_col_key(name))
        if i is None:
            logger.warning("author: %s names column %r, which table %s does not have "
                           "(%s) — dropped", where, name, table.id, table.columns)
        elif i not in picked:
            picked.append(i)
    if not picked:
        return None
    wanted = [int(r) for r in (b.get("rows") or []) if isinstance(r, (int, float))]
    rows = [r for n, r in enumerate(table.items_content, 1) if not wanted or n in wanted]
    return ([table.columns[i] for i in picked],
            [[row[i] if i < len(row) else "" for i in picked] for row in rows])


def _block_shape(b: dict, topic_id: str, level: str, idx: int) -> str:
    """The block's shape, substituting ``narrative`` LOUDLY rather than silently.

    This default only bites for a block that cites no fact — a block with
    ``fact_ids`` is validated against the FACT's shape at the solver boundary,
    not this one. Kept as a substitution: a hard raise arrives in P3, where a
    claim can be typed correctly instead of merely refused.
    """
    raw = str(b.get("shape") or "").strip()
    if raw in SHAPES:
        return raw
    logger.warning("author: %s.%s block %d has no usable shape (%r) — "
                   "substituting 'narrative', whose fit-set is 8/10 pure text",
                   topic_id, level, idx, raw)
    return "narrative"


def _one_focal(blocks: list[AuthoredBlock], level: str, topic_id: str) -> None:
    """Force exactly one focal, tier-0 block. Solver contract, repaired in place.

    ``solver/schema.py:assert_valid`` rejects an L1/L2 plan without exactly one
    focal (line 128) and requires the focal's claim to be tier-0 (line 148). The
    model is asked for this; code guarantees it, so Phase D cannot inherit a plan
    that fails validation for a reason Phase C could have fixed.
    """
    if level not in ("L1", "L2") or not blocks:
        return
    focals = [b for b in blocks if b.emphasis == "focal"]
    if not focals:
        # Promote the most important block: lowest tier, else the first.
        pick = min(blocks, key=lambda b: (b.tier, blocks.index(b)))
        pick.emphasis = "focal"
        focals = [pick]
        logger.info("author: %s/%s had no focal — promoted %r", topic_id, level, pick.id)
    elif len(focals) > 1:
        n_focals = len(focals)
        keep = min(focals, key=lambda b: (b.tier, blocks.index(b)))
        for b in focals:
            if b is not keep:
                b.emphasis = "primary"
        focals = [keep]
        logger.info("author: %s/%s had %d focals — kept %r",
                    topic_id, level, n_focals, keep.id)
    focals[0].tier = 0          # the focal must trace to tier-0


def _flattened_tables(levels: dict[str, AuthoredLevel],
                      facts: dict[str, GatheredFact]) -> list[str]:
    """Table facts the levels CITE but show as a table nowhere.

    A cited table is one the author judged relevant; writing its cells into
    sentences or triples instead is the flattening that kept the ranked table off
    every slide. An uncited table is the author's call — it stays whole in L4 and
    assemble reports it (``table_not_on_slide``)."""
    cited: list[str] = []
    shown: set[str] = set()
    for lv in levels.values():
        for b in lv.blocks:
            for fid in b.fact_ids:
                if fid in facts and facts[fid].columns:
                    cited.append(fid)
                    if b.columns:
                        shown.add(fid)
    return [f for f in dict.fromkeys(cited) if f not in shown]


def _flattened_note(flat: list[str], facts: dict[str, GatheredFact],
                    previous: dict[str, Any]) -> str:
    return ("YOUR PREVIOUS LEVELS:\n" + llm.dumps(previous) + "\n\n"
            "They cite these source TABLES but show none of them as a table: "
            + "; ".join(f"{f} (columns: {', '.join(facts[f].columns)})" for f in flat)
            + ". Write the levels again, and show each of these tables as a table "
            "block (shape \"comparison\", \"columns\" set) at least at L3 — the key "
            "columns, every row unless \"rows\" narrows it.\n\n")


def whole_table_block(fact: GatheredFact, block_id: str,
                       source_refs: list[str]) -> AuthoredBlock:
    """The last resort for a cited table the model flattened twice: the whole
    table at L3, every column and row copied from the fact. Its sentence is the
    fact's own, which gather built from the table's structure."""
    return AuthoredBlock(
        id=block_id, job="the source's table, whole", text=fact.text,
        shape="comparison", columns=list(fact.columns),
        items_content=[list(r) for r in fact.items_content],
        emphasis="supporting", tier=1, fact_ids=[fact.id], source_refs=source_refs)


def _repair_level(level: str, job: str, raw_blocks: list[dict[str, Any]],
                  topic: WorkflowTopic, facts: dict[str, GatheredFact]) -> AuthoredLevel:
    blocks: list[AuthoredBlock] = []
    for i, b in enumerate(raw_blocks, 1):
        text = (b.get("text") or "").strip()
        if not text:
            continue
        refs = [str(f) for f in (b.get("fact_ids") or []) if str(f) in facts]
        table = _table_block(b, facts, refs, f"{topic.id}.{level} block {i}")
        if table is not None:
            columns, items = table
        else:
            columns = []
            items = [[str(x) for x in (row or [])][:3] for row in (b.get("items_content") or [])]
            items = [row + [""] * (3 - len(row)) for row in items
                     if any(str(c).strip() for c in row)]
        raw_tier = b.get("tier")
        tier = int(raw_tier) if isinstance(raw_tier, (int, float)) else 1
        blocks.append(AuthoredBlock(
            id=f"{topic.id}.{level}.b{i}",
            job=(b.get("job") or "").strip(),
            text=text,
            # Only bites for a block citing NO fact (the synthesized-claim
            # branch in assemble); a block with fact_ids is validated against
            # the FACT's shape, not this one. Substituted, not silent.
            shape=_block_shape(b, topic.id, level, i),
            items_content=items,
            columns=columns,
            emphasis=b.get("emphasis") if b.get("emphasis") in EMPHASIS else "supporting",
            tier=tier,
            fact_ids=refs,
            source_refs=list(topic.section_refs),
        ))
    _one_focal(blocks, level, topic.id)
    return AuthoredLevel(level=level, job=job or LEVEL_JOBS.get(level, ""), blocks=blocks)


def _written_levels(by_level: dict[str, dict[str, Any]], topic: WorkflowTopic,
                    facts: dict[str, GatheredFact]) -> dict[str, AuthoredLevel]:
    """The slide levels the model wrote, repaired — only the ones it wrote (K3).

    L1 is required: every topic opens on its hook, and a topic without one is
    loud, never repaired into silence. A deeper level the model omitted (or left
    without a usable block) is absent — a thin topic shows fewer levels, never
    padded ones.
    """
    levels: dict[str, AuthoredLevel] = {}
    for lv in SLIDE_LEVELS:
        if lv not in by_level:
            continue
        level = _repair_level(lv, (by_level[lv].get("job") or "").strip(),
                              by_level[lv].get("blocks") or [], topic, facts)
        if level.blocks:
            levels[lv] = level
    if "L1" not in levels:
        raise ValueError(
            f"author: topic {topic.id!r} is missing level L1 — every topic opens on "
            "its hook; only a deeper level may be omitted")
    return levels


def _show_flattened_whole(levels: dict[str, AuthoredLevel],
                          facts: dict[str, GatheredFact], topic: WorkflowTopic) -> None:
    """The last resort for a cited table still flattened: shown whole at L3,
    which exists from then on — a table is source information L3 carries."""
    for fid in _flattened_tables(levels, facts):
        logger.warning("author: %s still flattens table %s — it is shown whole at L3",
                       topic.id, fid)
        l3 = levels.setdefault("L3", AuthoredLevel(level="L3", job=LEVEL_JOBS["L3"],
                                                   blocks=[])).blocks
        l3.append(whole_table_block(facts[fid], f"{topic.id}.L3.b{len(l3) + 1}",
                                     list(topic.section_refs)))


def _common_prompt(topic: WorkflowTopic, gathering: TopicGathering,
                   brief: RecipientBrief) -> str:
    """The topic, the reader and the gathered material — every author call's head."""
    # Exhaustive by construction. This node writes all four depth levels and
    # used to be handed 5 of 9 brief fields — depth_ceiling, the one field
    # that says how deep this reader can go, was computed upstream and
    # dropped right here.
    reader = brief.project_for_prompt()
    facts_json = llm.dumps(_facts_view(gathering.facts))
    return (
        f"TOPIC: {topic.title!r}\n"
        f"THE READER'S QUESTION: {topic.question_it_answers}\n"
        f"WHY IT MATTERS TO THEM: {topic.why_this_recipient}\n\n"
        f"READER: {llm.dumps(reader)}\n\n"
        f"GATHERED MATERIAL ({len(gathering.facts)} facts):\n{facts_json}\n\n"
    )


def author_topic(
    topic: WorkflowTopic,
    gathering: TopicGathering,
    brief: RecipientBrief,
    *,
    artifact_id: str = "",
    provider: Optional[str] = None,
    invoke_fn=None,
) -> AuthoredTopic:
    """Author one topic across L1-L3 (one call) and L4 (its own call).

    Raises if the model does not return L1. A deeper level may be absent (K3): it
    exists only when it shows more of the source than the level above.
    """
    if not gathering.facts:
        raise ValueError(f"author: topic {topic.id!r} has no gathered facts")
    common = _common_prompt(topic, gathering, brief)
    facts = {f.id: f for f in gathering.facts}

    def write(note: str = "") -> tuple[dict[str, Any], dict[str, AuthoredLevel]]:
        data = llm.call_json(
            system_prompt=_LEVELS_SYSTEM,
            user_prompt=common + note + "Write L1, and L2 and L3 where they add source "
                                        "information. Return ONLY the JSON.",
            schema=_LEVELS_SCHEMA, stage="wf.author.levels", provider=provider,
            capability="standard", timeout=600, thinking_tokens=8000, invoke_fn=invoke_fn,
        )
        by_level = {str(lv.get("level")): lv for lv in (data.get("levels") or [])}
        return data, _written_levels(by_level, topic, facts)

    data, levels = write()
    flat = _flattened_tables(levels, facts)
    if flat:
        # ONE bounded re-ask naming the flattened tables: the model chooses the
        # columns; code only insists the table is shown as a table.
        logger.warning("author: %s cites table(s) %s but shows none as a table — "
                       "asking again", topic.id, flat)
        data, levels = write(_flattened_note(flat, facts, data))
    _show_flattened_whole(levels, facts, topic)

    l4 = llm.call_json(
        system_prompt=_L4_SYSTEM,
        user_prompt=common + "Write the full L4 prose entry. Return ONLY the JSON.",
        schema=_L4_SCHEMA, stage="wf.author.l4", provider=provider,
        capability="standard", timeout=600, thinking_tokens=8000, invoke_fn=invoke_fn,
    )
    sections = [L4Section(heading=(s.get("heading") or "").strip(),
                          body=(s.get("body") or "").strip())
                for s in (l4.get("sections") or [])
                if (s.get("body") or "").strip()]

    return AuthoredTopic(
        topic_id=topic.id,
        title=topic.title,
        levels=levels,
        l4=L4Doc(topic_id=topic.id, title=topic.title, sections=sections,
                 # Reachable from EVERY level, not just L4 — the reader can always
                 # drop from any depth straight to the unabridged source.
                 artifact_id=artifact_id,
                 word_count=sum(len(s.body.split()) for s in sections)),
        facts=list(gathering.facts),
    )


def _block_view(b: AuthoredBlock, topic_id: str, level: str) -> dict[str, Any]:
    """A written block as the re-author sees it: what it says and what it cites."""
    prefix = f"{topic_id}.{level}."
    view: dict[str, Any] = {"id": b.id[len(prefix):] if b.id.startswith(prefix) else b.id,
                            "text": b.text, "shape": b.shape, "emphasis": b.emphasis,
                            "items_content": b.items_content, "fact_ids": b.fact_ids}
    if b.columns:
        view["columns"] = b.columns
    return view


def reauthor_levels(
    topic: WorkflowTopic,
    gathering: TopicGathering,
    brief: RecipientBrief,
    authored: AuthoredTopic,
    asks: list[dict[str, Any]],
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
) -> tuple[AuthoredTopic, dict[str, str]]:
    """Rewrite ONLY the levels ``asks`` names, fed the ladder gate's breaches (P2.5).

    ``asks`` is ``[{level, breaches: [str], must_keep: [fact id], may_omit}]``,
    built by ``workflow/reauthor.py`` from the shared preparation's judgment.
    Returns a patched copy and what happened per level (``rewritten`` |
    ``omitted``). A level not named is never touched, whatever the model returns,
    and L4 is never touched — the gate judges L1-L3. L1 is never omitted, and a
    level is omitted only where its ask allows it. Raises on a failed call; the
    caller keeps the previous version.
    """
    facts = {f.id: f for f in gathering.facts}
    named = {a["level"]: a for a in asks if a.get("level") in SLIDE_LEVELS}
    if not named:
        return authored, {}
    current = {lv: {"job": lvl.job,
                    "blocks": [_block_view(b, topic.id, lv) for b in lvl.blocks]}
               for lv, lvl in sorted(authored.levels.items())}
    wanted = [lv for lv in SLIDE_LEVELS if lv in named]
    breaches = [{"level": lv,
                 "breaches": list(named[lv].get("breaches") or []),
                 "must_keep": [{"id": f, "text": facts[f].text}
                               for f in named[lv].get("must_keep") or [] if f in facts],
                 "may_omit": bool(named[lv].get("may_omit")) and lv != "L1"}
                for lv in wanted]
    data = llm.call_json(
        system_prompt=_REAUTHOR_SYSTEM,
        user_prompt=(_common_prompt(topic, gathering, brief)
                     + f"YOUR CURRENT LEVELS:\n{llm.dumps(current)}\n\n"
                     + f"LADDER BREACHES:\n{llm.dumps(breaches)}\n\n"
                     + f"Rewrite ONLY {', '.join(wanted)}. Return ONLY the JSON."),
        schema=_REAUTHOR_SCHEMA, stage="wf.author.reauthor", provider=provider,
        capability="standard", timeout=600, thinking_tokens=8000, invoke_fn=invoke_fn,
    )
    fixed = AuthoredTopic.from_dict(authored.to_dict())          # never mutate the input
    changed: dict[str, str] = {}
    for raw in data.get("levels") or []:
        lv = str(raw.get("level"))
        if lv not in named:
            logger.warning("reauthor: %s returned %s, which no breach names — ignored",
                           topic.id, lv)
            continue
        if raw.get("omit"):
            if lv != "L1" and named[lv].get("may_omit"):
                fixed.levels.pop(lv, None)
                changed[lv] = "omitted"
            else:
                logger.warning("reauthor: %s asked to omit %s, which its breach does not "
                               "allow — the level stays", topic.id, lv)
            continue
        level = _repair_level(lv, (raw.get("job") or "").strip(), raw.get("blocks") or [],
                              topic, facts)
        if level.blocks:
            fixed.levels[lv] = level
            changed[lv] = "rewritten"
    fixed.levels = {lv: fixed.levels[lv] for lv in SLIDE_LEVELS if lv in fixed.levels}
    _show_flattened_whole(fixed.levels, facts, topic)
    return fixed, changed


def author_all(
    topics: list[WorkflowTopic],
    gatherings: dict[str, TopicGathering],
    brief: RecipientBrief,
    *,
    artifact_id: str = "",
    provider: Optional[str] = None,
    invoke_fn=None,
) -> list[AuthoredTopic]:
    """Author every topic. Fail-soft per topic, and it reports what it lost.

    A topic that cannot be authored is omitted from the result AND logged — the
    caller sees a count mismatch rather than a deck that is quietly one topic short.
    Raises when no topic could be authored at all.
    """
    out = author_each(topics, gatherings, brief, artifact_id=artifact_id,
                      provider=provider, invoke_fn=invoke_fn)
    if not out:
        raise ValueError("author: no topic could be authored")
    return out


def author_each(
    topics: list[WorkflowTopic],
    gatherings: dict[str, TopicGathering],
    brief: RecipientBrief,
    *,
    artifact_id: str = "",
    provider: Optional[str] = None,
    invoke_fn=None,
) -> list[AuthoredTopic]:
    """``author_all`` without its verdict on the whole: each topic that can be
    authored, in order, the rest omitted and logged — possibly none. For a caller
    that authors only the topics its cache is missing (``run.node_author``) and
    judges "no topic could be authored" on the deck it then holds."""
    out: list[AuthoredTopic] = []
    failed: list[str] = []
    for t in topics:
        g = gatherings.get(t.id)
        if g is None:
            failed.append(t.id)
            logger.warning("author: topic %r has no gathering — skipped", t.id)
            continue
        try:
            out.append(author_topic(t, g, brief, artifact_id=artifact_id,
                                    provider=provider, invoke_fn=invoke_fn))
        except Exception as exc:  # noqa: BLE001 — one topic must not sink the deck
            failed.append(t.id)
            logger.warning("author: topic %r failed: %s", t.id, exc)
    if failed:
        logger.warning("author: %d/%d topics authored; FAILED: %s",
                       len(out), len(topics), failed)
    return out
