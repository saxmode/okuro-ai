# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Charter proposals — an agent proposes a project charter; only the
#   owner's tap on the Projects page makes it live (migration 289).
# index: constants | def body_sha | def propose | def pending | def decide
# AGENT_HEADER_END -->
"""A charter changes only through the owner's own act.

The charter is the doctrine bootstrap injects into every session on a project
as human-approved. Until 2026-11-28 any agent call to ``set_project_charter``
wrote it live. Option B (owner, 2026-11-27): owner authority only ever comes
from something the owner did — so the MCP tool now files a proposal here, and
:func:`decide` is called only by the web route behind the Projects page
(orchestrator/api/charter_proposals_api.py). No MCP tool or CLI verb approves.

Copied from the role-release ledger (okuro.roles.release), which already
solved "agents propose, the owner decides, on exact text".
"""

from __future__ import annotations

import difflib
import hashlib

STATES = ("requested", "approved", "declined", "superseded")


class ProposalRefused(ValueError):
    """The decision names a text nobody proposed, or one already decided."""


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def body_sha(body: str) -> str:
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def _current(db, project: str) -> str | None:
    row = db.fetchone("SELECT charter FROM projects WHERE id = ?", (project,))
    if row is None:
        raise ProposalRefused(f"No such project: {project}")
    return row["charter"]


def propose(project: str, body: str, *, by: str = "", line: str = "",
            session_id: str | None = None, db=None) -> dict:
    """File a charter text for the owner's approval. The live charter is untouched.

    Idempotent per text. A new text supersedes the project's older unanswered
    proposal (one row per project in his queue). A text he declined stays
    declined: proposing it again is not a new question.
    """
    db = _db(db)
    body = (body or "").strip()
    if not body:
        return {"state": "refused", "message": "REJECTED: an empty charter cannot be proposed."}
    try:
        current = _current(db, project)
    except ProposalRefused as exc:
        return {"state": "refused", "message": str(exc)}
    if (current or "").strip() == body:
        return {"state": "unchanged",
                "message": f"The live charter of {project} is already exactly this text."}
    sha = body_sha(body)
    with db.write():
        row = db.fetchone(
            "SELECT state FROM charter_proposals WHERE project = ? AND body_sha = ?",
            (project, sha))
        if row is not None and row["state"] != "superseded":
            state = row["state"]
        else:
            db.execute(
                "UPDATE charter_proposals SET state = 'superseded' "
                "WHERE project = ? AND state = 'requested' AND body_sha != ?",
                (project, sha))
            if row is not None:
                db.execute(
                    "UPDATE charter_proposals SET state = 'requested', "
                    "requested_at = datetime('now'), requested_by = ?, request_line = ?, "
                    "session_id = ? WHERE project = ? AND body_sha = ?",
                    (by, line, session_id, project, sha))
            else:
                db.execute(
                    "INSERT INTO charter_proposals (project, body_sha, body, state, "
                    "requested_by, session_id, request_line) "
                    "VALUES (?, ?, ?, 'requested', ?, ?, ?)",
                    (project, sha, body, by, session_id, line))
            state = "requested"
    if state == "requested":
        message = (f"Proposed. The charter of {project} changes only when the owner "
                   f"approves this text in okuro (WORK · Projects, his inbox shows it). "
                   f"The live charter is unchanged until then.")
    else:
        message = f"This exact text was already {state} for {project}; nothing new was filed."
    return {"state": state, "project": project, "body_sha": sha, "message": message}


def pending(db=None) -> list[dict]:
    """Every charter text waiting on the owner, with the live charter beside it
    and a line diff, so an approval covers text he actually read."""
    db = _db(db)
    try:
        rows = db.fetchall(
            "SELECT * FROM charter_proposals WHERE state = 'requested' "
            "ORDER BY requested_at, project")
    except Exception as exc:  # noqa: BLE001 — ledger not created yet
        if "no such table" in str(exc):
            return []
        raise
    out = []
    for r in rows:
        try:
            current = _current(db, r["project"]) or ""
        except ProposalRefused:
            current = ""
        diff = list(difflib.unified_diff(current.splitlines(), r["body"].splitlines(),
                                         lineterm="", n=1))[2:]
        out.append({
            "project": r["project"],
            "body_sha": r["body_sha"],
            "body": r["body"],
            "current": current,
            "diff": diff,
            "new_charter": not current.strip(),
            "requested_at": r["requested_at"],
            "requested_by": r["requested_by"],
            "request_line": r["request_line"],
        })
    return out


def decide(project: str, sha: str, *, approve: bool, actor: str, note: str = "",
           db=None) -> dict:
    """The owner's answer on one proposed text. Approve makes it the live charter.

    Only the web route behind the Projects page calls this. The sha is the one
    the page showed him, so an approval can never cover text he did not read.
    A declined text may still be approved later (he changed his mind).
    """
    db = _db(db)
    row = db.fetchone(
        "SELECT state, body FROM charter_proposals WHERE project = ? AND body_sha = ?",
        (project, sha))
    if row is None:
        raise ProposalRefused(f"no charter proposal for {project} with that text")
    if row["state"] not in ("requested", "declined"):
        raise ProposalRefused(f"{project}: this text is already {row['state']}")
    state = "approved" if approve else "declined"
    if approve:
        from okuro.sense.projects import set_project_charter

        result = set_project_charter(project, row["body"])
        if result.startswith("No such project"):
            raise ProposalRefused(result)
    with db.write():
        db.execute(
            "UPDATE charter_proposals SET state = ?, decided_at = datetime('now'), "
            "decided_by = ?, decision_note = ? WHERE project = ? AND body_sha = ?",
            (state, actor, note, project, sha))
    return {"project": project, "body_sha": sha, "state": state}
