# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The human queue — everything in okuro that waits on the owner, from
#   every store, as ONE list: runs parked on a question (gate), open owner
#   questions on runs (question), projects whose newest progress row waits
#   for the user (ask), parked models a job needed (model), role texts
#   waiting for release (role) and owner notices — a problem okuro reported
#   with an okuro action (notice). One collector; the API, the MCP tool, the
#   inbox reducer and the morning brief all read it.
# index: imports | constants | collect | task_items | ask_items | model_items |
#   role_items | notice_items | lesson_items | _project_for_path | _detail helpers
# AGENT_HEADER_END -->
"""The human queue — what waits on the owner, across every store.

Before this module the queue did not exist as data (memory 7e3551d4). A run
parked on its owner was reachable only by opening its task page; a question a
run's AI put to the owner lived only on that page; an agent that logged
``waiting_for_user`` was visible only as one project row's status. The inbox
reducer pulled none of the three, so the NOW page's "Needs you" strip could not
show the things that most need you.

SIX KINDS, because they are six different promises:

=========  =====================================  =========================
kind       what it is                             what answering does
=========  =====================================  =========================
gate       a run is STOPPED until you answer      the run continues
model      a job needed a model that is parked    "Bring back" copies it to
           on the archive disk                    the hot store, verified
role       a role text waits for the owner's      "Release" lets a commit or
           release to public                      a release carry it
notice     okuro reported a problem it cannot     its link opens the okuro
           fix alone (health, GPU, a leak …)      place with the action
lesson     one of this week's five mined lessons  "Decide" opens it on the
           (okuro.sense.distill.review_batch)     Lessons page: Approve or
                                                  Reject
question   a run's AI asked you; nothing waits    later parts carry it
ask        an agent's prose resume line           nothing — no answer path
=========  =====================================  =========================

A ``notice`` is ONE row per problem (okuro.notify.owner, table
owner_notices): a re-fire updates it, the source's "fixed", its TTL or the
owner's dismiss closes it (owner ruling 2026-11-03).

A ``model`` item exists only while its unit is still parked AND something
marked it needed (``okuro models parked need``, okuro.ai_models.parked): okuro
never runs a model from the archive disk (owner ruling 2026-10-30), so the
owner's "Bring back" is the only way forward (owner ruling 2026-11-01).

An ``ask`` is the agent's own ``next_steps``, verbatim and never rewritten: it
is inferred from a status enum, not a structured question, and it must never
pass as an answerable gate (okuro-kanban decision c726381f, point 3).

ONE ROW PER RUN, not per question. The task page's question deck answers one
question at a time; this list answers "which runs need me". A run's open
questions are counted on its row. Measured 2026-10-29: 31 runs hold 6 gates and
~90 open owner questions, ~60 of them re-asked daily by two recurring
definitions in slightly different words — per-question rows would bury the six
gates under one schedule's repeats. So a recurring definition's questions
collapse onto ONE row, carried by its newest run that still has any.

A GATE ON A RECURRING RUN THAT A NEWER RUN HAS OVERTAKEN is still listed — the
run is still parked, and only the owner can stop it — but it is ranked below
live gates and says which newer run finished. That is the measured fact; the
row does not claim the question is obsolete.

Pure read: nothing here writes, so every caller may call it as often as it
likes. Task snapshots come through ``read_task_snapshot`` and its cache.
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("okuro.sense.human_queue")

#: The orchestrator's own staleness line for a gate (state_reader P2.2).
#: Re-exported rather than restated so the two can never disagree.
try:  # pragma: no cover - import guard only
    from okuro.orchestrator.api.state_reader import GATE_STALE_AFTER_HOURS
except Exception:  # noqa: BLE001
    GATE_STALE_AFTER_HOURS = 48

#: Task statuses after which a run no longer moves. A newer run of the same
#: recurring definition in one of these states has overtaken an older parked one.
_TERMINAL = frozenset({"done", "completed_partial", "failed", "stopped", "cancelled"})

#: The address of a task page in the shell (WORK · TASKS).
TASK_PAGE = "/work/tasks/{task_id}"

#: How many open question subjects a row carries for its detail.
_SUBJECTS_PER_ROW = 8

#: Kinds, in the order the queue presents them.
KINDS = ("gate", "question", "ask", "model", "role", "charter", "notice", "lesson")

#: The Models surface (SYSTEM · Settings · Models) — a model row's verb goes
#: there, to its row in the Parked section.
MODELS_PAGE = "/system/settings?view=models&unit={unit}"

#: WORK · Agents (the roles view) — a role row's verb goes to its text in the
#: "Waiting for your release" section. `view=roles` names the view: without it
#: the page opens on Live, where the release card is not mounted, and the
#: queue's one-tap Release became a hunt for a tab (todo d27d6151, measured
#: 2026-11-28: ?release= alone left the card out of the DOM).
ROLES_PAGE = "/work/agents?view=roles&release={role}"

#: WORK · Projects — a charter row's verb goes to the proposed text there, in
#: "Charter waiting for your approval" (okuro.sense.charter_proposals).
CHARTER_PAGE = "/work/projects?charter={project}"

#: KNOW · Lessons — a lesson row's verb goes to its candidate there, where
#: Approve and Reject already live (orchestrator/api/lessons.py).
LESSONS_PAGE = "/know/lessons?lesson={lesson_id}"


def _tasks_dir() -> Path:
    from okuro.db.engine import okuro_home

    root = Path(os.environ.get("OKURO_ROOT", str(okuro_home() / "orchestrator")))
    return root / "tasks"


def _hours_since(stamp: str | None, now: datetime) -> float | None:
    """Hours from a naive-UTC or sqlite UTC stamp to ``now``; None if unreadable."""
    if not stamp:
        return None
    text = str(stamp).strip().replace(" ", "T")
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return max(0.0, (now - at).total_seconds() / 3600.0)


def collect(db=None, tasks_dir: Path | None = None, now: datetime | None = None) -> dict:
    """Every item that waits on the owner, ranked, with counts.

    Order: live gates (stale first, then oldest first) → urgent notices →
    parked models a job needs (longest-needed first) → role releases →
    warning notices → overtaken gates → asks → other notices → questions.
    Within the queue the
    position is the whole signal — no item is escalated in wording or colour
    when it ages (decision c726381f, point 4).
    """
    now = now or datetime.now(timezone.utc)
    if db is None:
        from okuro.db import get_db

        db = get_db()
    projects = _projects(db)
    items: list[dict] = []
    errors: list[str] = []
    try:
        items.extend(task_items(tasks_dir, now=now, projects=projects))
    except Exception as exc:  # noqa: BLE001 — one store failing must not hide the other
        log.exception("human queue: task scan failed")
        errors.append(f"tasks: {exc!r}")
    try:
        items.extend(ask_items(db, now=now, projects=projects))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: progress scan failed")
        errors.append(f"progress: {exc!r}")
    try:
        items.extend(model_items(now=now))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: parked model scan failed")
        errors.append(f"models: {exc!r}")
    try:
        items.extend(role_items(db, now=now))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: role release scan failed")
        errors.append(f"roles: {exc!r}")
    try:
        items.extend(charter_items(db, now=now))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: charter proposal scan failed")
        errors.append(f"charters: {exc!r}")
    try:
        items.extend(notice_items(db, now=now))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: owner notice scan failed")
        errors.append(f"notices: {exc!r}")
    try:
        items.extend(lesson_items(db, now=now))
    except Exception as exc:  # noqa: BLE001
        log.exception("human queue: lesson batch scan failed")
        errors.append(f"lessons: {exc!r}")

    items.sort(key=_rank_key)
    counts = {k: sum(1 for i in items if i["kind"] == k) for k in KINDS}
    counts["stale_gates"] = sum(1 for i in items if i["kind"] == "gate" and i["stale"])
    counts["open_questions"] = sum(i.get("open_questions", 0) for i in items)
    return {
        "items": items,
        "counts": counts,
        "total": len(items),
        "stale_after_hours": GATE_STALE_AFTER_HOURS,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "errors": errors,
    }


def _rank_key(item: dict):
    kind = item["kind"]
    if kind == "gate":
        tier = 0 if not item.get("overtaken_by") else 2
        # stale first, then the longest-waiting first
        return (tier, 0 if item["stale"] else 1, -(item.get("waiting_hours") or 0.0))
    if kind == "model":
        # A job cannot go on without it: after live gates, before anything
        # that does not stop work. The longest-needed first.
        return (1, 0, -(item.get("waiting_hours") or 0.0))
    if kind == "role":
        # A commit or a release cannot go on without it — after models (a
        # job is stopped there), before anything that stops nothing.
        return (1, 1, -(item.get("waiting_hours") or 0.0))
    if kind == "charter":
        # Doctrine every session on the project will read — right after the
        # role releases, before anything that stops nothing.
        return (1, 2, -(item.get("waiting_hours") or 0.0))
    if kind == "notice":
        # An urgent problem (a leak, a backup, okuro blind) right after the
        # live gates; a warning after what stops work; the rest after asks.
        tier = {"urgent": (0, 2), "warning": (1, 2)}.get(item.get("severity"), (3, 1))
        return (*tier, -(item.get("waiting_hours") or 0.0))
    if kind == "ask":
        return (3, 0, item.get("waiting_hours") or 0.0)
    if kind == "lesson":
        # Nothing stops while it waits: after the asks, in the week's own
        # order (rank 1 = best-corroborated).
        return (3, 2, item.get("rank") or 0)
    return (4, 0, item.get("waiting_hours") or 0.0)


# ── runs: gates + owner questions ──────────────────────────────────────


def task_items(
    tasks_dir: Path | None = None,
    *,
    now: datetime | None = None,
    projects: list[dict] | None = None,
) -> list[dict]:
    """One row per run that waits on the owner; recurring questions collapsed.

    A run is a ``gate`` when its projection's state is ``needs_you`` (the
    same derivation the task page and the task list use). Otherwise a run
    with open questions is a ``question`` row — except a recurring
    definition's, which fold onto one row per definition.
    """
    import yaml

    from okuro.orchestrator.api.projection import waiting_question
    from okuro.orchestrator.api.state_reader import read_task_snapshot
    from okuro.orchestrator.owner_questions import asks_owner

    now = now or datetime.now(timezone.utc)
    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    if not tdir.is_dir():
        return []

    # Cheap pre-filter on task.yaml: only a run with an awaiting record or an
    # open owner question can contribute, and reading its snapshot is the
    # expensive part. Every run's status is kept for the overtaken check.
    runs: list[dict] = []
    newest_terminal: dict[str, dict] = {}   # recurring def -> newest finished run
    for d in sorted(tdir.iterdir()):
        f = d / "task.yaml"
        if not f.is_file():
            continue
        try:
            data = yaml.safe_load(f.read_text()) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("human queue: unreadable %s: %r", f, exc)
            continue
        if not isinstance(data, dict):
            continue
        tid = str(data.get("id") or d.name)
        created = str(data.get("created_at") or "")
        status = str(data.get("status") or "")
        rdef = str(data.get("recurring_def_id") or "")
        if rdef and status in _TERMINAL:
            prev = newest_terminal.get(rdef)
            if prev is None or created > prev["created_at"]:
                newest_terminal[rdef] = {"task_id": tid, "created_at": created,
                                         "status": status}
        aw = data.get("awaiting") if isinstance(data.get("awaiting"), dict) else None
        # The owner's to answer only (a platform request never is, owner
        # 2026-11-03): one test, owner_questions.asks_owner.
        open_oq = [q for q in (data.get("owner_questions") or []) if asks_owner(q)]
        if not ((aw and aw.get("kind")) or open_oq):
            continue
        # A recurring question's registry link: the key one schedule's runs
        # share for the same question (orchestrator/owner_questions.py).
        links = {str(q.get("id")): q.get("recurring") for q in open_oq
                 if isinstance(q.get("recurring"), dict) and q["recurring"].get("key")}
        runs.append({"dir": d, "id": tid, "title": str(data.get("title") or tid),
                     "status": status, "created_at": created, "recurring_def_id": rdef,
                     "project_path": str(data.get("project_path") or ""),
                     "links": links})

    out: list[dict] = []
    recurring_q: dict[str, list[dict]] = {}
    for run in runs:
        try:
            snap = read_task_snapshot(run["dir"]) or {}
        except Exception as exc:  # noqa: BLE001 — an unreadable run must not hide the rest
            log.warning("human queue: snapshot of %s failed: %r", run["id"], exc)
            continue
        proj = snap.get("projection") or {}
        state_key = str((proj.get("state") or {}).get("key") or "")
        open_qs = [q for q in proj.get("questions") or []
                   if isinstance(q, dict) and q.get("status") == "open"]
        project = _project_for_path(run["project_path"], projects)

        if state_key == "needs_you":
            asked = waiting_question(proj) or next(
                (q for q in open_qs if q.get("stalls_work")), None) or {}
            since = str(asked.get("since") or "")
            waited = _hours_since(since, now)
            overtaken = None
            newer = newest_terminal.get(run["recurring_def_id"]) if run["recurring_def_id"] else None
            if newer and newer["created_at"] > run["created_at"]:
                overtaken = newer
            subject = str(asked.get("subject") or "") or _first_line(proj.get("why"))
            out.append({
                "kind": "gate",
                "ref_table": "orch_tasks",
                "ref_id": f"{run['id']}#{asked.get('id') or 'awaiting'}",
                "task_id": run["id"],
                "task_title": run["title"],
                "task_status": run["status"],
                "question_id": str(asked.get("id") or ""),
                "question_kind": str(asked.get("kind") or ""),
                "subject": subject,
                "title": _join(run["title"], subject),
                "since": since,
                "waiting_hours": waited,
                "stale": bool(waited is not None and waited > GATE_STALE_AFTER_HOURS),
                "overtaken_by": overtaken,
                "open_questions": len(open_qs),
                "subjects": _subjects(open_qs),
                "project": project,
                "recurring_def_id": run["recurring_def_id"],
                "answer_url": TASK_PAGE.format(task_id=run["id"]),
            })
            continue

        if not open_qs:
            continue
        if run["recurring_def_id"]:
            recurring_q.setdefault(run["recurring_def_id"], []).append(
                {"run": run, "questions": open_qs, "project": project})
            continue
        out.append(_question_row(
            ref_table="orch_tasks", ref_id=f"{run['id']}#questions",
            runs=[{"run": run, "questions": open_qs}], head=run,
            project=project, now=now))

    for rdef, group in recurring_q.items():
        group.sort(key=lambda g: g["run"]["created_at"])
        head = group[-1]["run"]
        out.append(_question_row(
            ref_table="orch_recurring", ref_id=f"{rdef}@{head['id']}",
            runs=group, head=head,
            project=next((g["project"] for g in reversed(group) if g["project"]), None),
            now=now))
    return out


def _distinct(runs: list[dict]) -> list[dict]:
    """One entry per QUESTION, not per run that asked it.

    A recurring schedule's runs each hold their own record of a question the
    registry already knows is the same one (``recurring.key``). Counting the
    records counted asks, not questions — measured 2026-10-29: 53 open records
    over 11 runs of one schedule were 28 registry questions. Newest run's
    wording wins; ``asked_by`` is how many runs asked it, which orders the
    detail (the question asked most is the one most worth answering once).
    """
    seen: dict[str, dict] = {}
    for g in sorted(runs, key=lambda g: g["run"]["created_at"]):
        links = g["run"].get("links") or {}
        for q in g["questions"]:
            link = links.get(str(q.get("id"))) or {}
            key = str(link.get("key") or f"{g['run']['id']}#{q.get('id')}")
            first = seen.get(key)
            seen[key] = {**q, "asked_by": int(link.get("runs") or 1),
                         "since": (first or q).get("since") or q.get("since")}
    return list(seen.values())


def _question_row(*, ref_table, ref_id, runs, head, project, now) -> dict:
    qs = _distinct(runs)
    asks = sum(len(g["questions"]) for g in runs)
    qs.sort(key=lambda q: str(q.get("since") or ""), reverse=True)
    newest = qs[0] if qs else {}
    since = str(newest.get("since") or "")
    n = len(qs)
    if n == 1:
        label = str(newest.get("subject") or "1 open question")
    elif len(runs) > 1:
        label = f"{n} open questions, asked across {len(runs)} runs"
    else:
        label = f"{n} open questions"
    # The detail lists the most-asked first: a question eleven runs asked is
    # the one an answer retires eleven times over.
    # qs is newest-first already; a stable sort keeps that among equals.
    ranked = sorted(qs, key=lambda q: -(q.get("asked_by") or 1))
    waited = _hours_since(since, now)
    return {
        "kind": "question",
        "ref_table": ref_table,
        "ref_id": ref_id,
        "task_id": head["id"],
        "task_title": head["title"],
        "task_status": head["status"],
        "question_id": str(newest.get("id") or "") if n == 1 else "",
        "question_kind": "owner_question",
        "subject": str(newest.get("subject") or ""),
        "title": _join(head["title"], label),
        "since": since,
        "waiting_hours": waited,
        "stale": False,
        "overtaken_by": None,
        "open_questions": n,
        "asks": asks,
        "runs": [g["run"]["id"] for g in runs],
        "subjects": _subjects(ranked),
        "project": project,
        "recurring_def_id": head["recurring_def_id"],
        "answer_url": TASK_PAGE.format(task_id=head["id"]),
    }


# ── progress: prose asks ───────────────────────────────────────────────


def ask_items(db, *, now: datetime | None = None, projects: list[dict] | None = None) -> list[dict]:
    """One ``ask`` per active project whose NEWEST progress row waits for the user.

    Newest across ALL agents — the same row the projects overview calls the
    resume line. An older agent's ``waiting_for_user`` under a newer row of a
    different status is not listed: the project has moved on, and which of the
    two is true is not something this read can tell.
    """
    now = now or datetime.now(timezone.utc)
    rows = db.fetchall(
        "SELECT p.id, p.project, p.agent, p.status, p.summary, p.next_steps, "
        "       p.blockers, p.updated_at "
        "FROM progress p JOIN projects pr ON pr.id = p.project "
        "WHERE COALESCE(pr.active, 1) = 1 "
        "  AND p.updated_at = (SELECT max(updated_at) FROM progress q "
        "                      WHERE q.project = p.project)"
    )
    out: list[dict] = []
    seen: set[str] = set()
    for r in rows:
        if r["status"] != "waiting_for_user" or r["project"] in seen:
            continue
        seen.add(r["project"])
        ask = (r.get("next_steps") or "").strip() or (r.get("summary") or "").strip()
        digest = hashlib.sha1(ask.encode("utf-8")).hexdigest()[:10]
        waited = _hours_since(r.get("updated_at"), now)
        out.append({
            "kind": "ask",
            "ref_table": "progress",
            "ref_id": f"{r['id']}@{digest}",
            "progress_id": r["id"],
            "agent": r["agent"],
            # VERBATIM — the agent's own words, never summarised.
            "next_steps": r.get("next_steps") or "",
            "summary": r.get("summary") or "",
            "blockers": r.get("blockers") or "",
            "title": _join(r["project"], ask),
            "since": r.get("updated_at") or "",
            "waiting_hours": waited,
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": r["project"],
            "answer_url": None,
        })
    return out


# ── parked models: a job needed one ─────────────────────────────────────────

#: A model row's title fits a notify headline (okuro.notify.notice.HEADLINE_MAX).
_TITLE_HEAD, _TITLE_TAIL = "A job needs ", " — it is parked on the archive disk"
_TITLE_MAX = 90


def model_items(*, now: datetime | None = None) -> list[dict]:
    """One ``model`` per parked unit that something marked as needed.

    Plain words (okuro.notify rules): the unit's display name, never its
    path, an id or the ledger's vocabulary. ``ref_id`` is the unit's path in
    its hot store — the key the Models page and the bring-back route take.
    """
    from urllib.parse import quote

    from okuro.ai_models import parked

    now = now or datetime.now(timezone.utc)
    out: list[dict] = []
    for row in parked.needed_rows():
        need = row["need"] or {}
        name = parked.display_name(row)
        room = _TITLE_MAX - len(_TITLE_HEAD) - len(_TITLE_TAIL)
        if len(name) > room:
            name = name[: room - 1].rstrip(" -_.") + "…"
        since = str(need.get("first_at") or "")
        out.append({
            "kind": "model",
            "ref_table": "parked_models",
            "ref_id": row["rel"],
            "rel": row["rel"],
            "name": parked.display_name(row),
            "store": row["store"],
            "bytes": row["bytes"],
            "parked_at": row["parked_at"],
            "needed_by": str(need.get("by") or ""),
            "need_line": str(need.get("line") or ""),
            "need_count": int(need.get("count") or 1),
            "last_needed_at": str(need.get("last_at") or since),
            "title": f"{_TITLE_HEAD}{name}{_TITLE_TAIL}",
            "since": since,
            "waiting_hours": _hours_since(since, now),
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": None,
            "answer_url": MODELS_PAGE.format(unit=quote(row["rel"], safe="")),
        })
    return out


# ── role releases: text waiting for the owner's release ──────────────────

_ROLE_TITLE_HEAD = "Release to public? Role "


def role_items(db, *, now: datetime | None = None) -> list[dict]:
    """One ``role`` per role text waiting for the owner's release.

    A role is private until he releases its text (owner rule 2026-11-03,
    okuro.roles.release); the commit guard and the export gate file these
    requests. ``ref_id`` is ``<role_id>@<body_sha[:12]>`` — a changed text is
    a new row. A store without the ledger (migration 236 not applied) has none.
    """
    now = now or datetime.now(timezone.utc)
    try:
        rows = db.fetchall(
            "SELECT role_id, body_sha, requested_at, requested_by, request_line "
            "FROM role_releases WHERE state = 'requested' ORDER BY requested_at")
    except Exception as exc:  # noqa: BLE001 — ledger not created yet
        if "no such table" in str(exc):
            return []
        raise
    out: list[dict] = []
    for r in rows:
        since = str(r["requested_at"] or "").replace(" ", "T")
        if since and not since.endswith("Z"):
            since += "Z"
        out.append({
            "kind": "role",
            "ref_table": "role_releases",
            "ref_id": f"{r['role_id']}@{r['body_sha'][:12]}",
            "role_id": r["role_id"],
            "body_sha": r["body_sha"],
            "requested_by": r["requested_by"] or "",
            "request_line": r["request_line"] or "",
            "title": f"{_ROLE_TITLE_HEAD}{r['role_id']}"[:_TITLE_MAX],
            "since": since,
            "waiting_hours": _hours_since(since, now),
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": None,
            "answer_url": ROLES_PAGE.format(role=r["role_id"]),
        })
    return out


_CHARTER_TITLE_HEAD = "Approve a charter change: "


def charter_items(db, *, now: datetime | None = None) -> list[dict]:
    """One ``charter`` per project charter text waiting for the owner's approval.

    An agent's set_project_charter files the text (okuro.sense.charter_proposals,
    migration 289); only his tap on the Projects page makes it live. ``ref_id``
    is ``<project>@<body_sha[:12]>`` — a changed text is a new row. A store
    without the ledger has none.
    """
    now = now or datetime.now(timezone.utc)
    try:
        rows = db.fetchall(
            "SELECT project, body_sha, requested_at, requested_by, request_line "
            "FROM charter_proposals WHERE state = 'requested' ORDER BY requested_at")
    except Exception as exc:  # noqa: BLE001 — ledger not created yet
        if "no such table" in str(exc):
            return []
        raise
    out: list[dict] = []
    for r in rows:
        since = str(r["requested_at"] or "").replace(" ", "T")
        if since and not since.endswith("Z"):
            since += "Z"
        out.append({
            "kind": "charter",
            "ref_table": "charter_proposals",
            "ref_id": f"{r['project']}@{r['body_sha'][:12]}",
            "body_sha": r["body_sha"],
            "requested_by": r["requested_by"] or "",
            "request_line": r["request_line"] or "",
            "title": f"{_CHARTER_TITLE_HEAD}{r['project']}"[:_TITLE_MAX],
            "since": since,
            "waiting_hours": _hours_since(since, now),
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": r["project"],
            "answer_url": CHARTER_PAGE.format(project=r["project"]),
        })
    return out


# ── owner notices: a problem okuro reported, with an okuro action ────────


def notice_items(db, *, now: datetime | None = None) -> list[dict]:
    """One ``notice`` per open owner notice item (okuro.notify.owner).

    ``ref_id`` is ``<dedupe_key>@<episode>``: a problem that comes back after
    the owner dismissed it is a new inbox row, never a dismissed one. A store
    without the table (migration 263 not applied) has none. Pure read: an
    item whose TTL lapsed is left out before the next flush resolves it.
    """
    from okuro.notify import owner

    now = now or datetime.now(timezone.utc)
    try:
        rows = owner.open_items(now=now.timestamp(), db=db)
    except Exception as exc:  # noqa: BLE001 — table not created yet
        if "no such table" in str(exc):
            return []
        raise
    out: list[dict] = []
    for r in rows:
        since = datetime.fromtimestamp(float(r["opened_at"]), timezone.utc)
        out.append({
            "kind": "notice",
            "ref_table": "owner_notices",
            "ref_id": f"{r['id']}@{r['episode']}",
            "key": r["id"],
            "source": r["source"],
            "severity": r["severity"],
            "action": r["action"],
            "details": r["details"],
            "count": int(r["count"] or 1),
            "last_seen": datetime.fromtimestamp(float(r["last_seen"]), timezone.utc)
                         .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "title": str(r["headline"])[:_TITLE_MAX],
            "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "waiting_hours": max(0.0, (now - since).total_seconds() / 3600.0),
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": None,
            "answer_url": r["link"] or None,
        })
    return out


# ── summary for digests (daily_digest, morning brief) ──────────────────


def headline(result: dict) -> str:
    """One factual sentence of counts; "" when nothing waits.

    Counts only, never urgency words — a digest that escalates as the queue
    ages is the demand-avoidance trigger decision c726381f point 4 rules out.
    """
    c = result.get("counts") or {}
    parts = []
    if c.get("gate"):
        stale = f" ({c['stale_gates']} for over {GATE_STALE_AFTER_HOURS} h)" if c.get("stale_gates") else ""
        parts.append(f"{c['gate']} run{'s' if c['gate'] != 1 else ''} stopped on your answer{stale}")
    if c.get("model"):
        parts.append(f"{c['model']} parked model{'s' if c['model'] != 1 else ''} a job needs")
    if c.get("role"):
        parts.append(f"{c['role']} role text{'s' if c['role'] != 1 else ''} waiting for your release")
    if c.get("charter"):
        parts.append(f"{c['charter']} charter change{'s' if c['charter'] != 1 else ''} waiting for your approval")
    if c.get("notice"):
        parts.append(f"{c['notice']} problem{'s' if c['notice'] != 1 else ''} okuro reported")
    if c.get("ask"):
        parts.append(f"{c['ask']} project{'s' if c['ask'] != 1 else ''} waiting on your word")
    if c.get("question"):
        n = c.get("open_questions") or c["question"]
        parts.append(f"{n} open question{'s' if n != 1 else ''} on "
                     f"{c['question']} run{'s' if c['question'] != 1 else ''} where nothing waits")
    return "; ".join(parts)


def top(result: dict, n: int = 3) -> list[dict]:
    """The first ``n`` items in queue order (gates lead)."""
    return list((result.get("items") or [])[:n])


# ── lessons: this week's five mined lessons ────────────────────────────

_LESSON_TITLE_HEAD = "Decide a lesson: "


def lesson_items(db, *, now: datetime | None = None) -> list[dict]:
    """One ``lesson`` per pick of this week's batch still waiting on a decision.

    The batch is written by the ``lesson-review-batch`` daemon task
    (okuro.sense.distill.review_batch); this only reads it. A store without
    the table (migration 276 not applied) has none.
    """
    from okuro.sense.distill import review_batch

    now = now or datetime.now(timezone.utc)
    try:
        picks = review_batch.current_picks(db, now=now)
    except Exception as exc:  # noqa: BLE001 — table not created yet
        if "no such table" in str(exc):
            return []
        raise
    out: list[dict] = []
    room = _TITLE_MAX - len(_LESSON_TITLE_HEAD)
    for p in picks:
        text = _first_line(p.get("lesson_text") or "")
        if len(text) > room:
            text = text[: room - 1].rstrip(" ,.;:") + "…"
        since = str(p.get("picked_at") or "").replace(" ", "T")
        if since and not since.endswith("Z"):
            since += "Z"
        out.append({
            "kind": "lesson",
            "ref_table": "lesson_reviews",
            "ref_id": str(p["id"]),
            "lesson_id": int(p["id"]),
            "rank": int(p.get("rank") or 0),
            "week": p.get("week"),
            "lesson_class": p.get("lesson_class") or "",
            "target_surface": p.get("target_surface") or "",
            # The batch ranks on independent runs (one fan-out run is one
            # observation); sessions stay as context, never the headline.
            "independent_runs": int(p.get("independent_runs") or 0),
            "sessions": int(p.get("corroboration_count") or 0),
            "title": f"{_LESSON_TITLE_HEAD}{text}",
            "since": since,
            "waiting_hours": _hours_since(since, now),
            "stale": False,
            "overtaken_by": None,
            "open_questions": 0,
            "project": None,
            "answer_url": LESSONS_PAGE.format(lesson_id=int(p["id"])),
        })
    return out


# ── reading one row back (inbox detail + links) ────────────────────────

#: The inbox ref_table each kind is projected under (sense/inbox/reducer.py).
REF_TABLES = {"gate": "orch_gates", "question": "orch_questions", "ask": "progress",
              "model": "parked_models", "role": "role_releases",
              "charter": "charter_proposals", "notice": "owner_notices",
              "lesson": "lesson_reviews"}
QUEUE_TABLES = frozenset(REF_TABLES.values())

_CACHE: dict = {}
#: A human paces this read (expanding a row, opening a page); a scan costs
#: ~2.4 s. One minute keeps the second expand instant without serving a
#: queue older than the inbox's own 30-minute pass.
CACHE_SECONDS = 60.0


def collect_cached(max_age_s: float = CACHE_SECONDS, db=None) -> dict:
    """:func:`collect`, reused for ``max_age_s`` seconds within one process."""
    import time

    hit = _CACHE.get("queue")
    if hit and time.monotonic() - hit[0] < max_age_s:
        return hit[1]
    result = collect(db)
    _CACHE["queue"] = (time.monotonic(), result)
    return result


def find(ref_table: str, ref_id: str) -> dict | None:
    """The live queue item an inbox row stands for, or None if it is gone."""
    for item in collect_cached()["items"]:
        if REF_TABLES.get(item["kind"]) == ref_table and item["ref_id"] == ref_id:
            return item
    return None


def link_for(ref_table: str, ref_id: str, project: str | None = None) -> dict | None:
    """Where a queue row's verb goes, decoded from the ref this module wrote.

    gate / question → the run's task page, where its question deck answers it.
    ask → the project on the resume board; an ask has no answer path, so the
    verb is "Open", never "Answer" (decision c726381f point 3).
    model → its row in the Models page's Parked section, whose button starts
    the bring-back. notice → the okuro place its action names ("Show"), read
    from the item (an item without one has no link).
    """
    if ref_table not in QUEUE_TABLES:
        return None
    if ref_table == "owner_notices":
        from okuro.notify import owner

        try:
            href = owner.link_of(ref_id)
        except Exception:  # noqa: BLE001 — table not created yet: no link
            return None
        return {"href": href, "label": "Show"} if href else None
    if ref_table == "parked_models":
        from urllib.parse import quote

        if not ref_id:
            return None
        return {"href": MODELS_PAGE.format(unit=quote(ref_id, safe="")), "label": "Bring back"}
    if ref_table == "role_releases":
        from urllib.parse import quote

        role = ref_id.split("@", 1)[0]
        if not role:
            return None
        return {"href": ROLES_PAGE.format(role=quote(role, safe="")), "label": "Release"}
    if ref_table == "charter_proposals":
        from urllib.parse import quote

        slug = ref_id.split("@", 1)[0]
        if not slug:
            return None
        return {"href": CHARTER_PAGE.format(project=quote(slug, safe="")), "label": "Review"}
    if ref_table == "lesson_reviews":
        if not ref_id.isdigit():
            return None
        return {"href": LESSONS_PAGE.format(lesson_id=int(ref_id)), "label": "Decide"}
    if ref_table == "progress":
        if not project:
            return None
        return {"href": f"/work/projects?view=all&project={project}", "label": "Open"}
    # "<task_id>#<question>" for a run, "<recurring_def>@<task_id>" for a schedule.
    task_id = ref_id.split("#", 1)[0] if "#" in ref_id else ref_id.rsplit("@", 1)[-1]
    if not task_id:
        return None
    return {"href": TASK_PAGE.format(task_id=task_id), "label": "Answer"}


# ── helpers ────────────────────────────────────────────────────────────


def _project_for_path(path: str, projects: list[dict] | None) -> str | None:
    """The one path→project resolver (okuro.sense.projects.project_for_path)."""
    from okuro.sense.projects import project_for_path

    return project_for_path(path, projects or [])


def _projects(db) -> list[dict]:
    try:
        # Every registered project, active or not: ownership does not lapse.
        return db.fetchall("SELECT id, path FROM projects")
    except Exception:  # noqa: BLE001 — attribution is optional, the queue is not
        log.debug("human queue: projects unreadable", exc_info=True)
        return []


def _subjects(qs: list[dict]) -> list[str]:
    seen: list[str] = []
    for q in qs:
        s = str(q.get("subject") or "").strip()
        if s and s not in seen:
            seen.append(s)
        if len(seen) >= _SUBJECTS_PER_ROW:
            break
    return seen


def _first_line(text) -> str:
    return str(text or "").strip().splitlines()[0] if str(text or "").strip() else ""


def _join(head: str, tail: str) -> str:
    head, tail = (head or "").strip(), (tail or "").strip()
    if not tail:
        return head
    return f"{head} — {tail}" if head else tail


def detail_markdown(item: dict) -> str:
    """The expandable body of a queue row — only what the row does not say.

    The row's title already carries the run (or project) and its question, and
    an expanded row shows that title in full. So the body never restates it
    (memory c35d9708 #5) — measured in the first render, 2026-10-29: one gate
    showed the same question three times. Facts only; quoted text verbatim.
    """
    kind = item.get("kind")
    lines: list[str] = []
    if kind == "notice":
        # The title is the headline; the body says what to do, then okuro's
        # own details verbatim, then how often it was seen.
        lines.append(f"**What to do:** {item.get('action')}")
        if item.get("details"):
            lines += ["", str(item["details"])]
        n = item.get("count") or 1
        when = str(item.get("last_seen") or "")[:16].replace("T", " ")
        lines += ["", f"Reported by {item.get('source') or 'okuro'}"
                  + (f" · {n} times, last {when} UTC" if n > 1 else "")
                  + ". It closes by itself when okuro sees it fixed."]
        return "\n".join(lines)
    if kind == "model":
        # The title names the model; the body says what it costs to bring it
        # back, who needed it and the line that showed it — verbatim.
        size = f"{(item.get('bytes') or 0) / (1 << 30):.1f} GiB"
        lines.append(f"**Bring back** copies {size} to the {item.get('store')} store and "
                     f"checks every byte; the archive copy stays. okuro never runs a model "
                     f"from the archive disk.")
        who = item.get("needed_by") or "a job"
        n = item.get("need_count") or 1
        when = str(item.get("last_needed_at") or "")[:16].replace("T", " ")
        lines += ["", f"**Needed by** {who}" + (f" · last {when} UTC" if when else "")
                  + (f" · {n} times" if n > 1 else "")]
        if item.get("need_line"):
            lines += ["", f"**What it said:** `{item['need_line']}`"]
        if item.get("parked_at"):
            lines += ["", f"Parked on {str(item['parked_at'])[:10]}."]
        return "\n".join(lines)
    if kind == "role":
        # The title names the role; the body says what releasing does, who
        # asked and why — the text itself is on the roles page.
        lines.append("**Release** lets a commit or a release carry this exact text "
                     "into the repo, and from there to the public release. "
                     "**Keep private** leaves it in your store only, where it still works.")
        who = item.get("requested_by") or "an agent"
        lines += ["", f"**Asked by** {who}"]
        if item.get("request_line"):
            lines += ["", f"**Why:** {item['request_line']}"]
        lines += ["", "Agents never release a role — only your tap on the roles page does."]
        return "\n".join(lines)
    if kind == "charter":
        # The title names the project; the body says what approving does, who
        # asked and why — the text and its diff are on the Projects page.
        lines.append("**Approve** makes this text the project's charter: every agent "
                     "session on the project reads it as your doctrine. **Decline** keeps "
                     "the current charter.")
        who = item.get("requested_by") or "an agent"
        lines += ["", f"**Proposed by** {who}"]
        if item.get("request_line"):
            lines += ["", f"**Why:** {item['request_line']}"]
        lines += ["", "Agents never approve a charter — only your tap on the Projects page does."]
        return "\n".join(lines)
    if kind == "ask":
        # The title IS the verbatim resume line; the body adds who wrote it,
        # what they reported, and what blocks them.
        lines.append(f"**Resume line** written by `{item.get('agent')}` with status "
                     f"`waiting_for_user`.")
        if item.get("summary"):
            lines += ["", f"**What they reported:** {item['summary']}"]
        if item.get("blockers"):
            lines += ["", f"**Blocked:** {item['blockers']}"]
        lines += ["", "This is an agent's prose, not a question okuro can take an "
                      "answer for — no answer button exists. Open the project to act on it."]
        return "\n".join(lines)

    if kind == "gate":
        lines.append("**The run is stopped until you answer.** Answering continues it.")
        ov = item.get("overtaken_by")
        if ov:
            lines += ["", f"A newer run of the same schedule ({ov['task_id']}) "
                          f"finished on {str(ov.get('created_at') or '')[:10]} with status "
                          f"`{ov.get('status')}`."]
        others = [x for x in item.get("subjects") or [] if x != item.get("subject")]
        shown, total, head = others, (item.get("open_questions") or 0) - 1, "Also open on this run:"
    else:
        lines.append("**Nothing waits for these** — the run goes on; the questions stay yours.")
        runs = item.get("runs") or []
        if len(runs) > 1:
            lines += ["", f"Collected from {len(runs)} runs of the same schedule "
                          f"({item.get('asks', 0)} asks of {item.get('open_questions', 0)} "
                          f"questions); the newest run is linked. Most-asked first."]
        # One question: the title already is it.
        shown = (item.get("subjects") or []) if (item.get("open_questions") or 0) > 1 else []
        total, head = item.get("open_questions") or 0, "Open questions:"
    if shown:
        lines += ["", head] + [f"- {x}" for x in shown]
        if total - len(shown) > 0:
            lines.append(f"- … and {total - len(shown)} more on the task page")
    return "\n".join(lines)
