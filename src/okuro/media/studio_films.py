# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO FILMS (Film plan A2) — a film's SHOT PLAN, kept per scope: a
#          name, the cast it uses (media/studio_cast ids) and its ORDERED
#          shots. A shot = who (cast ids) · where (a kept place) · its start
#          picture (a kept thing's picture | the shot before's LOCKED last
#          frame | a Made picture) · ONE change in words · a camera move (camera
#          v1, a clip's move) · seconds (as asked; snapped to what the clip
#          step makes when the shot is planned, media/studio_film_plan). Table
#          studio_films (migration 267), per scope through isolation.scoped_db,
#          written by version like media/studio_flows (strict compare-and-swap:
#          a stale writer gets FilmConflict with the stored film, never
#          last-writer-wins — a film drives server-side runs). A film being
#          drafted may hold shots with nothing chosen yet; what a shot still
#          needs is said when it is planned or run, never refused at save.
#          ``flow_id`` names the ONE Studio flow the film compiles to (set by
#          the plan, never by the page). Delete is soft.
#          Inside an isolation normal okuro's films are read THROUGH (like
#          studio_flows): listed and opened with ``from_scope: "normal"``,
#          ``read_only: true`` — never run or written there; :func:`copy`
#          makes one the scope's own (a new id, no flow yet).
# index:
#   MAX_NAME / MAX_SHOTS / MAX_CHANGE / MAX_WHO / MAX_SECONDS / START_FROM / VERSION_CONFLICT /
#   UNTITLED / PLACE
#   class FilmError (422) / class FilmConflict (409, .current)
#   def check / check_shot / new_shot_id
#   def list_films / get / read / in_normal / copy / create / update / delete / set_flow
# AGENT_HEADER_END -->
"""Studio films: the shot plan of a film, stored per scope, written by version."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

MAX_NAME = 120
MAX_SHOTS = 60
#: one change in words per shot: a sentence or two, never a script
MAX_CHANGE = 600
#: the kept things one shot may show
MAX_WHO = 6
#: the longest length a shot may ask for (what the clip step makes is checked when planned)
MAX_SECONDS = 600
UNTITLED = "Untitled film"
#: where a shot's start picture comes from: a kept thing's picture, the shot
#: before's LOCKED last frame, or a picture from Made
START_FROM = ("cast", "previous", "made")
#: the "use as" role a shot's ``where`` plays (media/use_as catalogue vocabulary)
PLACE = "place"
#: FilmConflict.reason: the film moved on past the writer's version.
VERSION_CONFLICT = "version_conflict"
_SHOT_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


class FilmError(ValueError):
    """A film the store will not keep, in plain words."""


class FilmConflict(Exception):
    """A write on a version the film has moved past. ``current`` = the stored
    film, so the page can reconcile instead of overwriting."""

    reason = VERSION_CONFLICT

    def __init__(self, current: dict):
        super().__init__(f"{current['name']} is at version {current['version']} now, "
                         f"not the version this change was made on")
        self.current = current


def _db(db: Any = None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _line(text: Any) -> str:
    return " ".join(str(text or "").split())


def new_shot_id() -> str:
    """A shot's id: stable for the shot's life — its steps' takes hang on it."""
    return uuid.uuid4().hex[:12]


def _cast_of_default(cast_id: str) -> Optional[dict]:
    from okuro.media import studio_cast

    return studio_cast.get(cast_id)


def _assets_default(asset_id: str) -> Optional[dict]:
    from okuro.assets import store

    return store.get_asset(asset_id)


def _cast_entry(cid: Any, cast_of: Callable, what: str) -> dict:
    if not isinstance(cid, str) or not cid:
        raise FilmError(f"{what} names a kept person, place or look by its id")
    got = cast_of(cid)
    if got is None:
        raise FilmError(f"{what} names something that is not kept here")
    return got


def _start(start: Any, i: int, cast_of: Callable, assets: Callable) -> Optional[dict]:
    if start is None:
        return None
    what = f"shot {i + 1}'s start picture"
    if not isinstance(start, dict) or start.get("from") not in START_FROM:
        raise FilmError(f"{what} comes from something you keep, the shot before, or Made")
    kind = start["from"]
    if kind == "previous":
        if i == 0:
            raise FilmError("the first shot has no shot before it to start from")
        return {"from": "previous"}
    if kind == "cast":
        entry = _cast_entry(start.get("cast"), cast_of, what)
        pics = [p["asset"] for p in entry.get("pictures") or [] if isinstance(p, dict)]
        pic = start.get("picture") or (pics[0] if pics else None)
        if pic not in pics:
            raise FilmError(f"{what} is not one of {entry['name']}'s pictures")
        return {"from": "cast", "cast": entry["id"], "picture": pic}
    from okuro.media.file_media import media_of

    aid = start.get("asset")
    row = assets(aid) if isinstance(aid, str) and aid else None
    if row is None:
        raise FilmError(f"{what} is not in Made here")
    if media_of(row) != "image":
        raise FilmError(f"{what} is a {media_of(row) or 'file'}, not a picture")
    return {"from": "made", "asset": aid}


def _seconds(value: Any, i: int) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FilmError(f"shot {i + 1}'s seconds is a number")
    if not 0 < float(value) <= MAX_SECONDS:
        raise FilmError(f"shot {i + 1}'s seconds is more than 0 and at most {MAX_SECONDS}")
    v = float(value)
    return int(v) if v.is_integer() else v


def _camera(camera: Any, i: int) -> Optional[dict]:
    if camera in (None, {}):
        return None
    from okuro.inference import camera as CAM

    try:
        return CAM.validate(camera, medium="video")
    except CAM.CameraError as exc:
        raise FilmError(f"shot {i + 1}'s {exc}") from None


def check_shot(shot: Any, i: int, *, cast_of: Callable, assets: Callable) -> dict:
    """One clean shot ``{id, who, where, start, change, camera, seconds}`` or
    :class:`FilmError` in plain words. ``who`` = kept things that are not a
    place; ``where`` = a kept place; nothing chosen yet is kept as nothing."""
    if not isinstance(shot, dict):
        raise FilmError(f"shot {i + 1} is an object")
    sid = shot.get("id")
    if sid is None or sid == "":
        sid = new_shot_id()
    if not isinstance(sid, str) or not _SHOT_ID.match(sid):
        raise FilmError(f"shot {i + 1}'s id is letters, digits, - or _ (at most 40)")
    who_in = shot.get("who") or []
    if not isinstance(who_in, list):
        raise FilmError(f"shot {i + 1}'s who is a list of what you keep — never a place")
    who: list[str] = []
    for cid in who_in:
        entry = _cast_entry(cid, cast_of, f"shot {i + 1}'s who")
        if entry.get("role") == PLACE:
            raise FilmError(f"{entry['name']} is a place: put it under where, not who")
        if entry["id"] not in who:
            who.append(entry["id"])
    if len(who) > MAX_WHO:
        raise FilmError(f"a shot shows at most {MAX_WHO} of what you keep")
    where = shot.get("where")
    if where not in (None, ""):
        entry = _cast_entry(where, cast_of, f"shot {i + 1}'s where")
        if entry.get("role") != PLACE:
            raise FilmError(f"{entry['name']} is not a place: put it under who")
        where = entry["id"]
    else:
        where = None
    change = str(shot.get("change") or "").strip()
    if len(change) > MAX_CHANGE:
        raise FilmError(f"shot {i + 1}'s change has {len(change)} characters; at most "
                        f"{MAX_CHANGE}")
    return {"id": sid, "who": who, "where": where,
            "start": _start(shot.get("start"), i, cast_of, assets), "change": change,
            "camera": _camera(shot.get("camera"), i), "seconds": _seconds(shot.get("seconds"), i)}


def check(name: Any, cast: Any, shots: Any, *, cast_of: Optional[Callable] = None,
          assets: Optional[Callable] = None) -> dict:
    """The clean film ``{name, cast, shots}`` the store keeps, or
    :class:`FilmError`. ``cast`` = the film's kept things in order, with every
    one a shot names added (a shot never shows what the film does not list).
    ``cast_of(id)`` answers a live kept thing or None (default: the scope's
    cast, normal okuro's read through inside an isolation); ``assets(id)`` a
    Made row or None."""
    cast_of = cast_of or _cast_of_default
    assets = assets or _assets_default
    clean = _line(name)[:MAX_NAME] or UNTITLED
    if cast is None:
        cast = []
    if not isinstance(cast, list):
        raise FilmError("a film's cast is a list of kept people, places and looks")
    ids: list[str] = []
    for cid in cast:
        entry = _cast_entry(cid, cast_of, "the film's cast")
        if entry["id"] not in ids:
            ids.append(entry["id"])
    if shots is None:
        shots = []
    if not isinstance(shots, list):
        raise FilmError("a film's shots are a list")
    if len(shots) > MAX_SHOTS:
        raise FilmError(f"a film holds at most {MAX_SHOTS} shots")
    out = [check_shot(s, i, cast_of=cast_of, assets=assets) for i, s in enumerate(shots)]
    seen: set = set()
    for i, s in enumerate(out):
        if s["id"] in seen:
            raise FilmError(f"shot {i + 1} has the id of another shot")
        seen.add(s["id"])
        for cid in [*s["who"], *([s["where"]] if s["where"] else []),
                    *([s["start"]["cast"]] if (s["start"] or {}).get("from") == "cast" else [])]:
            if cid not in ids:
                ids.append(cid)
    return {"name": clean, "cast": ids, "shots": out}


_COLS = "id, name, cast_ids, shots, flow_id, version, created_at, updated_at"


def _film(row) -> dict:
    out = dict(row)
    out["cast"] = json.loads(out.pop("cast_ids", None) or "[]")
    out["shots"] = json.loads(out.get("shots") or "[]")
    out.pop("deleted_at", None)
    return out


def _from_normal(film: dict) -> dict:
    from okuro.extensions.isolation import FROM_NORMAL

    return {**film, "from_scope": FROM_NORMAL, "read_only": True}


_LIST = ("SELECT id, name, shots, version, updated_at, created_at FROM studio_films "
         "WHERE deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC, id")


def _summary(row) -> dict:
    r = dict(row)
    try:
        n = len(json.loads(r.pop("shots") or "[]"))
    except (TypeError, ValueError):
        n = 0
    return {**r, "shots": n}


def list_films(*, db: Any = None) -> list[dict]:
    """The live films ``[{id, name, shots (how many), version, updated_at}]``,
    the most recently changed first. Inside an isolation normal okuro's films
    come too (read through, never written there): ``from_scope: "normal"``,
    ``read_only: true``."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    rows = [_summary(r) for r in d.fetchall(_LIST)]
    normal = normal_store(d)
    if normal is not None:
        rows += [_from_normal(_summary(r)) for r in normal.fetchall(_LIST)]
        rows.sort(key=lambda r: r["id"])
        rows.sort(key=lambda r: (str(r["updated_at"] or ""), str(r["created_at"] or "")),
                  reverse=True)
    for r in rows:
        r.pop("created_at", None)
    return rows


def get(film_id: str, *, db: Any = None) -> Optional[dict]:
    """``{id, name, cast, shots, flow_id, version, created_at, updated_at}``, or
    None (no such film here, or deleted). The scope's OWN films only: what
    runs and is written (:func:`read` is the page's read through)."""
    row = _db(db).fetchone(f"SELECT {_COLS} FROM studio_films WHERE id = ? AND deleted_at IS NULL",
                           (str(film_id),))
    return _film(row) if row else None


def read(film_id: str, *, db: Any = None) -> Optional[dict]:
    """The film as the page opens it: the scope's own (:func:`get`), else —
    inside an isolation — normal okuro's, ``from_scope: "normal"``,
    ``read_only: true`` (never run or written there: copy it first)."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    own = get(film_id, db=d)
    if own is not None:
        return own
    normal = normal_store(d)
    theirs = get(film_id, db=normal) if normal is not None else None
    return _from_normal(theirs) if theirs is not None else None


def in_normal(film_id: str, *, db: Any = None) -> bool:
    """Inside an isolation: does normal okuro keep this live film (and the
    scope not)? A write or a run naming it is refused (isolation.ReadOnlyNormal)."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    normal = normal_store(d)
    return normal is not None and get(film_id, db=d) is None and get(film_id, db=normal) is not None


def create(name: Any = None, cast: Any = None, shots: Any = None, *, db: Any = None,
           cast_of: Optional[Callable] = None, assets: Optional[Callable] = None) -> dict:
    """A new film at version 1 (no flow yet) -> the stored film."""
    f = check(name, cast, shots, cast_of=cast_of, assets=assets)
    fid, now = str(uuid.uuid4()), _now()
    d = _db(db)
    d.execute("INSERT INTO studio_films (id, name, cast_ids, shots, version, created_at, "
              "updated_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
              (fid, f["name"], json.dumps(f["cast"]), json.dumps(f["shots"], ensure_ascii=False),
               now, now))
    return get(fid, db=d)


def copy(film_id: str, name: Optional[str] = None, *, db: Any = None,
         cast_of: Optional[Callable] = None, assets: Optional[Callable] = None
         ) -> Optional[dict]:
    """A NEW film of the running scope at version 1 with the cast and shots of
    ``film_id`` as :func:`read` gives it — inside an isolation, normal okuro's
    film made the scope's own ("Copy into this mode"); the original is never
    written. Its own flow is made when it is first planned to run. None when
    there is no such film."""
    src = read(film_id, db=db)
    if src is None:
        return None
    return create(name if name is not None else src["name"], src["cast"], src["shots"], db=db,
                  cast_of=cast_of, assets=assets)


def update(film_id: str, version: int, name: Any, cast: Any, shots: Any, *, db: Any = None,
           cast_of: Optional[Callable] = None, assets: Optional[Callable] = None
           ) -> Optional[dict]:
    """Replace a film's name, cast and shots if it is still at ``version`` (one
    compare-and-swap statement) -> the stored film with the bumped version;
    None when there is no such live film here; :class:`FilmConflict` when it
    moved on. ``flow_id`` never changes here."""
    if isinstance(version, bool) or not isinstance(version, int):
        raise FilmError("version must be the whole number the film was read at")
    f = check(name, cast, shots, cast_of=cast_of, assets=assets)
    d = _db(db)
    cur = d.execute(
        "UPDATE studio_films SET name = ?, cast_ids = ?, shots = ?, version = version + 1, "
        "updated_at = ? WHERE id = ? AND version = ? AND deleted_at IS NULL",
        (f["name"], json.dumps(f["cast"]), json.dumps(f["shots"], ensure_ascii=False), _now(),
         str(film_id), version))
    if int(getattr(cur, "rowcount", 0) or 0) == 1:
        return get(film_id, db=d)
    current = get(film_id, db=d)
    if current is None:
        return None
    raise FilmConflict(current)


def set_flow(film_id: str, flow_id: str, *, was: Optional[str] = None, db: Any = None) -> bool:
    """Name the Studio flow the film compiles to — only over the flow it named
    (``was``; None = none yet), so two plans that both made a flow keep the
    first. Not a change of the film's content: the version stays."""
    cur = _db(db).execute(
        "UPDATE studio_films SET flow_id = ? WHERE id = ? AND deleted_at IS NULL "
        "AND flow_id IS ?", (str(flow_id), str(film_id), was))
    return int(getattr(cur, "rowcount", 0) or 0) == 1


def delete(film_id: str, *, db: Any = None) -> bool:
    """Soft-delete a live film and, in the same transaction, the flow it
    compiles to with that flow's runs and takes (studio_flows.delete_in, the
    film's own key — nobody else may delete a film's flow, so it would
    otherwise stay for good). Never the Made items. False when there is no
    such film here. A film whose flow has a run still going is refused
    (studio_flows.FlowConflict RUN_OPEN): stop the run first."""
    from okuro.media import studio_flows

    d = _db(db)
    with d.write() as conn:
        row = conn.execute("SELECT flow_id FROM studio_films WHERE id = ? AND deleted_at IS NULL",
                           (str(film_id),)).fetchone()
        if not row:
            return False
        flow_id = dict(row).get("flow_id") if not isinstance(row, tuple) else row[0]
        why = studio_flows.delete_in(conn, flow_id, {"id": str(film_id)}) if flow_id else None
        if why == studio_flows.RUN_OPEN:
            open_flow = flow_id
        else:
            open_flow = None
            conn.execute("UPDATE studio_films SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                         (_now(), str(film_id)))
    if open_flow is not None:
        raise studio_flows.FlowConflict(studio_flows.get(open_flow, db=d) or
                                        {"id": open_flow, "doc": {}, "version": 0},
                                        studio_flows.RUN_OPEN)
    return True


__all__ = ["FilmConflict", "FilmError", "MAX_CHANGE", "MAX_NAME", "MAX_SECONDS", "MAX_SHOTS",
           "MAX_WHO", "PLACE", "START_FROM", "UNTITLED", "VERSION_CONFLICT", "check",
           "check_shot", "copy", "create", "delete", "get", "in_normal", "list_films",
           "new_shot_id", "read", "set_flow", "update"]
