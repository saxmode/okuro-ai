# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Tell the owner about okuro's health causes instead of waiting for
#          him to open the web UI: each confirmed cause is ONE owner-notice
#          item (okuro.notify.owner) linking to the health bell's panel; it
#          pushes when new, closes when the cause clears, and a cause back
#          within a day reopens it silently — never per poll, never per
#          symptom. Two evaluators share one state file: the daemon task
#          (every cause in health_alerts) and the out-of-process health-watch
#          timer (the daemon itself down, or its health checks stopped).
# index:
#   CONFIRM_POLLS / REMIND_AFTER_S / HEARTBEAT_STALE_S / NOT_PUSHED
#   def headline_for        (alert → plain headline; no unit names, no pids)
#   DEFAULT_URGENT / def urgent_patterns / def is_urgent  (per-cause quiet-hours bypass)
#   def place_for           (cause → the okuro place it is acted on: action + link)
#   def notice_for          (new · reminder · resolved → Notice)
#   def step                (pure state machine: state + current causes → pushes)
#   class PushState         (OKURO_HOME/notify/health.json, flock'd)
#   def _to_queue           (a decided Push → the owner-notice item: open / keep / resolve)
#   def evaluate            (daemon task: collect_alerts → step → queue)
#   def watch_causes        (timer: daemon down / health checks stale)
#   def watch               (timer: watch_causes → step → queue, + owner.flush)
#   def main                (python -m okuro.system.health_push [--watch] [--test])
# AGENT_HEADER_END -->
"""Health push — what reaches the owner's phone when okuro is out of order.

WHY. ``health_alerts`` (2026-10-05) answered "what is wrong" only to a web UI
someone has open. The same day a cortex run went 10.5 h and the nightly
database backup failed with nobody told (memory ee2c0132: he MUST be informed).

RULES (convention 9b7b89ac — alert on causes, never on symptoms):

* A push is about a CAUSE (one ``health_alerts`` key), never about a poll.
  NEW: present at ``CONFIRM_POLLS`` polls in a row. RESOLVED: absent at as
  many polls in a row, and only for a cause that was pushed. REMINDER: still
  present ``REMIND_AFTER_S`` after its last push. Nothing else is sent — a
  count changing ("2 jobs" → "3 jobs") is the same cause.
* Confirmation over two polls filters what a deploy restart makes for a few
  seconds (daemon "activating", MCP sessions stale) without delaying a real
  cause by more than one poll.
* Delivery is ONE owner-notice item per cause (okuro.notify.owner, owner
  ruling 2026-11-03): NEW opens it (and pushes it when it is warning or
  urgent), the daily REMINDER only keeps it fresh, RESOLVED closes it. A cause
  that flaps back within a day reopens the SAME item without a push — the
  measured 13 pushes of one flapping cause (audit af1a1dce) become one.
  Quiet hours and the morning push come from there; a test run posts to the
  ntfy test topic. A cause the owner hid in the bell dismisses its item.
* URGENCY IS PER CAUSE (owner, 2026-10-05: silent failures are unacceptable,
  so holding EVERYTHING overnight is wrong). A cause whose key matches
  ``health.urgent`` (globs, config.yaml) is sent ``urgent``: it bypasses
  quiet hours (pushes at once). Without that key the defaults
  :data:`DEFAULT_URGENT` apply — backup-related units, and okuro being blind
  (daemon down, health checks stopped). Everything else waits for the
  morning digest at night. "Fixed" notices are never urgent.

WHO WATCHES THE WATCHER. The daemon cannot report its own death. The
``okuro-health-watch`` timer (systemd, outside the daemon) runs ``watch()``
every 5 min: it pushes when the daemon unit is down or when the daemon's
evaluation (``last_eval`` here) has stopped. The daemon in turn sees the
timer's unit in ``health_alerts`` (failed or stopped) — each covers the other.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.system.health_push")

CONFIRM_POLLS = 2
REMIND_AFTER_S = 24 * 3600.0
#: The daemon task runs every 5 min; 4 missed runs = its checks have stopped.
HEARTBEAT_STALE_S = 20 * 60.0
#: Keys the daemon evaluator never pushes. Every merge makes every open agent
#: session "stale" (and its okuro tools say so in that session); pushing it
#: would ring the phone on each deploy for something only fixable at the desk.
#: The web UI still shows both. An abandoned worktree (idle for days) is
#: housekeeping, not an outage: it counts on the bell only (team-lead ruling
#: 2026-10-05). A red id on main (watch after merge) is a bell + a todo by the
#: owner's ruling (ccce091e) — one per id, so pushing them would ring the
#: phone once per broken test.
NOT_PUSHED = ("mcp-stale", "mcp-orphan", "worktree-abandoned", "main-red")
WATCH_PREFIX = "watch:"
#: Causes that bypass quiet hours unless ``health.urgent`` in config.yaml says
#: otherwise (an empty list there = nothing urgent). Backup-related units: a
#: backup unit failing at 03:00 is only noticed when it matters most if it
#: waits for nobody. Blindness: while the daemon is down or its checks have
#: stopped, every OTHER failure is silent — the one silence that hides all.
DEFAULT_URGENT = ("*backup*", "watch:daemon-down", "watch:health-stale")

SOURCE = "okuro-health"


# ---------------------------------------------------------------------------
# Wording — the facts of a notice (phone words: okuro.notify.humanize)
# ---------------------------------------------------------------------------

def _unit_words(unit: str) -> str:
    """``okuro-db-backup.service`` → ``db backup`` (a headline may not carry a
    unit name — notice.py refuses it)."""
    name = unit.rsplit(".", 1)[0]
    if name.startswith("okuro-"):
        name = name[len("okuro-"):]
    return name.replace("-", " ").replace("_", " ").strip() or "a service"


def headline_for(alert: dict) -> str:
    """One plain line for a cause. Falls back to a generic line rather than
    ever sending a headline notice.py would refuse."""
    from okuro.notify.notice import headline_problems

    key = str(alert.get("key") or "")
    n = int(alert.get("count") or 1)
    jobs = f"{n} okuro job{'s' if n != 1 else ''}"
    if key == "keyring":
        h = f"okuro cannot read its secrets: {str(alert.get('title') or 'OS keyring locked')}"
    elif key.startswith("repo-auth:"):
        host = key.rsplit("@", 1)[-1]
        h = f"{host} rejects okuro's saved login: {n} repo{'s' if n != 1 else ''} cannot sync"
    elif key == "repo-keyring-stale":
        h = "Repos still carry errors from the keyring lock"
    elif key == "repo-error":
        h = f"{n} okuro repo{'s are' if n != 1 else ' is'} in error"
    elif key.startswith("mount-failed:"):
        parent = key.split(":", 1)[1]
        items = alert.get("items") or []
        h = (f"{n} mounts under {parent} failed" if n > 1
             else f"Mount {items[0] if items else parent} failed")
    elif key.startswith("unit-failed:") and key.endswith("-*"):
        prefix = key.rsplit(":", 1)[1][:-2]
        h = f"{n} {_unit_words(prefix)} jobs failed the same way"
    elif key.startswith("unit-failed:"):
        unit = key.split(":", 1)[1]
        words = _unit_words(unit)
        if "no longer exists" in str(alert.get("title") or ""):
            h = f"A removed job is still marked failed: {words}"
        elif unit.startswith("okuro-"):
            h = f"okuro job failed: {words}"
        else:
            h = f"Job failed: {words}"
    elif key.startswith("timer-unsucceeded:"):
        h = f"Scheduled job has not succeeded for a long time: {_unit_words(key.split(':', 1)[1])}"
    elif key.startswith("timer-skipped:"):
        h = f"Scheduled job skipped its work: {_unit_words(key.split(':', 1)[1])}"
    elif key.startswith("timer-stopped:") and key.endswith("-*"):
        prefix = key.rsplit(":", 1)[1][:-2]
        h = f"{n} {_unit_words(prefix)} schedules stopped firing"
    elif key.startswith("timer-stopped:"):
        h = f"A schedule stopped firing: {_unit_words(key.split(':', 1)[1])}"
    elif key == "health-ignore-no-reason":
        h = "Ignored units in okuro's config lack a reason, so they still alert"
    elif key.startswith("unit-down:"):
        h = f"okuro part not running: {_unit_words(key.split(':', 1)[1])}"
    elif key == "daemon-task-hung":
        h = f"{jobs} stuck past their time limit" if n != 1 else "1 okuro job stuck past its time limit"
    elif key == "daemon-task-slow":
        h = f"{jobs} running far longer than usual"
    elif key == "daemon-task-timeout":
        h = f"{jobs} stopped for running too long"
    elif key == "daemon-task-failing":
        h = f"{jobs} failing again and again"
    elif key == "daemon-task-skipping":
        h = f"{jobs} skipping {'their' if n != 1 else 'its'} work again and again"
    elif key == "worktree-abandoned":
        h = (f"{n} okuro worktree{'s' if n != 1 else ''} never committed and idle for days"
             if n != 1 else "An okuro worktree was never committed and is idle for days")
    elif key == "agy-hook-blind-deny":
        h = "Antigravity tool calls are refused by a hook that gives no reason"
    elif key.startswith("detector:"):
        h = f"okuro could not check {key.split(':', 1)[1]}"
    else:
        h = str(alert.get("title") or "")
    h = h.strip()
    if not h or headline_problems(h):
        h = "okuro has a problem — open okuro for details"
    return h


def _clip(prefix: str, headline: str) -> str:
    from okuro.notify.notice import HEADLINE_MAX

    room = HEADLINE_MAX - len(prefix)
    return prefix + (headline if len(headline) <= room else headline[: room - 1].rstrip() + "…")


def _details(alert: dict) -> str:
    lines = []
    if alert.get("detail"):
        lines.append(str(alert["detail"]))
    items = [str(i) for i in alert.get("items") or []]
    if items:
        lines += [f"• {i}" for i in items[:12]]
        if len(items) > 12:
            lines.append(f"… and {len(items) - 12} more")
    return "\n".join(lines)


def urgent_patterns() -> tuple:
    """``health.urgent`` from config.yaml (a list of globs over cause keys),
    else :data:`DEFAULT_URGENT`."""
    try:
        from okuro.system.port_registry import read_config

        val = ((read_config() or {}).get("health") or {}).get("urgent")
    except Exception:  # noqa: BLE001 — unreadable config: the safe defaults
        val = None
    if isinstance(val, list):
        return tuple(str(v) for v in val)
    return DEFAULT_URGENT


def is_urgent(key: str, patterns: Optional[Iterable[str]] = None) -> bool:
    from fnmatch import fnmatchcase

    pats = urgent_patterns() if patterns is None else tuple(patterns)
    return any(fnmatchcase(key, p) for p in pats)


#: Why a cause matters to the owner — the fact the phone sentence needs
#: (okuro.notify.humanize may not invent it). First match wins; "" = unknown,
#: and the sentence then only says what happened.
_WHY = (
    ("*backup*", "Until it runs again, the newest data has no fresh copy if a disk fails."),
    ("watch:daemon-down", "While okuro's background service is down, no other problem gets noticed."),
    ("watch:health-stale", "While its checks are stopped, okuro cannot notice any other problem."),
    ("keyring", "Until it can, everything in okuro that needs a password or token stops working."),
    ("repo-auth:*", "Those repos stop getting new code, so okuro searches an old copy of them."),
    ("repo-keyring-stale", "Those repos look broken in okuro until they are synced once more."),
    ("repo-error", "okuro may answer questions about that code from an old copy."),
    ("mount-failed:*", "Whatever lives on that drive cannot be reached until it is mounted again."),
    ("unit-failed:okuro-*", "Whatever that okuro job does did not get done this time."),
    ("unit-failed:*", "It is a job of the computer itself, not of okuro; okuro only saw it fail."),
    ("timer-unsucceeded:*", "Its work has not been done for a long time."),
    ("timer-skipped:*", "It ran on time but did not do its work."),
    ("timer-stopped:*", "Its work no longer runs on schedule."),
    ("unit-down:*", "The parts of okuro that rely on it do not work until it runs again."),
    ("daemon-task-*", "The background work behind it is not getting done."),
    ("worktree-abandoned", "Its changes are not saved anywhere else and could be lost."),
    ("bridge-*", "okuro's AI features that use those providers may stop answering."),
)


def why_for(key: str) -> str:
    """The plain "why it matters" for a cause key ("" when okuro cannot say)."""
    from fnmatch import fnmatchcase

    return next((why for pat, why in _WHY if fnmatchcase(key, pat)), "")


def place_for(key: str) -> tuple[str, str]:
    """``(action, link)`` — the okuro place where a cause is acted on. The
    alert's own ``fix`` is a command for the desk (the bell shows it there);
    a notice never carries one (owner ruling 2026-11-01)."""
    from okuro.notify.templates import BRIDGE_PAGE, HEALTH_PANEL, SERVICES_PAGE

    if key.startswith("bridge-"):
        return "Check the providers and their quota on okuro's Bridge page.", BRIDGE_PAGE
    if key.startswith(WATCH_PREFIX):
        return "Restart okuro's daemon on the Services page in okuro.", SERVICES_PAGE
    return "Open the health bell in okuro: Fix, Snooze, Hide or Ask an agent.", HEALTH_PANEL


def notice_for(kind: str, alert: dict, *, first_seen: Optional[float] = None,
               now: Optional[float] = None, test: bool = False, urgent: bool = False):
    """``kind`` ∈ new · reminder · resolved. Severity: urgent (5, bypasses
    quiet hours) when ``urgent``, else error → warning (4), warning → normal
    (3); resolved → info (2, silent). The action names the okuro place
    (:func:`place_for`); the details keep the alert's plain sentences only."""
    from okuro.notify.notice import INFO, NORMAL, URGENT, WARNING, Notice, drop_commands

    key = str(alert.get("key") or "unknown")
    head = str(alert.get("headline") or headline_for(alert))
    sev = URGENT if urgent else WARNING if alert.get("severity") == "error" else NORMAL
    action, link = place_for(key)
    if kind == "resolved":
        return Notice(headline=_clip("Fixed: ", head), action="Nothing to do.",
                      severity=INFO, source=SOURCE, dedupe_key=f"health:{key}:resolved",
                      repeat_after_s=300.0, test=test, link=link,
                      details="okuro checked again and this is no longer wrong.")
    details = drop_commands(_details(alert))
    if kind == "reminder" and first_seen and now:
        hours = (now - first_seen) / 3600.0
        details = (f"Still wrong {hours:.0f} h after it was first seen.\n" + details).strip()
    return Notice(headline=_clip("Still: " if kind == "reminder" else "", head),
                  action=action, severity=sev, source=SOURCE, dedupe_key=f"health:{key}",
                  repeat_after_s=300.0, test=test, link=link, details=details[:3000],
                  why=why_for(key))


# ---------------------------------------------------------------------------
# State machine (pure)
# ---------------------------------------------------------------------------

@dataclass
class Push:
    kind: str     # new | reminder | resolved
    alert: dict
    first_seen: Optional[float] = None


def step(causes: dict, current: Iterable[dict], now: float,
         owns: Callable[[str], bool], muted: Iterable[str] = ()) -> list[Push]:
    """Advance ``causes`` (mutated: {key: record}) by one poll of ``current``.

    Only keys ``owns(key)`` accepts are touched — the daemon and the watch
    timer share the file and must never resolve each other's causes.
    ``muted`` = causes the owner hid or snoozed (okuro.system.health_triage):
    present, so never "Fixed", but nothing is pushed for them — no new
    notice, no reminder — while they stay muted. An ``info`` cause counts as
    absent: worth knowing in the bell, never pushed, and a pushed cause that
    drops to info gets its "Fixed".
    Returns the pushes this poll decides; the caller marks them sent."""
    out: list[Push] = []
    seen = set()
    quiet = set(muted)
    for a in current:
        key = str(a.get("key") or "")
        if not key or not owns(key):
            continue
        if a.get("severity") == "info":
            continue                 # nothing wrong: a pushed cause gets its "Fixed"
        seen.add(key)
        if key in quiet:
            continue
        rec = causes.setdefault(key, {"first_seen": now, "streak": 0, "pushed": False})
        rec["absent"] = 0
        rec["streak"] = int(rec.get("streak") or 0) + 1
        rec["alert"] = {k: a.get(k) for k in ("key", "severity", "title", "fix", "detail",
                                              "count", "items")}
        if not rec.get("pushed"):
            if rec["streak"] >= CONFIRM_POLLS:
                rec["alert"]["headline"] = headline_for(a)
                out.append(Push("new", rec["alert"], rec.get("first_seen")))
        elif now - float(rec.get("last_push") or 0) >= REMIND_AFTER_S:
            rec["alert"]["headline"] = rec.get("headline") or headline_for(a)
            out.append(Push("reminder", rec["alert"], rec.get("first_seen")))
    for key in [k for k in causes if owns(k) and k not in seen]:
        rec = causes[key]
        rec["streak"] = 0
        rec["absent"] = int(rec.get("absent") or 0) + 1
        if not rec.get("pushed"):
            causes.pop(key)          # never told him: nothing to take back
        elif rec["absent"] >= CONFIRM_POLLS:
            alert = dict(rec.get("alert") or {"key": key})
            alert["headline"] = rec.get("headline") or headline_for(alert)
            out.append(Push("resolved", alert, rec.get("first_seen")))
    return out


def _delivered(rows: list[dict]) -> bool:
    """Did any channel take the push — sent, or held / suppressed / refused by
    a notify rule (okuro.notify.deliver.settled)? A "Fixed" notice is INFO
    with nothing to do, which notify never pushes: refused is its final answer."""
    from okuro.notify.deliver import settled

    return settled(rows)


def _mark(causes: dict, p: Push, now: float, rows: list[dict]) -> None:
    """Record a decided push. A push that failed on every channel is NOT
    marked, so the next poll tries again."""
    ok = _delivered(rows)
    key = str(p.alert.get("key"))
    if not ok:
        return
    if p.kind == "resolved":
        causes.pop(key, None)
        return
    rec = causes.get(key)
    if rec is not None:
        rec["pushed"] = True
        rec["last_push"] = now
        rec["headline"] = p.alert.get("headline")


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def default_state_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "notify" / "health.json"


class PushState:
    """``{last_eval, causes: {key: record}}`` in one JSON file under an flock —
    the daemon task and the watch timer are two processes."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_state_path()

    @contextlib.contextmanager
    def locked(self):
        from okuro.system import file_lock

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+") as lk:
            file_lock.lock(lk)
            try:
                try:
                    data = json.loads(self.path.read_text() or "{}")
                except (OSError, ValueError):
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                if not isinstance(data.get("causes"), dict):
                    data["causes"] = {}
                yield data
                tmp = self.path.with_suffix(f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
                tmp.replace(self.path)
            finally:
                file_lock.unlock(lk)

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text() or "{}")
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


Sender = Callable[[object], list]


def _to_queue(p: Push, now: float, *, test: bool, urgent: bool) -> list:
    """A decided Push → the cause's owner-notice item (okuro.notify.owner).

    new → open it (pushed when warning/urgent) · reminder → keep it fresh,
    never a push (a cause from before the queue gets its item silently) ·
    resolved → close it. The item's text is always the cause's own — never
    "Still: …" or "Fixed: …"."""
    from okuro.notify.owner import notify_owner, resolve

    key = str(p.alert.get("key") or "")
    if p.kind == "resolved":
        if test:
            return [{"channel": "queue", "status": "refused", "error": "a test closes nothing"}]
        closed = resolve(f"health:{key}", now=now)
        return [{"channel": "queue", "status": "sent", "event": "resolved" if closed else "gone"}]
    n = notice_for("new", p.alert, test=test, urgent=urgent)
    return notify_owner(n, announce=p.kind == "new", now=now)["rows"]


def _dismiss_hidden(hidden: Iterable[str]) -> None:
    """A cause the owner hid in the bell: its item leaves the queue too."""
    from okuro.notify.owner import dismiss

    for key in hidden:
        try:
            dismiss(f"health:{key}")
        except Exception:  # noqa: BLE001 — no table yet: nothing to dismiss
            log.debug("health push: dismiss of hidden %s skipped", key, exc_info=True)


def _run(current: list[dict], owns: Callable[[str], bool], *, now: Optional[float],
         state: Optional[PushState], sender: Optional[Sender], test: bool,
         heartbeat: bool, muted: Iterable[str] = ()) -> list[dict]:
    ts = time.time() if now is None else now
    st = state or PushState()
    report = []
    with st.locked() as data:
        if heartbeat:
            data["last_eval"] = ts
        pushes = step(data["causes"], current, ts, owns, muted)
        pats = urgent_patterns() if pushes else ()
        for p in pushes:
            urgent = is_urgent(str(p.alert.get("key") or ""), pats)
            try:
                if sender is not None:
                    rows = sender(notice_for(p.kind, p.alert, first_seen=p.first_seen, now=ts,
                                             test=test, urgent=urgent))
                else:
                    rows = _to_queue(p, ts, test=test, urgent=urgent)
            except Exception as exc:  # noqa: BLE001 — one bad push never stops the rest
                log.exception("health push %s %s failed", p.kind, p.alert.get("key"))
                rows = [{"channel": "ntfy", "status": "failed", "error": str(exc)}]
            _mark(data["causes"], p, ts, rows)
            report.append({"kind": p.kind, "key": p.alert.get("key"),
                           "headline": p.alert.get("headline"),
                           "delivered": _delivered(rows),
                           "result": [{k: r.get(k) for k in ("channel", "status", "http", "topic",
                                                             "error") if r.get(k) is not None}
                                      for r in rows]})
    for r in report:
        log.info("health push: %s %s → %s", r["kind"], r["key"], r["result"])
    return report


def _end_run(report: list[dict], problems: Iterable[str] = ()) -> None:
    """A poll whose pushes failed on every channel did not tell the owner —
    skipped/partial (okuro.system.job_status), never "ok". The cause is
    retried next poll either way (_mark); this makes the broken alert channel
    itself visible: as daemon-task-skipping in the web UI bell, which does
    not depend on ntfy."""
    from okuro.system.job_status import JobPartial, JobSkipped, finish

    pushes = [r for r in report if "delivered" in r]
    failed = [r for r in pushes if not r["delivered"]]
    problems = list(problems)
    errs = [str(x.get("error")) for r in failed for x in r.get("result") or []
            if x.get("error")]
    why = "; ".join(problems + ([f"push failed: {errs[0]}"] if errs else []))[:300]
    if problems:
        done = len(pushes) - len(failed)
        if done:
            raise JobPartial(why, done=done, failed=len(failed) + len(problems))
        raise JobSkipped(why)
    finish(len(pushes) - len(failed), len(failed), "health pushes", why=why)


def _daemon_owns(key: str) -> bool:
    return not key.startswith(WATCH_PREFIX) and not key.startswith(NOT_PUSHED)


def evaluate(alerts: Optional[list[dict]] = None, *, now: Optional[float] = None,
             state: Optional[PushState] = None, sender: Optional[Sender] = None,
             test: bool = False, muted: Optional[Iterable[str]] = None) -> list[dict]:
    """The daemon task: every current cause → pushes. Also writes the
    heartbeat (``last_eval``) the watch timer checks.

    Without ``alerts`` it reads them AND runs the triage lifecycle
    (health_triage.sync), which also mutes what the owner hid or snoozed. A
    triage failure mutes nothing: louder, never quieter. What he HID also
    leaves the owner-notice queue (a snooze keeps the item: it comes back)."""
    hidden: set[str] = set()
    if alerts is None:
        from okuro.system.health_alerts import collect_alerts

        alerts = collect_alerts()
        if muted is None:
            try:
                from okuro.system.health_triage import muted_keys, sync

                annotated = sync(alerts)
                muted = muted_keys(annotated)
                hidden = {str(a.get("key")) for a in annotated
                          if (a.get("triage") or {}).get("state") == "hidden"}
            except Exception:  # noqa: BLE001
                log.exception("health triage failed; nothing muted this poll")
    report = _run(list(alerts), _daemon_owns, now=now, state=state, sender=sender, test=test,
                  heartbeat=True, muted=muted or ())
    if hidden and sender is None and not test:
        _dismiss_hidden(hidden)
    _end_run(report)
    return report


# ---------------------------------------------------------------------------
# The watcher (out of the daemon's process)
# ---------------------------------------------------------------------------

DAEMON_UNIT = "okuro-daemon.service"


def watch_causes(units: dict[str, str], last_eval: Optional[float], now: float) -> list[dict]:
    """What only an outside process can see. ``units`` = {unit: active state}
    of okuro-* units ({} = systemd not answering → claim nothing)."""
    if not units:
        return []
    st = units.get(DAEMON_UNIT)
    if st != "active":
        return [{
            "key": "watch:daemon-down", "severity": "error",
            "title": "okuro's daemon is down: no health checks or scheduled jobs run",
            "fix": "systemctl --user restart okuro-daemon — if it fails again: "
                   "journalctl --user -u okuro-daemon -n 100",
            "detail": f"Its unit is {st or 'not installed'}. Nothing inside okuro can tell "
                      "you about other problems until it runs again.",
        }]
    if last_eval is not None and now - last_eval > HEARTBEAT_STALE_S:
        mins = int((now - last_eval) // 60)
        return [{
            "key": "watch:health-stale", "severity": "error",
            "title": "okuro stopped checking its own health",
            "fix": "systemctl --user restart okuro-daemon",
            "detail": f"The daemon runs, but its health check last finished {mins} min ago "
                      "(it runs every 5 min). Its scheduler is likely stuck.",
        }]
    return []


def watch(*, units: Optional[dict] = None, now: Optional[float] = None,
          state: Optional[PushState] = None, sender: Optional[Sender] = None,
          test: bool = False, flush: bool = True) -> list[dict]:
    """The timer: tell the owner daemon-down / health-stale — through the
    owner-notice queue and okuro's own web push, neither of which needs the
    daemon — and flush the queue (morning push, expired items, retried
    pushes): the reminder timer normally does that too.

    Ends skipped/partial (exit 75 from ``main``) when it could not do its job:
    unit states unreadable (it cannot tell whether the daemon is down), a push
    that failed on every channel, or a digest that did not go out."""
    ts = time.time() if now is None else now
    st = state or PushState()
    problems: list[str] = []
    if units is None:
        from okuro.system.health_alerts import _unit_states

        units = _unit_states()
        if not units:
            problems.append("systemd unit states unreadable — daemon state unknown")
    last = st.read().get("last_eval")
    current = watch_causes(units, float(last) if last else None, ts)
    report = _run(current, lambda k: k.startswith(WATCH_PREFIX), now=ts, state=st,
                  sender=sender, test=test, heartbeat=False)
    if flush and not test:
        try:
            from okuro.notify.owner import flush as flush_owner

            flushed = flush_owner()
            if flushed:
                report.append({"kind": "digest", "result": flushed})
        except Exception as exc:  # noqa: BLE001
            log.exception("health watch: morning digest failed")
            problems.append(f"morning digest failed: {exc}")
    _end_run(report, problems)
    return report


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m okuro.system.health_push")
    ap.add_argument("--watch", action="store_true",
                    help="the out-of-process check (daemon down / health checks stopped)")
    ap.add_argument("--test", action="store_true",
                    help="post to the notify TEST topic (never the owner's phone)")
    ap.add_argument("--state", default=None, help="state file (default OKURO_HOME/notify/health.json)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    st = PushState(Path(args.state)) if args.state else None
    from okuro.system.job_status import EXIT_SKIPPED, JobSkipped

    try:
        report = watch(state=st, test=args.test) if args.watch else evaluate(state=st, test=args.test)
    except JobSkipped as exc:
        # The unit declares SuccessExitStatus=75: health raises
        # timer-skipped:<unit> instead of reading this run as a success.
        print(f"skipped: {exc}")
        return EXIT_SKIPPED
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
