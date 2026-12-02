# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The two project-metadata upkeep checks session_closeout runs itself — a missing or stale charter, rows this session wrote with no project — silent when both pass.
# index: thresholds | charter_problem | untagged_problem | problems
# AGENT_HEADER_END -->
"""Project-metadata upkeep at close-out (owner decision 2026-11-28, batch 2 #16 option B; todo 8f990197).

Two kinds of drift had no upkeep path: a working project ran for months (until 2026-08-09) with no charter, and rows written without a
project piled up under no slug at all. Option B: ``session_closeout`` runs both checks itself and says something
ONLY when one finds a problem, so a session with nothing wrong pays nothing.

WHAT THE ENVELOPE TOOLS ALREADY COVER (checked 2026-11-28, before building this). Creation-time inheritance
(``progress.resolve_write_project``) tags artifact_write, todo_add and capture_thought rows from the task or the
session when the caller names no project. ``project_envelope`` re-files rows it is GIVEN (ids or a text match) and
``project_inventory`` lists rows a slug already owns. None of them looks at the rows ONE session wrote: write_memory
does not inherit, and a session that bound its project after writing has untagged rows nothing reports. This module
is that check; the fix it names is project_envelope's own dry-run flow.

THE MEASURABLE RULES ("the substance changed" had to be one, the option said so):

* charter missing — the session's project has no charter yet carries at least :data:`MIN_PROGRESS_FOR_CHARTER`
  progress entries (it is a working project, not a feed or a husk);
* charter stale — its last change is at least :data:`STALE_CHARTER_DAYS` old AND at least
  :data:`STALE_CHARTER_ENTRIES` progress entries were logged after it. The last change is the newest approved
  ``charter_proposals.decided_at``; a charter approved before that ledger existed (migration 289) falls back to
  ``projects.updated_at``, which every project update stamps — never older than the charter, so the fallback can
  only under-report staleness, never invent it;
* a charter proposal already waiting for the owner silences both: the problem is in his queue.
* untagged rows — agent_memory and artifacts rows carrying this session's id and no project (the two brain tables
  with a session column; todos and thoughts carry none, so they cannot be attributed to a session).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

MIN_PROGRESS_FOR_CHARTER = 3
STALE_CHARTER_DAYS = 30
STALE_CHARTER_ENTRIES = 10
#: (table, id column, what a person calls it) — the brain tables that record the writing session.
UNTAGGED_TABLES: tuple[tuple[str, str, str], ...] = (("agent_memory", "id", "memory"), ("artifacts", "id", "artifact"))
_MAX_IDS = 20


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _ts(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def charter_problem(project: str | None, db=None, now: datetime | None = None) -> dict | None:
    """The charter finding for ``project``, or None when its charter is fine (or the check does not apply)."""
    if not project:
        return None
    db = _db(db)
    row = db.fetchone("SELECT charter, updated_at FROM projects WHERE id = ? AND active = 1", (project,))
    if not row:
        return None
    try:
        waiting = db.fetchone("SELECT 1 AS w FROM charter_proposals WHERE project = ? AND state = 'requested'",
                              (project,))
        approved = db.fetchone("SELECT MAX(decided_at) AS at FROM charter_proposals "
                               "WHERE project = ? AND state = 'approved'", (project,))
    except Exception:  # a store from before migration 289: no ledger, no proposal to wait for
        waiting, approved = None, None
    if waiting:
        return None
    from okuro.sense.progress import merged_history

    entries = merged_history(project, limit=10_000, db=db)
    if not (row.get("charter") or "").strip():
        if len(entries) < MIN_PROGRESS_FOR_CHARTER:
            return None
        return {"check": "charter_missing", "project": project,
                "found": f"project {project} has no charter and {len(entries)} progress entries",
                "fix": f"get_project(slug='{project}') for what it is, then set_project_charter(slug='{project}', "
                       "charter=..., why=...) — that files a proposal the owner approves"}
    changed = _ts((approved or {}).get("at")) or _ts(row.get("updated_at"))
    if changed is None:
        return None
    now = now or datetime.now(timezone.utc)
    if now - changed < timedelta(days=STALE_CHARTER_DAYS):
        return None
    since = [e for e in entries if (_ts(e.get("updated_at")) or changed) > changed]
    if len(since) < STALE_CHARTER_ENTRIES:
        return None
    return {"check": "charter_stale", "project": project,
            "found": f"the charter of {project} last changed {changed.date().isoformat()}; "
                     f"{len(since)} progress entries were logged since",
            "fix": f"get_project_charter(slug='{project}'), compare it with the work since, and propose the update "
                   f"with set_project_charter(slug='{project}', charter=..., why=...) if it no longer says what the "
                   "project is"}


def untagged_problem(session_id: str | None, project: str | None, db=None) -> dict | None:
    """The rows ``session_id`` wrote with no project, or None when there are none."""
    if not session_id:
        return None
    db = _db(db)
    found: list[str] = []
    counts: dict[str, int] = {}
    for table, id_col, noun in UNTAGGED_TABLES:
        try:
            rows = db.fetchall(f"SELECT {id_col} AS id FROM {table} WHERE session_id = ? "
                               "AND (project IS NULL OR project = '') ORDER BY rowid", (session_id,))
        except Exception:  # a table without the column on an old store: nothing to attribute
            continue
        if rows:
            counts[noun] = len(rows)
            found += [f"{table}:{r['id']}" for r in rows]
    if not found:
        return None
    what = ", ".join(f"{n} {k}{'s' if n != 1 else ''}" for k, n in counts.items())
    slug = project or "<slug>"
    shown = found[:_MAX_IDS]
    return {"check": "untagged_rows", "project": project,
            "found": f"this session wrote {what} with no project", "ids": shown,
            **({"more": len(found) - len(shown)} if len(found) > len(shown) else {}),
            "fix": f"project_envelope(slug='{slug}', ids=[...]) — a dry run first; re-call with its plan_ref and "
                   "dry_run=false to file them" + ("" if project else " (this session bound no project: name it)")}


def problems(state: dict, db=None) -> list[dict]:
    """Both checks for one session's state; [] when nothing is wrong. Never raises: upkeep must not cost a close."""
    out = []
    for check in (lambda: charter_problem(state.get("project"), db),
                  lambda: untagged_problem(state.get("session_id"), state.get("project"), db)):
        try:
            found = check()
        except Exception:
            found = None
        if found:
            out.append(found)
    return out


__all__ = ["MIN_PROGRESS_FOR_CHARTER", "STALE_CHARTER_DAYS", "STALE_CHARTER_ENTRIES", "UNTAGGED_TABLES",
           "charter_problem", "problems", "untagged_problem"]
