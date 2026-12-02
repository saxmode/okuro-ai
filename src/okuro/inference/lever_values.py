# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Recipe LEVER VALUES at run time (okuro-produce Recipe levers W1-runs,
#          plan 74c10a6a §2d). A Make job may carry ``lever_values {lever_id:
#          value}`` — the ONLY model settings Make may send. They are checked
#          against the PINNED Recipe version's ``levers`` and laid over that
#          version (its ``settings`` for the job's quality, or its graph for a
#          ``graph:`` target) BEFORE any runner reads it, so every backend
#          applies them at the seam it already reads the Recipe from:
#          values_for (ComfyUI), runner kwargs (Python),
#          request body (llama). Also builds ``meta.run.levers``.
# index:
#   class LeverError
#   def declared          (the version's curated levers; [] when it has none)
#   def parse_target      ("slot:steps" -> ("slot", "steps"))
#   def validate          (lever_values vs the pinned version -> normalised values)
#   def overlay           (Recipe + lever_values + quality -> (effective Recipe, levers record))
#   def unapplied         (Recipe settings a runner has no place for -> recorded, never dropped)
# AGENT_HEADER_END -->
"""Lever values: validated against the pinned Recipe version, applied by overlay.

**Seam with W1-data.** The ``levers`` group of a Recipe version (and its
write-time validator in ``ai_models.recipes``) is built by the parallel
W1-data package. This module only READS a version's ``levers`` — whatever
store row or dict carries it — and refuses ``lever_values`` for a version that
declares none. Lever shape read here (plan §2c): ``id``, ``targets`` (ParamSpec
paths), ``values`` (``{min, max, step}`` or ``{options: [...]}`` or a list of
options), ``kind`` (only ``setting`` is applied by runners in W1; ``prompt`` /
``negative`` / ``component`` levers are refused, never silently dropped),
default (never stored by W1-data: read from the version's settings / graph at
the first target, else the harvested row's default).

**Target paths** (ParamSpec ``path``) and where each lands:

| path | runner | lands in |
|---|---|---|
| ``slot:<input_map slot>`` | comfy-graph | ``settings[q][slot]`` -> values_for -> apply_plan |
| ``graph:<node>.<input>`` | comfy-graph | the version's graph node input itself |
| ``runner:<kwarg>`` | python · llama | ``settings[q][kwarg]`` -> the runner's kwargs |
| ``body:<field>`` | llama (HTTP) | ``settings[q][field]`` -> the request body |
| ``setting:<name>`` | runtime-http | ``settings[q][name]`` -> the request's ``{{setting.<name>}}`` |
"""

from __future__ import annotations

import copy
from typing import Any, Optional

#: Target path kinds runners apply, per Recipe runner family.
_KINDS_BY_RUNNER = {
    "comfy-graph": ("slot", "graph"),
    "python": ("runner",),
    "llama": ("runner", "body"),
    "runtime-http": ("setting",),
}
#: Lever kinds a runner applies in W1 (others need W3/W4 machinery).
APPLIED_LEVER_KINDS = ("setting",)


class LeverError(ValueError):
    """lever_values the pinned Recipe version cannot take."""


def declared(recipe: Optional[dict]) -> list[dict]:
    """The version's curated levers (W1-data ``levers`` group); [] = none."""
    levers = (recipe or {}).get("levers") or []
    if isinstance(levers, dict):           # tolerate {id: lever}
        levers = [{"id": k, **(v or {})} for k, v in levers.items()]
    return [lv for lv in levers if isinstance(lv, dict) and lv.get("id")]


def parse_target(path: str) -> tuple[str, str]:
    kind, sep, rest = str(path or "").partition(":")
    if not sep or not rest:
        raise LeverError(f"lever target {path!r} is not '<kind>:<name>'")
    return kind, rest


def _request_settings(recipe: dict) -> set:
    """runtime-http: the settings its request template(s) read
    (``{{setting.<name>}}``) — the run's mode view's request, else every
    mode's."""
    from okuro.inference.runtime_http import placeholders_of

    reqs = [recipe["request"]] if recipe.get("request") else \
        [e.get("request") for e in (recipe.get("requests") or {}).values()]
    return {n[len("setting."):] for r in reqs for n in placeholders_of(r or {})
            if n.startswith("setting.")}


def _runner_family(recipe: dict) -> str:
    runner = str(recipe.get("runner") or "")
    return "comfy-builder" if runner.startswith("comfy-builder") else runner


def _rid(recipe: dict) -> str:
    return f"{recipe.get('id')} v{recipe.get('version')}"


def _check_value(lever: dict, value: Any) -> Any:
    spec = lever.get("values")
    options = None
    if isinstance(spec, list):
        options = spec
    elif isinstance(spec, dict) and isinstance(spec.get("options"), list):
        options = spec["options"]
    if options is not None:
        if value not in options:
            raise LeverError(f"lever {lever['id']!r}: {value!r} is not one of {options}")
        return value
    if isinstance(spec, dict) and ("min" in spec or "max" in spec):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise LeverError(f"lever {lever['id']!r} takes a number, not {value!r}")
        lo, hi = spec.get("min"), spec.get("max")
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            raise LeverError(f"lever {lever['id']!r}: {value} is outside {lo}..{hi}")
        if isinstance(lo, int) and isinstance(hi, int) and isinstance(spec.get("step", 1), int) \
                and float(value).is_integer():
            return int(value)
        return value
    if isinstance(spec, dict) and spec.get("type") == "bool":
        if not isinstance(value, bool):
            raise LeverError(f"lever {lever['id']!r} takes true/false, not {value!r}")
    return value


def validate(recipe: Optional[dict], lever_values: Optional[dict]) -> dict:
    """``lever_values`` checked against the pinned version -> the values to apply.

    Refuses: a version with no levers, an unknown lever id, a value outside the
    lever's safe values, a lever kind runners do not apply, a target the
    version's runner cannot reach (a ``slot:`` not in its input map, a
    ``graph:`` node not in its graph, a ``body:`` on a Python runner)."""
    values = dict(lever_values or {})
    if not values:
        return {}
    if not isinstance(recipe, dict):
        raise LeverError("lever values need a pinned Recipe version")
    levers = {lv["id"]: lv for lv in declared(recipe)}
    if not levers:
        raise LeverError(f"{_rid(recipe)} declares no levers")
    family = _runner_family(recipe)
    kinds = _KINDS_BY_RUNNER.get(family, ())
    graph = recipe.get("graph") or {}
    input_map = recipe.get("input_map") or {}
    out: dict = {}
    for lid, value in values.items():
        lever = levers.get(lid)
        if lever is None:
            raise LeverError(f"{_rid(recipe)} has no lever {lid!r} "
                             f"(it has: {', '.join(sorted(levers))})")
        kind = lever.get("kind") or "setting"
        if kind not in APPLIED_LEVER_KINDS:
            raise LeverError(f"lever {lid!r} is a {kind} lever — runners apply only "
                             f"{', '.join(APPLIED_LEVER_KINDS)} levers today")
        targets = lever.get("targets") or []
        if not targets:
            raise LeverError(f"lever {lid!r} has no targets")
        for t in targets:
            tk, name = parse_target(t)
            if tk not in kinds:
                raise LeverError(f"lever {lid!r} target {t!r} cannot be applied by a "
                                 f"{family or 'unknown'} runner")
            if tk == "slot" and name not in input_map:
                raise LeverError(f"lever {lid!r} target {t!r}: no such slot in the input map")
            if tk == "graph":
                node, _, field = name.partition(".")
                if node not in graph or not field:
                    raise LeverError(f"lever {lid!r} target {t!r}: no such graph node input")
            if tk == "setting" and name not in _request_settings(recipe):
                raise LeverError(f"lever {lid!r} target {t!r}: no request of this version "
                                 f"reads {{{{setting.{name}}}}}")
        out[lid] = _check_value(lever, value)
    return out


def _current(recipe: dict, settings: dict, target: str) -> Any:
    tk, name = parse_target(target)
    if tk == "graph":
        node, _, field = name.partition(".")
        return ((recipe.get("graph") or {}).get(node) or {}).get("inputs", {}).get(field)
    if name in settings:
        return settings[name]
    if tk == "slot":
        from okuro.inference.recipe_graph import _graph_value

        return _graph_value(recipe, name)
    return None


def overlay(recipe: Optional[dict], lever_values: Optional[dict], quality: str
            ) -> tuple[Optional[dict], dict]:
    """``(effective_recipe, levers_record)``.

    The effective Recipe is a deep copy with every lever value written into
    ``settings[quality]`` (slot / runner / body targets) or into its graph
    (``graph:`` targets, also added to the copy's input map as a synthetic
    ``graph:<node>.<input>`` slot so the run record reads them back from the
    SUBMITTED graph). The stored version is never touched.

    ``levers_record`` = ``meta.run.levers``: EVERY declared lever of the version
    with ``{value, default, changed}`` (untouched ones at their default)."""
    if recipe is None:
        if lever_values:
            raise LeverError("lever values need a pinned Recipe version")
        return None, {}
    values = validate(recipe, lever_values)
    levers = declared(recipe)
    if not levers:
        return recipe, {}
    q = "best" if quality == "best" else "quick"
    rec = copy.deepcopy(recipe)
    settings_all = rec.setdefault("settings", {}) or {}
    rec["settings"] = settings_all
    s = settings_all.setdefault(q, {})
    record: dict = {}
    for lv in levers:
        targets = lv.get("targets") or []
        default = _current(recipe, dict(((recipe.get("settings") or {}).get(q) or {})),
                           targets[0]) if targets else None
        if default is None and targets:
            # W1-data never stores a lever default: the harvested row's default
            default = next((r.get("default") for r in recipe.get("harvest") or []
                            if isinstance(r, dict) and r.get("path") == targets[0]), None)
        if default is None:
            default = lv.get("default")
        changed = lv["id"] in values
        value = values[lv["id"]] if changed else default
        record[lv["id"]] = {"value": value, "default": default,
                            "changed": bool(changed and value != default)}
        if not changed:
            continue
        for t in targets:
            tk, name = parse_target(t)
            if tk == "graph":
                node, _, field = name.partition(".")
                rec["graph"][node].setdefault("inputs", {})[field] = value
                rec.setdefault("input_map", {})[f"graph:{name}"] = [node, field]
            else:
                s[name] = value
    return rec, record


#: Settings a comfy-graph run consumes without a slot of the same name.
_GRAPH_RENAMES = {"sampler_name": "sampler", "count": "batch_size"}
_GRAPH_NO_SLOT_NEEDED = ("batch_size",)    # apply_plan sizes Empty*Latent* itself


def unapplied(recipe: Optional[dict], quality: str,
              applies: Optional[tuple] = None) -> list[str]:
    """Recipe ``settings[quality]`` keys the runner has no place for.

    comfy-graph: a setting whose slot (after values_for's renames: seconds ->
    frames, sampler_name -> sampler, count -> batch_size) is not in the input
    map. Any other runner: a setting not in ``applies`` (the runner's declared
    applied kwargs/body fields). Recorded in ``meta.run.unapplied`` so a
    setting that never reached the backend is visible, not silently lost."""
    if not recipe:
        return []
    q = "best" if quality == "best" else "quick"
    s = ((recipe.get("settings") or {}).get(q) or {})
    if _runner_family(recipe) == "runtime-http":
        # timeout_s is the runner's own; any other setting no request reads
        used = _request_settings(recipe) | {"timeout_s"}
        return sorted(k for k in s if k not in used)
    if _runner_family(recipe) == "comfy-graph":
        imap = recipe.get("input_map") or {}
        out = []
        for k in s:
            slot = "frames" if k == "seconds" else _GRAPH_RENAMES.get(k, k)
            if slot in _GRAPH_NO_SLOT_NEEDED or slot in imap:
                continue
            out.append(k)
        return sorted(out)
    if applies is None:
        return []
    return sorted(k for k in s if k not in applies)


__all__ = ["LeverError", "APPLIED_LEVER_KINDS", "declared", "parse_target", "validate",
           "overlay", "unapplied"]
