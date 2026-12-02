# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The CAMERA of a Make request (okuro-produce camera slice S1, design
#          report 17394c70): the shared vocabulary, the ``camera`` v1
#          validator, the generic English clause renderer, the optional Recipe
#          ``camera`` block (validator + how it changes the clauses), and the
#          phrase lint with its forced clause. Pure functions: no model, no
#          store, no network. okuro carries NO model knowledge here: a model's
#          own phrases come only from the Recipe's ``camera`` block (data).
# index:
#   class CameraError       (ValueError: a refusal with its reason)
#   SIZES / SIDE_STEPS / HEIGHT_STEPS / LENS_STEPS   (the shared vocabulary)
#   def vocabulary          (the vocabulary as the UI reads it)
#   def validate            (camera v1 dict -> normalised dict, or CameraError)
#   FRAMES / def to_frame / from_frame (a Recipe block's ``frame``: which way the model
#                            turns side +90 — handedness as data; okuro's 90 = the subject's right)
#   VIEWS_SECTION           (the writer's camera note for one view of a set with a shared prompt)
#   def check_block         (a Recipe ``camera`` block -> normalised, or CameraError)
#   def render              (camera [+ block] -> clauses, per-attribute badge, sentence)
#   def lint                (sent text vs the rendered clauses -> ok / missing / competing)
#   def force               (put the missing locked clauses into a text)
#   def section             (the translator's binding "Camera, set by the person" text)
# AGENT_HEADER_END -->
"""``camera`` v1.

A Make request may carry ``camera`` beside its words. One of two shapes:

* a picture: ``{"v": 1, "shot": {"size": "cu", "side": 45, "height": -30, ...},
  "set": ["size", "side", "height"]}`` — ``set`` lists what the person
  touched; only those are binding, the rest stays the translator's call.
* a clip: ``{"v": 1, "move": {"name": "push_in", "amount": 0.5, "speed":
  "slow"}, "set": ["move", "speed"]}`` — the name is a shot of
  :mod:`okuro.inference.camera_shots`.

Side is subject-relative: 0 = the camera in front of the subject's face, 90 =
at the subject's own right, 180 = behind, 270 = at the subject's own left.
"""
from __future__ import annotations

import math
import re
from typing import Any, Optional

from okuro.inference import camera_shots as SH

V = 1
IMAGE_ATTRS = ("size", "side", "height", "lens", "subject_at", "roll", "focus")
VIDEO_ATTRS = ("move", "speed", "amount")
ATTRS = IMAGE_ATTRS + VIDEO_ATTRS

#: shot size, close to far: the 7-step ladder (a person's own words for it)
SIZES = ("ews", "ws", "fs", "ms", "mcu", "cu", "ecu")
SIZE_NAMES = {"ews": "Extreme wide", "ws": "Wide", "fs": "Full body", "ms": "Medium",
              "mcu": "Medium close-up", "cu": "Close-up", "ecu": "Extreme close-up"}
SIZE_PHRASE = {"ews": "extreme wide shot", "ws": "wide shot", "fs": "full-body shot",
               "ms": "medium shot", "mcu": "medium close-up", "cu": "close-up",
               "ecu": "extreme close-up"}
SIDE_STEPS = (0, 45, 90, 135, 180, 225, 270, 315)
SIDE_PHRASE = {0: "seen from the front", 45: "seen from the front-right",
               90: "seen from the subject's right side", 135: "seen from the back-right",
               180: "seen from behind", 225: "seen from the back-left",
               270: "seen from the subject's left side", 315: "seen from the front-left"}
HEIGHT_STEPS = (-30, 0, 30, 60, 90)
HEIGHT_NAMES = {-30: "Low", 0: "Eye level", 30: "Raised", 60: "High", 90: "Top-down"}
HEIGHT_PHRASE = {-30: "low-angle shot", 0: "eye-level shot", 30: "slightly high-angle shot",
                 60: "high-angle shot", 90: "top-down shot"}
LENS_STEPS = (16, 24, 50, 85, 135)
LENS_PHRASE = {16: "16mm ultra-wide lens", 24: "24mm wide-angle lens", 50: "50mm standard lens",
               85: "85mm portrait lens", 135: "135mm telephoto lens"}
FOCUS = ("all", "subject")
FOCUS_PHRASE = {"all": "everything in sharp focus",
                "subject": "sharp focus on the subject with a soft background"}
SPEED_WORD = {"slow": "slowly", "steady": "at a steady pace", "fast": "quickly",
              "snap": "in one sudden snap"}
LIMITS = {"side": (0, 359), "height": (-30, 90), "lens": (14, 200), "roll": (-45, 45)}

#: what a badge means (the UI shows the word, ``says`` is its tooltip)
BADGES = {"exact": "The model takes this value as it is.",
          "close": "The model has no wording for this exact value; the nearest one is used.",
          "words": "Said in words only: the model may vary it between runs.",
          "none": "This model ignores this setting; it is not sent."}

MODES = ("words", "none")      # a Recipe block's mechanisms in this version
#: A Recipe block's ``frame``: which way the MODEL turns side +90, i.e. in which frame the
#: block's side steps and phrases are keyed (memory 7fdbafff). okuro's own frame is the first:
#: 90 = the subject's own right. A model whose "right side view" moves the camera to ITS right
#: shows the subject's LEFT side: its frame is the second, and okuro's side s is its
#: (360 - s) mod 360. No block, or no ``frame``: okuro's frame (the generic English names the
#: subject's own side in words, so it needs no conversion).
FRAME_SUBJECT_RIGHT, FRAME_SUBJECT_LEFT = "subject_right", "subject_left"
FRAMES = {FRAME_SUBJECT_RIGHT: "side 90 is the subject's own right (okuro's frame)",
          FRAME_SUBJECT_LEFT: "side 90 is the subject's own left: the model's right side "
                              "view moves the camera to its right"}
#: The camera note a writer gets for ONE view of a set whose prompt is shared (Make views,
#: mechanism repeat / chain): every view's message is the same, so the words are written once
#: and okuro puts each view's own clause in afterwards.
VIEWS_SECTION = ("Camera: this prompt is shared by a set of views of the same subject. okuro "
                 "adds each view's camera line after you write. Write no camera side, angle, "
                 "view, shot size or turn of the subject yourself.")
#: Everyday single words a Recipe may not use as a camera phrase: the lint reads the whole
#: prompt, and "her left hand" or "a low wall" is not a camera (fix round M5).
PHRASE_STOP = frozenset({"low", "high", "left", "right", "wide", "close", "full", "medium", "front",
                         "back", "side", "top", "bottom", "up", "down", "near", "far", "tight",
                         "long", "behind", "above", "below"})


class CameraError(ValueError):
    """A camera okuro refuses, with the reason in plain words."""


def to_frame(side: Any, frame: Optional[str]) -> int:
    """okuro's side (0..359, 90 = the subject's own right) in a Recipe block's ``frame``.
    The conversion is its own inverse, so the same call reads a model's side back."""
    s = int(round(float(side))) % 360
    return (360 - s) % 360 if frame == FRAME_SUBJECT_LEFT else s


def from_frame(side: Any, frame: Optional[str]) -> int:
    """A side keyed in a Recipe block's ``frame`` back in okuro's frame (:func:`to_frame`)."""
    return to_frame(side, frame)


# --- the vocabulary, as the UI reads it -------------------------------------------

def vocabulary() -> dict:
    return {
        "v": V, "image": list(IMAGE_ATTRS), "video": list(VIDEO_ATTRS),
        "sizes": [{"id": s, "name": SIZE_NAMES[s], "phrase": SIZE_PHRASE[s]} for s in SIZES],
        "side": {"steps": list(SIDE_STEPS), "min": 0, "max": 359,
                 "names": {str(k): SIDE_PHRASE[k].replace("seen from ", "") for k in SIDE_STEPS},
                 "frame": "subject-relative: 0 = in front of the face, 90 = the subject's right"},
        "height": {"steps": list(HEIGHT_STEPS), "min": -30, "max": 90,
                   "names": {str(k): v for k, v in HEIGHT_NAMES.items()}},
        "lens": {"steps": list(LENS_STEPS), "min": 14, "max": 200},
        "focus": list(FOCUS), "speeds": list(SH.SPEEDS), "roll": {"min": -45, "max": 45},
        "badges": dict(BADGES),
    }


# --- validation ---------------------------------------------------------------------

def _num(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CameraError(f"camera: {what} must be a number, not {value!r}")
    return float(value)


def _in_range(value: Any, what: str, lo: float, hi: float) -> float:
    n = _num(value, what)
    if not lo <= n <= hi:
        raise CameraError(f"camera: {what} is {n:g}; it can be {lo:g} to {hi:g}")
    return n


def _shot_values(shot: dict) -> dict:
    out: dict = {}
    for key, val in shot.items():
        if key not in IMAGE_ATTRS:
            raise CameraError(f"camera: a picture shot has no {key!r}; it has "
                              f"{', '.join(IMAGE_ATTRS)}")
        if key == "size":
            if val not in SIZES:
                raise CameraError(f"camera: size {val!r} is not one of {', '.join(SIZES)}")
            out[key] = val
        elif key == "side":
            out[key] = int(round(_in_range(val, "side", 0, 359)))
        elif key == "height":
            out[key] = int(round(_in_range(val, "height", -30, 90)))
        elif key == "lens":
            out[key] = None if val is None else int(round(_in_range(val, "lens", 14, 200)))
        elif key == "roll":
            out[key] = int(round(_in_range(val, "roll", -45, 45)))
        elif key == "focus":
            if val is not None and val not in FOCUS:
                raise CameraError(f"camera: focus {val!r} is not one of {', '.join(FOCUS)}")
            out[key] = val
        elif key == "subject_at":
            if (not isinstance(val, (list, tuple)) or len(val) != 2):
                raise CameraError("camera: subject_at is [x, y], each 0 to 1")
            out[key] = [round(_in_range(val[0], "subject_at x", 0, 1), 3),
                        round(_in_range(val[1], "subject_at y", 0, 1), 3)]
    return out


def validate(camera: Any, *, medium: Optional[str] = None) -> dict:
    """The normalised camera, or :class:`CameraError` with the reason.

    ``medium`` ("image" | "video" | None = unknown) refuses a shape the
    request's output cannot use. Only the attributes in ``set`` are kept —
    an untouched value is not binding and must not change the request."""
    if not isinstance(camera, dict):
        raise CameraError("camera: must be an object {v, shot|move, set}")
    extra = sorted(set(camera) - {"v", "shot", "move", "set"})
    if extra:
        raise CameraError(f"camera: unknown key {extra[0]!r}; a camera has v, shot or move, set")
    if camera.get("v") != V:
        raise CameraError(f"camera: v must be {V}, not {camera.get('v')!r}")
    has_shot, has_move = "shot" in camera, "move" in camera
    if has_shot == has_move:
        raise CameraError("camera: give a shot (for a picture) or a move (for a clip), "
                          "not both and not neither")
    if has_shot and medium == "video":
        raise CameraError("camera: a clip starts from its picture; set the framing on the "
                          "picture and give the clip a move")
    if has_move and medium == "image":
        raise CameraError("camera: a picture has no move; give it a shot")
    chosen = camera.get("set")
    if not isinstance(chosen, list) or not chosen or not all(isinstance(a, str) for a in chosen):
        raise CameraError("camera: set must list what you set (at least one)")
    if has_shot:
        shot = camera["shot"]
        if not isinstance(shot, dict):
            raise CameraError("camera: shot must be an object")
        values = _shot_values(shot)
        bad = [a for a in chosen if a not in IMAGE_ATTRS]
        if bad:
            raise CameraError(f"camera: {bad[0]!r} cannot be set on a picture "
                              f"({', '.join(IMAGE_ATTRS)})")
        missing = [a for a in chosen if values.get(a) is None]
        if missing:
            raise CameraError(f"camera: {missing[0]!r} is in set but has no value")
        keep = [a for a in IMAGE_ATTRS if a in chosen]
        return {"v": V, "shot": {a: values[a] for a in keep}, "set": keep}
    move = camera["move"]
    if not isinstance(move, dict):
        raise CameraError("camera: move must be an object {name, amount?, speed?}")
    extra = sorted(set(move) - {"name", "amount", "speed"})
    if extra:
        raise CameraError(f"camera: a move has name, amount, speed — not {extra[0]!r}")
    if SH.shot(move.get("name")) is None:
        raise CameraError(f"camera: no shot named {move.get('name')!r}; the library has "
                          f"{', '.join(s['id'] for s in SH.SHOTS)}")
    bad = [a for a in chosen if a not in VIDEO_ATTRS]
    if bad:
        raise CameraError(f"camera: {bad[0]!r} cannot be set on a clip ({', '.join(VIDEO_ATTRS)})")
    if "move" not in chosen:
        raise CameraError("camera: a clip's camera must set its move")
    out: dict = {"name": move["name"]}
    if "amount" in chosen:
        out["amount"] = round(_in_range(move.get("amount"), "amount", 0, 1), 3)
    if "speed" in chosen:
        if move.get("speed") not in SH.SPEEDS:
            raise CameraError(f"camera: speed {move.get('speed')!r} is not one of "
                              f"{', '.join(SH.SPEEDS)}")
        out["speed"] = move["speed"]
    return {"v": V, "move": out, "set": [a for a in VIDEO_ATTRS if a in chosen]}


# --- the generic English ------------------------------------------------------------

def _nearest(value: float, steps: tuple, wrap: Optional[int] = None) -> int:
    def dist(s: int) -> float:
        d = abs(value - s)
        return min(d, wrap - d) if wrap else d
    return min(steps, key=lambda s: (dist(s), s))


def _region(xy: list) -> str:
    x, y = xy
    col = "left" if x < 0.4 else "right" if x > 0.6 else "centre"
    row = "upper" if y < 0.4 else "lower" if y > 0.6 else "middle"
    return f"{col}-{row}"


def _region_phrase(region: str) -> str:
    col, row = region.split("-")
    if col == "centre" and row == "middle":
        return "the subject centred in the frame"
    if row == "middle":
        return f"the subject in the {col} third of the frame"
    if col == "centre":
        return f"the subject in the {row} third of the frame"
    return f"the subject in the {row} {col} of the frame"


def _roll_phrase(roll: int) -> str:
    if abs(roll) < 5:
        return "level horizon"
    return f"dutch angle, the horizon tilted about {abs(roll)} degrees"


def _move_clause(name: str, move: dict, chosen: list) -> str:
    text = SH.shot(name)["verb"]
    if "amount" in chosen and move.get("amount") is not None:
        a = move["amount"]
        text += " by a small amount" if a <= 0.33 else " by a large amount" if a >= 0.75 else ""
    if "speed" in chosen and move.get("speed"):
        text += ", " + SPEED_WORD[move["speed"]]
    return text


def _lock_keys(phrases: list[str]) -> dict:
    plain, in_camera = _split_locks(phrases)
    return {"locks": plain, "locks_ctx": in_camera}


def _generic(attr: str, value: Any, camera: dict) -> dict:
    """The generic clause {value (what is said), text, lock, note?} of one set
    attribute: plain English any language model reads."""
    if attr == "size":
        return {"value": value, "text": SIZE_PHRASE[value], "lock": SIZE_PHRASE[value],
                **_lock_keys(_accept("size", value, SIZE_PHRASE[value]))}
    if attr == "side":
        s = _nearest(value, SIDE_STEPS, wrap=360)
        return {"value": s, "text": SIDE_PHRASE[s], "lock": SIDE_PHRASE[s],
                **_lock_keys(_accept("side", s, SIDE_PHRASE[s]))}
    if attr == "height":
        s = _nearest(value, HEIGHT_STEPS)
        return {"value": s, "text": HEIGHT_PHRASE[s], "lock": HEIGHT_PHRASE[s],
                **_lock_keys(_accept("height", s, HEIGHT_PHRASE[s]))}
    if attr == "lens":
        return {"value": value, "text": f"{value}mm lens", "lock": f"{value}mm"}
    if attr == "roll":
        t = _roll_phrase(value)
        return {"value": value, "text": t, "lock": t.split(",")[0]}
    if attr == "focus":
        return {"value": value, "text": FOCUS_PHRASE[value], "lock": FOCUS_PHRASE[value],
                **_lock_keys(_accept("focus", value, FOCUS_PHRASE[value]))}
    if attr == "subject_at":
        r = _region(value)
        t = _region_phrase(r)
        return {"value": r, "text": t, "lock": t}
    move = camera["move"]
    text = _move_clause(move["name"], move, camera["set"])
    # the lock is the move's STEM (any of its family's words), not the whole sentence
    plain, in_camera = _family_locks(move["name"])
    return {"value": move["name"], "text": text, "lock": SH.shot(move["name"])["verb"].lower(),
            "locks": plain, "locks_ctx": in_camera}


def _alts(attr: str, value: Any) -> list[str]:
    """Phrases (lower case) that say ``value`` of ``attr`` in the generic English —
    used to spot a clause that competes with the locked one."""
    if attr == "size":
        return [SIZE_PHRASE[value]] + {"cu": ["close up", "closeup"], "ecu": ["extreme close up"],
                                       "mcu": ["medium close up"], "ws": ["wide angle shot"],
                                       "ews": ["establishing shot"], "fs": ["full body shot"]
                                       }.get(value, [])
    if attr == "side":
        return [SIDE_PHRASE[value]]
    if attr == "height":
        return [HEIGHT_PHRASE[value]] + {-30: ["low angle"], 0: ["eye level"],
                                         60: ["high angle", "bird's-eye"],
                                         90: ["overhead", "top down", "bird's-eye view"]
                                         }.get(value, [])
    if attr == "focus":
        return [FOCUS_PHRASE[value]]
    if attr == "subject_at":
        return [_region_phrase(value)]
    if attr == "roll":
        return [_roll_phrase(value).split(",")[0]]
    return []


def _values(attr: str) -> list:
    return {"size": list(SIZES), "side": list(SIDE_STEPS), "height": list(HEIGHT_STEPS),
            "focus": list(FOCUS),
            "subject_at": [f"{c}-{r}" for c in ("left", "centre", "right")
                           for r in ("upper", "middle", "lower")],
            "roll": [0, 15], "move": [s["id"] for s in SH.SHOTS]}.get(attr, [])



#: Other ways to say a value that are as good as its canonical clause (lower case, hyphens as
#: spaces): the lint accepts any of them, so a writer's normal wording is not a failure.
SIDE_ACCEPT = {0: ["front view", "head on", "frontal view"],
               45: ["front right"], 90: ["subject's right", "right side", "right profile"],
               135: ["back right"], 180: ["from behind", "rear view", "back view"],
               225: ["back left"], 270: ["subject's left", "left side", "left profile"],
               315: ["front left"]}
HEIGHT_ACCEPT = {-30: ["low angle", "from below", "low camera"], 0: ["eye level"],
                 30: ["slightly high angle"], 60: ["high angle", "bird's eye"],
                 90: ["top down", "overhead", "from directly above"]}
FOCUS_ACCEPT = {"all": ["everything in sharp focus", "deep focus", "everything is sharp"],
                "subject": ["sharp focus on the subject", "soft background",
                            "shallow depth of field"]}

#: A move is told by its FAMILY of words (a stem), not by one sentence: "pushes in",
#: "push-in", "moves closer" are one family. A family has three lists of stems:
#:   strong    terms that name a camera move on their own, wherever they stand ("dolly in",
#:             "pans left", "zooms in", "tracking shot", "whip pan", "dutch angle");
#:   hyphen    strong ONLY when written with the hyphen ("push-in", "pull-out"): the same
#:             words apart are everyday ("push in the chair");
#:   ambiguous everyday verbs ("pushes in", "rises", "follows", "circles", "tilts up"): a stem
#:             counts, as the camera's own move or as a rival's, ONLY with the word "camera" or
#:             "shot" earlier in the SAME sentence (stopping at . ! ?). Prose about the scene
#:             ("steam rises from the cup", "a fox backs away") is never read as a camera move.
FAMILY_OF = {
    "hold": "still", "handheld": "handheld", "push_in": "dolly_in", "creep_in": "dolly_in",
    "rush_in": "dolly_in", "pull_out": "dolly_out", "reveal": "reveal",
    "slide_left": "truck_left", "slide_right": "truck_right", "rise": "pedestal_up",
    "sink": "pedestal_down", "look_left": "pan_left", "look_right": "pan_right",
    "look_up": "tilt_up", "look_down": "tilt_down", "whip_look": "whip",
    "half_circle_left": "orbit", "half_circle_right": "orbit", "full_circle": "orbit",
    "zoom_in": "zoom_in", "zoom_out": "zoom_out", "crash_zoom": "crash",
    "dolly_zoom": "dolly_zoom", "follow": "follow", "tilt_horizon": "roll", "fly_through": "fly",
}
#: families a composite shot is made of: their words are no rival to it
INCLUDES = {"reveal": {"dolly_out", "pedestal_up"}, "dolly_zoom": {"dolly_in", "zoom_out"},
            "crash": {"zoom_in"}, "fly": {"dolly_in"}, "whip": {"pan_left", "pan_right"}}
#: families a composite shot is made of: their words are no rival to it
INCLUDES = {"reveal": {"dolly_out", "pedestal_up"}, "dolly_zoom": {"dolly_in", "zoom_out"},
            "crash": {"zoom_in"}, "fly": {"dolly_in"}, "whip": {"pan_left", "pan_right"}}
FAMILY_STEMS = {
    "still": (["locked off", "static shot", "static camera", "fixed camera"], [],
              ["stays still", "does not move", "static"]),
    "handheld": (["handheld", "hand held", "camera shake", "shaky cam"], [], []),
    "dolly_in": (["dollies in", "dolly in"], ["push-in"],
                 ["pushes in", "push in", "pushing in", "creeps in", "rushes in", "pushes toward",
                  "moves closer", "moving closer", "creeps", "moves in", "moves toward"]),
    "dolly_out": (["dollies out", "dolly out"], ["pull-out", "pull-back"],
                  ["pulls back", "pull back", "pulling back", "pulls out", "pull out",
                   "backs away", "moves back", "moving back"]),
    "reveal": (["reveal shot"], [], ["pulls back and rises", "rises to reveal", "to reveal the scene"]),
    "truck_left": (["trucks left", "truck left"], [],
                   ["slides to the left", "slides left", "slide left", "moves left", "moving left"]),
    "truck_right": (["trucks right", "truck right"], [],
                    ["slides to the right", "slides right", "slide right", "moves right",
                     "moving right"]),
    "pedestal_up": (["cranes up", "crane up", "pedestal up", "crane shot"], [],
                    ["rises", "rising", "moves up"]),
    "pedestal_down": (["cranes down", "crane down", "pedestal down"], [],
                      ["sinks", "sinking", "descends", "moves down"]),
    "pan_left": (["pans left", "pan left", "panning left", "pans to the left"], [], []),
    "pan_right": (["pans right", "pan right", "panning right", "pans to the right"], [], []),
    "tilt_up": ([], [], ["tilts up", "tilt up", "tilting up", "tilts upward"]),
    "tilt_down": ([], [], ["tilts down", "tilt down", "tilting down", "tilts downward"]),
    "whip": (["whip pans", "whip pan", "swish pan"], [], []),
    "orbit": (["orbit shot", "arc shot"], [],
              ["arcs around", "circles around", "orbits", "orbit around", "revolves around",
               "arcs", "circles"]),
    "zoom_in": (["zooms in", "zoom in", "zooming in"], [], []),
    "zoom_out": (["zooms out", "zoom out", "zooming out"], [], []),
    "crash": (["crash zooms", "crash zoom", "crash zooming"], [], []),
    "dolly_zoom": (["dolly zoom", "vertigo effect"], [], ["pushes in while the lens zooms out"]),
    "follow": (["tracking shot", "follow shot"], [],
               ["tracks behind", "trails behind", "follows", "tracks"]),
    "roll": (["dutch angle", "tilted horizon"], [], ["tilts the horizon", "rolls", "rolling"]),
    "fly": (["fpv", "flythrough", "fly through"], [], ["flies forward", "flying through", "flies"]),
}
#: written with a hyphen to count (see above)
HYPHEN_ONLY = frozenset(w for fam in FAMILY_STEMS.values() for w in fam[1])
#: counts only with "camera" / "shot" earlier in the same sentence. The moves' everyday verbs, and
#: the short ways to say a size or an angle that are everyday words too ("close up the shutters",
#: "light from overhead", "she comes from behind")
AMBIGUOUS_TERMS = frozenset(
    {w for fam in FAMILY_STEMS.values() for w in fam[2]}
    | {"close up", "overhead", "from below", "head on", "from behind"})
#: These are also a size or an angle when a picture noun follows them ("a close up of a face",
#: "an overhead shot", "head on view") — with no camera word earlier in the sentence either
PICTURE_NOUNS = frozenset({"shot", "portrait", "photo", "photograph", "view", "image", "picture",
                           "frame", "angle"})
FOLLOWS = {"close up": PICTURE_NOUNS | {"of", "on"}, "overhead": PICTURE_NOUNS,
           "from below": PICTURE_NOUNS, "head on": PICTURE_NOUNS, "from behind": PICTURE_NOUNS}


def _split_locks(phrases: list[str]) -> tuple[list[str], list[str]]:
    """``(unconditional, in a camera sentence only)``: the phrases that say the value wherever they
    stand, and the everyday ones (AMBIGUOUS_TERMS) that say it only inside a camera sentence."""
    # (the raw form decides: "close-up" with its hyphen is the jargon, "close up" is everyday)
    plain = [x for x in phrases if x.lower() not in AMBIGUOUS_TERMS]
    return plain, [x for x in phrases if x.lower() in AMBIGUOUS_TERMS]


def _family_locks(name: str) -> tuple[list[str], list[str]]:
    strong, hyphen, ambiguous = FAMILY_STEMS[FAMILY_OF[name]]
    return strong + hyphen, ambiguous


def _accept(attr: str, value: Any, canonical: str) -> list[str]:
    """Every phrasing the lint takes as "this value was said" (normalised later)."""
    extra: list = []
    if attr == "side":
        extra = SIDE_ACCEPT.get(value, [])
    elif attr == "height":
        extra = HEIGHT_ACCEPT.get(value, [])
    elif attr == "focus":
        extra = FOCUS_ACCEPT.get(value, [])
    elif attr in ("size", "subject_at", "roll"):
        extra = [x for x in _alts(attr, value) if x != canonical.lower()]
    return [canonical.lower(), *extra]


# --- the Recipe's camera block -------------------------------------------------------

BLOCK_KEYS = ("v", "frame", "attributes", "place", "proven", "translator_rule")
ATTR_KEYS = ("mode", "steps", "phrases", "collapse")


def _nk(key: Any) -> str:
    """A phrase key as the render looks it up: a whole number is its integer ("45.0" -> "45")."""
    try:
        n = float(key)
        return str(int(n)) if n == int(n) else str(key)
    except (TypeError, ValueError):
        return str(key)


def check_block(block: Any) -> dict:
    """A Recipe's ``camera`` block, validated and normalised; :class:`CameraError`
    with the reason. ``{}`` / None = no block.

    ``attributes`` maps an attribute of the shared vocabulary to ``{"mode":
    "words" | "none", "steps": [...], "phrases": {value: text}, "collapse":
    {value: value}}``. ``words`` says the value in the model's own phrase;
    ``steps`` are the values the model has wording for (an asked value snaps to
    the nearest and is reported "close"); ``collapse`` maps a vocabulary value
    to one the model has. ``none`` = the model ignores the attribute: it is not
    sent, and the person is told. Every step needs a phrase (the coverage
    check). ``place`` = ``{"size": "first", "move": "last"}`` — where a forced
    clause goes. ``frame`` (:data:`FRAMES`) = which way the model turns side
    +90: the side steps and phrases are keyed in that frame and render converts
    okuro's side into it. Anything else is refused by name."""
    if block in (None, {}):
        return {}
    if not isinstance(block, dict):
        raise CameraError("camera block: must be an object")
    extra = sorted(set(block) - set(BLOCK_KEYS))
    if extra:
        raise CameraError(f"camera block: unknown key {extra[0]!r}; it has "
                          f"{', '.join(BLOCK_KEYS)}")
    if block.get("v") != V:
        raise CameraError(f"camera block: v must be {V}")
    if block.get("frame") and block["frame"] not in FRAMES:
        raise CameraError(f"camera block: frame {block['frame']!r} is not one of "
                          f"{', '.join(FRAMES)} ({'; '.join(f'{k}: {v}' for k, v in FRAMES.items())})")
    attrs = block.get("attributes")
    if not isinstance(attrs, dict) or not attrs:
        raise CameraError("camera block: attributes must say how at least one attribute is told")
    out_attrs: dict = {}
    for name, spec in attrs.items():
        if name not in IMAGE_ATTRS + ("move",):
            raise CameraError(f"camera block: {name!r} is not an attribute a Recipe tells "
                              f"({', '.join(IMAGE_ATTRS + ('move',))}; speed and amount ride "
                              "inside the move)")
        if not isinstance(spec, dict):
            raise CameraError(f"camera block: {name} must be an object")
        extra = sorted(set(spec) - set(ATTR_KEYS))
        if extra:
            raise CameraError(f"camera block: {name} has no {extra[0]!r}; it has "
                              f"{', '.join(ATTR_KEYS)}")
        mode = spec.get("mode")
        if mode not in MODES:
            raise CameraError(f"camera block: {name} mode is {mode!r}; this version takes "
                              f"{' or '.join(MODES)} (no model files, LoRA or presets yet)")
        if mode == "none":
            out_attrs[name] = {"mode": "none"}
            continue
        steps = spec.get("steps")
        phrases = spec.get("phrases") or {}
        if not isinstance(steps, list) or not steps:
            raise CameraError(f"camera block: {name} in words needs its steps (the values "
                              "the model has wording for)")
        if not isinstance(phrases, dict):
            raise CameraError(f"camera block: {name} phrases must be {{value: text}}")
        numeric = name in LIMITS
        if numeric:
            # whole numbers only, and ONE key per step ("45", never "45.0"): the render looks
            # the phrase up by the nearest step as an integer (fix round M6)
            lo, hi = LIMITS[name]
            whole = []
            for step in steps:
                n = _in_range(step, f"{name} step", lo, hi)
                if n != int(n):
                    raise CameraError(f"camera block: {name} step {step!r} is not a whole number; "
                                      "steps are whole numbers (degrees, millimetres)")
                whole.append(int(n))
            if len(set(whole)) != len(whole):
                raise CameraError(f"camera block: {name} lists a step twice")
            steps = whole
            phrases = {_nk(k): v for k, v in phrases.items()}
        clean_phrases: dict = {}
        for step in steps:
            key = str(step)
            text = phrases.get(key, phrases.get(step))
            if not isinstance(text, str) or not text.strip() or len(text) > 200:
                raise CameraError(f"camera block: {name} step {key!r} has no phrase "
                                  "(1 to 200 characters) — every step needs one")
            one = _norm(text).strip(" .,;:!?")
            if one in PHRASE_STOP:
                raise CameraError(f"camera block: {name} step {key!r} is the single everyday "
                                  f"word {one!r}; the lint reads the whole prompt and cannot "
                                  "tell it from the scene. Use two or more words, "
                                  f"for example '{one} angle'")
            clean_phrases[key] = text.strip()
        extra = sorted(str(k) for k in phrases if str(k) not in clean_phrases)
        if extra:
            raise CameraError(f"camera block: {name} has a phrase for {extra[0]!r}, "
                              "which is not one of its steps")
        legal = _values(name)
        if legal and not numeric and any(str(s) not in {str(v) for v in legal} for s in steps):
            raise CameraError(f"camera block: {name} steps must come from {legal}")
        collapse = spec.get("collapse") or {}
        if not isinstance(collapse, dict):
            raise CameraError(f"camera block: {name} collapse must be {{value: value}}")
        for src, dst in collapse.items():
            if str(dst) not in clean_phrases:
                raise CameraError(f"camera block: {name} collapses {src!r} to {dst!r}, "
                                  "which is not one of its steps")
        out_attrs[name] = {"mode": "words", "steps": list(steps), "phrases": clean_phrases,
                           **({"collapse": {str(k): str(v) for k, v in collapse.items()}}
                              if collapse else {})}
    place = block.get("place") or {}
    if not isinstance(place, dict) or any(v not in ("first", "last") for v in place.values()):
        raise CameraError("camera block: place is {attribute: 'first' | 'last'}")
    proven = block.get("proven")
    if proven is not None and not isinstance(proven, dict):
        raise CameraError("camera block: proven must be an object")
    rule = block.get("translator_rule")
    if rule is not None and (not isinstance(rule, str) or not rule.strip() or len(rule) > 300):
        raise CameraError("camera block: translator_rule is one short sentence (1 to 300 characters) "
                          "that tells the writer which of the Recipe's own shot rules yield to a "
                          "camera the person set")
    return {"v": V, **({"frame": str(block["frame"])} if block.get("frame") else {}),
            "attributes": out_attrs, **({"place": dict(place)} if place else {}),
            **({"translator_rule": rule.strip()} if rule else {}),
            **({"proven": proven} if proven else {})}


# --- render --------------------------------------------------------------------------

def _requested(camera: dict, attr: str) -> Any:
    return camera["shot"][attr] if "shot" in camera else (
        camera["move"].get("name") if attr == "move" else camera["move"].get(attr))


def _from_block(attr: str, requested: Any, spec: dict, frame: Optional[str] = None) -> dict:
    """One attribute told by a Recipe's own phrases: badge close / words / none.

    ``frame`` (the block's, :data:`FRAMES`) applies to ``side``: the steps and
    phrases are keyed in the model's frame, so okuro's side is converted into it
    to find the phrase (:func:`to_frame`) and the step found is read back in
    okuro's frame — what ``value`` says is always okuro's side, the subject's own."""
    steps = spec["steps"]
    phrases = spec["phrases"]
    if attr in LIMITS:
        wrap = 360 if attr == "side" else None
        turned = attr == "side" and frame == FRAME_SUBJECT_LEFT
        asked = to_frame(requested, frame) if turned else requested
        got = _nearest(asked, tuple(int(s) for s in steps), wrap=wrap)
        key = str(got)
        ours = from_frame(got, frame) if turned else got
        close = ours != requested
        what = f"asked {requested:g}, this model has {ours:g}"
        if turned and got != ours:
            what += (f" (it turns the other way: its {got:g} is the subject's own "
                     f"{ours:g})")
        text = phrases[key]
        return {"badge": "close" if close else "words", "value": str(ours), "text": text,
                "lock": text.lower(), "note": what}
    else:
        key = str(requested)
        close = False
        what = ""
        if attr == "subject_at":
            key = _region(requested)
        if key not in phrases:
            got = (spec.get("collapse") or {}).get(key)
            if got is None:
                return {"badge": "none", "value": None, "text": None, "lock": None,
                        "note": f"this model has no wording for {key}"}
            close, what, key = True, f"asked {key}, this model has {got}", got
    text = phrases[key]
    return {"badge": "close" if close else "words", "value": key, "text": text,
            "lock": text.lower(), "note": what or "said in the model's own words"}


def render(camera: dict, block: Optional[dict] = None) -> dict:
    """The clauses of a VALIDATED camera for one Recipe (``block`` = its
    normalised ``camera`` block, or None/{} for a Recipe without one).

    ``{"attrs": [{attr, requested, sent, badge, note, text}], "clauses":
    [{attr, text, lock}], "sentence", "place": {attr: first|last}}``. Every set
    attribute appears in ``attrs`` with a badge: nothing is dropped silently.
    No block: the generic English, every badge "words"."""
    block = block or {}
    specs = block.get("attributes") or {}
    attrs, clauses = [], []
    for attr in camera["set"]:
        requested = _requested(camera, attr)
        spec = specs.get(attr)
        if attr in ("speed", "amount"):
            # told inside the move's clause. A Recipe's own move phrase is fixed text with no
            # place for a speed or an amount, and a move the model ignores sends nothing: say
            # so (badge none), never "said with the move" for a clause that does not carry it
            move_spec = specs.get("move")
            if move_spec:
                why = ("this model ignores the move, so nothing about it is sent"
                       if move_spec["mode"] == "none" else
                       "this model's wording for the move has no place for it")
                attrs.append({"attr": attr, "requested": requested, "sent": None,
                              "badge": "none", "note": why, "text": None})
            else:
                attrs.append({"attr": attr, "requested": requested, "sent": requested,
                              "badge": "words", "note": "said with the move", "text": None})
            continue
        if spec and spec["mode"] == "none":
            item = {"badge": "none", "value": None, "text": None, "lock": None,
                    "note": "this model ignores it; not sent"}
        elif spec:
            item = _from_block(attr, requested, spec, block.get("frame"))
        else:
            g = _generic(attr, requested, camera)
            item = {**g, "badge": "words",
                    "note": ("plain English; this model's camera data does not cover it"
                             if block else "plain English; this model has no camera data")}
            if attr == "side" and g["value"] != requested:
                item["note"] += f" (asked {requested}, said as {g['value']})"
        attrs.append({"attr": attr, "requested": requested, "sent": item["value"],
                      "badge": item["badge"], "note": item["note"], "text": item["text"]})
        if item["text"]:
            clauses.append({"attr": attr, "text": item["text"], "lock": item["lock"],
                            "locks": item.get("locks") or ([] if item.get("locks_ctx") else [item["lock"]]),
                            "locks_ctx": item.get("locks_ctx") or []})
    place = {a: "last" if a == "move" else "first" for a in ("size", "side", "height", "lens",
                                                              "subject_at", "roll", "focus",
                                                              "move")}
    place.update(block.get("place") or {})
    return {"attrs": attrs, "clauses": clauses,
            "sentence": sentence(camera), "place": place}


def sentence(camera: dict) -> str:
    """The person's read-back, in plain English: what they set, in their words."""
    if "move" in camera:
        s = SH.shot(camera["move"]["name"])
        bits = [s["name"]]
        if "speed" in camera["set"]:
            bits.append(camera["move"]["speed"])
        if "amount" in camera["set"]:
            bits.append(f"{round(camera['move']['amount'] * 100)} percent")
        return ", ".join(bits) + "."
    shot, bits = camera["shot"], []
    if "side" in shot:
        bits.append("from " + SIDE_PHRASE[_nearest(shot["side"], SIDE_STEPS, 360)][len("seen from "):])
    if "height" in shot:
        bits.append("camera " + {-30: "low", 0: "at eye level", 30: "raised", 60: "high",
                                 90: "overhead"}[_nearest(shot["height"], HEIGHT_STEPS)])
    if "size" in shot:
        bits.append(SIZE_PHRASE[shot["size"]])
    if "lens" in shot:
        bits.append(f"{shot['lens']} mm lens")
    if "subject_at" in shot:
        bits.append(_region_phrase(_region(shot["subject_at"])))
    if "roll" in shot:
        bits.append(_roll_phrase(shot["roll"]))
    if "focus" in shot:
        bits.append(FOCUS_PHRASE[shot["focus"]])
    text = ", ".join(bits)
    return (text[:1].upper() + text[1:] + ".") if text else ""


# --- lint -----------------------------------------------------------------------------

def _norm(text: str) -> str:
    out = re.sub(r"[\s\-]+", " ", str(text or "").lower().replace("’", "'"))
    return re.sub(r"(\d) mm\b", r"\1mm", out)


def _hay(text: str) -> str:
    """The text the lint reads: lower case, one space between words, hyphens KEPT ("push-in" is
    camera jargon, "push in" is not) and punctuation kept (a sentence ends at . ! ?)."""
    out = re.sub(r"\s+", " ", str(text or "").lower().replace("’", "'"))
    return re.sub(r"(\d) mm\b", r"\1mm", out)


def _pat(phrase: str) -> str:
    """The pattern of a phrase: its words joined by a space OR a hyphen — except a stem that is
    jargon only with its hyphen (HYPHEN_ONLY), which needs it."""
    if phrase in HYPHEN_ONLY:
        return r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
    return (r"(?<![a-z0-9])" + r"[\s\-]+".join(re.escape(w) for w in phrase.split())
            + r"(?![a-z0-9])")


_CAMERA_WORD = re.compile(r"\b(?:camera|shot)\b")


#: how many words before an everyday verb "camera" / "shot" may stand and still make it camera language
CONTEXT_WORDS = 8


def _camera_context(hay: str, start: int) -> bool:
    """Does "camera" or "shot" stand earlier in the SAME sentence as ``start`` (a sentence ends at
    . ! ?), within :data:`CONTEXT_WORDS` words of it? Both: "she looks toward the camera, blinks,
    holds still, her chest rising" is a person and a lens, not a camera move."""
    cut = max(hay.rfind(c, 0, start) for c in ".!?")
    near = hay[cut + 1:start].split()[-CONTEXT_WORDS:]
    return bool(_CAMERA_WORD.search(" ".join(near)))


def _found(hay: str, phrase: str, own: bool, strict: bool = False) -> list[tuple]:
    """Where ``phrase`` stands in ``hay``: ``(start, end, own, phrase)`` for each place it counts —
    an AMBIGUOUS term only with camera context in its sentence (or "close up" before a picture noun).
    ``strict`` (the PERSON'S words, :func:`own_conflicts`): every phrase is read that way, the
    jargon too, unless it carries the camera word itself ("tracking shot", "static camera") —
    "a frying pan left on the stove" and "a handheld microphone" are scenes, not camera moves."""
    out = []
    loose = phrase in AMBIGUOUS_TERMS or (strict and not _CAMERA_WORD.search(phrase))
    for m in re.finditer(_pat(phrase), hay):
        if (loose and "-" not in hay[m.start():m.end()]
                and not _camera_context(hay, m.start())):
            # (a hyphenated form — "close-up", "push-in" — is the jargon, not the everyday words)
            nxt = hay[m.end():].split(" ", 2)
            follows = (len(nxt) > 1 and nxt[1].strip(".,;:!?") in FOLLOWS.get(phrase, ()))
            if not follows:
                continue
        out.append((m.start(), m.end(), own, phrase))
    return out


def _competitors(rendered: dict, camera: dict, block: Optional[dict]) -> dict[str, list[dict]]:
    """attribute -> the rivals of the value that was asked: ``{phrase, source}``, ``source``
    "generic" (okuro's own vocabulary) or "block" (the Recipe's phrases)."""
    specs = (block or {}).get("attributes") or {}
    out: dict = {}
    for item in rendered["attrs"]:
        attr, sent = item["attr"], item["sent"]
        if attr in ("speed", "amount") or sent is None:
            continue
        spec = specs.get(attr)
        found: list[dict] = []
        if attr == "move":
            mine = FAMILY_OF.get(str(sent))
            allowed = {mine} | INCLUDES.get(mine, set())
            for fam, (strong, hyphen, ambiguous) in FAMILY_STEMS.items():
                if fam in allowed:
                    continue
                found += [{"phrase": w if w in HYPHEN_ONLY else _norm(w), "source": "generic"}
                          for w in strong + hyphen + ambiguous]
        elif attr != "lens":
            for v in _values(attr):
                if str(v) != str(sent):
                    found += [{"phrase": _norm(w), "source": "generic"}
                              for w in _accept(attr, v, _alts(attr, v)[0] if _alts(attr, v) else str(v))]
        if spec and spec["mode"] == "words":
            found += [{"phrase": _norm(t), "source": "block"}
                      for k, t in spec["phrases"].items() if k != str(sent)]
        out[attr] = found
    return out


def lint(text: str, rendered: dict, camera: dict, block: Optional[dict] = None,
         words: Optional[str] = None) -> dict:
    """Does the text that will be SENT say each locked clause (in any of its accepted
    phrasings) and no other value of the same attribute? ``{"ok", "missing": [attr],
    "competing": [{attr, phrase}]}``. Pure, no model.

    The lint reads the whole prompt, scene prose included, so a word counts as camera language
    only where it is one: an everyday verb ("rises", "pushes in", "backs away") counts only with
    "camera" or "shot" earlier in its own sentence, whether it is the move that was asked or a
    rival (:data:`AMBIGUOUS_TERMS`).

    ``words`` = the person's own words. This lint is for what the WRITER did: a rival that stands
    in the person's words, as many times as they put it there, is theirs and is not counted — a
    scene ("a full body wetsuit", "a frying pan left on the stove") or a camera they stated ("the
    camera pans left"). The writer cannot fix either, so neither earns a retry; the camera the
    person stated is checked directly by :func:`own_conflicts`, whatever the writer did with it."""
    hay = _hay(text)
    theirs = _hay(words)
    competitors = _competitors(rendered, camera, block)
    missing, competing = [], []
    for clause in rendered["clauses"]:
        attr = clause["attr"]
        every = (clause.get("locks") or []) + (clause.get("locks_ctx") or []) or [clause["lock"]]
        locks = [x if x in HYPHEN_ONLY else _norm(x) for x in every]
        cands: list[tuple] = []
        for lock in locks:
            if attr == "lens":
                cands += [(m.start(), m.end(), True, lock)
                          for m in re.finditer(re.escape(lock) + r"(?!\d)", hay)]
            else:
                cands += _found(hay, lock, True)
        for rival in competitors.get(attr, []):
            found = _found(hay, rival["phrase"], False)
            if theirs and found:
                # as many places as the person's own words put it there are THEIRS, whatever they
                # are (a scene: "frying pan left"; or a camera they stated: own_conflicts says so,
                # the writer cannot fix it). One the writer ADDED still counts.
                found = found[len(re.findall(_pat(rival["phrase"]), theirs)):]
            cands += found
        # longest stretch first, each stretch of text claimed once: "medium close-up" is not a
        # "close-up" that was asked for
        taken, spans = [False] * len(hay), []
        for start, end, own, phrase in sorted(cands, key=lambda c: (-(c[1] - c[0]), c[0])):
            if not any(taken[start:end]):
                taken[start:end] = [True] * (end - start)
                spans.append((own, phrase))
        if attr == "lens":
            own_mm = locks[0]
            for m in re.finditer(r"(?<![a-z0-9])(\d{2,3}) ?mm(?![a-z0-9])", hay):
                if m.group(1) + "mm" != own_mm and m.group(1) != own_mm.replace("mm", ""):
                    competing.append({"attr": attr, "phrase": m.group(0)})
        if not any(own for own, _ in spans):
            missing.append(attr)
        seen: set = set()
        for own, phrase in spans:
            if not own and phrase not in seen:
                seen.add(phrase)
                competing.append({"attr": attr, "phrase": phrase})
    return {"ok": not missing and not competing, "missing": missing, "competing": competing}


def _lens_own(theirs: str, camera: dict) -> list[dict]:
    """A lens other than the one set, in the person's words: only "35mm lens" — "shot on 35mm
    film" names a film stock, not a lens."""
    mine = f"{int(camera['shot']['lens'])}mm" if "lens" in (camera.get("set") or []) else None
    if not mine:
        return []
    return [{"attr": "lens", "phrase": m.group(1) + "mm lens"}
            for m in re.finditer(r"(?<![a-z0-9])(\d{2,3}) ?mm lens(?![a-z0-9])", theirs)
            if m.group(1) + "mm" != mine]


def own_conflicts(words: Optional[str], rendered: dict, camera: dict,
                  block: Optional[dict] = None) -> list[dict]:
    """The camera the PERSON'S OWN words state, against the camera they set: ``[{attr, phrase,
    own: True}]`` for each attribute where their words say another value. Checked on the words
    themselves, never through what a writer made of them (a writer may drop the phrase, keep it
    or move it). A rival counts only as a camera statement — with "camera" or "shot" earlier in its
    sentence, in the hyphenated jargon form ("close-up", "push-in"), or in a phrase that carries
    the camera word ("tracking shot") — so "a frying pan left on the stove", "a handheld
    microphone" and "she zooms in on her phone" are scenes and say nothing. Pure, no model."""
    theirs = _hay(words)
    if not theirs.strip():
        return []
    competitors = _competitors(rendered, camera, block)
    out: list[dict] = []
    for clause in rendered["clauses"]:
        attr = clause["attr"]
        if attr == "lens":
            out += [{**c, "own": True} for c in _lens_own(theirs, camera)]
            continue
        every = (clause.get("locks") or []) + (clause.get("locks_ctx") or []) or [clause["lock"]]
        cands: list[tuple] = []
        for lock in (x if x in HYPHEN_ONLY else _norm(x) for x in every):
            cands += _found(theirs, lock, True, strict=True)
        for rival in competitors.get(attr, []):
            cands += _found(theirs, rival["phrase"], False, strict=True)
        # longest stretch first, each stretch claimed once ("medium close-up" is no "close-up")
        taken, seen = [False] * len(theirs), set()
        for start, end, mine, phrase in sorted(cands, key=lambda c: (-(c[1] - c[0]), c[0])):
            if not any(taken[start:end]):
                taken[start:end] = [True] * (end - start)
                if not mine and phrase not in seen:
                    seen.add(phrase)
                    out.append({"attr": attr, "phrase": phrase, "own": True})
    return out


def force(text: str, rendered: dict, missing: list[str]) -> str:
    """``text`` with the locked clauses of ``missing`` attributes put in, each at
    its ``place``: first -> before the text (a comma), last -> after (a sentence)."""
    first = [c["text"] for c in rendered["clauses"]
             if c["attr"] in missing and rendered["place"].get(c["attr"]) != "last"]
    last = [c["text"] for c in rendered["clauses"]
            if c["attr"] in missing and rendered["place"].get(c["attr"]) == "last"]
    out = str(text or "").strip()
    if first:
        head = ", ".join(first)
        out = f"{head[:1].upper()}{head[1:]}. {out}".strip() if out else head
    if last:
        if out and out[-1] not in ".!?…":
            out += "."                          # the clause is a sentence of its own
        tail = " ".join(t.rstrip(".") + "." for t in last)
        out = f"{out} {tail}".strip()
    return out


def forced_text(text: str, rendered: dict, camera: dict, block: Optional[dict] = None) -> tuple:
    """(text carrying every locked clause, the lint of the ORIGINAL text, the
    lint of the result). A clause that competes with another value is removed
    only by the translator's retry — forcing adds, never edits the person's prose."""
    before = lint(text, rendered, camera, block)
    out = force(text, rendered, before["missing"]) if before["missing"] else text
    return out, before, lint(out, rendered, camera, block)


# --- the translator's section ------------------------------------------------------------

SECTION_HEAD = ("Camera, set by the person — binding. Each line below must stand in the prompt "
                "with its key words unchanged, once; add no other shot size, camera angle, "
                "lens or camera move:")
RETRY = ("Your last answer broke the camera above ({why}). Write the prompt again and keep every "
         "camera line.")


def section(rendered: dict, rule: Optional[str] = None) -> str:
    """The text the translator's message carries when a camera is set — the
    locked clauses, then the Recipe's own ``translator_rule`` (its line saying which of
    ITS shot rules yield; present only here, in the message of a request with a camera,
    never in the prompt block the writer always gets); empty when nothing is sendable."""
    if not rendered["clauses"]:
        return ""
    text = SECTION_HEAD + "\n" + "\n".join(f"- {c['text']}" for c in rendered["clauses"])
    return text + (f"\nThis Recipe's note: {rule}" if rule else "")


def conflict_notice(result: dict) -> str:
    """What the person is told when the text that was sent still says another value of
    an attribute they set: plain words, from the lint's own findings. The text is sent
    as it stands (okuro never edits the person's prose); the notice is what shows."""
    def said(items):
        return (", ".join(f"'{c['phrase']}'" for c in items),
                ", ".join(sorted({c["attr"].replace("_at", "") for c in items})))

    mine = [c for c in result["competing"] if c.get("own")]
    writer = [c for c in result["competing"] if not c.get("own")]
    lacking = (f" and does not say the {', '.join(result['missing'])} you set"
               if result.get("missing") else "")
    if not mine:
        said_, attrs = said(writer)
        return (f"Your words and the camera disagree: the prompt also says {said_} for {attrs}"
                f"{lacking}. It was sent as it stands. To settle it, change your words or the camera.")
    said_, attrs = said(mine)
    both = ""
    if writer:
        w_said, w_attrs = said(writer)
        both = f", and the prompt also says {w_said} for {w_attrs}"
    return (f"Your words and the camera disagree: your words say {said_} for {attrs}{both}"
            f"{lacking}. Your words stand as written and the camera you set was added. "
            "To settle it, change your words or the camera.")


def retry_note(result: dict, words: Optional[str] = None) -> str:
    """The note that goes with the one retry. It names what broke, and it never quotes the
    PERSON'S OWN WORDS back at the writer (a phrase that stands in them is theirs, not the
    writer's mistake: quoting it made a writer rewrite their scene)."""
    theirs = _hay(words)
    bits = [f"missing {', '.join(result['missing'])}"] if result["missing"] else []
    if result["competing"]:
        attrs = ", ".join(sorted({c["attr"] for c in result["competing"]}))
        quoted = [c["phrase"] for c in result["competing"]
                  if not (theirs and re.search(_pat(c["phrase"]), theirs))]
        bits.append(f"another value of {attrs}"
                    + (" (" + ", ".join(repr(p) for p in quoted) + ")" if quoted else ""))
    return RETRY.format(why="; ".join(bits) or "a clause was changed")


__all__ = ["ATTRS", "BADGES", "CameraError", "HEIGHT_STEPS", "IMAGE_ATTRS", "LENS_STEPS",
           "own_conflicts",
           "SIDE_STEPS", "SIZES", "V", "VIDEO_ATTRS", "check_block", "force", "forced_text",
           "lint", "render", "retry_note", "conflict_notice", "section", "sentence", "validate", "vocabulary",
           "FRAMES", "FRAME_SUBJECT_LEFT", "FRAME_SUBJECT_RIGHT", "VIEWS_SECTION", "from_frame", "to_frame"]
