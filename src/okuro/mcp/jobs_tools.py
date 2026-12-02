# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: job_start / job_status / job_result — run ANY okuro tool without holding an MCP request open.
#          job_status / job_result also read a DURABLE job (okuro.jobs — a
#          systemd unit, e.g. a file_ingest the HTTP API started) by its id.
# index: imports | def _text | def get_tools | _durable_view / _durable_result | async def handle_tool
# AGENT_HEADER_END -->
"""Three tools that turn any other tool into a background job.

Generic by construction: they take a tool NAME and dispatch it through the
same ``call_tool_impl`` a direct call uses, so every okuro tool — and every
tool okuro gains later — is covered with no per-tool code. The store and the
reasoning live in :mod:`okuro.mcp.jobs`.

All three MUST run on the serving loop (they are declared in
``_registry.SERVING_LOOP_TOOLS``): a job is an ``asyncio.Task``, and a task
created on a worker thread's throwaway loop dies the instant that call
returns.

A job this process's memory does not hold — a deploy restarted the service that
ran it — is answered from its durable record (okuro.mcp.jobs, ``JobStore.recover``):
its stored result, a safe automatic re-start under the same id, or an explicit
``interrupted`` status with the exact call that re-runs it. Never ``unknown_job``
for an id okuro recorded.

Durable jobs (the ``jobs`` table: file_ingest, corpus_sync, ... started by the
HTTP API or ``okuro jobs``) are a second store with a different life: a row
plus a systemd unit that survives every restart. An id the in-memory store
does not know is looked up there (okuro.jobs.view, off the loop) and answered
in that store's own shape, marked ``durable: true`` — the two id spaces are
both 12 hex characters from uuid4, so a collision is not a practical concern.
"""

import json

from mcp.types import Tool, TextContent

_JOB_TOOL_NAMES = ("job_start", "job_status", "job_result")


def _text(data) -> list[TextContent]:
    if isinstance(data, str):
        return [TextContent(type="text", text=data)]
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


def _durable_view(job_id: str, with_result: bool = False):
    """The durable job's view (okuro.jobs.view) or None. Never raises."""
    try:
        from okuro.jobs.view import job_view

        view = job_view(job_id, with_result=with_result)
    except Exception:  # noqa: BLE001 — no jobs table here, no systemd: not a durable job
        return None
    if view is None:
        return None
    return {"job_id": view["id"], "durable": True, **view}


def _from_record(rec: dict, *, with_result: bool) -> list[TextContent]:
    """Answer from a job's durable record (okuro.mcp.jobs) when the memory no longer holds the job."""
    from okuro.mcp.jobs import DONE, ERROR, INTERRUPTED, blocks_in, retry_hint

    status = rec.get("status")
    base = {"job_id": rec.get("job_id"), "tool": rec.get("tool"), "status": status, "recorded": True}
    if status == INTERRUPTED:
        return _text({**base, "error": rec.get("error"),
                      "note": "okuro restarted while this job ran, and its work did not finish. Run it again with "
                              "the call in `retry` (same arguments); nothing of it was kept.",
                      "retry": retry_hint(rec)})
    if status == ERROR:
        return _text({**base, "error": rec.get("error")})
    if status == DONE:
        if with_result:
            return blocks_in(rec.get("result") or [])
        return _text({**base, "note": "finished before an okuro restart; its result was kept",
                      "next": f"job_result(job_id='{rec.get('job_id')}')"})
    return _text({**base, "note": rec.get("note") or "running"})


def _durable_settled(view: dict) -> bool:
    return view.get("status") in ("done", "failed", "cancelled")


async def _durable_result(job_id: str, wait_s: float):
    import asyncio

    view = await asyncio.to_thread(_durable_view, job_id, True)
    deadline = asyncio.get_running_loop().time() + wait_s
    while view is not None and not _durable_settled(view) \
            and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(1.0)
        view = await asyncio.to_thread(_durable_view, job_id, True)
    if view is not None and not _durable_settled(view):
        view["note"] = "still running — poll job_status or retry with wait_s"
    return view


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="job_start",
            description=(
                "Run ANY okuro tool in the background and get a job_id back "
                "immediately. Use this for work that can take many minutes — "
                "a deck build, a long render, a big index — because the host "
                "puts a hard wall-clock limit on a single tool call and "
                "progress notifications do not extend it. The tool runs with "
                "exactly the same middleware, approval gate and audit row as "
                "a direct call. Then poll job_status and collect with "
                "job_result. Calling the tool directly still works and is "
                "the right choice for anything short."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "tool": {
                        "type": "string",
                        "description": "Name of the okuro tool to run.",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "Arguments for that tool.",
                    },
                },
                "required": ["tool"],
            },
        ),
        Tool(
            name="job_status",
            description=(
                "State of one background job, or the most recent jobs when "
                "called with no job_id. Status is running, done or error. "
                "Also reads a DURABLE job by id (a file ingest, corpus sync or "
                "library discover the web API started — durable: true, with "
                "status, outcome ok|noop|skipped|partial|failed and progress)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                    "limit": {
                        "type": "integer",
                        "description": "With no job_id: how many recent jobs to list (default 20).",
                    },
                },
            },
        ),
        Tool(
            name="job_result",
            description=(
                "Collect a finished job's result — exactly what the tool "
                "would have returned. Pass wait_s to block for up to that "
                "many seconds if it is still running; keep it well under the "
                "host's per-call timeout. A DURABLE job id answers its view "
                "plus its result file (outcome, summary, counts) once settled."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                    "wait_s": {
                        "type": "number",
                        "description": "Seconds to wait for a running job (default 0, max 120).",
                    },
                },
                "required": ["job_id"],
            },
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.mcp import _registry
    from okuro.mcp.jobs import DONE, ERROR, RUNNING, get_store

    store = get_store()

    if name == "job_start":
        tool = arguments.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            return _text({"error": "missing_tool", "detail": "tool must be a name"})
        tool = tool.strip()
        if tool in _JOB_TOOL_NAMES:
            return _text({
                "error": "recursive_job",
                "detail": f"{tool} cannot be run as a job",
            })
        _registry._load_all()
        if tool not in _registry._dispatch:
            return _text({"error": "unknown_tool", "tool": tool})
        args = arguments.get("arguments") or {}
        if not isinstance(args, dict):
            return _text({
                "error": "bad_arguments",
                "detail": "arguments must be an object",
            })

        job, is_new = store.start(tool, args, _registry.call_tool_impl)
        payload = job.summary()
        # Attaching to work already in flight is the WHOLE point after a
        # client timeout — say so, or the caller assumes it started a second
        # 45-minute build and waits for the wrong thing.
        payload["started"] = is_new
        if not is_new:
            payload["note"] = (
                "identical work was already running — attached to it instead "
                "of starting a second one"
            )
        payload["next"] = f"job_status(job_id='{job.id}')"
        return _text(payload)

    if name == "job_status":
        job_id = arguments.get("job_id")
        if not job_id:
            try:
                limit = int(arguments.get("limit") or 20)
            except (TypeError, ValueError):
                limit = 20
            return _text({
                "running": store.running_count(),
                "jobs": store.recent(max(1, limit)),
            })
        job = store.get(str(job_id))
        if job is None:
            job, rec = store.recover(str(job_id), _registry.call_tool_impl)
            if rec is not None:
                return _from_record(rec, with_result=False)
        if job is None:
            import asyncio

            durable = await asyncio.to_thread(_durable_view, str(job_id))
            if durable is not None:
                if _durable_settled(durable):
                    durable["next"] = f"job_result(job_id='{job_id}')"
                return _text(durable)
            return _text({"error": "unknown_job", "job_id": job_id})
        payload = job.summary()
        if job.restarts and job.status == RUNNING:
            payload["note"] = (f"okuro restarted while this job ran; it was safe to repeat, so it was started again "
                               f"(restart {job.restarts})")
        if job.status == DONE:
            payload["next"] = f"job_result(job_id='{job.id}')"
        return _text(payload)

    if name == "job_result":
        job_id = arguments.get("job_id")
        if not job_id:
            return _text({"error": "missing_job_id"})
        try:
            wait_s = float(arguments.get("wait_s") or 0.0)
        except (TypeError, ValueError):
            wait_s = 0.0
        job = store.get(str(job_id))
        if job is None:
            job, rec = store.recover(str(job_id), _registry.call_tool_impl)
            if rec is not None:
                return _from_record(rec, with_result=True)
        if job is None:
            # a durable job answers its view WITH its result file once settled
            durable = await _durable_result(str(job_id), min(max(wait_s, 0.0), 120.0))
            if durable is not None:
                return _text(durable)
            return _text({"error": "unknown_job", "job_id": job_id})
        # Capped: a job_result that waits longer than the host allows
        # reintroduces exactly the held-open request this exists to end.
        await store.wait(job, min(max(wait_s, 0.0), 120.0))

        if job.status == RUNNING:
            payload = job.summary()
            payload["note"] = "still running — poll job_status or retry with wait_s"
            if job.restarts:
                payload["note"] += (f"; okuro restarted while it ran and it was started again (restart "
                                    f"{job.restarts}), because it is safe to repeat")
            return _text(payload)
        if job.status == ERROR:
            return _text({
                "job_id": job.id,
                "tool": job.tool,
                "status": ERROR,
                "elapsed_s": job.elapsed_s,
                "error": job.error,
            })
        # The tool's own blocks, handed back untouched. A job must return what
        # the tool returns, or every caller needs two code paths.
        return list(job.result or [])

    return _text(f"Unknown tool: {name}")
