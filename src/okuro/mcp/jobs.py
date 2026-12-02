# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Run ANY okuro tool as a background job so a long build never holds an MCP request open.
# index: imports | config | Job | durable record (_record_* / read_record / owner_alive) | JobStore (start, recover) |
#        get_store | _reset_for_tests
# AGENT_HEADER_END -->
"""Any tool, run as a job: start -> status -> result.

**The problem this closes.** Offloading the handler (``okuro.mcp._offload``)
keeps the SESSION alive while a long tool runs, and the progress heartbeat
(``okuro.mcp._progress``) keeps it visible — but the REQUEST is still open for
the whole call, and the host puts a hard ceiling on that. Claude Code
2.1.280's own settings text: "Hard wall-clock limit per call; progress
notifications do not extend it." A 45-minute build cannot be made to fit
under a 30-minute ceiling by any amount of liveness signalling. It has to
stop occupying a request.

**The shape.** ``job_start`` returns a handle in milliseconds and the work
continues on the server; ``job_status`` says whether it is done;
``job_result`` hands back exactly what the tool would have returned. Nothing
here knows about prism, or decks, or any particular tool — it takes a tool
NAME and dispatches it through the same ``call_tool_impl`` every direct call
uses, so the middleware, the approval gate and the audit row are identical
either way. Every tool okuro has, and every tool it gains, is covered on the
day it is registered.

**Existing names keep working.** Calling a tool directly is unchanged. The
job route is a second door, not a replacement.

**Same-work dedup.** A second ``job_start`` for the same tool and the same
arguments while the first is still running returns the SAME handle rather
than starting the work twice. This matters more than it looks: the recorded
production failure ended with the client abandoning a call the server then
finished, and the natural next move — call it again — must not start a
second 45-minute build.

**Why this is not ``okuro.inference.studio_jobs.JOBS``.** That is also an
in-process job registry, and the overlap (id, state, result, error) is real.
They differ on the axis that decides the implementation: ``studio_jobs``
runs a SYNCHRONOUS callable on a daemon thread and deliberately avoids
asyncio tasks — its own note records a "200 but zero bytes" scheduling trap
in preview.py — and its consumer is an SSE stream that replays ordered
ProgressEvents. This one runs a COROUTINE (``call_tool_impl``) on the
serving loop, so a tool declared in ``SERVING_LOOP_TOOLS`` still gets the
loop it needs; routing it through a bare thread would silently break that
guarantee for every jobbed call. It also needs two things studio_jobs does
not have: dedup by work identity, and eviction.

If they ever converge, the merge is "give the shared manager an async mode
and a progress log", not "call the other one" — and studio_jobs' missing
eviction is the first thing to fix in it either way.

**The task is in memory; the RECORD is durable (2026-11-23).** A running job
is an asyncio task, and no task survives the death of its process. But okuro's
MCP stores live in long-lived services that every deploy restarts — okuro-daemon
for relay clients, okuro-orchestrator (/mcp/v1) for every orchestrator subagent
— while the agents that started the jobs live on. Before this, a restart made
the job id unknown: ``job_status`` answered ``unknown_job`` for work that had
been running, and even for work that had FINISHED minutes before the restart
(its result was only in memory). Measured: orchestrator subagents started 172
jobs (repo_sync 160, model_pull 7, prism checks 4, make 1), and the deploy drain
waited only for the daemon's store, never the orchestrator's.

So every job writes a small record (``okuro_home()/mcp-jobs/<id>.json``) when it
starts and when it ends, result included. A lookup the memory cannot answer
reads the record (:meth:`JobStore.recover`):

* finished — the stored result, exactly as the tool returned it;
* running, its process alive — still running there (another okuro service);
* running, its process gone — the restart killed it. A tool that is safe to
  repeat (:func:`restartable`) is started again under the SAME id, at most
  :data:`MAX_RESTARTS` times; any other is answered ``interrupted``, with the
  exact ``job_start`` call that re-runs it. Never a silent unknown.

The deploy drain still waits for running jobs first (``JobStore.running``, in
both services' /health), so most deploys interrupt nothing.

Finished jobs are evicted by age and by count so a long session cannot grow
without bound.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_S = 3600.0
DEFAULT_MAX_FINISHED = 200

RUNNING = "running"
DONE = "done"
ERROR = "error"
#: A job whose process died while it ran (a restart) and that is not restarted.
INTERRUPTED = "interrupted"

#: How many times a restart may re-start the same job before it is reported interrupted.
MAX_RESTARTS = 2
#: Durable records older than this are removed when a store starts.
RECORD_RETENTION_S = 7 * 86400.0
#: Largest result kept in a record; a longer one is cut and says so.
RECORD_RESULT_MAX_CHARS = 2_000_000

#: Tools that are safe to run again after a restart killed them half-way: they converge on the same end state (a
#: sync, a resumable download). Read-tier tools are added by :func:`restartable`. A Make, a deck build or anything
#: that writes something new is NOT here: running it twice doubles the work, so it is reported, never repeated.
RESTARTABLE_TOOLS: frozenset[str] = frozenset({"repo_sync", "model_pull"})


def restartable(tool: str) -> bool:
    """True when re-running ``tool`` after an interruption cannot do harm."""
    if tool in RESTARTABLE_TOOLS:
        return True
    try:
        from okuro.sense.tool_tiers import classify_tool

        return classify_tool(tool) == "read"
    except Exception:  # noqa: BLE001 — unknown = not safe
        return False


def _retention_s() -> float:
    raw = os.environ.get("OKURO_MCP_JOB_RETENTION_S", "").strip()
    try:
        return float(raw) if raw else DEFAULT_RETENTION_S
    except ValueError:
        return DEFAULT_RETENTION_S


def _max_finished() -> int:
    raw = os.environ.get("OKURO_MCP_JOB_MAX_FINISHED", "").strip()
    try:
        return max(1, int(raw)) if raw else DEFAULT_MAX_FINISHED
    except ValueError:
        return DEFAULT_MAX_FINISHED


def work_key(tool: str, arguments: dict) -> str:
    """Identity of a unit of work: the tool plus its arguments.

    Sorted keys and ``default=str`` so two calls that mean the same thing
    hash the same, and an unserialisable argument degrades to its repr rather
    than raising — a dedup miss is recoverable, a crashed job_start is not.
    """
    try:
        blob = json.dumps(arguments or {}, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        blob = repr(arguments)
    return hashlib.sha256(f"{tool}\0{blob}".encode()).hexdigest()[:16]


@dataclass
class Job:
    id: str
    tool: str
    arguments: dict
    key: str
    started_at: float
    status: str = RUNNING
    finished_at: Optional[float] = None
    result: Any = None
    error: Optional[str] = None
    task: Optional[asyncio.Task] = field(default=None, repr=False)
    #: How often a restart has re-started this job (see JobStore.recover).
    restarts: int = 0

    @property
    def elapsed_s(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return round(end - self.started_at, 3)

    def summary(self) -> dict:
        out = {
            "job_id": self.id,
            "tool": self.tool,
            "status": self.status,
            "elapsed_s": self.elapsed_s,
        }
        if self.status == ERROR:
            out["error"] = self.error
        return out


# ----- the durable record ----------------------------------------------------

def _jobs_dir():
    from okuro.db.engine import okuro_home

    return okuro_home() / "mcp-jobs"


def _proc_start_ticks(pid: int) -> Optional[int]:
    """Field 22 of /proc/<pid>/stat: when the process started. A reused pid has a different value."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _owner() -> dict:
    import socket

    pid = os.getpid()
    return {"host": socket.gethostname(), "pid": pid, "start_ticks": _proc_start_ticks(pid)}


def owner_alive(owner: Optional[dict]) -> bool:
    """True while the process that ran a job is still the same live process on this host."""
    import socket

    if not isinstance(owner, dict) or owner.get("host") != socket.gethostname():
        return False
    pid = owner.get("pid")
    if not isinstance(pid, int):
        return False
    ticks = _proc_start_ticks(pid)
    return ticks is not None and ticks == owner.get("start_ticks")


def _blocks_out(result: Any) -> list[dict]:
    blocks = []
    for c in list(result or []):
        try:
            blocks.append(c.model_dump(mode="json"))
        except Exception:  # noqa: BLE001
            blocks.append({"type": "text", "text": str(c)})
    text_len = sum(len(b.get("text") or "") for b in blocks)
    if text_len > RECORD_RESULT_MAX_CHARS:
        kept = json.dumps(blocks)[:RECORD_RESULT_MAX_CHARS]
        blocks = [{"type": "text", "text": kept + f"\n[okuro: result cut at {RECORD_RESULT_MAX_CHARS} chars in the "
                                                  "job record]"}]
    return blocks


def blocks_in(blocks: list) -> list:
    """The stored blocks back as MCP content objects."""
    from mcp import types as T

    by_type = {"text": T.TextContent, "image": T.ImageContent, "resource": T.EmbeddedResource}
    out = []
    for b in blocks or []:
        cls = by_type.get((b or {}).get("type"), T.TextContent)
        try:
            out.append(cls.model_validate(b))
        except Exception:  # noqa: BLE001
            out.append(T.TextContent(type="text", text=json.dumps(b, default=str)))
    return out


def _write_record(job: "Job", *, status: Optional[str] = None, extra: Optional[dict] = None) -> None:
    """Write a job's record atomically. Never raises: the record is a recovery aid, never a reason to fail a job."""
    try:
        d = _jobs_dir()
        d.mkdir(parents=True, exist_ok=True)
        rec = {
            "job_id": job.id, "tool": job.tool, "arguments": job.arguments, "work_key": job.key,
            "status": status or job.status, "error": job.error, "restarts": job.restarts,
            "owner": _owner(), "started_at": time.time() - job.elapsed_s, "updated_at": time.time(),
        }
        if job.status != RUNNING and job.result is not None:
            rec["result"] = _blocks_out(job.result)
            rec["is_error"] = bool(getattr(job.result, "is_error", False))
        if extra:
            rec.update(extra)
        tmp = d / f".{job.id}.tmp"
        tmp.write_text(json.dumps(rec, default=str))
        os.replace(tmp, d / f"{job.id}.json")
    except Exception:  # noqa: BLE001
        logger.warning("job %s: record write failed", job.id, exc_info=True)


def read_record(job_id: str) -> Optional[dict]:
    """A job's durable record, or None (unknown id, unreadable, or not a job id)."""
    if not isinstance(job_id, str) or not job_id.isalnum() or len(job_id) > 64:
        return None
    try:
        return json.loads((_jobs_dir() / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        return None


def _mark_record(job_id: str, **fields: Any) -> Optional[dict]:
    rec = read_record(job_id)
    if rec is None:
        return None
    rec.update(fields, updated_at=time.time())
    try:
        tmp = _jobs_dir() / f".{job_id}.tmp"
        tmp.write_text(json.dumps(rec, default=str))
        os.replace(tmp, _jobs_dir() / f"{job_id}.json")
    except OSError:
        logger.warning("job %s: record update failed", job_id, exc_info=True)
    return rec


def _purge_old_records() -> None:
    from okuro.fsutil import data_entries

    try:
        cutoff = time.time() - RECORD_RETENTION_S
        # never a dotfile (a cortex sidecar, a job's own .tmp) — the shared rule
        for f in data_entries(_jobs_dir(), suffixes=(".json",)):
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def retry_hint(rec: dict) -> dict:
    """The exact call that runs an interrupted job again."""
    return {"tool": "job_start", "arguments": {"tool": rec.get("tool"), "arguments": rec.get("arguments") or {}}}


class JobStore:
    """Process-wide registry of background tool calls."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._by_key: dict[str, str] = {}  # work_key -> job_id, running only
        _purge_old_records()

    # ----- lifecycle -------------------------------------------------------

    def start(
        self,
        tool: str,
        arguments: dict,
        runner: Callable[[str, dict], Awaitable[Any]],
        *,
        job_id: Optional[str] = None,
        restarts: int = 0,
    ) -> tuple[Job, bool]:
        """Begin ``tool`` in the background. Returns ``(job, is_new)``.

        MUST be called from the serving loop: the job is an ``asyncio.Task``
        on the loop that calls it, and a task created on a worker thread's
        throwaway loop would be destroyed the moment that call returned.
        """
        self._evict()
        key = work_key(tool, arguments)
        existing_id = self._by_key.get(key)
        if existing_id:
            existing = self._jobs.get(existing_id)
            if existing is not None and existing.status == RUNNING:
                return existing, False
            self._by_key.pop(key, None)

        job = Job(
            id=job_id or uuid.uuid4().hex[:12],
            tool=tool,
            arguments=arguments,
            key=key,
            started_at=time.monotonic(),
            restarts=restarts,
        )
        self._jobs[job.id] = job
        self._by_key[key] = job.id
        _write_record(job)

        cancelled = [False]

        async def _run() -> None:
            try:
                job.result = await runner(tool, arguments)
                job.status = ERROR if getattr(job.result, "is_error", False) else DONE
                if job.status == ERROR:
                    try:
                        job.error = job.result[0].text
                    except Exception:  # noqa: BLE001
                        job.error = "tool reported an error"
            except asyncio.CancelledError:
                job.status = ERROR
                job.error = "job cancelled"
                # No tool cancels a job; a cancel is the serving loop shutting down — a restart. The RECORD keeps
                # saying running, so the next process recovers it (restart or 'interrupted'), never "error".
                cancelled[0] = True
                raise
            except Exception as exc:  # noqa: BLE001 — the job RECORDS failures
                job.status = ERROR
                job.error = f"{type(exc).__name__}: {exc}"
                logger.exception("job %s (%s) failed", job.id, tool)
            finally:
                job.finished_at = time.monotonic()
                job.task = None
                if cancelled[0]:
                    _write_record(job, status=RUNNING, extra={"cancelled_at": time.time(), "error": None})
                else:
                    _write_record(job)
                # Only a RUNNING job answers the dedup lookup; once it is
                # finished, the next caller wants fresh work, not this result.
                if self._by_key.get(key) == job.id:
                    self._by_key.pop(key, None)

        job.task = asyncio.create_task(_run(), name=f"okuro-job-{job.id}-{tool}")
        return job, True

    def recover(
        self, job_id: str, runner: Callable[[str, dict], Awaitable[Any]],
    ) -> tuple[Optional[Job], Optional[dict]]:
        """Answer a job id this process's memory does not hold, from its durable record.

        Returns ``(job, None)`` when the job runs here again (a safe restart), ``(None, record)`` when the record
        itself is the answer (finished, interrupted, or running in another live process), ``(None, None)`` for an
        id okuro never recorded. MUST be called from the serving loop, like :meth:`start`.
        """
        rec = read_record(job_id)
        if rec is None:
            return None, None
        if rec.get("status") != RUNNING:
            return None, rec
        if owner_alive(rec.get("owner")):
            return None, {**rec, "note": "running in another okuro process; poll this id again"}
        restarts = int(rec.get("restarts") or 0)
        tool, arguments = rec.get("tool") or "", rec.get("arguments") or {}
        if restartable(tool) and restarts < MAX_RESTARTS:
            job, _ = self.start(tool, arguments, runner, job_id=job_id, restarts=restarts + 1)
            return job, None
        why = ("an okuro restart stopped it before it finished; it is not safe to repeat on its own"
               if not restartable(tool) else f"an okuro restart stopped it {restarts + 1} times")
        return None, _mark_record(job_id, status=INTERRUPTED, error=f"interrupted: {why}") or rec

    # ----- reads -----------------------------------------------------------

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def recent(self, limit: int = 20) -> list[dict]:
        jobs = sorted(self._jobs.values(), key=lambda j: j.started_at, reverse=True)
        return [j.summary() for j in jobs[:limit]]

    def running_count(self) -> int:
        return sum(1 for j in self._jobs.values() if j.status == RUNNING)

    def running(self) -> list[dict]:
        """Summaries of the jobs still running — what a restart would kill,
        named for the deploy drain (okuro.mcp.drain.running_jobs)."""
        return [j.summary() for j in list(self._jobs.values()) if j.status == RUNNING]

    async def wait(self, job: Job, timeout_s: float) -> None:
        """Wait up to ``timeout_s`` for ``job`` to finish. Never raises."""
        if job.status != RUNNING or job.task is None or timeout_s <= 0:
            return
        await asyncio.wait({job.task}, timeout=timeout_s)

    # ----- housekeeping ----------------------------------------------------

    def _evict(self) -> None:
        """Drop finished jobs past the retention window, then past the cap."""
        now = time.monotonic()
        keep_for = _retention_s()
        for job_id, job in list(self._jobs.items()):
            if (
                job.status != RUNNING
                and job.finished_at is not None
                and now - job.finished_at > keep_for
            ):
                self._jobs.pop(job_id, None)

        finished = [j for j in self._jobs.values() if j.status != RUNNING]
        over = len(finished) - _max_finished()
        if over > 0:
            finished.sort(key=lambda j: j.finished_at or 0.0)
            for job in finished[:over]:
                self._jobs.pop(job.id, None)


_store: JobStore | None = None


def get_store() -> JobStore:
    global _store
    if _store is None:
        _store = JobStore()
    return _store


def _reset_for_tests() -> None:
    global _store
    _store = None


__all__ = ["Job", "JobStore", "get_store", "work_key", "restartable", "read_record", "retry_hint", "blocks_in",
           "owner_alive", "RUNNING", "DONE", "ERROR", "INTERRUPTED", "MAX_RESTARTS", "RESTARTABLE_TOOLS"]
