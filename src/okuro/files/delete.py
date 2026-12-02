# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Explicit, owner-confirmed deletion of ingested files — the one
#   exception to "originals are never deleted" (memory 84bc0fae), ordered by
#   the owner. Removes a file row and everything derived from or linked to it;
#   the blob only when nothing else names those bytes. Refuses what would
#   strand other rows (container members, newer versions) unless named.
# index: def delete_file | def plan_delete | _collect | _blob_users | DELETED_BY_OWNER
# AGENT_HEADER_END -->
"""Delete a file — on purpose, with everything that hangs off it.

The files pipeline never deletes on its own: a failed re-read keeps the old
units, a new version keeps the old one, a corpus item gone from its source
marks its link ``removed``. :func:`delete_file` is the explicit exception —
the owner names a file and it goes. What goes with it (one transaction):

    file_units + vec_file_units   the text and its vectors
    file_claims                   what its extraction claimed
    role_shelves                  shelf references to it
    file_sources                  its provenance row
    corpus_attachments            link → status removed, file_id NULL, error
                                  DELETED_BY_OWNER (a sync does not re-ingest
                                  the same version token); a deleted CURRENT
                                  version hands the link back to the version
                                  it replaced instead
    library_candidates            file_id NULL, status dismissed
    kg_triples citing its artifact  re-pointed at a surviving file that also
                                  claims them, else invalidated + unsourced
                                  (kg_triples.source_artifact_id is a foreign
                                  key: the artifact cannot go while they cite it)
    evidence artifact             deleted (+ its vector row)
    files row(s)

Then, after the commit, the blob — only when no surviving file row has the
same sha256, no trace event (agent_events.content_json) refers to it and no
unfinished job names it. Its caption cache rows (image_captions) go with it.
A crash between commit and unlink leaves an orphan blob: disk, never a
dangling reference.

Refusals (ValueError): a container with members unless ``cascade``; a version
that a newer version replaces unless ``lineage`` (every version goes). A
deleted current version makes the version it replaced current again, and its
evidence artifact gets the deleted one's confidence back.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from okuro.db import get_db
from okuro.files.extract import CONTAINER_KINDS
from okuro.files.store import VEC_TABLE

log = logging.getLogger(__name__)

#: Error text on a corpus link whose file the owner deleted. The corpus sync
#: reads it: same version token → the attachment is not ingested again.
DELETED_BY_OWNER = "file deleted by owner"
#: Job states that may still read a blob named in their args.
_LIVE_JOB_STATES = ("queued", "running", "waiting_gpu", "requeued")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _rows(db, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    return [dict(r) for r in db.fetchall(
        f"SELECT * FROM files WHERE id IN ({_marks(len(ids))})", tuple(ids))]


def _collect(db, file_id: str, *, cascade: bool, lineage: bool) -> list[dict]:
    """The rows this delete removes, or ValueError/KeyError saying why not."""
    root = db.fetchone("SELECT * FROM files WHERE id = ?", (file_id,))
    if not root:
        raise KeyError(f"unknown file {file_id}")
    root = dict(root)
    ids: set[str] = {file_id}
    if lineage:
        lin = root.get("lineage_id") or root["id"]
        ids |= {r["id"] for r in db.fetchall(
            "SELECT id FROM files WHERE COALESCE(lineage_id, id) = ?", (lin,))}
    # Members of containers (any version of them), recursively for nested zips.
    frontier = list(ids)
    while frontier:
        kids = [r["id"] for r in db.fetchall(
            f"SELECT id FROM files WHERE parent_id IN ({_marks(len(frontier))})", tuple(frontier))
            if r["id"] not in ids]
        if kids and not cascade:
            parent = db.fetchone(
                f"SELECT title FROM files WHERE id IN ({_marks(len(frontier))}) "
                f"AND kind IN ('archive', 'folder') LIMIT 1", tuple(frontier))
            name = parent["title"] if parent else root["title"]
            raise ValueError(f"'{name}' holds {len(kids)} file(s) — pass cascade=true to delete "
                             f"them with it")
        ids |= set(kids)
        frontier = kids
    blockers = db.fetchall(
        f"SELECT id, title, supersedes_id FROM files WHERE supersedes_id IN ({_marks(len(ids))}) "
        f"AND id NOT IN ({_marks(len(ids))})", (*ids, *ids))
    if blockers:
        b = blockers[0]
        raise ValueError(f"'{b['title']}' ({b['id']}) is a newer version of a file this would "
                         f"delete — pass lineage=true to delete every version")
    return _rows(db, sorted(ids))


def _blob_users(db, sha: str) -> Optional[str]:
    """Why the blob ``sha`` must stay, or None when nothing else names it.
    Called after the delete committed: any files row left is a survivor
    (the same bytes in another project, or a row outside this delete)."""
    other = db.fetchone("SELECT id FROM files WHERE sha256 = ? LIMIT 1", (sha,))
    if other:
        return f"another file row has these bytes ({other['id']})"
    try:
        if db.fetchone("SELECT 1 AS x FROM agent_events WHERE content_json LIKE ? LIMIT 1",
                       (f"%{sha}%",)):
            return "a session trace refers to these bytes"
    except Exception as exc:  # noqa: BLE001 — no trace store: nothing refers
        log.debug("trace lookup for blob %s skipped: %s", sha, exc)
    try:
        if db.fetchone(
                f"SELECT 1 AS x FROM jobs WHERE state IN ({_marks(len(_LIVE_JOB_STATES))}) "
                f"AND args LIKE ? LIMIT 1", (*_LIVE_JOB_STATES, f"%{sha}%")):
            return "an unfinished job names these bytes"
    except Exception as exc:  # noqa: BLE001 — no jobs table
        log.debug("job lookup for blob %s skipped: %s", sha, exc)
    return None


def plan_delete(file_id: str, *, cascade: bool = False, lineage: bool = False) -> dict[str, Any]:
    """What :func:`delete_file` would remove — nothing is changed. Same
    refusals as the delete itself."""
    db = get_db()
    rows = _collect(db, file_id, cascade=cascade, lineage=lineage)
    ids = [r["id"] for r in rows]
    q = _marks(len(ids))
    units = db.fetchone(f"SELECT COUNT(*) AS n FROM file_units WHERE file_id IN ({q})",
                        tuple(ids))["n"]
    arts = sorted({r["artifact_id"] for r in rows if r.get("artifact_id")})
    triples = 0
    if arts:
        triples = db.fetchone(
            f"SELECT COUNT(*) AS n FROM kg_triples WHERE source_artifact_id IN ({_marks(len(arts))})",
            tuple(arts))["n"]
    return {"dry_run": True, "files": [_brief(r) for r in rows], "units": int(units),
            "artifacts": arts, "kg_triples_citing": int(triples),
            "blobs": sorted({r["sha256"] for r in rows if r["kind"] != "folder"})}


def _brief(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "title", "filename", "kind", "project", "parent_id",
                                  "supersedes_id", "sha256")}


def delete_file(file_id: str, *, cascade: bool = False, lineage: bool = False,
                dry_run: bool = False) -> dict[str, Any]:
    """Delete ``file_id`` and everything derived from or linked to it (see
    the module docstring). ``cascade`` also deletes a container's members;
    ``lineage`` deletes every version of the file. ``dry_run`` returns
    :func:`plan_delete`. Returns counts of what was removed plus ``files``,
    ``now_current`` (versions that became current again), ``blobs_removed``
    and ``blobs_kept`` (with the reason each stayed)."""
    if dry_run:
        return plan_delete(file_id, cascade=cascade, lineage=lineage)
    db = get_db()
    now = _now()
    rows = _collect(db, file_id, cascade=cascade, lineage=lineage)
    ids = [r["id"] for r in rows]
    idset = set(ids)
    q = _marks(len(ids))
    arts = sorted({r["artifact_id"] for r in rows if r.get("artifact_id")})
    # Versions that become current again: the predecessor of a deleted row
    # that survives this delete.
    revived = {r["supersedes_id"]: r for r in rows
               if r.get("supersedes_id") and r["supersedes_id"] not in idset}
    out: dict[str, Any] = {"files": [_brief(r) for r in rows], "now_current": sorted(revived)}

    with db.write():
        c = db.conn
        unit_ids = [r["id"] for r in db.fetchall(
            f"SELECT id FROM file_units WHERE file_id IN ({q})", tuple(ids))]
        vectors = 0
        for i in range(0, len(unit_ids), 500):
            chunk = unit_ids[i:i + 500]
            try:
                vectors += c.execute(f"DELETE FROM {VEC_TABLE} WHERE id IN ({_marks(len(chunk))})",
                                     tuple(chunk)).rowcount or 0
            except Exception as exc:  # noqa: BLE001 — vec table absent on a fresh DB
                log.debug("file vectors not deleted: %s", exc)
                break
        out["units"] = c.execute(f"DELETE FROM file_units WHERE file_id IN ({q})", tuple(ids)).rowcount
        out["vectors"] = vectors
        out["file_claims"] = c.execute(f"DELETE FROM file_claims WHERE file_id IN ({q})",
                                       tuple(ids)).rowcount
        for table, key in (("role_shelves", "role_shelves"), ("file_sources", "file_sources")):
            try:
                out[key] = c.execute(f"DELETE FROM {table} WHERE file_id IN ({q})", tuple(ids)).rowcount
            except Exception as exc:  # noqa: BLE001 — table absent before its migration
                log.debug("%s not cleared: %s", table, exc)
                out[key] = 0

        moved = removed = 0
        try:
            for link in db.fetchall(
                    f"SELECT corpus_id, attachment_id, file_id FROM corpus_attachments "
                    f"WHERE file_id IN ({q})", tuple(ids)):
                back = next((p for p, r in revived.items() if r["id"] == link["file_id"]), None)
                if back:
                    c.execute("UPDATE corpus_attachments SET file_id = ?, updated_at = ? "
                              "WHERE corpus_id = ? AND attachment_id = ?",
                              (back, now, link["corpus_id"], link["attachment_id"]))
                    moved += 1
                else:
                    c.execute("UPDATE corpus_attachments SET file_id = NULL, status = 'removed', "
                              "error = ?, updated_at = ? WHERE corpus_id = ? AND attachment_id = ?",
                              (DELETED_BY_OWNER, now, link["corpus_id"], link["attachment_id"]))
                    removed += 1
        except Exception as exc:  # noqa: BLE001 — table absent before migration 204
            log.debug("corpus links not updated: %s", exc)
        out["corpus_links_moved"], out["corpus_links_removed"] = moved, removed
        try:
            out["library_candidates"] = c.execute(
                f"UPDATE library_candidates SET file_id = NULL, status = 'dismissed', error = ?, "
                f"updated_at = ? WHERE file_id IN ({q})", (DELETED_BY_OWNER, now, *ids)).rowcount
        except Exception as exc:  # noqa: BLE001 — table absent before migration 202
            log.debug("library candidates not updated: %s", exc)
            out["library_candidates"] = 0

        repointed = invalidated = 0
        if arts:
            aq = _marks(len(arts))
            for t in db.fetchall(
                    f"SELECT id, subject, predicate, object, invalidated_at FROM kg_triples "
                    f"WHERE source_artifact_id IN ({aq})", tuple(arts)):
                keeper = db.fetchone(
                    f"SELECT f.artifact_id FROM file_claims fc JOIN files f ON f.id = fc.file_id "
                    f"WHERE fc.subject = ? AND fc.predicate = ? AND fc.object = ? "
                    f"AND f.artifact_id IS NOT NULL AND f.id NOT IN ({q}) "
                    f"ORDER BY f.created_at DESC LIMIT 1",
                    (t["subject"], t["predicate"], t["object"], *ids))
                if keeper:
                    c.execute("UPDATE kg_triples SET source_artifact_id = ? WHERE id = ?",
                              (keeper["artifact_id"], t["id"]))
                    repointed += 1
                else:
                    c.execute("UPDATE kg_triples SET source_artifact_id = NULL, "
                              "invalidated_at = COALESCE(invalidated_at, ?) WHERE id = ?",
                              (now, t["id"]))
                    invalidated += 1 if t["invalidated_at"] is None else 0
        out["kg_repointed"], out["kg_invalidated"] = repointed, invalidated

        # A revived version's artifact was dropped to 0.1 when it was
        # superseded; it is the current text again.
        for prev_id, gone in revived.items():
            prev = db.fetchone("SELECT artifact_id FROM files WHERE id = ?", (prev_id,))
            if prev and prev["artifact_id"] and gone.get("artifact_id"):
                conf = db.fetchone("SELECT confidence FROM artifacts WHERE id = ?",
                                   (gone["artifact_id"],))
                if conf:
                    c.execute("UPDATE artifacts SET confidence = ? WHERE id = ?",
                              (conf["confidence"], prev["artifact_id"]))

        # Evidence artifacts no surviving row points at (same steps as
        # sense.artifacts.artifact_delete, inside this transaction).
        doomed = [a for a in arts if not db.fetchone(
            f"SELECT 1 AS x FROM files WHERE artifact_id = ? AND id NOT IN ({q})", (a, *ids))]
        if doomed:
            dq = _marks(len(doomed))
            c.execute(f"UPDATE artifacts SET parent_id = NULL WHERE parent_id IN ({dq})", tuple(doomed))
            c.execute(f"UPDATE artifacts SET supersedes = NULL WHERE supersedes IN ({dq})", tuple(doomed))
            c.execute(f"DELETE FROM artifacts WHERE id IN ({dq})", tuple(doomed))
            try:
                c.execute(f"DELETE FROM vec_artifacts WHERE id IN ({dq})", tuple(doomed))
            except Exception as exc:  # noqa: BLE001 — vec table absent
                log.debug("artifact vectors not deleted: %s", exc)
        out["artifacts_deleted"] = doomed

        c.execute(f"UPDATE files SET supersedes_id = NULL WHERE id IN ({q})", tuple(ids))
        c.execute(f"DELETE FROM files WHERE id IN ({q})", tuple(ids))

    # The originals — after the commit, and only bytes nothing else names.
    from okuro.db.blobs import BlobError, blob_path_for

    removed_blobs: list[str] = []
    kept: list[dict] = []
    for sha in sorted({r["sha256"] for r in rows if r["kind"] != "folder"}):
        why = _blob_users(db, sha)
        if why:
            kept.append({"sha256": sha, "why": why})
            continue
        try:
            path = blob_path_for(sha)
            path.unlink(missing_ok=True)
            removed_blobs.append(sha)
        except (BlobError, OSError) as exc:
            kept.append({"sha256": sha, "why": f"could not remove: {exc}"})
            continue
        try:
            with db.write():
                db.conn.execute("DELETE FROM image_captions WHERE sha256 = ?", (sha,))
        except Exception as exc:  # noqa: BLE001 — table absent before migration 203
            log.debug("caption cache not cleared for %s: %s", sha, exc)
    out["blobs_removed"], out["blobs_kept"] = removed_blobs, kept
    log.info("files: deleted %d row(s) from %s (cascade=%s lineage=%s)",
             len(ids), file_id, cascade, lineage)
    return out


__all__ = ["delete_file", "plan_delete", "DELETED_BY_OWNER"]
