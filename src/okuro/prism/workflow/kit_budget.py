# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: prism workflow — tell the AUTHOR what the component kit can actually
#   carry at each rung, computed from the library rather than restated.
# index: shape_budget | budget_prose | unrenderable
# AGENT_HEADER_END -->
"""What the kit can carry, per shape, per rung.

The author writes blocks with a shape and an item count, and has never known
what the component library can render. Measured on a real deck, that produces
blocks nothing can carry:

    comparison @ L1              0 components
    relationship @ L1            0
    set @ L1 with 6+ items       0 (persona-row/story-grid cap at 4)
    sequence @ L1 with 10 items  0 (phase-row caps at 7)

The quota layer reports those as KIT GAPS, correctly — the agent choosing the
component had no legal option. But the defect is upstream of the choice: a
block was written that the rung cannot express. Fixing the choice is
impossible; fixing the WRITING is not.

So the budget is computed here from the component contract (solver/manifest.py)
and injected into the author prompt. Computed, never restated: a hand-written
copy of the library's constraints is wrong the day the library changes, and this
file's entire reason for existing is that a constraint nobody propagated caused
the defect.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Optional

#: Rungs the author writes slides for. L4 is a DocView with no component grid.
AUTHOR_LEVELS = ("L1", "L2", "L3")

#: How many blocks a level may carry. Measured, not chosen: every composed cell
#: in the deck store (203 cells, 14 decks, 2026-09-23) rendered over the shipped
#: kit and compared against the 900px stage —
#:
#:     blocks   n    fit the stage
#:        1    23        100%      (all of them at the 900px min-height floor)
#:        2    60         77%
#:        3    28         25%
#:        4    39          5%
#:        5    26          4%
#:        6    12          0%
#:        7    11          0%
#:        8     4          0%
#:
#: The ceiling is the last count with a counterexample. At 6 blocks and above
#: there is not one fitting cell in the store, so a level written that way cannot
#: be rescued by any component choice downstream and the re-author loop refuses
#: it without rendering anything.
LEVEL_BLOCK_CEILING = 5
#: Where levels actually fit. Guidance, not a gate — 2 blocks fit 77% of the time
#: and 3 only 25%, so a level past this is likely to be refused at save even
#: though it is under the ceiling.
LEVEL_BLOCK_TARGET = 2


@lru_cache(maxsize=1)
def _entries() -> tuple[dict, ...]:
    from okuro.prism.solver.manifest import library_entries

    return tuple(library_entries())


def shape_budget(level: str, shape: str) -> Optional[tuple[int, int]]:
    """``(min_items, max_items)`` this rung can render for this shape.

    ``None`` when the kit has NO component for the pair — the author must not
    write that shape at that rung at all.
    """
    lo: Optional[int] = None
    hi: Optional[int] = None
    for c in _entries():
        if shape not in (c.get("carries") or []):
            continue
        if level not in (c.get("info_depths") or []):
            continue
        cap = c.get("capacity") or {}
        cmin, cmax = cap.get("min"), cap.get("max")
        if cmin is None or cmax is None:
            continue
        lo = cmin if lo is None else min(lo, cmin)
        hi = cmax if hi is None else max(hi, cmax)
    return None if lo is None else (lo, hi or lo)


def unrenderable(level: str, shape: str, items: int) -> bool:
    """True when nothing in the kit can carry this block as written — the
    contract's own legality test, so an unbounded component's count is judged
    the way the solver judges it."""
    from okuro.prism.solver.manifest import legal

    return not shape or not legal(shape, level, max(1, items))


def budget_prose(shapes: tuple[str, ...]) -> str:
    """The budget as prompt text — per rung, what each shape may carry.

    Deliberately phrased as what the AUTHOR may write, not as component names:
    component choice is the agent's job downstream, and naming components here
    would pull that decision into the writing stage.
    """
    lines: list[str] = []
    for level in AUTHOR_LEVELS:
        allowed: list[str] = []
        banned: list[str] = []
        for shape in shapes:
            b = shape_budget(level, shape)
            if b is None:
                banned.append(shape)
            else:
                lo, hi = b
                allowed.append(f"{shape} {lo}-{hi}" if lo != hi else f"{shape} {lo}")
        line = f"- {level}: " + ", ".join(allowed)
        if banned:
            line += (f". NOT AVAILABLE at {level}: {', '.join(banned)} — "
                     f"express that material at a deeper rung, or reframe it "
                     f"into a shape this rung has.")
        lines.append(line)
    lines.append(block_budget_prose())
    return "\n".join(lines)


def block_budget_prose() -> str:
    """How many blocks a level may hold — the SIZE budget beside the shape one.

    Same defect, one layer out. The shape budget stopped the author writing a
    block the rung cannot express; nothing stopped it writing a LEVEL the stage
    cannot show. Measured across the whole deck store, 61% of composed cells are
    taller than the 900px slide and the excess is cut off, and block count is the
    one input the author controls that moves it.
    """
    return (
        f"\nHOW MUCH A LEVEL HOLDS. Every level is ONE slide, 1600x900, and a "
        f"slide that does not fit is cut off — there is no scrolling and no "
        f"smaller type. Measured over every deck built so far: a level of "
        f"{LEVEL_BLOCK_TARGET} blocks fits about three quarters of the time, 3 "
        f"blocks a quarter, 4 or 5 almost never, and {LEVEL_BLOCK_CEILING + 1} or "
        f"more has never once fitted. Write {LEVEL_BLOCK_TARGET}-3 blocks per "
        f"level; {LEVEL_BLOCK_CEILING} is the hard ceiling and a level over it is "
        f"sent back. Long text and high item counts cost the same height as an "
        f"extra block, so a deeper level goes deeper by carrying MORE SPECIFIC "
        f"facts in the same few blocks, not by adding blocks. Material that will "
        f"not fit belongs in L4, which is a reading page with no height limit."
    )


__all__ = ["AUTHOR_LEVELS", "LEVEL_BLOCK_CEILING", "LEVEL_BLOCK_TARGET",
           "block_budget_prose", "budget_prose", "shape_budget", "unrenderable"]
