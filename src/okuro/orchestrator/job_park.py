# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PARKED ON JOB — a typed outcome for an AGENT subtask whose next step
#   waits on a background okuro job (a sibling job step, or a job it started).
#   Headless `claude -p` exits when the agent ends its turn, so "I'll wait for
#   job X" used to read as "subagent never wrote an artifact" and burned the
#   retry ladder (task-20261009-103825 / 4.2: 3 attempts in 3 minutes). This
#   module is the one definition of: the explicit signal (the MCP tool
#   subtask_wait_for_job), detection at the dispatcher's no-artifact site, the
#   parked state on the subtask (no retry spent), its release when the job
#   settles, and the prompt lines that state the rule and the resume context.
#   A session that ended on a wait with nothing to park on (ScheduleWakeup /
#   Monitor / run_in_background, no okuro job) keeps the no-artifact failure
#   but names the wait, and its retry brief says how to wait instead.
# index: constants | tool_reply (MCP handler body) | detect / background_wait /
#   ended_waiting_error (dispatcher) | park_cap_of (WP A4) | park / parked /
#   release_settled /
#   wait_seconds (engine) | prompt_rule / wait_corrective / resume_block
#   (dispatcher prompt)
# AGENT_HEADER_END -->
"""Parked-on-job: one cause of the "never wrote an artifact" bucket, typed.

CLASS: an absence-detected failure ("no artifact") whose real cause is a
deliberate, reportable WAIT. Memory 193f3630 names the bucket; this module
gives exactly one of its members a typed outcome with its own policy:

* signal  — the agent calls ``subtask_wait_for_job(job_id, reason)``; the
  call's ``tool_invocations`` row (written by the MCP registry, outside this
  module) IS the durable record. Fallback, labelled heuristic: the agent's
  last words name a still-running job of the same task.
* outcome — ``failure_kind = "parked_on_job"`` from the dispatcher.
* state   — the subtask goes back to ``pending`` with ``parked_on_job`` set;
  ``retries`` is untouched. The scheduler skips it while that field is set.
* release — when the job settles (or the park ceiling passes) the field is
  cleared, ``job_wait_done`` records the outcome, and the next dispatch's
  brief says the job finished and where its result is.
* bounds  — ``MAX_PARKS`` parks per subtask, then the normal retry ladder;
  ``PARK_MAX_S`` per park, because okuro.jobs has no job timeout of its own
  (a requeued job may wait out night skips indefinitely; a lost unit fails
  after LOST_MAX).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: the MCP tool a subagent calls instead of ending its turn to wait
PARK_TOOL = "subtask_wait_for_job"
#: the dispatcher's typed outcome (result["failure_kind"])
FAILURE_KIND = "parked_on_job"
#: parks per subtask before a no-artifact ending is treated as a failure again
MAX_PARKS = 3
#: one park never outlives this; the agent is re-dispatched and told so
PARK_MAX_S = 24 * 3600.0
#: engine poll interval while only parked subtasks remain
POLL_S = 15.0
#: how much of the parked session's final text rides into the next brief
LAST_WORDS_CHARS = 1500
#: okuro.jobs ids are 12 lowercase hex chars (uuid4().hex[:12])
_JOB_ID_RE = re.compile(r"\b[0-9a-f]{12}\b")
#: final assistant messages the heuristic reads
_HEURISTIC_TEXTS = 3
#: most recent tool calls the heuristic reads (attempt 3 of the incident named
#: the job only inside its Monitor command, never in its last words)
_HEURISTIC_TOOL_CALLS = 8
#: host primitives that wait by waking the agent later — a headless `claude -p`
#: session exits when its turn ends, so none of them ever fires
WAIT_TOOLS = ("ScheduleWakeup", "Monitor", "CronCreate")
#: every claude built-in that schedules, watches or manages a later wake-up —
#: none can reach a headless orchestrator subagent, whose session ends with its
#: turn, so no spawn offers them (``with_blocked_tools``; spawn_isolation for
#: the streaming path, dispatcher.build_cli_command for the argv path).
#: MEASURED in claude 2.1.295: ScheduleWakeup, Monitor, Cron{Create,Delete,
#: List}; RemoteTrigger schedules remote routines, which never resume this
#: session either. A subagent waits through PARK_TOOL instead.
HEADLESS_BLOCKED_TOOLS = ("ScheduleWakeup", "Monitor", "CronCreate", "CronDelete",
                          "CronList", "RemoteTrigger")
_DISALLOWED_FLAG = "--disallowedTools"
#: stamped into the no-artifact error of a session that ended waiting on one of
#: them; the retry brief keys on it (wait_corrective)
ENDED_WAITING_MARK = "ended its turn waiting on"


def _settled_states() -> tuple:
    from okuro.jobs.store import SETTLED

    return SETTLED


def _job(job_id: str) -> Optional[dict]:
    """The job row, read-only (no refresh, no launch). None when unknown."""
    if not job_id:
        return None
    try:
        from okuro.jobs import runner as R

        return R.runner().store.get(str(job_id))
    except Exception as exc:  # noqa: BLE001 — store unavailable = unknown job
        logger.warning("job_park: job store read for %s failed: %r", job_id, exc)
        return None


# ---- the MCP tool ------------------------------------------------------------

def tool_reply(job_id: str, reason: str = "", *, task_id: str = "",
               subtask_id: str = "") -> dict:
    """Body of the ``subtask_wait_for_job`` MCP tool. Non-blocking; writes
    nothing (the registry's audit row is the record the dispatcher reads)."""
    job_id = str(job_id or "").strip()
    job = _job(job_id)
    if job is None:
        return {"parked": False, "job_id": job_id,
                "error": (f"no job {job_id!r} in the okuro job store. Check the id "
                          "with `okuro jobs list`; do NOT end your turn on it.")}
    base = {"job_id": job_id, "kind": job.get("kind"), "state": job.get("state"),
            "result_path": job.get("result_path"), "log_path": job.get("log_path")}
    if job.get("state") in _settled_states():
        return {**base, "parked": False,
                "instruction": ("This job has already finished. Do not wait: continue "
                                "your work now with its result.")}
    return {**base, "parked": True, "subtask_id": subtask_id, "task_id": task_id,
            "reason": reason,
            "instruction": (
                "Parked. END YOUR TURN NOW: no sleep or poll loop, no Monitor, no "
                "ScheduleWakeup, no more tool calls. The engine re-dispatches this "
                "subtask when the job settles, WITHOUT spending a retry, and the new "
                "brief names the job's outcome, result and log paths. That session "
                "starts fresh: keep what you need in task-dir files.")}


# ---- detection (dispatcher, no-artifact site) --------------------------------

def _park_call(session_id: str, db_path: Path) -> Optional[dict]:
    """Newest successful ``PARK_TOOL`` call of this session, or None."""
    if not session_id or not Path(db_path).exists():
        return None
    try:
        conn = sqlite3.connect(str(db_path), timeout=2.0)
        try:
            row = conn.execute(
                "SELECT args, COALESCE(executed_at, approved_at) FROM tool_invocations "
                "WHERE session_id = ? AND tool_name = ? AND error IS NULL "
                "ORDER BY datetime(COALESCE(executed_at, approved_at)) DESC, rowid DESC "
                "LIMIT 1",
                (session_id, PARK_TOOL),
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 — best-effort, like the other DB polls
        logger.warning("[session=%s] %s DB poll failed (%r)", session_id, PARK_TOOL, exc)
        return None
    if not row:
        return None
    try:
        args = json.loads(row[0] or "{}")
    except (TypeError, ValueError):
        args = {}
    jid = str((args or {}).get("job_id") or "").strip()
    if not jid:
        return None
    return {"job_id": jid, "reason": str(args.get("reason") or "")[:500], "at": row[1] or ""}


def _finished_since(job: dict, iso: str) -> bool:
    """The job settled at or after ``iso`` (both normalised to SQL UTC)."""
    from okuro.clock import to_sql_utc

    fin, at = to_sql_utc(job.get("finished_at")), to_sql_utc(iso)
    return bool(fin and at and fin >= at)


def _call_text(call: Any) -> str:
    """One recorded tool call (``(name, args)``) as searchable text."""
    name, args = (call if isinstance(call, (tuple, list)) and len(call) == 2 else ("", call))
    try:
        return f"{name} {json.dumps(args, default=str)}"
    except (TypeError, ValueError):
        return f"{name} {args}"


def detect(*, session_id: str, final_texts: list, task_id: str, subtask_id: str,
           db_path: Path, tool_calls: list = ()) -> Optional[dict]:
    """``{"job_id", "source", "reason", "job_state"}`` when a session that ended
    WITHOUT an artifact was parked on a job, else None.

    1. explicit — the session's newest ``subtask_wait_for_job`` call names a
       job that is still unsettled, or that settled after the call (the agent
       was waiting; release is immediate).
    2. heuristic (fallback, labelled) — one of the last assistant messages, or
       one of the last tool calls (``(name, args)``), names an unsettled job
       started for THIS task. Covers an agent that waits the old way
       (ScheduleWakeup / Monitor / background loop) and ends.
    """
    settled = _settled_states()
    call = _park_call(session_id, db_path)
    if call:
        job = _job(call["job_id"])
        if job and (job.get("state") not in settled or _finished_since(job, call["at"])):
            return {"job_id": call["job_id"], "source": "tool", "reason": call["reason"],
                    "job_state": job.get("state")}
    sources = (
        [("final_text_heuristic", t) for t in reversed(
            [t for t in (final_texts or []) if t][-_HEURISTIC_TEXTS:])]
        + [("tool_call_heuristic", _call_text(c)) for c in reversed(
            list(tool_calls or [])[-_HEURISTIC_TOOL_CALLS:])]
    )
    for source, text in sources:
        for jid in dict.fromkeys(_JOB_ID_RE.findall(str(text))):
            job = _job(jid)
            if job and job.get("task_id") == task_id and job.get("state") not in settled:
                return {"job_id": jid, "source": source,
                        "reason": (f"session ended with no artifact, naming running job "
                                   f"{jid} of this task (subtask {job.get('subtask_id')})"),
                        "job_state": job.get("state")}
    return None


def blocked_tools(configured=()) -> list:
    """``configured`` (e.g. stream_isolation.disallowed_tools) plus
    ``HEADLESS_BLOCKED_TOOLS``, in order, without duplicates."""
    return list(dict.fromkeys(
        [str(t).strip() for t in (configured or []) if str(t).strip()]
        + list(HEADLESS_BLOCKED_TOOLS)))


def with_blocked_tools(flags: list) -> list:
    """claude argv ``flags`` with ``HEADLESS_BLOCKED_TOOLS`` merged into ONE
    ``--disallowedTools`` value. The flag is variadic, so a new one goes
    FIRST: the next flag ends its list and the prompt is never read as a
    tool name."""
    flags = list(flags or [])
    if _DISALLOWED_FLAG in flags:
        i = flags.index(_DISALLOWED_FLAG)
        if i + 1 < len(flags) and not str(flags[i + 1]).startswith("-"):
            flags[i + 1] = ",".join(blocked_tools(str(flags[i + 1]).split(",")))
            return flags
        flags.pop(i)
    return [_DISALLOWED_FLAG, ",".join(blocked_tools())] + flags


def background_wait(tool_calls: list) -> Optional[str]:
    """The last wait-that-never-wakes the session started, else None:
    a ``WAIT_TOOLS`` call, or any call with ``run_in_background: true``.
    ``tool_calls`` is ``[(name, args), ...]`` in call order."""
    for name, args in reversed(list(tool_calls or [])):
        if name in WAIT_TOOLS:
            return str(name)
        if isinstance(args, dict) and args.get("run_in_background") is True:
            return f"{name} (run_in_background)"
    return None


def ended_waiting_error(wait: str) -> str:
    """The no-artifact error of a session that ended on ``background_wait``.
    Keeps the bucket marker so every no-artifact consumer still sees one."""
    return (f"subagent never wrote an artifact: it {ENDED_WAITING_MARK} {wait}, "
            "which never wakes a headless session")


# ---- engine state --------------------------------------------------------------

def parked(task: Any) -> list:
    """Pending subtasks of ``task`` that are parked on a job."""
    return [st for ph in (getattr(task, "phases", None) or [])
            for st in (getattr(ph, "subtasks", None) or [])
            if getattr(st, "status", "") == "pending" and getattr(st, "parked_on_job", None)]


def park_cap_of(subtask: Any) -> Optional[int]:
    """WP A4 — how many parks ``subtask`` may take; None = no count cap.

    * the drawn node's ``park_cap`` when it set one (it replaces the default);
    * none while a node with a wall budget and no ``park_cap`` still has
      budget left — its budget is the bound (each park keeps PARK_MAX_S);
    * else ``MAX_PARKS`` — today's cap, for every subtask that sets neither.
    """
    cap = int(getattr(subtask, "park_cap", 0) or 0)
    if cap > 0:
        return cap
    budget = float(getattr(subtask, "wall_budget_s", 0.0) or 0.0)
    if budget > 0:
        used = float((getattr(subtask, "budget_run", None) or {}).get("used_s") or 0.0)
        if used < budget:
            return None
    return MAX_PARKS


def park(task_id: str, subtask: Any, info: dict, last_words: str, tasks_dir: Path) -> bool:
    """Put ``subtask`` back to ``pending`` parked on ``info['job_id']``. Spends
    no retry. False when the park budget is exhausted (``park_cap_of``) or
    ``info`` is empty (the caller then runs the normal failure path)."""
    from okuro.clock import utc_now_naive
    from okuro.orchestrator.state import append_log, update_subtask

    count = int(getattr(subtask, "park_count", 0) or 0)
    cap = park_cap_of(subtask)
    if not (info or {}).get("job_id") or (cap is not None and count >= cap):
        return False
    record = {"job_id": info["job_id"], "source": info.get("source", ""),
              "reason": str(info.get("reason") or "")[:500],
              "since": utc_now_naive().isoformat(),
              "last_words": str(last_words or "")[-LAST_WORDS_CHARS:]}
    update_subtask(task_id, subtask.id, {
        "status": "pending", "parked_on_job": record, "park_count": count + 1,
        "error": "", "started_at": "",
    }, tasks_dir)
    append_log(task_id, {
        "type": "subtask_parked_on_job", "subtask": subtask.id, "job_id": info["job_id"],
        "source": record["source"], "park": count + 1, "max_parks": cap,
        "retries": int(getattr(subtask, "retries", 0) or 0),
    }, tasks_dir)
    return True


def release_settled(task: Any, tasks_dir: Path) -> bool:
    """Unpark every parked subtask whose job settled or whose park passed
    ``PARK_MAX_S``. True when any changed (the caller reloads the task)."""
    from okuro.clock import age_seconds
    from okuro.orchestrator.state import append_log, update_subtask

    changed = False
    for st in parked(task):
        info = dict(st.parked_on_job or {})
        try:
            from okuro.jobs import runner as R

            cond = R.wait_condition(info.get("job_id", ""))
        except Exception as exc:  # noqa: BLE001 — store down: keep waiting
            logger.warning("[%s/%s] park release check failed: %r", task.id, st.id, exc)
            continue
        try:
            age = age_seconds(info.get("since") or "")
        except (TypeError, ValueError):
            age = 0.0
        expired = age > PARK_MAX_S
        if not cond.get("settled") and not expired:
            continue
        state = cond.get("state") or "?"
        done = {"job_id": info.get("job_id"), "settled": bool(cond.get("settled")),
                "state": state if cond.get("settled")
                else f"still {state} after {int(PARK_MAX_S // 3600)} h",
                "exit_code": cond.get("exit_code"), "reason": cond.get("reason"),
                "result_path": cond.get("result_path"), "log_path": cond.get("log_path"),
                "last_words": info.get("last_words", "")}
        update_subtask(task.id, st.id, {"parked_on_job": {}, "job_wait_done": done}, tasks_dir)
        append_log(task.id, {"type": "subtask_unparked", "subtask": st.id,
                             "job_id": info.get("job_id"), "job_state": done["state"],
                             "expired": expired}, tasks_dir)
        changed = True
    return changed


def wait_seconds(task: Any) -> Optional[float]:
    """Poll interval while parked subtasks remain, else None."""
    return POLL_S if parked(task) else None


# ---- prompt ----------------------------------------------------------------------

def prompt_rule(task_id: str, subtask_id: str) -> list:
    """The protocol lines every dispatched subagent reads."""
    return [
        "## Waiting on a background job\n",
        "This session is headless: ending your turn ENDS the session, and "
        "ScheduleWakeup / Monitor / background loops never wake you. If your next "
        "step needs a background okuro job to finish, never end your turn to wait "
        "and never sleep-poll. Call:\n",
        "```python",
        f"mcp__okuro__{PARK_TOOL}(task_id=\"{task_id}\", subtask_id=\"{subtask_id}\", "
        "job_id=\"<job id>\", reason=\"<what you will do with its result>\")",
        "```",
        "then end your turn. The engine re-dispatches you when the job settles, "
        "without spending a retry. Save what you need in task-dir files first.\n",
        "Work of your own that would outlive this turn (a batch, a build, a "
        "download) runs as an okuro job, never as a background process: "
        f"`okuro jobs start <kind> --task-id {task_id} --subtask-id {subtask_id} ...` "
        "(kinds: shell, gpu, test_batch, pull; structured args via "
        "`--args-json @file`), then park on it as above.\n",
    ]


def wait_corrective(error: str, task_id: str, subtask_id: str) -> list:
    """Lines that LEAD the retry brief after a session ended on a background
    wait (``ended_waiting_error``); [] for any other error. Replaces the
    generic "call artifact_write NOW" blocker, which tells an agent that had
    no result yet to report nothing."""
    if ENDED_WAITING_MARK not in str(error or ""):
        return []
    return [
        "# ⛔ BLOCKER — your previous session ended while WAITING\n",
        f"It {str(error).split(ENDED_WAITING_MARK, 1)[1].strip()}. Ending the turn "
        "ended the session; the wait never fired and the work you waited for "
        "never happened. Do not wait that way again:\n",
        "- waiting on a running okuro job → "
        f"`mcp__okuro__{PARK_TOOL}(task_id=\"{task_id}\", subtask_id=\"{subtask_id}\", "
        "job_id=..., reason=...)`, then end your turn;",
        "- long work of your own (batch, build, download) → start it with "
        f"`okuro jobs start <kind> --task-id {task_id} --subtask-id {subtask_id} ...`, "
        "then park on that job the same way;",
        "- short work → run it in the foreground and finish.",
        "Reuse what the previous session left in the task dir; do not redo it.\n",
    ]


def resume_block(subtask: Any) -> list:
    """Lines for a re-dispatch after a park; [] when this is not one."""
    done = getattr(subtask, "job_wait_done", None) or {}
    if not done or getattr(subtask, "parked_on_job", None):
        return []
    lines = ["## Resumed after waiting on a job\n",
             f"Your previous session parked on job `{done.get('job_id')}`. "
             f"It is now **{done.get('state')}**"
             + (f" (exit {done['exit_code']})" if done.get("exit_code") is not None else "")
             + (f": {done['reason']}" if done.get("reason") else "") + "."]
    if done.get("result_path"):
        lines.append(f"- Result: `{done['result_path']}`")
    if done.get("log_path"):
        lines.append(f"- Log: `{done['log_path']}`")
    if done.get("last_words"):
        lines.append("- Your previous session's last words:")
        lines.append("```text")
        lines.append(str(done["last_words"]))
        lines.append("```")
    lines.append("Continue from there; do not redo finished steps.\n")
    return lines


__all__ = ["ENDED_WAITING_MARK", "FAILURE_KIND", "HEADLESS_BLOCKED_TOOLS", "LAST_WORDS_CHARS",
           "MAX_PARKS", "blocked_tools", "with_blocked_tools", "park_cap_of",
           "PARK_MAX_S", "PARK_TOOL", "POLL_S", "WAIT_TOOLS", "background_wait", "detect",
           "ended_waiting_error", "park", "parked", "prompt_rule", "release_settled",
           "resume_block", "tool_reply", "wait_corrective", "wait_seconds"]
