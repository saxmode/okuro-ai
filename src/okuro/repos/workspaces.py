# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Repo workspaces — the editable, ordered display groups on /repos
#   (repo_workspaces table, managed_repos.display_workspace; migration 217).
#   Grouping only: a repo's storage workspace (its id, clone dir and cortex
#   slug) never changes here.
# index:
#   def validate_name
#   def ensure_workspace
#   def require_workspace
#   def list_workspaces
#   def create_workspace
#   def rename_workspace
#   def delete_workspace
#   def reorder_workspaces
# AGENT_HEADER_END -->
"""Workspaces as display groups.

managed_repos.workspace is identity — id = <workspace>__<name>, the clone dir,
the cortex/KG project slug. Moving a repo there would mean a re-clone and a
re-embed. What the owner organises by drag is the DISPLAY group, so that lives
apart: repo_workspaces holds the names and their order, display_workspace on
each repo says which group it shows in. Every function here is metadata only.
"""

from __future__ import annotations

MAX_NAME = 80


def _db():
    from okuro.db import get_db

    return get_db()


def validate_name(name: str | None) -> str:
    """A trimmed workspace name; ValueError when empty, too long or has '/'."""
    v = (name or "").strip()
    if not v:
        raise ValueError("workspace name is empty")
    if len(v) > MAX_NAME:
        raise ValueError(f"workspace name longer than {MAX_NAME} characters")
    if "/" in v:
        raise ValueError("workspace name cannot contain '/'")
    return v


def ensure_workspace(db, name: str) -> None:
    """Create ``name`` at the end of the order unless it exists already."""
    db.execute(
        "INSERT OR IGNORE INTO repo_workspaces (name, position) "
        "SELECT ?, COALESCE(MAX(position) + 1, 0) FROM repo_workspaces",
        (name,),
    )


def require_workspace(db, name: str | None) -> str:
    """``name`` validated and known; ValueError for an unknown workspace."""
    v = validate_name(name)
    if not db.fetchone("SELECT 1 FROM repo_workspaces WHERE name = ?", (v,)):
        raise ValueError(f"unknown workspace '{v}' — create it first")
    return v


def list_workspaces() -> list[dict]:
    """Every workspace in display order, with how many repos show in it."""
    rows = _db().fetchall(
        "SELECT w.name, w.position, COUNT(r.id) AS repo_count "
        "FROM repo_workspaces w "
        "LEFT JOIN managed_repos r ON r.display_workspace = w.name "
        "GROUP BY w.name ORDER BY w.position, w.name"
    )
    return [
        {"name": r["name"], "position": r["position"], "repo_count": r["repo_count"]}
        for r in rows
    ]


def create_workspace(name: str) -> dict:
    db = _db()
    v = validate_name(name)
    if db.fetchone("SELECT 1 FROM repo_workspaces WHERE name = ?", (v,)):
        raise ValueError(f"workspace '{v}' already exists")
    ensure_workspace(db, v)
    return next(w for w in list_workspaces() if w["name"] == v)


def rename_workspace(old: str, new: str) -> dict:
    """Rename a workspace and re-point every repo shown in it, in one transaction."""
    db = _db()
    src = require_workspace(db, old)
    dst = validate_name(new)
    if dst == src:
        return next(w for w in list_workspaces() if w["name"] == src)
    if db.fetchone("SELECT 1 FROM repo_workspaces WHERE name = ?", (dst,)):
        raise ValueError(f"workspace '{dst}' already exists")
    with db.write():
        db.execute("UPDATE repo_workspaces SET name = ? WHERE name = ?", (dst, src))
        db.execute(
            "UPDATE managed_repos SET display_workspace = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE display_workspace = ?",
            (dst, src),
        )
    return next(w for w in list_workspaces() if w["name"] == dst)


def delete_workspace(name: str) -> dict:
    """Delete an EMPTY workspace. A workspace still holding repos is refused —
    deleting it would have to decide where those repos go, and that is the
    owner's call, made by dragging them out first."""
    db = _db()
    v = require_workspace(db, name)
    row = db.fetchone(
        "SELECT COUNT(*) AS n FROM managed_repos WHERE display_workspace = ?", (v,)
    )
    if row["n"]:
        raise ValueError(f"workspace '{v}' still holds {row['n']} repos — move them out first")
    db.execute("DELETE FROM repo_workspaces WHERE name = ?", (v,))
    return {"name": v, "deleted": True}


def reorder_workspaces(names: list[str]) -> list[dict]:
    """Set the display order. ``names`` must list every workspace exactly once."""
    db = _db()
    current = {r["name"] for r in db.fetchall("SELECT name FROM repo_workspaces")}
    if len(names) != len(set(names)) or set(names) != current:
        raise ValueError("order must list every workspace exactly once")
    with db.write():
        for i, n in enumerate(names):
            db.execute("UPDATE repo_workspaces SET position = ? WHERE name = ?", (i, n))
    return list_workspaces()
