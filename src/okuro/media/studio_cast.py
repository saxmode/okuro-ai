# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO CAST (Film plan A1) — the people, places and looks a person
#          KEEPS for re-use across shots: "Keep as Person · Mia". A kept thing
#          is a name, the "use as" role it plays (media/use_as.py, families
#          who + look only), its PICTURES (Made store ids; the first is the
#          main view, more views — side, back, close-up — come later) and its
#          locked FACTS (short lines that must hold in every shot: "red wool
#          coat"). Identity lives in the pictures, never only in words: words
#          drift between stages (SVI audit 2026-11-09). Table studio_cast
#          (migration 266), per scope through isolation.scoped_db, written by
#          version like media/studio_flows (a stale writer gets CastConflict
#          with the stored entry). Delete is soft. No model knowledge: a role
#          is keepable by its catalogue family, a picture fits a role by its
#          medium (file_media.media_of in the role's ``takes``).
#          propose() turns a picture's STORED reading (studio_reader, never a
#          new read) into "Keep as …" suggestions: one per handle whose name is
#          a keepable role's label; other handles are offered with no role.
#          Inside an isolation normal okuro's kept things are read THROUGH (like
#          the list library): listed and got with ``from_scope: "normal"``; a
#          change makes the scope's own copy with the same id (_shadow) and
#          okuro.db stays as it was; deleting one only normal keeps is refused.
# index:
#   KEEP_FAMILIES / MAX_NAME / MAX_FACT / MAX_FACTS / MAX_PICTURES / MAX_VIEW / VERSION_CONFLICT
#   class CastError (422) / class CastConflict (409, .current)
#   def keepable_roles / def check
#   def list_cast / get / create / update / delete / propose
#   FRONT / def ref_pictures (CHAR-R: its pictures for a step's reference ports —
#   best-matching view first, then its front)
# AGENT_HEADER_END -->
"""Studio cast: the people, places and looks kept for re-use, written by version."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from okuro.media import use_as as U

#: The "use as" families a kept thing may play: who it is and how it looks.
#: Time, sound and words roles describe one result, not a thing to keep.
KEEP_FAMILIES = ("who", "look")
MAX_NAME = 80
MAX_FACT = 200
MAX_FACTS = 20
MAX_PICTURES = 12
MAX_VIEW = 40
#: CastConflict.reason: the entry moved on past the writer's version.
VERSION_CONFLICT = "version_conflict"


class CastError(ValueError):
    """A kept thing the store will not keep, in plain words."""


class CastConflict(Exception):
    """A write on a version the entry has moved past. ``current`` = the stored
    entry, so the page can reconcile instead of overwriting."""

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


def keepable_roles() -> list[dict]:
    """The roles a kept thing may play, in catalogue order: ``[{id, family,
    label, takes}]``."""
    return [{"id": u.id, "family": u.family, "label": u.label, "takes": list(u.takes)}
            for u in U.USE_AS if u.family in KEEP_FAMILIES]


def _role(role: Any) -> U.UseAs:
    rid = U.canonical(str(role or ""))
    got = U.get(rid) if rid else None
    if got is None:
        raise CastError(f"{role!r} is no \"use as\" role okuro knows")
    if got.family not in KEEP_FAMILIES:
        raise CastError(f"{got.label} describes one result; keep a person, a place, "
                        f"an object or a look instead")
    return got


def _pictures(pictures: Any, role: U.UseAs, *, assets: Any) -> list[dict]:
    from okuro.media.file_media import media_of

    if not isinstance(pictures, list) or not pictures:
        raise CastError("a kept thing needs at least one picture")
    if len(pictures) > MAX_PICTURES:
        raise CastError(f"a kept thing holds at most {MAX_PICTURES} pictures")
    out, seen = [], set()
    for i, p in enumerate(pictures):
        if isinstance(p, str):
            p = {"asset": p}
        if not isinstance(p, dict) or not isinstance(p.get("asset"), str) or not p["asset"]:
            raise CastError(f"picture {i + 1} needs the id of a Made item")
        aid = p["asset"]
        if aid in seen:
            raise CastError(f"picture {i + 1} is already in this kept thing")
        seen.add(aid)
        row = assets(aid)
        if row is None:
            raise CastError(f"picture {i + 1} is not in Made here")
        medium = media_of(row)
        if medium not in role.takes:
            raise CastError(f"picture {i + 1} is a {medium or 'file'}; "
                            f"{role.label} takes {' or '.join(role.takes)}")
        view = _line(p.get("view"))[:MAX_VIEW]
        out.append({"asset": aid, "view": view} if view else {"asset": aid})
    return out


def _facts(facts: Any) -> list[str]:
    if facts is None:
        return []
    if not isinstance(facts, list):
        raise CastError("facts are a list of short lines")
    out: list[str] = []
    for i, f in enumerate(facts):
        if not isinstance(f, str):
            raise CastError(f"fact {i + 1} is not text")
        line = _line(f)
        if not line:
            continue
        if len(line) > MAX_FACT:
            raise CastError(f"fact {i + 1} has {len(line)} characters; a fact holds at most "
                            f"{MAX_FACT}")
        if line.lower() not in (o.lower() for o in out):
            out.append(line)
    if len(out) > MAX_FACTS:
        raise CastError(f"a kept thing holds at most {MAX_FACTS} facts")
    return out


def _source(source: Any) -> Optional[str]:
    if source is None:
        return None
    if not isinstance(source, dict) or not isinstance(source.get("asset"), str):
        raise CastError("source names the Made item it was kept from")
    keep = {"asset": source["asset"]}
    if _line(source.get("handle")):
        keep["handle"] = _line(source["handle"])[:MAX_VIEW]
    return json.dumps(keep, ensure_ascii=False, separators=(",", ":"))


def check(name: Any, role: Any, pictures: Any, facts: Any = None, *,
          assets: Any = None) -> dict:
    """The clean entry ``{name, role, pictures, facts}`` the store keeps, or
    :class:`CastError` in plain words. ``assets(id)`` answers a Made row or
    None (default: the store rows readable in this scope)."""
    if assets is None:
        from okuro.assets import store

        assets = store.get_asset
    clean = _line(name)
    if not clean:
        raise CastError("a kept thing needs a name")
    if len(clean) > MAX_NAME:
        raise CastError(f"a name holds at most {MAX_NAME} characters")
    r = _role(role)
    return {"name": clean, "role": r.id, "pictures": _pictures(pictures, r, assets=assets),
            "facts": _facts(facts)}


def _entry(row) -> dict:
    out = dict(row)
    out["pictures"] = json.loads(out.get("pictures") or "[]")
    out["facts"] = json.loads(out.get("facts") or "[]")
    out["source"] = json.loads(out["source"]) if out.get("source") else None
    out.pop("deleted_at", None)
    return out


_COLS = "id, name, role, pictures, facts, source, version, created_at, updated_at"


def _normal(d: Any):
    """okuro.db when ``d`` is an isolation's store (normal okuro's cast is read
    through there, like the list library), else None."""
    from okuro.extensions.isolation import normal_store

    return normal_store(d)


def _from_normal(entry: dict) -> dict:
    from okuro.extensions.isolation import FROM_NORMAL

    return {**entry, "from_scope": FROM_NORMAL}


def _own(cast_id: str, d: Any) -> Optional[dict]:
    row = d.fetchone(f"SELECT {_COLS} FROM studio_cast WHERE id = ? AND deleted_at IS NULL",
                     (str(cast_id),))
    return _entry(row) if row else None


def list_cast(role: Optional[str] = None, *, db: Any = None) -> list[dict]:
    """The live kept things, newest change first; only ``role``'s when given.
    Inside an isolation normal okuro's kept things come too (read through,
    ``from_scope: "normal"``), except where the scope keeps its own live copy
    of one (:func:`update` made it, same id)."""
    sql = f"SELECT {_COLS} FROM studio_cast WHERE deleted_at IS NULL"
    args: tuple = ()
    if role:
        sql += " AND role = ?"
        args = (U.canonical(role) or str(role),)
    sql += " ORDER BY updated_at DESC, created_at DESC, id"
    d = _db(db)
    out = [_entry(r) for r in d.fetchall(sql, args)]
    normal = _normal(d)
    if normal is not None:
        mine = {r["id"] for r in d.fetchall("SELECT id FROM studio_cast WHERE deleted_at IS NULL")}
        out += [_from_normal(_entry(r)) for r in normal.fetchall(sql, args) if r["id"] not in mine]
        out.sort(key=lambda e: e["id"])
        out.sort(key=lambda e: (str(e["updated_at"] or ""), str(e["created_at"] or "")), reverse=True)
    return out


def get(cast_id: str, *, db: Any = None) -> Optional[dict]:
    """One live kept thing, or None (no such entry here, or deleted). Inside an
    isolation, normal okuro's is read through (``from_scope: "normal"``) unless
    the scope keeps its own live copy."""
    d = _db(db)
    own = _own(cast_id, d)
    if own is not None:
        return own
    normal = _normal(d)
    theirs = _own(cast_id, normal) if normal is not None else None
    return _from_normal(theirs) if theirs is not None else None


def _shadow(cast_id: str, version: int, d: Any) -> None:
    """Before a change inside an isolation of a thing only normal okuro keeps
    live: the scope gets its own copy of it, same id (the list library's rule),
    which it reads from then on — okuro.db stays as it was. A writer holding
    an older version than normal's gets :class:`CastConflict` with normal's
    entry, and no copy is made."""
    normal = _normal(d)
    if normal is None or _own(cast_id, d) is not None:
        return
    theirs = _own(cast_id, normal)
    if theirs is None:
        return
    if theirs["version"] != version:
        raise CastConflict(_from_normal(theirs))
    row = dict(normal.fetchone("SELECT * FROM studio_cast WHERE id = ?", (str(cast_id),)))
    mine = {r["name"] for r in d.fetchall("PRAGMA table_info(studio_cast)")}
    cols = [c for c in row if c in mine]
    # INSERT OR REPLACE: a copy the scope deleted before is the copy again
    d.execute(f"INSERT OR REPLACE INTO studio_cast ({', '.join(cols)}) VALUES "
              f"({', '.join('?' for _ in cols)})", tuple(row[c] for c in cols))


def create(name: Any, role: Any, pictures: Any, facts: Any = None, *, source: Any = None,
           db: Any = None, assets: Any = None) -> dict:
    """Keep a new thing at version 1 -> the stored entry."""
    e = check(name, role, pictures, facts, assets=assets)
    src = _source(source)
    cid, now = str(uuid.uuid4()), _now()
    d = _db(db)
    d.execute("INSERT INTO studio_cast (id, name, role, pictures, facts, source, version, "
              "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
              (cid, e["name"], e["role"], json.dumps(e["pictures"], ensure_ascii=False),
               json.dumps(e["facts"], ensure_ascii=False), src, now, now))
    return get(cid, db=d)


def update(cast_id: str, version: int, name: Any, role: Any, pictures: Any, facts: Any = None,
           *, db: Any = None, assets: Any = None) -> Optional[dict]:
    """Replace a kept thing's name, role, pictures and facts if it is still at
    ``version`` (one compare-and-swap statement) -> the stored entry with the
    bumped version; None when there is no such live entry here;
    :class:`CastConflict` when it moved on. ``source`` never changes."""
    if isinstance(version, bool) or not isinstance(version, int):
        raise CastError("version must be the whole number the entry was read at")
    e = check(name, role, pictures, facts, assets=assets)
    d = _db(db)
    _shadow(cast_id, version, d)
    cur = d.execute(
        "UPDATE studio_cast SET name = ?, role = ?, pictures = ?, facts = ?, "
        "version = version + 1, updated_at = ? WHERE id = ? AND version = ? "
        "AND deleted_at IS NULL",
        (e["name"], e["role"], json.dumps(e["pictures"], ensure_ascii=False),
         json.dumps(e["facts"], ensure_ascii=False), _now(), str(cast_id), version))
    if int(getattr(cur, "rowcount", 0) or 0) == 1:
        return get(cast_id, db=d)
    current = _own(cast_id, d)
    if current is None:
        return None
    raise CastConflict(current)


def delete(cast_id: str, *, db: Any = None) -> bool:
    """Soft-delete a live kept thing. False when there is no such entry here.
    Inside an isolation, a thing only normal okuro keeps is refused
    (isolation.ReadOnlyNormal): it is read there, never removed from it; the
    scope's own copy of one may go — normal's shows again."""
    from okuro.extensions.isolation import ReadOnlyNormal

    d = _db(db)
    cur = d.execute(
        "UPDATE studio_cast SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
        (_now(), str(cast_id)))
    if int(getattr(cur, "rowcount", 0) or 0) == 1:
        return True
    normal = _normal(d)
    if normal is not None and _own(cast_id, normal) is not None:
        raise ReadOnlyNormal([cast_id])
    return False


def propose(asset: str, *, db: Any = None) -> dict:
    """"Keep as …" suggestions for a picture from its STORED main reading
    (never a new read): ``{reading: done | none, proposals: [{handle, role,
    facts}]}``. ``role`` is the keepable role whose label IS the handle's name
    (Person -> person, Place -> place), else None (the person picks). Only
    handles of the keepable families are offered; ``facts`` = the handle's
    peek as one line."""
    from okuro.media.studio_reader import family_of
    from okuro.media.studio_roles import stored_reading

    reading = stored_reading(asset=str(asset), db=db)
    if reading is None:
        return {"reading": "none", "proposals": []}
    try:
        handles = json.loads(reading.get("handles") or "[]")
    except (TypeError, ValueError):
        handles = []
    by_label = {r["label"].lower(): r["id"] for r in keepable_roles()}
    out = []
    for h in handles if isinstance(handles, list) else []:
        if not isinstance(h, dict):
            continue
        name = _line(h.get("name"))
        family = h.get("family") or family_of(str(reading.get("thing") or "picture"), name)
        if not name or family not in KEEP_FAMILIES:
            continue
        peek = _line(h.get("peek"))[:MAX_FACT]
        out.append({"handle": name, "role": by_label.get(name.lower()),
                    "facts": [peek] if peek else []})
    return {"reading": "done", "proposals": out}


# --- which of its pictures a step is given (CHAR-R) ------------------------------------------

#: the view word that names the front (a kept thing without one: its main picture)
FRONT = "front"
_WORD = re.compile(r"[a-z0-9]+")


def _words(text: Any) -> list[str]:
    return _WORD.findall(str(text or "").lower())


def ref_pictures(entry: Optional[dict], *, best: Optional[str] = None,
                 words: Optional[str] = None) -> list[str]:
    """A kept thing's pictures for a step's reference ports, best first, once
    each: its BEST-MATCHING view — ``best`` (a picture of it the caller already
    chose: the one a Studio role was given), else the view whose label's words
    are all named in ``words`` (a shot's change: "she turns her back" -> the
    "back" view) — then its FRONT view (the one labelled front, else its main
    picture). Read from the person's own labels and words; no model."""
    pics = [p for p in (entry or {}).get("pictures") or [] if isinstance(p, dict) and p.get("asset")]
    if not pics:
        return []
    out: list[str] = []
    if best and any(p["asset"] == best for p in pics):
        out.append(best)
    else:
        said = set(_words(words))
        hit = next((p for p in pics if _words(p.get("view")) and set(_words(p.get("view"))) <= said
                    and FRONT not in _words(p.get("view"))), None)
        if hit is not None:
            out.append(hit["asset"])
    front = next((p for p in pics if FRONT in _words(p.get("view"))), pics[0])
    out.append(front["asset"])
    return list(dict.fromkeys(out))


__all__ = ["FRONT", "KEEP_FAMILIES", "MAX_FACT", "MAX_FACTS", "MAX_NAME", "MAX_PICTURES",
           "MAX_VIEW", "VERSION_CONFLICT", "CastConflict", "CastError", "check", "create",
           "delete", "get", "keepable_roles", "list_cast", "propose", "ref_pictures", "update"]
