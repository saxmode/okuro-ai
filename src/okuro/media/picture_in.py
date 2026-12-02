# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE picture-in rule (owner 2026-11-04: "If I choose an image as
#          input, then the i2i models need to be shown"). ONE rule for every
#          Make request, whichever surface sends it — the Make page, a list
#          run, the MCP make tool, an agent: a request that brings a file (a
#          picture, a sound, a clip, a mask) runs only on a Module AND a model
#          that take it. Anything else is REFUSED before the queue with a plain
#          reason — a file is never dropped, a request never rerouted to
#          another Module. What takes what is read from data only: the mode
#          registry (each mode's inputs), the Module row (modes, when-modes,
#          declared ports) and the model's data Recipe (its declared modes).
#          Also what Make shows of it: what each Module and model takes, and
#          what a Module DOES with a picture (its group). An isolated scope's
#          input check is NOT run here: Make's queue runs it once, in the
#          isolated queue (okuro.extensions.isolation.IsolatedQueue._prepare).
# index:
#   NOUNS | noun · brought · module_takes · module_runs (the file sets its modes run) ·
#   base_takes · model_takes ·
#   brought_ports · model_reads (CHAR-R: the ports a request fills, the ports a model reads)
#   module_refusal · model_refusal
#   GROUPS | group_of · group_labels · groups
# AGENT_HEADER_END -->
"""The picture-in rule.

**Measured before it (2026-11-04, report 46167289).** The Make page sent a
picture only for See, Shape, Film-with-a-picture-engine or a data Module, so
Draw + a picture made a new picture from the words while the chip still
showed the file (red store: 1,397 Draw jobs, 0 with a picture); Auto turned a
picture + "change X" into See; the MCP ``make`` tool described ``image`` as
"see only". The backend's own rule — "a person's file is never dropped
silently" (module_runner.port_inputs) — only held inside the generic runner.

**The rule, in two steps, both before the queue** (media/make.MakeQueue._prepare):

1. The MODULE takes every medium the request brings — some mode it serves
   (its modes and when-modes) takes it, or it declares a port of it.
   Otherwise: "Draw can't use a picture. With a picture, make with Film, …".
2. The MODEL that runs takes it — its data Recipe declares a mode that does,
   or (no data Recipe: okuro's own code runner) a mode the Module serves with
   every model does. okuro's pick passes over a model that cannot (the
   ladder, make.pick_engine); a model chosen by hand that cannot is refused:
   "<model> can't use a picture in Draw. None of Draw's models can yet."

A request that brings no file is untouched by both.
"""

from __future__ import annotations

import logging
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.media.picture_in")

#: The plain noun of a file medium a request brings.
NOUNS = {"image": "picture", "mask": "mask", "audio": "sound", "video": "clip",
         "3d": "3D model"}
_ORDER = tuple(NOUNS)


def _sorted(media: Iterable[str]) -> list[str]:
    return sorted(set(media), key=lambda m: (_ORDER.index(m) if m in _ORDER else len(_ORDER), m))


def noun(media: Iterable[str]) -> str:
    """``{"image"}`` -> "a picture"; ``{"image", "mask"}`` -> "a picture and a mask"."""
    return " and ".join(f"a {NOUNS.get(m, m)}" for m in _sorted(media))


def _either(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def _inputs(mode_id: str) -> set[str]:
    """What a mode of the registry takes besides words (unknown: nothing)."""
    from okuro.ai_models import modes as M

    spec = M.get(mode_id)
    return set(spec.inputs) - {"text"} if spec is not None else set()


def brought(given: Optional[dict], mod: Optional[dict] = None) -> set[str]:
    """The file media a request brings (its port settings: ``image``,
    ``end_image``, ``mask``, ``audio`` … and the Module's own ports)."""
    from okuro.ai_models.recipes import request_media

    return set(request_media(given, mod)[0])


def _served(mod: Optional[dict]) -> list[str]:
    return list(dict.fromkeys([*((mod or {}).get("modes") or []),
                               *((mod or {}).get("when_modes") or {})]))


def module_takes(mod: Optional[dict]) -> set[str]:
    """Every file medium a Module takes: the inputs of each mode it serves
    (modes and when-modes) and the medium of each file port its row
    declares. A row okuro cannot read takes nothing."""
    if not mod:
        return set()
    from okuro.ai_models.recipes import RecipeError, file_ports

    out: set[str] = set()
    for m in _served(mod):
        out |= _inputs(m)
    try:
        out |= {spec["media"] for spec in file_ports(mod).values()}
    except RecipeError as exc:
        log.warning("Module %s: ports unreadable — %s", mod.get("id"), exc)
    return out


def module_runs(mod: Optional[dict]) -> Optional[list[list[str]]]:
    """The file sets a Module RUNS a request with, besides words — one per
    mode it serves (modes, when-modes), the registry's inputs: ``[]`` = words
    alone (t2i), ``["image"]`` = a picture (i23d, i2i…). What its ports
    declare is what it CAN be given; this is what one of its modes can run
    (recipes.mode_for picks a mode by exactly these sets). Shape's ports take
    words or a picture, its one mode only a picture: ``[["image"]]``. None
    when no mode it serves is in the registry (unknown: read its ports)."""
    from okuro.ai_models import modes as M

    out: list[list[str]] = []
    for m in _served(mod):
        spec = M.get(m)
        if spec is None:
            continue
        files = _sorted(set(spec.inputs) - {"text"})
        if files not in out:
            out.append(files)
    return out or None


def base_takes(mod: Optional[dict]) -> set[str]:
    """What a Module takes with a model that has NO data Recipe (okuro's own
    code runner: See, Listen, the cloud picture route): the inputs of the
    modes it serves with every model. A when-mode is served only by a model
    whose Recipe declares it."""
    out: set[str] = set()
    for m in (mod or {}).get("modes") or []:
        out |= _inputs(m)
    return out


def model_takes(rec: Optional[dict], mod: Optional[dict]) -> set[str]:
    """What ONE model takes in a Module: its data Recipe's declared modes'
    media (``rec``, pinned or live); no data Recipe -> :func:`base_takes`."""
    if rec is None:
        return base_takes(mod)
    from okuro.ai_models.recipes import recipe_media

    return recipe_media(rec, mod)


def brought_ports(given: Optional[dict], mod: Optional[dict] = None) -> set[str]:
    """The file PORTS a request fills (CHAR-R: an edit's reference pictures
    are all pictures — the medium alone cannot tell them apart)."""
    from okuro.ai_models.recipes import request_media

    return set(request_media(given, mod)[1])


def model_reads(rec: Optional[dict], mod: Optional[dict]) -> Optional[set[str]]:
    """The ports ONE model's data Recipe reads over its declared modes; None
    when it has no data Recipe (its code runner: the media rule decides)."""
    from okuro.ai_models.recipes import DATA_RUNNERS, _mode_ports, declared_modes

    if rec is None or rec.get("runner") not in DATA_RUNNERS:
        return None
    out: set[str] = set()
    for m in declared_modes(rec, mod) or [None]:
        out |= _mode_ports(rec, m, mod)
    return out


def module_refusal(label: str, media: Iterable[str], takes: Iterable[str],
                   others: Iterable[str] = ()) -> Optional[str]:
    """Why a Module cannot take what a request brings, in plain words — None
    when it takes all of it. ``others`` = the Modules (labels) that would."""
    missing = set(media) - set(takes)
    if not missing:
        return None
    what = noun(missing)
    alts = [o for o in others if o and o != label]
    tail = f" With {what}, make with {_either(alts)}." if alts else ""
    return f"{label} can't use {what}.{tail}"


def model_refusal(label: str, name: str, media: Iterable[str], takes: Iterable[str],
                  able: Iterable[str] = ()) -> Optional[str]:
    """Why the model that would run cannot take what a request brings — None
    when it takes all of it. ``able`` = the Module's models (names) that do."""
    missing = set(media) - set(takes)
    if not missing:
        return None
    what = noun(missing)
    able = [a for a in able if a and a != name]
    tail = (f" {label}'s models that can: {', '.join(able)}." if able
            else f" None of {label}'s models can yet.")
    return f"{name} can't use {what} in {label}.{tail}"


# --- what a Module does with a picture (Make's groups) --------------------------------

def _picture_out(output: str) -> bool:
    from okuro.ai_models.modes import PICTURE_OUTPUTS

    return output == "image" or output in PICTURE_OUTPUTS


def _video_out(output: str) -> bool:
    from okuro.ai_models.recipes import output_carrier

    return output_carrier(output) == "video"


#: What a Module does with a picture, read from the mode registry — the
#: inputs and output of the first mode it serves that takes a picture. First
#: match wins; nothing names a Module, a mode or a model. ``None`` label = the
#: group is named by its Modules' own labels ("Upscale / Cutout / Depth").
GROUPS: tuple[tuple[str, Optional[str], Callable[[set, str], bool]], ...] = (
    ("alter", "Alter this picture", lambda ins, out: _picture_out(out) and "text" in ins
     and "mask" not in ins),
    ("animate", "Animate it", lambda ins, out: _video_out(out)),
    ("repaint", "Repaint part of it", lambda ins, out: "mask" in ins),
    ("derive", None, lambda ins, out: _picture_out(out)),
    ("describe", "Describe it", lambda ins, out: out == "text"),
    ("shape", "Make it 3D", lambda ins, out: out == "3d"),
)
#: A picture-taking mode no group above describes.
OTHER = ("other", "Use it")


def group_of(mod: Optional[dict]) -> Optional[str]:
    """The group id of what a Module does with a picture, or None when no
    mode it serves takes one."""
    from okuro.ai_models import modes as M

    for m in _served(mod):
        spec = M.get(m)
        if spec is None or "image" not in spec.inputs:
            continue
        ins = set(spec.inputs)
        return next((gid for gid, _label, rule in GROUPS if rule(ins, spec.output)), OTHER[0])
    return None


def group_labels(mods: Iterable[dict]) -> dict[str, str]:
    """``{group id: label}`` for the groups ``mods`` (in Make's order) fall
    in; a group without a label of its own is named by its Modules."""
    fixed = {gid: label for gid, label, _rule in GROUPS if label} | {OTHER[0]: OTHER[1]}
    named: dict[str, list[str]] = {}
    for m in mods:
        g = group_of(m)
        if g is not None:
            named.setdefault(g, []).append(str(m.get("label") or m.get("id")))
    return {g: fixed.get(g) or " / ".join(labels) for g, labels in named.items()}


def groups(mods: Iterable[dict]) -> list[dict]:
    """``[{id, label}]`` in the order Make shows them (the order of
    :data:`GROUPS`), only groups some Module of ``mods`` falls in."""
    labels = group_labels(list(mods))
    order = [gid for gid, _l, _r in GROUPS] + [OTHER[0]]
    return [{"id": g, "label": labels[g]} for g in order if g in labels]


__all__ = ["NOUNS", "noun", "brought", "module_takes", "module_runs", "base_takes", "model_takes",
           "module_refusal", "model_refusal", "GROUPS", "OTHER", "group_of", "group_labels",
           "groups"]
