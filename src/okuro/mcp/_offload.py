# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Run an MCP tool handler off the serving event loop so one long call cannot silence the whole tool surface.
# index: imports | config | _pool | run_handler_off_loop | pool_stats | _reset_for_tests
# AGENT_HEADER_END -->
"""Run one MCP tool handler off the serving event loop.

**Why this module exists.** Every okuro tool handler is ``async def``, but
most of the work inside them is plain synchronous code — a DB read, a
subprocess, a solver, a render. An ``async def`` that never awaits does not
yield, so the serving loop is held for the whole call and NOTHING else on
that connection is answered.

Measured 2026-09-23 against the real stdio server (main 1b788855e), one
client, two calls: a tool that sleeps 20s synchronously took 20.063s, and a
second tool issued at t+3.0s answered at t+20.063s — a latency of 17.060s
for a call that returns in 0.003s when the loop is free. In production the
same shape was one ``prism_deck_author`` holding the loop for 45m32s against
the host's 1800s silence timeout: the host gave up, every later tool in that
session hung its full timeout, and the connection closed.

**What this does.** The handler coroutine is driven by ``asyncio.run`` on a
worker thread, and the serving loop only awaits the thread's result. The loop
stays free to accept, dispatch and answer other calls — including the
progress heartbeat that keeps the host's silence timer alive.

**Fresh loop per call, not one shared worker loop.** A single background loop
would serialise every offloaded tool behind the longest one, which just moves
the outage one layer down. A fresh loop per call is also what makes the
per-call ``asyncio`` objects a handler creates unambiguously its own.

**What must NOT come here.** An ``asyncio`` primitive binds to the first loop
that awaits it and raises on any other, so a handler that awaits state shared
with the serving loop — a module-level ``asyncio.Lock``, a queue held by the
stream registry the daemon's HTTP surface also drives — must keep running on
the serving loop. Those tools are named in ``_registry.SERVING_LOOP_TOOLS``,
with the reason, and ``tests/mcp/test_dispatch_offload.py`` fails when a new
module-level primitive appears in a tool module that is not accounted for.

**sqlite is fine here, by construction.** ``db.sqlite.SQLiteDB`` keeps one
connection per thread in a ``threading.local`` (see its ``conn`` property), so
a worker thread opens its own rather than touching the serving thread's. WAL
plus ``busy_timeout=30000`` covers the concurrency that buys. The cost is one
connection setup the first time the pool uses a given thread; the pool is
bounded and reuses threads, so that is paid at most ``max_workers`` times.

**Cancellation.** If the serving loop's task is cancelled — the client gave up
— the awaiting side raises ``CancelledError`` and the worker thread runs to
completion. That is the behaviour production already had and relied on: the
server finishes the work after the client abandons it, so re-calling the same
tool returns the cached result immediately.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import logging
import os
import threading
from typing import Any, Awaitable, Callable

from mcp.types import TextContent

logger = logging.getLogger(__name__)

Handler = Callable[[str, dict], Awaitable[list[TextContent]]]

# Bounded on purpose. Unbounded, a client could mint one thread per call and
# each new thread opens its own sqlite connection; bounded, a saturated pool
# queues instead — still strictly better than the serving loop stalling,
# because the queue only holds OFFLOADED tools while the loop keeps answering.
DEFAULT_MAX_WORKERS = 16


def _max_workers() -> int:
    raw = os.environ.get("OKURO_MCP_TOOL_WORKERS", "").strip()
    if not raw:
        return DEFAULT_MAX_WORKERS
    try:
        n = int(raw)
    except ValueError:
        logger.warning(
            "OKURO_MCP_TOOL_WORKERS=%r is not an integer — using %d",
            raw, DEFAULT_MAX_WORKERS,
        )
        return DEFAULT_MAX_WORKERS
    return max(1, n)


_pool: concurrent.futures.ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_in_flight = 0
_in_flight_lock = threading.Lock()
_peak_in_flight = 0


def _get_pool() -> concurrent.futures.ThreadPoolExecutor:
    """The process-wide tool worker pool, created on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=_max_workers(),
                    thread_name_prefix="okuro-mcp-tool",
                )
    return _pool


async def run_handler_off_loop(
    handler: Handler, name: str, arguments: dict
) -> Any:
    """Await ``handler(name, arguments)`` without holding the serving loop.

    The coroutine is driven by ``asyncio.run`` on a worker thread, inside a
    copy of the caller's context so ContextVars (session identity, prism's
    warning sink) travel with it. Exceptions propagate to the caller
    unchanged, so ``call_tool_impl``'s error handling is unaffected.
    """
    global _in_flight, _peak_in_flight

    pool = _get_pool()
    ctx = contextvars.copy_context()

    def _drive() -> Any:
        # A fresh loop per call: whatever the handler creates is its own, and
        # no offloaded tool can be stuck behind another one's blocking work.
        return asyncio.run(handler(name, arguments))

    with _in_flight_lock:
        _in_flight += 1
        _peak_in_flight = max(_peak_in_flight, _in_flight)
        saturated = _in_flight > _max_workers()
    if saturated:
        # Not an error — the call still runs, it just waits for a worker. It
        # is worth a line because it is the one way the offload can reproduce
        # a queueing delay, and "where did my latency come from" should be
        # answerable from the log rather than from a bisect.
        logger.warning(
            "MCP tool worker pool saturated (%d in flight, %d workers) — "
            "'%s' is queued",
            _in_flight, _max_workers(), name,
        )
    try:
        fut = pool.submit(ctx.run, _drive)
        return await asyncio.wrap_future(fut)
    finally:
        with _in_flight_lock:
            _in_flight -= 1


def pool_stats() -> dict:
    """Live worker-pool state, for ``mcp_health``."""
    return {
        "max_workers": _max_workers(),
        "in_flight": _in_flight,
        "peak_in_flight": _peak_in_flight,
        "started": _pool is not None,
    }


def _reset_for_tests() -> None:
    """Drop the pool so a test can exercise a different worker count."""
    global _pool, _in_flight, _peak_in_flight
    with _pool_lock:
        if _pool is not None:
            _pool.shutdown(wait=False)
        _pool = None
    with _in_flight_lock:
        _in_flight = 0
        _peak_in_flight = 0


__all__ = ["run_handler_off_loop", "pool_stats"]
