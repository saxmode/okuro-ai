# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: A durable job started FOR A TASK writes its activity where a
#          dispatched subagent of that subtask writes it: the task's
#          .activity.jsonl, each row tagged subtask_id + role. One seam, so
#          the existing pipeline (EventWatcher tail -> /ws agent_activity,
#          GET /api/tasks/<id>/activity, the activity feed, the live process
#          view) shows a job step exactly like an agent step, also after an
#          API restart (it is on disk). No second stream, no merge at read.
# index: TASK_ENV / SUBTASK_ENV | job_task | task_activity_path | append
# AGENT_HEADER_END -->
"""Job -> task activity (the same file and row shape the dispatcher writes)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

from okuro.clock import utc_now_naive

logger = logging.getLogger(__name__)

#: env the runner sets on a unit started for a task (runner.launch_argv) —
#: job-scoped names, so the unit's own process is never mistaken for a
#: dispatched subagent (OKURO_TASK_ID drives the MCP work identity).
TASK_ENV = "OKURO_JOB_TASK_ID"
SUBTASK_ENV = "OKURO_JOB_SUBTASK_ID"
ACTIVITY_FILE = ".activity.jsonl"


def job_task(args: Optional[dict] = None) -> tuple[str, str]:
    """``(task_id, subtask_id)`` the running unit works for, or ``("", "")``.
    Explicit args win (research documents them), then the runner's env."""
    args = args or {}
    return (str(args.get("task_id") or os.environ.get(TASK_ENV) or ""),
            str(args.get("subtask_id") or os.environ.get(SUBTASK_ENV) or ""))


def _tasks_dir(tasks_dir: Optional[Path]) -> Optional[Path]:
    if tasks_dir is not None:
        return Path(tasks_dir)
    try:
        from okuro.orchestrator.config import load_config

        return Path(load_config().tasks_dir)
    except Exception as exc:  # noqa: BLE001 — activity is never load-bearing
        logger.debug("job activity: no tasks dir (%r)", exc)
        return None


def task_activity_path(task_id: str, tasks_dir: Optional[Path] = None) -> Optional[Path]:
    """The task's ``.activity.jsonl`` — only when the task dir exists (a job
    for a deleted / foreign task keeps its activity in its own workdir)."""
    if not task_id:
        return None
    base = _tasks_dir(tasks_dir)
    if base is None:
        return None
    d = base / task_id
    return d / ACTIVITY_FILE if d.is_dir() else None


def append(task_id: str, subtask_id: str, event: dict, *,
           tasks_dir: Optional[Path] = None, role: str = "job") -> bool:
    """One row into the task's activity file, tagged like the dispatcher's
    ``_tag`` (subtask_id + role, ``ts`` when missing). Never raises."""
    path = task_activity_path(task_id, tasks_dir)
    if path is None:
        return False
    row = dict(event)
    row.setdefault("ts", utc_now_naive().isoformat())
    if subtask_id:
        row.setdefault("subtask_id", subtask_id)
    row.setdefault("role", role)
    from okuro.keyring.redact import redact  # no secret value in activity

    try:
        with open(path, "a") as fh:
            fh.write(json.dumps(redact(row), default=str) + "\n")
        return True
    except OSError as exc:
        logger.debug("job activity append failed for %s: %r", task_id, exc)
        return False


__all__ = ["ACTIVITY_FILE", "SUBTASK_ENV", "TASK_ENV", "append", "job_task",
           "task_activity_path"]
