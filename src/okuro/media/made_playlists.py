# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MADE PLAYLISTS — the owner's named, ordered lists of clips (migration
#          262) that Made plays full screen, endlessly. A list holds only CLIPS
#          (video results) of the running scope's own store: every call reads
#          the asset store's database (assets.store.get_db), so an isolated
#          scope has playlists of its own, can only hold results of its own
#          store, and never sees okuro's — and okuro's never see its. A result
#          that left Made (deleted) or the store drops out of the list when it
#          is read; the saved order is untouched until the list is saved again.
#          A clip may repeat in a list (the position is the key).
# index:
#   MAX_NAME / MAX_ITEMS / class PlaylistError
#   def list_all / get / create / update / append / delete
# AGENT_HEADER_END -->
"""Made playlists: ordered lists of clips, per scope."""

from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional

MAX_NAME = 120
#: A list of clips this long is a mistake, not a playlist.
MAX_ITEMS = 500


class PlaylistError(ValueError):
    """A playlist call that cannot be done (unknown list, empty name, not a clip)."""


def _db(db: Any):
    if db is not None:
        return db
    from okuro.assets import store

    return store.get_db()


def _name(name: Optional[str]) -> str:
    clean = " ".join(str(name or "").split())[:MAX_NAME]
    if not clean:
        raise PlaylistError("a playlist needs a name")
    return clean


def _row(db, playlist_id: str) -> dict:
    row = db.fetchone("SELECT * FROM made_playlists WHERE id = ?", (str(playlist_id),))
    if not row:
        raise PlaylistError(f"no playlist {playlist_id!r}")
    return dict(row)


def _clips(db, ids: Iterable[str]) -> list[dict]:
    """The Made items for ``ids`` in the order given (a repeat repeats), only
    clips this scope's store holds and Made still shows — inside an isolation
    never normal okuro's, which its Made reads through (media/made_scope)."""
    from okuro.media import made
    from okuro.media.made_scope import here_only

    order = [str(i) for i in ids if i]
    with here_only():
        by_id = {it["id"]: it for it in made.items_of(order, db=db) if it.get("kind") == "clip"}
    return [by_id[i] for i in order if i in by_id]


def _saved_ids(db, playlist_id: str) -> list[str]:
    return [r["asset_id"] for r in db.fetchall(
        "SELECT asset_id FROM made_playlist_items WHERE playlist_id = ? ORDER BY pos",
        (playlist_id,))]


def list_all(*, db: Any = None) -> list[dict]:
    """Every playlist ``{id, name, count, updated_at}``, newest change first;
    ``count`` = the clips it plays now (a deleted result is not counted)."""
    db = _db(db)
    out = []
    for r in db.fetchall("SELECT * FROM made_playlists ORDER BY updated_at DESC, name COLLATE NOCASE"):
        out.append({"id": r["id"], "name": r["name"], "updated_at": r["updated_at"],
                    "count": len(_clips(db, _saved_ids(db, r["id"])))})
    return out


def get(playlist_id: str, *, db: Any = None) -> dict:
    """``{id, name, updated_at, ids, items}`` — the clips it plays now, in order
    (``items`` are Made items, ``ids`` their ids)."""
    db = _db(db)
    row = _row(db, playlist_id)
    items = _clips(db, _saved_ids(db, row["id"]))
    return {"id": row["id"], "name": row["name"], "updated_at": row["updated_at"],
            "ids": [it["id"] for it in items], "items": items}


def _checked(db, ids: Iterable[str]) -> list[str]:
    """``ids`` as a play order, each a clip of THIS scope's store that Made still
    shows — else :class:`PlaylistError`, before anything is written."""
    order = [str(i) for i in ids if i]
    if len(order) > MAX_ITEMS:
        raise PlaylistError(f"a playlist holds at most {MAX_ITEMS} clips")
    held = {it["id"] for it in _clips(db, order)}
    bad = [i for i in dict.fromkeys(order) if i not in held]
    if bad:
        raise PlaylistError(f"not a clip in Made here: {', '.join(bad[:3])}")
    return order


def _put_items(db, playlist_id: str, order: list[str]) -> None:
    """Replace the list's clips by ``order`` (already :func:`_checked`)."""
    with db.write():
        db.execute("DELETE FROM made_playlist_items WHERE playlist_id = ?", (playlist_id,))
        db.conn.executemany(
            "INSERT INTO made_playlist_items (playlist_id, pos, asset_id) VALUES (?, ?, ?)",
            [(playlist_id, n, a) for n, a in enumerate(order)])
        db.execute("UPDATE made_playlists SET updated_at = datetime('now') WHERE id = ?",
                   (playlist_id,))


def create(name: str, ids: Optional[Iterable[str]] = None, *, db: Any = None) -> dict:
    """A new playlist, holding ``ids`` (clips) in that order. Returns :func:`get`."""
    db = _db(db)
    clean = _name(name)
    order = _checked(db, ids or [])
    pid = str(uuid.uuid4())
    db.execute("INSERT INTO made_playlists (id, name) VALUES (?, ?)", (pid, clean))
    _put_items(db, pid, order)
    return get(pid, db=db)


def update(playlist_id: str, *, name: Optional[str] = None, ids: Optional[Iterable[str]] = None,
           db: Any = None) -> dict:
    """Rename (``name``) and/or replace the clips (``ids``; reorder, remove and
    add are all "save the new order"). Only what is sent changes; a bad name or
    id changes nothing."""
    db = _db(db)
    _row(db, playlist_id)
    clean = _name(name) if name is not None else None
    order = _checked(db, ids) if ids is not None else None
    if clean is not None:
        db.execute("UPDATE made_playlists SET name = ?, updated_at = datetime('now') WHERE id = ?",
                   (clean, playlist_id))
    if order is not None:
        _put_items(db, playlist_id, order)
    return get(playlist_id, db=db)


def append(playlist_id: str, ids: Iterable[str], *, db: Any = None) -> dict:
    """Add the clips among ``ids`` to the END of the playlist: what a selection
    in Made holds is not known to be all clips, so anything that is not one
    (a picture, a sound), is not in this scope's store, or is already in the
    list is skipped, not refused. ``{playlist, added, skipped}`` (:func:`get`)."""
    db = _db(db)
    _row(db, playlist_id)
    asked = list(dict.fromkeys(str(i) for i in ids if i))
    have = [it["id"] for it in _clips(db, _saved_ids(db, playlist_id))]
    new = [it["id"] for it in _clips(db, asked) if it["id"] not in have]
    if new:
        _put_items(db, playlist_id, _checked(db, have + new))
    return {"playlist": get(playlist_id, db=db), "added": len(new), "skipped": len(asked) - len(new)}


def delete(playlist_id: str, *, db: Any = None) -> dict:
    """Delete the playlist; its clips stay in Made."""
    db = _db(db)
    _row(db, playlist_id)
    with db.write():
        db.execute("DELETE FROM made_playlist_items WHERE playlist_id = ?", (playlist_id,))
        db.execute("DELETE FROM made_playlists WHERE id = ?", (playlist_id,))
    return {"deleted": playlist_id}


__all__ = ["MAX_ITEMS", "MAX_NAME", "PlaylistError", "append", "create", "delete", "get", "list_all",
           "update"]
