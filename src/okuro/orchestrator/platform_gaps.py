# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The cross-run register of gaps in okuro itself. A platform request
#   used to live only on the run that raised it (the run's "What okuro lacked"
#   list), so the next run met the same gap, researched it again and filed it
#   again in other words. Here each request joins ONE entry per gap — the
#   same summary key or the same question in other words (owner_questions'
#   similarity) — counting the runs that met it. New briefs name the open
#   gaps with their workaround; the owner reads the whole register as one
#   document; a maintainer marks a gap fixed, and a fixed gap met again
#   reopens (a regression, said so).
# index: register_path | gaps | link | mark_fixed | rebuild | brief_lines |
#   register_body | refresh_register_doc
# AGENT_HEADER_END -->
"""Gaps in okuro that more than one run met — one register, counted.

Measured 2026-10-20: 9 platform requests in 5 onboarding runs; the fit tool's
"text · param-heuristic" reading of picture models was met in three runs and
written down twice as a run-local workaround before anyone fixed it. The
per-run list (owner_questions.refresh_platform_list) stays: it is the run's
own record. This is the view across runs.

File: ``platform_gaps.yaml`` beside ``tasks/`` (like ``recurring/``), locked
and written atomically with the recurring registry's helpers.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger("okuro.orchestrator.platform_gaps")

OPEN, FIXED = "open", "fixed"
REGISTER_TITLE = "What okuro lacked across runs"
REGISTER_AUTHOR = "okuro-platform-gaps"
#: Open gaps a brief names — every spawn pays for these lines.
BRIEF_LIMIT = 5
#: How alike two wordings must be (owner_questions.score) to be ONE gap across
#: runs. Stricter than within a run on purpose — measured 2026-10-20: the same
#: gap reworded scores 0.88; distinct gaps that share words score 0.5-0.62
#: ("list installed custom nodes" / "install custom nodes", video / audio
#: "read as text", "LoRA strength" / "seed"). Briefs ask for the SAME summary,
#: so the exact key carries most links anyway.
CROSS_RUN_MATCH = 0.8
BRIEF_SUMMARY_MAX = 140
BRIEF_WORKAROUND_MAX = 100
_KEEP_RAISES = 50
_KEEP_WORDINGS = 5


def register_path(tasks_dir: Path) -> Path:
    return Path(tasks_dir).parent / "platform_gaps.yaml"


def _now() -> str:
    from okuro.orchestrator.owner_questions import _now as now

    return now()


def _summary_key(summary: str) -> str:
    """The key a platform question carries (owner_questions.platform_question)."""
    return "platform:" + hashlib.sha1(str(summary).lower().encode()).hexdigest()[:12]


class RegisterUnreadable(RuntimeError):
    """The register file exists and does not parse: nothing is written over
    it (a rewrite from an empty read would lose every gap on record)."""


def gaps(tasks_dir: Path) -> list[dict]:
    from okuro.orchestrator.owner_questions import _registry_read

    return _registry_read(register_path(tasks_dir))


def _read_for_write(path: Path) -> list[dict]:
    from okuro.orchestrator.yamlfast import yload

    if not path.exists():
        return []
    try:
        data = yload(path.read_text()) or {}
    except Exception as exc:  # noqa: BLE001
        raise RegisterUnreadable(f"{path}: {exc!r}") from exc
    return [q for q in (data.get("questions") or []) if isinstance(q, dict) and q.get("key")]


def _find(rows: list[dict], summary: str) -> Optional[dict]:
    """The entry for ``summary``: the same summary key first, else the same
    question in other words over every wording the entry has had."""
    from okuro.orchestrator.owner_questions import score

    key = _summary_key(summary)
    for r in rows:
        if key in (r.get("summary_keys") or []):
            return r
    best, best_s = None, 0.0
    for r in rows:
        s = max((score(summary, w) for w in r.get("wordings") or [r.get("summary", "")]),
                default=0.0)
        if s >= CROSS_RUN_MATCH and s > best_s:
            best, best_s = r, s
    return best


def link(task_id: str, part_id: str, items: Iterable[dict], tasks_dir: Path) -> list[dict]:
    """Join each platform request ``{summary, needed_for, workaround}`` to the
    register. Returns ``[{key, runs, status, reopened}]`` in the order given.
    Idempotent per (task, part, summary)."""
    from okuro.orchestrator.owner_questions import _registry_lock, _registry_write

    items = [i for i in items if isinstance(i, dict) and str(i.get("summary") or "").strip()]
    if not items:
        return []
    path = register_path(tasks_dir)
    out: list[dict] = []
    with _registry_lock(path):
        rows = _read_for_write(path)
        now = _now()
        for it in items:
            summary = " ".join(str(it["summary"]).split())
            row = _find(rows, summary)
            reopened = False
            if row is None:
                row = {"key": "gap-" + hashlib.sha1(summary.lower().encode()).hexdigest()[:10],
                       "status": OPEN, "summary": summary, "wordings": [], "summary_keys": [],
                       "first_raised_at": now, "raises": [], "tasks": []}
                rows.append(row)
            elif row.get("status") == FIXED:
                row["status"], row["reopened_at"], reopened = OPEN, now, True
            if summary not in row["wordings"]:
                row["wordings"] = (row["wordings"] + [summary])[-_KEEP_WORDINGS:]
            sk = _summary_key(summary)
            if sk not in row["summary_keys"]:
                row["summary_keys"] = row["summary_keys"] + [sk]
            raise_ = {"task": task_id, "part": str(part_id), "summary": summary}
            if not any(r.get("task") == task_id and r.get("part") == str(part_id)
                       and r.get("summary") == summary for r in row["raises"]):
                row["raises"] = (row["raises"] + [{**raise_, "at": now}])[-_KEEP_RAISES:]
            if task_id not in row["tasks"]:
                row["tasks"] = (row["tasks"] + [task_id])[-_KEEP_RAISES:]
            # each wording keeps its own workaround; the entry shows the one of
            # its first wording, so a brief never pairs a gap with another's
            work = str(it.get("workaround") or "").strip()
            if work:
                row.setdefault("workarounds", {})[sk] = work
            canon = row["summary_keys"][0]
            row["workaround"] = (row.get("workarounds", {}).get(canon)
                                 or row.get("workaround") or work)
            if str(it.get("needed_for") or "").strip() and not row.get("needed_for"):
                row["needed_for"] = str(it["needed_for"]).strip()
            row["last_raised_at"] = now
            out.append({"key": row["key"], "runs": len(row["tasks"]),
                        "status": row["status"], "reopened": reopened})
        _registry_write(path, rows)
    return out


def mark_fixed(key: str, tasks_dir: Path, *, by: str, note: str = "") -> dict:
    """A maintainer's record that the gap is fixed (``note``: where — a commit,
    a release). Nothing is deleted; met again, it reopens."""
    from okuro.orchestrator.owner_questions import _registry_lock, _registry_write

    path = register_path(tasks_dir)
    with _registry_lock(path):
        rows = _read_for_write(path)
        row = next((r for r in rows if r["key"] == key), None)
        if row is None:
            raise KeyError(key)
        row.update({"status": FIXED, "fixed_at": _now(), "fixed_by": by, "fixed_note": note})
        _registry_write(path, rows)
    return row


def rebuild(tasks_dir: Path) -> dict:
    """Link every platform request already on record in every run — the
    register's first fill, and safe to run again (link is idempotent)."""
    from okuro.orchestrator.state import load_task

    seen = linked = 0
    for d in sorted(Path(tasks_dir).iterdir() if Path(tasks_dir).is_dir() else []):
        if not (d / "task.yaml").is_file():
            continue
        try:
            task = load_task(d.name, Path(tasks_dir))
        except Exception as exc:  # noqa: BLE001 — one broken run never stops the fill
            logger.warning("platform gaps: %s unreadable: %r", d.name, exc)
            continue
        for q in task.owner_questions or []:
            p = q.get("platform") if isinstance(q, dict) else None
            if not p:
                continue
            seen += 1
            linked += len(link(d.name, str(q.get("part_id") or ""), [p], tasks_dir))
    return {"requests": seen, "linked": linked, "gaps": len(gaps(tasks_dir))}


def _open_ranked(rows: list[dict]) -> list[dict]:
    """Open gaps, the ones most runs met first, the latest met first among equals."""
    latest = sorted((r for r in rows if r.get("status") == OPEN),
                    key=lambda r: r.get("last_raised_at") or "", reverse=True)
    return sorted(latest, key=lambda r: -len(r.get("tasks") or []))


def brief_lines(tasks_dir: Path, limit: int = BRIEF_LIMIT) -> list[str]:
    """Lines for a subagent brief: the open gaps other runs met, so a step
    that meets one reuses its workaround and files it in the same words."""
    rows = _open_ranked(gaps(tasks_dir))[:limit]
    if not rows:
        return []
    out = ["- Gaps in okuro other runs already met (not fixed yet). If you meet one, use "
           "its workaround and file it in `platform_requests` with the SAME summary:"]
    for r in rows:
        n = len(r.get("tasks") or [])
        out.append(f"  - {_clip(r['summary'], BRIEF_SUMMARY_MAX)} — workaround: "
                   f"{_clip(r.get('workaround') or 'none recorded', BRIEF_WORKAROUND_MAX)}"
                   f" ({n} run{'s' if n != 1 else ''})")
    return out


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _cell(text) -> str:
    return " ".join(str(text or "").split()).replace("|", "/") or "—"


def register_body(rows: list[dict]) -> str:
    if not rows:
        return "No gap in okuro is on record across runs."
    open_rows = _open_ranked(rows)
    fixed = [r for r in rows if r.get("status") == FIXED]
    lines = [f"{len(open_rows)} open, {len(fixed)} fixed. Each row is one gap, however many "
             "runs met it and in whatever words.", "",
             "| Runs | What okuro lacks | Needed for | What runs did instead | First met |",
             "|---:|---|---|---|---|"]
    for r in open_rows:
        tag = " (met again after a fix)" if r.get("reopened_at") else ""
        lines.append(f"| {len(r.get('tasks') or [])} | {_cell(r['summary'])}{tag} | "
                     f"{_cell(r.get('needed_for'))} | {_cell(r.get('workaround'))} | "
                     f"{_cell((r.get('first_raised_at') or '')[:10])} |")
    if fixed:
        lines += ["", "**Fixed**", "", "| Runs | Gap | Fixed | Where |", "|---:|---|---|---|"]
        for r in fixed:
            lines.append(f"| {len(r.get('tasks') or [])} | {_cell(r['summary'])} | "
                         f"{_cell((r.get('fixed_at') or '')[:10])} | {_cell(r.get('fixed_note'))} |")
    return "\n".join(lines)


def refresh_register_doc(tasks_dir: Path) -> Optional[str]:
    """Write the register as one owner document (the new version supersedes
    the last). Never raises: the YAML register is the record that counts."""
    try:
        rows = gaps(tasks_dir)
        from okuro.db import get_db
        from okuro.sense import artifacts as arts

        prev = get_db().fetchone(
            "SELECT id FROM artifacts WHERE created_by = ? AND confidence > 0.1 "
            "ORDER BY created_at DESC LIMIT 1", (REGISTER_AUTHOR,))
        prev_id = (prev.get("id") if isinstance(prev, dict) else prev[0]) if prev else None
        if not rows and not prev_id:
            return None
        n = len([r for r in rows if r.get("status") == OPEN])
        return arts.artifact_write(
            kind="report", title=REGISTER_TITLE, body=register_body(rows),
            summary=f"{n} open gap{'s' if n != 1 else ''} in okuro, counted across runs",
            media_type="text/markdown", audience="user", created_by=REGISTER_AUTHOR,
            supersedes=prev_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("platform gap register document not written: %r", exc)
        return None


__all__ = ["OPEN", "FIXED", "REGISTER_TITLE", "register_path", "gaps", "link",
           "mark_fixed", "rebuild", "brief_lines", "register_body", "refresh_register_doc"]
