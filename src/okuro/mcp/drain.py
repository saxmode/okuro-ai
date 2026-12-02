# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The deploy drain of every MCP mount — okuro-daemon's /mcp and /mcp/relay, okuro-orchestrator's /mcp/v1 (each process its own state) — new calls get 503 + Retry-After BEFORE any handler while draining; calls already in a handler are counted by tool name and run to completion.
# index: CALLS / STATE | class DrainState | def refusing | def gated (the ASGI gate; an unknown method is answered -32601 there, okuro.mcp.methods) | def _answer_json | def running_jobs | def gateway_requests | def health_fields | def restart_safe | def _reset_for_tests
# AGENT_HEADER_END -->
"""The daemon half of the deploy drain (thin relay, package P4).

WHY. On SIGTERM the daemon cancels its supervised tasks at once
(``okuro.daemon.__main__._shutdown``), the MCP HTTP server among them, so a
deploy restart cut every tool call that was inside a handler. Under the thin
relay every client's calls run here, 14–28 deploys a day.

THE CONTRACT.

* :func:`gated` wraps both MCP mounts. While :data:`STATE` is draining, every
  new request is answered 503 with ``Retry-After`` and NO handler runs — the
  stdio shim (:mod:`okuro.mcp.relay`) treats 503 as "not sent" and resends it
  until the restarted daemon takes it. A request that passed the gate before
  the drain began is never cut: it runs to completion.
* Every POST (a JSON-RPC call) is counted in :data:`CALLS` from the gate on,
  named by its tool (``tools/call`` → ``params.name``) or method, so the drain
  can wait for it and name it if it gives up. The entry is made BEFORE the
  first await, so there is no instant at which a call has passed the gate and
  the drain still reads zero.
* GET (a notification stream) and DELETE (session end) are not calls: never
  counted, refused while draining like everything else.
* A drain lifts itself after :data:`~okuro.mcp.relay_budget.HOLD_S` — the
  longest any shim holds a call — so a drain whose restart never came cannot
  leave the daemon refusing forever.

``okuro service drain`` (:mod:`okuro.system.deploy_drain`) begins the drain
with ``POST /drain`` and watches ``/health`` (:func:`health_fields`).
"""
from __future__ import annotations

import json
import logging
import math
import time
from collections import deque
from typing import Any, Awaitable, Callable, Optional

from okuro.mcp.methods import method_not_found
from okuro.mcp.relay_budget import DRAIN_MAX_S, HOLD_S, RESTART_S
from okuro.system.inflight import InFlight

log = logging.getLogger("okuro.mcp.drain")

#: Bodies larger than this are forwarded unread for naming (named by method).
_NAME_PARSE_LIMIT = 1 << 20


class DrainState:
    """Whether this daemon refuses new MCP calls, and until when."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: Optional[float] = None
        self._began: Optional[float] = None
        self.refused = 0

    def begin(self) -> dict:
        """Refuse new calls from now for at most :data:`HOLD_S`. Idempotent:
        a second begin while draining keeps the first deadline."""
        now = self._clock()
        if not self.active():
            self._began, self._until, self.refused = now, now + HOLD_S, 0
            log.warning("drain: refusing new MCP calls with 503 for up to %.0f s "
                        "(%.0f s for calls in flight + %.0f s restart)",
                        HOLD_S, DRAIN_MAX_S, RESTART_S)
        return self.snapshot()

    def end(self) -> bool:
        """Serve again. True if a drain was lifted."""
        was = self._until is not None
        if was:
            log.info("drain: lifted after %.1f s, %d call(s) refused",
                     self._clock() - (self._began or self._clock()), self.refused)
        self._until = self._began = None
        return was

    def active(self) -> bool:
        if self._until is None:
            return False
        if self._clock() >= self._until:
            log.warning("drain: no restart came within %.0f s — serving MCP calls "
                        "again (%d refused meanwhile)", HOLD_S, self.refused)
            self._until = self._began = None
            return False
        return True

    def retry_after_s(self) -> int:
        """Whole seconds until this drain lifts — when a retry can succeed."""
        if self._until is None:
            return 1
        return max(1, math.ceil(self._until - self._clock()))

    def snapshot(self) -> dict:
        active = self.active()
        return {
            "draining": active,
            "drain_s_left": round(self._until - self._clock(), 1) if active else None,
            "refused": self.refused,
        }


#: MCP calls inside a handler in this process.
CALLS = InFlight()
#: This process's drain.
STATE = DrainState()

Inner = Callable[[dict, Any, Any], Awaitable[None]]


#: The service that serves a mount — /mcp/v1 lives in okuro-orchestrator.
_SERVICE_OF_MOUNT = {"v1": "okuro-orchestrator"}


async def _refuse(send: Any, mount: str = "") -> None:
    seconds = STATE.retry_after_s()
    service = _SERVICE_OF_MOUNT.get(mount, "okuro-daemon")
    body = json.dumps({
        "error": "draining",
        "detail": (f"{service} is draining for a restart; this call was not "
                   f"started, so nothing ran. Retry after {seconds} s."),
    }).encode()
    await send({"type": "http.response.start", "status": 503, "headers": [
        (b"content-type", b"application/json"),
        (b"retry-after", str(seconds).encode()),
        (b"content-length", str(len(body)).encode()),
    ]})
    await send({"type": "http.response.body", "body": body})


async def _answer_json(send: Any, body: bytes) -> None:
    """A whole JSON-RPC reply, 200 application/json (streamable HTTP lets the
    server answer a single request with plain JSON)."""
    await send({"type": "http.response.start", "status": 200, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]})
    await send({"type": "http.response.body", "body": body})


def refusing() -> Optional[int]:
    """Seconds after which to retry while this process drains, else None — for
    routes that start work a restart would cut (a chat turn), which refuse it
    the way :func:`gated` refuses an MCP call."""
    return STATE.retry_after_s() if STATE.active() else None


def _call_name(body: bytes) -> tuple[str, str]:
    """``(name, method)`` of a JSON-RPC body: the tool for tools/call."""
    if len(body) > _NAME_PARSE_LIMIT:
        return "POST (large body)", "?"
    try:
        message = json.loads(body)
    except ValueError:
        return "POST (unparsed)", "?"
    items = message if isinstance(message, list) else [message]
    names, methods = [], []
    for item in items:
        if not isinstance(item, dict):
            continue
        method = str(item.get("method") or "response")
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        tool = params.get("name") if method == "tools/call" else None
        names.append(str(tool) if tool else method)
        methods.append(method)
    if not names:
        return "POST (empty)", "?"
    return ", ".join(names), ", ".join(dict.fromkeys(methods))


async def _buffered(receive: Any) -> tuple[Any, bytes]:
    """Read the whole request body; return a receive that replays it."""
    pending: deque = deque()
    chunks: list[bytes] = []
    while True:
        message = await receive()
        pending.append(message)
        if message.get("type") != "http.request":
            break  # a disconnect: replayed as-is to the handler
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break

    async def replay() -> dict:
        if pending:
            return pending.popleft()
        return await receive()

    return replay, b"".join(chunks)


async def gated(scope: dict, receive: Any, send: Any, inner: Inner, *, mount: str) -> None:
    """Serve one request through ``inner`` unless this daemon is draining."""
    if scope.get("type") != "http":
        await inner(scope, receive, send)
        return
    if STATE.active():
        STATE.refused += 1
        await _refuse(send, mount)
        return
    if scope.get("method") != "POST":
        await inner(scope, receive, send)
        return
    # Counted BEFORE the first await: the drain can never read zero while a
    # call that already passed the check is still on its way to a handler.
    token = CALLS.enter("POST", mount=mount, method="?")
    try:
        replay, body = await _buffered(receive)
        name, method = _call_name(body)
        CALLS.rename(token, name, method=method)
        # A method no okuro server serves (Claude Code's server/discover probe)
        # is answered -32601 here: the SDK would open a session and answer
        # -32602 (todo d2da5348 class 6, okuro.mcp.methods).
        not_found = method_not_found(body) if len(body) <= _NAME_PARSE_LIMIT else None
        if not_found is not None:
            await _answer_json(send, not_found)
            return
        await inner(scope, replay, send)
    finally:
        CALLS.leave(token)


def running_jobs() -> list[dict]:
    """Background work in THIS process a restart would kill, by name."""
    out: list[dict] = []
    try:
        from okuro.mcp.jobs import get_store

        for job in get_store().running():
            out.append({"name": f"{job['tool']} (job {job['job_id']})",
                        "kind": "mcp job", "running_s": job["elapsed_s"]})
    except Exception:  # noqa: BLE001 — a diagnostic must never take /health down
        log.debug("drain: mcp job registry unreadable", exc_info=True)
    try:
        from okuro.prism import jobs as prism_jobs

        for job in prism_jobs.running():
            out.append({**job, "kind": "prism job"})
    except Exception:  # noqa: BLE001
        log.debug("drain: prism job registry unreadable", exc_info=True)
    return out


def gateway_requests() -> list[dict]:
    """Local-model gateway requests THIS process is answering, by route — only
    an install whose daemon still hosts the gateway has any (option C moved it
    into okuro-gpu). A restart would cut them: the drain waits, and
    :func:`restart_safe` is False while one runs (gotcha af3d2c2c: the drain
    said "done" with an inference in flight)."""
    try:
        from okuro.inference.gateway import in_flight_requests

        return in_flight_requests()
    except Exception:  # noqa: BLE001 — a diagnostic must never take /health down
        log.debug("drain: gateway request registry unreadable", exc_info=True)
        return []


def health_fields() -> dict:
    """The daemon /health keys the deploy drain reads."""
    calls = CALLS.snapshot()
    return {
        "mcp_in_flight": len(calls),
        "mcp_in_flight_calls": calls,
        "mcp_jobs_running": running_jobs(),
        "gateway_in_flight_requests": gateway_requests(),
        "draining": STATE.snapshot(),
    }


def restart_safe(*, sessions: Optional[int], handlers: list, fields: dict) -> bool:
    """Nobody mid-call, nothing mid-run, no request being answered — MCP
    calls, background jobs AND gateway requests. Unknown session count is
    NOT safe."""
    return (sessions == 0 and not handlers and not fields.get("mcp_in_flight")
            and not fields.get("mcp_jobs_running")
            and not fields.get("gateway_in_flight_requests"))


def _reset_for_tests(clock: Optional[Callable[[], float]] = None) -> None:
    global CALLS, STATE
    CALLS = InFlight(clock=clock or time.monotonic)
    STATE = DrainState(clock=clock or time.monotonic)


__all__ = ["CALLS", "STATE", "DrainState", "gated", "gateway_requests", "running_jobs",
           "health_fields", "refusing",
           "restart_safe", "DRAIN_MAX_S", "HOLD_S", "RESTART_S"]
