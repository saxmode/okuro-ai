# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The board — every open work item in okuro, one swimlane per project
#   that has a card, five lanes (you · doing · next · inbox · other) plus a
#   done-this-week count. Read-time aggregate over the inbox projection and
#   the orchestrator's runs; the lane of an item is one pure function.
# index: imports | constants | lane_of | board | inbox cards | run cards |
#   done counts | swimlanes | helpers
# AGENT_HEADER_END -->
"""The board — okuro-kanban b6. Owner ruling 2026-10-29: a SECTION of START ·
INBOX, not a new IA leaf.

Recorded design (decision memory c726381f, spec artifact 6a42fc6e):

* A SWIMLANE IS EARNED BY A CARD, never granted by registration. Projects with
  no card are counted in ``off_board`` — stated, never silently dropped.
* Lanes, in this order: ``you`` (waits on the owner — the human queue),
  ``doing`` (something runs), ``next`` (acted on, not started), ``inbox`` (an
  agent emitted it, not yet looked at), ``other`` (waits on something that is
  not him). ``done`` is a COUNT, collapsed by default (owner, 2026-09-07).
* Order: most waiting-on-you first, then newest activity, then name — never
  alphabetical, never by volume, or one feed owns the screen forever.
* A swimlane holding more than ``COLLAPSE_AT`` cards opens collapsed (the
  ai-trends rule: a display default, not a mute).

The lane is computed at READ time by :func:`lane_of` — a pure function of an
item's own state — over the ``inbox`` projection the reducer already keeps,
plus the runs on disk. Nothing new is stored: the inbox stays the one
projection, producers stay authoritative.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("okuro.sense.board")

#: Lane order = the board's columns, LEFT TO RIGHT BY PROGRESS (owner,
#: 2026-10-29: "the more right the more done"): not looked at → acted on →
#: being worked → stuck on something else → waiting on the owner's answer or
#: review → finished this week.
LANES = ("inbox", "next", "doing", "other", "you", "done")
#: The lanes that hold OPEN work — only these earn a project a swimlane. A
#: project whose only cards are finished ones has nothing open.
OPEN_LANES = ("inbox", "next", "doing", "other", "you")

#: Cards rendered per lane; the rest are counted (``more``).
PER_LANE = 6
#: A swimlane with more cards than this opens collapsed. The spec measured the
#: next-largest project at 169 cards and recommended 200 so only the feed
#: (~950 saved items) collapses by size.
COLLAPSE_AT = 200
#: A halted / failed / partly-done run counts as ``other`` this long after it
#: last changed; older ones are history and are counted, not carded.
OTHER_RUN_DAYS = 14
#: "done this week".
DONE_DAYS = 7

_QUEUE_KINDS = frozenset({"gate", "question", "ask", "model", "role", "notice", "lesson"})
_RUNNING = frozenset({"active", "planning", "deliberating"})
_STUCK = frozenset({"halted", "failed", "completed_partial", "blocked"})
_DONE = frozenset({"done"})


def lane_of(*, kind: str, state: str, ref_table: str,
            producer_status: str | None = None,
            severity: str | None = None) -> str | None:
    """The lane of one inbox row, or None when it is on no lane.

    Pure: the row's own fields in, a lane out. Every rule is the build plan's
    lane table (artifact 5e6b91b6 §6.1):

    * the human queue's kinds wait on the owner → ``you``;
    * a todo being worked (``doing``) → ``doing``;
    * a row the owner acted on whose producer is still open → ``next``;
    * a crit signal waits on something that is not the owner → ``other``;
    * anything else that cleared the surfacing bar (``surfaced``) → ``inbox``.

    A STAGED row (``new``, below the bar) is on no lane: the board counts it
    per swimlane instead (``staged``). Measured 2026-10-29: lanes over staged
    rows made 76 swimlanes and 4505 inbox cards — the whole staging tray —
    where the spec's glance target was ~20. The surfacing gate is the inbox's
    own judgement of what deserves a look; the board reuses it, and states the
    rest as a number rather than dropping it. Human-queue rows are never
    staged (their kinds are uncapped), so this costs the owner nothing.

    Dismissed, snoozed, superseded and expired rows are on no lane, and so is
    an acted row whose producer has closed — that work is done or dropped.
    """
    if state not in ("new", "surfaced", "acted"):
        return None
    if state == "new" and kind not in _QUEUE_KINDS and producer_status != "doing":
        return None
    if kind in _QUEUE_KINDS:
        return "you" if state != "acted" else None
    if ref_table == "todos":
        if producer_status == "doing":
            return "doing"
        if producer_status != "open":
            return None
        return "next" if state == "acted" else "inbox"
    if state == "acted":
        # Only a todo has an in-progress state; an acted signal, thought or
        # commitment has left the open set.
        return None
    if ref_table == "signals" and (severity or "").lower() == "crit":
        return "other"
    return "inbox"


def board(db=None, *, tasks_dir: Path | None = None, per_lane: int = PER_LANE,
          now: datetime | None = None) -> dict:
    """Every swimlane that has a card, ranked, with its lanes and counts."""
    now = now or datetime.now(timezone.utc)
    if db is None:
        from okuro.db import get_db

        db = get_db()

    lanes: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    staged: dict[str, int] = defaultdict(int)
    for card in _inbox_cards(db, staged):
        lanes[card["project"]][card["lane"]].append(card)
    projects = _projects(db)
    run_cards, runs_older = _run_cards(tasks_dir, projects, now)
    for card in run_cards + _done_todo_cards(db, now):
        lanes[card["project"]][card["lane"]].append(card)

    progress = _resume_lines(db)
    swimlanes = [
        _swimlane(proj, by_lane, staged.get(proj, 0), progress.get(proj), per_lane, now)
        for proj, by_lane in lanes.items()
        if any(by_lane.get(lane) for lane in OPEN_LANES)
    ]
    swimlanes.sort(key=_rank_key)
    _annotate_shown(swimlanes)

    on_board = {s["project"] for s in swimlanes}
    off_board = sorted(p["id"] for p in projects
                       if p.get("active", 1) and p["id"] not in on_board)
    totals = {lane: sum(s["counts"][lane] for s in swimlanes) for lane in LANES}
    return {
        "swimlanes": swimlanes,
        "totals": totals,
        "waiting_on_you": totals["you"],
        "stale_gates": sum(s["stale_gates"] for s in swimlanes),
        # runs actually executing — every one, not only the cards rendered
        "running": sum(1 for c in run_cards if c["lane"] == "doing" and c["type"] == "run"),
        "done_this_week": totals["done"],
        "staged": sum(staged.values()),
        "off_board": {"count": len(off_board), "projects": off_board},
        "older_stuck_runs": runs_older,
        "lanes": list(LANES),
        "per_lane": per_lane,
        "collapse_at": COLLAPSE_AT,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "release": _release(),
    }


def _release() -> dict | None:
    """The release strip's facts (decision 6: a strip, not a lane) — None on a
    machine without a release clone, and None rather than a broken board when
    the read fails."""
    try:
        from okuro.release.state import release_state

        return release_state()
    except Exception:  # noqa: BLE001
        log.debug("release state unreadable", exc_info=True)
        return None


# ── inbox cards ────────────────────────────────────────────────────────


def _inbox_cards(db, staged: dict[str, int]) -> list[dict]:
    """Inbox rows on a lane; rows below the surfacing bar counted into ``staged``."""
    rows = db.fetchall(
        "SELECT * FROM inbox WHERE state IN ('new', 'surfaced', 'acted')"
    ) or []
    todo_status = _status_by_id(db, "todos", "status",
                                [r["ref_id"] for r in rows if r["ref_table"] == "todos"])
    severity = _status_by_id(db, "signals", "severity",
                             [r["ref_id"] for r in rows if r["ref_table"] == "signals"])
    out: list[dict] = []
    for r in rows:
        lane = lane_of(kind=r["kind"], state=r["state"], ref_table=r["ref_table"],
                       producer_status=todo_status.get(r["ref_id"]),
                       severity=severity.get(r["ref_id"]))
        if lane is None:
            if r["state"] == "new":
                staged[r.get("project") or ""] += 1
            continue
        out.append({"type": "inbox", "lane": lane, "project": r.get("project") or "",
                    "sort": float(r.get("salience") or 0.0),
                    "at": r.get("age_anchor_at") or r.get("created_at"),
                    "item": dict(r)})
    return out


def _status_by_id(db, table: str, column: str, ids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    ids = [i for i in set(ids) if i]
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        marks = ",".join("?" * len(part))
        for row in db.fetchall(
            f"SELECT id, {column} AS v FROM {table} WHERE id IN ({marks})",  # noqa: S608 — fixed names
            tuple(part),
        ) or []:
            out[row["id"]] = row["v"]
    return out


# ── run cards (orchestrator) ───────────────────────────────────────────


def _run_cards(tasks_dir: Path | None, projects: list[dict], now: datetime):
    """Running runs → ``doing``; recently stuck runs → ``other``; runs
    finished this week → ``done``.

    A run parked on the owner is NOT a card here: it already is a ``gate``
    row in the inbox (the human queue), and one run must not sit on the board
    twice. Returns (cards, older stuck runs).
    """
    import yaml

    from okuro.sense.human_queue import _tasks_dir
    from okuro.sense.projects import project_for_path

    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    cards: list[dict] = []
    older = 0
    if not tdir.is_dir():
        return cards, older
    other_cutoff = now - timedelta(days=OTHER_RUN_DAYS)
    done_cutoff = now - timedelta(days=DONE_DAYS)
    for d in tdir.iterdir():
        f = d / "task.yaml"
        if not f.is_file():
            continue
        try:
            data = yaml.safe_load(f.read_text()) or {}
            moved = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
        except Exception:  # noqa: BLE001 — one unreadable run must not blank the board
            continue
        if not isinstance(data, dict):
            continue
        status = str(data.get("status") or "")
        aw = data.get("awaiting") if isinstance(data.get("awaiting"), dict) else None
        if aw and aw.get("kind"):
            continue    # a gate — the human queue carries it
        project = project_for_path(data.get("project_path"), projects) or ""
        if status in _DONE:
            if moved < done_cutoff:
                continue
            lane = "done"
        elif status in _RUNNING:
            lane = "doing"
        elif status in _STUCK:
            if moved < other_cutoff:
                older += 1
                continue
            lane = "other"
        else:
            continue
        tid = str(data.get("id") or d.name)
        cards.append({
            "type": "run", "lane": lane, "project": project,
            "sort": moved.timestamp(), "at": moved.strftime("%Y-%m-%d %H:%M:%S"),
            "schedule": str(data.get("recurring_def_id") or ""),
            "run": {"id": tid, "title": str(data.get("title") or tid), "status": status,
                    "href": f"/work/tasks/{tid}"},
        })
    return _one_per_schedule(cards), older


def _one_per_schedule(cards: list[dict]) -> list[dict]:
    """A recurring schedule's runs fold to its NEWEST run per lane.

    Seen in the first render (2026-10-29): one daily schedule
    ended partially on most days, and every run took its own row in OTHER — one
    schedule repeating, not separate stuck work. The newest run says the
    schedule's state; the row counts the rest (``runs``). Same rule the human
    queue applies to a schedule's questions.
    """
    newest: dict[tuple[str, str, str], dict] = {}
    count: dict[tuple[str, str, str], int] = defaultdict(int)
    out: list[dict] = []
    for c in cards:
        if not c["schedule"]:
            out.append(c)
            continue
        key = (c["project"], c["lane"], c["schedule"])
        count[key] += 1
        if key not in newest or c["sort"] > newest[key]["sort"]:
            newest[key] = c
    for key, c in newest.items():
        c["run"]["runs"] = count[key]
        out.append(c)
    return out


# ── done this week ─────────────────────────────────────────────────


def _done_todo_cards(db, now: datetime) -> list[dict]:
    """Todos finished in the last week — the rightmost column's cards."""
    since = (now - timedelta(days=DONE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = db.fetchall(
            "SELECT id, title, COALESCE(project, '') AS project, completed_at FROM todos "
            "WHERE status = 'done' AND completed_at >= ?",
            (since,),
        ) or []
    except Exception:  # noqa: BLE001 — an older store without completed_at
        return []
    out = []
    for r in rows:
        t = _parse(r["completed_at"])
        out.append({"type": "done", "lane": "done", "project": r["project"],
                    "sort": t.timestamp() if t else 0.0, "at": r["completed_at"],
                    "done": {"id": r["id"], "title": r["title"] or "(todo)", "kind": "todo"}})
    return out


# ── swimlanes ──────────────────────────────────────────────────────────


def _swimlane(project: str, by_lane: dict, staged: int,
              progress: dict | None, per_lane: int, now: datetime) -> dict:
    from okuro.sense.human_queue import GATE_STALE_AFTER_HOURS

    out_lanes = {}
    newest = None
    stale = 0
    for lane in LANES:
        cards = by_lane.get(lane) or []
        # Inbox cards by salience (the reducer's ranking); runs by recency.
        cards = sorted(cards, key=lambda c: c["sort"], reverse=True)
        for c in cards:
            at = c.get("at")
            if at and (newest is None or str(at) > newest):
                newest = str(at)
            item = c.get("item") or {}
            if item.get("kind") == "gate" and _age_hours(at, now) > GATE_STALE_AFTER_HOURS:
                stale += 1
        out_lanes[lane] = {"total": len(cards),
                           "cards": [_public(c) for c in cards[:per_lane]]}
    counts = {lane: out_lanes[lane]["total"] for lane in LANES}
    total = sum(counts[lane] for lane in OPEN_LANES)
    return {
        "project": project,
        "counts": counts,
        "total": total,
        "done": counts["done"],
        "staged": staged,
        "stale_gates": stale,
        "newest_at": newest,
        "collapsed": total > COLLAPSE_AT or not (counts["you"] or counts["doing"]),
        "too_big": total > COLLAPSE_AT,
        "lanes": out_lanes,
        "resume": _resume(progress),
    }


def _rank_key(s: dict):
    # most waiting-on-you first, then newest activity, then name
    return (-s["counts"]["you"], _neg_time(s.get("newest_at")), s["project"] or "~")


def _public(card: dict) -> dict:
    if card["type"] == "run":
        return {"type": "run", "at": card["at"], **card["run"]}
    if card["type"] == "done":
        return {"type": "done", "at": card["at"], **card["done"]}
    return {"type": "inbox", "item": card["item"]}


def _annotate_shown(swimlanes: list[dict]) -> None:
    """Annotate only the inbox rows that will render — one detail read each."""
    from okuro.sense.inbox import annotate

    rows = [c["item"] for s in swimlanes for lane in s["lanes"].values()
            for c in lane["cards"] if c["type"] == "inbox"]
    annotate(rows)


def _resume_lines(db) -> dict[str, dict]:
    try:
        from okuro.sense.overview import _current_progress

        return _current_progress(db) or {}
    except Exception:  # noqa: BLE001 — the board without resume lines is still the board
        log.debug("board: resume lines unavailable", exc_info=True)
        return {}


def _resume(progress: dict | None) -> dict | None:
    if not progress:
        return None
    return {"next_steps": progress.get("next_steps"), "agent": progress.get("agent"),
            "status": progress.get("status"), "age_days": progress.get("age_days")}


# ── helpers ────────────────────────────────────────────────────────────


def _projects(db) -> list[dict]:
    try:
        return db.fetchall("SELECT id, path, COALESCE(active, 1) AS active FROM projects") or []
    except Exception:  # noqa: BLE001
        return []


def _parse(at) -> datetime | None:
    if not at:
        return None
    text = str(at).strip().replace(" ", "T").replace("Z", "+00:00")
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _age_hours(at, now: datetime) -> float:
    t = _parse(at)
    return max(0.0, (now - t).total_seconds() / 3600.0) if t else 0.0


def _neg_time(at) -> float:
    t = _parse(at)
    return -t.timestamp() if t else 0.0
