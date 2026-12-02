# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: prism workflow — the assemble DRY RUN. Every breach a save would hit
#   at the component-choice layer, all at once, each with fixes the solver has
#   actually placed: schema boundary defects, quota breaches (blocking vs kit
#   gap) and slide feasibility. Nothing is composed, rendered or saved.
# index: preflight | quota_fixes | blocking_defects
# AGENT_HEADER_END -->
"""Assemble preflight: every breach at once, with alternatives that place.

A save used to report ONE quota breach per call, as an exception string, so a
reasoned component set with 28 breaches cost about 28 round trips — and the
alternatives each breach named were checked for shape, depth and capacity only,
so some of them (the inline badges) could never be placed (F3, F4).

This module answers the whole question in one call. For every blocking breach
it tries MOVES drawn from the contract's legality test (``solver.manifest.
legal``) — one block to another component, or every block of a component the
cell repeats to one component legal for all of them — and keeps a move only
when

  * the slide still passes the schema boundary and the beam search seats it —
    "the solver can place it" is a solve, not a promise; and
  * re-running the quotas shows the breach gone.

A move that also opens no NEW blocking breach is marked ``clean``; ``net`` is
its change to the deck's blocking count. ``repair`` takes the best move that
lowers that count, re-checks, and repeats — a satisfiable set built from the
agent's own choices, when one is reachable that way, with the few changes it
took.

Out of scope, stated rather than implied: the render-stage gates (slide
measuring, the fidelity floor, overflow, the attribution lint) run at save. A
dry run that renders would cost the minutes the save costs.
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from typing import Any, Optional

from okuro.prism.solver.manifest import components_for_shape, legal

LEVELS = ("L1", "L2", "L3")
_MAX_REPAIR_STEPS = 64

# (topic_id, level, block indices, component) — one change to the choices. A
# move replaces SEVERAL blocks when the cell uses the offending component more
# than once: an adjacent repeat of `verdict-callout` on a slide that carries it
# twice is not fixed by changing one of the two.
Move = tuple[str, str, tuple[int, ...], str]


def _scope(code: str, where: str) -> list[tuple[str, str]]:
    """The (topic, level) cells a breach is about — where a move can fix it."""
    if code == "quota_adjacent_repeat":                # "ta/tb.L"
        pair, level = where.rsplit(".", 1)
        a, b = pair.split("/", 1)
        return [(a, level), (b, level)]
    if code == "quota_vertical_repeat":                # "t.L1/L2"
        tid = where.rsplit(".", 1)[0]
        return [(tid, "L1"), (tid, "L2")]
    if code in ("quota_depth_fit", "quota_capacity",
                "quota_avoided_module"):               # "t.L"
        tid, level = where.rsplit(".", 1)
        return [(tid, level)]
    if code == "quota_density_ladder":                 # "t"
        return [(where, lv) for lv in LEVELS]
    return []                                          # deck-wide: no single move


def _key(v: Any) -> tuple[str, str]:
    return (v.code, v.where)


class _Deck:
    """The quota input plus the solver plans, changeable one move at a time."""

    def __init__(self, ladders: list[Any], family: str,
                 authored_order: Optional[list[str]] = None,
                 frozen: frozenset[tuple[str, str, int]] = frozenset(),
                 avoid: tuple[str, ...] = ()):
        self.family = family
        # The reader's avoid_modules. A move to a component the envelope rules
        # out is not a fix, so it is never generated — and the same set decides
        # whether "no alternative" is the agent's problem or the kit's.
        self.avoid = tuple(avoid)
        # Blocks code placed (a gathered table, P1.8): the agent has no index
        # for them and the save re-places them, so no move may touch one.
        self.frozen = frozen
        self.ladders = {l.topic_id: l for l in ladders}
        self.order = [l.topic_id for l in ladders]
        # Adjacency is judged on the deck the reader walks. When the schema
        # refused a topic, its neighbours are NOT adjacent to each other.
        walk = authored_order or self.order
        self.neighbours = {f"{a}/{b}" for a, b in zip(walk, walk[1:])}

    def quota_input(self, move: Optional[Move] = None):
        out = []
        for tid in self.order:
            lad = self.ladders[tid]
            units = {lv: list(us) for lv, us in (lad.units or {}).items()}
            if move and move[0] == tid:
                _t, lv, blocks, comp = move
                for i in blocks:
                    units[lv][i] = dataclasses.replace(units[lv][i], component=comp)
            out.append((tid, units, lad.claims))
        return out

    def check(self, move: Optional[Move] = None):
        from okuro.prism.workflow.quotas import check_quotas

        return [v for v in check_quotas(self.quota_input(move), family=self.family,
                                        avoid=self.avoid, placed=self.frozen)
                if v.code != "quota_adjacent_repeat"
                or v.where.rsplit(".", 1)[0] in self.neighbours]

    def places(self, move: Move) -> bool:
        """The slide after ``move`` passes the schema and the beam seats it."""
        from okuro.prism.solver.beam import beam_search
        from okuro.prism.solver.families import get_family
        from okuro.prism.solver.schema import validate

        tid, lv, blocks, comp = move
        lad = self.ladders[tid]
        plan = lad.plans[lv]
        units = list(plan.units)
        for i in blocks:
            units[i] = dataclasses.replace(units[i], component=comp)
        trial = dataclasses.replace(plan, units=units)
        if validate(trial, lad.claims):
            return False
        return bool(beam_search(trial, lad.claims, get_family(self.family)))

    def _legal(self, tid: str, lv: str, i: int) -> list[str]:
        lad = self.ladders[tid]
        ru = lad.units[lv][i]
        shape = getattr(lad.claims.get(ru.dominant_claim), "shape", "") or ""
        return [c.id for c in legal(shape, lv, ru.rendered_items,
                                    family=self.family, exclude={ru.component},
                                    avoid=self.avoid)]

    def moves(self, tid: str, lv: str) -> list[Move]:
        """Every one-block change in the cell, plus — for a component the cell
        uses more than once — replacing all of its blocks with one component
        that is legal for each of them."""
        units = self.ladders[tid].units.get(lv) or []
        free = [i for i in range(len(units)) if (tid, lv, i) not in self.frozen]
        out: list[Move] = []
        for i in free:
            out += [(tid, lv, (i,), c) for c in self._legal(tid, lv, i)]
        for comp in sorted({units[i].component for i in free}):
            idx = tuple(i for i in free if units[i].component == comp)
            if len(idx) < 2:
                continue
            common = set(self._legal(tid, lv, idx[0]))
            for i in idx[1:]:
                common &= set(self._legal(tid, lv, i))
            out += [(tid, lv, idx, c) for c in self._legal(tid, lv, idx[0])
                    if c in common]
        return out


def quota_fixes(deck: _Deck, violations: list[Any], *,
                only: Optional[set[tuple[str, str]]] = None,
                ) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """For each blocking breach, the moves that remove it and still place.

    ``violations`` is the deck's WHOLE current list — it is the baseline a move
    is judged against. ``only`` restricts which breaches get fixes computed.
    Keyed by ``(code, where)``. Each fix: ``{"topic", "level", "blocks",
    "instead_of", "component", "clean", "opens", "net"}`` — ``opens`` names any
    new blocking breach the move would create (so ``clean`` is never a guess)
    and ``net`` is the change in the deck's blocking count.
    """
    base = Counter(_key(v) for v in violations if not v.kit_gap)
    total = sum(base.values())
    tried: dict[Move, Optional[Counter]] = {}
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for key in base:
        if only is not None and key not in only:
            continue
        code, where = key
        fixes: list[dict[str, Any]] = []
        for tid, lv in _scope(code, where):
            if tid not in deck.ladders:
                continue
            for move in deck.moves(tid, lv):
                if move not in tried:
                    tried[move] = (Counter(_key(v) for v in deck.check(move)
                                           if not v.kit_gap)
                                   if deck.places(move) else None)
                after = tried[move]
                if after is None or after[key] >= base[key]:
                    continue
                opens = sorted(f"{c} @ {w}" for (c, w), n in after.items()
                               if n > base.get((c, w), 0))
                units = deck.ladders[tid].units[lv]
                fixes.append({"topic": tid, "level": lv, "blocks": list(move[2]),
                              "instead_of": units[move[2][0]].component,
                              "component": move[3], "clean": not opens,
                              "opens": opens, "net": sum(after.values()) - total})
        fixes.sort(key=lambda f: (not f["clean"], f["net"], len(f["blocks"])))
        out[key] = fixes
    return out


def blocking_defects(violations: list[Any], ladders: list[Any], family: str,
                     authored_order: Optional[list[str]] = None,
                     frozen: frozenset[tuple[str, str, int]] = frozenset(),
                     avoid: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Every blocking quota breach as an agent-fixable defect, with its fixes.
    ``frozen`` = blocks code placed (``PreparedDeck.placed_blocks``); ``avoid``
    = the reader's avoid_modules, so no fix names a form they cannot have."""
    fixes = quota_fixes(_Deck(ladders, family, authored_order, frozen, avoid),
                        violations)
    out = []
    for v in violations:
        if v.kit_gap:
            continue
        out.append({
            "where": v.where, "code": v.code, "what": v.detail,
            "fixes": fixes.get(_key(v), [])[:6],
            "fix": ("apply one of `fixes` (each already placed by the solver and "
                    "re-checked against the quotas), or re-choose via prism_library"),
        })
    return out


def _choices_with(choices: dict[str, dict[str, list[str]]], topic: str, level: str,
                  blocks: list[int], comp: str) -> dict[str, dict[str, list[str]]]:
    out = {t: {lv: list(cs) for lv, cs in lvls.items()} for t, lvls in choices.items()}
    for i in blocks:
        out[topic][level][i] = comp
    return out


def _rechoose(authored: list[Any], choices: dict[str, dict[str, list[str]]],
              family: str, avoid: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Blocks whose component the schema boundary refuses, with what would
    pass it AND place — the full fit-set, best first, never the first six."""
    out = []
    for t in authored:
        tc = choices.get(t.topic_id) or {}
        for lv in LEVELS:
            authored_lv = t.levels.get(lv)
            comps = tc.get(lv) or []
            if authored_lv is None or len(comps) != len(authored_lv.blocks):
                continue
            for i, (b, comp) in enumerate(zip(authored_lv.blocks, comps)):
                if comp in {c.id for c in components_for_shape(b.shape)}:
                    continue
                n = max(1, len(b.items_content))
                out.append({
                    "topic": t.topic_id, "level": lv, "block": i, "block_id": b.id,
                    "shape": b.shape, "items": n, "chosen": comp,
                    "alternatives": [c.id for c in legal(b.shape, lv, n, family=family,
                                                         avoid=avoid)],
                })
    return out


def preflight(authored: list[Any], choices: dict[str, dict[str, list[str]]], *,
              family: str = "", brief: Optional[Any] = None,
              gatherings: Optional[dict[str, Any]] = None,
              arrangements: Optional[dict[str, dict[str, str]]] = None) -> dict[str, Any]:
    """Everything a save would refuse before rendering, in one report.

    Judges the deck ``assemble.prepare_deck`` builds — the one the save judges:
    tables placed, padded levels dropped. Checking the raw authored levels made
    the dry run predict breaches on levels the save no longer ships.
    """
    from okuro.prism.config import strict_enabled
    from okuro.prism.solver.beam import beam_search
    from okuro.prism.solver.families import get_family
    from okuro.prism.workflow.assemble import prepare_deck
    from okuro.prism.workflow.layout import derive_family
    from okuro.prism.workflow.types import reader_avoid

    fam = derive_family(brief, chosen=family).family
    avoid = reader_avoid(brief)
    strict = strict_enabled()
    prep = prepare_deck(authored, choices, fam, brief, gatherings, arrangements)
    authored, choices = prep.authored, prep.choices
    defects: list[dict[str, str]] = list(prep.defects)
    ladders: list[Any] = list(prep.ladders)

    unplaceable = []
    for lad in ladders:
        for lv, plan in sorted(lad.plans.items()):
            if not beam_search(plan, lad.claims, get_family(fam)):
                unplaceable.append({"where": f"{lad.topic_id}.{lv}",
                                    "what": f"no legal placement in family {fam!r}"})

    walk = [t.topic_id for t in authored]
    frozen = prep.placed_blocks
    violations = _Deck(ladders, fam, walk, frozen, avoid).check() if ladders else []
    blocking = blocking_defects(violations, ladders, fam, walk, frozen, avoid)
    kit_gaps = [f"{v.code}: {v}" for v in violations if v.kit_gap]

    repaired, unresolved = _repair(authored, choices, fam, ladders, violations,
                                   frozen, avoid)
    content_refusals = bool(prep.ladder_breaches or prep.tables_unplaced)
    would_save = (not defects and not unplaceable
                  and (not (blocking or content_refusals) or not strict))
    return {
        "would_save": would_save,
        "strict": strict,
        "family": fam,
        "topics_checked": len(ladders),
        "counts": {"defects": len(defects), "blocking": len(blocking),
                   "kit_gaps": len(kit_gaps), "unplaceable": len(unplaceable),
                   "ladder_breaches": len(prep.ladder_breaches),
                   "tables_unplaced": len(prep.tables_unplaced)},
        "ladder_breaches": prep.ladder_breaches,
        "thin": prep.thin,
        "tables_unplaced": [str(u) for u in prep.tables_unplaced],
        "defects": defects,
        "rechoose": _rechoose(authored, choices, fam, avoid),
        "blocking": blocking,
        "kit_gaps": kit_gaps,
        "unplaceable": unplaceable,
        "repair": ({"components": repaired, "unresolved": unresolved}
                   if blocking else None),
        "not_checked": ("render-stage gates — slide measuring, the fidelity floor, "
                        "overflow, the attribution lint — run at save"),
    }


def _repair(authored: list[Any], choices: dict[str, dict[str, list[str]]],
            family: str, ladders: list[Any], violations: list[Any],
            frozen: frozenset[tuple[str, str, int]] = frozenset(),
            avoid: tuple[str, ...] = (),
            ) -> tuple[dict[str, Any], list[str]]:
    """Greedy: take the first blocking breach, apply its best move that lowers
    the deck's blocking count, re-check, repeat. Returns the repaired map and
    the breaches no such move could clear. Never touches a topic the schema
    refused, nor a block code placed.

    The map is returned in the AGENT's coordinates — one component per block
    the agent chose for. It used to carry the code-placed tables' components
    too, so an agent that passed it back got "5 blocks but 6 component
    choices" and the save placed the table a second time."""
    from okuro.prism.workflow.assemble import convert_topic

    current = {t: {lv: list(cs) for lv, cs in lvls.items()}
               for t, lvls in (choices or {}).items()}
    by_id = {t.topic_id: t for t in authored}
    walk = [t.topic_id for t in authored]
    lads = list(ladders)
    viol = list(violations)
    stuck: set[tuple[str, str]] = set()
    acted: set[tuple[str, str]] = set()
    for _ in range(_MAX_REPAIR_STEPS):
        blocking = [v for v in viol if not v.kit_gap and _key(v) not in stuck]
        if not blocking:
            break
        # The reader's envelope outranks variety, so a form breach is repaired
        # before the sameness rules — and, below, even at the cost of one of
        # them. Otherwise the order of the list decides which rule wins.
        blocking.sort(key=lambda v: v.code != "quota_avoided_module")
        v = blocking[0]
        deck = _Deck(lads, family, walk, frozen, avoid)
        fixes = quota_fixes(deck, viol, only={_key(v)}).get(_key(v)) or []
        # Progress, not perfection: any move that lowers the deck's blocking
        # count is taken (clean ones first). Every step strictly shrinks the
        # count, so the loop terminates.
        better = [f for f in fixes if f["net"] < 0]
        # ONE exception, and it is the lead's ruling rather than a heuristic:
        # the avoid list wins over the variety quota. A form breach whose only
        # escape trades it for a sameness breach is still worth taking — net 0
        # is a WORSE-LOOKING deck inside the reader's envelope instead of a
        # nicer one outside it, and the breach it opens is reported, not
        # hidden. Never net > 0, and each breach is acted on at most once, so
        # the loop cannot cycle on these.
        if not better and v.code == "quota_avoided_module" and _key(v) not in acted:
            better = [f for f in fixes if f["net"] == 0]
            acted.add(_key(v))
        if not better:
            stuck.add(_key(v))
            continue
        f = better[0]
        current = _choices_with(current, f["topic"], f["level"], f["blocks"], f["component"])
        new, _s, defs = convert_topic(by_id[f["topic"]], current[f["topic"]], family)
        if defs or new is None:                  # cannot happen: the fix placed
            stuck.add(_key(v))
            continue
        lads = [new if l.topic_id == f["topic"] else l for l in lads]
        viol = _Deck(lads, family, walk, frozen, avoid).check()
    left = [f"{v.code} @ {v.where}" for v in viol if not v.kit_gap]
    agents = {t: {lv: [c for i, c in enumerate(cs) if (t, lv, i) not in frozen]
                  for lv, cs in lvls.items()}
              for t, lvls in current.items()}
    return agents, left


__all__ = ["blocking_defects", "preflight", "quota_fixes"]
