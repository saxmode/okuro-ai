# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MAKE VIEWS (character package CHAR-V, owner go 2026-11-18): one request
#          makes a SET of views of ONE picture — front, half-right, right, back,
#          left, half-left by default — of the same person with the same model,
#          the owner's own workflow ("an image of a woman, then Edit to make
#          front / back / left / right / half-left / half-right shots"). It is a
#          generic SWEEP of one request field (camera v1 ``shot.side``,
#          inference/camera.py): every view is an ordinary Make job of the
#          picture-editing Module with the same words, seed and model, only its
#          camera side differs. Each job carries ``views`` {set, index, total,
#          side, height, mechanism} (meta.run.views) and the set's plan.
#          MODEL RULE (``choose``): the picture's made-by model when it has a LIVE
#          Recipe in a picture-editing Module (make.edit_modules, read from data),
#          else that Module's Quick pick (the ladder at quality quick).
#          MECHANISM (``mechanism_of``): ``repeat`` — every view from the same
#          picture, queued together, one prompt shared by the set (the writer is
#          asked once, only the camera clause varies: recipe_translator
#          camera_shared); ``chain`` — when the chosen Recipe READS extra picture
#          ports of its Module (data: recipes.file_ports + the Recipe's input map),
#          each later view also gets the front view and the view before as
#          references; a chain's views run one after another (``after_job``
#          queues the next when one is done).
#          LABELS are okuro's frame, the subject's own side (camera v1: 90 = the
#          subject's right); a Recipe that turns the other way says so in its
#          camera block's ``frame`` and render converts (camera.to_frame).
#          A finished view lands in Made (its queue's scope) and, when the set
#          belongs to a kept thing (media/studio_cast), is added to it as a view
#          with its label; every finished view is told to the hooks registered
#          with ``on_view`` (the seam for a "same person?" check, CHAR-I).
# index:
#   SIDE_LABELS / DEFAULT_SIDES / VIEWS_MODE / REPEAT / CHAIN / SHARED / RECORD_KEYS
#   class ViewsError
#   def label_of / check_sides / camera_for / record_of / shares_prompt
#   def choose          (the model rule: same model, else the Edit's Quick pick)
#   def reference_ports / mechanism_of  (extra picture ports the Recipe reads -> chain)
#   def plan            (what Make views would do for a picture, before anything runs)
#   def submit          (one set: prepared atomically, queued; keeps the picture first)
#   def after_job       (a finished view: the kept thing, the hooks, a chain's next view)
#   def on_view / HOOKS (per-view seam; Character I's same-person check is registered here)
#   def status          (a set's views, one row per view, from the queue's store)
# AGENT_HEADER_END -->
"""Make views: one picture, a set of views of the same subject, one model."""

from __future__ import annotations

import logging
import os
import time
import uuid
from typing import Any, Callable, Optional

from okuro.inference import camera as C

log = logging.getLogger("okuro.media.views")

#: The sweep: the ONE request field a set varies (camera v1 ``shot.side``).
SWEEP = "side"
#: okuro's frame — the subject's OWN side (camera v1: 90 = the subject's right).
SIDE_LABELS = {0: "front", 45: "half-right", 90: "right", 135: "back-right", 180: "back",
               225: "back-left", 270: "left", 315: "half-left"}
#: The owner's set: front, half-right, right, back, left, half-left.
DEFAULT_SIDES = (0, 45, 90, 180, 270, 315)
#: What every label means, said once (the page shows it under the angles).
FRAME_SAYS = "Sides are the person's own: right means their right."
#: The job mode of a view (a field of the request record, like "edit").
VIEWS_MODE = "views"
REPEAT, CHAIN = "repeat", "chain"
MECHANISMS = (REPEAT, CHAIN)
#: Mechanisms whose views share ONE prompt (written once, only the camera clause varies).
SHARED = (REPEAT, CHAIN)
#: How many earlier views a chain's view gets as references: the front, the view before.
MAX_REFS = 2
#: The record of one view (meta.run.views): its place in its set.
RECORD_KEYS = ("set", "index", "total", "side", "height", "mechanism")
#: The plan a set's later steps read beside the record (never part of meta.run).
PLAN_KEYS = ("sides", "of", "cast", "port", "refs", "made")
MAX_WORDS = 600
QUALITY = "quick"

#: The words every view of a set gets, by the role of the kept thing (the "use as"
#: catalogue's ids — okuro's own vocabulary). The camera clause comes from the sweep.
WORDS = {
    "person": ("Show the same person from this side. Keep every detail exactly as in the "
               "picture: the face, hair, body, clothes, colours and proportions."),
}
WORDS_ANY = ("Show the same {noun} from this side. Keep every detail exactly as in the "
             "picture: its shape, colours, materials and proportions.")

MECHANISM_SAYS = {
    REPEAT: "Each view is made from this picture on its own; okuro writes the words once and "
            "only the camera side changes.",
    CHAIN: "Each view also sees the front view and the view before it, so the views are made "
           "one after another.",
}


class ViewsError(ValueError):
    """A set okuro will not make, in plain words."""


# --- the sweep and its labels -----------------------------------------------------------

def label_of(side: Any) -> str:
    """The view's name in okuro's frame — the subject's own side."""
    s = int(round(float(side))) % 360
    step = min(SIDE_LABELS, key=lambda k: (min(abs(s - k), 360 - abs(s - k)), k))
    return SIDE_LABELS[step]


def check_sides(sides: Any) -> list[int]:
    """The ticked sides, in walk order (front, then round by the subject's right);
    :data:`DEFAULT_SIDES` when none were given. Each is one of the eight steps."""
    if sides is None:
        return list(DEFAULT_SIDES)
    if not isinstance(sides, list) or not sides:
        raise ViewsError("tick at least one angle")
    out: set[int] = set()
    for s in sides:
        if isinstance(s, bool) or not isinstance(s, (int, float)) or int(s) != s \
                or int(s) not in SIDE_LABELS:
            raise ViewsError(f"{s!r} is not an angle okuro offers; it offers "
                             f"{', '.join(f'{k} ({v})' for k, v in SIDE_LABELS.items())}")
        out.add(int(s))
    return sorted(out)


def _height(height: Any) -> Optional[int]:
    if height is None:
        return None
    if isinstance(height, bool) or not isinstance(height, (int, float)) \
            or int(height) not in C.HEIGHT_STEPS:
        raise ViewsError(f"the camera height {height!r} is not one of "
                         f"{', '.join(str(h) for h in C.HEIGHT_STEPS)}")
    return int(height)


def camera_for(side: int, height: Optional[int] = None) -> dict:
    """The camera v1 of one view: its side, and the set's height when one was set."""
    shot = {"side": int(side), **({"height": int(height)} if height is not None else {})}
    return C.validate({"v": C.V, "shot": shot, "set": list(shot)}, medium="image")


def record_of(views: dict, *, plan: bool = False) -> dict:
    """One view's record (:data:`RECORD_KEYS`, plus ``label``); ``plan`` adds what a
    page needs to show the whole set (the sides, the picture, the kept thing)."""
    out = {k: views.get(k) for k in RECORD_KEYS}
    if views.get("side") is not None:
        out["label"] = label_of(views["side"])
    if plan:
        out.update({k: views.get(k) for k in ("sides", "of", "cast")})
    return out


def shares_prompt(views: dict) -> bool:
    """Does this view's set share one prompt (written once, only the camera varies)?"""
    return (views or {}).get("mechanism") in SHARED


# --- the model rule -----------------------------------------------------------------------

def choose(asset: dict, *, media: str = "image") -> dict:
    """THE MODEL RULE, read from data: ``{"module", "engine", "rule", "says"}``.

    ``rule`` "same": the model that made the picture (make.model_of) has a LIVE
    Recipe in a picture-editing Module (make.edit_modules) — that Module, that
    model. ``rule`` "quick": the first picture-editing Module and ``engine``
    None — its Quick pick (Make's ladder at quality quick decides at submit).
    :class:`ViewsError` when no picture-editing Module is live."""
    from okuro.ai_models import recipes as R
    from okuro.media import make

    editors = make.edit_modules(media)
    if not editors:
        raise ViewsError("no Edit is live for a picture yet, so okuro cannot make views of it")
    made_by = make.model_of(asset)
    if made_by:
        for mod in editors:
            if R.recipe_for(mod["id"], None, made_by) is not None:
                return {"module": mod, "engine": made_by, "rule": "same",
                        "says": "The same model that made this picture."}
    return {"module": editors[0], "engine": None, "rule": "quick",
            "says": ("The model that made this picture has no Edit here, so okuro uses "
                     "Edit's quick choice." if made_by else
                     "This picture does not say which model made it, so okuro uses Edit's "
                     "quick choice.")}


def reference_ports(mod: dict, rec: Optional[dict], *, media: str = "image") -> list[str]:
    """The EXTRA picture ports a chain fills (request setting names), in the Module's
    order: every declared port of ``media`` beside the one the picture goes to
    (make._edit_port) that ``rec``'s graph or request reads (recipes._mode_ports).
    Read from data only — at most :data:`MAX_REFS`. [] = a Recipe of one picture."""
    from okuro.ai_models import recipes as R
    from okuro.media import make

    if not rec:
        return []
    main = make._edit_port(mod, media)
    try:
        ports = R.file_ports(mod)
        reads = R._mode_ports(rec, rec.get("served_mode") or mod.get("edit_mode"), mod)
    except Exception as exc:  # noqa: BLE001 — unreadable ports: one picture, never a guess
        log.debug("reference ports of %s unreadable: %s", mod.get("id"), exc)
        return []
    out = []
    for port, spec in ports.items():
        key, _slots = R.port_slots(port, spec)
        if spec.get("media") == media and key != main and port in reads:
            out.append(key)
    return out[:MAX_REFS]


def mechanism_of(mod: dict, rec: Optional[dict]) -> tuple[str, list[str]]:
    """``(mechanism, reference ports)``: chain when the Recipe reads extra picture
    ports, else repeat."""
    refs = reference_ports(mod, rec)
    return (CHAIN if refs else REPEAT), refs


def _recipe(mod: dict, engine: Optional[str]) -> Optional[dict]:
    from okuro.ai_models import recipes as R

    if not engine:
        return None
    return R.recipe_for(mod["id"], mod.get("edit_mode"), engine)


def _words(role: Optional[str], words: Optional[str]) -> str:
    text = " ".join(str(words or "").split())
    if text:
        if len(text) > MAX_WORDS:
            raise ViewsError(f"the words hold at most {MAX_WORDS} characters")
        return text
    if role in WORDS:
        return WORDS[role]
    from okuro.media import use_as as U

    got = U.get(role) if role else None
    return WORDS_ANY.format(noun=(got.label.lower() if got else "subject"))


# --- one set ------------------------------------------------------------------------------

def _picture(asset_id: str) -> dict:
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(str(asset_id)) if asset_id else None
    if not row:
        raise ViewsError("this picture is not in Made here")
    if make.media_of(row) != "image":
        raise ViewsError("views are made of a picture")
    return row


def _source(asset: Optional[str], cast: Optional[str]) -> tuple[dict, Optional[dict]]:
    """``(picture row, kept entry or None)``: a kept thing's main picture, else the asset."""
    entry = None
    if cast:
        from okuro.media import studio_cast

        entry = studio_cast.get(cast)
        if entry is None:
            raise ViewsError("this kept thing is not here any more")
        asset = entry["pictures"][0]["asset"]
    return _picture(asset), entry


def plan(asset: Optional[str] = None, *, cast: Optional[str] = None, queue: Any = None) -> dict:
    """What Make views would do, before anything runs: the model and why, the
    mechanism, the angles on offer (ticked by default), the default words, and how
    many views the kept thing still holds."""
    from okuro.media import make, studio_cast

    row, entry = _source(asset, cast)
    pick = choose(row)
    mod = pick["module"]
    engine = pick["engine"]
    if engine is None:
        try:
            q = queue if queue is not None else make.QUEUE
            # a picture-editing Module is a data Module: it runs (as Make's submit allows it)
            engine, _rule = make.pick_engine(mod["id"], QUALITY, q._map(),
                                             runnable=make.RUNNABLE + (mod["id"],))
        except Exception as exc:  # noqa: BLE001 — the submit names why it cannot run
            log.debug("quick pick of %s unknown: %s", mod["id"], exc)
            engine = None
    mechanism, refs = mechanism_of(mod, _recipe(mod, engine))
    role = entry["role"] if entry else "person"
    room = (studio_cast.MAX_PICTURES - len(entry["pictures"])) if entry else \
        studio_cast.MAX_PICTURES - 1
    return {"asset": row["id"], "cast": entry["id"] if entry else None,
            "module": mod["id"], "module_label": mod.get("label") or mod["id"],
            "engine": engine, "engine_name": make.engine_name(engine) if engine else None,
            "rule": pick["rule"], "says": pick["says"],
            "mechanism": mechanism, "mechanism_says": MECHANISM_SAYS[mechanism],
            "refs": len(refs),
            "angles": [{"side": s, "label": l, "ticked": s in DEFAULT_SIDES}
                       for s, l in SIDE_LABELS.items()],
            "frame": FRAME_SAYS, "words": _words(role, None), "room": max(0, room)}


def submit(asset: Optional[str] = None, *, cast: Optional[str] = None,
           keep: Optional[dict] = None, sides: Any = None, height: Any = None,
           words: Optional[str] = None, queue: Any = None) -> dict:
    """ONE set of views of one picture -> ``{"views": {set, total, mechanism, since,
    cast}, "jobs": [job]}``.

    The picture is a kept thing's main picture (``cast``), or ``asset``; with
    ``keep`` ({name, role?, facts?}) the asset is KEPT first as a new entry (role
    person by default) and the views join it. Every view is prepared through
    Make's whole check before anything is kept or queued (one view that cannot
    run starts nothing, ``ValueError`` / ``make.NotReady``). ``repeat`` queues
    them all, in walk order; ``chain`` queues the first, and each finished view
    queues the next (:func:`after_job`). One seed for the set; one model (the
    model rule; a Quick pick is resolved once, then every view pins it)."""
    from okuro.media import make, studio_cast

    if cast and keep:
        raise ViewsError("name a kept thing, or keep the picture as a new one — not both")
    q = queue if queue is not None else make.QUEUE
    row, entry = _source(asset, cast)
    chosen = check_sides(sides)
    h = _height(height)
    role = entry["role"] if entry else (str((keep or {}).get("role") or "person"))
    text = _words(role, words)
    have = len(entry["pictures"]) if entry else 1
    if entry is not None or keep is not None:
        if have + len(chosen) > studio_cast.MAX_PICTURES:
            left = studio_cast.MAX_PICTURES - have
            raise ViewsError(f"a kept thing holds at most {studio_cast.MAX_PICTURES} pictures; "
                             f"this one has room for {max(0, left)} more view"
                             f"{'' if left == 1 else 's'} — tick fewer angles or drop a view")
    pick = choose(row)
    mod = pick["module"]
    port = make._edit_port(mod, "image")
    seed = int.from_bytes(os.urandom(4), "big")
    base = {"ability": mod["id"], "words": text, "quality": QUALITY, "seed": seed,
            "from_asset": row["id"], "mode": VIEWS_MODE}

    def prepare(side: int, engine: Optional[str], settings: dict) -> Any:
        return q._prepare(**base, engine=engine, settings=settings,
                          camera=camera_for(side, h))

    engine = pick["engine"]
    try:
        first = prepare(chosen[0], engine, {port: row["id"]})
    except ValueError:
        if pick["rule"] != "same":
            raise
        # the same model cannot run here now (not Ready for Edit): Edit's quick choice
        pick = {**pick, "engine": None, "rule": "quick",
                "says": "The model that made this picture cannot edit here now, so okuro "
                        "uses Edit's quick choice."}
        first = prepare(chosen[0], None, {port: row["id"]})
    engine = first.engine                       # the Quick pick, resolved once
    mechanism, refs = mechanism_of(mod, _recipe(mod, engine))
    jobs = [first] + [prepare(s, engine, {port: row["id"]}) for s in chosen[1:]]
    if entry is None and keep is not None:
        entry = studio_cast.create((keep or {}).get("name"), role, [{"asset": row["id"]}],
                                   (keep or {}).get("facts"), source={"asset": row["id"]})
    set_id = uuid.uuid4().hex
    since = int(time.time()) - 2
    for i, (job, side) in enumerate(zip(jobs, chosen)):
        job.views = {"set": set_id, "index": i, "total": len(chosen), "side": side,
                     "height": h, "mechanism": mechanism, "sides": list(chosen),
                     "of": row["id"], "cast": entry["id"] if entry else None,
                     "port": port, "refs": list(refs), "made": {}}
    queued = jobs if mechanism == REPEAT else jobs[:1]
    q._enqueue(queued)
    return {"views": {"set": set_id, "total": len(chosen), "mechanism": mechanism,
                      "since": since, "cast": entry["id"] if entry else None,
                      "engine": engine, "rule": pick["rule"], "says": pick["says"]},
            "jobs": queued}


# --- a finished view ----------------------------------------------------------------------

#: The per-view seam: called with every finished view of every set (CHAR-I's
#: "same person?" check plugs in here). A hook never fails a view.
HOOKS: list[Callable[[dict], None]] = []


def on_view(fn: Callable[[dict], None]) -> Callable[[dict], None]:
    """Register ``fn(view)`` for every finished view: ``{set, index, total, side,
    label, height, mechanism, asset, of, cast, job}``. Returns ``fn``."""
    if fn not in HOOKS:
        HOOKS.append(fn)
    return fn


def _tell(view: dict) -> None:
    for fn in list(HOOKS):
        try:
            fn(dict(view))
        except Exception as exc:  # noqa: BLE001 — a hook never fails a view
            log.warning("a views hook failed on %s: %s", view.get("asset"), exc)


def _same_person(view: dict) -> None:
    """Character I: a finished view of a kept person gets its same-person check
    (media/studio_identity.check_view — non-blocking; the page follows it)."""
    from okuro.media.studio_identity import check_view

    check_view(view)


on_view(_same_person)


def _add_to_cast(cast_id: str, asset: str, label: str, *, tries: int = 6) -> Optional[str]:
    """Add one view to the kept thing (by version, read again on a conflict) ->
    None, or why it was not added (plain words)."""
    from okuro.media import studio_cast

    for _ in range(tries):
        entry = studio_cast.get(cast_id)
        if entry is None:
            return "the kept thing is gone, so this view was not added to it"
        if any(p.get("asset") == asset for p in entry["pictures"]):
            return None
        if len(entry["pictures"]) >= studio_cast.MAX_PICTURES:
            return (f"{entry['name']} holds {studio_cast.MAX_PICTURES} pictures already, so this "
                    "view was not added")
        pictures = [*entry["pictures"], {"asset": asset, "view": label}]
        try:
            studio_cast.update(cast_id, entry["version"], entry["name"], entry["role"],
                               pictures, entry["facts"])
            return None
        except studio_cast.CastConflict:
            continue
        except studio_cast.CastError as exc:
            return f"this view was not added: {exc}"
    return "the kept thing kept changing, so this view was not added"


def _next(job: Any, queue: Any) -> None:
    """A chain's next view: the same request, the next side, the front view and the
    view before as references (the Recipe's extra picture ports, in order)."""
    v = job.views
    i = int(v["index"]) + 1
    if i >= int(v["total"]) or not job.asset_ids:
        return
    made = {**(v.get("made") or {}), str(v["index"]): job.asset_ids[0]}
    sides = list(v["sides"])
    front = made.get(str(sides.index(0))) if 0 in sides else None
    refs: list[str] = []
    for aid in (front, job.asset_ids[0]):
        if aid and aid != v["of"] and aid not in refs:
            refs.append(aid)
    settings = {v["port"]: v["of"], **dict(zip(v.get("refs") or [], refs))}
    nxt = queue._prepare(ability=job.ability, words=job.words, quality=job.quality,
                         seed=job.seed, engine=job.engine, from_asset=v["of"],
                         mode=VIEWS_MODE, settings=settings,
                         camera=camera_for(sides[i], v.get("height")))
    nxt.views = {**v, "index": i, "side": sides[i], "made": made}
    queue._enqueue([nxt])


def after_job(job: Any, queue: Any) -> None:
    """A view that ENDED, in its queue's scope: when done, each result is added to
    the kept thing with its label and told to :data:`HOOKS`; a chain then queues its
    next view. A view that failed or was cancelled stops a chain there (its Retry
    keeps its place and goes on). Never raises."""
    from okuro.media.make import DONE

    v = job.views or {}
    if job.state != DONE:
        return
    notes = []
    label = label_of(v.get("side", 0))
    for aid in job.asset_ids or []:
        if v.get("cast"):
            why = _add_to_cast(v["cast"], aid, label)
            if why:
                notes.append(why)
        _tell({**record_of(v), "asset": aid, "of": v.get("of"), "cast": v.get("cast"),
               "job": job.id})
    if v.get("mechanism") == CHAIN:
        try:
            _next(job, queue)
        except Exception as exc:  # noqa: BLE001 — said on the view, the set stops here
            notes.append(f"the next view could not start: {exc}")
    if notes:
        job.message = "Done — " + "; ".join(notes)
        try:
            queue._save(job)
        except Exception as exc:  # noqa: BLE001 — the note is lost, the result stays
            log.debug("note on %s not saved: %s", job.id, exc)


# --- a set, as a page shows it ------------------------------------------------------------

def status(set_id: str, *, since: Optional[float] = None, queue: Any = None) -> dict:
    """One row per view of a set, read from the queue's line and store: ``{set,
    total, mechanism, cast, views: [{index, side, label, state, job, asset, pct,
    message, error}]}``. A view a chain has not reached says ``next`` (waiting for
    the view before) or ``stopped`` (a view before it did not finish)."""
    from okuro.media import make

    q = queue if queue is not None else make.QUEUE
    rows = [j for j in q.listed(since=since) if (j.get("views") or {}).get("set") == set_id]
    if not rows:
        raise KeyError(set_id)
    plan_of = rows[0]["views"]
    sides = list(plan_of.get("sides") or [])
    by_index: dict[int, dict] = {}
    for j in rows:                                  # oldest first: a retry replaces its view
        by_index[int(j["views"]["index"])] = j
    out, blocked = [], False
    for i, side in enumerate(sides):
        j = by_index.get(i)
        if j is None:
            out.append({"index": i, "side": side, "label": label_of(side),
                        "state": "stopped" if blocked else "next", "job": None, "asset": None,
                        "pct": None, "message": None, "error": None})
            continue
        if j["state"] in (make.FAILED, make.CANCELLED):
            blocked = True
        out.append({"index": i, "side": side, "label": label_of(side), "state": j["state"],
                    "job": j["id"], "asset": (j.get("asset_ids") or [None])[0],
                    "pct": j.get("pct"), "message": j.get("message"), "error": j.get("error")})
    return {"set": set_id, "total": len(sides), "mechanism": plan_of.get("mechanism"),
            "cast": plan_of.get("cast"), "of": plan_of.get("of"), "frame": FRAME_SAYS,
            "views": out}


__all__ = ["CHAIN", "DEFAULT_SIDES", "FRAME_SAYS", "HOOKS", "MECHANISMS", "RECORD_KEYS",
           "REPEAT", "SHARED", "SIDE_LABELS", "VIEWS_MODE", "ViewsError", "after_job",
           "camera_for", "check_sides", "choose", "label_of", "mechanism_of", "on_view", "plan",
           "record_of", "reference_ports", "shares_prompt", "status", "submit"]
