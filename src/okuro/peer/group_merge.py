# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE group-merge policy — how several people's firewalled profiles
#   become one audience. Owned by people; prism re-exports it.
# index:
#   def slider_signal
#   def aggregate_members
#   def group_policy
#   def merge_confidence
#   def merge_constraints
#   def merge_topic_interests
#   def merge_projections
# AGENT_HEADER_END -->
"""Group merge — one module, one policy, for every consumer.

``aggregate_members`` and ``group_policy`` used to live in prism/audience.py,
and people imported them BACKWARDS (target_groups.resolve_audience reached
into the renderer for the rule that defines an audience). Merging readers is
knowledge about readers, so it lives here now; prism/audience.py keeps a
re-export so engine A and compiler/profile.py run exactly the code they ran.

Everything below works on FIREWALLED projections (``cognitive_profile_for_llm``
output). Nothing here reads the store.
"""

from __future__ import annotations

from typing import Any

from okuro.peer.cognitive_profile import PRIOR_CONFIDENCE_THRESHOLD


def _is_prior(rated: Any, axis: str) -> bool:
    """True when ``rated`` (a member's ``slider_confidence``) calls ``axis`` a prior.

    Below the threshold — after decay, which the firewall already applied — a
    value is a role seed or a manufactured neutral, not something the person
    said. NO rating is not a prior: the firewall leaves legacy user-set values
    unrated on purpose, and format_sliders_for_prompt reads them the same way.
    """
    rating = rated.get(axis) if isinstance(rated, dict) else None
    return (isinstance(rating, (int, float)) and not isinstance(rating, bool)
            and rating < PRIOR_CONFIDENCE_THRESHOLD)


def slider_signal(value: Any) -> float:
    """Project a 1-5 slider to a signed deviation in [-1, 1] (3 → 0, 5 → +1).

    Same pole convention as prism.audience._signal: value 5 = the RIGHT label.
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    v = max(1.0, min(5.0, v))
    return (v - 3.0) / 2.0


# How each axis aggregates across a group. Anything unlisted takes the mean —
# a neutral default for axes where no member is harmed by the middle.
#
#   MIN  — the least-capable member sets the floor, because overshooting LOSES
#          that reader entirely and undershooting costs the others almost
#          nothing (Pareto-safe: a gist + an icon array is still readable to
#          the numerate).
#   POLE — a genuinely bimodal group gets BOTH treatments, not their average;
#          the mean of "why" and "how" is a document that serves neither.
_AGGREGATE_MIN = ("jargon", "density", "numeracy", "graph_literacy")
_AGGREGATE_POLE = ("construal", "regulatory_focus")


def aggregate_members(
    vecs: list[dict[str, Any]] | None,
    usages: list[dict[str, str]] | None = None,
    confidences: list[dict[str, float]] | None = None,
) -> dict[str, Any]:
    """THE group-aggregation policy. One rule set, three former call sites.

    Three incompatible policies shipped simultaneously and which one applied
    depended on the entry point:

      * target_groups.resolve_audience  — MEAN of every axis
      * prism.audience.group_policy     — MIN + pole detection, with a
                                          docstring stating the mean is wrong
      * prism.composer.resolve_audience_layout — picked the single min-jargon
                                          MEMBER and used that member's WHOLE
                                          vector, a third semantics again

    Returns ``{"sliders": {...}, "policy": {...}}``:

      ``sliders`` — a merged vector, ALWAYS a dict. The return type is load-
        bearing: four consumers read ``resolve_audience()["sliders"]`` as a
        vector (handover/registry, prism/personas, and two sites in
        target_groups), so this shape cannot become the categorical knobs.
      ``policy``  — the categorical knobs (floors, dual/split flags). ``{}``
        for fewer than two profiled members, preserving group_policy's
        "not a group" contract exactly.

    A value a person marked ``required`` NEVER FLOORS. ``usages`` is the
    parallel list of their per-value declarations
    (``cognitive.value_usage``): one person saying "expert vocabulary is not
    a preference, it is a requirement" must survive the merge instead of
    being quietly lowered to the group's weakest member.

    That rule is about the PER-VALUE annotation, NOT the axis-level ``usage``
    in the registry — the registry says what a consumer must do with an axis
    in general and nothing about how a group merges. Conflating them makes
    ``jargon`` (axis-level "required") skip the very floor that protects the
    least-technical reader.

    A required value ABOVE the group floor is a genuine conflict — one
    reader needs what another cannot follow. It is surfaced in
    ``policy["usage_conflicts"]`` rather than silently resolved, because the
    honest answers are "split the audience" or "refuse", and neither is this
    function's call to make.

    A PRIOR NEVER FLOORS EITHER. ``confidences`` is the parallel list of each
    member's ``slider_confidence``. On a MIN axis a value rated below
    PRIOR_CONFIDENCE_THRESHOLD stays out of the floor whenever any member is
    measured there — one unprofiled member would otherwise drag the whole group
    to its role default, which is "absence is neutrality" at exactly the place
    groups render. With no measured member on the axis the prior floor stands,
    and merge_confidence still labels it a prior. Without ``confidences`` every
    value counts, as it always did.
    """
    rated_in = list(confidences or [])
    kept = [(v, rated_in[i] if i < len(rated_in) and isinstance(rated_in[i], dict) else {})
            for i, v in enumerate(vecs or []) if isinstance(v, dict) and v]
    vecs = [v for v, _ in kept]
    if not vecs:
        return {"sliders": {}, "policy": {}}
    usages = list(usages or [])

    axes: dict[str, list[float]] = {}
    # {axis: [values from members measured on it]} — what a MIN floor may use.
    measured: dict[str, list[float]] = {}
    # {axis: [values its owner declared non-negotiable]}
    required: dict[str, list[float]] = {}
    for i, (vec, rated) in enumerate(kept):
        declared = usages[i] if i < len(usages) and isinstance(usages[i], dict) else {}
        for axis, value in vec.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                axes.setdefault(axis, []).append(float(value))
                if not _is_prior(rated, axis):
                    measured.setdefault(axis, []).append(float(value))
                if declared.get(axis) == "required":
                    required.setdefault(axis, []).append(float(value))

    merged: dict[str, int] = {}
    conflicts: list[str] = []
    for axis, values in axes.items():
        if axis in _AGGREGATE_MIN:
            floor = min(measured.get(axis) or values)
            must_hold = max(required.get(axis) or [floor])
            if must_hold > floor:
                conflicts.append(axis)
            merged[axis] = int(round(max(floor, must_hold)))
        elif axis in _AGGREGATE_POLE:
            # A split group keeps the neutral midpoint; `policy` carries the
            # instruction to render BOTH poles. A mean would look identical
            # to a genuinely neutral group, which is the information loss.
            merged[axis] = 3 if (max(values) - min(values)) >= 1.6 else \
                int(round(sum(values) / len(values)))
        else:
            merged[axis] = int(round(sum(values) / len(values)))

    policy = group_policy([{"sliders": v, "slider_confidence": c} for v, c in kept])
    if conflicts and policy:
        # Only meaningful for an actual group; group_policy is {} below two
        # profiled members and must stay that way.
        policy["usage_conflicts"] = sorted(conflicts)
    return {"sliders": merged, "policy": policy}


def group_policy(members: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Resolve a heterogeneous audience GROUP into ONE deck's knobs — the group is
    NOT the average of member sliders (each knob has its own aggregation rule):

      * jargon / expertise → MIN (floor to the LEAST-technical member so everyone
        can follow; a wrong-too-high floor loses a reader). + progressive
        disclosure when the group spans novice→expert (experts' depth goes deeper,
        never on the surface — Kalyuga expertise-reversal forbids scaffolding an
        expert on the glance).
      * density / WM load → MIN (the lowest tolerance sets the surface; overload
        is unrecoverable for that member).
      * construal → DUAL when members span the poles (a why-section for the
        strategic reader AND a how-section for the implementer).
      * regulatory focus → SPLIT/neutral when mixed (a wrong single gain/loss
        frame is worse than a neutral one).

    ``members`` = list of ``{"sliders": {...}}`` PII-firewalled profiles. Fewer
    than 2 profiled members → ``{}`` (not a group; caller treats as no policy).

    The MIN axes follow aggregate_members' prior rule: a member whose
    ``slider_confidence`` rates the axis a prior is left out of its floor (and
    the jargon spread) while any member is measured there."""
    profiled = [m for m in (members or [])
                if isinstance(m, dict) and isinstance(m.get("sliders"), dict) and m["sliders"]]
    vecs = [m["sliders"] for m in profiled]
    if len(vecs) < 2:
        return {}
    def sig(axis: str) -> list[float]:
        return [slider_signal(v.get(axis)) for v in vecs]
    def floor_sig(axis: str) -> list[float]:
        measured = [slider_signal(m["sliders"].get(axis)) for m in profiled
                    if not _is_prior(m.get("slider_confidence"), axis)]
        return measured or sig(axis)
    jarg, dens = floor_sig("jargon"), floor_sig("density")
    constr, reg = sig("construal"), sig("regulatory_focus")
    num, gl = floor_sig("numeracy"), floor_sig("graph_literacy")
    jmin = min(jarg)
    floor_jargon = "plain" if jmin <= -0.3 else "technical" if jmin >= 0.3 else "balanced"
    return {
        "n": len(vecs),
        "floor_jargon": floor_jargon,
        "floor_density": "dense" if min(dens) >= 0.3 else "airy",
        "dual_construal": max(constr) >= 0.3 and min(constr) <= -0.3,
        "split_regulatory": max(reg) >= 0.3 and min(reg) <= -0.3,
        # experts + novices in the same room → keep the surface simple, depth deeper.
        "progressive_disclosure": (max(jarg) - min(jarg)) >= 0.8,
        # numeracy / graph-literacy → MIN: the least-numerate member sets how numbers
        # render (an icon-array + gist is Pareto-safe, so it costs the numerate nothing).
        "quant_floor": bool(min(num) <= -0.3),
        "graph_floor": bool(min(gl) <= -0.3),
    }


# ── the rest of a projection ────────────────────────────────────────────────
#
# aggregate_members merges the vector. A projection carries more than that, and
# each field needs its own rule. The three below were inline in
# target_groups.resolve_audience; they are here so the reader view's group merge
# and resolve_audience apply ONE policy instead of two copies of it.


def merge_confidence(profiles: list[dict[str, Any]]) -> dict[str, float]:
    """Per axis, the WEAKEST member's confidence.

    A group value is only as observed as the least-observed statement it was
    built from — otherwise a group brief renders a prior as if a person said it.
    """
    confidence: dict[str, float] = {}
    for lens in profiles:
        for axis, rating in (lens.get("slider_confidence") or {}).items():
            if isinstance(rating, (int, float)) and not isinstance(rating, bool):
                confidence[axis] = min(confidence.get(axis, 1.0), float(rating))
    return confidence


def merge_constraints(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every member's safety constraints, unioned, first-seen order.

    A group render reaches every member, so one member's prohibition binds the
    whole group — dropping it would let a group render past a constraint no
    individual render could.
    """
    constraints: list[dict[str, Any]] = []
    for lens in profiles:
        for c in (lens.get("safety_constraints") or []):
            if c not in constraints:
                constraints.append(c)
    return constraints


def merge_topic_interests(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union of member interests, max weight per topic, strongest first.

    Only ``{topic, weight}`` travels — a member's free-text ``detail`` is theirs,
    not the group's.
    """
    interests: dict[str, float] = {}
    for lens in profiles:
        for ti in (lens.get("topic_interests") or []):
            topic = ti.get("topic") if isinstance(ti, dict) else None
            if topic:
                w = ti.get("weight", 1) if isinstance(ti, dict) else 1
                interests[topic] = max(interests.get(topic, 0), w)
    return [{"topic": t, "weight": w} for t, w in
            sorted(interests.items(), key=lambda kv: -kv[1])]


# Knowledge a group can be said to HAVE: only what every profiled member has,
# at the weakest member's level. A member without the area is the least expert
# member on it, and serving them means the group does not know it.
_RECENCY_ORDER = {"current": 0, "rusty": 1, "long ago": 2}

# Categorical scalars that have a least-demanding end. Unknown values fall back
# to "keep it only if every member agrees".
_LEAST = {
    "jargon_tolerance": ("layman", "business", "expert"),
    "attention_span": ("short", "medium", "moderate", "long"),
}

# Per-value usage: which declaration survives when members disagree. A
# requirement must survive the merge ("required never floors"); a prohibition
# outranks a mere preference.
_USAGE_PRECEDENCE = ("required", "prohibited", "preferred", "optionally_use")


def _area_key(area: Any) -> str:
    return str(area or "").strip().lower()


def _merge_knowledge_areas(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    per_member = []
    for lens in profiles:
        areas = {}
        for a in (lens.get("knowledge_areas") or []):
            if isinstance(a, dict) and a.get("area"):
                areas[_area_key(a["area"])] = a
        per_member.append(areas)
    if not per_member:
        return []
    shared = set(per_member[0]).intersection(*per_member[1:])
    out: list[dict[str, Any]] = []
    for key in (k for k in per_member[0] if k in shared):
        entries = [m[key] for m in per_member]
        depths = [e["depth"] for e in entries if isinstance(e.get("depth"), (int, float))]
        jargons = [e["jargon"] for e in entries if isinstance(e.get("jargon"), (int, float))]
        recencies = [e.get("recency") for e in entries if e.get("recency") in _RECENCY_ORDER]
        out.append({
            "area": entries[0]["area"],
            "depth": min(depths) if len(depths) == len(entries) else None,
            "jargon": min(jargons) if len(jargons) == len(entries) else None,
            "recency": max(recencies, key=_RECENCY_ORDER.get) if recencies else None,
        })
    return out


def _merge_weaknesses(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Any member's weak spot is the group's; ``explain`` beats ``skip``.

    Skipping needs every member who named the area to want it skipped —
    under-explaining loses the member who asked, over-explaining costs the rest
    a paragraph.
    """
    modes: dict[str, dict[str, Any]] = {}
    for lens in profiles:
        for w in (lens.get("weaknesses") or []):
            if not isinstance(w, dict) or not w.get("area"):
                continue
            key = _area_key(w["area"])
            mode = "skip" if w.get("mode") == "skip" else "explain"
            if key not in modes:
                modes[key] = {"area": w["area"], "mode": mode}
            elif mode == "explain":
                modes[key]["mode"] = "explain"
    return list(modes.values())


def _merge_value_usage(profiles: list[dict[str, Any]]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for lens in profiles:
        for axis, usage in (lens.get("value_usage") or {}).items():
            if usage not in _USAGE_PRECEDENCE:
                continue
            held = merged.get(axis)
            if held is None or _USAGE_PRECEDENCE.index(usage) < _USAGE_PRECEDENCE.index(held):
                merged[axis] = usage
    return merged


def _merge_by_agreement(field: str, values: list[Any]) -> Any:
    """The generic rule for any field without its own: shared, or absent.

    A list keeps what every member lists (a format one member dislikes is not
    the group's preference). A scalar survives only when every member carries
    the same one. This is also where a field added to the projection later
    lands, so it reaches the group view without anyone writing a rule for it.
    """
    present = [v for v in values if v not in (None, "", [], {})]
    if len(present) != len(values) or not present:
        return None
    if field in _LEAST and all(v in _LEAST[field] for v in present):
        return min(present, key=_LEAST[field].index)
    if all(isinstance(v, list) for v in present):
        return [x for x in present[0] if all(x in v for v in present[1:])]
    return present[0] if all(v == present[0] for v in present) else None


def merge_projections(
    profiles: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge several firewalled projections into ONE projection of the same shape.

    Returns ``(projection, policy)``: every key any member carries comes out in
    ``projection`` — the explicit rules below for the fields that need one,
    agreement for everything else — and ``policy`` is aggregate_members'
    categorical knobs (``{}`` below two members). ``({}, {})`` for no profiles.
    """
    profiles = [p for p in (profiles or []) if isinstance(p, dict) and p]
    if not profiles:
        return {}, {}
    aggregated = aggregate_members(
        [p.get("sliders") or {} for p in profiles],
        [p.get("value_usage") or {} for p in profiles],
        [p.get("slider_confidence") or {} for p in profiles],
    )
    explicit: dict[str, Any] = {
        "sliders": aggregated["sliders"],
        "slider_confidence": merge_confidence(profiles),
        "safety_constraints": merge_constraints(profiles),
        "topic_interests": merge_topic_interests(profiles),
        "knowledge_areas": _merge_knowledge_areas(profiles),
        "weaknesses": _merge_weaknesses(profiles),
        "value_usage": _merge_value_usage(profiles),
        # A group of people who relate to the sender differently has no one
        # relation; "unknown" is the firewall's own neutral.
        "relation_archetype": _merge_by_agreement(
            "relation_archetype", [p.get("relation_archetype") for p in profiles]) or "unknown",
        # avoid_structural is a list of things to AVOID: any member's avoidance
        # binds, which is the opposite of a preference.
        "avoid_structural": list(dict.fromkeys(
            x for p in profiles for x in (p.get("avoid_structural") or []))),
    }
    merged: dict[str, Any] = {}
    for field in dict.fromkeys(k for p in profiles for k in p):
        if field in explicit:
            merged[field] = explicit[field]
            continue
        value = _merge_by_agreement(field, [p.get(field) for p in profiles])
        if value is not None:
            merged[field] = value
    return merged, aggregated["policy"]


__all__ = [
    "slider_signal",
    "aggregate_members",
    "group_policy",
    "merge_confidence",
    "merge_constraints",
    "merge_topic_interests",
    "merge_projections",
]
