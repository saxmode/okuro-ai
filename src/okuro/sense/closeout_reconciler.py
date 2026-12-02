# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Lesson 676 — the provisional closeout reconciler. A session that
#   ended (idle, reconnect, unreachable) without session_report gets a closeout
#   okuro writes ITSELF from its own records, marked auto_closed; the next
#   bootstrap in the project shows it and the agent confirms or corrects it.
# index:
#   constants (WINDOW_HOURS, END_REASONS, reasons)
#   def reconcile (daemon: session-hygiene, every 5 min)
#   helpers: _candidates / _ledger / _reason / _record
#   def pending_for_project | def resolve
#   def build_section (bootstrap project half)
# AGENT_HEADER_END -->
"""Provisional closeouts — closeout as a server-side guarantee.

THE SEAM. okuro's MCP layer sees tool calls, never a session's END (decision
9057afaf: the ``mcp_middleware.gate`` target is a vocabulary label). The ends
okuro DOES see are its own reapers in the ``session-hygiene`` daemon job:
``close_dead_agents`` (``end_reason='agent_ended'``) and
``close_orphaned_sessions`` (``'timeout'``; ``'ghost'`` = no work). This module
runs right after them, in the same job, over sessions they ended without a
``session_report``.

WHAT IT WRITES — only what okuro recorded, nothing inferred from a transcript:
the session's okuro tool calls (telemetry ``usage.jsonl``, every transport),
the artifacts / todos those calls wrote, the memory and progress rows stamped
with the session id, the last call and whether it succeeded, and the closeout
steps (``closeout.REQUIRED_TOOLS``) it never ran. Artifacts carry no session
id, so they are COUNTED from the calls, not listed.

THE REASON — first match wins:

``unreachable``  the last call okuro recorded for it failed (refused, gated,
                 errored) and nothing came after: okuro could not be reached
                 for the rest of the work.
``reconnect``    its client process ended (``agent_ended``), its conversation
                 went on as a linked follow-on session, or a later session
                 carries the same provider conversation id or agent: the agent
                 came back as a new session.
``idle``         neither: it went silent past the reaper's 30 minutes.

Written once per session (``session_id`` UNIQUE), never for a ghost, an
orchestrator subagent (its parent records the failed dispatch — lesson 211), a
session with no project, or one that ended more than :data:`WINDOW_HOURS` ago
(no backfill of history).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

log = logging.getLogger("okuro.sense.closeout_reconciler")

#: How far back an ended session is still reconciled. Bounds the first run
#: after the deploy: history is never written.
WINDOW_HOURS = 24
#: The reaper verdicts this module closes out. 'ghost' did no work;
#: 'reported' closed itself; 'bootstrap_refused' never started.
END_REASONS = ("timeout", "agent_ended")
IDLE, RECONNECT, UNREACHABLE = "idle", "reconnect", "unreachable"
#: Calls that are not work: a session of only these needs no closeout.
_NOT_WORK = frozenset({"bootstrap", "bootstrap_project"})
#: A session with fewer okuro calls than this beyond bootstrap is not written.
MIN_WORK_CALLS = 2
_ARTIFACT_TOOLS = ("artifact_write",)
_TODO_OPENED = ("todo_add",)
_TODO_CLOSED = ("todo_done",)
#: How many provisional closeouts one bootstrap shows.
SECTION_LIMIT = 3


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _candidates(db, window_hours: int) -> list[dict]:
    rows = db.fetchall(
        f"""
        SELECT s.session_id, s.provider, s.project, s.started_at, s.ended_at,
               s.end_reason, s.tools_used, s.agent_id, s.provider_session_id,
               s.session_type
          FROM sessions s
         WHERE s.ended_at IS NOT NULL
           AND s.end_reason IN ({",".join("?" * len(END_REASONS))})
           AND s.project IS NOT NULL AND s.project != ''
           AND (s.task_id IS NULL OR s.task_id = '')
           AND COALESCE(s.session_type, '') != 'subagent'
           AND julianday(s.ended_at) > julianday('now', ?)
           AND NOT EXISTS (SELECT 1 FROM provisional_closeouts p
                            WHERE p.session_id = s.session_id)
        """,
        (*END_REASONS, f"-{int(window_hours)} hours"),
    )
    return [dict(r) for r in rows]


def _ledger(session_ids: set[str]) -> dict[str, dict]:
    """One pass over the telemetry log for these sessions only:
    {sid: {"counts": {tool: n}, "failed": n, "last": {tool, ts, ok}}}."""
    from okuro.sense import telemetry

    out: dict[str, dict] = {}
    if not session_ids:
        return out
    try:
        if not telemetry.USAGE_FILE.exists():
            return out
        with telemetry.USAGE_FILE.open() as f:
            for line in f:
                if '"session"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                sid = entry.get("session")
                if sid not in session_ids:
                    continue
                tool = str(entry.get("tool") or "")
                ok = entry.get("ok", True) is not False
                led = out.setdefault(sid, {"counts": {}, "failed": 0, "last": None})
                if tool:
                    led["counts"][tool] = led["counts"].get(tool, 0) + 1
                if not ok:
                    led["failed"] += 1
                ts = str(entry.get("ts") or "")
                if led["last"] is None or ts >= led["last"]["ts"]:
                    led["last"] = {"tool": tool, "ts": ts, "ok": ok}
    except OSError as exc:
        log.warning("closeout reconciler: telemetry log unreadable (%s)", exc)
    return out


def _tools_used(row: dict) -> dict[str, int]:
    try:
        tools = json.loads(row.get("tools_used") or "[]")
    except (TypeError, ValueError):
        tools = []
    return {str(t): 1 for t in tools if t}


def _reason(db, row: dict, last: Optional[dict]) -> str:
    if last is not None and last.get("ok") is False:
        return UNREACHABLE
    if row.get("end_reason") == "agent_ended":
        return RECONNECT
    # The conversation went on as a linked follow-on (closeout.start_follow_on
    # after the reaper ended it mid-work): the follow-on's closeout covers only
    # the work since, so this one still needs its own.
    if db.fetchone(
        "SELECT 1 FROM sessions WHERE json_valid(metadata) "
        "AND json_extract(metadata, '$.predecessor_session_id') = ? LIMIT 1",
        (row["session_id"],),
    ):
        return RECONNECT
    for col in ("provider_session_id", "agent_id"):
        val = row.get(col)
        if val and db.fetchone(
            f"SELECT 1 FROM sessions WHERE {col} = ? AND session_id != ? "
            f"AND started_at >= ? LIMIT 1",
            (val, row["session_id"], row["started_at"]),
        ):
            return RECONNECT
    return IDLE


def _record(db, row: dict, led: Optional[dict]) -> dict:
    from okuro.sense.closeout import REQUIRED_TOOLS

    counts = dict((led or {}).get("counts") or _tools_used(row))
    sid = row["session_id"]
    memories = [
        {"id": m["id"], "topic": m["topic"], "content": " ".join(str(m["content"]).split())[:120]}
        for m in db.fetchall(
            "SELECT id, topic, content FROM agent_memory WHERE session_id = ? "
            "ORDER BY created_at LIMIT 10", (sid,))
    ]
    progress = [
        {"status": p["status"], "summary": str(p["summary"])[:200]}
        for p in db.fetchall(
            "SELECT status, summary FROM progress WHERE session_id = ? "
            "ORDER BY updated_at DESC LIMIT 3", (sid,))
    ]
    return {
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "end_reason": row.get("end_reason"),
        "tool_calls": sum(counts.values()),
        "failed_calls": int((led or {}).get("failed") or 0),
        "tools": dict(sorted(counts.items())),
        "artifacts_written": sum(counts.get(t, 0) for t in _ARTIFACT_TOOLS),
        "todos_opened": sum(counts.get(t, 0) for t in _TODO_OPENED),
        "todos_closed": sum(counts.get(t, 0) for t in _TODO_CLOSED),
        "memories": memories,
        "progress": progress,
        "last_call": (led or {}).get("last"),
        "missing_steps": [t for t in REQUIRED_TOOLS if not counts.get(t)],
    }


def reconcile(db=None, *, window_hours: int = WINDOW_HOURS) -> dict:
    """Write a provisional closeout for every session the reapers ended without
    a session_report. Idempotent; returns counts per reason."""
    db = _db(db)
    rows = _candidates(db, window_hours)
    led_by_sid = _ledger({r["session_id"] for r in rows})
    written: dict[str, int] = {IDLE: 0, RECONNECT: 0, UNREACHABLE: 0}
    skipped = 0
    for row in rows:
        led = led_by_sid.get(row["session_id"])
        counts = (led or {}).get("counts") or _tools_used(row)
        if counts.get("session_report"):
            skipped += 1      # reported, but the row was reaped first — not ours
            continue
        if sum(n for t, n in counts.items() if t not in _NOT_WORK) < MIN_WORK_CALLS:
            skipped += 1
            continue
        reason = _reason(db, row, (led or {}).get("last"))
        record = _record(db, row, led)
        with db.write():
            db.execute(
                """INSERT OR IGNORE INTO provisional_closeouts
                       (id, session_id, project, provider, reason, auto_closed, record_json)
                   VALUES (?, ?, ?, ?, ?, 1, ?)""",
                (f"pc_{uuid.uuid4().hex[:12]}", row["session_id"], row["project"],
                 row.get("provider"), reason, json.dumps(record, default=str)),
            )
        written[reason] += 1
    total = sum(written.values())
    if total:
        log.info("closeout reconciler: %d provisional closeout(s) written %s", total, written)
    return {"written": total, "by_reason": written, "skipped": skipped}


def pending_for_project(project: str, *, limit: int = SECTION_LIMIT, db=None) -> list[dict]:
    """Unresolved provisional closeouts of ``project``, newest first."""
    db = _db(db)
    rows = db.fetchall(
        """SELECT id, session_id, project, provider, reason, auto_closed, record_json,
                  status, created_at
             FROM provisional_closeouts
            WHERE project = ? AND status = 'provisional'
            ORDER BY created_at DESC, id
            LIMIT ?""",
        (project, int(limit)),
    )
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["record"] = json.loads(item.pop("record_json") or "{}")
        except ValueError:
            item["record"] = {}
        item["auto_closed"] = bool(item["auto_closed"])
        out.append(item)
    return out


def count_pending(project: str, db=None) -> int:
    row = _db(db).fetchone(
        "SELECT COUNT(*) AS n FROM provisional_closeouts WHERE project = ? AND status = 'provisional'",
        (project,))
    return int((row or {}).get("n") or 0)


def resolve(closeout_id: str, *, correction: str = "", resolved_by: str = "", db=None) -> dict:
    """The agent's answer: confirmed (no correction) or corrected (with one)."""
    db = _db(db)
    row = db.fetchone("SELECT id, status FROM provisional_closeouts WHERE id = ?", (closeout_id,))
    if row is None:
        return {"ok": False, "error": f"no provisional closeout {closeout_id!r}"}
    if row["status"] != "provisional":
        return {"ok": False, "error": f"{closeout_id} is already {row['status']}"}
    status = "corrected" if (correction or "").strip() else "confirmed"
    with db.write():
        db.execute(
            """UPDATE provisional_closeouts
                  SET status = ?, correction = ?, resolved_by = ?, resolved_at = datetime('now')
                WHERE id = ? AND status = 'provisional'""",
            (status, (correction or "").strip() or None, resolved_by or None, closeout_id),
        )
    return {"ok": True, "id": closeout_id, "status": status}


def _render(item: dict) -> str:
    rec = item.get("record") or {}
    last = rec.get("last_call") or {}
    last_txt = (f"{last.get('tool')} at {last.get('ts')} ({'ok' if last.get('ok') else 'FAILED'})"
                if last else "none recorded")
    bits = [f"{rec.get('tool_calls', 0)} okuro calls"]
    for key, word in (("artifacts_written", "artifact_write"), ("todos_opened", "todos opened"),
                      ("todos_closed", "todos closed")):
        if rec.get(key):
            bits.append(f"{rec[key]} {word}")
    if rec.get("memories"):
        bits.append(f"{len(rec['memories'])} memory write(s)")
    if rec.get("progress"):
        bits.append(f"progress: {rec['progress'][0].get('summary', '')[:80]}")
    missing = ", ".join(rec.get("missing_steps") or []) or "none"
    return (f"- **{item['id']}** — {item.get('provider') or '?'} session "
            f"{str(item['session_id'])[:8]}, ended {rec.get('ended_at') or '?'}, "
            f"auto_closed: **{item['reason']}** · {'; '.join(bits)} · last call: {last_txt} · "
            f"missing: {missing}")


def build_section(project_slug: Optional[str]) -> tuple[str, str, int]:
    """Bootstrap project-half section. Renders nothing when there is nothing
    to confirm — an empty block every session is one the reader learns to skip."""
    from okuro.sense.bootstrap._safe import _safe
    from okuro.sense.bootstrap.budget import estimate_tokens

    def _gather():
        if not project_slug:
            return None
        items = pending_for_project(project_slug)
        if not items:
            return None
        total = count_pending(project_slug)
        lines = [
            f"## Provisional closeouts to confirm ({total})",
            "_Sessions in this project ended without session_report. okuro wrote "
            "these from its own records (auto_closed). Confirm or correct each: "
            "`closeout_confirm(closeout_id, correction='')` — a correction names "
            "what the record misses (work done, open items, next step)._",
        ]
        lines.extend(_render(i) for i in items)
        if total > len(items):
            lines.append(f"- … and {total - len(items)} more")
        return "\n".join(lines)

    content = _safe("sections.build_provisional_closeouts", _gather) or ""
    return ("provisional_closeouts", content, estimate_tokens(content) if content else 0)


__all__ = [
    "END_REASONS", "IDLE", "RECONNECT", "UNREACHABLE", "WINDOW_HOURS",
    "build_section", "count_pending", "pending_for_project", "reconcile", "resolve",
]
