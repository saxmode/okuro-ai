# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The sources tables (migration 187) — register / update / list
#          sources, record first-sight items, record runs. No fetching here.
# index: class SourceStore | def get_store
# AGENT_HEADER_END -->
"""Durable state for okuro sources. One schema source: migration 187."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

from okuro.clock import utc_iso

_MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "187_sources.sql"

#: fields a caller may change on an existing source
EDITABLE = ("label", "project", "cadence_min", "expected_min", "enabled", "secret_key")
#: no project unless the source names one — each install picks its own slug
DEFAULT_PROJECT = None


def _schema_statements() -> list[str]:
    text = "\n".join(line for line in _MIGRATION.read_text().splitlines()
                     if not line.lstrip().startswith("--"))
    return [s.strip() for s in text.split(";") if s.strip()]


class SourceStore:
    def __init__(self, db: Any = None):
        self._db = db
        self._ready = False

    def db(self):
        if self._db is None:
            from okuro.db import get_db

            self._db = get_db()
        if not self._ready:
            for stmt in _schema_statements():
                self._db.execute(stmt)
            self._ready = True
        return self._db

    # ---- sources -----------------------------------------------------------
    def add(self, *, kind: str, platform: str, url: str, handle: Optional[str] = None,
            label: Optional[str] = None, project: Optional[str] = None,
            cadence_min: Optional[int] = None, expected_min: int = 0,
            secret_key: Optional[str] = None) -> dict:
        existing = self.db().fetchone("SELECT * FROM sources WHERE platform=? AND url=?", (platform, url))
        if existing:
            if not existing["enabled"]:
                self.update(existing["id"], enabled=1)
                existing = self.get(existing["id"])
            return {**existing, "already_registered": True}
        now = utc_iso()
        sid = uuid.uuid4().hex[:12]
        # A link is scanned once; a creator/collection on a cadence.
        cadence = cadence_min if cadence_min is not None else (0 if kind == "link" else 360)
        self.db().execute(
            "INSERT INTO sources (id, kind, platform, url, handle, label, project, cadence_min,"
            " expected_min, secret_key, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, kind, platform, url, handle, label or (f"@{handle}" if handle else url),
             project or DEFAULT_PROJECT, int(cadence), int(expected_min), secret_key, now, now))
        return self.get(sid)

    def get(self, source_id: str) -> Optional[dict]:
        return self.db().fetchone("SELECT * FROM sources WHERE id=?", (source_id,))

    def find(self, ref: str) -> Optional[dict]:
        """By id, url, or handle (with or without @)."""
        h = ref.lstrip("@")
        return self.db().fetchone(
            "SELECT * FROM sources WHERE id=? OR url=? OR handle=? ORDER BY enabled DESC LIMIT 1",
            (ref, ref, h))

    def list(self, *, enabled: Optional[bool] = None, platform: Optional[str] = None) -> list[dict]:
        where, args = [], []
        if enabled is not None:
            where.append("enabled=?")
            args.append(1 if enabled else 0)
        if platform:
            where.append("platform=?")
            args.append(platform)
        sql = "SELECT * FROM sources" + (" WHERE " + " AND ".join(where) if where else "")
        return self.db().fetchall(sql + " ORDER BY platform, label", tuple(args))

    def update(self, source_id: str, **fields) -> Optional[dict]:
        fields = {k: v for k, v in fields.items() if k in EDITABLE or k in (
            "health", "stale_runs", "last_error", "last_polled_at", "last_ok_at")}
        if fields:
            fields["updated_at"] = utc_iso()
            sets = ", ".join(f"{k}=?" for k in fields)
            self.db().execute(f"UPDATE sources SET {sets} WHERE id=?", (*fields.values(), source_id))
        return self.get(source_id)

    def due(self, now_iso: str) -> list[dict]:
        """Enabled sources whose cadence has elapsed. A link (cadence 0) is due
        exactly once — until it has been polled successfully."""
        rows = self.db().fetchall("SELECT * FROM sources WHERE enabled=1", ())
        from okuro.clock import parse_to_utc

        now = parse_to_utc(now_iso)
        out = []
        for r in rows:
            if not r["last_polled_at"]:
                out.append(r)
                continue
            if r["cadence_min"] <= 0:
                if r["last_ok_at"] is None:
                    out.append(r)       # a link that never fetched — keep trying
                continue
            age_min = (now - parse_to_utc(r["last_polled_at"])).total_seconds() / 60
            if age_min >= r["cadence_min"]:
                out.append(r)
        return out

    # ---- items -------------------------------------------------------------
    def add_item(self, source: dict, found, *, stage: str = "new", error: Optional[str] = None) -> bool:
        """Record a first sighting. False when okuro has already seen it —
        from this source or any other (identity is platform + platform_id).
        ``stage='skipped'`` records a backlog item as seen without processing it."""
        now = utc_iso()
        cur = self.db().execute(
            "INSERT OR IGNORE INTO source_items (id, source_id, platform, platform_id, url, title,"
            " author, posted_at, first_seen_at, stage, error, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex[:16], source["id"], source["platform"], found.platform_id, found.url,
             (found.title or "")[:500] or None, found.author, found.posted_at, now, stage, error, now))
        return (cur.rowcount or 0) > 0

    def items(self, *, stage: Optional[Iterable[str]] = None, source_id: Optional[str] = None,
              limit: int = 50) -> list[dict]:
        where, args = [], []
        if stage:
            st = tuple(stage)
            where.append(f"i.stage IN ({','.join('?' * len(st))})")
            args += st
        if source_id:
            where.append("i.source_id=?")
            args.append(source_id)
        sql = ("SELECT i.*, s.label AS source_label, s.project AS project, s.secret_key AS secret_key"
               " FROM source_items i JOIN sources s ON s.id=i.source_id"
               + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY i.first_seen_at ASC LIMIT ?")
        rows = self.db().fetchall(sql, (*args, int(limit)))
        for r in rows:
            if r.get("extraction"):
                try:
                    r["extraction"] = json.loads(r["extraction"])
                except (TypeError, ValueError):
                    pass
        return rows

    def recent_items(self, limit: int = 30) -> list[dict]:
        return self.db().fetchall(
            "SELECT i.id, i.platform, i.url, i.title, i.author, i.stage, i.error, i.routed_to,"
            " i.target_id, i.first_seen_at, i.updated_at, s.label AS source_label"
            " FROM source_items i JOIN sources s ON s.id=i.source_id"
            " ORDER BY i.updated_at DESC LIMIT ?", (int(limit),))

    def set_item(self, item_id: str, **fields) -> None:
        if "extraction" in fields and not isinstance(fields["extraction"], (str, type(None))):
            fields["extraction"] = json.dumps(fields["extraction"], ensure_ascii=False)
        fields["updated_at"] = utc_iso()
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db().execute(f"UPDATE source_items SET {sets} WHERE id=?", (*fields.values(), item_id))

    def stage_counts(self) -> dict:
        rows = self.db().fetchall("SELECT stage, COUNT(*) AS n FROM source_items GROUP BY stage", ())
        return {r["stage"]: r["n"] for r in rows}

    # ---- runs --------------------------------------------------------------
    def record_run(self, source_id: str, *, started_at: str, found: int, new_items: int,
                   outcome: str, error: Optional[str] = None) -> None:
        self.db().execute(
            "INSERT INTO source_runs (id, source_id, started_at, finished_at, found, new_items,"
            " outcome, error) VALUES (?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex[:16], source_id, started_at, utc_iso(), found, new_items, outcome, error))

    def runs(self, source_id: Optional[str] = None, limit: int = 20) -> list[dict]:
        if source_id:
            return self.db().fetchall(
                "SELECT * FROM source_runs WHERE source_id=? ORDER BY started_at DESC LIMIT ?",
                (source_id, int(limit)))
        return self.db().fetchall(
            "SELECT r.*, s.label FROM source_runs r JOIN sources s ON s.id=r.source_id"
            " ORDER BY r.started_at DESC LIMIT ?", (int(limit),))


_store: Optional[SourceStore] = None


def get_store() -> SourceStore:
    global _store
    if _store is None:
        _store = SourceStore()
    return _store


__all__ = ["SourceStore", "get_store", "DEFAULT_PROJECT", "EDITABLE"]
