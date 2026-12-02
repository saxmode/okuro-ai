# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The lever PROOF sweep's runs (Recipe levers W2 package 2.3, plan
#          74c10a6a §3 step 3, owner decision D4 = A): for a Recipe version
#          with curated levers (effect.status "selected"), one Quick run per
#          lever at a value BELOW and ABOVE its default plus ONE shared
#          default run, on 2 inputs x 1 seed, pinned to that version with
#          lever_values. Caps: Quick only (never Best), at most 4 levers x 2
#          inputs; levers beyond the 4 the research ranked first (list order)
#          are named in `not_swept`. Every item carries `sweep` {lever, term,
#          position, value} so the review aid groups the results per lever.
#          Positions are unique per lever (low · mid · high: a default on a
#          range end gives the far end + the MIDDLE, not two "low"s). The
#          default run is never the first run on its input: the first run on
#          an input warms the cache (start picture upload + encode) and the
#          review aid leaves it out of the cost, so an off-default run takes
#          that slot (a different one per input) and the default is timed.
# index: MAX_LEVERS / MAX_INPUTS / SWEEP_STATUSES · SweepError · off_default ·
#        pick_levers · plan_sweep
# AGENT_HEADER_END -->
"""Lever sweep items for a ``test_batch`` job.

One item per (input, lever, off-default value) plus one default item per
input — the default run is the SAME run for every lever (same pinned version,
input and seed, no lever_values), so it is made once and shared::

    {"recipe_id", "version", "seed", "quality": "quick", "words", "image"?,
     "lever_values": {"<lever id>": <value>}?,        # absent on the default run
     "sweep": {"lever": "<id>" | None, "term": "...", "position":
               "low" | "mid" | "default" | "high", "value": <value>}}

Runs: inputs x (1 + 2 x levers) <= 2 x 9 = 18 (a toggle lever has one
off-default value, so fewer). Order per input: one off-default run (the
cache warm-up, rotated per input), the default run, the rest.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

#: owner decision D4 = A: Quick only, <= 4 levers x 2 inputs x 1 seed
MAX_LEVERS = 4
MAX_INPUTS = 2
QUALITY = "quick"
#: levers a sweep proves — research picked them, nothing measured them yet
SWEEP_STATUSES = ("selected",)


class SweepError(ValueError):
    """A sweep that cannot be planned (no levers, Best asked, no input …)."""


def _harvest_row(recipe: dict, lever: dict) -> dict:
    target = (lever.get("targets") or [None])[0]
    for r in recipe.get("harvest") or []:
        if r.get("path") == target:
            return r
    return {}


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def off_default(lever: dict, default: Any, row: Optional[dict] = None) -> list[tuple[str, Any]]:
    """The two values a sweep tries besides ``default`` — ``[(position,
    value)]`` ordered low → high. Numbers: the ends of the lever's safe
    range; when the default sits ON an end, that end is replaced by the
    middle between the default and the other end (still two off values).
    Choices: the first and last option that are not the default. A toggle:
    its other state (one value). Nothing to try -> []."""
    row = row or {}
    vals = lever.get("values")
    is_int = row.get("type") == "int" or (
        isinstance(vals, dict) and all(isinstance(vals.get(k), int) for k in ("min", "max")
                                       if vals.get(k) is not None)
        and isinstance(default, int))
    if isinstance(vals, dict) and "options" in vals:
        vals = list(vals.get("options") or [])
    if row.get("type") == "bool" or isinstance(default, bool):
        return [("high" if default is False else "low", not bool(default))] \
            if isinstance(default, bool) else []
    if isinstance(vals, dict):                         # {min, max, step}
        lo, hi = vals.get("min", row.get("min")), vals.get("max", row.get("max"))
        if not (_num(lo) and _num(hi) and _num(default)) or lo >= hi:
            return []

        def mid(a, b):
            m = (a + b) / 2
            step = vals.get("step") or row.get("step")
            if _num(step) and step > 0:
                m = a + round((m - a) / step) * step
            if is_int:
                m = int(round(m))
            return m

        if default <= lo:
            pair = [mid(default, hi), hi]
        elif default >= hi:
            pair = [lo, mid(lo, default)]
        else:
            pair = [lo, hi]
        pair = [p for p in dict.fromkeys(pair) if p != default]
        return _label([("low" if p < default else "high", p) for p in sorted(pair)], default)
    if isinstance(vals, list):
        if vals and all(_num(v) for v in vals) and _num(default):
            below = [v for v in vals if v < default]
            above = [v for v in vals if v > default]
            if below and above:
                return [("low", min(below)), ("high", max(above))]
            others = sorted(below or above)
            if len(others) >= 2:
                pick = [others[0], others[-1]]
            else:
                pick = others
            return _label([("low" if v < default else "high", v) for v in pick], default)
        others = [v for v in vals if v != default]
        if not others:
            return []
        pick = [others[0]] + ([others[-1]] if len(others) > 1 else [])
        return [("low", pick[0])] + ([("high", pick[1])] if len(pick) > 1 else [])
    return []


def _label(offs: list[tuple[str, Any]], default: Any) -> list[tuple[str, Any]]:
    """Two off values on the SAME side of the default: the nearer one is
    ``mid`` — a position names one value per lever."""
    if len(offs) == 2 and offs[0][0] == offs[1][0] and _num(default):
        near = min((v for _p, v in offs), key=lambda v: abs(v - default))
        return [("mid" if v == near else p, v) for p, v in offs]
    return offs


def pick_levers(recipe: dict, wanted: Optional[Iterable[str]] = None
                ) -> tuple[list[dict], list[dict]]:
    """``(levers to sweep, not swept [{id, reason}])``. Order = the
    research's rank (the version's ``levers`` list order). Only levers whose
    effect status is ``selected`` are swept; the first MAX_LEVERS of those
    win, the rest are named."""
    levers = [lv for lv in (recipe.get("levers") or []) if isinstance(lv, dict) and lv.get("id")]
    want = [w for w in (wanted or []) if w]
    known = {lv["id"] for lv in levers}
    missing = [w for w in want if w not in known]
    if missing:
        raise SweepError(f"{recipe.get('id')} v{recipe.get('version')} has no lever(s) "
                         f"{', '.join(missing)} (has: {', '.join(sorted(known)) or 'none'})")
    take, skipped = [], []
    for lv in levers:
        status = str((lv.get("effect") or {}).get("status") or "selected")
        if want and lv["id"] not in want:
            skipped.append({"id": lv["id"], "reason": "not asked for"})
        elif status not in SWEEP_STATUSES:
            skipped.append({"id": lv["id"], "reason": f"status {status} (only selected "
                                                      f"levers are swept)"})
        elif (lv.get("kind") or "setting") != "setting":
            skipped.append({"id": lv["id"], "reason": f"kind {lv.get('kind')} — runners apply "
                                                      f"setting levers only"})
        elif len(take) >= MAX_LEVERS:
            skipped.append({"id": lv["id"], "reason": f"over the cap of {MAX_LEVERS} levers per "
                                                      f"sweep (research rank "
                                                      f"{levers.index(lv) + 1})"})
        else:
            take.append(lv)
    return take, skipped


def plan_sweep(recipe: dict, inputs: list[dict], seed: int, *,
               quality: str = QUALITY, wanted: Optional[Iterable[str]] = None,
               defaults: Optional[Callable[[dict, dict], dict]] = None) -> dict:
    """The sweep of one Recipe version: ``{"items", "levers", "not_swept",
    "inputs_used", "inputs_not_used"}``. ``inputs`` = ``[{"words", "image"?,
    "reference"?}]`` (the test set's, start pictures already Made assets);
    the first MAX_INPUTS are used."""
    if quality != QUALITY:
        raise SweepError("a lever sweep runs Quick only (owner decision D4) — never Best")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise SweepError("a sweep needs one integer seed")
    if not inputs:
        raise SweepError("a sweep needs at least one input")
    if not recipe.get("levers"):
        raise SweepError(f"{recipe.get('id')} v{recipe.get('version')} has no levers — "
                         f"the research step writes them first")
    if defaults is None:
        from okuro.ai_models.levers.validate import lever_defaults as defaults
    take, skipped = pick_levers(recipe, wanted)
    plans = []
    for lv in take:
        default = (defaults(lv, recipe) or {}).get(quality)
        offs = off_default(lv, default, _harvest_row(recipe, lv))
        if not offs:
            skipped.append({"id": lv["id"], "reason": f"no value to try besides the default "
                                                      f"{default!r}"})
            continue
        plans.append({"id": lv["id"], "term": lv.get("term") or "", "default": default,
                      "values": [{"position": p, "value": v} for p, v in offs]})
    if not plans:
        raise SweepError("no lever to sweep: " + "; ".join(f"{s['id']}: {s['reason']}"
                                                           for s in skipped))
    used = inputs[:MAX_INPUTS]
    base = {"recipe_id": recipe["id"], "version": int(recipe["version"]), "seed": int(seed),
            "quality": quality}
    items = []
    for n, inp in enumerate(used):
        it = {k: inp[k] for k in ("words", "image", "end_image", "reference") if inp.get(k)}
        offs = [{**base, **it, "lever_values": {p["id"]: v["value"]},
                 "sweep": {"lever": p["id"], "term": p["term"], "position": v["position"],
                           "value": v["value"], "default": p["default"]}}
                for p in plans for v in p["values"]]
        warm = offs.pop(n % len(offs))       # the cache warm-up slot, rotated per input
        items += [warm, {**base, **it, "sweep": {"lever": None, "term": "",
                                                 "position": "default", "value": None}}, *offs]
    return {"items": items, "levers": plans, "not_swept": skipped,
            "inputs_used": len(used), "inputs_not_used": max(0, len(inputs) - len(used))}


__all__ = ["MAX_INPUTS", "MAX_LEVERS", "QUALITY", "SWEEP_STATUSES", "SweepError",
           "off_default", "pick_levers", "plan_sweep"]
