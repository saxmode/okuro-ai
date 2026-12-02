# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow — the gathered-table GUARANTEE at assemble. Every
#   source table a topic gathered reaches a SLIDE with its whole content, on the
#   deepest rung that topic shows: if no block there carries it, code places it,
#   in the topic whose sections reference it, as a table — or, for a reader whose
#   avoid list rules tables out, as the closest full-content component. The
#   author's choice never decides whether data appears.
# index: place_tables | table_form | Placement | PLACEMENT_LEVELS | _deepest
#   | rows_already_shown | held_tables | table_groups
# AGENT_HEADER_END -->
"""Every gathered table reaches a slide, whole (P1.8, lead ruling 2026-09-22).

Measured on the rack-NAS rebuild: a prompt rule ("a table you cite must show as
a table") made the author stop CITING the ranked table instead of showing it —
two citations became zero, and the table reached no slide. A guarantee keyed on
the model's choices can be dodged by the model. This one is keyed on what gather
took from the source, and it runs in code, at the save.

* **Content is guaranteed, form is the reader's.** The placed block carries every
  column and every row of the table. Its component is a table unless the
  reader's avoid list rules tables out; then it is a card per row with every
  value labelled (``types.READER_FORM_RULE``: form preferences govern form,
  never content). Whatever a component still cannot show is counted on the slide
  by ``solver.render.hidden_marker``.
* **One table, one placement.** The same source table gathered by several topics
  is one table: it is placed once, in the topic that references its section
  most directly.
* **Carried means shown as a table on the rung it would be placed on.** A block
  there that cites the table and names columns carries it; a subset of columns
  carries it too, and says so in its accuracy chip ("7 of 12 columns — the full
  table in L4").
* **The rung is the topic's deepest, not the constant L3.** K3 lets a thin topic
  omit L3 (``workflow/assemble`` drops a level that only restates its sibling).
  Keying the guarantee on "L3" then aimed it at a level the reader was never
  given, and ``tables_unplaced`` refused every strict save for that topic — two
  correct rules deadlocking, with no move available to the agent choosing
  components. Measured 2026-09-23 on run ``b95c9469d39a``: t5 collapsed to
  L1+L2 while holding the only copy of the avoid-list table, and the save was
  refused with ``t5.f8 (topic t5 has no L3)``. The guarantee is that the whole
  table reaches a SLIDE in its own topic; ``PLACEMENT_LEVELS`` says which rungs
  qualify, deepest first, and only a topic showing none of them still refuses.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any, Optional

from okuro.prism.workflow.author import whole_table_block
from okuro.prism.workflow.types import AuthoredTopic, GatheredFact, reader_avoid

#: The rungs a whole table may be placed on, DEEPEST FIRST. Not a constant
#: "L3": K3 lets a thin topic omit L3, and a guarantee aimed at a rung the
#: reader never sees is a refusal, not a guarantee.
PLACEMENT_LEVELS: tuple[str, ...] = ("L3", "L2")

#: The full-content fallback when a table's own form is ruled out — one card
#: per row, every value labelled under its column name.
_FALLBACK = "transform-grid"


@dataclass(frozen=True)
class Placement:
    table: str          # the fact id placed
    topic: str
    block: str
    component: str
    level: str = "L3"

    def __str__(self) -> str:
        return f"{self.topic}.{self.level} {self.block} ← {self.table} as {self.component}"


def table_form(rows: int, averse: bool, level: str = "L3",
               avoid: tuple[str, ...] = ()) -> tuple[str, str]:
    """``(component, kit_gap)`` for a whole table of ``rows`` rows at ``level``.

    pipeline-table holds 2-10 rows at L3, dense-table 8-30 (unbounded). A
    table-averse reader gets transform-grid — one card per row, every value
    labelled under its column name (solver/renderers card wide mode).

    Neither table component is legal below L3 (``info_depths`` in the kit
    manifest: pipeline-table L3, dense-table L3/L4), so a table placed on a
    shallower rung takes transform-grid — the same full-content fallback the
    table-averse reader gets. Form follows the rung; content does not.

    THE FALLBACK IS ITSELF A MODULE, and until now nothing checked it against
    the reader. transform-grid IS engine-A ``compare``; the synthetic reader
    who avoids tables also avoids compare, so the deck's one code-placed table
    landed on a second avoided form — measured, run b95c9469d39a, t5.L2. There
    is no third full-content component in the kit, so this cannot be repaired
    by choosing differently. The content ships (it is never dropped to satisfy
    a form preference) and the second return value names the gap, so the deck
    says out loud what it could not honour instead of breaking the envelope in
    silence.
    """
    from okuro.prism.solver.manifest import avoided_components

    banned = avoided_components(tuple(avoid))
    comp = "pipeline-table" if rows <= 10 else "dense-table"
    if not averse and level == "L3" and comp not in banned:
        return comp, ""
    gap = "" if _FALLBACK not in banned else (
        f"no component carries a whole table at {level} that this reader "
        f"accepts: {_FALLBACK!r} is module {_module(_FALLBACK)!r}, which they "
        f"avoid, and it is the kit's only full-content alternative to a table. "
        f"The data ships in it anyway — a form preference never drops content.")
    return _FALLBACK, gap


def _module(cid: str) -> str:
    from okuro.prism.solver.manifest import load_manifest

    c = load_manifest().get(cid)
    return getattr(c, "module", "") or cid


def _key(f: GatheredFact) -> tuple[str, tuple[str, ...]]:
    return f.evidence, tuple(f.columns)


def _facts(t: Any) -> list[GatheredFact]:
    # getattr throughout: a caller may hand in a topic double, and a guarantee
    # pass must never be why a save that would otherwise work explodes.
    return list(getattr(t, "facts", None) or [])


def held_tables(t: Any) -> set[tuple[str, tuple[str, ...]]]:
    """The source tables topic ``t`` holds, keyed as ``place_tables`` keys them."""
    return {_key(f) for f in _facts(t) if f.columns}


def table_groups(held: dict[str, set]) -> list[list[str]]:
    """Topics joined by a source table they both hold, transitively — every
    topic once, groups and members in the order of ``held``.

    ``place_tables`` is the ONE place a topic's judged ladder depends on another
    topic: a table two topics hold goes on one slide, and which one decides what
    both ladders show. Every other ladder check reads its own topic. So a group
    can be judged — and re-authored — on its own and come out exactly as it does
    inside the whole deck; a topic holding no shared table is a group of one.
    """
    parent = {tid: tid for tid in held}

    def root(tid: str) -> str:
        while parent[tid] != tid:
            parent[tid] = parent[parent[tid]]
            tid = parent[tid]
        return tid

    first_holder: dict[Any, str] = {}
    for tid, keys in held.items():
        for k in keys:
            if k in first_holder:
                parent[root(tid)] = root(first_holder[k])
            else:
                first_holder[k] = tid
    groups: dict[str, list[str]] = {}
    for tid in held:
        groups.setdefault(root(tid), []).append(tid)
    return list(groups.values())


def _deepest(t: Any) -> Optional[str]:
    """The deepest SLIDE rung this topic actually shows, or None.

    Since K3 a thin topic may omit L3 (workflow/assemble drops a level that
    only restates its sibling), so "the table's rung" cannot be the constant
    "L3" — that reads a level the reader was never given. The guarantee is
    that the whole table reaches a SLIDE in its own topic; which rung is
    whichever one the topic ends up showing deepest. L1 is excluded: it is a
    three-second hook, and a whole table on it is not a glance.
    """
    levels = getattr(t, "levels", None) or {}
    return next((lv for lv in PLACEMENT_LEVELS if levels.get(lv) is not None), None)


def _carrier_blocks(t: Any) -> list[Any]:
    """The blocks of the rung a table would be placed on — where 'carried' counts."""
    lv = _deepest(t)
    levels = getattr(t, "levels", None) or {}
    return list(getattr(levels.get(lv), "blocks", None) or []) if lv else []


def _refs(t: Any) -> set[str]:
    """The topic's section refs, as its blocks record them (author copies them)."""
    return {r for lv in (getattr(t, "levels", None) or {}).values()
            for b in getattr(lv, "blocks", None) or [] for r in getattr(b, "source_refs", [])}


def _norm(s: Any) -> str:
    return re.sub(r"\W+", " ", str(s or "").lower()).strip()


def rows_already_shown(t: Any, table: GatheredFact) -> bool:
    """Is every row of ``table`` already on the rung it would be placed on?

    The citation test above answers "did a block render this table AS a table".
    This answers the question the guarantee actually asks — "is this content on
    the slide" — and it is the one that was missing. Measured on run
    ``b95c9469d39a``: gather emitted the t5 avoid list TWICE, as six per-row
    facts (t5.f1-f7) and as the whole table (t5.f8, whose own evidence span is
    only the header row). The author wrote the rows as seven blocks citing the
    row facts and never cited f8, so ``carried`` saw nothing and code placed the
    same six rows an eighth time. The content stood on that slide three times
    over. This is the exact inverse of the dodge P1.8 was built against: there
    the model stopped citing to avoid the form, here it showed the content
    without citing and the guarantee could not tell.

    No fuzzy matching is needed, and none is used. Both the row's cells and a
    cited fact's ``evidence`` are VERBATIM spans of the same source (gather
    refuses a fact it cannot trace), so containment either way is exact: 6/6
    rows of t5.f8 resolve, while the 12-column table shared by t1 and t4
    resolves 2/6 and 5/6 and is correctly still placed.

    ALL rows, not most: a table half-told is why the whole-content guarantee
    exists. The near miss at 5/6 is the case the rule must keep placing.
    """
    lv = _deepest(t)
    if lv is None or not table.items_content:
        return False
    by_id = {f.id: f for f in _facts(t)}
    spans = [_norm(by_id[fid].evidence)
             for b in _carrier_blocks(t) for fid in getattr(b, "fact_ids", [])
             if fid in by_id and fid != table.id and by_id[fid].evidence]
    if not spans:
        return False
    for row in table.items_content:
        text = _norm(" ".join(str(c) for c in row))
        if not text or not any(s and (s in text or text in s) for s in spans):
            return False
    return True


def place_tables(
    authored: list[AuthoredTopic],
    choices: dict[str, dict[str, list[str]]],
    brief: Optional[Any] = None,
    gatherings: Optional[dict[str, Any]] = None,
) -> tuple[list[AuthoredTopic], dict[str, dict[str, list[str]]], list[Placement],
           list[str], list[str]]:
    """``(authored, choices, placed, unplaced, kit_gaps)`` — every gathered table
    on a slide, whole.

    Returns copies — the caller's topics and choices are not mutated. ``unplaced``
    names tables that could not be placed (gathered by a topic that was not
    authored, or that has no L3 to hold it); the caller refuses on it under strict.
    ``kit_gaps`` names each table whose form the reader's envelope rules out with
    nothing left in the kit to carry it — a warning, never a refusal and never a
    reason to drop the data.
    """
    from okuro.prism.solver.manifest import avoided_components

    avoid = reader_avoid(brief)
    # The table-averse test now comes from the CONTRACT, not from a hand-rolled
    # frozenset that mixed engine-A module names with kit ids: a component is
    # ruled out iff its `module` is on the reader's avoid list.
    averse = bool(avoided_components(avoid)
                  & {"pipeline-table", "dense-table", "cmp-table"})
    authored = copy.deepcopy(authored)
    choices = copy.deepcopy(choices or {})

    holders: dict[tuple[str, tuple[str, ...]], list[tuple[AuthoredTopic, GatheredFact]]] = {}
    for t in authored:
        for f in _facts(t):
            if f.columns:
                holders.setdefault(_key(f), []).append((t, f))

    # SHOWN, by either test: a block rendered it AS a table (cites it and names
    # columns), or the rung already carries every one of its rows. The second
    # test is what stops the placement duplicating content the author already
    # laid out row by row — see rows_already_shown.
    carried: set[tuple[str, tuple[str, ...]]] = set()
    shown_as_rows: set[tuple[str, tuple[str, ...]]] = set()
    for t in authored:
        by_id = {f.id: f for f in _facts(t)}
        for b in _carrier_blocks(t):
            if getattr(b, "columns", None):
                carried |= {_key(by_id[f]) for f in b.fact_ids
                            if f in by_id and by_id[f].columns}
        for f in _facts(t):
            if f.columns and rows_already_shown(t, f):
                shown_as_rows.add(_key(f))

    placed: list[Placement] = []
    unplaced_here: list[str] = []
    kit_gaps: list[str] = []
    for key, hs in holders.items():
        if key in carried:
            continue
        if key in shown_as_rows:
            # Every row is on the slide already. Placing the table again is the
            # duplicate measured at t5.L2 — six verdict blocks and then the same
            # six rows once more. The guarantee is content on a slide, not a
            # component on a slide, so it is already met.
            carried.add(key)
            continue
        # A topic that can hold the table at all first, then the DEEPEST rung
        # it shows (a topic still showing L3 beats one K3 collapsed to L2).
        # Then the topic whose sections reference the table's own section;
        # among those the most specific (fewest refs), then deck order.
        order = {id(t): i for i, t in enumerate(authored)}
        t, f = min(hs, key=lambda h: (_deepest(h[0]) is None,
                                      PLACEMENT_LEVELS.index(_deepest(h[0]))
                                      if _deepest(h[0]) else len(PLACEMENT_LEVELS),
                                      not (set(h[1].source_refs) & _refs(h[0])),
                                      len(_refs(h[0])) or 99, order[id(h[0])]))
        level = _deepest(t)
        if level is None:
            unplaced_here.append(
                f"{f.id} (topic {t.topic_id} shows no slide level)")
            carried.add(key)
            continue
        rung = (getattr(t, "levels", None) or {})[level]
        block = whole_table_block(f, f"{t.topic_id}.{level}.b{len(rung.blocks) + 1}",
                                  sorted(_refs(t)))
        rung.blocks.append(block)
        comp, gap = table_form(len(f.items_content), averse, level, avoid)
        if gap:
            kit_gaps.append(f"{t.topic_id}.{level} {f.id}: {gap}")
        choices.setdefault(t.topic_id, {}).setdefault(level, []).append(comp)
        carried.add(key)
        placed.append(Placement(table=f.id, topic=t.topic_id, block=block.id,
                                component=comp, level=level))

    authored_ids = {getattr(t, "topic_id", "") for t in authored}
    unplaced: list[str] = unplaced_here
    for tid, g in (gatherings or {}).items():
        if tid in authored_ids:
            continue
        for f in getattr(g, "facts", None) or []:
            if getattr(f, "columns", None) and _key(f) not in carried:
                unplaced.append(f"{f.id} (topic {tid} was not authored)")
                carried.add(_key(f))
    return authored, choices, placed, unplaced, kit_gaps


__all__ = ["Placement", "held_tables", "place_tables", "rows_already_shown", "table_form",
           "table_groups"]
