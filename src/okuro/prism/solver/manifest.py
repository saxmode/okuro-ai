# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE prism component contract — the one loader over the one file
#   (kit/board/component-manifest.json). Per component: claim-shape fit-scores,
#   capacity, intrinsic col-span range, density cost and class, emphasis
#   variants, info-depths, the agent-facing when/avoid prose, provenance. The
#   solver, the schema boundary, the quotas, the author budget and prism_library
#   all read THIS module; nothing keeps a second copy of any of it.
# index:
#   FIT_FLOOR / Component dataclass / load_manifest / get_component /
#   placeable_families / offered / legal / components_for_shape /
#   library_entries / selection_guide
# AGENT_HEADER_END -->
"""The component contract — one file, one loader, every consumer.

``kit/board/component-manifest.json`` holds every fact about the 37 kit
components: content-schema, claim-shape ``fit`` scores, ``capacity``
(min/typical/max/unbounded), intrinsic ``size`` (min/max cols + height_model
ref), ``density`` (raw base_px + per_item_px) and ``density_class``
(sparse/medium/dense), ``emphasis`` variants, ``info_depths`` and the prose the
agent reasons over (``when_to_use`` / ``avoid_when`` / ``pairs_with``).

Until P2.1 the same contract lived in four places that disagreed: the library
json the agent reasoned over, this manifest, the fit table the schema enforced,
and the quotas' own legality test — plus a Python generator
(``kit/manifest.py``) the committed manifest had already drifted from. The
library menu is now a PROJECTION of this file (:func:`library_entries`), and
``carries`` is DERIVED from ``fit >= FIT_FLOOR`` rather than stored beside it,
so the agent's menu and the validator's menu are the same fact by construction.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

# kit/board/component-manifest.json — the one contract file.
_MANIFEST_JSON = (
    Path(__file__).resolve().parents[1] / "kit" / "board" / "component-manifest.json"
)

#: The one threshold. A fit score at or above it means the component CARRIES
#: the shape: the schema accepts it, the quotas count it, the library lists it.
FIT_FLOOR = 0.5


@dataclass(frozen=True)
class Component:
    id: str
    css: str
    tier: str
    role: str
    fit: dict[str, float]                 # claim_shape -> fit score [0,1]
    cap_min: int
    cap_typical: int
    cap_max: int
    unbounded: bool
    item_noun: str
    min_cols: int
    max_cols: int
    height_model: str
    reflows: bool
    base_px: float                        # raw density cost (W1 units)
    per_item_px: float
    emphasis: tuple[str, ...]
    provenance: bool
    text_bearing: bool
    info_depths: tuple[str, ...] = ()     # L1-L4 rungs the component serves
    density_class: str = "medium"         # sparse | medium | dense
    inline: bool = False                  # a chip placed INSIDE another block
    module: str = ""                      # the engine-A module name, or ""

    def fit_for(self, shape: str) -> float:
        return float(self.fit.get(shape, 0.0))

    @property
    def carries(self) -> tuple[str, ...]:
        """Shapes this component carries — derived from ``fit``, never stored."""
        return tuple(s for s in claim_shapes() if self.fit_for(s) >= FIT_FLOOR)

    def accepts_emphasis(self, e: str) -> bool:
        return e in self.emphasis

    def can_hold(self, items: int) -> bool:
        if items < self.cap_min:
            return False
        return self.unbounded or items <= self.cap_max


def _mk(c: dict[str, Any]) -> Component:
    cap = c.get("capacity", {})
    size = c.get("size", {})
    dens = c.get("density", {})
    schema = c.get("content_schema", {})
    return Component(
        id=c["id"],
        css=c.get("css", ""),
        tier=c.get("tier", ""),
        role=c.get("role", ""),
        fit={k: float(v) for k, v in (c.get("fit") or {}).items()},
        cap_min=int(cap.get("min", 1)),
        cap_typical=int(cap.get("typical", 1)),
        cap_max=int(cap.get("max", 1)),
        unbounded=bool(cap.get("unbounded", False)),
        item_noun=str(cap.get("item_noun", "item")),
        min_cols=int(size.get("min_cols", 4)),
        max_cols=int(size.get("max_cols", 12)),
        height_model=str(size.get("height_model", c["id"])),
        reflows=bool(size.get("reflows", False)),
        base_px=float(dens.get("base_px", 0.0)),
        per_item_px=float(dens.get("per_item_px", 0.0)),
        emphasis=tuple(c.get("emphasis", [])),
        provenance=bool(c.get("provenance", False)),
        text_bearing=bool(schema.get("_text_bearing", False)),
        info_depths=tuple(c.get("info_depths", [])),
        density_class=str(c.get("density_class", "medium")),
        inline=bool(c.get("inline", False)),
        module=str(c.get("module", "")),
    )


@lru_cache(maxsize=1)
def _raw() -> dict[str, Any]:
    return json.loads(_MANIFEST_JSON.read_text())


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Component]:
    """{component_id: Component}, cached and deterministic."""
    return {c["id"]: _mk(c) for c in _raw()["components"]}


def get_component(cid: str) -> Component:
    m = load_manifest()
    if cid not in m:
        raise KeyError(f"unknown component {cid!r}")
    return m[cid]


def claim_shapes() -> list[str]:
    return list(_raw().get("claim_shapes", []))


def emphasis_levels() -> list[str]:
    return list(_raw().get("emphasis", []))


# ── placeability: what the solver can actually seat ──────────────────────────

@lru_cache(maxsize=None)
def placeable_families(cid: str) -> tuple[str, ...]:
    """Grid families in which the solver can seat a lone unit of ``cid``.

    Asked of the solver's own candidate generator, never restated: a component
    is placeable in a family iff ``candidates.expansions`` yields a first row
    for a one-unit plan. That is the whole feasibility question, because any
    plan of placeable units is solvable — each unit can take a row of its own.

    An inline chip is never placeable as a block, whatever its spans say: it is
    painted INSIDE another component and carries no content of its own.
    """
    from okuro.prism.solver.candidates import Placement, expansions
    from okuro.prism.solver.families import load_families
    from okuro.prism.solver.schema import InformationUnit, SlidePlan

    if get_component(cid).inline:
        return ()
    out: list[str] = []
    for name, fam in sorted(load_families().items()):
        probe = SlidePlan("L3", name, [InformationUnit(["probe"], cid, "focal")], [0])
        if expansions(Placement((), 0), probe, fam, True):
            out.append(name)
    return tuple(out)


@lru_cache(maxsize=None)
def avoided_components(avoid_modules: tuple[str, ...]) -> frozenset[str]:
    """Kit component ids ruled out by a reader's ``avoid_modules``.

    The reader's envelope speaks ENGINE-A module names — the closed 17-key
    vocabulary of ``prism.audience.MODULE_AFFINITY``, which is what the 14-axis
    affinity matrix scores. The workflow chooses KIT component ids. Nothing
    translated between the two, so nothing could enforce the list: measured on
    the reference deck, 5 of 64 blocks broke it in silence, and the one partial
    map that existed (``workflow/tables.TABLE_AVERSE``) was a hand-rolled
    frozenset mixing both vocabularies and covering one module.

    The map now lives on the components themselves (``module`` in the contract
    file), so it is one fact in one place, reviewable beside the component it
    describes. A module with no kit component (``checklist``, ``code``,
    ``frequency``) bans nothing — which is correct, and is separately a kit gap.
    An id is accepted directly too: an avoid list may already name one.
    """
    want = {m.strip() for m in avoid_modules if m and m.strip()}
    if not want:
        return frozenset()
    m = load_manifest()
    return frozenset({c.id for c in m.values() if c.module and c.module in want}
                     | (want & set(m)))


def offered() -> list[Component]:
    """The components an agent may CHOOSE: placeable in at least one family.

    The three inline badges (1-2 cols; every family's narrowest span is 3) and
    the inline provenance affordance are not in the offer. Until P2.1 the
    library listed the badges as legal verdict carriers, the quotas counted
    them as alternatives, and the solver could never place them — so a
    single-item verdict at L3 had "alternatives" that deadlocked strict (F5).
    """
    return [c for c in load_manifest().values() if placeable_families(c.id)]


def legal(shape: str, level: str, items: int | None = None, *,
          family: str | None = None, exclude=(), avoid=()) -> list[Component]:
    """THE legality test, best fit first. One place, every consumer.

    Legal means all at once: the component carries the shape (fit >=
    FIT_FLOOR), serves the rung (``info_depths``), holds the items
    (``can_hold``, so an unbounded component holds any count above its min),
    the solver can place it — in ``family`` when one is named, else in any —
    and the READER's avoid list does not rule its form out. An empty ``shape``
    or falsy ``items`` skips that filter.

    ``avoid`` is the reader's ``avoid_modules``, in engine-A module names. It
    belongs HERE rather than at each caller because the same set has to shrink
    three answers at once: what the quotas offer as an alternative, what the
    dry run's repair may move a block to, and what counts as "the kit had
    another option" — the test that decides whether a breach is the agent's
    fault or a KIT GAP. Ruling the form out at one of those and not the others
    is how a repair map comes to suggest a component the reader cannot have.
    """
    banned = avoided_components(tuple(avoid))
    out: list[Component] = []
    for c in offered():
        if c.id in exclude or c.id in banned:
            continue
        if shape and c.fit_for(shape) < FIT_FLOOR:
            continue
        if level not in c.info_depths:
            continue
        if items and not c.can_hold(items):
            continue
        if family and family not in placeable_families(c.id):
            continue
        out.append(c)
    return sorted(out, key=lambda c: (-c.fit_for(shape) if shape else 0.0, c.id))


def components_for_shape(shape: str, min_fit: float = FIT_FLOOR) -> list[Component]:
    """Fit-set for a claim shape: OFFERED components whose fit-score >= min_fit,
    best first (deterministic: fit desc, then id asc). This is the ``component
    in fit-set`` universe the boundary schema validates against — so a
    component the solver cannot place is refused at the boundary, by name,
    instead of surfacing later as "no legal placement"."""
    hits = [c for c in offered() if c.fit_for(shape) >= min_fit]
    return sorted(hits, key=lambda c: (-c.fit_for(shape), c.id))


# ── the agent's view ─────────────────────────────────────────────────────────

def selection_guide() -> str:
    """How to pick a component — the decision helper prism_library serves."""
    return str(_raw().get("selection_guide", ""))


def library_entries() -> list[dict[str, Any]]:
    """The menu prism_library serves the agent, projected from the contract.

    Same keys the agent has always reasoned over. ``carries`` is computed from
    ``fit`` here, which is the whole point: the shapes the agent is TOLD a
    component carries are exactly the shapes the schema will ACCEPT for it.
    Only the offer is listed — a component the solver cannot place is not a
    choice, so it is not on the menu.
    """
    out: list[dict[str, Any]] = []
    for raw in _raw()["components"]:
        c = load_manifest()[raw["id"]]
        if not placeable_families(c.id):
            continue
        cap = raw.get("capacity") or {}
        out.append({
            "id": c.id,
            "name": raw.get("name", c.id),
            "one_liner": raw.get("one_liner", ""),
            "when_to_use": raw.get("when_to_use", ""),
            "avoid_when": raw.get("avoid_when", ""),
            "info_depths": list(c.info_depths),
            "carries": list(c.carries),
            # The reader envelope's vocabulary. prism_deck_author hands the
            # agent prefer_modules/avoid_modules in ENGINE-A names; without
            # this key on the menu the agent cannot tell which entry either
            # list is talking about.
            "module": c.module,
            "capacity": {k: cap[k] for k in ("min", "typical", "max", "item_noun")
                         if k in cap},
            "density": c.density_class,
            "pairs_with": list(raw.get("pairs_with") or []),
            "source_ref": f"component-manifest.json:{c.id}",
        })
    return out


__all__ = [
    "FIT_FLOOR",
    "Component",
    "avoided_components",
    "load_manifest",
    "get_component",
    "claim_shapes",
    "emphasis_levels",
    "components_for_shape",
    "placeable_families",
    "offered",
    "legal",
    "library_entries",
    "selection_guide",
]
