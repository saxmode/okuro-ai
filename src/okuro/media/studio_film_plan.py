# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A FILM'S SHOTS ON THE STUDIO RUNNER (Film plan A2). Each shot of a
#          film (media/studio_films) compiles to a fragment of ONE Studio flow
#          (studio_flows) that the existing runner makes (studio_flow job,
#          studio_takes): a KEYFRAME step — the live Module that puts a picture
#          and words into a picture — then a CLIP step — the live Module that
#          puts a picture and words into a clip, its picture port fed by the
#          keyframe's CHOSEN take. Both steps are picked from the live palette
#          and the "use as" coverage (media/use_as_coverage) only, never by a
#          Module's name (owner rule 2026-11-07): output medium, a words port,
#          a start-picture port the coverage reads exactly, no other required
#          port; ranked by readiness, then by how well it honours who and where.
#          Per role (start picture, each who, where) and per step the TRUTH
#          BADGE is the coverage's own: exact / by words / not possible — a kept
#          thing whose picture IS the start picture is exact; a role the
#          coverage reads through a role PORT gets the kept thing's main
#          picture there (exact); a role taken by words gets one line of words
#          (its name and its locked facts); a role no step can take is said,
#          never sent. The clip's length is the shot's seconds SNAPPED to what
#          the clip step makes (make.format_bounds_view: Make's own offers over
#          its Ready models' Recipes). APPROVAL = takes: choose / lock. A shot
#          that starts from the shot before takes that shot's LOCKED clip — its
#          last frame, taken by THE frame path (studio_readable.frame_asset:
#          derived at insert, out of Made, deleted with its clip); a chosen or
#          rejected take never is. The film's CUT (the seam for the join, A4)
#          is the ordered locked clip takes, read from the takes store — the
#          one truth, never copied.
# index:
#   STEP_KEY / STEP_CLIP / SHOT_ROLES / HOW_WORDS / START_NOT_CHOSEN / … (plain words)
#   node_ids · class Port (palette / coverage / bounds / cast / asset / chosen / node_view /
#   last_frame — the seam tests replace) · choose_step · snap · badge_of · shot_roles ·
#   words_of · keeps_of (A3's seam: a step's kept facts, pinned on its node) · start_of ·
#   plan (the pure view of every shot) · build_doc · marker (whose flow: only this planner
#   writes it) · cut
#   sync_flow (compile + write the film's flow, strict CAS) · view (GET) · run · take_action ·
#   new_take
# AGENT_HEADER_END -->
"""A film's shots, compiled onto the Studio runner: keyframe -> clip per shot."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from okuro.media import use_as as U

log = logging.getLogger("okuro.media.studio_film_plan")

STEP_KEY, STEP_CLIP = "key", "clip"
STEPS = (STEP_KEY, STEP_CLIP)
#: what each step puts out (the palette's output medium)
STEP_OUTPUT = {STEP_KEY: "image", STEP_CLIP: "video"}
#: what a step is called on the page
STEP_NAME = {STEP_KEY: "Keyframe", STEP_CLIP: "Clip"}
#: the roles a shot gives its steps besides its start picture (catalogue ids):
#: the steps are ranked by how they honour these
SHOT_ROLES = ("person", "place")
START_ROLE = "start_frame"
#: a badge's ``how`` in the page's words
HOW_WORDS = {U.EXACT: "exact", U.BY_WORDS: "by words", U.NONE: "not possible",
             U.TWO_STEP: "not possible"}
_SCORE = {U.EXACT: 2, U.BY_WORDS: 1, U.TWO_STEP: 0, U.NONE: 0}
#: why a shot cannot run yet, in plain words
START_NOT_CHOSEN = "choose where this shot starts"
NO_CHANGE = "say in words what changes in this shot"
WAITS_FOR_LOCK = "waits until you lock the clip of shot {n}"
NO_FRAME = "okuro could not take the last frame of shot {n}'s clip ({why})"
NO_STEP = {STEP_KEY: "no live step here can put a picture and words into a new picture",
           STEP_CLIP: "no live step here can put a picture and words into a clip"}
CLIP_LOCKED = "its clip is locked: it keeps its chosen take"
NO_PORT_LEFT = "no picture port is left for it on this step"
TWO_STEPS_SAYS = "it needs two steps, which shots do not plan yet"
START_EXACT_SAYS = "its picture is the start picture"
KEYFRAME_SAYS = "the keyframe's chosen take is the clip's start picture"
FILM_FLOW_PREFIX = "Film · "


class Blocked(ValueError):
    """A run of the film's shots that cannot start (HTTP 409 ``nothing_to_run``):
    every shot asked for is blocked or locked; ``skipped`` says why per shot."""

    def __init__(self, skipped: list[dict]):
        super().__init__("; ".join(f"shot {s['n']}: {s['says']}" for s in skipped)
                         or "the film has no shot to run")
        self.skipped = skipped


def node_ids(shot_id: str) -> dict:
    """The stable node ids of one shot in the film's flow — its takes hang on
    them, so a shot keeps its takes when the film is planned again."""
    p = f"shot-{shot_id}-"
    return {"start": p + "start", STEP_KEY: p + "key", "key_words": p + "key-words",
            STEP_CLIP: p + "clip", "clip_words": p + "clip-words"}


# --- what the plan reads (the seam) ---------------------------------------------------------

class Port:
    """What planning a film reads: the live palette (studio_runs.palette: the
    scope's ability snapshot, Make's readiness), the "use as" coverage of a
    Module, what the clip step makes of its length knob (Make's own offers),
    the scope's cast and Made, the film's takes, and THE frame path. Tests
    pass a fake."""

    def __init__(self):
        self._amap: Optional[dict] = None
        self._pal: Optional[list] = None

    def _map(self) -> dict:
        if self._amap is None:
            from okuro.ai_models import ability_snapshot
            from okuro.media import make

            self._amap = ability_snapshot.snapshot(build=make.QUEUE._map)
        return self._amap

    def palette(self) -> list[dict]:
        if self._pal is None:
            from okuro.media.studio_runs import palette

            self._pal = palette(self._map())
        return self._pal

    def coverage(self, module: str) -> dict:
        from okuro.media.use_as_coverage import coverage

        try:
            return coverage(module)
        except Exception as exc:  # noqa: BLE001 — a Module this scope cannot read: no badges
            log.debug("coverage of %s unreadable: %s", module, exc)
            return {}

    def bounds(self, module: str) -> dict:
        """``{knob: {range, offers}}`` — what Make offers of each range format
        of the Module (make.format_bounds_view)."""
        from okuro.ai_models import recipes as R
        from okuro.media import make

        row = next((r for r in self._map().get("abilities") or [] if r.get("id") == module), None)
        mod = R.get_module(module)
        if row is None or mod is None:
            return {}
        try:
            return make.format_bounds_view(module, mod, row)
        except Exception as exc:  # noqa: BLE001 — no offers: the Module's own default
            log.debug("format bounds of %s unreadable: %s", module, exc)
            return {}

    def cast(self, cast_id: str) -> Optional[dict]:
        from okuro.media import studio_cast

        return studio_cast.get(cast_id)

    def asset(self, asset_id: str) -> Optional[dict]:
        from okuro.assets import store

        return store.get_asset(asset_id)

    def chosen(self, flow_id: Optional[str]) -> dict:
        from okuro.media import studio_runs

        return studio_runs.chosen_takes(flow_id) if flow_id else {}

    def node_view(self, flow_id: str, node_id: str) -> dict:
        from okuro.media import studio_runs

        return studio_runs.node_view(flow_id, node_id, pal=self.palette())

    def last_frame(self, clip_asset: str) -> str:
        """The clip's last frame as a derived picture (THE frame path) — its id."""
        from pathlib import Path

        from okuro.assets import store
        from okuro.media import studio_readable as SR

        row = store.get_asset(clip_asset)
        found = store.resolve_file(row) if row else None
        if found is None:
            raise SR.CannotDerive("the clip's file is gone")
        return SR.frame_asset(Path(found), clip_asset, way=SR.LAST_FRAME_WAY, last=True,
                              for_="next_shot", title="the last frame of a shot", folder="shots")


# --- choosing the steps -----------------------------------------------------------------

def _start_port(entry: dict, cov: dict) -> Optional[str]:
    """The port the coverage reads the start picture through, when it is a
    picture port of the entry."""
    b = cov.get(START_ROLE) or {}
    port = (b.get("via") or {}).get("port")
    if b.get("how") != U.EXACT or not port:
        return None
    return port if any(p["port"] == port and p.get("media") == "image"
                       for p in entry.get("inputs") or []) else None


def choose_step(step: str, pal: list[dict], port: Port) -> Optional[dict]:
    """The live Module for one step (``key`` or ``clip``), from the palette and
    the coverage only: it puts out the step's medium, takes words, reads a
    start picture exactly, and needs nothing else; ranked runnable first, then
    by how it honours who and where, then palette order. None: no Module here
    can. ``{step, module, name, runnable, says, picture_port, text_port,
    coverage}``."""
    want = STEP_OUTPUT[step]
    found = []
    for i, entry in enumerate(pal):
        if entry.get("output") != want:
            continue
        text = next((p["port"] for p in entry.get("inputs") or [] if p.get("media") == "text"), None)
        if text is None:
            continue
        cov = port.coverage(entry["module"])
        pic = _start_port(entry, cov)
        if pic is None:
            continue
        if any(p.get("required") and p["port"] not in (text, pic) for p in entry.get("inputs") or []):
            continue
        score = sum(_SCORE.get((cov.get(r) or {}).get("how"), 0) for r in SHOT_ROLES)
        found.append(((0 if entry.get("runnable") else 1, -score, i),
                      {"step": step, "module": entry["module"], "name": entry.get("name"),
                       "runnable": bool(entry.get("runnable")),
                       "says": None if entry.get("runnable") else entry.get("message"),
                       "picture_port": pic, "text_port": text,
                       # its file ports in the Module's order: a picture's number
                       "files": [p["port"] for p in entry.get("inputs") or []
                                 if p.get("media") != "text"],
                       "coverage": cov}))
    return min(found, key=lambda f: f[0])[1] if found else None


def snap(asked: Optional[float], offers: list) -> Optional[float]:
    """The offered value nearest to ``asked`` (the lower one on a tie); None
    when nothing was asked or nothing is offered (the Module's own default)."""
    if asked is None or not offers:
        return None
    return min(offers, key=lambda v: (abs(float(v) - float(asked)), float(v)))


def _length(clip: Optional[dict], port: Port) -> Optional[dict]:
    """The clip step's length knob and what Make offers of it: ``{knob, range,
    offers}`` — Film's ``seconds`` first (the coverage's own length knob),
    else its first range format; None when it has none."""
    if clip is None:
        return None
    from okuro.media.use_as_coverage import DURATION_PARAM

    bounds = port.bounds(clip["module"])
    if not bounds:
        return None
    knob = DURATION_PARAM if DURATION_PARAM in bounds else sorted(bounds)[0]
    b = bounds[knob] or {}
    return {"knob": knob, "range": list(b.get("range") or []), "offers": list(b.get("offers") or [])}


# --- the badges --------------------------------------------------------------------------

def badge_of(cov: dict, role: str) -> dict:
    """The coverage's badge of one role as the page shows it: ``{how, says,
    port?}`` — ``port`` when the step reads the role through a role port (the
    kept thing's picture goes there)."""
    b = cov.get(role) or {}
    how = b.get("how") or U.NONE
    via = b.get("via") or {}
    if how == U.TWO_STEP:
        return {"how": U.NONE, "says": TWO_STEPS_SAYS}
    out = {"how": how, "says": b.get("evidence") or HOW_WORDS.get(how, how)}
    if how == U.EXACT and via.get("rule") == "role_port" and via.get("port"):
        out["port"] = via["port"]
    return out


def _label(role: str) -> str:
    got = U.get(role)
    return got.label if got else role


def shot_roles(shot: dict, steps: dict, port: Port) -> list[dict]:
    """Every role a shot gives its steps — its start picture, each who, its
    where — with the truth badge per step: ``[{role, label, cast?, name?,
    facts?, picture?, steps: {key: badge | None, clip: badge | None}}]``."""
    out = []
    start = shot.get("start") or {}
    key, clip = steps.get(STEP_KEY), steps.get(STEP_CLIP)
    out.append({"role": START_ROLE, "label": "Start picture",
                "steps": {STEP_KEY: badge_of(key["coverage"], START_ROLE) if key else None,
                          STEP_CLIP: ({"how": U.EXACT, "says": KEYFRAME_SAYS}
                                      if clip and key else None)}})
    entries: dict[int, dict] = {}
    for cid in [*(shot.get("who") or []), *([shot["where"]] if shot.get("where") else [])]:
        entry = port.cast(cid)
        if entry is None:
            out.append({"role": None, "label": "Gone", "cast": cid, "name": None,
                        "steps": {STEP_KEY: None, STEP_CLIP: None},
                        "says": "it is no longer kept for every shot"})
            continue
        entries[len(out)] = entry
        role = entry.get("role")
        pics = [p["asset"] for p in entry.get("pictures") or [] if isinstance(p, dict)]
        per = {}
        for name, st in ((STEP_KEY, key), (STEP_CLIP, clip)):
            if st is None:
                per[name] = None
            elif name == STEP_KEY and start.get("from") == "cast" and start.get("cast") == cid:
                per[name] = {"how": U.EXACT, "says": START_EXACT_SAYS}
            else:
                per[name] = badge_of(st["coverage"], role)
        out.append({"role": role, "label": _label(role), "cast": cid, "name": entry.get("name"),
                    "facts": list(entry.get("facts") or []),
                    "picture": pics[0] if pics else None, "steps": per})
    for name, st in ((STEP_KEY, key), (STEP_CLIP, clip)):
        if st is not None:
            _refs(out, entries, st, name, shot, start if name == STEP_KEY else {})
    return out


def _refs(roles: list[dict], entries: dict, st: dict, step: str, shot: dict,
          start: dict) -> None:
    """CHAR-R: the kept pictures one step takes through its REFERENCE ports
    (use_as_coverage.assign — the one rule): every kept thing the coverage
    takes exactly through a role port gets its best-matching view, then its
    front (studio_cast.ref_pictures; the shot's words pick the view); a kept
    thing whose picture IS the start picture may add its other views. Each
    assigned badge carries ``refs`` [{port, asset, n}] (n = the picture's
    number among the step's pictures, the start picture first); a role the
    coverage takes by port that got none is not possible on this step."""
    from okuro.media import studio_cast as SC
    from okuro.media.use_as_coverage import assign, role_ports

    cov = st["coverage"]
    first = start.get("picture") if start.get("from") == "cast" else None
    need, extra = [], []
    for i, r in enumerate(roles):
        b, entry = (r.get("steps") or {}).get(step), entries.get(i)
        if not b or entry is None or not r.get("role"):
            continue
        if b.get("port"):
            need.append((i, r["role"], SC.ref_pictures(entry, words=shot.get("change"))))
        elif (b.get("says") == START_EXACT_SAYS and first and role_ports(cov, r["role"])):
            extra.append((i, r["role"], [a for a in SC.ref_pictures(entry, best=first)
                                         if a != first]))
    if not need and not extra:
        return
    got = assign(cov, need + extra)
    files = st.get("files") or []
    filled = sorted({st.get("picture_port"), *got["ports"]} - {None},
                    key=lambda p: files.index(p) if p in files else len(files))
    number = {p: n + 1 for n, p in enumerate(filled)}
    for i, r in enumerate(roles):
        b = (r.get("steps") or {}).get(step)
        if not b or i not in {k for k, _r, _p in need + extra}:
            continue
        ports = got["of"].get(i) or []
        if ports:
            b["refs"] = [{"port": p, "asset": got["ports"][p], "n": number[p]} for p in ports]
            if b.get("port"):
                b["port"] = ports[0]
            else:                                   # its own picture is the start picture
                b["refs"].insert(0, {"port": st.get("picture_port"), "asset": first,
                                     "n": number.get(st.get("picture_port"), 1), "start": True})
        elif b.get("port"):
            r["steps"][step] = {"how": U.NONE, "says": NO_PORT_LEFT}


def words_of(shot: dict, roles: list[dict], step: str) -> str:
    """The words one step sends: the shot's change, then one line per role
    the step takes BY WORDS (its name and locked facts — the role compiler's
    line, use_as_compile.WORDS_LINE) and one per role it takes through
    REFERENCE pictures (its name and which pictures show it — use_as_compile.
    ref_line, CHAR-R). A role the step reads otherwise exactly, or cannot
    take, adds no words."""
    from okuro.media.studio_facts import with_facts
    from okuro.media.use_as_compile import WORDS_LINE

    from okuro.media.use_as_compile import ref_line

    lines = [str(shot.get("change") or "").strip()]
    for r in roles:
        b = (r.get("steps") or {}).get(step)
        if b and b.get("refs") and r.get("role"):
            # CHAR-R: which of the step's pictures show it ("as in pictures 2 and 4")
            lines.append(ref_line(r["label"].lower(), r.get("name"),
                                  [x["n"] for x in b["refs"]]))
            continue
        if not b or b["how"] != U.BY_WORDS or not r.get("name"):
            continue
        lines.append(WORDS_LINE.format(role=r["label"].lower(),
                                       text=with_facts(r["name"], r.get("facts") or [])))
    return "\n".join(x for x in lines if x)


def keeps_of(roles: list[dict], step: str) -> list[dict]:
    """THE SEAM FOR THE FACT CHECK (Film plan A3) AND THE SAME-PERSON CHECK
    (Character I): the kept things one step takes, with their facts as this
    plan wrote them into its words — ``[{cast, name, role, how: exact |
    by_words, facts}]``; a role the step cannot take is not one. A kept thing
    with no facts is one too (``facts: []``): the fact check skips it
    (studio_facts.merge), the same-person check still looks at a kept person."""
    out = []
    for r in roles:
        b = (r.get("steps") or {}).get(step) or {}
        if r.get("cast") and b.get("how") in (U.EXACT, U.BY_WORDS):
            out.append({"cast": r["cast"], "name": r.get("name"), "role": r.get("role"),
                        "how": b["how"], "facts": list(r.get("facts") or [])})
    return out


def start_of(film: dict, i: int, chosen: dict, port: Port) -> dict:
    """Where shot ``i`` starts NOW: ``{from, asset | None, says | None}``. The
    shot before's start is its LOCKED clip take's last frame — a chosen take
    that is not locked never is (approval = lock)."""
    shot = film["shots"][i]
    start = shot.get("start") or {}
    kind = start.get("from")
    if kind == "cast":
        return {"from": kind, "cast": start.get("cast"), "asset": start.get("picture"),
                "says": None}
    if kind == "made":
        return {"from": kind, "asset": start.get("asset"), "says": None}
    if kind == "previous" and i > 0:
        prev = node_ids(film["shots"][i - 1]["id"])[STEP_CLIP]
        t = chosen.get(prev)
        if not t or not t.get("locked") or not t.get("asset_ids"):
            return {"from": kind, "asset": None, "says": WAITS_FOR_LOCK.format(n=i)}
        try:
            return {"from": kind, "asset": port.last_frame(t["asset_ids"][0]), "says": None,
                    "take": t["id"]}
        except Exception as exc:  # noqa: BLE001 — said, never invented
            return {"from": kind, "asset": None, "says": NO_FRAME.format(n=i, why=exc)}
    return {"from": None, "asset": None, "says": START_NOT_CHOSEN}


# --- the plan (pure: what every shot makes, and what it still needs) -------------------------

def plan(film: dict, port: Port) -> dict:
    """``{steps: {key, clip}, length, camera, shots: [...]}`` — every shot as it
    compiles NOW: its node ids, start, roles with badges, words per step, the
    seconds asked and snapped, and ``blocked`` (plain words) when it cannot
    run yet. Nothing is written."""
    pal = port.palette()
    steps = {s: choose_step(s, pal, port) for s in STEPS}
    length = _length(steps[STEP_CLIP], port)
    chosen = port.chosen(film.get("flow_id"))
    shots = []
    for i, shot in enumerate(film.get("shots") or []):
        roles = shot_roles(shot, steps, port)
        start = start_of(film, i, chosen, port)
        asked = shot.get("seconds")
        seconds = snap(asked, (length or {}).get("offers") or [])
        blocked = None
        for s in STEPS:
            if steps[s] is None:
                blocked = NO_STEP[s]
            elif not steps[s]["runnable"] and blocked is None:
                blocked = f"{steps[s]['name']} cannot run here yet" + (
                    f" — {steps[s]['says']}" if steps[s].get("says") else "")
        if blocked is None and start["asset"] is None:
            blocked = start["says"]
        if blocked is None and not str(shot.get("change") or "").strip():
            blocked = NO_CHANGE
        shots.append({"id": shot["id"], "n": i + 1, "nodes": node_ids(shot["id"]),
                      "start": start, "roles": roles,
                      "words": {s: words_of(shot, roles, s) for s in STEPS},
                      "seconds": {"asked": asked, "snapped": seconds,
                                  "knob": (length or {}).get("knob")},
                      "camera": shot.get("camera"), "blocked": blocked})
    return {"steps": {s: ({k: v for k, v in st.items() if k != "coverage"} if st else None)
                      for s, st in steps.items()},
            "length": length, "camera": steps[STEP_CLIP] is not None,
            "_steps": steps, "shots": shots}


def build_doc(film: dict, p: dict) -> dict:
    """The film's Studio flow: per shot a start picture (an input node), the
    keyframe's words and step, the clip's words and step (its picture port
    wired from the keyframe, its length knob and camera pinned on the node),
    and a role port's kept picture where a step reads one. Node ids are the
    shot's own (:func:`node_ids`). Its film marker (studio_flows.FILM_KEY)
    says whose flow it is."""
    from okuro.media import studio_flows

    steps = p["_steps"]
    key, clip = steps.get(STEP_KEY), steps.get(STEP_CLIP)
    nodes: list[dict] = []
    edges: list[dict] = []

    def edge(src: str, to: str, port_name: str) -> None:
        edges.append({"id": f"{src}>{to}.{port_name}", "from": src, "to": to, "port": port_name})

    for row, s in enumerate(p["shots"]):
        ids, y = s["nodes"], 80 + row * 420
        asset = s["start"]["asset"]
        nodes.append({"id": ids["start"], "kind": "input", "x": 80, "y": y,
                      "asset": ({"id": asset, "media": "image", "name": f"start of shot {s['n']}"}
                                if asset else None)})
        for step, st, col in ((STEP_KEY, key, 1), (STEP_CLIP, clip, 2)):
            if st is None:
                continue
            words_id = ids[f"{step}_words"]
            nodes.append({"id": words_id, "kind": "prompt", "x": 80 + col * 300 - 150,
                          "y": y + 200, "text": s["words"][step]})
            node = {"id": ids[step], "kind": "module", "module": st["module"], "quality": "quick",
                    "x": 80 + col * 300, "y": y}
            keeps = keeps_of(s["roles"], step)
            if keeps:
                node["keeps"] = keeps      # Film plan A3: what the fact check holds the words to
            if step == STEP_CLIP:
                if s["seconds"]["snapped"] is not None and s["seconds"]["knob"]:
                    node["settings"] = {s["seconds"]["knob"]: s["seconds"]["snapped"]}
                if s.get("camera"):
                    node["camera"] = s["camera"]
            nodes.append(node)
            edge(words_id, ids[step], st["text_port"])
            if step == STEP_KEY:
                edge(ids["start"], ids[step], st["picture_port"])
            elif key is not None:
                edge(ids[STEP_KEY], ids[step], st["picture_port"])
            else:
                edge(ids["start"], ids[step], st["picture_port"])
            for r in s["roles"]:
                b = (r.get("steps") or {}).get(step) or {}
                refs = [x for x in b.get("refs") or [] if not x.get("start")]
                for k, ref in enumerate(refs):
                    rid = f"{ids[step]}-as-{r['cast']}" + (f"-{k + 1}" if k else "")
                    nodes.append({"id": rid, "kind": "input", "x": 80 + col * 300 - 150,
                                  "y": y + 320 + 60 * k,
                                  "asset": {"id": ref["asset"], "media": "image",
                                            "name": r.get("name") or ""}})
                    edge(rid, ids[step], ref["port"])
    return {"nodes": nodes, "edges": edges, studio_flows.FILM_KEY: marker(film)}


def marker(film: dict) -> dict:
    """The film marker of its flow (studio_flows.FILM_KEY): whose flow it is —
    only this planner writes or deletes a flow that carries it."""
    return {"id": film["id"], "name": film["name"]}


def cut(film: dict, chosen: dict) -> dict:
    """THE SEAM FOR THE JOIN (A4): the film's locked clip takes in shot order —
    ``{complete, shots: [{shot, n, take | None, asset | None, seconds}]}``,
    read from the takes store (the one truth); ``complete`` when every shot
    has one."""
    rows = []
    for i, shot in enumerate(film.get("shots") or []):
        t = chosen.get(node_ids(shot["id"])[STEP_CLIP])
        ok = bool(t and t.get("locked") and t.get("asset_ids"))
        rows.append({"shot": shot["id"], "n": i + 1, "take": t["id"] if ok else None,
                     "asset": t["asset_ids"][0] if ok else None, "seconds": shot.get("seconds")})
    return {"complete": bool(rows) and all(r["take"] for r in rows), "shots": rows}


# --- writing the film's flow and running it --------------------------------------------------

def _writable(film_id: str) -> dict:
    """The scope's own film, or KeyError — inside an isolation a film only
    normal okuro keeps is refused (isolation.ReadOnlyNormal)."""
    from okuro.extensions.isolation import ReadOnlyNormal
    from okuro.media import studio_films

    film = studio_films.get(film_id)
    if film is not None:
        return film
    if studio_films.in_normal(film_id):
        raise ReadOnlyNormal([film_id])
    raise KeyError(film_id)


def sync_flow(film: dict, port: Port) -> tuple[str, dict]:
    """Compile the film and write its flow (made at its first sync, named
    "Film · <name>", marked as the film's — :func:`marker`): only when the doc
    changed, by version, once again on a version conflict. The film is the
    source and this planner the flow's ONLY writer: the flow store refuses
    every other write (studio_flows.FILM_OWNED), so no edit of it is ever
    accepted and then overwritten here. ``(flow_id, plan)``."""
    from okuro.media import studio_films, studio_flows

    p = plan(film, port)
    doc = build_doc(film, p)
    name = FILM_FLOW_PREFIX + film["name"]
    mine = marker(film)
    flow = studio_flows.get(film["flow_id"]) if film.get("flow_id") else None
    if flow is None:
        made = studio_flows.create(name, doc, film=mine)
        if studio_films.set_flow(film["id"], made["id"], was=film.get("flow_id")):
            film["flow_id"] = made["id"]
            return made["id"], p
        studio_flows.delete(made["id"], film=mine)       # another plan named one first
        film = studio_films.get(film["id"]) or film
        flow = studio_flows.get(film["flow_id"]) if film.get("flow_id") else None
        if flow is None:
            raise KeyError(film["id"])
    for _ in range(2):
        same = json.dumps(flow["doc"], sort_keys=True) == json.dumps(doc, sort_keys=True)
        if same and flow["name"] == name:
            break
        try:
            studio_flows.update(flow["id"], doc, flow["version"], name=name, allow_empty=True,
                                film=mine)
            break
        except studio_flows.FlowConflict as exc:
            if exc.reason != studio_flows.VERSION_CONFLICT:
                raise
            flow = exc.current
    return flow["id"], p


def _public(p: dict) -> dict:
    return {k: v for k, v in p.items() if not k.startswith("_")}


def view(film_id: str, port: Optional[Port] = None) -> Optional[dict]:
    """GET a film with its plan: the film as :func:`studio_films.read` gives it
    (normal okuro's inside an isolation: read-only), every shot's plan, its
    steps' takes (newest first) and the cut. None when there is no such film."""
    from okuro.media import studio_films

    port = port or Port()
    film = studio_films.read(film_id)
    if film is None:
        return None
    if film.get("read_only"):
        # normal okuro's film inside an isolation: its plan is read, its takes are not here
        p = plan({**film, "flow_id": None}, port)
        return {**film, "plan": _public(p), "takes": {}, "cut": cut(film, {})}
    p = plan(film, port)
    flow = film.get("flow_id")
    takes: dict = {}
    chosen = port.chosen(flow)
    if flow:
        from okuro.media import studio_flows

        if studio_flows.get(flow) is not None:
            for s in p["shots"]:
                takes[s["id"]] = {st: port.node_view(flow, s["nodes"][st]) for st in STEPS}
    return {**film, "plan": _public(p), "takes": takes, "cut": cut(film, chosen)}


def run(film_id: str, shots: Any = "all", *, port: Optional[Port] = None,
        start_job=None) -> dict:
    """Run shots of a film: compile and write its flow, then ONE run on the
    existing runner whose targets are the clip steps of every shot asked for
    that can run now (its keyframe is made first when it has no chosen take).
    A shot that waits (its start, its words, a step not ready) or whose clip is
    locked is skipped with plain words. ``{run, skipped: [{shot, n, says}],
    flow_id}``. KeyError: no such film · isolation.ReadOnlyNormal · Blocked:
    nothing to run · studio_runs Refusal / BadFlow / BadTargets as a flow run."""
    from okuro.media import studio_runs

    port = port or Port()
    film = _writable(film_id)
    flow_id, p = sync_flow(film, port)
    by_id = {s["id"]: s for s in p["shots"]}
    if shots == "all":
        asked = [s["id"] for s in p["shots"]]
    else:
        if not isinstance(shots, list) or not shots or not all(isinstance(x, str) for x in shots):
            raise studio_runs.BadTargets('shots is "all" or a list of shot ids')
        unknown = [x for x in shots if x not in by_id]
        if unknown:
            raise studio_runs.BadTargets(f"not a shot of this film: {', '.join(unknown)}")
        asked = list(dict.fromkeys(shots))
    chosen = port.chosen(flow_id)
    targets, skipped = [], []
    for sid in asked:
        s = by_id[sid]
        clip = s["nodes"][STEP_CLIP]
        if s["blocked"]:
            skipped.append({"shot": sid, "n": s["n"], "says": s["blocked"]})
        elif (chosen.get(clip) or {}).get("locked"):
            skipped.append({"shot": sid, "n": s["n"], "says": CLIP_LOCKED})
        else:
            targets.append(clip)
    if not targets:
        raise Blocked(skipped)
    kw = {"start_job": start_job} if start_job is not None else {}
    got = studio_runs.start_run(flow_id, targets, pal=port.palette(), **kw)
    return {"run": got, "skipped": skipped, "flow_id": flow_id}


def _node_of(film: dict, shot_id: str, step: str) -> str:
    if step not in STEPS:
        raise ValueError(f"step is {' or '.join(STEPS)}")
    if not any(s["id"] == shot_id for s in film.get("shots") or []):
        raise KeyError(shot_id)
    return node_ids(shot_id)[step]


def take_action(film_id: str, shot_id: str, step: str, take_id: str, action: str, *,
                port: Optional[Port] = None) -> dict:
    """Choose / lock / unlock one take of a shot's step (studio_runs — the
    flow's own rules), then plan the film again: a locked clip is the next
    shot's start from now on. The film's view."""
    from okuro.media import studio_runs

    if action not in ("choose", "lock", "unlock"):
        raise ValueError("action is choose, lock or unlock")
    port = port or Port()
    film = _writable(film_id)
    if not film.get("flow_id"):
        raise KeyError(take_id)
    node = _node_of(film, shot_id, step)
    getattr(studio_runs, action)(film["flow_id"], node, take_id, pal=port.palette())
    sync_flow(film, port)
    return view(film_id, port)


def new_take(film_id: str, shot_id: str, step: str, *, port: Optional[Port] = None,
             start_job=None) -> dict:
    """A NEW take of one shot's step (a fresh seed the server picks) — the film
    is planned and written first, so the take is made from it as it is now.
    ``{run, flow_id}``."""
    from okuro.media import studio_runs

    port = port or Port()
    film = _writable(film_id)
    node = _node_of(film, shot_id, step)
    flow_id, p = sync_flow(film, port)
    s = next(x for x in p["shots"] if x["id"] == shot_id)
    if s["blocked"]:
        raise Blocked([{"shot": shot_id, "n": s["n"], "says": s["blocked"]}])
    kw = {"start_job": start_job} if start_job is not None else {}
    return {"run": studio_runs.new_take(flow_id, node, pal=port.palette(), **kw),
            "flow_id": flow_id}


__all__ = ["Blocked", "CLIP_LOCKED", "FILM_FLOW_PREFIX", "HOW_WORDS", "NO_CHANGE", "NO_STEP",
           "Port", "SHOT_ROLES", "START_NOT_CHOSEN", "STEPS", "STEP_CLIP", "STEP_KEY",
           "WAITS_FOR_LOCK", "badge_of", "build_doc", "choose_step", "cut", "new_take",
           "keeps_of", "marker", "node_ids", "plan", "run", "shot_roles", "snap", "start_of",
           "sync_flow",
           "take_action", "view", "words_of"]
