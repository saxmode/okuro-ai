# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The event predicate of the weekly source watch — when is a
#   research run due, given what the poll found and when one last ran.
# index:
#   imports
#   QUARTERLY_FLOOR_DAYS / TASK_PREFIX / RUN_MARKER
#   def last_research_at
#   def record_research_run
#   def make_event_gate
# AGENT_HEADER_END -->
"""Decision 5 in code: poll weekly, research on an EVENT.

**The shape this replaces.** okuro's other scheduled role job, role-refresh,
runs an LLM every single night whether or not there is anything to say. Five
months of that produced 386 knowledge rows that say "no significant change"
and a handful that say anything else — an agent paid nightly to report that
nothing happened, which it then had to write down somewhere, which is how the
knowledge store filled with receipts.

So this one splits the job in two along the line where the judgement actually
is:

* **the poll is not a judgement.** Fetch nine URLs, hash the bodies, compare
  against the registry, raise the alarms whose conditions are arithmetic. There
  is no model in ``source_poll`` and there is none here. It runs every week,
  cheaply, and its output is stored bodies and ``source_health`` action rows.
* **the research is a judgement**, and it only has material when a body
  changed. So the agent is spawned on that event, plus a quarterly floor so a
  registry that has genuinely not moved in three months still gets looked at by
  something that can notice what a diff cannot.

**Why the floor is a floor and not a second schedule.** A source can be stable
and the WORLD still move — a spec nobody edited can be superseded by one nobody
registered. The floor is the admission that change-detection has a blind spot,
and 90 days is how long we are willing to be blind. It is measured from the
last research run, not from a calendar quarter, so a change-triggered run in
August pushes the floor to November rather than firing again in October.

**ONLY THE PREDICATE IS LEFT (S5, 2026-09-30).** ``run_watch`` and ``main``
called ``roles_structure.run_structure_research``, the dispatch half of the
deleted structural-maintenance engine, and went with it. What stays is the
part that was never duplicated: the rule that decides whether a research run
is due. The replacement flow poses the same question — it is Decision 5, and
Decision 5 did not change because the machine under it did — so the rule is
kept here rather than re-derived in a flow definition.

The weekly ``structure-watch`` recurring definition is DISABLED until that
flow exists. See the comment at the head of
``orchestrator/recurring_defs/structure-watch.yaml``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("okuro.roles.structure_watch")


#: How long the registry may sit unchanged before the researcher runs anyway.
#: Decision 5's quarterly floor.
QUARTERLY_FLOOR_DAYS = 90

#: The task-id prefix past research runs were spawned under, and the marker
#: file written beside each. They used to live in
#: ``orchestrator/api/roles_structure.py`` and moved here when S5 deleted that
#: half — the markers are still on disk, so the floor can still be measured
#: from them, and the replacement flow should keep writing the same two names
#: rather than starting a second history nothing can read backwards.
TASK_PREFIX = "rolestruct"
RUN_MARKER = "structure-run.json"

# THE MARKER IS FOUND BY ITS FILE NAME, NOT BY THE TASK ID (2026-10-05).
# The flow-backed run is spawned by ``recurring.create_recurring_run`` as
# ``task-rec-<ts>-structure-watch``; only the deleted engine used the
# ``task-rolestruct-`` prefix. Globbing the prefix meant no marker the new
# flow wrote could ever be read: measured on the live store that day, the
# newest marker the floor saw was 2026-09-21 (a rolestruct dir), while two
# task-rec-*-structure-watch runs (2026-10-01, 2026-10-05) carried none. The
# floor would have fired on 2026-12-20 and then EVERY week after, whatever the
# owner answered at the gate. ``structure-run.json`` is this flow's file and
# no other writer uses the name, so any task dir carrying it is a research run.


def _tasks_dir() -> Path:
    from okuro.orchestrator.api.main import TASKS_DIR  # type: ignore

    return Path(TASKS_DIR)


def last_research_at(tasks_dir: Path | None = None) -> datetime | None:
    """When a structure-research agent was last dispatched, or None.

    Read from the run markers the dispatch writes beside each task, rather than
    from a column, because the marker is already the record of "what did this
    task go and poll" and adding a second home for the same fact is how the two
    disagree later. The marker's ``started_at`` is written at spawn time, which
    is the event the floor measures from.

    Returns None when nothing is on record — no markers, no task directory, an
    unreadable file. Every one of those means the floor is DUE, which is the
    safe direction to fail: the cost of an unnecessary quarterly run is one
    agent, and the cost of a missed one is a blind spot nobody is watching.
    """
    try:
        tasks_dir = tasks_dir or _tasks_dir()
    except Exception:  # noqa: BLE001 — no orchestrator config is "nothing on record"
        return None

    newest: datetime | None = None
    try:
        candidates = sorted(Path(tasks_dir).glob(f"task-*/{RUN_MARKER}"))
    except Exception:  # noqa: BLE001
        return None

    for marker in candidates:
        if not marker.is_file():
            continue
        try:
            started = json.loads(marker.read_text()).get("started_at")
            stamp = datetime.fromisoformat(str(started))
        except (OSError, ValueError, TypeError):
            continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if newest is None or stamp > newest:
            newest = stamp
    return newest


def record_research_run(task_dir: Path, *, run_id: str,
                        now: datetime | None = None) -> Path:
    """Write the run marker for a research run that is DUE, at the moment it
    is due — the event the quarterly floor measures from.

    Written by ``okuro roles structure poll`` when the gate says spawn, not by
    a later phase of the flow. The flow's decision gate sits in phase 4 and a
    reject (or a Skip, which resolves as reject) is ``effect: stop``: phases
    4-6 never run. A marker written in phase 4 would therefore be missing for
    exactly the runs the owner rejected, and the floor would re-raise a
    rejected plan the very next week instead of a quarter later. Research ran
    either way; the marker records that, not the owner's answer.
    """
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    task_dir = Path(task_dir)
    task_dir.mkdir(parents=True, exist_ok=True)
    marker = task_dir / RUN_MARKER
    tmp = marker.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"run_id": run_id, "started_at": stamp}))
    tmp.replace(marker)
    return marker


def make_event_gate(
    *,
    quarterly_floor_days: int = QUARTERLY_FLOOR_DAYS,
    now: datetime | None = None,
    tasks_dir: Path | None = None,
    force: bool = False,
    never: bool = False,
):
    """Build the ``(summary) -> (spawn, reason)`` predicate.

    The reason string is returned, logged and put in the recurring history, so
    a week with no agent is explained rather than silent. "Nothing spawned" and
    "the scheduler did not run" look identical in a log that only records
    spawns, and one of them is a broken clock.
    """
    now = now or datetime.now(timezone.utc)

    def gate(summary: dict) -> tuple[bool, str]:
        if never:
            return False, "dry run — poll only, spawn suppressed"
        if force:
            return True, "forced"

        changed = list(summary.get("changed") or [])
        if changed:
            return True, f"{len(changed)} source(s) changed: {', '.join(changed)}"

        last = last_research_at(tasks_dir)
        if last is None:
            return True, "quarterly floor: no previous research run on record"

        age = (now - last).days
        if age >= quarterly_floor_days:
            return True, (
                f"quarterly floor: last research run {age} days ago "
                f"(floor {quarterly_floor_days}d)"
            )
        return False, (
            f"no source changed; last research run {age} days ago "
            f"(floor {quarterly_floor_days}d)"
        )

    return gate

