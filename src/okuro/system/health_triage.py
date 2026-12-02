# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The owner's decisions on okuro health causes — Hide, Snooze, Fix,
#   Ask an agent — kept as ONE signals row per cause (source_ref
#   'health:<cause key>'), and the lifecycle that ends each decision on its
#   own: the cause clears, a snooze runs out, a hidden cause worsens, a fix's
#   todo closes while the cause stays. Read by GET /api/health/alerts (bell)
#   and health_push.evaluate (hidden + snoozed causes never push).
# index:
#   REF_PREFIX / LIVE / RESOLVE_AFTER_POLLS / RESOLVE_AFTER_S / SNOOZES
#   def fingerprint · def worsened · def changed
#   def sync                 (alerts → alerts + "triage"; runs the lifecycle)
#   def task_view_of · def _push_plan_waiting (an agent's plan waiting for the owner)
#   def muted_keys           (causes that must not push or count)
#   def hide · def snooze · def restore · def fix · def mark_agent
#   class TriageConflict
# AGENT_HEADER_END -->
"""Health triage — what the owner decided about each health cause.

STORED AS SIGNALS, LINKED NOT MIRRORED. A health cause exists only while its
detector reports it (``health_alerts`` persists nothing, and that stays true).
A signal row exists only once the owner DECIDES something about a cause. An
untriaged cause has no row — it is simply "open". Measured reasons not to
mirror every cause into an open signal (2026-10-05):

* open signals feed the Inbox reducer, the morning brief and the proactive
  revalidator (``sense/inbox/reducer.py``, ``peer/delivery/morning_brief_daemon.py``,
  ``sense/proactive/engine.py``) — every health cause would arrive a second time
  next to the push digest;
* ``mcp-stale`` appears on every merge; a mirror would mint and expire a row
  per deploy.

Status of the live row = the decision (the signals vocabulary, unchanged):

    discarded  Hide      reason required (``discard_reason``)
    ignored    Snooze    ``expires_at``, or ``evidence.until_change``
    promoted   Fix       a todo (``todos.source_signal_id``); Ask an agent =
                         that todo solved by the orchestrator (one at a time:
                         the todo's lease, ``todos_solve``)
    expired    history   resolved / restored / snooze ended / resurfaced

At most one live row per cause (unique index, migration 190).

THE LIFECYCLE RUNS ON EVERY READ (``sync``): the web poll and the daemon's
health-push task both call it, so a decision ends without anyone clicking.
Absence is confirmed over RESOLVE_AFTER_POLLS reads and RESOLVE_AFTER_S —
a deploy restart blinks causes for a few seconds. While any detector is
broken (a ``detector:*`` alert) nothing resolves: its causes vanished
because nobody could look, not because they were fixed.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

REF_PREFIX = "health:"
#: Every status but 'expired' is a live decision (migration 190's index).
LIVE = ("open", "promoted", "discarded", "ignored")
STATE_BY_STATUS = {"discarded": "hidden", "ignored": "snoozed", "promoted": "fixing"}
#: Decisions that keep a cause out of the badge and off the phone.
MUTED = ("hidden", "snoozed")

RESOLVE_AFTER_POLLS = 2
RESOLVE_AFTER_S = 60.0
#: Named snooze lengths; "change" = until the cause itself changes.
SNOOZES = {"1h": 3600, "1d": 86400, "change": None}
#: A closed decision's reason is shown on the alert this long (why it is back).
NOTE_FOR_S = 24 * 3600.0

_TODO_CLOSED = ("done", "dropped")


class TriageConflict(ValueError):
    """The decision cannot be taken in the cause's current state (HTTP 409)."""


# ---------------------------------------------------------------------------
# Fingerprint: "has it worsened" / "has it changed"
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _norm(text: str) -> str:
    """Numbers out: titles and items carry counts and ages ("3 jobs",
    "running 45 min") that move every poll without the cause changing."""
    return _NUM_RE.sub("#", str(text or "")).strip()


def fingerprint(alert: dict) -> dict:
    items = sorted({_norm(i) for i in alert.get("items") or []})
    return {
        "count": int(alert.get("count") or 1),
        "severity": str(alert.get("severity") or ""),
        "title": hashlib.sha1(_norm(alert.get("title") or "").encode()).hexdigest()[:12],
        "items": items[:100],
    }


def _rank(severity) -> int:
    """0 = most severe (okuro.system.health_alerts.SEVERITY_ORDER); unknown last."""
    from okuro.system.health_alerts import SEVERITY_ORDER

    return SEVERITY_ORDER.get(str(severity or ""), len(SEVERITY_ORDER))


def worsened(old: dict, new: dict) -> Optional[str]:
    """Why a HIDDEN cause comes back, or None. Getting better never does."""
    if not old:
        return None
    if new["count"] > int(old.get("count") or 0):
        return f"affected count grew from {old.get('count')} to {new['count']}"
    if _rank(new["severity"]) < _rank(old.get("severity")):
        return "it became an error" if new["severity"] == "error" else f"it became a {new['severity']}"
    if new["title"] != old.get("title"):
        return "its error signature changed"
    added = set(new["items"]) - set(old.get("items") or [])
    if added:
        return f"{len(added)} newly affected"
    return None


def changed(old: dict, new: dict) -> Optional[str]:
    """Why a cause snoozed "until it changes" comes back, or None."""
    why = worsened(old, new)
    if why:
        return why
    if new["count"] != int(old.get("count") or 0):
        return f"affected count changed from {old.get('count')} to {new['count']}"
    if new["severity"] != old.get("severity"):
        return f"it became a {new['severity']}"
    if set(new["items"]) != set(old.get("items") or []):
        return "what it affects changed"
    return None


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------

def _db():
    from okuro.db import get_db

    return get_db()


def _ev(row) -> dict:
    raw = row.get("evidence") if hasattr(row, "get") else row["evidence"]
    try:
        ev = json.loads(raw) if isinstance(raw, str) and raw else (raw or {})
    except (TypeError, ValueError):
        ev = {}
    return ev if isinstance(ev, dict) else {}


def _live_rows(db) -> dict[str, dict]:
    rows = db.fetchall(
        "SELECT id, source_ref, status, discard_reason, evidence, expires_at, created_at "
        "FROM signals WHERE source_ref LIKE 'health:%' AND status != 'expired'"
    )
    return {r["source_ref"][len(REF_PREFIX):]: dict(r) for r in rows}


def _live_row(db, key: str) -> Optional[dict]:
    row = db.fetchone(
        "SELECT id, source_ref, status, discard_reason, evidence, expires_at, created_at "
        "FROM signals WHERE source_ref = ? AND status != 'expired'",
        (REF_PREFIX + key,),
    )
    return dict(row) if row else None


def _recent_notes(db, now: float) -> dict[str, str]:
    """{key: why its last decision ended} for decisions closed in NOTE_FOR_S."""
    rows = db.fetchall(
        "SELECT source_ref, discard_reason, evidence FROM signals "
        "WHERE source_ref LIKE 'health:%' AND status = 'expired' "
        "ORDER BY created_at DESC LIMIT 300"
    )
    notes: dict[str, tuple[float, str]] = {}
    for r in rows:
        ev = _ev(dict(r))
        at = float(ev.get("closed_at") or 0)
        key = r["source_ref"][len(REF_PREFIX):]
        if now - at <= NOTE_FOR_S and r["discard_reason"] and at > notes.get(key, (0, ""))[0]:
            notes[key] = (at, str(r["discard_reason"]))
    return {k: v for k, (_, v) in notes.items()}


def _save_ev(db, row_id: str, ev: dict) -> None:
    db.execute("UPDATE signals SET evidence = ? WHERE id = ?", (json.dumps(ev), row_id))


def _close(db, row: dict, reason: str, now: float) -> None:
    ev = _ev(row)
    ev["closed_at"] = now
    ev["closed_from"] = row.get("status")
    db.execute(
        "UPDATE signals SET status = 'expired', discard_reason = ?, evidence = ? "
        "WHERE id = ? AND status != 'expired'",
        (reason, json.dumps(ev), row["id"]),
    )


def _sql_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _epoch(sql_ts: Optional[str]) -> Optional[float]:
    if not sql_ts:
        return None
    try:
        return datetime.strptime(str(sql_ts)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _iso(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def _todo(todo_id: Optional[str]) -> Optional[dict]:
    if not todo_id:
        return None
    from okuro.sense import todos as todos_svc

    try:
        return todos_svc.todo_get(todo_id)
    except KeyError:
        return None


def _todo_for(db, row: dict) -> Optional[dict]:
    """The todo a Fix row carries. By source_signal_id as well: fix() writes
    evidence.todo_id a moment after signal_promote, and a read in between
    must not take the todo for gone."""
    todo_id = _ev(row).get("todo_id")
    if not todo_id:
        hit = db.fetchone("SELECT id FROM todos WHERE source_signal_id = ?", (row["id"],))
        todo_id = hit["id"] if hit else None
    return _todo(todo_id)


# ---------------------------------------------------------------------------
# The lifecycle
# ---------------------------------------------------------------------------

def sync(alerts: Iterable[dict], now: Optional[float] = None, *,
         task_view: Optional[Callable[[str], Optional[dict]]] = None,
         task_status: Optional[Callable[[str], Optional[str]]] = None) -> list[dict]:
    """``alerts`` (``collect_alerts()``) each with a ``triage`` dict added, and
    every decision whose reason ended closed. Hidden and snoozed causes stay in
    the list (the bell lists them under Hidden); the caller filters.

    ``triage``: ``state`` open|hidden|snoozed|fixing, plus ``reason`` (hidden),
    ``until`` (ISO, or "change"), ``todo`` {id,title,status}, ``agent``
    {task_id, status, gate?, plan?} and ``note`` (why the last decision ended,
    recent only). ``agent.gate`` + ``agent.plan`` are there while the task
    waits for the owner's plan approval (``state.arm_plan_gate``); the first
    read that sees that pushes ONE notice to his phone (``_push_plan_waiting``).

    ``task_view`` reads an orchestrator task (default ``task_view_of``, from
    task.yaml + plan.yaml); ``task_status`` is the status-only shorthand."""
    ts = time.time() if now is None else now
    if task_view is None:
        task_view = ((lambda t: {"status": task_status(t)}) if task_status
                     else task_view_of)
    current = [dict(a) for a in alerts]
    db = _db()
    live = _live_rows(db)
    notes = _recent_notes(db, ts)
    present = {str(a.get("key") or "") for a in current}
    blind = any(k.startswith("detector:") for k in present)

    for a in current:
        key = str(a.get("key") or "")
        row = live.get(key)
        a["triage"] = _annotate(db, key, a, row, ts, task_view, notes)

    for key, row in live.items():
        if key in present or blind:
            continue
        ev = _ev(row)
        ev["absent_polls"] = int(ev.get("absent_polls") or 0) + 1
        ev.setdefault("absent_since", ts)
        if (ev["absent_polls"] >= RESOLVE_AFTER_POLLS
                and ts - float(ev["absent_since"]) >= RESOLVE_AFTER_S):
            row["evidence"] = json.dumps(ev)
            _close(db, row, "resolved: the cause cleared", ts)
            todo = _todo_for(db, row)
            if todo and todo.get("status") not in _TODO_CLOSED:
                from okuro.sense import todos as todos_svc

                todos_svc.todo_done(todo["id"])
        else:
            _save_ev(db, row["id"], ev)
    return current


def _annotate(db, key: str, alert: dict, row: Optional[dict], now: float,
              task_view, notes: dict) -> dict:
    note = notes.get(key)
    if row is None:
        return {"state": "open", **({"note": note} if note else {})}
    ev = _ev(row)
    if ev.get("absent_polls") or ev.get("absent_since"):
        ev.pop("absent_polls", None)
        ev.pop("absent_since", None)
        _save_ev(db, row["id"], ev)
        row["evidence"] = json.dumps(ev)
    status = row["status"]
    fp = fingerprint(alert)
    base = {"signal_id": row["id"]}

    if status == "open":                    # a decision that never completed
        _close(db, row, "incomplete decision", now)
        return {"state": "open"}
    if status == "discarded":
        why = worsened(ev.get("fp") or {}, fp)
        if why:
            reason = f"resurfaced: {why}"
            _close(db, row, reason, now)
            return {"state": "open", "note": reason}
        return {**base, "state": "hidden", "reason": row.get("discard_reason") or ""}
    if status == "ignored":
        if ev.get("until_change"):
            why = changed(ev.get("fp") or {}, fp)
            if why:
                reason = f"snooze ended: {why}"
                _close(db, row, reason, now)
                return {"state": "open", "note": reason}
            return {**base, "state": "snoozed", "until": "change"}
        until = _epoch(row.get("expires_at"))
        if until is None or until <= now:
            reason = "snooze ended"
            _close(db, row, reason, now)
            return {"state": "open", "note": reason}
        return {**base, "state": "snoozed", "until": _iso(until)}
    # promoted — a todo carries it
    todo = _todo_for(db, row)
    agent_id = ev.get("agent_task_id")
    agent = None
    if agent_id:
        try:
            view = task_view(agent_id) or {}
        except Exception:  # noqa: BLE001 — an unreadable task is "unknown", never fatal
            view = {}
        agent = {"task_id": agent_id, **{k: v for k, v in view.items() if v is not None}}
        agent["status"] = view.get("status") or "unknown"
        gate = agent.get("gate")
        if gate and ev.get("gate_pushed") != f"{agent_id}:{gate.get('id')}":
            if _push_plan_waiting(alert, agent_id, agent):
                ev["gate_pushed"] = f"{agent_id}:{gate.get('id')}"
                _save_ev(db, row["id"], ev)
        elif not gate and ev.get("gate_pushed") and ev.get("gate_closed") != ev["gate_pushed"]:
            _plan_settled(agent_id)
            ev["gate_closed"] = ev["gate_pushed"]
            _save_ev(db, row["id"], ev)
    if todo is None or todo.get("status") in _TODO_CLOSED:
        what = ("its todo is gone" if todo is None else f"its todo was marked {todo['status']}")
        if agent and agent.get("plan_decision") == "reject":
            what = f"you rejected the agent's plan (task {agent_id})"
        elif agent:
            what += f" (agent task {agent_id} ended {agent['status']})"
        reason = f"{what}, but the cause is still there"
        _close(db, row, reason, now)
        return {"state": "open", "note": reason}
    out = {**base, "state": "fixing",
           "todo": {"id": todo["id"], "title": todo.get("title"), "status": todo.get("status")}}
    if agent:
        out["agent"] = agent
    if note:
        out["note"] = note
    return out


# ---------------------------------------------------------------------------
# The agent's task, and its plan waiting for the owner
# ---------------------------------------------------------------------------

def _tasks_dir():
    """The orchestrator's tasks dir — the same derivation as api/main.py
    (OKURO_ROOT, else OKURO_HOME/orchestrator), without importing the app."""
    import os
    from pathlib import Path

    from okuro.db.engine import okuro_home

    return Path(os.environ.get("OKURO_ROOT", okuro_home() / "orchestrator")) / "tasks"


def task_view_of(task_id: str) -> Optional[dict]:
    """``{status}``, plus ``gate`` and ``plan`` while the task waits for the
    owner's plan approval. None when the task cannot be read (yet)."""
    from okuro.orchestrator.state import PLAN_GATE_ID, current_decision_gate, load_task

    try:
        task = load_task(task_id, _tasks_dir())
    except Exception:  # noqa: BLE001 — not written yet, or gone
        return None
    view: dict = {"status": task.status}
    for p in task.phases:
        g = getattr(p, "decision_gate", None)
        if g is not None and g.id == PLAN_GATE_ID and g.status != "pending":
            view["plan_decision"] = g.selected_option_id or g.status
    cur = current_decision_gate(task) if task.status == "waiting_user" else None
    if cur and cur[1].id == PLAN_GATE_ID:
        gate = cur[1]
        view["gate"] = {"id": gate.id, "prompt": gate.prompt,
                        "options": [{"id": o.id, "label": o.label} for o in gate.options]}
        view["plan"] = [
            {"phase": p.name,
             "steps": [{"id": st.id, "risk": st.risk,
                        "description": str(st.description or "")[:400]}
                       for st in p.subtasks]}
            for p in sorted(task.phases, key=lambda p: p.id)
        ]
    elif task.status == "waiting_user" and task.awaiting is not None:
        view["waiting"] = str(getattr(task.awaiting, "kind", "") or "")
    return view


#: Test seam: ``(notice) -> [delivery rows]``; None = the owner-notice queue.
PLAN_PUSH_SENDER: Optional[Callable] = None


def _to_owner(notice) -> list:
    from okuro.notify.owner import notify_owner

    return notify_owner(notice)["rows"]


def _plan_settled(task_id: str) -> None:
    """The plan was approved or rejected: its owner-notice item closes."""
    from okuro.notify.owner import resolve

    try:
        resolve(f"health-plan:{task_id}")
    except Exception:  # noqa: BLE001 — no table yet: nothing to close
        return


def _push_plan_waiting(alert: dict, task_id: str, agent: dict) -> bool:
    """ONE notice per (task, gate) that a plan waits for the owner — an
    owner-notice item linking to the bell, where Approve / Reject are. A
    warning, so it reaches the phone once: the agent he asked for is stopped
    on him, like a gate. True when the queue took it (okuro.notify.deliver.
    settled) — the caller records it so later reads stay silent."""
    from okuro.notify.notice import WARNING, Notice
    from okuro.notify.templates import HEALTH_PANEL
    from okuro.system.health_push import SOURCE, _clip, headline_for

    steps = sum(len(p.get("steps") or []) for p in agent.get("plan") or [])
    notice = Notice(
        headline=_clip("Approve an agent's plan? ", headline_for(alert)),
        action="Open okuro: the bell, then Approve or Reject the plan.",
        severity=WARNING, source=SOURCE, dedupe_key=f"health-plan:{task_id}",
        repeat_after_s=24 * 3600.0, link=HEALTH_PANEL,
        details=(f"An agent investigated this and wrote a plan of {steps} step(s). "
                 "Nothing runs until you approve it."),
    )
    send = PLAN_PUSH_SENDER or _to_owner
    try:
        rows = send(notice) or []
    except Exception:  # noqa: BLE001 — retried on the next read
        return False
    from okuro.notify.deliver import settled

    return settled(rows)


def muted_keys(annotated: Iterable[dict]) -> set[str]:
    return {str(a.get("key")) for a in annotated
            if (a.get("triage") or {}).get("state") in MUTED}


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------

def _new_row(alert: dict, now: float, extra: dict) -> dict:
    """The live signal for a decision about this cause (status 'open' for the
    instant before the caller sets the decision)."""
    from okuro.sense import signals as signals_svc

    key = str(alert["key"])
    ev = {"scanner": "health", "key": key, "fp": fingerprint(alert), "decided_at": now,
          "alert": {k: alert.get(k) for k in ("severity", "title", "fix", "detail", "count")},
          **extra}
    try:
        return signals_svc.signal_add(
            source="sysmon",
            severity={"error": "crit", "info": "info"}.get(str(alert.get("severity")), "warn"),
            summary=str(alert.get("title") or key),
            source_ref=REF_PREFIX + key,
            evidence=ev,
            suggested_action=str(alert.get("fix") or "") or None,
        )
    except Exception as exc:  # the unique index: another decision won the race
        if "UNIQUE" in str(exc).upper():
            raise TriageConflict(f"another decision on {key} was just taken") from exc
        raise


def _clear_for(db, key: str, now: float, replaced_by: str) -> None:
    """A new Hide/Snooze/Fix replaces a hidden or snoozed decision. A todo in
    flight is never silently dropped — refuse instead."""
    row = _live_row(db, key)
    if row is None:
        return
    if row["status"] == "promoted":
        todo = _todo_for(db, row)
        if todo and todo.get("status") not in _TODO_CLOSED:
            raise TriageConflict(
                "a todo is open for this cause — close or drop it first"
                + (" (an agent is working on it)" if _ev(row).get("agent_task_id") else ""))
    _close(db, row, f"replaced by {replaced_by}", now)


def hide(alert: dict, reason: str, now: Optional[float] = None) -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("a reason is required to hide an alert")
    ts = time.time() if now is None else now
    from okuro.sense import signals as signals_svc

    _clear_for(_db(), str(alert["key"]), ts, "hide")
    row = _new_row(alert, ts, {"triage": "hidden"})
    return signals_svc.signal_discard(row["id"], reason=reason)


def snooze(alert: dict, *, choice: Optional[str] = None, seconds: Optional[int] = None,
           now: Optional[float] = None) -> dict:
    """``choice`` in SNOOZES, or ``seconds`` (>= 60) for any other length."""
    ts = time.time() if now is None else now
    if seconds is None:
        if choice not in SNOOZES:
            raise ValueError(f"snooze must be one of {sorted(SNOOZES)} or seconds")
        seconds = SNOOZES[choice]
    elif int(seconds) < 60:
        raise ValueError("a snooze lasts at least 60 seconds")
    from okuro.sense import signals as signals_svc

    _clear_for(_db(), str(alert["key"]), ts, "snooze")
    until_change = seconds is None
    row = _new_row(alert, ts, {"triage": "snoozed", "until_change": until_change})
    return signals_svc.signal_ignore(
        row["id"], expires_at=None if until_change else _sql_ts(ts + int(seconds)))


def restore(key: str, now: Optional[float] = None) -> Optional[dict]:
    """Undo Hide / Snooze. A Fix is not undone here — its todo is."""
    ts = time.time() if now is None else now
    db = _db()
    row = _live_row(db, key)
    if row is None:
        return None
    if row["status"] not in ("discarded", "ignored"):
        raise TriageConflict(f"{key} is not hidden or snoozed")
    _close(db, row, "restored by the owner" + (
        f" (was hidden: {row.get('discard_reason')})" if row["status"] == "discarded" else ""), ts)
    return row


def agent_brief(alert: dict) -> str:
    """The todo's detail — what Fix records and what an agent is handed."""
    lines = [f"okuro health cause `{alert['key']}` ({alert.get('severity')}): {alert.get('title')}"]
    if alert.get("detail"):
        lines += ["", "What okuro measured:", str(alert["detail"])]
    items = [str(i) for i in alert.get("items") or []]
    if items:
        lines += ["", f"Affected ({len(items)}):"] + [f"- {i}" for i in items[:30]]
    if alert.get("fix"):
        lines += ["", "Suggested fix:", str(alert["fix"])]
    lines += ["",
              "Goal: find the root cause and say what clears it. Read logs and state "
              "first. Before any step that changes this host (a restart, a unit, "
              "a config value), stop and ask the owner. Done = the cause is gone "
              "from GET /api/health/alerts — okuro then closes this todo itself."]
    return "\n".join(lines)


def fix(alert: dict, now: Optional[float] = None) -> dict:
    """The cause's todo — created once, then returned again. ``{todo_id,
    signal_id, created}``."""
    ts = time.time() if now is None else now
    db = _db()
    key = str(alert["key"])
    row = _live_row(db, key)
    if row is not None and row["status"] == "promoted":
        todo = _todo_for(db, row)
        if todo and todo.get("status") not in _TODO_CLOSED:
            return {"todo_id": todo["id"], "signal_id": row["id"], "created": False}
    _clear_for(db, key, ts, "fix")
    from okuro.sense import signals as signals_svc
    from okuro.sense import todos as todos_svc

    row = _new_row(alert, ts, {"triage": "fixing"})
    title = f"Fix: {alert.get('title') or key}"
    res = signals_svc.signal_promote(row["id"], todo_title=title[:200],
                                     todo_priority=2 if alert.get("severity") == "error" else 3)
    todos_svc.todo_update(res["todo_id"], detail=agent_brief(alert))
    ev = _ev(signals_svc.signal_get(row["id"]))
    ev["todo_id"] = res["todo_id"]
    _save_ev(db, row["id"], ev)
    return {"todo_id": res["todo_id"], "signal_id": row["id"], "created": True}


def agent_task_of(key: str) -> Optional[str]:
    """The orchestrator task the cause's live Fix row handed to an agent."""
    row = _live_row(_db(), key)
    return _ev(row).get("agent_task_id") if row and row["status"] == "promoted" else None


def mark_agent(key: str, task_id: str) -> None:
    db = _db()
    row = _live_row(db, key)
    if row is None:
        return
    ev = _ev(row)
    ev["agent_task_id"] = task_id
    _save_ev(db, row["id"], ev)
