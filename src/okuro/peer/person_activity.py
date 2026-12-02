# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.person_activity — the owner's activity log per person (note ·
#   met · follow-up · pinned quote), owner level only, with a generic
#   follow-up todo that carries no owner text (contract r2 U-P1, critique B3).
# index: KINDS | MAX_CHARS | QUOTE_MAX | ActivityRefused | activity_add |
#   activity_get | activity_list | activity_done | activity_delete |
#   followup_event_id
# AGENT_HEADER_END -->
"""What the owner logs about a person: notes, meetings, follow-ups, pins.

OWNER LEVEL ONLY. Notes and todos are agent-readable stores; this table is
not (critique B3). Every write names an owner-session writer
(``store.OWNER_WRITER``) — anything else is refused here, below the route,
so no other door can write it. No render path reads this table (owner ruling
N1 = B: composer data is held out of renders); a captured-prompt test pins it.

FOLLOW-UPS. A follow-up gets one todo with a generic title — "Follow up with
<display name>", the agent-level name only — and the person page path as its
detail (owner ruling D-B2-5). The text stays here. The todo's
``source_event_id`` is ``people:followup:<person_id>:<activity id>``, which
is how person_erase finds and deletes it. todo_add dedupes on title +
project, so a second open follow-up for the same person shares the first
one's todo; it is closed or deleted only when no open follow-up still uses
it.

HISTORY. Adding or deleting an entry appends a person_profile_history row
(field_path ``activity``, axis = kind) holding the id, kind and date — never
the text, so a deleted note leaves no copy behind (owner ruling B4-R6).
"""

from __future__ import annotations

import secrets
from typing import Any, Iterable

KINDS: tuple[str, ...] = ("note", "met", "followup", "pin")
# What the composer may create; pins come from the memory-link pin route.
COMPOSER_KINDS: tuple[str, ...] = ("note", "met", "followup")
MAX_CHARS = 4000
QUOTE_MAX = 300          # a pin is a verbatim quote (R1-D2 = B)
ID_PREFIX = "act_"
_PAGE_MAX = 200


class ActivityRefused(ValueError):
    """A refused activity write; ``detail`` = ``{code, message}`` (→ 400)."""

    status_code = 400

    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.detail: dict[str, Any] = {"code": code, "message": message}


def followup_event_id(person_id: str, activity_id: str) -> str:
    return f"people:followup:{person_id}:{activity_id}"


def _person(db, person_id: str) -> dict:
    row = db.fetchone("SELECT id, display_name, active FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise LookupError(f"Person not found: {person_id}")
    return row


def _require_owner_writer(writer: str | None) -> None:
    from okuro.peer.profile_v2.store import origin_of

    if origin_of(None, writer) != "owner":
        raise ActivityRefused("owner_session_required",
                              "Activity is written by the owner only (owner session).",
                              status_code=403)


def _text(kind: str, text: Any) -> str | None:
    if text is not None and not isinstance(text, str):
        raise ActivityRefused("empty_text", "text must be a string.")
    text = (text or "").strip() or None
    if kind in ("note", "pin") and not text:
        raise ActivityRefused("empty_text", f"A {kind} needs text.")
    limit = QUOTE_MAX if kind == "pin" else MAX_CHARS
    if text and len(text) > limit:
        raise ActivityRefused("text_too_long", f"text holds at most {limit} characters.")
    return text


def _todo(db, todo_id: str | None) -> dict | None:
    if not todo_id:
        return None
    row = db.fetchone("SELECT id, status FROM todos WHERE id = ?", (todo_id,))
    return {"id": row["id"], "status": row["status"]} if row else None


def _shape(db, row: dict) -> dict[str, Any]:
    from okuro.peer.stamps import iso_z

    return {"id": row["id"], "person_id": row["person_id"], "kind": row["kind"],
            "at": iso_z(row["at"]), "text": row["text"], "due_at": iso_z(row["due_at"]),
            "done_at": iso_z(row["done_at"]), "todo": _todo(db, row["todo_id"]),
            "ref": row["ref"], "writer": row["writer"], "created_at": iso_z(row["created_at"])}


def _history(c, person_id: str, kind: str, *, old: Any, new: Any, writer: str) -> None:
    from okuro.peer.sources import record_history

    record_history(c, person_id, "activity", axis=kind, old_value=old, new_value=new,
                   source=f"activity@{writer}")


def activity_add(person_id: str, kind: str, *, text: str | None = None, at: str | None = None,
                 due_at: str | None = None, ref: str | None = None,
                 writer: str | None) -> dict[str, Any]:
    """Log one entry. LookupError for a missing person; ActivityRefused for a
    bad kind, an empty or too-long text, a due date on anything but a
    follow-up, a ref on anything but a pin, or a writer that is not the
    owner's session; ValueError for an inactive person or a bad date."""
    from okuro.db import get_db
    from okuro.peer.relations import require_active_person
    from okuro.peer.stamps import db_stamp, now_db

    _require_owner_writer(writer)
    if kind not in KINDS:
        raise ActivityRefused("invalid_kind", f"kind must be one of {', '.join(KINDS)}.")
    db = get_db()
    person = _person(db, person_id)
    require_active_person(db, person_id)
    body = _text(kind, text)
    if due_at is not None and kind != "followup":
        raise ActivityRefused("due_at_only_followup", "Only a follow-up has a due date.")
    if ref is not None and kind != "pin":
        raise ActivityRefused("ref_only_pin", "Only a pinned quote has a ref.")
    if kind == "pin" and not (isinstance(ref, str) and ref.split(":", 1)[0] in ("mem", "art", "note")
                              and ref.split(":", 1)[-1]):
        raise ActivityRefused("invalid_ref", "A pin's ref is mem:<id>, art:<id> or note:<id>.")
    when = db_stamp(at, field="at") if at else now_db()
    due = db_stamp(due_at, field="due_at") if due_at else None

    aid = f"{ID_PREFIX}{secrets.token_hex(6)}"
    with db.write():
        db.conn.execute(
            """INSERT INTO person_activity (id, person_id, kind, at, text, due_at, ref, writer)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (aid, person_id, kind, when, body, due, ref, writer))
        _history(db.conn, person_id, kind, old=None,
                 new={"activity_id": aid, "kind": kind, "at": when}, writer=writer)

    if kind == "followup":
        from okuro.sense.todos import todo_add

        try:
            from okuro.peer.people_triggers import person_page, person_todo_title

            todo = todo_add(person_todo_title(db, f"Follow up with {person['display_name']}",
                                              person_id),
                            detail=person_page(person_id), priority=3,
                            project="okuro-people", due_at=due, source="system",
                            source_event_id=followup_event_id(person_id, aid),
                            context={"person_id": person_id, "activity_id": aid})
            db.execute("UPDATE person_activity SET todo_id = ?, updated_at = datetime('now') "
                       "WHERE id = ?", (todo["id"], aid))
        except Exception:  # noqa: BLE001 — the entry stands; the todo is a convenience
            import logging

            logging.getLogger(__name__).warning("follow-up todo not created for %s", aid)
    return activity_get(aid)


def activity_get(activity_id: str) -> dict[str, Any]:
    """One entry; LookupError when there is none."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM person_activity WHERE id = ?", (activity_id,))
    if not row:
        raise LookupError(f"Activity not found: {activity_id}")
    return _shape(db, row)


def activity_list(person_id: str, *, kinds: Iterable[str] | None = None,
                  before: str | None = None, limit: int = 50) -> dict[str, Any]:
    """``{items, next_before, max_chars}``, newest first. ``before`` is the
    ``next_before`` cursor of the previous page."""
    from okuro.db import get_db

    db = get_db()
    _person(db, person_id)
    wanted = [k for k in (kinds or []) if k]
    bad = [k for k in wanted if k not in KINDS]
    if bad:
        raise ActivityRefused("invalid_kind", f"kind must be one of {', '.join(KINDS)}.")
    limit = max(1, min(int(limit), _PAGE_MAX))
    sql = "SELECT * FROM person_activity WHERE person_id = ?"
    params: list[Any] = [person_id]
    if wanted:
        sql += f" AND kind IN ({', '.join('?' for _ in wanted)})"
        params += wanted
    if before:
        at, _, aid = str(before).partition("|")
        sql += " AND (at < ? OR (at = ? AND id < ?))"
        params += [at, at, aid]
    sql += " ORDER BY at DESC, id DESC LIMIT ?"
    params.append(limit + 1)
    rows = db.fetchall(sql, tuple(params))
    page = rows[:limit]
    nxt = f"{page[-1]['at']}|{page[-1]['id']}" if len(rows) > limit else None
    return {"items": [_shape(db, r) for r in page], "next_before": nxt, "max_chars": MAX_CHARS}


def _todo_still_used(db, todo_id: str, except_id: str) -> bool:
    return bool(db.fetchone(
        "SELECT 1 FROM person_activity WHERE todo_id = ? AND id <> ? AND kind = 'followup' "
        "AND done_at IS NULL", (todo_id, except_id)))


def activity_done(activity_id: str, *, writer: str | None) -> dict[str, Any]:
    """Mark a follow-up done and close its todo (unless another open
    follow-up shares it). Idempotent."""
    from okuro.db import get_db

    _require_owner_writer(writer)
    db = get_db()
    row = db.fetchone("SELECT * FROM person_activity WHERE id = ?", (activity_id,))
    if not row:
        raise LookupError(f"Activity not found: {activity_id}")
    if row["kind"] != "followup":
        raise ActivityRefused("not_followup", "Only a follow-up can be marked done.")
    if row["done_at"] is None:
        db.execute("UPDATE person_activity SET done_at = datetime('now'), "
                   "updated_at = datetime('now') WHERE id = ?", (activity_id,))
        todo = _todo(db, row["todo_id"])
        if todo and todo["status"] in ("open", "doing") \
                and not _todo_still_used(db, todo["id"], activity_id):
            from okuro.sense.todos import todo_update

            todo_update(todo["id"], status="done", reason="follow-up marked done on the person page")
    return activity_get(activity_id)


def activity_delete(activity_id: str, *, writer: str | None) -> dict[str, Any]:
    """Delete one entry. History keeps a row with id, kind and date — never
    the text. A follow-up's todo goes with it (unless another open follow-up
    shares it)."""
    from okuro.db import get_db

    _require_owner_writer(writer)
    db = get_db()
    row = db.fetchone("SELECT * FROM person_activity WHERE id = ?", (activity_id,))
    if not row:
        raise LookupError(f"Activity not found: {activity_id}")
    with db.write():
        db.conn.execute("DELETE FROM person_activity WHERE id = ?", (activity_id,))
        if row["todo_id"] and not _todo_still_used(db, row["todo_id"], activity_id):
            db.conn.execute("DELETE FROM todos WHERE id = ?", (row["todo_id"],))
        _history(db.conn, row["person_id"], row["kind"],
                 old={"activity_id": activity_id, "kind": row["kind"], "at": row["at"]},
                 new=None, writer=writer)
    return {"ok": True}


__all__ = [
    "ActivityRefused", "COMPOSER_KINDS", "ID_PREFIX", "KINDS", "MAX_CHARS", "QUOTE_MAX",
    "activity_add", "activity_delete", "activity_done", "activity_get", "activity_list",
    "followup_event_id",
]
