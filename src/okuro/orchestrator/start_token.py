# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE correlation token between a user's "start" click and the
#   task it creates (owner rule 2026-10-04: "starting task" at the click, the
#   SAME toast turns into "task started"). The browser sends a start id in the
#   `X-Okuro-Start-Id` header; StartIdMiddleware binds it for the request;
#   spawn_orchestrator writes it to `<task>/.start_id` before the engine runs;
#   the task_started frame carries it back. A start with no click (onboarding
#   consumer) binds its own token — the request id the click got back.
# index: HEADER | START_FILE | clean | current | bound | write_for_new_task | read |
#   StartIdMiddleware
# AGENT_HEADER_END -->
"""Start-id correlation token.

Why a header and a context variable, not a body field per endpoint: every
start path (``POST /api/tasks``, ``/api/workflows/{id}/run``, a suggestion
spawn, a todo solve, …) ends in ``spawn_orchestrator``. Binding the token once
per request and reading it at that one funnel carries it through every path
that exists today and every one added later — no endpoint learns about it.

Why a file in the task dir, not an engine argument or env var: the API process
writes it before the engine exists, and the API process is also the one that
builds the ``task_started`` frame. Nothing crosses the process boundary, and a
respawned engine cannot lose it.
"""

from __future__ import annotations

import contextlib
import re
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Optional

HEADER = "x-okuro-start-id"
START_FILE = ".start_id"

_VALID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_current: ContextVar[Optional[str]] = ContextVar("okuro_start_id", default=None)


def clean(value: object) -> Optional[str]:
    """The token, or None when absent or not a plain id (never trusted raw:
    it becomes a file's content and a frame field)."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _VALID.match(value) else None


def current() -> Optional[str]:
    """The start id bound to this request / this start, if any."""
    return _current.get()


@contextlib.contextmanager
def bound(start_id: Optional[str]) -> Iterator[None]:
    """Bind ``start_id`` for the duration of a start made outside a request
    (the onboarding consumer binds the request id it is starting)."""
    tok = _current.set(clean(start_id))
    try:
        yield
    finally:
        _current.reset(tok)


def write_for_new_task(task_dir: Path) -> Optional[str]:
    """Record the bound start id for a task that does not exist yet.

    Only a NEW task takes a token: when ``task.yaml`` is already there the
    spawn is a resume / continue / retry, which starts nothing new."""
    sid = current()
    if not sid:
        return None
    task_dir = Path(task_dir)
    if (task_dir / "task.yaml").exists():
        return None
    try:
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / START_FILE).write_text(sid)
    except OSError:
        return None
    return sid


def read(task_dir: Path) -> Optional[str]:
    try:
        return clean((Path(task_dir) / START_FILE).read_text())
    except OSError:
        return None


class StartIdMiddleware:
    """Pure ASGI: bind the request's ``X-Okuro-Start-Id`` (if valid) for the
    request. Pure ASGI rather than BaseHTTPMiddleware so the value is set in
    the context every inner layer and threadpool endpoint copies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        sid = None
        for name, value in scope.get("headers") or ():
            if name == HEADER.encode():
                sid = clean(value.decode("latin-1"))
                break
        if sid is None:
            return await self.app(scope, receive, send)
        tok = _current.set(sid)
        try:
            return await self.app(scope, receive, send)
        finally:
            _current.reset(tok)


__all__ = ["HEADER", "START_FILE", "clean", "current", "bound", "write_for_new_task",
           "read", "StartIdMiddleware"]
