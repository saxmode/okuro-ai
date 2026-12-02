# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B8 (X01) — two screens answering the same question: one wins, the
#   other is told. Every owner verb on a task (answer a question, override,
#   retry, resume, continue, restore, approve, cancel) runs under ONE per-task
#   lock; a verb that carries the answer token the screen was showing
#   (X-Okuro-Answer-Token, state.answer_token via the feed) is refused with
#   409 when the run has moved since — "Already answered on another screen"
#   when another answer moved it, "This question changed" when okuro did.
# index: GUARDED paths | AnswerGuardMiddleware | refusal | last answer record
# AGENT_HEADER_END -->
"""One place for the concurrent-answer rule (matrix X01, handover §4f).

Before B8 only the gate resolve checked that its question was still the
current one; override, resume, retry and continue applied whatever state the
run was in when they arrived — a stale screen's click answered the NEXT
question. Callers that send no token (MCP tools, the CLI, the daemon) keep
the old contract; cancel is serialized but never refused as stale (a stop is
always meant).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Callable, Optional

HEADER = b"x-okuro-answer-token"
#: The verbs that answer or revive a run, refused when the screen was stale.
_GUARDED = re.compile(
    r"^/api/tasks/(?P<tid>[^/]+)/(?P<verb>resume|retry|continue|approve|approve-batch"
    r"|override-blocked-review|restore/[^/]+|gates/[^/]+/resolve"
    r"|phases/[^/]+/override-blocked-review|subtasks/[^/]+/timeout-cap-resolve"
    r"|capability-gap/accept|panel|discussion/[^/]+/proceed|cancel)$")
_LAST = ".last_answer.json"


def _now_iso() -> str:
    from okuro.clock import utc_now_naive

    return utc_now_naive().isoformat()


def _current(tasks_dir: Path, tid: str) -> Optional[tuple[str, float]]:
    from okuro.orchestrator.state import answer_token
    from okuro.orchestrator.yamlfast import yload

    p = Path(tasks_dir) / tid / "task.yaml"
    try:
        data = yload(p.read_text()) or {}
        return answer_token(data), p.stat().st_mtime
    except (OSError, ValueError):
        return None


def refusal(tasks_dir: Path, tid: str, seen: str, mtime: float) -> dict:
    """The 409 body: who moved the run, in the feed's words."""
    from datetime import datetime, timezone

    from okuro.orchestrator.api.projection import MESSAGES

    try:
        last = json.loads((Path(tasks_dir) / tid / _LAST).read_text() or "{}")
    except (OSError, ValueError):
        last = {}
    if last.get("token_before") == seen and last.get("at"):
        return {"code": "already_answered",
                "detail": MESSAGES["answer.stale_other_screen"].format(time=str(last["at"])[11:16])}
    at = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%H:%M")
    return {"code": "changed", "detail": MESSAGES["answer.stale_changed"].format(time=at)}


def _record(tasks_dir: Path, tid: str, token_before: str, verb: str) -> None:
    try:
        p = Path(tasks_dir) / tid / _LAST
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"token_before": token_before, "verb": verb, "at": _now_iso()}))
        tmp.replace(p)
    except OSError:
        pass


class AnswerGuardMiddleware:
    """Pure ASGI: serializes a task's owner verbs and refuses a stale one."""

    def __init__(self, app, tasks_dir: Callable[[], Path]):
        self.app = app
        self._tasks_dir = tasks_dir
        self._locks: dict[str, asyncio.Lock] = {}

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "POST":
            return await self.app(scope, receive, send)
        m = _GUARDED.match(scope.get("path") or "")
        if not m:
            return await self.app(scope, receive, send)
        tid, verb = m.group("tid"), m.group("verb").split("/")[0]
        seen = dict(scope.get("headers") or []).get(HEADER, b"").decode(errors="ignore").strip()
        lock = self._locks.setdefault(tid, asyncio.Lock())
        async with lock:
            tasks_dir = Path(self._tasks_dir())
            current = await asyncio.to_thread(_current, tasks_dir, tid)
            if seen and current is not None and seen != current[0] and verb != "cancel":
                body = await asyncio.to_thread(refusal, tasks_dir, tid, seen, current[1])
                payload = json.dumps(body).encode()
                await send({"type": "http.response.start", "status": 409,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(payload)).encode())]})
                await send({"type": "http.response.body", "body": payload})
                return
            status: dict = {}

            async def _send(msg):
                if msg.get("type") == "http.response.start":
                    status["code"] = int(msg.get("status") or 0)
                await send(msg)

            await self.app(scope, receive, _send)
            if current is not None and 200 <= status.get("code", 0) < 300:
                await asyncio.to_thread(_record, tasks_dir, tid, current[0], verb)


__all__ = ["AnswerGuardMiddleware", "HEADER", "refusal"]
