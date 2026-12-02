# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Backfill for todo a82de6e2 — list (dry run, the default) or apply the title each stored file would get at ingest today.
# index: imports | READABLE_KINDS | def plan_retitles | def apply_retitles | def main
# AGENT_HEADER_END -->
"""Retitle stored files the way ingest names them now — owner-run backfill.

Ingest used to name corpus attachments ``'<item title> — <filename>'`` and
every other file by its filename stem; it now takes the title the file
carries (metadata, first heading — :func:`okuro.files.extract.document_title`)
with the filename as the fallback. This lists, for every CURRENT file whose
title is still the one the old ingest wrote, the title it would get today.

Only machine-written titles are candidates, proven by equality, so a title the
owner typed or renamed is never touched:

* a corpus attachment whose title is exactly ``'<item_title> — <filename>'``
  from its corpus_attachments row;
* any file whose title is exactly what ``_title_for(None, filename)`` makes.

Reading a title means re-reading the original, so only kinds read locally and
cheaply are read (document, slides, text). Audio, video and images are never
re-read here — no transcription, no vision call — and fall back to the
filename, which only changes the composed corpus titles.

Dry run by default — it writes nothing::

    python -m okuro.files.retitle [--project SLUG] [--limit N] [--json]
    python -m okuro.files.retitle --apply      # the owner's step; rename_file per row
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any, Optional

log = logging.getLogger(__name__)

#: Kinds whose title is read from the original. Everything else keeps the
#: filename fallback: re-reading audio, video or an image costs a model call.
READABLE_KINDS = frozenset({"document", "slides", "text"})


def _corpus_titles(db) -> dict[str, str]:
    """file id -> the title the old attachment ingest composed for it."""
    try:
        rows = db.fetchall(
            "SELECT file_id, item_title, filename FROM corpus_attachments "
            "WHERE file_id IS NOT NULL")
    except Exception as exc:  # noqa: BLE001 — table absent before migration 204
        log.debug("corpus_attachments unavailable: %s", exc)
        return {}
    return {r["file_id"]: f"{r['item_title']} — {r['filename']}"
            for r in rows if r["item_title"]}


def _read_title(row: dict) -> Optional[str]:
    from okuro.db.blobs import blob_path_for
    from okuro.files.extract import ExtractError, document_title, extract

    if row["kind"] not in READABLE_KINDS or not row.get("sha256"):
        return None
    try:
        ex = extract(blob_path_for(row["sha256"]), filename=row["filename"], mime=row.get("mime"))
    except (ExtractError, OSError, MemoryError) as exc:
        log.info("retitle: %s not re-read (%s)", row["id"], exc)
        return None
    except Exception as exc:  # noqa: BLE001 — one unreadable original never stops the list
        log.info("retitle: %s not re-read (%s: %s)", row["id"], type(exc).__name__, exc)
        return None
    return document_title(ex, filename=row["filename"])


def plan_retitles(*, project: Optional[str] = None, limit: Optional[int] = None,
                  db=None) -> list[dict[str, Any]]:
    """Every current, machine-titled file whose ingest title today differs.

    Returns ``[{id, project, filename, kind, old, new, why}]``; writes nothing.
    """
    from okuro.db import get_db
    from okuro.files.extract import CONTAINER_KINDS
    from okuro.files.store import _CURRENT, _title_for

    db = db or get_db()
    sql = (f"SELECT f.id, f.project, f.filename, f.mime, f.kind, f.title, f.sha256 "
           f"FROM files f WHERE {_CURRENT} AND f.kind NOT IN ({', '.join('?' * len(CONTAINER_KINDS))})")
    params: list[Any] = list(CONTAINER_KINDS)
    if project:
        sql += " AND f.project = ?"
        params.append(project)
    sql += " ORDER BY f.created_at, f.id"
    composed = _corpus_titles(db)
    plan: list[dict[str, Any]] = []
    for r in db.fetchall(sql, tuple(params)):
        row = dict(r)
        stem = _title_for(None, row["filename"])
        if composed.get(row["id"]) == row["title"]:
            why = "corpus title composed from its page or folder"
        elif row["title"] == stem:
            why = "filename title"
        else:
            continue          # a title someone chose — never a candidate
        new = _title_for(_read_title(row), row["filename"])
        if new != row["title"]:
            plan.append({"id": row["id"], "project": row["project"], "filename": row["filename"],
                         "kind": row["kind"], "old": row["title"], "new": new, "why": why})
            if limit and len(plan) >= limit:
                break
    return plan


def apply_retitles(plan: list[dict[str, Any]]) -> dict[str, Any]:
    """Rename each planned file (file row + evidence artifact, via rename_file).

    A row whose title changed since the plan was made is skipped, not renamed.
    """
    from okuro.db import get_db
    from okuro.files.store import rename_file

    db = get_db()
    renamed, skipped = 0, []
    for p in plan:
        cur = db.fetchone("SELECT title FROM files WHERE id = ?", (p["id"],))
        if not cur or cur["title"] != p["old"]:
            skipped.append(p["id"])
            continue
        rename_file(p["id"], p["new"])
        renamed += 1
    return {"renamed": renamed, "skipped": skipped}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m okuro.files.retitle",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", help="only this project's files")
    ap.add_argument("--limit", type=int, help="stop after this many changes")
    ap.add_argument("--json", action="store_true", help="print the plan as JSON")
    ap.add_argument("--apply", action="store_true",
                    help="rename the listed files (default: dry run, writes nothing)")
    args = ap.parse_args(argv)
    plan = plan_retitles(project=args.project, limit=args.limit)
    if args.json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        for p in plan:
            print(f"{p['id']}  {p['old']!r} -> {p['new']!r}  ({p['why']})")
        print(f"{len(plan)} file(s) would be retitled" + ("" if args.apply else " — dry run, nothing written"))
    if args.apply:
        print(json.dumps(apply_retitles(plan)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
