# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The thin relay's ONE time budget — the measured p99 MCP tool-call duration sets the deploy drain's cap for in-flight calls; the stdio shim's hold window for new calls is derived from it.
# index: measured inputs (TOOL_CALL_P99_S, RESTART_MAX_S) | DRAIN_MAX_S | RESTART_S | HOLD_S
# AGENT_HEADER_END -->
"""One budget for a deploy restart under the thin relay.

ONE INPUT, EVERYTHING ELSE DERIVED. :data:`TOOL_CALL_P99_S` — the measured p99
of okuro's MCP tool-call durations — sets :data:`DRAIN_MAX_S`, the longest a
deploy waits for calls already in a handler. :data:`HOLD_S`, the longest the
stdio shim holds a call it could not send, is derived from that cap plus the
measured restart. No number here is chosen to fit another: re-measure, change
the input, and the cap, the shim's hold and the daemon's drain expiry move
together.

THE SEQUENCE A DEPLOY RUNS (:mod:`okuro.system.deploy_drain`):

1. SETTLE — the daemon SERVES. Background work that takes minutes (the
   orchestrator's background tasks, MCP/prism jobs) is awaited under the
   hook's own budget (``--max-wait``, 600 s); a Make job for as long as it
   runs. A call that arrives at second 26 — or 500 — of this phase is
   accepted and runs like any other.
2. DRAIN — the 503 window. ``POST /drain``: every NEW MCP call is answered 503
   before any handler runs; the shim holds and resends it. Calls already in a
   handler get at most :data:`DRAIN_MAX_S`.
3. RESTART — the hook restarts the daemon; the held calls go through to the
   new process.

So the only time a new call is refused is the 503 window plus the restart, and
the shim's hold covers exactly that: ``HOLD_S = DRAIN_MAX_S + RESTART_S``. The
settle phase never refuses anything, however long it runs.

MEASURED INPUTS (2026-10-19, okuro's own telemetry):

* 8,079 okuro tool calls, 2026-10-11 22:46 → 2026-10-18 22:46 UTC
  (``~/.okuro/telemetry/usage.jsonl`` + its 2026-10-18 archive; per-tool
  averages agree with ``tool_performance``): p50 54 ms · p95 4.8 s ·
  **p99 23.1 s** · p99.9 76.9 s · max 495 s. Above p99: long LLM tools
  (critique, corpus_add, note_create), the await_review long-poll, repo_sync's
  tail.
* 85 daemon restarts, journal "Stopping" → uvicorn listening: p50 1.76 s ·
  p95 2.91 s · **max 3.37 s**.
* Replayed against the same 7 days: a deploy at a random instant finds a call
  that outlives the 24 s cap 0.43 % of the time; at the 85 real restarts, 0
  calls were in flight. ~16 deploys a day → about one abandoned call every two
  weeks, named in the deploy log; its client gets the shim's honest "may or may
  not have completed".

Shims never reload their code: one started before a change keeps the hold it
started with until its next ``/mcp reconnect``. Lowering HOLD_S is therefore
safe at once (an old shim holds longer than needed); RAISING it is not until
clients reconnect — the deploy that raises it must say so.

IMPORT RULE: stdlib only (the shim imports this; it is stdlib + httpx).
"""
from __future__ import annotations

import math

#: MEASURED: p99 of okuro MCP tool-call durations, 7 days to 2026-10-18 22:46 UTC.
TOOL_CALL_P99_S: float = 23.1

#: MEASURED: slowest daemon restart (stop -> listening) of 85 in the same 7 days.
RESTART_MAX_S: float = 3.37

#: Room for the hook's own steps between the drain's end and ``systemctl
#: restart`` (a ``systemctl is-active`` check, the restart call itself).
RESTART_MARGIN_S: float = 1.0

#: Longest a deploy waits for MCP calls already inside a handler: the measured
#: p99, rounded up to whole seconds. A call still running after this is
#: abandoned — named in the deploy log — and the restart goes ahead.
DRAIN_MAX_S: float = float(math.ceil(TOOL_CALL_P99_S))

#: Budget for the restart itself: the measured maximum, rounded up, plus margin.
RESTART_S: float = float(math.ceil(RESTART_MAX_S)) + RESTART_MARGIN_S

#: How long the shim holds a call it could not send (503, or connection refused
#: during the restart). DERIVED, never set — the invariant this module exists
#: for is ``HOLD_S >= DRAIN_MAX_S + RESTART_S``. The daemon lifts a drain no
#: restart followed after the same HOLD_S.
HOLD_S: float = DRAIN_MAX_S + RESTART_S
