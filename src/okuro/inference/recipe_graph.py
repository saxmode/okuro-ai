# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The comfy-graph Recipe runner's pure half (okuro-produce R4). Computes
#          the slot values one run fills from a Recipe's settings for
#          Quick/Best, its size rule, its prompt policy and the user's
#          parameters. Table-free: it knows no ComfyUI node class and no model
#          (Onboarding v2 P1, owner rule 7cecaab5) — the onboarding agent
#          authors the API graph and its input map and writes them with
#          recipes_write. Pure: no HTTP, no files written, no ComfyUI import.
# index:
#   def negative_effective        (cfg values -> does the negative prompt act?)
#   def size_rule_for             (size_rule + quality -> that quality's rule:
#                                  by_quality.<q> over the Recipe-wide keys)
#   def size_for                  (size_rule + picture/shape aspect -> width, height)
#   def frames_for                (size_rule.frames + seconds + fps -> the frame count)
#   def rewrite_positive          (prompt.rewrite + quality + words -> the positive)
#   def values_for                (recipe + quality + user params -> slot values)
# AGENT_HEADER_END -->
"""The values one run of a comfy-graph Recipe fills.

**What it does not do.** okuro carries no converter from ComfyUI's UI
templates and no table of node classes or widget names (Onboarding v2, owner
decision D4 7adc0618): a Recipe's API graph and its INPUT MAP (slot ->
``[node, field]``) are authored by the onboarding agent and stored as data.
Everything below reads only that data — the Recipe's ``settings``,
``size_rule``, ``prompt`` and its graph's literal values at its own slots.
"""

from __future__ import annotations

import json
import math
from typing import Optional

# --- one run -----------------------------------------------------------------------

def negative_effective(cfgs) -> bool:
    """Does the negative prompt act at all? Only when some sampler runs a
    CFG above 1 (CFG <= 1 skips the unconditional pass — Wan 4-step LoRA, Flux)."""
    vals = [float(c) for c in (cfgs if isinstance(cfgs, (list, tuple)) else [cfgs])
            if c is not None]
    return any(c > 1.0 for c in vals) if vals else True


def settings_negative_effective(settings: dict) -> Optional[bool]:
    """negative.effective for one quality's settings (None = settings carry no CFG)."""
    cfgs = [settings.get(k) for k in ("cfg", "cfg_high", "cfg_low") if settings.get(k) is not None]
    return negative_effective(cfgs) if cfgs else None


# --- size_rule (okuro-produce R4b) ------------------------------------------------

#: Shape name -> aspect (w, h) when a run has no start picture. Same shapes as
#: Make's Draw (media/make.DRAW_SHAPES); kept here so this module stays pure.
SHAPE_ASPECT = {"square": (1, 1), "portrait": (896, 1152), "landscape": (1152, 896),
                "tall": (768, 1344), "wide": (1344, 768)}


def _round_to(value: float, multiple: int) -> int:
    """Nearest multiple (half up — ``round()`` is banker's rounding)."""
    m = max(1, int(multiple))
    return int(math.floor(value / m + 0.5)) * m


def _clamp_side(side: int, rule: dict, multiple: int) -> int:
    lo, hi = rule.get("min_side"), rule.get("max_side")
    if lo:
        side = max(side, -(-int(lo) // multiple) * multiple)
    if hi:
        side = min(side, (int(hi) // multiple) * multiple)
    return side


#: The key under which a size rule names per-quality overrides (the same
#: shape as ``prompt.rewrite.by_quality``).
BY_QUALITY = "by_quality"


def size_rule_for(size_rule: Optional[dict], quality: str) -> dict:
    """The size rule ONE quality runs at: the Recipe-wide rule with
    ``by_quality.<quality>``'s keys laid over it (a key it does not name is
    inherited — kind, multiple, snap, frames …). So a Recipe can say "Best =
    1.5 MP, Quick = 1 MP" for any model: ``{"kind": "area_aspect", "area":
    1048576, "by_quality": {"best": {"area": 1572864}}}``. No ``by_quality``:
    the Recipe-wide rule, unchanged."""
    rule = dict(size_rule or {})
    per = rule.pop(BY_QUALITY, None) or {}
    q = "best" if quality == "best" else "quick"
    own = per.get(q) if isinstance(per, dict) else None
    return {**rule, **own} if isinstance(own, dict) else rule


def size_for(size_rule: Optional[dict], aspect: Optional[tuple]) -> Optional[tuple[int, int]]:
    """A Recipe's ``size_rule`` -> (width, height) for one run, or None when
    the rule does not decide a size (legacy kinds, or no aspect to work from)
    — the graph's own size then stands.

    Kinds:

    * ``fixed`` — ``width`` x ``height`` for every picture.
    * ``area_aspect`` (alias ``area``) — keep ``area`` pixels, aspect from the
      start picture (or the shape): when the aspect is within
      ``snap_tolerance`` of a ``snap`` size's, that size; else
      ``H = round_m(sqrt(area / r))``, ``W = round_m(r * H)`` with ``m`` =
      ``multiple``. ``min_side`` / ``max_side`` clamp each side.
    """
    rule = size_rule or {}
    kind = rule.get("kind")
    if kind == "fixed":
        w, h = rule.get("width"), rule.get("height")
        return (int(w), int(h)) if w and h else None
    if kind not in ("area_aspect", "area"):
        return None
    if not aspect or not aspect[0] or not aspect[1] or not rule.get("area"):
        return None
    r = float(aspect[0]) / float(aspect[1])
    m = int(rule.get("multiple") or 16)
    tol = float(rule.get("snap_tolerance") or 0.0)
    best = None
    for sw, sh in rule.get("snap") or []:
        dev = abs(r / (float(sw) / float(sh)) - 1.0)
        if dev <= tol and (best is None or dev < best[0]):
            best = (dev, int(sw), int(sh))
    if best is not None:
        return best[1], best[2]
    h = _round_to(math.sqrt(float(rule["area"]) / r), m)
    w = _round_to(r * h, m)
    return _clamp_side(w, rule, m), _clamp_side(h, rule, m)


def frames_for(size_rule: Optional[dict], seconds, fps) -> Optional[int]:
    """The frame count a clip of ``seconds`` at ``fps`` runs at, by the
    Recipe's own rule ``size_rule.frames`` — or None when there is nothing to
    count from (no seconds, no fps).

    ``frames = round_m(seconds x fps) + add`` with ``m`` = ``multiple``
    (default 1) and ``add`` (default 0): a model that needs ``4k + 1`` frames
    says ``{"multiple": 4, "add": 1}`` in its Recipe. Without a rule the
    count is plain ``seconds x fps`` — okuro knows no model's frame rule."""
    try:
        s, f = float(seconds), float(fps)
    except (TypeError, ValueError):
        return None
    if s <= 0 or f <= 0:
        return None
    rule = (size_rule or {}).get("frames") or {}
    if not isinstance(rule, dict):
        rule = {}
    count = _round_to(s * f, int(rule.get("multiple") or 1)) + int(rule.get("add") or 0)
    return max(1, count)


# --- prompt.rewrite (okuro-produce R4b) --------------------------------------------

#: The placeholder a deterministic rewrite template carries for the run's words.
WORDS = "{words}"
#: The placeholder a rewrite carries for the camera clauses the person set and
#: the translator's answer lacked (camera slice: the ONE platform addition to
#: the fixed rewrite). Replaced by "" when there is nothing to place — a literal
#: "{camera}" never reaches a model.
CAMERA = "{camera}"


def uses_camera(prompt_policy: Optional[dict]) -> bool:
    """Does this Recipe's fixed rewrite place the camera itself (``{camera}``)?"""
    rewrite = (prompt_policy or {}).get("rewrite")
    return isinstance(rewrite, dict) and CAMERA in json.dumps(rewrite, default=str)


def _rewrite_spec(rewrite: dict, quality: str) -> dict:
    """The quality-scoped rewrite block: ``<quality>``, ``<quality>_scaffold``
    or ``by_quality.<quality>`` (first one present)."""
    for spec in (rewrite.get(quality), rewrite.get(f"{quality}_scaffold"),
                 (rewrite.get("by_quality") or {}).get(quality)):
        if isinstance(spec, dict):
            return spec
    return {}


def _piece(text, camera: str) -> str:
    """One prefix / suffix / add entry. An entry that carries ``{camera}`` and has nothing to
    place goes whole ("Lens note: {camera}." must not leave "Lens note: ."); any other entry is
    exactly what it was."""
    t = str(text or "")
    if CAMERA in t:
        return t.replace(CAMERA, camera).strip() if camera else ""
    return t.strip()


def _apply_rewrite(spec: dict, words: str, camera: str = "") -> str:
    tpl = spec.get("template")
    if isinstance(tpl, str) and WORDS in tpl:
        words = tpl.replace(CAMERA, camera).replace(WORDS, words)
    parts = [_piece(spec.get("prefix"), camera), words.strip(), _piece(spec.get("suffix"), camera)]
    add = spec.get("add") or []
    parts += [_piece(a, camera) for a in ([add] if isinstance(add, str) else add)]
    return " ".join(p for p in parts if p)


def rewrite_positive(prompt_policy: Optional[dict], quality: str, words: str, *,
                     llm=None, camera=None) -> str:
    """The positive a Recipe's ``prompt.rewrite`` makes of the run's words.

    Deterministic: the recipe-wide block (``prompt.rewrite`` itself) and then
    the quality block (``quick`` / ``quick_scaffold`` / ``by_quality.quick``)
    are applied in turn, each as ``template`` (only one holding ``{words}`` —
    a template without it is writing guidance, never applied) -> ``prefix`` +
    words + ``suffix`` -> the affirmative ``add`` sentences.

    ``llm`` is the model-rewrite hook — ``llm(words, rewrite) -> str`` — run
    first and only when the Recipe asks for it (``rewrite.llm: true``) AND a
    caller passes one. No caller does today: the hook is OFF.

    ``camera`` (camera slice): the clause text a ``{camera}`` placeholder of the
    rewrite becomes — a string, or a callable asked AFTER the model rewrite ran
    (the clauses its answer lacked). Without a placeholder it changes nothing."""
    rewrite = (prompt_policy or {}).get("rewrite") or {}
    if not isinstance(rewrite, dict) or not rewrite:
        return words
    q = "best" if quality == "best" else "quick"
    out = words or ""
    if rewrite.get("llm") and callable(llm):
        out = str(llm(out, rewrite))
    placed = str((camera() if callable(camera) else camera) or "")
    out = _apply_rewrite({k: rewrite.get(k) for k in ("template", "prefix", "suffix", "add")},
                         out, placed)
    return _apply_rewrite(_rewrite_spec(rewrite, q), out, placed)


#: User values :func:`values_for` turns into slots by a rule of its own
#: (seconds -> frames, count -> batch_size, shape / picture_size -> width and
#: height, fps -> frames) — never copied to a slot of the same name.
_DERIVED = ("seconds", "count", "shape", "picture_size", "fps", "width", "height",
            "start_image", "end_image")


def values_for(recipe: dict, quality: str, *, user: Optional[dict] = None,
               words: Optional[str] = None) -> dict:
    """The slot values one run fills: the Recipe's settings for ``quality``
    plus the user's parameters (Module-level knobs only). ``seconds`` becomes
    ``frames`` by the Recipe's own frame rule (:func:`frames_for`).

    The Recipe's size rule FOR THIS QUALITY (:func:`size_rule_for`) sets
    width/height from the start picture's aspect (``user["picture_size"]``)
    or the shape, unless the user pinned a size, and counts a clip's frames.
    With ``words`` (the run's prompt) given, ``prompt.rewrite`` makes the
    ``positive`` slot when it changes them."""
    q = "best" if quality == "best" else "quick"
    rule = size_rule_for(recipe.get("size_rule"), q)
    s = dict(((recipe.get("settings") or {}).get(q) or {}))
    u = dict(user or {})
    v = {k: s[k] for k in s}
    if "sampler_name" in v:
        v["sampler"] = v.pop("sampler_name")
    fps = u.get("fps") or v.get("fps") or _graph_value(recipe, "fps")
    seconds = u.get("seconds") or (v.get("seconds") if "frames" not in v else None)
    frames = frames_for(rule, seconds, fps) if seconds else None
    if frames is not None:
        v["frames"] = frames
    v.pop("seconds", None)
    for k in ("width", "height", "start_image", "end_image", "count"):
        if u.get(k) is not None:
            v[k] = u[k]
    # any other user value fills the Recipe slot OF ITS NAME (the port rule:
    # a port's file fills the slot named after the port) — a Module knob such
    # as Draw's ``strength`` reaches the node field its Recipe binds it to.
    # The keys above and the ones this function derives keep their own rules.
    imap = recipe.get("input_map") or {}
    for k, val in u.items():
        if k in imap and k not in _DERIVED and val is not None:
            v[k] = val
    if "count" in v:
        v["batch_size"] = v.pop("count")
    if not (u.get("width") and u.get("height")):
        aspect = u.get("picture_size") or SHAPE_ASPECT.get(str(u.get("shape") or ""))
        size = size_for(rule, tuple(aspect) if aspect else None)
        if size:
            v["width"], v["height"] = size
    if words is not None:
        positive = rewrite_positive(recipe.get("prompt"), q, words)
        if positive != words:
            v["positive"] = positive
    return v


def _graph_value(recipe: dict, slot: str):
    """The value a Recipe graph holds today at ``slot``'s first target."""
    graph = recipe.get("graph") or {}
    target = (recipe.get("input_map") or {}).get(slot)
    pairs = target if (isinstance(target, list) and target
                       and isinstance(target[0], (list, tuple))) else [target]
    for t in pairs:
        if isinstance(t, (list, tuple)) and len(t) == 2 and t[0] in graph:
            return graph[t[0]].get("inputs", {}).get(t[1])
    return None


__all__ = ["negative_effective", "settings_negative_effective", "values_for",
           "SHAPE_ASPECT", "WORDS", "BY_QUALITY", "size_rule_for", "size_for", "frames_for",
           "rewrite_positive"]
