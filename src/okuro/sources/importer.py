# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bring history from another scanner into okuro sources — sources to
#          follow, and items already processed (with transcripts) so they land
#          in the library and are never processed twice. Input is JSONL; the
#          exporter on the other side owns its own schema.
# index: def import_jsonl | def _import_source | def _import_item | def _orphan_source
# AGENT_HEADER_END -->
"""JSONL import for okuro sources.

One JSON object per line::

    {"type": "source", "source": "<url or @handle>", "platform": "tiktok",
     "kind": "creator|link|collection", "label": ..., "project": ...,
     "cadence_min": ..., "expected_min": ..., "secret_key": ..., "enabled": true}

    {"type": "item", "platform": "tiktok", "platform_id": "...", "url": "...",
     "author": "...", "title": "...", "posted_at": "...", "first_seen_at": "...",
     "transcript": "..." | null, "todo_id": "..." | null, "source": "<handle/url>" | null}

Every imported item is stored as ``done`` — history, not work. Its todo (if
the old tool made one) is linked, its transcript lands in the library, and
the (platform, platform_id) identity guarantees okuro never processes it again.
Idempotent: a second run of the same file changes nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from okuro.clock import utc_iso


def _orphan_source(store, platform: str, project: Optional[str]) -> dict:
    """Items whose origin is not a followed source hang off one disabled
    per-platform placeholder, so the FK holds and nothing polls it."""
    src = store.add(kind="link", platform=platform, url=f"import://{platform}",
                    label=f"imported ({platform})", project=project, cadence_min=0)
    if src.get("enabled"):
        store.update(src["id"], enabled=0)
    return store.get(src["id"])


def _import_source(store, rec: dict) -> dict:
    from okuro.sources import service

    row = service.add(rec["source"], platform=rec.get("platform"), kind=rec.get("kind"),
                      label=rec.get("label"), project=rec.get("project"),
                      cadence_min=rec.get("cadence_min"), expected_min=rec.get("expected_min") or 0,
                      secret_key=rec.get("secret_key"), store=store)
    if rec.get("enabled") is False:
        store.update(row["id"], enabled=0)
    # Imported sources have history: their backlog was seen by the old tool,
    # so the first poll must not re-seed (and re-process) as if new.
    if not row.get("last_ok_at"):
        store.update(row["id"], last_ok_at=utc_iso(), health="ok")
    return row


def _import_item(store, rec: dict, by_handle: dict, project: Optional[str]) -> bool:
    from okuro.sources.ingest import _write_library
    from okuro.sources.platforms import Found

    platform = rec["platform"]
    ref = (rec.get("source") or rec.get("author") or "").lstrip("@").lower()
    src = by_handle.get((platform, ref)) or _orphan_source(store, platform, project)
    found = Found(platform_id=str(rec["platform_id"]), url=rec["url"], title=rec.get("title"),
                  author=rec.get("author"), posted_at=rec.get("posted_at"))
    if not store.add_item(src, found, stage="done"):
        return False
    item = store.db().fetchone("SELECT * FROM source_items WHERE platform=? AND platform_id=?",
                               (platform, found.platform_id))
    fields = {"routed_to": "todos" if rec.get("todo_id") else "none", "target_id": rec.get("todo_id"),
              "error": "imported"}
    if rec.get("first_seen_at"):
        fields["first_seen_at"] = rec["first_seen_at"]
    if rec.get("transcript"):
        path = _write_library({**item, "source_label": src.get("label"),
                               "first_seen_at": rec.get("first_seen_at") or item["first_seen_at"]},
                              rec["transcript"])
        fields["transcript_path"] = str(path)
    sets = ", ".join(f"{k}=?" for k in fields)
    store.db().execute(f"UPDATE source_items SET {sets} WHERE id=?", (*fields.values(), item["id"]))
    return True


def import_jsonl(path: str | Path, *, default_project: Optional[str] = None, store=None) -> dict:
    from okuro.sources.store import get_store

    store = store or get_store()
    out = {"sources": 0, "items": 0, "items_known": 0, "transcripts": 0, "errors": []}
    by_handle: dict = {}
    # split on "\n" only — str.splitlines() also breaks on U+2028, which real
    # captions carry unescaped inside JSON strings (measured on a scanner export)
    lines = Path(path).read_text(encoding="utf-8").split("\n")
    records = [json.loads(line) for line in lines if line.strip()]
    for rec in (r for r in records if r.get("type") == "source"):
        try:
            row = _import_source(store, {**rec, "project": rec.get("project") or default_project})
            out["sources"] += 1
            # Items name their origin by handle (creator) or by url (collection).
            by_handle[(row["platform"], row["url"].lower())] = row
            by_handle[(row["platform"], rec["source"].lstrip("@").lower())] = row
            if row.get("handle"):
                by_handle[(row["platform"], row["handle"].lower())] = row
        except Exception as exc:  # noqa: BLE001 — one bad line never stops an import
            out["errors"].append(f"source {rec.get('source')}: {exc}")
    for rec in (r for r in records if r.get("type") == "item"):
        try:
            if _import_item(store, rec, by_handle, default_project):
                out["items"] += 1
                out["transcripts"] += 1 if rec.get("transcript") else 0
            else:
                out["items_known"] += 1
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"item {rec.get('platform_id')}: {exc}")
    out["errors"] = out["errors"][:20]
    return out


__all__ = ["import_jsonl"]
