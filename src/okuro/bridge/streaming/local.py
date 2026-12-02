# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: LocalStreamAdapter — an inline streaming session over an activated
#          local model: the agent loop (bridge/local_agent.py) behind the same
#          adapter protocol the claude/codex/antigravity adapters speak.
# index:
#   imports
#   class LocalStreamAdapter
#     start / send_input / cancel / aclose / stream / poll_events
#     status / started_at / ended_at / last_event_at / seq / wait_terminal
#     _worker / _run_turn / _open_surface / _emit / _maybe_resync / _resync_seq
# AGENT_HEADER_END -->
"""Local-model streaming adapter.

Same public protocol as :class:`~okuro.bridge.streaming.claude.ClaudeStreamAdapter`
(``start`` / ``send_input`` / ``cancel`` / ``aclose`` / ``stream`` /
``poll_events`` / ``on_event`` and the status properties), so the registry, the
SSE route, the transcript replay and the approval flow treat it exactly like
the CLI adapters. What differs is what sits behind it: no subprocess — an
in-process agent loop that calls okuro's loopback gateway for the model and
okuro's per-session HTTP MCP mount for the tools.

LONG-LIVED, LIKE CLAUDE. The conversation (system + every turn) lives on the
adapter, so each ``send_input`` is one more turn with full history; the session
stays ``running`` between turns until cancelled, and each turn ends with the
shared turn marker (``claude.turn_end_event``). ``single_turn=True`` (the
``local_agent_run`` path) finishes the session ``done`` after the first turn.

THE GATE IS THE SERVER'S. Tool calls go to ``mcp_endpoint_url`` with
``mcp_bearer_token`` — the same per-session bearer the registry mints for every
provider — so the orchestrator's dispatcher resolves the tier, consults the
approval gate (``tool_approval_required`` → ``bridge_stream_approve`` /
``POST /api/sessions/{id}/approve``) and writes ``tool_invocations``. The gate's
events reach this session's transcript and bus through the registry's gate
listener, exactly as for claude.

SEQ COMES FROM THE REGISTRY. Gate events are appended to the same transcript
while an MCP call is in flight (a tool call — and the bootstrap on connect), so
two independent counters would collide and the SSE route's replay de-dupe would
drop one of the pair (measured in the e2e test: the bootstrap's gate event and
the first ``usage`` both got seq 2). The registry now hands every adapter one
allocator per session (``set_seq_allocator``) and draws gate events from it too,
so one monotonic line covers both. The transcript-tail resync below is the
earlier per-instance workaround, kept only for standalone use of this adapter.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional
from okuro.keyring.redact import redact_event

from .announce import AdapterAnnouncementFilter, AnnouncementPolicy
from .claude import LIVE_ONLY_EVENT_TYPES, UNIFIED_EVENT_TYPES, turn_end_event

logger = logging.getLogger(__name__)

_TERMINAL = frozenset({"done", "cancelled", "error"})
_TAIL_BYTES = 64 * 1024


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class LocalStreamAdapter:
    """Agent loop on a local model, exposed as a streaming session."""

    provider = "local"

    #: Native in a CHAT (interactive) session on top of the loop's core. The
    #: chat prompt tells every assistant "call ui_point" to show the user
    #: where something is (co-presence); off the native list a local model
    #: could reach it only through okuro_tool_search + okuro_tool_call.
    #: MEASURED on the panel (2026-11-05, Local Quick = qwen2.5-7b): without
    #: it the model printed the target id; with it, it printed
    #: "ui_point ui:notes.new" — names the tool, still does not call it, so
    #: for that model the limit is the model. Not yet measured on a
    #: tool-capable local model (the GPUs were full). One small schema;
    #: unattended runs (local_agent_run) have nobody to point at. ui_manual
    #: rides along: the chat prompt sends "where / how do I" questions to it
    #: first, and its answer is the `point` ui_point takes.
    CHAT_NATIVE_TOOLS: tuple[str, ...] = ("ui_point", "ui_walk", "ui_manual", "ui_guide")

    def __init__(
        self,
        *,
        session_id: str,
        model: str = "standard",
        system_prompt: Optional[str] = None,
        transcript_path: Path,
        mcp_endpoint_url: Optional[str] = None,
        mcp_bearer_token: Optional[str] = None,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        gateway_url: Optional[str] = None,
        client: Any = None,
        surface_factory: Optional[Callable[["LocalStreamAdapter"], Any]] = None,
        max_steps: Optional[int] = None,
        single_turn: bool = False,
        interactive: bool = True,
        loop_config: Any = None,
        terminate_grace_sec: float = 2.0,
    ) -> None:
        from okuro.bridge.local_agent import DEFAULT_MAX_STEPS, GatewayClient, LoopConfig

        self.session_id = session_id
        self.model = model or "standard"
        self.system_prompt = system_prompt
        self.transcript_path = Path(transcript_path)
        self.mcp_endpoint_url = mcp_endpoint_url
        self.mcp_bearer_token = mcp_bearer_token
        self.cwd = cwd  # accepted for protocol parity; the loop has no filesystem of its own
        self._extra_env = dict(env or {})
        self.client = client or GatewayClient(gateway_url)
        self._surface_factory = surface_factory
        self.single_turn = single_turn
        self.interactive = interactive
        self.config = loop_config or LoopConfig(model=self.model)
        self.config.model = self.model
        if max_steps is not None:
            self.config.max_steps = int(max_steps)
        elif not getattr(self.config, "max_steps", None):
            self.config.max_steps = DEFAULT_MAX_STEPS
        self._grace = terminate_grace_sec

        self._seq = 0
        # Set by the registry (set_seq_allocator). None = standalone use.
        self._seq_allocator: Optional[Callable[[], int]] = None
        # ONE ANNOUNCER PER CALL. The loop has no MCP client of its own —
        # it calls okuro's tools by their real names over the session
        # bearer — so there is no ``mcp__…__`` prefix to match; what marks
        # a routed call is the ``mcp_server`` the surface stamps on it.
        # Only the loop's own tool-search meta tool and an unroutable call
        # stay this adapter's to announce.
        #
        # Inert unless the loop really is talking to okuro's mount: no
        # endpoint means no tools, and a caller-supplied ``surface_factory``
        # means the caller owns the routing, so okuro's dispatcher is not
        # in the path and nothing over there will announce anything.
        from okuro.bridge.local_tools import META_SEARCH

        self._announce_filter = AdapterAnnouncementFilter(
            AnnouncementPolicy(
                bare_names_are_okuro=(
                    surface_factory is None
                    and bool(mcp_endpoint_url and mcp_bearer_token)
                ),
                local_only_tools=frozenset({META_SEARCH}),
            )
        )
        self._status = "running"
        self._started_at: Optional[str] = None
        self._ended_at: Optional[str] = None
        self._last_event_at: Optional[str] = None
        self._callbacks: list[Any] = []
        self._queue: "asyncio.Queue[Optional[dict]]" = asyncio.Queue()
        self._transcript_lock = asyncio.Lock()
        self._pending: list[str] = []
        self._worker_task: Optional[asyncio.Task] = None
        self._cancel_evt = asyncio.Event()
        self._terminal = threading.Event()
        self._closed = False
        self._started = False
        self._known_size = 0  # transcript size after OUR last write

        self.surface: Any = None
        self.info: Optional[dict] = None
        self.messages: list[dict] = []
        self.last_result: Any = None
        self.last_error: Optional[str] = None
        self.thread_id: Optional[str] = None  # registry reads it; local has none

    # -- lifecycle ------------------------------------------------------------

    async def start(self) -> None:
        if self._started:
            raise RuntimeError(f"LocalStreamAdapter for {self.session_id!r} already started")
        self._started = True
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.transcript_path.exists():
            self.transcript_path.touch(mode=0o600)
        self._started_at = _iso_now()
        self._last_event_at = self._started_at
        await self._emit({
            "type": "status", "state": "running",
            "detail": {"provider": "local", "model": self.model,
                       "gateway": getattr(self.client, "base_url", None),
                       "mcp_endpoint": self.mcp_endpoint_url,
                       "mode": "interactive" if self.interactive else "unattended"},
        })

    async def send_input(
        self,
        message: str,
        preamble: Optional[str] = None,
        client_id: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> None:
        """Queue one user turn. Returns at once; the turn streams as events.
        ``preamble`` (the chat side panel's view block) reaches the model
        ahead of ``message`` but never the ``user_echo``: the transcript
        shows what the user typed, not what okuro added.
        ``client_id`` (the sending browser's bubble id) rides the
        ``user_echo`` so that bubble is adopted, not drawn twice.
        ``origin`` ("guide": okuro's report on a guide the user just followed,
        shell/chat/guide.ts) rides the ``user_echo`` too, so the page shows it
        as okuro's note — never as words the user typed.
        """
        if not self._started:
            raise RuntimeError("send_input before start()")
        if self._status in _TERMINAL:
            raise RuntimeError(f"session {self.session_id!r} is terminal ({self._status})")
        await self._emit({"type": "user_echo",
                          "text": message,
                          **({"client_id": client_id} if client_id else {}),
                          **({"origin": origin} if origin else {})})
        self._pending.append(f"{preamble}\n\n{message}" if preamble else message)
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(
                self._worker(), name=f"local-{self.session_id}-turns")

    async def cancel(self) -> None:
        """Stop the running turn (if any) and end the session. Idempotent.

        A session that already finished (``single_turn`` done) keeps its
        status — cancel then only releases the MCP connection.
        """
        if self._closed:
            return
        self._closed = True
        self._cancel_evt.set()
        task = self._worker_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._grace)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        # Decided AFTER the worker stopped: a turn that finished while we
        # waited has already set its own terminal status.
        changed = self._status not in _TERMINAL
        await self._close_surface()
        # Pending approvals for this session are released now, not at the
        # 300 s timeout. Only effective when the gate lives in this process
        # (inline sessions run in the orchestrator, which hosts /mcp/v1).
        with contextlib.suppress(Exception):
            from okuro.sense.approval_gate import get_gate

            get_gate().reset_session(self.session_id)
        if changed:
            await self._emit({"type": "status", "state": "cancelled",
                              "detail": {"reason": "cancel-requested"}})
        await self._queue.put(None)
        self._terminal.set()

    async def aclose(self) -> None:
        await self.cancel()

    # -- streaming surface ------------------------------------------------------

    async def stream(self) -> AsyncIterator[dict]:
        while True:
            evt = await self._queue.get()
            if evt is None:
                return
            yield evt

    def poll_events(self, since_seq: int = 0) -> list[dict]:
        if not self.transcript_path.exists():
            return []
        out: list[dict] = []
        for line in self.transcript_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(evt, dict) and evt.get("type") in UNIFIED_EVENT_TYPES \
                    and int(evt.get("seq", -1)) >= since_seq:
                out.append(evt)
        out.sort(key=lambda e: int(e.get("seq", 0)))
        return out

    def set_seq_allocator(self, allocator: Callable[[], int]) -> None:
        """Take sequence numbers from the registry's session-wide allocator.

        With it installed the transcript-tail resync below never runs: the
        gate's events are drawn from the same allocator, so nothing can
        reuse a number this adapter already spent.
        """
        self._seq_allocator = allocator

    def on_event(self, callback: Any) -> None:
        self._callbacks.append(callback)

    def wait_terminal(self, timeout: Optional[float] = None) -> bool:
        """Block the CALLING thread until the session is done/cancelled/error."""
        return self._terminal.wait(timeout)

    # -- introspection ------------------------------------------------------------

    @property
    def status(self) -> str:
        return self._status

    @property
    def started_at(self) -> Optional[str]:
        return self._started_at

    @property
    def ended_at(self) -> Optional[str]:
        return self._ended_at

    @property
    def last_event_at(self) -> Optional[str]:
        return self._last_event_at

    @property
    def seq(self) -> int:
        return self._seq

    # -- turns --------------------------------------------------------------------

    async def _worker(self) -> None:
        while self._pending and not self._cancel_evt.is_set():
            message = self._pending.pop(0)
            ok = await self._run_turn(message)
            if self._cancel_evt.is_set():
                return  # cancel() owns the terminal status
            if self.single_turn:
                await self._close_surface()
                await self._finish("done" if ok else "error")
                return
            # A conversation's turn ends on the stream (claude.turn_end_event):
            # the session stays `running` for the next one.
            await self._emit(turn_end_event(ok=ok))

    async def _run_turn(self, message: str) -> bool:
        from okuro.bridge.local_agent import (
            LocalInferenceUnavailable,
            build_system_prompt,
            run_loop,
        )

        try:
            if self.info is None:
                self.info = await self.client.model_info(self.model)
            if self.surface is None:
                self.surface = await self._open_surface()
            if not self.messages:
                budget_chars = int(min(int(self.info.get("context_length") or 8192),
                                       32_768) * 3.2)
                contract = getattr(self.surface, "behavioral_contract", None) \
                    if self.interactive else None
                self.messages.append({"role": "system", "content": build_system_prompt(
                    self.system_prompt, behavioral_contract=contract,
                    budget_chars=budget_chars)})
            self.messages.append({"role": "user", "content": message})
            await self._emit_cold_start_hint()
            result = await run_loop(self.messages, surface=self.surface, client=self.client,
                                    config=self.config, emit=self._emit,
                                    cancel=self._cancel_evt, info=self.info)
            self.last_result = result
            return result.stop_reason not in ("error",)
        except asyncio.CancelledError:
            raise
        except LocalInferenceUnavailable as exc:
            self._drop_unanswered(message)
            self.last_error = str(exc)
            await self._emit({"type": "error", "code": "local_inference_unavailable",
                              "message": str(exc), "recoverable": not self.single_turn})
            return False
        except Exception as exc:  # noqa: BLE001 — a turn failure is an event, not a crash
            logger.exception("local-stream: turn failed (session=%s)", self.session_id)
            self._drop_unanswered(message)
            self.last_error = f"{type(exc).__name__}: {exc}"
            await self._emit({"type": "error", "code": "local_turn_failed",
                              "message": self.last_error, "recoverable": not self.single_turn})
            return False

    async def _emit_cold_start_hint(self) -> None:
        """Tell the chat the GPU is warming up, when it is.

        When no engine is serving this model yet, the gateway's ``acquire`` loads
        it onto the GPU before the first token — seconds of apparent silence. We
        surface that as a DISTINCT, TRANSIENT ``loading`` status (never a
        lifecycle state; ``_emit`` leaves ``self._status`` alone for it), which
        the browser renders as "Loading <model> onto the GPU…" and clears on the
        first token/message.

        WHY HERE AND NOT THREADED THROUGH THE GATEWAY'S ``on_status``. The
        gateway's cold-start callback ("Loading … onto the GPU…") fires inside
        ``acquire``, which blocks in a threadpool BEFORE the OpenAI response
        starts streaming — so it cannot ride the completion's SSE, and injecting
        a non-OpenAI control frame there would break every external client
        pointed at the same loopback gateway (Cursor, aider, …). The adapter
        owns okuro's own event vocabulary (which HAS a ``status`` event), so the
        cold-start signal belongs here, read from the same warmth truth the
        gateway's ``on_status`` branch reacts to (``/v1/models`` ``running``).
        """
        if not self.interactive:
            return
        try:
            warm, display = await self.client.warm_state(self.model)
        except Exception:  # noqa: BLE001 — a warmth probe never blocks a turn
            return
        if not warm:
            await self._emit({"type": "status", "state": "loading",
                              "detail": {"message": "Getting this computer ready to answer…",
                                         "model": display}})

    def _drop_unanswered(self, message: str) -> None:
        if self.messages and self.messages[-1].get("role") == "user" \
                and self.messages[-1].get("content") == message:
            self.messages.pop()

    async def _open_surface(self) -> Any:
        if self._surface_factory is not None:
            surface = self._surface_factory(self)
        elif self.mcp_endpoint_url and self.mcp_bearer_token:
            from okuro.bridge.local_tools import (
                McpConnection,
                OkuroToolSurface,
                http_session_factory,
            )

            conn = McpConnection(http_session_factory(
                self.mcp_endpoint_url,
                {"Authorization": f"Bearer {self.mcp_bearer_token}"}), name="okuro")
            # No second connection for outside servers: an allowlisted external
            # MCP server is proxied ON this mount as ``ext__<server>__<tool>``,
            # so it arrives through the same bearer, the same gate and the same
            # audit row as okuro's own tools.
            surface = OkuroToolSurface(
                conn, extra_core=self.CHAT_NATIVE_TOOLS if self.interactive else ())
        else:
            surface = _NoTools()
        await surface.open(context_tokens=int((self.info or {}).get("context_length") or 8192))
        return surface

    async def _close_surface(self) -> None:
        surface, self.surface = self.surface, None
        if surface is not None:
            with contextlib.suppress(Exception):
                await surface.aclose()

    async def _finish(self, state: str) -> None:
        if self._status in _TERMINAL or self._cancel_evt.is_set():
            return
        await self._emit({"type": "status", "state": state,
                          "detail": {"stop_reason": getattr(self.last_result, "stop_reason", None),
                                     "error": self.last_error}})
        self._closed = True
        await self._queue.put(None)
        self._terminal.set()

    # -- events -------------------------------------------------------------------

    def _resync_seq(self) -> None:
        """Continue after the highest seq in the transcript tail (gate events)."""
        try:
            size = self.transcript_path.stat().st_size
            with self.transcript_path.open("rb") as fp:
                fp.seek(max(0, size - _TAIL_BYTES))
                tail = fp.read().decode("utf-8", "replace")
        except OSError:
            return
        top = -1
        for line in tail.splitlines():
            try:
                evt = json.loads(line)
            except ValueError:
                continue
            if isinstance(evt, dict):
                try:
                    top = max(top, int(evt.get("seq", -1)))
                except (TypeError, ValueError):
                    continue
        if top + 1 > self._seq:
            self._seq = top + 1

    def _maybe_resync(self) -> None:
        """Resync only when somebody else appended since our last write.

        A stat per event is cheap; re-reading the tail is not, and only the
        gate listener ever writes into this transcript besides us — during
        an MCP call, which includes the bootstrap on connect, not only a
        tool call.

        DEAD under the registry, and deliberately kept for standalone use:
        an allocator means the registry is minting every seq in this session,
        which is the real fix this routine used to approximate per-instance.
        """
        if self._seq_allocator is not None:
            return
        try:
            size = self.transcript_path.stat().st_size
        except OSError:
            return
        if size != self._known_size:
            self._resync_seq()

    async def _emit(self, payload: dict) -> None:
        # Dropped before it costs a seq or reaches the transcript — the
        # SSE route replays the transcript, so a later filter would show
        # the duplicate again after a reconnect.
        if self._announce_filter(payload):
            return
        # NO SECRET VALUE IS PERSISTED OR BROADCAST (owner rule 2026-10-14):
        # transcript, queue, SSE bus and listeners all get the redacted event.
        # In place, so a caller holding this dict still sees its stamped seq.
        payload.update(redact_event(payload))
        if payload.get("type") in LIVE_ONLY_EVENT_TYPES:
            # Listeners only (the SSE bus): no seq, no transcript, no queue.
            evt = {**payload, "session_id": self.session_id,
                   "ts": payload.get("ts") or _iso_now()}
            evt.pop("seq", None)
            for cb in list(self._callbacks):
                try:
                    cb(evt)
                except Exception:  # noqa: BLE001
                    logger.exception("local-stream: callback error (session=%s)", self.session_id)
            return
        self._maybe_resync()
        payload = dict(payload)
        if self._seq_allocator is not None:
            payload["seq"] = self._seq_allocator()
        payload.setdefault("seq", self._seq)
        payload.setdefault("ts", _iso_now())
        payload.setdefault("session_id", self.session_id)
        # Envelope order matches the claude adapter's transcript lines.
        evt = {"type": payload.pop("type"), "session_id": payload.pop("session_id"),
               "seq": payload.pop("seq"), "ts": payload.pop("ts"), **payload}
        # A USER MESSAGE IS NAMED BY THE SEQ IT GOT, not by this adapter's
        # private counter: a fresh adapter (reattach: /mcp reconnect, /model,
        # /tools) restarts that at 0, and its first echo was `user-0` again —
        # a second message under the first one's id (measured 2026-10-14).
        if evt["type"] == "user_echo":
            evt["message_id"] = f"user-{evt['seq']}"
        self._seq = int(evt["seq"]) + 1
        self._last_event_at = evt["ts"]
        if evt["type"] == "status" and evt.get("state") in _TERMINAL | {"running", "paused"}:
            self._status = evt["state"]
            if self._status in _TERMINAL and not self._ended_at:
                self._ended_at = evt["ts"]
        async with self._transcript_lock:
            try:
                line = json.dumps(evt, default=str)
            except (TypeError, ValueError):
                line = json.dumps({"_envelope": "unencodable", "session_id": self.session_id,
                                   "ts": evt["ts"]})
            with self.transcript_path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")
                fp.flush()
                self._known_size = fp.tell()
        await self._queue.put(evt)
        for cb in list(self._callbacks):
            try:
                cb(evt)
            except Exception:  # noqa: BLE001
                logger.exception("local-stream: callback error (session=%s)", self.session_id)


class _NoTools:
    """Surface for a session with no MCP endpoint: plain chat, no tools."""

    behavioral_contract = None

    async def open(self, **_kw) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def openai_tools(self) -> list[dict]:
        return []

    def knows(self, _name: str) -> bool:
        return False

    def describe_call(self, name, args):  # pragma: no cover - never called without tools
        from okuro.bridge.local_tools import CallView

        return CallView(name, args, "read", "none")

    async def call(self, name, args):  # pragma: no cover
        from okuro.bridge.local_tools import ToolOutcome

        return ToolOutcome(text='{"error": "no tools in this session"}', outcome="error")


__all__ = ["LocalStreamAdapter"]
