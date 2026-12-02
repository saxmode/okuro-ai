# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: HTTP+SSE endpoints for inline streaming sessions — events / input / approve / cancel / status.
# index:
#   imports
#   def _extract_token
#   class _SessionBearerMiddleware
#   async def session_events_sse
#   async def session_input
#   async def session_view / session_reattach
#   async def session_approve
#   async def session_cancel
#   async def session_status
#   def build_sessions_app / mount_sessions_routes
# AGENT_HEADER_END -->
"""HTTP + SSE surface for okuro inline streaming sessions (wave 3c).

Mounts under ``/api/sessions`` on the main okuro FastAPI app. Every
route is gated by the per-session bearer token minted at
``bridge_stream_start`` and stored as the SHA-256 hash in
``sessions_inline.mcp_token_hash`` — same surface as the inline MCP
mount at ``/mcp/v1``. The bearer middleware reuses
:func:`okuro.mcp.inline_http.verify_session_bearer` so there is one
canonical check.

Routes:

  GET  /api/sessions/{id}/events?since_seq=N    SSE stream
  POST /api/sessions/{id}/input                 {"message": "...", "view"?: <packet>, "client_id"?: str}
  POST /api/sessions/{id}/view                  <view packet v1> (chat side panel)
  POST /api/sessions/{id}/reattach              {"model"?} — /mcp reconnect okuro, /model
  POST /api/sessions/{id}/approve               {"invocation_id", "decision", "edited_args"?}
  POST /api/sessions/{id}/cancel                {}
  GET  /api/sessions/{id}/status                read-only metadata

The browser passes the per-session bearer either in the
``Authorization: Bearer <token>`` header (POST routes; fetch() can set
it) OR in the ``?t=<token>`` query param (EventSource can't set
headers — contract §3.1).

Path scoping: this surface is mounted UNDER /api/, but the global
``BearerAuthMiddleware`` in :mod:`okuro.orchestrator.api.main` is
configured to skip ``/api/sessions/`` so that the per-session check
below is the only auth on this path. The two checks would conflict
(global bearer vs. per-session bearer) without that exemption.

The session id in the path must match the session id resolved from the
bearer — a token leaked to another tab can't be used to control a
different session. This is enforced in :class:`_SessionBearerMiddleware`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

logger = logging.getLogger("okuro.web.session_sse")

SESSIONS_PREFIX = "/api/sessions"

# Heartbeat cadence on the SSE channel — matches the contract's
# "every 15s" requirement.
_HEARTBEAT_SEC = 15.0
# How long to wait for a live event before checking for a heartbeat /
# terminal state. Short enough to keep the connection responsive,
# long enough to avoid busy-looping.
_LIVE_POLL_SEC = 0.5


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------


def _extract_token(request: Request) -> Optional[str]:
    """Read the per-session bearer from header or ?t= query param.

    SSE consumers (EventSource) cannot attach a custom header, so the
    ``?t=<token>`` form is the contract — same hack the dashboard
    telemetry endpoints already use. POST routes are expected to use
    the header (fetch() can set it) but both are accepted for symmetry.
    """
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header.split(" ", 1)[1].strip() or None
    qs = request.query_params.get("t") or request.query_params.get("token")
    if qs:
        return qs
    return None


def _resolve_session(request: Request) -> Optional[dict[str, Any]]:
    from okuro.mcp.inline_http import verify_session_bearer

    token = _extract_token(request)
    if not token:
        return None
    # allow_terminal=True so the browser can still drain the final
    # transcript over SSE after the session has hit done/cancelled/
    # error. The MCP HTTP mount keeps strict mode — a tool call on a
    # terminal session is a bug, but reading the close-out is normal.
    # allow_view_token=True is what makes this surface reachable with the
    # BROWSER's own token (migration 167) instead of the agent's. This mount
    # is the only place it is set: a view token reads the stream and drives
    # the session (input / approve / cancel), and can never call a tool.
    return verify_session_bearer(
        token, allow_terminal=True, allow_view_token=True
    )


class _SessionBearerMiddleware(BaseHTTPMiddleware):
    """Auth gate — token validity + session id path match.

    Returns 401 on missing/invalid token, 403 when the path session id
    differs from the bearer's session id (cross-session abuse).
    Successful requests stash the resolved row on ``request.state``.
    """

    async def dispatch(self, request: Request, call_next):
        # When the sub-app is mounted, request.url.path holds the FULL
        # request path (mount prefix included) while request.scope's
        # ``root_path`` carries the mount prefix. Strip the prefix so
        # we can extract the {session_id} segment robustly regardless
        # of how deeply the host app composes mounts.
        full_path = request.url.path
        root_path = request.scope.get("root_path") or ""
        relative = full_path[len(root_path):] if full_path.startswith(root_path) else full_path
        first = relative.lstrip("/").split("/", 1)[0]
        if not first:
            return JSONResponse({"error": "missing_session_id"}, status_code=404)

        row = _resolve_session(request)
        if row is None:
            return JSONResponse({"error": "invalid_session_token"}, status_code=401)
        if row.get("id") != first:
            return JSONResponse({"error": "session_id_mismatch"}, status_code=403)
        request.state.session_row = row
        return await call_next(request)


# ---------------------------------------------------------------------------
# SSE event stream
# ---------------------------------------------------------------------------


def _format_sse(event: dict) -> str:
    """Serialise one event as an SSE frame.

    Frame shape (contract §2.2 — single channel, JSON discriminator):

        event: <type>
        id: <seq>
        data: <json>
        \n
    """
    # Live AND replayed frames: a transcript written before redaction existed
    # (2026-10-14) still never sends a secret value to a browser.
    from okuro.keyring.redact import redact_event

    event = redact_event(event)
    etype = str(event.get("type", "okuro"))
    seq = event.get("seq")
    out = [f"event: {etype}"]
    if isinstance(seq, int):
        out.append(f"id: {seq}")
    try:
        data = json.dumps(event, default=str)
    except (TypeError, ValueError):
        data = json.dumps({"type": "error", "code": "unencodable"})
    out.append(f"data: {data}")
    return "\n".join(out) + "\n\n"


_TERMINAL_STATES = frozenset({"done", "cancelled", "error"})


def _is_terminal(event: dict) -> bool:
    return (
        event.get("type") == "status"
        and event.get("state") in _TERMINAL_STATES
    )


async def session_events_sse(request: Request) -> Response:
    """Stream unified events to the browser over SSE.

    Replay phase: emit every transcript event with ``seq >= since_seq``
    so a browser reconnect resumes from where it left off (contract
    §2.2 / §3.1). Then switch to live mode, draining the per-session
    bus until the session reaches a terminal state OR the consumer
    disconnects.
    """
    session_id: str = request.path_params["session_id"]
    try:
        since_seq = int(request.query_params.get("since_seq", "0"))
    except (TypeError, ValueError):
        since_seq = 0

    from okuro.bridge.streaming import get_registry

    registry = get_registry()
    bus = registry.get_bus(session_id)

    # Subscribe BEFORE replay so any live event that arrives while we
    # are replaying the transcript is captured rather than lost.
    queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
    loop = asyncio.get_event_loop()
    bus.subscribe(queue, loop=loop)

    async def _gen():
        try:
            # Heartbeat the SSE connection on open so proxies see bytes
            # before the first event lands (contract §3.1 — matches the
            # ``: connected`` comment style preview.py already uses).
            yield ": connected\n\n"

            seen_seqs: set[int] = set()
            terminal_seen = False

            # ---------------- replay phase ----------------
            replay = registry.replay_events(session_id, since_seq=since_seq)
            open_asks: dict[str, dict] = {}
            for evt in replay:
                seq_val = evt.get("seq")
                if isinstance(seq_val, int):
                    seen_seqs.add(seq_val)
                _track_open_ask(open_asks, evt)
                yield _format_sse(evt)
                # The LAST status decides, not any status: a re-attached
                # session (registry.reattach — /mcp reconnect, /model) has a
                # terminal status mid-transcript followed by `running`.
                if evt.get("type") == "status":
                    terminal_seen = _is_terminal(evt)
            # A REPLAY NEVER RE-ASKS. An ask the transcript never saw decided
            # (its waiter died with an okuro restart, or it predates the
            # resolution event) would come back as a live approval card that
            # nothing is waiting on. Close it with what the gate knows.
            for evt in await asyncio.to_thread(_settle_open_asks, open_asks):
                yield _format_sse(evt)

            if terminal_seen:
                yield "event: end\ndata: {}\n\n"
                return

            # ---------------- live phase ----------------
            heartbeat_at = loop.time() + _HEARTBEAT_SEC
            while not terminal_seen:
                # Detect client disconnect early so the producer side
                # doesn't keep filling our queue forever.
                if await request.is_disconnected():
                    return
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=_LIVE_POLL_SEC)
                except asyncio.TimeoutError:
                    now = loop.time()
                    if now >= heartbeat_at:
                        yield ": ping\n\n"
                        heartbeat_at = now + _HEARTBEAT_SEC
                    continue
                if not isinstance(evt, dict):
                    continue
                seq_val = evt.get("seq")
                # Suppress events the replay already covered.
                if isinstance(seq_val, int):
                    if seq_val in seen_seqs:
                        continue
                    seen_seqs.add(seq_val)
                yield _format_sse(evt)
                if _is_terminal(evt):
                    terminal_seen = True
                    yield "event: end\ndata: {}\n\n"
                    return
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            # nginx / caddy disable buffering so heartbeats reach the
            # browser within the 15s SLA the contract assumes.
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _track_open_ask(open_asks: dict[str, dict], evt: dict) -> None:
    """Keep the replay's asks that nothing has answered yet, by call id."""
    kind = evt.get("type")
    call_id = evt.get("call_id") or evt.get("invocation_id")
    if not isinstance(call_id, str) or not call_id:
        return
    if kind == "tool_approval_required":
        open_asks[call_id] = evt
    elif kind in ("tool_approval_resolved", "tool_call_done"):
        open_asks.pop(call_id, None)


def _settle_open_asks(open_asks: dict[str, dict]) -> list[dict]:
    """Synthetic ``tool_approval_resolved`` events for asks no one waits on.

    No ``seq``: they are derived from the gate's state at replay time, not
    transcript lines, so they must not move the browser's resume cursor.
    An ask still pending at the gate is left open — it is a real question.
    """
    if not open_asks:
        return []
    from okuro.sense.approval_gate import get_gate

    gate = get_gate()
    out: list[dict] = []
    for call_id, ask in open_asks.items():
        status = gate.settled_status(call_id)
        if status is None:
            continue
        out.append(
            {
                "type": "tool_approval_resolved",
                "session_id": ask.get("session_id"),
                "call_id": call_id,
                "invocation_id": call_id,
                "tool_name": ask.get("tool_name"),
                "status": status,
                "already": "approved" if status in ("approved", "edited") else "denied",
                "replayed": True,
            }
        )
    return out


# ---------------------------------------------------------------------------
# POST /input
# ---------------------------------------------------------------------------

#: Who may write a turn that is not the user's own words (``origin``).
_INPUT_ORIGINS = frozenset({"guide"})



async def session_input(request: Request) -> Response:
    session_id: str = request.path_params["session_id"]
    # Draining for a deploy restart (okuro.system.deploy_drain): the agent
    # process is a child of this one, so a turn started now would die with it.
    # Refused before anything is read or consumed — the browser keeps it.
    from okuro.mcp.drain import refusing

    retry = refusing()
    if retry is not None:
        return JSONResponse(
            {"error": "restarting",
             "detail": f"okuro is restarting for an update — send again in {retry} s"},
            status_code=503, headers={"Retry-After": str(retry)})
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid_body"}, status_code=400)
    message = body.get("message")
    if not isinstance(message, str) or not message:
        return JSONResponse({"error": "missing_message"}, status_code=400)
    # The id the browser gave its optimistic bubble; echoed back on
    # ``user_echo`` so that bubble is adopted rather than drawn twice.
    client_id = body.get("client_id")
    if not isinstance(client_id, str) or not 0 < len(client_id) <= 128:
        client_id = None
    # WHO WROTE THIS TURN, when not the user: "guide" is the page's report on
    # a guide the user followed (shell/chat/guide.ts) — it wakes the model
    # once, and the chat shows it as okuro's note, never as the user's words.
    origin = body.get("origin")
    if origin is not None and origin not in _INPUT_ORIGINS:
        return JSONResponse({"error": "bad_origin", "origin": origin}, status_code=400)

    from okuro.bridge.streaming import (
        SessionAlreadyTerminal,
        SessionNotFound,
        get_registry,
    )
    from okuro.web import view_context

    # THE PUSH HALF OF THE VIEW HANDOFF. A packet riding the turn is stored
    # first (so a navigation that raced the send is not lost), then the
    # stored packet is injected ONCE, only if it changed since the last
    # injection, as a separate block the adapter keeps out of user_echo.
    # A user turn is the only carrier, so it can never land mid-turn.
    if body.get("view") is not None:
        try:
            await asyncio.to_thread(view_context.store, session_id, body["view"])
        except view_context.ViewPacketError as exc:
            return JSONResponse({"error": "invalid_view", "detail": str(exc)}, status_code=400)
        except LookupError:
            return JSONResponse({"error": "session_not_found"}, status_code=404)
    pending = await asyncio.to_thread(view_context.take_pending, session_id)
    preamble, view_seq = pending if pending else (None, None)

    registry = get_registry()
    try:
        # send_input runs the adapter coroutine on the registry's
        # background loop and blocks on its result. We offload to a
        # thread so the FastAPI loop stays responsive.
        await asyncio.to_thread(
            lambda: registry.send_input(
                session_id, message, preamble=preamble, client_id=client_id,
                **({"origin": origin} if origin else {}),
            )
        )
    except SessionNotFound:
        return JSONResponse({"error": "session_not_found"}, status_code=404)
    except SessionAlreadyTerminal as exc:
        return JSONResponse(
            {"error": "session_already_terminal", "detail": str(exc)},
            status_code=409,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_input: send failed for %s", session_id)
        return JSONResponse({"error": "send_failed", "detail": str(exc)}, status_code=500)
    if view_seq is not None:
        await asyncio.to_thread(view_context.mark_injected, session_id, view_seq)
    return JSONResponse({"ok": True, "view_injected": view_seq})


# ---------------------------------------------------------------------------
# POST /view — the browser's view packet (chat side panel)
# ---------------------------------------------------------------------------


async def session_view(request: Request) -> Response:
    """Store the page's view packet. Never touches the agent: it is read at
    the next user turn (injected if changed) or pulled via ``ui_context()``."""
    session_id: str = request.path_params["session_id"]
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    from okuro.web import view_context

    try:
        result = await asyncio.to_thread(view_context.store, session_id, body)
    except view_context.ViewPacketError as exc:
        return JSONResponse({"error": "invalid_view", "detail": str(exc)}, status_code=400)
    except LookupError:
        return JSONResponse({"error": "session_not_found"}, status_code=404)
    return JSONResponse({"ok": True, **result})


# ---------------------------------------------------------------------------
# POST /reattach — fresh agent process + okuro MCP link (same conversation)
# ---------------------------------------------------------------------------


async def session_reattach(request: Request) -> Response:
    """``/mcp reconnect okuro`` and ``/model <name>`` from the chat input.

    See ``StreamRegistry.reattach`` for what goes stale and what each
    provider does about it. The respawned agent gets the SAME spawn shape as
    a new conversation (``chat_sessions.chat_spawn_options``).
    """
    session_id: str = request.path_params["session_id"]
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    model = body.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        return JSONResponse({"error": "bad_model"}, status_code=400)

    from okuro.bridge.streaming import AdapterNotImplemented, SessionNotFound, get_registry
    from okuro.db import get_db
    from okuro.orchestrator.api.chat_sessions import chat_spawn_options

    row = await asyncio.to_thread(
        get_db().fetchone, "SELECT provider FROM sessions_inline WHERE id = ?", (session_id,)
    )
    if row is None:
        return JSONResponse({"error": "session_not_found"}, status_code=404)
    system, options = chat_spawn_options(dict(row)["provider"])
    registry = get_registry()
    try:
        result = await asyncio.to_thread(
            lambda: registry.reattach(
                session_id,
                model=(model.strip() if model else None),
                system=system,
                adapter_options=options,
            )
        )
    except SessionNotFound:
        return JSONResponse({"error": "session_not_found"}, status_code=404)
    except AdapterNotImplemented as exc:
        return JSONResponse({"error": "provider_unsupported", "detail": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_reattach: failed for %s", session_id)
        return JSONResponse({"error": "reattach_failed", "detail": str(exc)}, status_code=500)
    return JSONResponse(result)


# ---------------------------------------------------------------------------
# POST /approve
# ---------------------------------------------------------------------------


async def session_approve(request: Request) -> Response:
    """Decide one call waiting at the gate. IDEMPOTENT.

    The first decision wins. Any later one for the same call — a double
    click, a key repeat, a card left on screen, a stale card from a replay —
    is ``200 {"ok": true, "already": "approved"|"denied"}``, never an error
    (owner ruling 2026-10-14; measured before: the second approve on a card
    still on screen answered ``404 {"ok": false, "error":
    "unknown_invocation"}`` because the waiter had already been popped).
    404 is left for an id this session never had.
    """
    session_id: str = request.path_params["session_id"]
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid_body"}, status_code=400)
    invocation_id = body.get("invocation_id")
    decision = body.get("decision")
    edited_args = body.get("edited_args")
    if not isinstance(invocation_id, str) or not invocation_id:
        return JSONResponse({"error": "missing_invocation_id"}, status_code=400)
    if decision not in {"approve", "deny", "edit"}:
        return JSONResponse(
            {"error": "bad_decision", "decision": decision}, status_code=400
        )
    if decision == "edit" and not isinstance(edited_args, dict):
        return JSONResponse({"error": "missing_edited_args"}, status_code=400)

    from okuro.sense.approval_gate import get_gate

    gate = get_gate()
    result = await asyncio.to_thread(
        lambda: gate.resolve(
            invocation_id=invocation_id,
            decision=decision,
            edited_args=edited_args if decision == "edit" else None,
            # The bearer middleware bound this request to `session_id`; a
            # call of another session is not this token's to decide.
            session_id=session_id,
        )
    )
    # gate returns {"ok": True, ...} or {"ok": False, "error": "..."}
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    return JSONResponse(result)


# ---------------------------------------------------------------------------
# POST /cancel
# ---------------------------------------------------------------------------


async def session_cancel(request: Request) -> Response:
    session_id: str = request.path_params["session_id"]
    from okuro.bridge.streaming import SessionNotFound, get_registry

    registry = get_registry()
    try:
        result = await asyncio.to_thread(registry.cancel, session_id)
    except SessionNotFound:
        # Idempotent — cancelling a session that's already gone is OK.
        return JSONResponse({"ok": True, "status": "gone"})
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_cancel: failed for %s", session_id)
        return JSONResponse({"error": "cancel_failed", "detail": str(exc)}, status_code=500)
    return JSONResponse(result)


# ---------------------------------------------------------------------------
# GET /status
# ---------------------------------------------------------------------------


async def session_status(request: Request) -> Response:
    session_id: str = request.path_params["session_id"]
    from okuro.bridge.streaming import SessionNotFound, get_registry

    registry = get_registry()
    try:
        snapshot = registry.status(session_id)
    except SessionNotFound:
        return JSONResponse({"error": "session_not_found"}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_status: failed for %s", session_id)
        return JSONResponse({"error": "status_failed", "detail": str(exc)}, status_code=500)
    return JSONResponse(snapshot)


# ---------------------------------------------------------------------------
# Sub-app factory
# ---------------------------------------------------------------------------


def build_sessions_app() -> Starlette:
    """Build the Starlette sub-app mounted at ``/api/sessions``.

    Routes use ``{session_id}`` path params; the bearer middleware
    pulls the same id from the token row and rejects mismatches.
    """
    routes = [
        Route(
            "/{session_id}/events",
            endpoint=session_events_sse,
            methods=["GET"],
        ),
        Route(
            "/{session_id}/input",
            endpoint=session_input,
            methods=["POST"],
        ),
        Route(
            "/{session_id}/view",
            endpoint=session_view,
            methods=["POST"],
        ),
        Route(
            "/{session_id}/reattach",
            endpoint=session_reattach,
            methods=["POST"],
        ),
        Route(
            "/{session_id}/approve",
            endpoint=session_approve,
            methods=["POST"],
        ),
        Route(
            "/{session_id}/cancel",
            endpoint=session_cancel,
            methods=["POST"],
        ),
        Route(
            "/{session_id}/status",
            endpoint=session_status,
            methods=["GET"],
        ),
    ]
    return Starlette(
        routes=routes,
        middleware=[Middleware(_SessionBearerMiddleware)],
    )


def mount_sessions_routes(app: Any) -> None:
    """Mount the sub-app on a FastAPI / Starlette host.

    Idempotent — repeated calls become no-ops once the route is bound.
    """
    for route in getattr(app, "routes", []):
        if getattr(route, "path", "") == SESSIONS_PREFIX:
            return
    sub = build_sessions_app()
    app.mount(SESSIONS_PREFIX, sub, name="inline-sessions")
    logger.info("mounted inline session routes at %s", SESSIONS_PREFIX)


__all__ = [
    "SESSIONS_PREFIX",
    "build_sessions_app",
    "mount_sessions_routes",
    "session_approve",
    "session_cancel",
    "session_events_sse",
    "session_input",
    "session_reattach",
    "session_status",
    "session_view",
]
