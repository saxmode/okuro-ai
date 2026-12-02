# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: prism workflow — the anti-sameness quotas, PORTED to the workflow IR
#   (components) rather than called on the compiler's (archetypes).
# index: Violation | legal_alternatives | check_quotas | DENSITY_RANK | _module
# AGENT_HEADER_END -->
"""Variety quotas for the workflow build path.

The compiler's ``assert_quotas`` is real and enforces exactly the sameness this
deck path suffers from — and it CANNOT be called here. It takes a ``PagePlan``
and reasons entirely over ARCHETYPES (``density_rank``, ``is_dense``,
``fits_cardinality``); the workflow has no PagePlan and its unit of choice is a
COMPONENT. So the rules are ported, not invoked.

One rule is deliberately stronger than the compiler's, and one is deliberately
weaker.

STRONGER: the compiler's density ladder compares archetype ranks. Components
carry their own ``density`` (sparse / medium / dense on all 37 entries), so the
same "a deeper rung must not render less" rule ports directly instead of being
deferred for want of a map.

WEAKER, and this is the load-bearing design decision: a violation is only a
DEFECT when a legal alternative exists. Measured on the first real deck, the
kit forces repeats — ``relationship`` has exactly one component that is legal
at L3 by shape, depth AND capacity, so "no adjacent topic may repeat a
component" is unsatisfiable there no matter how well the agent reasons. A gate
that cannot be met is not a gate, it is a build that never ships. When the
alternative set is empty the finding is reported as a KIT GAP against the
component library, not as a mistake by the agent — which is also the evidence
P2.6's capacity/depth work needs.

THE READER'S FORM RULES WIN OVER VARIETY, and content is never the price. The
reader's ``avoid_modules`` shrink the legal set for every rule here, and a block
already sitting on an avoided component is its own breach
(``quota_avoided_module``). Where the kit cannot satisfy both the envelope and
the variety rules, the breach is a KIT GAP naming what is missing — the deck
says so out loud and ships the content, rather than silently breaking the
reader's envelope or dropping material (lead ruling 2026-09-23; the form/content
split itself is ``types.READER_FORM_RULE``, 2026-09-22).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

LEVELS = ("L1", "L2", "L3")

#: Component `density` -> rank. A deeper rung must never render LESS than the
#: rung above it (the compiler's correctness quota, in component terms).
DENSITY_RANK = {"sparse": 0, "medium": 1, "dense": 2}

#: Distinct components a deck should use before variety is a real claim. Local
#: and declared: the measured corpus baseline is 11 distinct content components
#: across 2 decks, so 6 is a floor a healthy small deck clears and a
#: one-component deck cannot.
DECK_DISTINCT_FLOOR = 6

#: Below this many rendered units the distinct floor is meaningless — a deck
#: cannot show 6 distinct components on 4 surfaces, and demanding it would
#: refuse a legitimately small deck. Scales with the deck instead of being
#: absolute, which an earlier draft got wrong and the fixtures caught.
_DISTINCT_MIN_UNITS = 9


@dataclass(frozen=True)
class Violation:
    """A quota breach. ``kit_gap`` marks the ones the LIBRARY made unavoidable."""

    code: str
    where: str
    detail: str
    kit_gap: bool = False

    def __str__(self) -> str:
        return f"{self.where}: {self.detail}" + (" [kit gap]" if self.kit_gap else "")


def _component(cid: str) -> Any:
    from okuro.prism.solver.manifest import load_manifest

    return load_manifest().get(cid)


def legal_alternatives(shape: str, level: str, items: Optional[int],
                       *, exclude: Iterable[str] = (),
                       family: Optional[str] = None,
                       avoid: Iterable[str] = ()) -> set[str]:
    """Components that could legally carry this unit instead of the chosen one.

    The contract's one legality test (``solver.manifest.legal``): the shape is
    carried, the rung is served, the item count is held, the solver can PLACE
    it in the deck's family when one is given — and the READER's avoid list
    does not rule its form out. This is the set the agent actually had to
    choose from — an empty one means the kit, not the agent, produced the
    repeat. Until P2.1 this test was restated over the library and skipped
    placeability, so unplaceable badges counted as alternatives and a
    kit-forced repeat was blamed on the agent (the strict deadlock, F5).

    ``avoid`` joins that list for the same reason: an "alternative" the reader
    cannot have is not an alternative, and counting it as one is how a repair
    map comes to hand back a component the envelope forbids.
    """
    from okuro.prism.solver.manifest import legal

    return {c.id for c in legal(shape, level, items, family=family,
                                exclude=frozenset(exclude), avoid=tuple(avoid))}


def _unit_shape(unit: Any, claims: dict[str, Any]) -> str:
    claim = claims.get(getattr(unit, "dominant_claim", "") or "")
    return getattr(claim, "shape", "") or ""


def _density(component: str) -> int:
    c = _component(component)
    return DENSITY_RANK.get(getattr(c, "density_class", "medium"), 1)


def _module(component: str) -> str:
    """The engine-A module name a kit component IS, or its own id."""
    return getattr(_component(component), "module", "") or component


def check_quotas(
    topics: list[tuple[str, dict[str, list[Any]], dict[str, Any]]],
    *, family: Optional[str] = None, avoid: Iterable[str] = (),
    placed: frozenset[tuple[str, str, int]] = frozenset(),
) -> list[Violation]:
    """Every quota breach across the deck.

    ``topics`` is ``[(topic_id, {level: [RenderedUnit]}, claims)]`` in DECK
    ORDER — adjacency is a property of the order the reader walks, so the
    caller must not sort it. ``family`` is the deck's grid family: an
    alternative the solver cannot place in it is no alternative. ``avoid`` is
    the reader's ``avoid_modules``, which rules FORMS out on the same terms.
    """
    from okuro.prism.solver.manifest import avoided_components

    out: list[Violation] = []
    avoid = tuple(avoid)
    banned = avoided_components(avoid)

    # 1. ROW ADJACENCY — neighbouring topics must not render alike at a rung.
    for level in LEVELS:
        for (ta, ua, ca), (tb, ub, cb) in zip(topics, topics[1:]):
            a, b = ua.get(level) or [], ub.get(level) or []
            shared = {u.component for u in a} & {u.component for u in b}
            for comp in sorted(shared):
                unit = next(u for u in b if u.component == comp)
                alts = legal_alternatives(
                    _unit_shape(unit, cb), level,
                    getattr(unit, "rendered_items", None),
                    exclude={comp}, family=family, avoid=avoid,
                )
                out.append(Violation(
                    "quota_adjacent_repeat", f"{ta}/{tb}.{level}",
                    f"adjacent topics both render {comp!r}"
                    + (f"; legal alternatives: {sorted(alts)[:5]}" if alts
                       else f"; NO other component carries shape "
                            f"{_unit_shape(unit, cb)!r} at {level} within capacity"),
                    kit_gap=not alts,
                ))

    # 2. VERTICAL VARIETY — the superset STEP must look like a step.
    for tid, units, claims in topics:
        l1 = {u.component for u in (units.get("L1") or [])}
        l2 = {u.component for u in (units.get("L2") or [])}
        for comp in sorted(l1 & l2):
            unit = next(u for u in units["L2"] if u.component == comp)
            alts = legal_alternatives(
                _unit_shape(unit, claims), "L2",
                getattr(unit, "rendered_items", None), exclude={comp},
                family=family, avoid=avoid,
            )
            out.append(Violation(
                "quota_vertical_repeat", f"{tid}.L1/L2",
                f"L1 and L2 both render {comp!r} — the superset step reads identical"
                + (f"; legal alternatives: {sorted(alts)[:5]}" if alts
                   else "; NO legal alternative at L2"),
                kit_gap=not alts,
            ))

    # 2b. FIT QUALITY — the two fields the library declares on all 37 entries
    # and nothing enforced on this path: `capacity` (a 9-item claim does not go
    # in a 3-slot component) and `info_depths` (the tag-wall-at-L1 defect).
    #
    # These live HERE, not in solver.schema.validate, on purpose. That boundary
    # returns AssembleDefects — a hard refusal — and the kit measurably cannot
    # satisfy them everywhere: `comparison` and `relationship` have NO component
    # legal at L1 at all. Refusing there would make correct decks unbuildable,
    # so the same alternative-exists test the adjacency rule uses decides
    # whether a breach is the agent's or the library's.
    for tid, units, claims in topics:
        for level in LEVELS:
            for idx, unit in enumerate(units.get(level) or []):
                comp = _component(unit.component)
                depths = list(getattr(comp, "info_depths", ()) or ())
                shape = _unit_shape(unit, claims)
                n = getattr(unit, "rendered_items", None)
                alts = legal_alternatives(shape, level, n, exclude={unit.component},
                                          family=family, avoid=avoid)

                # 2c. READER FORM. The avoid list governs FORM and never
                # content (``types.READER_FORM_RULE``): a block whose component
                # the reader's envelope rules out moves to another component,
                # and if the kit has none it is reported as a gap — the content
                # ships either way. Nothing read this list before: measured on
                # the reference deck, 5 of 64 blocks broke it and every gate
                # stayed silent, because the envelope speaks engine-A module
                # names and the deck is built from kit component ids.
                if unit.component in banned:
                    # A block CODE placed (a whole gathered table) is one the
                    # agent has no index for and cannot move. Blocking on it
                    # would refuse the save with no move available — the F5
                    # deadlock, in a new rule. It is a gap in the kit: for a
                    # reader who avoids tables AND `compare`, no component
                    # carries a whole table at all. workflow/tables reports the
                    # same gap in the reader's own words; this keeps the save
                    # possible. Verified: t1.L3 with avoid [compare, table]
                    # produced a blocking breach whose "alternatives" (chart,
                    # matrix, ...) cannot hold a table either.
                    frozen = (tid, level, idx) in placed
                    out.append(Violation(
                        "quota_avoided_module", f"{tid}.{level}",
                        f"{unit.component!r} is module "
                        f"{_module(unit.component)!r}, which this reader avoids"
                        + ("; the block is code-placed (a whole gathered table) "
                           "and the kit has no form this reader accepts for it — "
                           "the data ships anyway" if frozen
                           else f"; legal here: {sorted(alts)[:5]}" if alts
                           else f"; NO component the reader accepts carries shape "
                                f"{shape!r} at {level} with {n or 1} item(s)"),
                        kit_gap=frozen or not alts,
                    ))

                if level not in depths:
                    out.append(Violation(
                        "quota_depth_fit", f"{tid}.{level}",
                        f"{unit.component!r} declares info_depths="
                        f"{depths} and is being used at {level}"
                        + (f"; legal here: {sorted(alts)[:5]}" if alts
                           else f"; NO component carries shape {shape!r} at {level} "
                                "within capacity"),
                        kit_gap=not alts,
                    ))

                # can_hold, not a restated min/max: an unbounded component
                # (dense-table, matrix, tag-wall, two-column-list) holds any
                # count above its min — the solver has always said so, and the
                # quotas used to flag it at its nominal max.
                if n and comp is not None and not comp.can_hold(n):
                    held = (f"{comp.cap_min}+" if comp.unbounded
                            else f"{comp.cap_min}-{comp.cap_max}")
                    out.append(Violation(
                        "quota_capacity", f"{tid}.{level}",
                        f"{unit.component!r} holds {held} items but the claim "
                        f"renders {n}"
                        + (f"; legal here: {sorted(alts)[:5]}" if alts
                           else f"; NO component carries shape {shape!r} at {level} "
                                f"with {n} items"),
                        kit_gap=not alts,
                    ))

    # 3. DENSITY LADDER — a deeper rung must not render LESS (correctness).
    for tid, units, _claims in topics:
        ranks = {}
        for level in LEVELS:
            us = units.get(level) or []
            if us:
                ranks[level] = max(_density(u.component) for u in us)
        seq = [ranks[lv] for lv in LEVELS if lv in ranks]
        if len(seq) >= 2 and any(b < a for a, b in zip(seq, seq[1:])):
            out.append(Violation(
                "quota_density_ladder", f"{tid}",
                f"density falls going deeper: "
                f"{ {lv: r for lv, r in ranks.items()} } (need non-decreasing)",
            ))

    # 4. DECK DISTINCT FLOOR — one deck must not be two components repeated.
    all_units = [u for _t, units, _c in topics for us in units.values() for u in us]
    used = {u.component for u in all_units}
    if len(all_units) >= _DISTINCT_MIN_UNITS:
        floor = min(DECK_DISTINCT_FLOOR, len(all_units) // 3)
        if len(used) < floor:
            out.append(Violation(
                "quota_deck_distinct", "deck",
                f"only {len(used)} distinct components across {len(all_units)} "
                f"units ({sorted(used)}) — floor is {floor}",
            ))
    return out


__all__ = ["DECK_DISTINCT_FLOOR", "DENSITY_RANK", "Violation",
           "check_quotas", "legal_alternatives"]
