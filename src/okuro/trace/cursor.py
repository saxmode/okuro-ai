# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Cursor agent-transcript ingester — reads ~/.cursor/projects/*/agent-transcripts/**/*.jsonl into the raw-trace store, the shared agent_events shape.
# index: imports | PROVIDER | TRANSCRIPT_ROOT | _timestamp | _tool | rows_from_lines | ingest_file | ingest
# AGENT_HEADER_END -->
"""Cursor transcripts in the trace store (todo 8591c114).

okuro.trace ingested claude-code, codex, antigravity and gemini; a Cursor session was in no table, so no ingest-time
detector, no mining and no session search ever saw one. The Cursor agent writes one JSONL file per conversation under
``~/.cursor/projects/<project-slug>/agent-transcripts/<id>/<id>.jsonl`` (measured 2026-11-28: 4 files, the newest
2026-07-24). Each line is ``{"role": "user"|"assistant", "message": {"content": [blocks]}}`` with ``text`` and
``tool_use`` (``name``, ``input``) blocks; a few lines are ``{"type", "status"}`` markers. No per-line timestamp: the
user turn opens with ``<timestamp>Friday, Jul 24, 2026, 1:36 PM (UTC+2)</timestamp>``; no tool results are kept.

The rows follow the shared shape the generic detector adapter reads (``okuro.trace.detectors.generic_events``): an
assistant row with ``tool_name`` is a tool call, one without is a reply carrying a text content block the facet
reader understands. MCP calls (``CallMcpTool``, server ``user-<name>``) are named ``mcp__<name>__<tool>``, the
envelope okuro.trace.toolnames strips for every provider.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from okuro.db.sentinels import armed_executemany

logger = logging.getLogger(__name__)

PROVIDER = "cursor"
TRANSCRIPT_ROOT = Path.home() / ".cursor" / "projects"
_TEXT_CAP = 200_000

_TS_RX = re.compile(r"<timestamp>\s*(?P<when>[^<]+?)\s*\(UTC(?P<off>[+-]\d{1,2})(?::?(?P<min>\d{2}))?\)\s*</timestamp>")
_TS_FORMATS = ("%A, %b %d, %Y, %I:%M %p", "%A, %B %d, %Y, %I:%M %p")


def _timestamp(text: str) -> str | None:
    """The ISO-8601 UTC time of a user turn's ``<timestamp>`` tag, or None."""
    m = _TS_RX.search(text or "")
    if not m:
        return None
    for fmt in _TS_FORMATS:
        try:
            local = datetime.strptime(m.group("when"), fmt)
            break
        except ValueError:
            continue
    else:
        return None
    off = int(m.group("off"))
    delta = timedelta(hours=off, minutes=(int(m.group("min") or 0)) * (1 if off >= 0 else -1))
    return (local - delta).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _tool(block: dict) -> tuple[str, str]:
    """(tool_name, text) of one tool_use block."""
    name = str(block.get("name") or "")
    raw = block.get("input")
    args = raw if isinstance(raw, dict) else {}
    if name == "CallMcpTool" and args.get("toolName"):
        server = str(args.get("server") or "mcp")
        server = server[len("user-"):] if server.startswith("user-") else server
        name = f"mcp__{server}__{args['toolName']}"
        raw = args.get("arguments", {})
    try:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(raw)
    return name, text[:_TEXT_CAP]


def rows_from_lines(session_id: str, lines) -> list[dict]:
    """agent_events rows for one transcript's parsed lines, in order."""
    rows: list[dict] = []
    last_ts = None
    for line_no, d in enumerate(lines):
        if not isinstance(d, dict):
            continue
        role = d.get("role")
        message = d.get("message") if isinstance(d.get("message"), dict) else {}
        blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
        if role not in ("user", "assistant") or not blocks:
            continue

        def row(n, etype, text, content_json=None, tool=None):
            return {"uuid": f"cursor:{session_id}:{line_no}:{n}", "session_id": session_id, "parent_uuid": None,
                    "ord": line_no * 100 + n, "type": etype, "role": etype, "timestamp": last_ts, "model": None,
                    "text": (text or "")[:_TEXT_CAP],
                    "content_json": json.dumps(content_json, ensure_ascii=False) if content_json else None,
                    "tool_name": tool, "tokens_in": None, "tokens_out": None}

        if role == "user":
            text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
            last_ts = _timestamp(text) or last_ts
            rows.append(row(0, "user", text))
            continue
        for n, b in enumerate(blocks):
            if b.get("type") == "text" and str(b.get("text") or "").strip():
                t = str(b["text"])
                rows.append(row(n, "assistant", t, {"role": "assistant", "content": [{"type": "text", "text": t}]}))
            elif b.get("type") == "tool_use":
                name, text = _tool(b)
                rows.append(row(n, "assistant", text, {"tool_use": b}, tool=name))
    return rows


def _iter_lines(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for raw in f:
                try:
                    yield json.loads(raw)
                except ValueError:
                    continue
    except OSError:
        return


def _project_path(path: Path) -> str | None:
    """The workspace a transcript belongs to, when the project slug decodes to a directory that exists.

    Cursor names the folder after the workspace path with ``/`` as ``-`` (``home-user-tools``), which is ambiguous
    for a path holding a dash, so the decoded path is kept only when it exists on this machine."""
    try:
        slug = path.relative_to(TRANSCRIPT_ROOT).parts[0]
    except (ValueError, IndexError):
        return None
    parts = [p for p in slug.split("-") if p]

    def walk(base: str, rest: list[str]) -> str | None:
        if not rest:
            return base if Path(base).is_dir() else None
        # each next dash is either a path separator or part of a name; existing directories decide
        for take in range(1, len(rest) + 1):
            step = f"{base}/{'-'.join(rest[:take])}"
            if Path(step).is_dir():
                got = walk(step, rest[take:])
                if got:
                    return got
        return None

    return walk("", parts) if len(parts) <= 16 else None


def ingest_file(path: Path, *, force: bool = False) -> dict:
    """Ingest one Cursor transcript. Skips when its mtime is unchanged. ``{"session_id", "events", "skipped"}``."""
    from okuro.db import get_db

    db = get_db()
    session_id = path.stem
    mtime = path.stat().st_mtime
    if not force:
        existing = db.fetchone("SELECT source_mtime FROM agent_session_sources WHERE source_path = ?", (str(path),))
        if existing and existing.get("source_mtime") == mtime:
            return {"session_id": session_id, "events": 0, "skipped": True}

    rows = rows_from_lines(session_id, _iter_lines(path))
    if not rows:
        return {"session_id": session_id, "events": 0, "skipped": False}
    ended = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    stamps = [r["timestamp"] for r in rows if r["timestamp"]]
    with db.write() as conn:
        conn.execute(
            """
            INSERT INTO agent_sessions (session_id, provider, project_path, source_path, source_mtime, indexed_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(session_id) DO UPDATE SET
                provider     = excluded.provider,
                project_path = COALESCE(agent_sessions.project_path, excluded.project_path),
                source_path  = excluded.source_path,
                source_mtime = excluded.source_mtime,
                indexed_at   = datetime('now')
            """,
            (session_id, PROVIDER, _project_path(path), str(path), mtime),
        )
        conn.execute(
            """
            INSERT INTO agent_session_sources (source_path, session_id, source_mtime, indexed_at)
            VALUES (?, ?, ?, datetime('now'))
            ON CONFLICT(source_path) DO UPDATE SET
                session_id = excluded.session_id, source_mtime = excluded.source_mtime, indexed_at = datetime('now')
            """,
            (str(path), session_id, mtime),
        )
        armed_executemany(
            conn,
            """
            INSERT INTO agent_events (
                uuid, session_id, parent_uuid, ord, type, role, timestamp,
                model, text, content_json, tool_name, tokens_in, tokens_out
            ) VALUES (
                :uuid, :session_id, :parent_uuid, :ord, :type, :role, :timestamp,
                :model, :text, :content_json, :tool_name, :tokens_in, :tokens_out
            )
            ON CONFLICT(uuid) DO UPDATE SET
                ord = excluded.ord, type = excluded.type, role = excluded.role, timestamp = excluded.timestamp,
                text = excluded.text, content_json = excluded.content_json, tool_name = excluded.tool_name
            """,
            rows,
        )
        conn.execute(
            """
            UPDATE agent_sessions SET
                first_ts        = ?,
                last_ts         = ?,
                message_count   = (SELECT COUNT(*) FROM agent_events WHERE session_id = ?),
                user_count      = (SELECT COUNT(*) FROM agent_events WHERE session_id = ? AND type = 'user'),
                assistant_count = (SELECT COUNT(*) FROM agent_events WHERE session_id = ? AND type = 'assistant')
            WHERE session_id = ?
            """,
            (min(stamps) if stamps else None, ended, session_id, session_id, session_id, session_id),
        )
    return {"session_id": session_id, "events": len(rows), "skipped": False}


def ingest(*, root: Path | None = None, force: bool = False) -> dict:
    """Walk every Cursor agent transcript. ``{"files", "ingested", "skipped", "events", "errors"}``."""
    root = root or TRANSCRIPT_ROOT
    out = {"files": 0, "ingested": 0, "skipped": 0, "events": 0, "errors": 0}
    if not root.exists():
        return out
    for path in sorted(root.glob("*/agent-transcripts/**/*.jsonl")):
        out["files"] += 1
        try:
            result = ingest_file(path, force=force)
        except Exception:  # one bad file must not stop the walk
            logger.exception("cursor: ingest failed for %s", path)
            out["errors"] += 1
            continue
        if result["skipped"]:
            out["skipped"] += 1
        else:
            out["ingested"] += 1
            out["events"] += result["events"]
    return out


__all__ = ["PROVIDER", "TRANSCRIPT_ROOT", "ingest", "ingest_file", "rows_from_lines"]
