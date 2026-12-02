# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The VIDEO SHOT LIBRARY of Make's camera control (okuro-produce camera
#          slice S4, design report 17394c70 §3): 26 starter shots in plain
#          words and ONE pure function, ``pose_at(move, t)``, that turns a shot
#          into a camera pose at clip time t (0..1). The looped wireframe
#          preview draws from it; the same function gives the pose track a
#          later check compares against. Geometry only: no model is named here.
# index:
#   SHOTS            (the 26 entries, in the order the picker shows them)
#   SPEEDS / EASES   (the shared speed and ease words)
#   def shot         (an entry by id)
#   def pose_at      (move {name, amount?, speed?, ease?}, t 0..1 -> pose dict)
#   def trace        (n poses over the clip: the requested trace)
# AGENT_HEADER_END -->
"""Shot library and ``pose_at``.

World frame (subject-box widths): the subject stands at the origin, the camera
starts at ``(0, 0, START_Z)`` looking down ``-z``. ``x`` is screen right, ``y``
up. ``yaw`` > 0 looks left, ``pitch`` > 0 looks up, ``roll`` > 0 tilts the
horizon clockwise, ``fov`` is the vertical field of view in degrees. A shot is
a list of ATOMS (one move kind each, run together over the clip); the request's
``amount`` (0..1) scales every atom by the atom's own weight ``w``.

The same arithmetic lives in the browser
(``web/frontend/src/components/produce/camera/pose.ts``); both are held to
``pose-golden.json`` by their tests, so a preview cannot drift from this.
"""
from __future__ import annotations

import math
from typing import Optional

START_Z = 3.0
FOV0 = 50.0
DOLLY_MAX = 2.0     # box widths at amount 1
TRUCK_MAX = 1.5
PEDESTAL_MAX = 1.0
PAN_MAX = 40.0      # degrees
TILT_MAX = 30.0
ARC_MAX = 360.0
ROLL_MAX = 45.0
ZOOM_OCTAVES = 1.5  # fov halves per octave
FOLLOW_MAX = 2.0
FLY_MAX = 3.0
SHAKE_MAX = 0.06

#: speed word -> (share of the clip the move takes, ease it runs with)
SPEEDS = {"slow": (1.0, "smooth"), "steady": (1.0, "linear"),
          "fast": (0.5, "smooth"), "snap": (0.2, "out")}
EASES = ("smooth", "linear", "out")

NEUTRAL = {"x": 0.0, "y": 0.0, "z": START_Z, "yaw": 0.0, "pitch": 0.0, "roll": 0.0,
           "fov": FOV0, "subject_z": 0.0, "shake_x": 0.0, "shake_y": 0.0}


def _a(move: str, dir_: int = 1, w: float = 1.0, speed: Optional[str] = None) -> dict:
    return {"move": move, "dir": dir_, "w": w, **({"speed": speed} if speed else {})}


def _s(id_, name, says, cls, verb, atoms, amount, speed, feels, pitfall="") -> dict:
    return {"id": id_, "name": name, "says": says, "class": cls, "verb": verb,
            "atoms": atoms, "amount": amount, "speed": speed, "feels": feels,
            "pitfall": pitfall, "start": "picture", "duration_s": 5}


#: The starter set, in the report's order (§3.2). ``verb`` is the generic
#: English clause; ``class`` is geometric (slide moves the body, turn rotates in
#: place, lens changes the field of view, around circles the subject).
SHOTS: list[dict] = [
    _s("hold", "Hold still", "The camera does not move.", "feel",
       "The camera stays still, a locked-off static frame", [_a("hold")], 0.0, "steady",
       "calm, observed", "Asking for a still camera is a choice you make here; saying nothing is not the same."),
    _s("handheld", "Handheld", "A small, living shake.", "feel",
       "The camera is handheld, with a slight natural shake", [_a("shake")], 0.4, "steady",
       "tense, documentary"),
    _s("push_in", "Move closer", "The camera body moves toward the subject.", "slide",
       "The camera pushes in toward the subject", [_a("dolly", 1)], 0.5, "steady",
       "focus, intimacy", "Not a zoom: the view changes as the camera moves."),
    _s("pull_out", "Move back", "The camera body moves away from the subject.", "slide",
       "The camera pulls back from the subject", [_a("dolly", -1)], 0.5, "steady",
       "distance, release"),
    _s("creep_in", "Creep in", "A slow, small move closer.", "slide",
       "The camera creeps slowly toward the subject", [_a("dolly", 1)], 0.2, "slow",
       "unease, anticipation"),
    _s("rush_in", "Rush in", "A fast move closer.", "slide",
       "The camera rushes in toward the subject", [_a("dolly", 1)], 0.8, "fast",
       "urgency, shock"),
    _s("reveal", "Reveal", "Back away and rise to show the scene.", "composite",
       "The camera pulls back and rises to reveal the scene",
       [_a("dolly", -1), _a("pedestal", 1, 0.6)], 0.6, "slow", "scale, discovery"),
    _s("slide_left", "Slide left", "The camera body moves sideways to the left.", "slide",
       "The camera slides to the left", [_a("truck", -1)], 0.5, "steady", "scanning"),
    _s("slide_right", "Slide right", "The camera body moves sideways to the right.", "slide",
       "The camera slides to the right", [_a("truck", 1)], 0.5, "steady", "scanning"),
    _s("rise", "Rise", "The camera body moves up.", "slide",
       "The camera rises upward", [_a("pedestal", 1)], 0.5, "slow", "hope, overview"),
    _s("sink", "Sink", "The camera body moves down.", "slide",
       "The camera sinks downward", [_a("pedestal", -1)], 0.5, "slow", "weight, defeat"),
    _s("look_left", "Look left", "The camera turns left, staying in place.", "turn",
       "The camera pans left", [_a("pan", 1)], 0.5, "steady", "attention shifts"),
    _s("look_right", "Look right", "The camera turns right, staying in place.", "turn",
       "The camera pans right", [_a("pan", -1)], 0.5, "steady", "attention shifts"),
    _s("look_up", "Look up", "The camera tilts up, staying in place.", "turn",
       "The camera tilts up", [_a("tilt", 1)], 0.5, "steady", "awe"),
    _s("look_down", "Look down", "The camera tilts down, staying in place.", "turn",
       "The camera tilts down", [_a("tilt", -1)], 0.5, "steady", "inspection"),
    _s("whip_look", "Whip look", "A very fast turn to the side.", "composite",
       "The camera whip-pans sharply to the side", [_a("pan", 1, 1.0, "snap")], 0.9, "snap",
       "surprise, transition"),
    _s("half_circle_left", "Half circle left", "The camera circles half way round the subject, to the left.",
       "around", "The camera arcs around the subject to the left", [_a("arc", -1)], 0.5,
       "steady", "reveals all sides", "A wider arc shows more sides of the subject and moves the camera further."),
    _s("half_circle_right", "Half circle right", "The camera circles half way round the subject, to the right.",
       "around", "The camera arcs around the subject to the right", [_a("arc", 1)], 0.5,
       "steady", "reveals all sides", "A wider arc shows more sides of the subject and moves the camera further."),
    _s("full_circle", "Full circle", "The camera circles once around the subject.", "around",
       "The camera circles all the way around the subject", [_a("arc", 1)], 1.0, "steady",
       "heroic, epic", "A full circle ends where it began: the first and last frame look alike."),
    _s("zoom_in", "Zoom in", "The lens zooms in; the camera does not move.", "lens",
       "The camera zooms in", [_a("zoom", 1)], 0.5, "steady", "scrutiny",
       "Not a move closer: nothing shifts in perspective."),
    _s("zoom_out", "Zoom out", "The lens zooms out; the camera does not move.", "lens",
       "The camera zooms out", [_a("zoom", -1)], 0.5, "steady", "context",
       "Not a move back: nothing shifts in perspective."),
    _s("crash_zoom", "Crash zoom", "A sudden fast zoom in.", "composite",
       "The camera crash-zooms in fast", [_a("zoom", 1, 1.0, "snap")], 0.8, "snap",
       "shock, comedy"),
    _s("dolly_zoom", "Dolly zoom", "Move closer while zooming out: the background stretches.",
       "composite", "The camera pushes in while the lens zooms out, a dolly zoom",
       [_a("dolly", 1), _a("zoom", -1)], 0.6, "steady", "vertigo, dread"),
    _s("follow", "Follow", "The camera trails the subject as it moves away.", "composite",
       "The camera follows the subject, tracking behind it", [_a("follow", 1)], 0.5, "steady",
       "pursuit", "A meaning more than a geometry: hard to measure."),
    _s("tilt_horizon", "Tilt the horizon", "The camera rolls so the horizon slants.", "feel",
       "The camera rolls, tilting the horizon", [_a("roll", 1)], 0.4, "slow",
       "disorientation"),
    _s("fly_through", "Fly through", "The camera flies forward through the scene.", "composite",
       "The camera flies forward through the scene", [_a("fly", 1)], 0.7, "fast", "thrill"),
]

_BY_ID = {s["id"]: s for s in SHOTS}


def shot(id_: str) -> Optional[dict]:
    """The library entry ``id_``, or None."""
    return _BY_ID.get(str(id_))


def _progress(u: float, speed: str, ease: Optional[str]) -> float:
    span, own = SPEEDS.get(speed, SPEEDS["steady"])
    x = max(0.0, min(1.0, u / span))
    kind = ease if ease in EASES else own
    if kind == "smooth":
        return x * x * (3.0 - 2.0 * x)
    if kind == "out":
        return 1.0 - (1.0 - x) ** 3
    return x


def pose_at(move: dict, t: float) -> dict:
    """The camera pose ``t`` (0..1 of the clip) into ``move``.

    ``move`` = ``{"name": <library id>, "amount"?: 0..1, "speed"?, "ease"?}``;
    an absent ``amount`` / ``speed`` is the entry's own. Pure and deterministic:
    the same inputs give the same floats everywhere (rounded to 6 places).
    ``ValueError`` for a name the library lacks."""
    entry = shot((move or {}).get("name"))
    if entry is None:
        raise ValueError(f"no shot named {(move or {}).get('name')!r}")
    u = max(0.0, min(1.0, float(t)))
    amount = entry["amount"] if move.get("amount") is None else float(move["amount"])
    amount = max(0.0, min(1.0, amount))
    job_speed = move.get("speed")
    p = dict(NEUTRAL)
    for atom in entry["atoms"]:
        kind, d = atom["move"], atom["dir"]
        a = max(0.0, min(1.0, amount * atom["w"]))
        speed = atom.get("speed") if job_speed is None else job_speed
        prog = _progress(u, speed or entry["speed"], move.get("ease"))
        k = a * prog
        if kind == "shake":
            p["shake_x"] += a * SHAKE_MAX * math.sin(2 * math.pi * 7 * u) \
                + a * SHAKE_MAX * 0.5 * math.sin(2 * math.pi * 13 * u)
            p["shake_y"] += a * SHAKE_MAX * math.sin(2 * math.pi * 9 * u)
        elif kind == "dolly":
            p["z"] -= d * k * DOLLY_MAX
        elif kind == "truck":
            p["x"] += d * k * TRUCK_MAX
        elif kind == "pedestal":
            p["y"] += d * k * PEDESTAL_MAX
        elif kind == "pan":
            p["yaw"] += d * k * PAN_MAX
        elif kind == "tilt":
            p["pitch"] += d * k * TILT_MAX
        elif kind == "arc":
            th = math.radians(d * k * ARC_MAX)
            p["x"] += START_Z * math.sin(th)
            p["z"] += START_Z * math.cos(th) - START_Z
            p["yaw"] += math.degrees(th)
        elif kind == "zoom":
            p["fov"] *= 2.0 ** (-d * k * ZOOM_OCTAVES)
        elif kind == "roll":
            p["roll"] += d * k * ROLL_MAX
        elif kind == "follow":
            p["z"] -= k * FOLLOW_MAX
            p["subject_z"] -= k * FOLLOW_MAX
        elif kind == "fly":
            p["z"] -= k * FLY_MAX
            p["yaw"] += 6.0 * a * math.sin(2 * math.pi * 1.5 * u)
            p["y"] += 0.15 * a * math.sin(2 * math.pi * 2.0 * u)
    return {key: round(val, 6) for key, val in p.items()}


def trace(move: dict, n: int = 25) -> list[dict]:
    """``n`` (>= 2) poses evenly over the clip — the requested trace."""
    n = max(2, int(n))
    return [pose_at(move, i / (n - 1)) for i in range(n)]


__all__ = ["EASES", "NEUTRAL", "SHOTS", "SPEEDS", "pose_at", "shot", "trace"]
