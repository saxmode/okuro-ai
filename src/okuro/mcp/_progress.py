# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Heartbeat MCP progress notifications while a long tool call runs, so the host never sees pure silence.
# index: imports | config | heartbeat | _loop
# AGENT_HEADER_END -->
"""Tell the client a long tool call is still alive.

A tool that takes 45 minutes sent the host NOTHING for 45 minutes. The
protocol has an answer for that — ``notifications/progress``, addressed to
the ``progressToken`` the client put in the request's ``_meta`` — and okuro
never sent one.

**This is only possible because the handler no longer holds the loop.** A
heartbeat is a coroutine on the serving loop; while a synchronous handler ran
on that loop, it could never be scheduled. See ``okuro.mcp._offload``.

**What it buys, measured against the real host.** Claude Code 2.1.280 passes
``onprogress`` on every ``callTool``, so the SDK does attach a progressToken
and these notifications are received and surfaced. But that build's own
settings text is explicit about the limit:

    "Per-server tool-call timeout in milliseconds. Overrides the
    MCP_TOOL_TIMEOUT environment variable for this server. Hard wall-clock
    limit per call; progress notifications do not extend it."

So a heartbeat makes a long call VISIBLE and resets the client's idle
watchdog; it does not make a call that outlives the hard timeout survive it.
The answer for those is to stop holding the request open at all — see the job
tools in ``okuro.mcp.jobs``.

Silent when there is no token, and silent for anything that finishes inside
the first interval, so a normal fast call emits nothing.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from typing import AsyncIterator

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 15.0


def interval_s() -> float:
    """Seconds between heartbeats. ``<= 0`` disables them entirely."""
    raw = os.environ.get("OKURO_MCP_PROGRESS_INTERVAL_S", "").strip()
    if not raw:
        return DEFAULT_INTERVAL_S
    try:
        return float(raw)
    except ValueError:
        logger.warning(
            "OKURO_MCP_PROGRESS_INTERVAL_S=%r is not a number — using %.1f",
            raw, DEFAULT_INTERVAL_S,
        )
        return DEFAULT_INTERVAL_S


async def _beat(session, token, request_id, tool_name: str, every: float) -> None:
    """Send one notification every ``every`` seconds until cancelled."""
    started = time.monotonic()
    n = 0
    while True:
        try:
            await asyncio.sleep(every)
        except asyncio.CancelledError:
            return
        n += 1
        elapsed = time.monotonic() - started
        try:
            await session.send_progress_notification(
                progress_token=token,
                # No total: the dispatcher cannot know how long a tool will
                # take. Elapsed seconds is a real, monotonically increasing
                # quantity, which is what the field requires.
                progress=round(elapsed, 1),
                total=None,
                message=f"{tool_name} running — {int(elapsed)}s",
                related_request_id=request_id,
            )
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 — a heartbeat never fails a tool call
            logger.debug(
                "progress heartbeat for %s failed (beat %d) — stopping",
                tool_name, n, exc_info=True,
            )
            return


@contextlib.asynccontextmanager
async def heartbeat(server, tool_name: str) -> AsyncIterator[None]:
    """Emit progress notifications for the duration of the block.

    A no-op when the client sent no ``progressToken``, when the request
    context is unavailable (in-process callers have none), or when the
    interval is configured off. Never raises — the tool call is the thing
    that matters, the heartbeat is not.
    """
    task: asyncio.Task | None = None
    every = interval_s()
    if every > 0:
        try:
            ctx = server.request_context
            token = getattr(ctx.meta, "progressToken", None) if ctx.meta else None
            if token is not None:
                task = asyncio.create_task(
                    _beat(ctx.session, token, ctx.request_id, tool_name, every),
                    name=f"okuro-progress-{tool_name}",
                )
        except Exception:  # noqa: BLE001 — no context, no heartbeat, no problem
            task = None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


__all__ = ["heartbeat", "interval_s"]
