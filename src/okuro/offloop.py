# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Run a sync-only unit of work from any thread, including one with a running asyncio loop (MCP handlers).
# index: imports | call_off_loop
# AGENT_HEADER_END -->
"""Run a sync-only unit of work from anywhere, including an event-loop thread.

**Why this module exists.** Some sync APIs refuse to run on a thread that has a
running asyncio loop. Playwright's sync API is the one that bit: it raises
"It looks like you are using Playwright Sync API inside the asyncio loop". Every
MCP handler in okuro is ``async def``, so any sync code a handler reaches runs
on a thread with a running loop — since ``okuro.mcp._offload``, the call's OWN
fresh loop on a tool worker thread, not the loop that serves the connection.

Measured 2026-09-22: the prism measure browser composed all 18 cells of a deck
un-measured (``overflow=None``) when ``prism_deck_assemble`` ran in the server,
and measured all 18 when the same build ran as a plain call. The caller caught
the refusal and logged it, so nothing a reader or agent sees said so. The same
shape sat in the illustrator's PNG/WebM render and the redline crops.

**The rule.** A Playwright sync session is thread-bound: the browser, the page
and every call on them must stay on the thread that opened them. So the whole
unit of work — open, use, close — goes through :func:`call_off_loop`, never a
single call inside it. ``tests/test_offloop.py`` re-derives every
``sync_playwright`` use in the package and fails on one that is not accounted
for.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
from typing import Any, Callable, TypeVar

T = TypeVar("T")


def call_off_loop(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Call ``fn(*args, **kwargs)`` where no asyncio loop is running.

    With no loop running on this thread it is a plain call. With one running,
    ``fn`` runs on a fresh worker thread and this thread waits for it — the loop
    stays blocked for that time, exactly as it was while the sync code ran on
    it, so the caller's timing does not change. Inside an MCP handler that loop
    is the call's own (``okuro.mcp._offload``): other calls, from this session
    or any other, are not held — ``tests/mcp/test_dispatch_offload.py``.

    The worker runs in a copy of this thread's context, so ContextVars travel
    (prism's ``collect_warnings`` sink is one). Exceptions propagate unchanged.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn(*args, **kwargs)
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="okuro-offloop"
    ) as pool:
        return pool.submit(ctx.run, fn, *args, **kwargs).result()


__all__ = ["call_off_loop"]
