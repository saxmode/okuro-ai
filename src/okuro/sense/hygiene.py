# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: SCAN FOR HYGIENE — rows that carry no project, sorted into three
#   lanes: A free wins (resolvable from evidence, or an unregistered slug),
#   B triage groups (one decision moves N rows; nothing pre-selected),
#   C refused (no evidence, no group — counted out loud). Reads only.
# index: imports | constants | hygiene_scan | lane A evidence | lane B groups |
#   lane C | helpers
# AGENT_HEADER_END -->
"""SCAN FOR HYGIENE — okuro-kanban phase h2. Presents; never decides.

Design: artifact 71752769, decision memory 81635270. The owner asked for "a
button that says run hygiene now" (2026-08-08); the answer is a scan that
PRESENTS, because the 2026-08-07 investigation showed ~99 % of untagged rows
cannot be resolved from evidence, and a scraper that guesses files work under
the wrong project — worse than no project. So:

* Lane A — FREE WINS. A row whose project is proven by evidence that already
  exists in okuro (its session's project, its task's project_path, its tagged
  parent artifact), or a slug that rows carry but no project registers.
  Evidence that DISAGREES is not a win: the row drops to Lane B with the
  conflict named.
* Lane B — TRIAGE GROUPS. Untagged rows sharing a key (an orchestrator task, a
  session, an ingress producer) — one decision moves the whole group. NO
  SUGGESTION IS PRE-SELECTED; the scan proposes no project at all.
* Lane C — REFUSED. No evidence and no group. Counted per table and shown;
  silence about what a hygiene tool could not do is how a status view lies.

Notes are excluded entirely: they are the user's own surface and were never
meant to carry a project (531 of 551 untagged, measured 2026-10-29).

Reads only. Every apply belongs to ``project_envelope`` (dry-run → plan_ref →
apply → undo); nothing here writes a project column.
"""

from __future__ import annotations

import logging
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("okuro.sense.hygiene")

#: Lane B groups returned in full; the rest are counted. A scan is a glance,
#: and ~400 groups is a pass to work through, not a payload to read.
MAX_GROUPS = 40
#: Example titles per group — enough to recognise it, never the rows.
SAMPLES = 3
#: An artifact at or below this confidence is superseded history.
_SUPERSEDED = 0.1

_UNTAGGED = "(project IS NULL OR project = '')"


def hygiene_scan(db=None, *, tasks_dir: Path | None = None,
                 max_groups: int = MAX_GROUPS) -> dict:
    """The three lanes, with counts. Writes nothing."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    projects = _projects(db)
    # Registered at all, active or not: an inactive project's slug is not an
    # orphan — it has an owner, just a quiet one.
    known = {r["id"] for r in _safe(db, "SELECT id FROM projects")}

    rows = _untagged(db)
    task_paths = _task_paths(tasks_dir)
    task_sessions = _task_session_projects(db)
    session_project = _session_projects(db)
    parent_project = _parent_projects(db)

    wins: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    groups: dict[tuple[str, str], dict] = {}
    refused: Counter = Counter()

    for r in rows:
        evidence = _evidence(r, task_paths, task_sessions, session_project,
                             parent_project, projects)
        claims = {p for p in evidence.values() if p}
        if len(claims) == 1:
            project = next(iter(claims))
            source = "+".join(sorted(k for k, v in evidence.items() if v == project))
            wins[(r["table"], project, source)].append(r)
            continue
        key = _group_key(r)
        if key is None:
            refused[r["table"]] += 1
            continue
        g = groups.setdefault(key, {"key_kind": key[0], "key": key[1], "rows": 0,
                                    "tables": Counter(), "samples": [], "conflict": None,
                                    "first_at": None, "last_at": None})
        g["rows"] += 1
        g["tables"][r["table"]] += 1
        if len(g["samples"]) < SAMPLES and r.get("title"):
            g["samples"].append(_clip(r["title"]))
        if len(claims) > 1:
            g["conflict"] = sorted(claims)
        at = r.get("created_at") or ""
        g["first_at"] = min(filter(None, [g["first_at"], at]), default=None)
        g["last_at"] = max(filter(None, [g["last_at"], at]), default=None)

    orphans = _orphan_slugs(db, known)
    lane_a = {
        "orphan_slugs": orphans,
        "evidence": [
            {"table": t, "project": p, "evidence": src, "rows": len(rs)}
            for (t, p, src), rs in sorted(wins.items(), key=lambda kv: -len(kv[1]))
        ],
        "rows": sum(len(rs) for rs in wins.values()) + sum(o["rows"] for o in orphans),
    }
    ranked = sorted(groups.values(), key=lambda g: (-g["rows"], g["key"]))
    lane_b = {
        "groups": [{**g, "tables": dict(g["tables"])} for g in ranked[:max_groups]],
        "groups_total": len(ranked),
        "groups_shown": min(len(ranked), max_groups),
        "rows": sum(g["rows"] for g in ranked),
        "by_key_kind": dict(Counter(g["key_kind"] for g in ranked)),
        "rows_per_decision": round(sum(g["rows"] for g in ranked) / len(ranked), 1)
        if ranked else None,
        "suggestions": "none — nothing is pre-selected (decision 81635270, rule 1)",
    }
    lane_c = {
        "rows": sum(refused.values()),
        "by_table": dict(refused),
        "sentence": (f"{sum(refused.values())} rows have no evidence and no group — they "
                     f"stay untagged. Refusing is the correct outcome; a wrong project "
                     f"is worse than none.") if refused else "",
    }
    by_table = Counter(r["table"] for r in rows)
    return {
        "lanes": {"A": lane_a, "B": lane_b, "C": lane_c},
        "untagged": dict(by_table),
        "untagged_total": len(rows),
        "excluded": {"notes": "the user's own surface — never meant to carry a project",
                     "superseded": "artifacts at confidence <= 0.1 and superseded memories "
                                   "are history"},
        "apply_path": "project_envelope (dry-run → plan_ref → apply → undo) — "
                      "this scan writes nothing",
        "scanned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ── the rows ───────────────────────────────────────────────────────────


def _untagged(db) -> list[dict]:
    """Every live untagged row with the keys the lanes read."""
    out: list[dict] = []
    for r in _safe(db, f"""
        SELECT id, title, task_id, parent_id, created_at FROM artifacts
        WHERE {_UNTAGGED} AND COALESCE(confidence, 1) > {_SUPERSEDED}"""):
        out.append({**r, "table": "artifacts"})
    for r in _safe(db, f"""
        SELECT id, content AS title, session_id, created_at FROM agent_memory
        WHERE {_UNTAGGED} AND id NOT IN (
            SELECT supersedes FROM agent_memory WHERE supersedes IS NOT NULL)"""):
        out.append({**r, "table": "agent_memory"})
    for r in _safe(db, f"""
        SELECT id, title, source, source_event_id, created_at FROM todos
        WHERE {_UNTAGGED} AND status IN ('open', 'doing')"""):
        out.append({**r, "table": "todos"})
    for r in _safe(db, f"""
        SELECT id, content AS title, created_at FROM thoughts
        WHERE {_UNTAGGED} AND status = 'open'"""):
        out.append({**r, "table": "thoughts"})
    return out


# ── lane A: evidence ───────────────────────────────────────────────────


def _evidence(r, task_paths, task_sessions, session_project, parent_project, projects) -> dict:
    """Every project a row's own evidence names, by source. Never a guess."""
    from okuro.sense.projects import project_for_path

    ev: dict[str, str | None] = {}
    if r["table"] == "artifacts":
        tid = r.get("task_id") or ""
        if tid:
            ev["task_path"] = project_for_path(task_paths.get(tid, ""), projects)
            sess = task_sessions.get(tid) or set()
            ev["task_sessions"] = next(iter(sess)) if len(sess) == 1 else None
        if r.get("parent_id"):
            ev["parent"] = parent_project.get(r["parent_id"])
    elif r["table"] == "agent_memory" and r.get("session_id"):
        ev["session"] = session_project.get(r["session_id"])
    return ev


def _task_paths(tasks_dir: Path | None) -> dict[str, str]:
    """task_id → project_path, from each orchestrator task.yaml that has one."""
    import yaml

    from okuro.sense.human_queue import _tasks_dir

    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    out: dict[str, str] = {}
    if not tdir.is_dir():
        return out
    for d in tdir.iterdir():
        f = d / "task.yaml"
        if not f.is_file():
            continue
        try:
            data = yaml.safe_load(f.read_text()) or {}
        except Exception:  # noqa: BLE001 — one bad file must not blind the scan
            continue
        if isinstance(data, dict) and data.get("project_path"):
            out[str(data.get("id") or d.name)] = os.path.normpath(str(data["project_path"]))
    return out


def _task_session_projects(db) -> dict[str, set[str]]:
    """task_id → the projects its sessions were bootstrapped under."""
    out: dict[str, set[str]] = defaultdict(set)
    for r in _safe(db, "SELECT task_id, project FROM sessions "
                       "WHERE task_id IS NOT NULL AND task_id != '' "
                       "AND project IS NOT NULL AND project != ''"):
        out[r["task_id"]].add(r["project"])
    return out


def _session_projects(db) -> dict[str, str]:
    """sessions.session_id → project. agent_memory.session_id holds the
    PROVIDER session id (sessions.session_id), never sessions.id — measured
    2026-10-29: 2386 of 2389 memory session ids join on session_id, 0 on id."""
    return {r["session_id"]: r["project"] for r in _safe(
        db, "SELECT session_id, project FROM sessions "
            "WHERE project IS NOT NULL AND project != ''")}


def _parent_projects(db) -> dict[str, str]:
    return {r["id"]: r["project"] for r in _safe(
        db, f"SELECT id, project FROM artifacts WHERE NOT {_UNTAGGED}")}


def _orphan_slugs(db, known: set[str]) -> list[dict]:
    """Slugs rows carry that no project registers — register_project, no row moves."""
    counts: Counter = Counter()
    for table in ("artifacts", "todos", "thoughts", "agent_memory"):
        for r in _safe(db, f"SELECT project, count(*) AS n FROM {table} "
                           f"WHERE NOT {_UNTAGGED} GROUP BY project"):
            if r["project"] not in known:
                counts[r["project"]] += r["n"]
    return [{"slug": s, "rows": n} for s, n in counts.most_common()]


# ── lane B: groups ─────────────────────────────────────────────────────


def _group_key(r: dict) -> tuple[str, str] | None:
    """The key one decision can move a group by, in the design's priority."""
    if r["table"] == "artifacts" and r.get("task_id"):
        return ("task", r["task_id"])
    if r["table"] == "agent_memory" and r.get("session_id"):
        return ("session", r["session_id"])
    if r["table"] == "todos":
        # A note's extracted items share the note's context — one note is one
        # decision. NOT the producer: measured 2026-10-29, notes-extract alone
        # holds 966 untagged todos lifted from notes about many projects, and
        # one project for all of them would be the guess this scan exists to
        # refuse. source_event_id is "notes-extract:<note_id>[:<hash>]".
        sev = r.get("source_event_id") or ""
        if sev.startswith("notes-extract:"):
            note_id = sev.split(":")[1] if sev.count(":") >= 1 else ""
            if note_id:
                return ("note", note_id)
    return None


# ── helpers ────────────────────────────────────────────────────────────


def _projects(db) -> list[dict]:
    """Every registered project, active or not — ownership does not lapse."""
    return _safe(db, "SELECT id, path FROM projects")


def _safe(db, sql: str) -> list[dict]:
    try:
        return db.fetchall(sql) or []
    except Exception as exc:  # noqa: BLE001 — a missing column on an old store
        log.debug("hygiene scan: query skipped (%r): %s", exc, " ".join(sql.split())[:120])
        return []


def _clip(text: str, cap: int = 100) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= cap else s[: cap - 1] + "…"
