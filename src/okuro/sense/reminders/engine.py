# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Reminder engine — CRUD operations (MCP tools) and eval loop (timer).
# index:
#   imports
#   def _load_strategy
#   def reminder_audience
#   def create_reminder
#   def list_reminders
#   def snooze_reminder
#   def dismiss_reminder
#   def acknowledge_reminder
#   def evaluate_due
#   def _is_due_step / def _wants_push   (a due owner reminder pushes once)
#   def _handle_escalation
# AGENT_HEADER_END -->
"""Reminder engine — CRUD operations (MCP tools) and eval loop (timer).

All database access goes through okuro.db (SQLite).
Strategy is resolved from the user profile via compute_strategy().
Cascade steps are materialized via cascade.generate_cascade().
Delivery goes through the channel registry.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from .strategy import compute_strategy, BehavioralStrategy
from .cascade import generate_cascade

log = logging.getLogger("okuro.reminders")


def _load_strategy() -> BehavioralStrategy:
    """Load user profile from DB and compute behavioral strategy."""
    try:
        from okuro.yu.profile import get_profile_raw
        profile = get_profile_raw()
        return compute_strategy(profile)
    except Exception as e:
        log.warning("Failed to load profile for strategy: %s", e)
        return compute_strategy({})


def reminder_audience(source: Optional[str], context: Optional[dict]) -> str:
    """Who a reminder is for. ``context.audience`` wins (set_reminder's
    ``audience`` argument); else a reminder an agent or the system wrote for
    an agent is ``agent`` and everything else ``owner``. An ``agent``
    reminder never reaches the desktop (okuro.notify audience guard)."""
    aud = str((context or {}).get("audience") or "").lower()
    if aud in ("owner", "agent"):
        return aud
    return "agent" if str(source or "") == "agent" else "owner"


# ============================================================
# CRUD — called by MCP tools
# ============================================================

def create_reminder(
    what: str,
    when_due: str | datetime,
    urgency: int = 3,
    channels: Optional[list[str]] = None,
    repeat: Optional[dict] = None,
    project: Optional[str] = None,
    context: Optional[dict] = None,
    source: str = "user",
) -> dict:
    """Create a reminder with materialized cascade steps.

    Args:
        what: Human-readable reminder text.
        when_due: ISO 8601 datetime string or datetime object (UTC).
        urgency: 1-5 priority level.
        channels: Explicit channel override.
        repeat: Repeat config, e.g. {"every": "1w"}.
        project: Optional project slug.
        context: Arbitrary metadata dict.
        source: One of "user", "agent", "system".
    """
    from okuro.db import get_db

    db = get_db()

    # Normalize when_due
    if isinstance(when_due, datetime):
        if when_due.tzinfo is None:
            when_due = when_due.replace(tzinfo=timezone.utc)
        when_due_str = when_due.isoformat()
        when_due_dt = when_due
    else:
        when_due_str = when_due
        when_due_dt = datetime.fromisoformat(when_due)
        if when_due_dt.tzinfo is None:
            when_due_dt = when_due_dt.replace(tzinfo=timezone.utc)
            when_due_str = when_due_dt.isoformat()

    ctx = context or {}
    if project:
        ctx["project"] = project

    reminder_id = str(uuid.uuid4())
    urg = max(1, min(5, urgency))

    db.execute(
        """INSERT INTO reminders (id, what, when_due, urgency, context, source, status, snooze_count, repeat)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?)""",
        (reminder_id, what, when_due_str, urg, json.dumps(ctx), source, json.dumps(repeat or {})),
    )
    db.conn.commit()

    reminder = {
        "id": reminder_id,
        "what": what,
        "when_due": when_due_str,
        "urgency": urg,
        "context": ctx,
        "source": source,
        "status": "pending",
        "snooze_count": 0,
    }

    # Generate cascade
    strategy = _load_strategy()
    steps = generate_cascade(
        reminder_id=reminder_id,
        when_due=when_due_dt,
        urgency=urg,
        strategy=strategy,
        explicit_channels=channels,
    )

    reminder["cascade_steps"] = steps
    log.info("Created reminder %s: '%s' due %s (%d cascade steps)",
             reminder_id, what, when_due_str, len(steps))
    return reminder


def list_reminders(
    status: Optional[str] = None,
    upcoming_hours: Optional[float] = None,
    include_suggestions: bool = False,
) -> dict:
    """Query reminders with optional filters."""
    from okuro.db import get_db

    db = get_db()

    sql = "SELECT * FROM reminders"
    params: list = []
    conditions = []

    if status:
        conditions.append("status = ?")
        params.append(status)
    else:
        conditions.append("status IN ('pending', 'active', 'snoozed')")

    if upcoming_hours is not None:
        cutoff = (datetime.now(timezone.utc) + timedelta(hours=upcoming_hours)).isoformat()
        conditions.append("when_due <= ?")
        params.append(cutoff)

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    # Sort: upcoming-soonest first, then past-due with the most recent first.
    # "Old past-due at the top" was the reported UX smell — pure ASC buries
    # the useful "what's next" under years-stale items.
    sql += (
        " ORDER BY"
        " CASE WHEN when_due >= datetime('now') THEN 0 ELSE 1 END ASC,"
        " CASE WHEN when_due >= datetime('now') THEN when_due END ASC,"
        " CASE WHEN when_due < datetime('now') THEN when_due END DESC"
    )

    rows = db.fetchall(sql, tuple(params))
    reminders = [dict(r) for r in rows]

    # Parse JSON fields
    for r in reminders:
        if isinstance(r.get("context"), str):
            r["context"] = json.loads(r["context"])
        if isinstance(r.get("repeat"), str):
            r["repeat"] = json.loads(r["repeat"])

    result: dict = {"reminders": reminders}

    if include_suggestions:
        sug_rows = db.fetchall(
            "SELECT * FROM reminder_suggestions WHERE accepted IS NULL ORDER BY created_at DESC"
        )
        result["suggestions"] = [dict(r) for r in sug_rows]

    return result


def snooze_reminder(
    reminder_id: str,
    duration_min: Optional[int] = None,
) -> dict:
    """Snooze a reminder — regenerates cascade."""
    from okuro.db import get_db

    db = get_db()
    strategy = _load_strategy()
    snooze_min = duration_min if duration_min is not None else strategy.snooze_default_min
    new_due = datetime.now(timezone.utc) + timedelta(minutes=snooze_min)

    row = db.fetchone(
        "SELECT snooze_count, urgency FROM reminders WHERE id = ?",
        (reminder_id,),
    )
    snooze_count = (row["snooze_count"] or 0) + 1 if row else 1
    urgency = row["urgency"] if row else 3

    db.execute(
        """UPDATE reminders SET status = 'snoozed', snooze_count = ?,
           when_due = ?, updated_at = datetime('now') WHERE id = ?""",
        (snooze_count, new_due.isoformat(), reminder_id),
    )
    db.conn.commit()

    steps = generate_cascade(
        reminder_id=reminder_id,
        when_due=new_due,
        urgency=urgency,
        strategy=strategy,
    )

    log.info("Snoozed reminder %s for %d min (%d cascade steps)",
             reminder_id, snooze_min, len(steps))
    return {"id": reminder_id, "status": "snoozed", "when_due": new_due.isoformat(),
            "snooze_count": snooze_count}


def dismiss_reminder(reminder_id: str) -> dict:
    """Dismiss a reminder — skips remaining cascade."""
    from okuro.db import get_db

    db = get_db()
    db.execute(
        "UPDATE reminders SET status = 'dismissed', updated_at = datetime('now') WHERE id = ?",
        (reminder_id,),
    )
    db.execute(
        "UPDATE reminder_cascade SET status = 'skipped' WHERE reminder_id = ? AND status = 'pending'",
        (reminder_id,),
    )
    db.conn.commit()
    log.info("Dismissed reminder %s", reminder_id)
    return {"id": reminder_id, "status": "dismissed"}


def acknowledge_reminder(reminder_id: str) -> dict:
    """Acknowledge a reminder — marks done, skips remaining cascade."""
    from okuro.db import get_db

    db = get_db()
    now = datetime.now(timezone.utc).isoformat()

    db.execute(
        "UPDATE reminders SET status = 'done', updated_at = ? WHERE id = ?",
        (now, reminder_id),
    )

    # Mark most recent sent step as acknowledged
    sent_step = db.fetchone(
        """SELECT id FROM reminder_cascade
           WHERE reminder_id = ? AND status = 'sent'
           ORDER BY step DESC LIMIT 1""",
        (reminder_id,),
    )
    if sent_step:
        db.execute(
            "UPDATE reminder_cascade SET status = 'acknowledged', acknowledged_at = ? WHERE id = ?",
            (now, sent_step["id"]),
        )

    # Skip remaining pending
    db.execute(
        "UPDATE reminder_cascade SET status = 'skipped' WHERE reminder_id = ? AND status = 'pending'",
        (reminder_id,),
    )
    db.conn.commit()
    log.info("Acknowledged reminder %s", reminder_id)
    return {"id": reminder_id, "status": "done"}


# ============================================================
# Eval loop — called by timer
# ============================================================

def evaluate_due() -> dict:
    """Process all due cascade steps.

    Called periodically:
    1. Query due cascade steps
    2. Dispatch each through channel registry
    3. Update step status
    """
    from okuro.db import get_db

    db = get_db()
    sent = 0
    failed = 0

    now = datetime.now(timezone.utc).isoformat()
    lookahead = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()

    # Get due steps
    rows = db.fetchall(
        """SELECT rc.id as cascade_id, rc.reminder_id, rc.channels, rc.step, rc.fire_at,
                  r.what, r.context, r.urgency, r.source, r.when_due
           FROM reminder_cascade rc
           JOIN reminders r ON r.id = rc.reminder_id
           WHERE rc.status = 'pending' AND rc.fire_at <= ?
           ORDER BY rc.fire_at ASC""",
        (lookahead,),
    )

    # quiet hours: the first run after the night sends the ONE morning push;
    # every run expires lapsed owner-notice items and retries failed pushes
    try:
        from okuro.notify.owner import flush

        flush()
    except Exception:  # noqa: BLE001 — a digest never stops reminders
        log.exception("morning digest failed")

    if not rows:
        return {"sent": 0, "failed": 0}

    log.info("Processing %d due cascade steps", len(rows))
    from okuro.notify.deliver import RETIRED_FOR_OWNER, send as deliver
    from okuro.notify.templates import reminder as reminder_notice

    for step in rows:
        cascade_id = step["cascade_id"]
        channels = json.loads(step["channels"]) if isinstance(step["channels"], str) else step["channels"]
        context = json.loads(step["context"]) if isinstance(step.get("context"), str) else (step.get("context") or {})

        notice = reminder_notice(
            step.get("what", ""),
            urgency=int(step.get("urgency") or 3),
            audience=reminder_audience(step.get("source"), context),
            key=f"reminder:{step.get('reminder_id')}",
            notice=context.get("notice") if isinstance(context.get("notice"), dict) else None,
        )
        # The cascade re-fires on purpose (−2 h, −30 min, −5 min): each step is
        # its own send, so okuro.notify's dedupe must not swallow it.
        # A reminder the owner (or an agent for the owner) set for a time is
        # delivered AT that time, night or not; system-made notices riding on a
        # reminder (quota, lessons) follow quiet hours like every other notice.
        structured = isinstance(context.get("notice"), dict)
        owner_timed = not structured and step.get("source") != "system"
        quiet = None if not owner_timed else False
        if notice.audience == "owner" and not notice.test:
            # Only okuro talks to the owner (ruling 2026-11-12): no desktop
            # pop-up, no ntfy. His phone rings once, at the due step (below);
            # a lead-up nudge has nothing left to send and is simply done.
            channels = [c for c in channels if c not in RETIRED_FOR_OWNER]
        if _wants_push(step, notice, owner_timed) and "push" not in channels:
            channels = list(channels) + ["push"]
        if not channels:
            db.execute("UPDATE reminder_cascade SET status = 'sent', sent_at = ? WHERE id = ?",
                       (now, cascade_id))
            continue
        results = deliver(notice, channels, dedupe=False, quiet=quiet)
        refused = [r for r in results if r["status"] == "refused"]
        if refused and not any(r["status"] == "sent" for r in results):
            # agent-audience reminder whose cascade only named push channels:
            # it belongs in the next agent's bootstrap, never on the desktop
            results += deliver(notice, ["bootstrap"], dedupe=False, quiet=False)
        any_sent = any(r["status"] in ("sent", "acknowledged") for r in results)

        if any_sent:
            db.execute(
                "UPDATE reminder_cascade SET status = 'sent', sent_at = ? WHERE id = ?",
                (now, cascade_id),
            )
            # Activate the parent reminder
            db.execute(
                "UPDATE reminders SET status = 'active', updated_at = ? WHERE id = ? AND status = 'pending'",
                (now, step["reminder_id"]),
            )
            sent += 1
        else:
            failed += 1
            log.warning("All channels failed for step %s", cascade_id)

    db.conn.commit()

    # Escalate unacknowledged reminders
    try:
        escalated = _handle_escalation()
        if escalated:
            log.info("Escalated %d reminders", escalated)
    except Exception as e:
        log.warning("Escalation failed: %s", e)
        escalated = 0
        escalation_error = str(e) or type(e).__name__
    else:
        escalation_error = None

    summary = {"sent": sent, "failed": failed, "escalated": escalated}
    if escalation_error:
        summary["escalation_error"] = escalation_error
    log.info("Eval complete: %s", summary)
    return summary


def _is_due_step(step: dict) -> bool:
    """The cascade step that fires AT the due time (not a lead-up nudge)."""
    try:
        fire = datetime.fromisoformat(str(step.get("fire_at")))
        due = datetime.fromisoformat(str(step.get("when_due")))
    except (TypeError, ValueError):
        return False
    fire = fire if fire.tzinfo else fire.replace(tzinfo=timezone.utc)
    due = due if due.tzinfo else due.replace(tzinfo=timezone.utc)
    return fire >= due


def _wants_push(step: dict, notice, owner_timed: bool) -> bool:
    """A due owner reminder pushes ONCE, at its due step, to okuro's own
    notifications — its tap opens the reminder's row (owner ruling
    2026-11-03). One the owner set for a time always does, night or not; one
    okuro made (quota, lessons) only when it needs him (okuro.notify.owner
    push rule: warning/urgent with a real action) and follows quiet hours."""
    from okuro.notify.notice import OWNER
    from okuro.notify.owner import pushable

    if notice.audience != OWNER or notice.test or not _is_due_step(step):
        return False
    return owner_timed or pushable(notice)


def _handle_escalation() -> int:
    """Bump urgency on reminders with unacknowledged sent steps past escalation interval."""
    from okuro.db import get_db

    strategy = _load_strategy()
    if strategy.escalation_interval_min <= 0:
        return 0

    db = get_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=strategy.escalation_interval_min)).isoformat()

    stale_steps = db.fetchall(
        """SELECT DISTINCT reminder_id FROM reminder_cascade
           WHERE status = 'sent' AND sent_at < ? AND acknowledged_at IS NULL""",
        (cutoff,),
    )

    if not stale_steps:
        return 0

    escalated = 0
    for step in stale_steps:
        rid = step["reminder_id"]
        row = db.fetchone(
            "SELECT urgency, status FROM reminders WHERE id = ?", (rid,)
        )
        if not row or row["status"] not in ("pending", "active", "snoozed"):
            continue
        if row["urgency"] >= 5:
            continue

        new_urgency = min(5, row["urgency"] + 1)
        db.execute(
            "UPDATE reminders SET urgency = ?, updated_at = datetime('now') WHERE id = ?",
            (new_urgency, rid),
        )
        log.info("Escalated reminder %s: urgency %d → %d", rid, row["urgency"], new_urgency)
        escalated += 1

    db.conn.commit()
    return escalated
