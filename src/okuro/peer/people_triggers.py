# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.people_triggers — the "take the survey about <name>" todo
#   when a new professional contact appears (owner goal 51abe0ad item 7, r3
#   §3.3, ruling R3-D5): after person_add's commit, one todo per person,
#   deduped across every status, a digest for bulk adds, closed by the
#   survey and erased with the person.
# index: SURVEY_EVENT_PREFIX | BULK_THRESHOLD | PEOPLE_ROUTE | person_page |
#   survey_event_id | digest_event_id | person_todo_title | on_person_added |
#   name_digest (the weekly "N new people okuro saw" todo) | close_survey_todo
# AGENT_HEADER_END -->
"""The survey trigger.

WHEN. ``person_add`` calls :func:`on_person_added` after its write
transaction committed, and only for a real insert (a refused re-add never
fires). It never raises: a todo that cannot be filed must not fail the add.

WHO. Professional scope only (R3-D5): a private person is surveyed when the
owner opens it by hand; a dry-run person, an inactive one and one that
already has the todo — open, done or dropped — get nothing.

WHAT. Title "Take the survey about <display name>" (the agent-level name,
no owner text), no detail beyond the person page path, context
``{person_id}``, ``source_event_id = people:survey-about:<person_id>`` — the
key person_erase deletes it by. Priority 3; 2 for a person who came from a
blank import, because they already stated their own profile.

BULK. From the BULK_THRESHOLD-th survey todo within an hour on, the rest of
that hour's people go into ONE digest todo per hour that names nobody
("Take surveys about N new people — see the Directory"); the Directory
computes who they are, so the digest holds no person id to erase.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("okuro.peer.people_triggers")

SURVEY_EVENT_PREFIX = "people:survey-about:"
DIGEST_EVENT_PREFIX = "people:survey-digest:"
BULK_THRESHOLD = 3            # the 3rd survey todo within an hour starts the digest
PROJECT = "okuro-people"
#: The web leaf DELIVER › PEOPLE (``/deliver/people-ng`` until PEOPLE-PORT W5).
#: Every todo link this package writes starts here — the frontend's one
#: constant is ``components/people-ng/person/model.ts::PEOPLE_PATH``. A todo
#: stored with the old address still opens: ``shell/routes.ts::LEAF_RENAMES``
#: respells ``/deliver/people-ng/<id>?…`` with its tail and query.
PEOPLE_ROUTE = "/deliver/people"


def person_page(person_id: str, query: str = "") -> str:
    """The person page's address, with ``query`` (no ``?``) when given."""
    return f"{PEOPLE_ROUTE}/{person_id}" + (f"?{query}" if query else "")


def survey_event_id(person_id: str) -> str:
    return f"{SURVEY_EVENT_PREFIX}{person_id}"


def digest_event_id(at: datetime | None = None) -> str:
    at = at or datetime.now(timezone.utc)
    return f"{DIGEST_EVENT_PREFIX}{at.strftime('%Y-%m-%dT%H')}"


def person_todo_title(db, base: str, person_id: str) -> str:
    """``base`` for this person's todo — with the person id appended when an
    open todo of ANOTHER person already has that title. todo_add dedupes on
    title + project, so two people of the same name (a possible duplicate)
    would otherwise share one todo."""
    for r in db.fetchall("SELECT context FROM todos WHERE title = ? AND project = ? "
                         "AND status IN ('open', 'doing')", (base, PROJECT)):
        try:
            other = json.loads(r["context"] or "{}").get("person_id")
        except (TypeError, ValueError, AttributeError):
            other = None
        if other and other != person_id:
            return f"{base} ({person_id})"
    return base


def _digest(db, now: datetime) -> dict[str, Any]:
    from okuro.sense.todos import todo_add, todo_update

    sid = digest_event_id(now)
    row = db.fetchone("SELECT id, context FROM todos WHERE source_event_id = ?", (sid,))
    try:
        ctx = json.loads(row["context"] or "{}") if row else {}
    except (TypeError, ValueError):
        ctx = {}
    count = int(ctx.get("count") or 0) + 1
    title = f"Take surveys about {count} new people — see the Directory"
    if row:
        return todo_update(row["id"], title=title, context={**ctx, "count": count})
    return todo_add(title, detail=PEOPLE_ROUTE, priority=3, project=PROJECT,
                    source="system", source_event_id=sid,
                    context={"kind": "survey_digest", "count": count})


def on_person_added(person_id: str, origin: str | None = None) -> dict[str, Any] | None:
    """File the survey todo for a newly added person, or nothing. Returns the
    todo (or the digest), None when the person is skipped. Never raises."""
    try:
        from okuro.db import get_db
        from okuro.peer.scope import scope
        from okuro.sense.todos import todo_add

        db = get_db()
        row = db.fetchone("SELECT id, display_name, active FROM persons WHERE id = ?",
                          (person_id,))
        if not row or not row["active"] or scope(person_id, db=db) != "professional":
            return None
        if db.fetchone("SELECT 1 FROM todos WHERE source_event_id = ?",
                       (survey_event_id(person_id),)):
            return None          # deduped across every status (todo_add checks open/doing)
        recent = db.fetchone(
            "SELECT COUNT(*) AS n FROM todos WHERE source_event_id LIKE ? "
            "AND created_at >= datetime('now', '-1 hour')", (f"{SURVEY_EVENT_PREFIX}%",))["n"]
        now = datetime.now(timezone.utc)
        if recent >= BULK_THRESHOLD - 1 or db.fetchone(
                "SELECT 1 FROM todos WHERE source_event_id = ?", (digest_event_id(now),)):
            return _digest(db, now)
        priority = 2 if str(origin or "").startswith("self:") else 3
        return todo_add(person_todo_title(db, f"Take the survey about {row['display_name']}",
                                          person_id),
                        detail=person_page(person_id, "capture=survey"),
                        priority=priority, project=PROJECT, source="system",
                        source_event_id=survey_event_id(person_id),
                        context={"person_id": person_id, "kind": "survey_about"})
    except Exception:  # noqa: BLE001 — a todo must never fail the add
        log.warning("survey todo not filed for %s", person_id, exc_info=True)
        return None


def name_digest_event_id(at: datetime | None = None) -> str:
    """``people:name-digest:<YYYY>-W<ww>`` (ISO week). The upper-case W can
    never be a person slug, so person_erase's match never takes it."""
    from okuro.peer.name_candidates import DIGEST_EVENT_PREFIX

    year, week, _ = (at or datetime.now(timezone.utc)).isocalendar()
    return f"{DIGEST_EVENT_PREFIX}{year}-W{week:02d}"


def name_digest_title(n: int) -> str:
    return f"{n} new {'person' if n == 1 else 'people'} okuro saw — add any?"


def name_digest(now: datetime | None = None) -> dict[str, Any]:
    """The weekly "N new people okuro saw — add any?" todo (owner decisions
    87d531b2, f40bc130 D3). It names nobody: the dialog computes who.

    * forgets every candidate past its 30 days first — this task runs on a
      night without a scan too (critique m7);
    * N = shown names not counted by an earlier digest (no nagging);
    * N = 0 → no todo; an open digest with nothing left to decide closes;
    * an OPEN older digest is updated instead of filing a second one;
    * this week's key is looked up across every status (a digest the owner
      closed this week is not filed again).
    Counts only in the result."""
    from okuro.db import get_db
    from okuro.peer import name_candidates as NC
    from okuro.sense.todos import todo_add, todo_update

    db = get_db()
    now = now or datetime.now(timezone.utc)
    out = {"forgotten": NC.purge_expired(db, now), "new": 0, "shown": 0, "closed": 0,
           "filed": 0, "updated": 0}
    shown = NC.shown(db, now, key=NC.key_or_none())
    out["shown"] = len(shown)
    new = [s for s in shown if not s.digested_at]
    open_row = db.fetchone(
        "SELECT id, context FROM todos WHERE source_event_id LIKE ? AND status IN ('open', 'doing') "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (NC.DIGEST_EVENT_PREFIX + "%",))
    if not new:
        if open_row and not shown:
            todo_update(open_row["id"], status="done", reason="no names left")
            out["closed"] = 1
        return out
    sid = name_digest_event_id(now)
    ctx = {"kind": "name_digest", "count": len(new), "week": sid[len(NC.DIGEST_EVENT_PREFIX):]}
    if open_row:
        todo_update(open_row["id"], title=name_digest_title(len(new)), context=ctx)
        out["updated"] = 1
    elif db.fetchone("SELECT 1 FROM todos WHERE source_event_id = ?", (sid,)):
        return out          # this week's digest exists (closed): the names wait for next week
    else:
        todo_add(name_digest_title(len(new)), detail=NC.DIALOG_PATH, priority=2,
                 project=PROJECT, source="system", source_event_id=sid, context=ctx)
        out["filed"] = 1
    marks = ", ".join("?" for _ in new)
    db.execute(f"UPDATE person_name_candidates SET digested_at = ? WHERE id IN ({marks})",
               (NC.stamp(now), *[s.id for s in new]))
    out["new"] = len(new)
    return out


def close_survey_todo(person_id: str, *, reason: str) -> bool:
    """Close the person's open survey todo (survey finished, merged away).
    True when one was closed. Never raises."""
    try:
        from okuro.db import get_db
        from okuro.sense.todos import todo_update

        row = get_db().fetchone(
            "SELECT id FROM todos WHERE source_event_id = ? AND status IN ('open', 'doing')",
            (survey_event_id(person_id),))
        if not row:
            return False
        todo_update(row["id"], status="done", reason=reason)
        return True
    except Exception:  # noqa: BLE001
        log.warning("survey todo not closed for %s", person_id, exc_info=True)
        return False


__all__ = ["BULK_THRESHOLD", "DIGEST_EVENT_PREFIX", "SURVEY_EVENT_PREFIX",
           "close_survey_todo", "digest_event_id", "name_digest", "name_digest_event_id",
           "name_digest_title", "on_person_added", "person_todo_title", "survey_event_id"]
