# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Named work in flight in THIS process — the registry a deploy drain reads off /health, and the ASGI tracker that makes every FastAPI BackgroundTask visible in it.
# index: class InFlight | class BackgroundTailMiddleware | BACKGROUND_TASKS
# AGENT_HEADER_END -->
"""What is running right now, by name — so a deploy can wait for it.

A restart kills whatever a process is in the middle of. The deploy drain
(:mod:`okuro.system.deploy_drain`) can only wait for what it can SEE, and a
count is not enough: what it gives up on has to be named in the deploy log.
:class:`InFlight` is that list; each service puts its own on its ``/health``.

THE ORCHESTRATOR'S BACKGROUND TASKS (todo a0eab11b). A FastAPI route that
calls ``background.add_task(...)`` answers 202 at once and runs the task
after the response — inside the same ASGI call. The journal of 2026-10-18
shows what a restart did to one: 03:12:19 uvicorn "Waiting for background
tasks to complete", 03:13:49 systemd "State 'stop-sigterm' timed out.
Killing" — a repo sync, SIGKILLed, and nothing had been able to see it
coming. :class:`BackgroundTailMiddleware` registers the TAIL of every request
— from the final response byte to the return of the ASGI call, which is
exactly the time Starlette spends running that request's background tasks —
under the route's template. Every BackgroundTask on every route is covered the
day it is written, with no registration at the call site.

Names are route TEMPLATES (``POST /api/repos/{repo_id}/sync``), never the
concrete path or a body: the orchestrator's /api/health is public.
"""
from __future__ import annotations

import itertools
import threading
import time
from typing import Any, Callable


class InFlight:
    """Thread-safe registry of named work in progress in this process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._items: dict[int, dict[str, Any]] = {}

    def enter(self, name: str, **detail: Any) -> int:
        """Register ``name`` as started now; returns the token for :meth:`leave`."""
        with self._lock:
            token = next(self._ids)
            self._items[token] = {"name": name, "_started": self._clock(), **detail}
            return token

    def rename(self, token: int, name: str, **detail: Any) -> None:
        """Name an entry once its name is known (a request body read after entry)."""
        with self._lock:
            item = self._items.get(token)
            if item is not None:
                item.update(detail, name=name)

    def leave(self, token: int) -> None:
        """Done. Idempotent: a second leave is a no-op."""
        with self._lock:
            self._items.pop(token, None)

    def count(self) -> int:
        with self._lock:
            return len(self._items)

    def snapshot(self) -> list[dict[str, Any]]:
        """Oldest first: ``{"name", "running_s", **detail}`` per entry."""
        now = self._clock()
        with self._lock:
            items = sorted(self._items.items())
        out = []
        for _token, item in items:
            entry = {k: v for k, v in item.items() if k != "_started"}
            entry["running_s"] = round(now - item["_started"], 1)
            out.append(entry)
        return out


def _route_name(scope: dict) -> str:
    method = scope.get("method") or "?"
    route = scope.get("route")
    template = getattr(route, "path", None) or getattr(route, "path_format", None)
    return f"{method} {template}" if template else f"{method} (unrouted)"


class BackgroundTailMiddleware:
    """Pure ASGI: registers each HTTP request's post-response tail in ``registry``.

    Pure ASGI rather than ``BaseHTTPMiddleware`` on purpose — it must see the
    raw ``http.response.body`` messages to know when the client has its answer,
    and it must not itself buffer or reorder them. Streaming responses (SSE)
    send their final byte only when the stream ends, so an open stream never
    reads as background work; WebSockets are passed through untouched.
    """

    def __init__(self, app: Any, registry: InFlight) -> None:
        self.app = app
        self.registry = registry

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        token: list[int] = []

        async def _send(message: dict) -> None:
            await send(message)
            if (not token and message.get("type") == "http.response.body"
                    and not message.get("more_body", False)):
                token.append(self.registry.enter(_route_name(scope), kind="background"))

        try:
            await self.app(scope, receive, _send)
        finally:
            if token:
                self.registry.leave(token[0])


#: The orchestrator's background tasks (its /api/health ``background_in_flight``).
BACKGROUND_TASKS = InFlight()

#: POST /api/chat answers being made — BOTH of its paths: the persistent claude
#: session and the spawn-per-turn pool. A restart kills either mid-reply (they
#: are children of the orchestrator), so the deploy drain waits for them.
CHAT_TURNS = InFlight()


__all__ = ["InFlight", "BackgroundTailMiddleware", "BACKGROUND_TASKS", "CHAT_TURNS"]
