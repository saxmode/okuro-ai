# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: HTTP MCP server — hosted inside okuro-daemon (or standalone).
# index:
#   imports
#   config helpers
#   auth middleware
#   session contextvar middleware
#   relay mount (/mcp/relay: stateless, loopback-only)
#   deploy drain (/drain; both mounts gated by okuro.mcp.drain)
#   def build_app
#   async def serve
#   async def main
# AGENT_HEADER_END -->
"""HTTP MCP server (Streamable HTTP transport).

One okuro process serves every local client (Claude, Codex, Cursor, Gemini)
over loopback HTTP. Since subagent #15 folded ``okuro-mcpd`` into
``okuro-daemon``, the production host is the daemon — it spawns
:func:`serve` as an asyncio subtask alongside the cron scheduler. A
standalone ``python -m okuro.mcp.http_server`` entry is still available
for smoke tests and backfill, but the shipping topology is one process.

Wiring:
  * Shared tool registry lives in :mod:`okuro.mcp._registry`.
  * ``StreamableHTTPSessionManager`` from the MCP SDK owns session
    tracking, resumability hooks, and the JSON-RPC framing. It exposes a
    single ASGI endpoint.
  * Auth: ``Authorization: Bearer <token>`` — token is the value stored
    in the okuro keyring under ``mcp.http_token`` (auto-created on first
    boot with ``secrets.token_urlsafe(32)``).
  * Session id: the SDK surfaces ``Mcp-Session-Id`` as a response header
    on ``initialize`` and requires it on every follow-up. Our middleware
    copies whatever is on the incoming request into the
    :data:`okuro.sense.session_state.current_session_id` contextvar so
    compliance state stays scoped to the client session.
  * Bind: ``127.0.0.1`` only. LAN-only is a system principle.
  * ``/mcp/relay``: a SECOND, stateless session manager over the same server,
    for the stdio shim (thin relay). Same bearer; loopback peers only; the
    caller's identity rides headers on every request and is bound per call in
    ``_registry._call_tool`` (see :mod:`okuro.mcp.relay_identity`). Every
    relay response names this process in :data:`RELAY_INSTANCE_HEADER`, so the
    shim (:mod:`okuro.mcp.relay`) sees a restart and tells its client to
    re-fetch the tool list.
  * Deploy drain: ``POST /drain`` (bearer) makes both mounts answer NEW
    requests 503 + Retry-After before any handler runs, while calls already in
    a handler finish; ``/health`` names them (``mcp_in_flight``). See
    :mod:`okuro.mcp.drain`; ``okuro service drain`` drives it before a restart.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import socket
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import uvicorn
import yaml
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from okuro.sense.session_state import current_session_id

from . import drain
from ._registry import build_mcp_server
from .relay_identity import RELAY_SCOPE_KEY, relay_peer_refusal
from okuro.db.engine import okuro_home

log = logging.getLogger("okuro.mcp.http")

CONFIG_PATH = okuro_home() / "config.yaml"
TOKEN_PATH = okuro_home() / "mcp_http_token"
DEFAULT_HOST = "127.0.0.1"
PORT_RANGE = range(3090, 3100)  # reserved for okuro services per conventions
MCP_MOUNT = "/mcp"
RELAY_MOUNT = "/mcp/relay"
#: Deploy drain control (bearer): POST begins a drain, DELETE lifts it.
DRAIN_PATH = "/drain"

#: Names THIS daemon process on every ``/mcp/relay`` response (and on
#: ``/health`` as ``instance``). New per process, so a changed value means the
#: daemon restarted — a deploy, and possibly a different tool list. The stdio
#: shim compares it across calls and then sends its client
#: ``notifications/tools/list_changed``. Per process, not per code revision: a
#: restart is the only way new tool code gets loaded, and a re-fetch of an
#: unchanged list costs one cheap call.
RELAY_INSTANCE_HEADER = "x-okuro-instance"
RELAY_INSTANCE_ID = uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Config + token helpers
# ---------------------------------------------------------------------------

def _config_path() -> Path:
    """Resolve the config path at CALL time, honouring ``$OKURO_HOME``.

    ``CONFIG_PATH`` below is a module constant evaluated at import, so any
    process whose OKURO_HOME changed after the first import kept reading
    the old install's file forever. That is tolerable for a single-install
    host and is not tolerable for the port read: the port feeds the
    who-owns-this-socket check, so resolving it against the WRONG install's
    config is precisely the confusion this whole mechanism exists to end.

    The constant stays exported — callers reference it — but nothing here
    reads it any more.
    """
    from okuro.db.engine import okuro_home

    return okuro_home() / "config.yaml"


def _read_config() -> dict:
    path = _config_path()
    if not path.is_file():
        return {}
    try:
        return yaml.safe_load(path.read_text()) or {}
    except Exception:
        return {}


def _write_config(data: dict) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def _pick_free_port() -> int:
    for port in PORT_RANGE:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((DEFAULT_HOST, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"no free port in {PORT_RANGE}")


def configured_port() -> int | None:
    """The configured port, or None. Never allocates, never writes.

    :func:`resolve_port` is for the process that will LISTEN: it picks a free
    port and persists it. Everyone else only wants to know where the daemon is,
    and calling resolve_port() to find out has a side effect they never asked
    for — on a machine that has not booted the daemon yet it allocates a port
    and writes ~/.okuro/config.yaml. That bit mcp_config._http_url(), which
    generates config blobs pointing AT the daemon: a scoped
    ``write_claude_config(agent_home, transport="http")`` mutated the real
    home's config. Callers that merely reference the daemon use this instead
    and treat None as "not booted yet".
    """
    # Env first, so this install's unit file can pin the port the same way
    # OKURO_PORT and OKURO_EMBED_PORT already pin the other two. Without it
    # the daemon was the one service whose unit could not declare its port,
    # so `okuro ports reassign` could not move it.
    env = os.environ.get("OKURO_MCP_HTTP_PORT")
    if env and env.strip():
        try:
            return int(env.strip())
        except ValueError:
            log.warning("OKURO_MCP_HTTP_PORT is not an integer (%r) — ignoring", env)

    cfg = _read_config()
    port = ((cfg.get("mcp") or {}).get("http") or {}).get("port")
    return int(port) if port else None


def resolve_port() -> int:
    """Return the port to listen on — persists the choice on first boot.

    Allocates and WRITES when unset. Only the listening process should call
    this; see :func:`configured_port` for a read-only lookup.
    """
    declared = configured_port()
    if declared:
        return declared

    cfg = _read_config()
    port = _pick_free_port()
    cfg.setdefault("mcp", {}).setdefault("http", {})["port"] = port
    _write_config(cfg)
    log.info("allocated mcp.http.port=%d", port)
    return port


def get_or_create_token() -> str:
    """Return the bearer token — creates it on first boot.

    The token lives at ``~/.okuro/mcp_http_token`` (mode 0600). The encrypted
    keyring would be ideal, but it requires an unlock password at startup,
    which blocks the daemon from coming up under systemd without user
    interaction. A local loopback token that authenticates CLI tools
    against the daemon is already a low-value secret (an attacker with
    filesystem access has much worse options than reading this file).
    """
    if TOKEN_PATH.is_file():
        return TOKEN_PATH.read_text().strip()
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    TOKEN_PATH.write_text(token + "\n")
    TOKEN_PATH.chmod(0o600)
    log.info("created new mcp http token at %s", TOKEN_PATH)
    return token


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Reject everything except /health without a valid bearer token."""

    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)

        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            return JSONResponse({"error": "missing bearer"}, status_code=401)
        provided = header.split(" ", 1)[1].strip()
        if not secrets.compare_digest(provided, self._token):
            return JSONResponse({"error": "bad token"}, status_code=401)
        return await call_next(request)


class SessionContextMiddleware(BaseHTTPMiddleware):
    """Plumb ``Mcp-Session-Id`` into the session_state contextvar for this request."""

    async def dispatch(self, request: Request, call_next):
        sid = request.headers.get("mcp-session-id") or "http-anon"
        token = current_session_id.set(sid)
        try:
            return await call_next(request)
        finally:
            current_session_id.reset(token)


class _RelayApp:
    """``/mcp/relay`` as ASGI: refuse non-local peers, mark the scope, serve.

    The scope mark is how ``_registry._call_tool`` knows a request came through
    THIS mount — only this app sets it, so neither ``/mcp`` nor a header a
    client chooses can make a call look like a relay call. A class, so
    Starlette runs it as ASGI rather than as a request/response endpoint.
    """

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        self._manager = manager

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            send = _with_instance_header(send)
            refusal = relay_peer_refusal(scope)
            if refusal is not None:
                log.warning("relay: refused peer %r", (scope.get("client") or (None,))[0])
                response = JSONResponse(
                    {"error": "relay_peer_refused", "detail": refusal},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
            scope = {**scope, RELAY_SCOPE_KEY: True}
        # After the peer check (a foreign peer is refused, never invited to
        # retry), before the handler: a drain answers 503 here.
        await drain.gated(scope, receive, send, self._manager.handle_request, mount="relay")


def _with_instance_header(send: Any) -> Any:
    """``send`` that adds :data:`RELAY_INSTANCE_HEADER` to the response start."""
    name = RELAY_INSTANCE_HEADER.encode("latin-1")
    value = RELAY_INSTANCE_ID.encode("latin-1")

    async def _send(message: dict) -> None:
        if message.get("type") == "http.response.start":
            headers = [*(message.get("headers") or ()), (name, value)]
            message = {**message, "headers": headers}
        await send(message)

    return _send


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def live_session_count(session_manager: StreamableHTTPSessionManager) -> Optional[int]:
    """How many MCP transports are actually connected. None = can't tell.

    NOT len(all_session_states()): that dict is pre-seeded with a "stdio" entry
    and never evicted (drop_session exists but nothing calls it — the SDK
    exposes no close hook), so it reported 1 forever and could not distinguish
    "nobody is connected" from "one agent connected once and died". A restart
    decision made on that number is a guess wearing a number's clothes.

    The SDK's _server_instances is the real registry — added on session create,
    deleted on crash/terminate. It is private, so treat a shape change on
    upgrade as "unknown" (None) rather than crashing /health or, worse, quietly
    reading 0 and declaring it safe to restart on top of a live agent.
    """
    instances = getattr(session_manager, "_server_instances", None)
    if not isinstance(instances, dict):
        return None
    return len(instances)


def build_app(
    session_manager: StreamableHTTPSessionManager,
    token: str,
    relay_manager: StreamableHTTPSessionManager | None = None,
) -> Starlette:
    async def health(_request: Request) -> Response:
        from okuro.daemon.scheduler import running_handlers

        sessions = live_session_count(session_manager)
        try:
            handlers = running_handlers()
        except Exception:  # a diagnostic must never take /health down
            handlers = []
        # MCP calls inside a handler right now (by tool name), background jobs,
        # and the deploy drain's state: what `okuro service drain` waits on.
        fields = drain.health_fields()
        payload: dict = {
            "ok": True,
            # Live MCP transports. null when the SDK's internals moved.
            "session_count": sessions,
            # Cron tasks mid-flight. cortex runs ~200s of every 300s, so this is
            # non-empty most of the time — that's the point.
            "running_handlers": handlers,
            **fields,
            # The precondition for an unattended restart: nobody mid-call and
            # nothing mid-run. Fails CLOSED when session_count is unknown —
            # "can't tell" must never read as "safe".
            "restart_safe": drain.restart_safe(sessions=sessions, handlers=handlers,
                                               fields=fields),
            # This process, as /mcp/relay names it in RELAY_INSTANCE_HEADER.
            "instance": RELAY_INSTANCE_ID,
        }
        # WHO is answering. Fixed loopback ports are host-wide, so a second
        # okuro install on the same host answers this endpoint exactly as
        # convincingly as the caller's own. One shared helper, one shape,
        # on all three services — see okuro.system.install_identity.
        try:
            from okuro.system.install_identity import IDENTITY_KEY, install_identity
            payload[IDENTITY_KEY] = install_identity("okuro-daemon")
        except Exception:  # a diagnostic must never take /health down
            pass
        # Surface daemon-level supervisor state (scheduler, mcp-http,
        # ingress) and per-adapter ingress state so sysinfo_service_health
        # callers and the web UI can drill into a single endpoint.
        try:
            from okuro.daemon.supervisor import health_snapshot
            payload["supervisor"] = health_snapshot()
        except Exception:
            pass
        try:
            from okuro.ingress.supervisor import active_snapshot
            payload["ingress"] = active_snapshot()
        except Exception:
            pass
        # Daemon code-drift: null when in sync, else how far behind HEAD this
        # long-lived process is. Pull side of the G1 alarm — sysinfo_service_
        # health and the web UI read this; the code-drift-alarm task pushes the
        # same signal to the log.
        try:
            from okuro.system.code_version import detect_code_drift
            payload["code_drift"] = detect_code_drift()
        except Exception:
            payload["code_drift"] = None
        return JSONResponse(payload)

    async def drain_control(request: Request) -> Response:
        """POST: refuse new MCP calls (503) until the restart, at most
        relay_budget.HOLD_S. DELETE: serve again. Bearer-protected (only
        /health is open). Answers with what is still in flight, by name."""
        if request.method == "DELETE":
            lifted = drain.STATE.end()
            return JSONResponse({"lifted": lifted, **drain.health_fields()})
        drain.STATE.begin()
        fields = drain.health_fields()
        if fields["mcp_in_flight"]:
            log.warning("drain: %d call(s) in flight: %s", fields["mcp_in_flight"],
                        ", ".join(c["name"] for c in fields["mcp_in_flight_calls"]))
        return JSONResponse(fields)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        async with session_manager.run():
            if relay_manager is None:
                yield
            else:
                async with relay_manager.run():
                    yield

    middleware = [
        Middleware(BearerAuthMiddleware, token=token),
        Middleware(SessionContextMiddleware),
    ]

    routes: list = [
        Route("/health", endpoint=health, methods=["GET"]),
        Route(DRAIN_PATH, endpoint=drain_control, methods=["POST", "DELETE"]),
    ]
    if relay_manager is not None:
        # BEFORE the /mcp mount, which would otherwise match /mcp/relay/... and
        # hand it to the stateful manager. The bare path needs its own route:
        # a Mount matches only the path with a trailing segment.
        relay_app = _RelayApp(relay_manager)
        routes += [Route(RELAY_MOUNT, endpoint=relay_app), Mount(RELAY_MOUNT, app=relay_app)]
    routes.append(Mount(MCP_MOUNT, app=_asgi_for_manager(session_manager)))

    return Starlette(
        debug=False,
        routes=routes,
        middleware=middleware,
        lifespan=lifespan,
    )


def _asgi_for_manager(manager: StreamableHTTPSessionManager):
    """Wrap the session manager's handle_request as an ASGI app, behind the
    deploy drain's gate (503 before any handler while draining)."""

    async def app(scope: dict, receive: Any, send: Any) -> None:
        await drain.gated(scope, receive, send, manager.handle_request, mount="mcp")

    return app


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

async def serve(
    stop_event: asyncio.Event | None = None,
    host: str = DEFAULT_HOST,
    port: int | None = None,
    install_signal_handlers: bool = False,
) -> None:
    """Run the HTTP MCP server until ``stop_event`` is set.

    Used by :mod:`okuro.daemon` to host the MCP surface as an asyncio
    subtask alongside the cron scheduler — both tasks share the same
    ``stop_event`` so SIGTERM to the daemon process gracefully shuts both
    down.

    Args:
        stop_event: External shutdown signal. When set, uvicorn is asked
            to exit. If None, the coroutine runs until externally
            cancelled or signals fire (see ``install_signal_handlers``).
        host: Bind address — always loopback in production.
        port: Listen port. Defaults to :func:`resolve_port` (reads or
            allocates via ``~/.okuro/config.yaml``).
        install_signal_handlers: Only set to True when running
            standalone (``python -m okuro.mcp.http_server``). The daemon
            owns its own signal handling, so leave this False when
            spawning :func:`serve` as a subtask.
    """
    if port is None:
        port = resolve_port()

    server = build_mcp_server()
    # session_idle_timeout is load-bearing, not a nicety: the SDK evicts a
    # session from _server_instances only on an explicit client DELETE or after
    # this idle window. With it unset (the SDK default of None), a client that
    # drops without DELETE — a crashed CLI, a network blip, a reconnect that
    # mints a new session id — leaves its old session pinned forever. That makes
    # live_session_count climb monotonically, so /health.restart_safe latches to
    # False and restart_guard refuses every restart on top of sessions that no
    # longer exist. 600s comfortably exceeds any normal
    # request/SSE gap; a genuinely-idle live session that gets reaped simply
    # re-initializes on its next call (recoverable, the same cost as a restart).
    manager = StreamableHTTPSessionManager(
        app=server, json_response=False, stateless=False,
        session_idle_timeout=600,
    )
    # The thin relay's endpoint: the SAME server (one registry, one baseline),
    # a second manager. Stateless, so a daemon restart loses no transport
    # session — the shim owns the client's session, gate state is keyed by the
    # relay session id each request carries.
    relay_manager = StreamableHTTPSessionManager(
        app=server, json_response=False, stateless=True,
    )
    token = get_or_create_token()

    app = build_app(manager, token, relay_manager=relay_manager)
    config = uvicorn.Config(
        app=app,
        host=host,
        port=port,
        log_level="info",
        access_log=False,
    )
    uvicorn_server = uvicorn.Server(config)

    # Optional watcher task: when stop_event fires, flip
    # uvicorn.should_exit so .serve() returns gracefully.
    watcher: asyncio.Task | None = None
    if stop_event is not None:
        async def _watch_stop() -> None:
            await stop_event.wait()
            uvicorn_server.should_exit = True
        watcher = asyncio.create_task(_watch_stop(), name="mcp-http-stop-watch")

    if install_signal_handlers:
        loop = asyncio.get_running_loop()

        def _signal_shutdown() -> None:
            uvicorn_server.should_exit = True

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, _signal_shutdown)
            except NotImplementedError:
                pass

    log.info("uvicorn running on http://%s:%d%s (mcp http)", host, port, MCP_MOUNT)
    try:
        await uvicorn_server.serve()
    except OSError as exc:
        # BIND FAILURE. "[Errno 98] address already in use" names a port and
        # stops there, so the journal entry from the 2026-09-16 outage could
        # not distinguish "my own stale process" from "another account's
        # install". Resolve the holder the same way every client does and say
        # who it is, here, before the process exits.
        from okuro.system.install_identity import SERVICE_DAEMON, bind_failure_line

        log.error("%s", bind_failure_line(SERVICE_DAEMON, port, exc))
        raise
    finally:
        if watcher is not None and not watcher.done():
            watcher.cancel()
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass


# Back-compat alias — smoke_http_mcp.py and older callers import ``_serve``.
async def _serve(host: str, port: int) -> None:  # pragma: no cover - compat shim
    await serve(stop_event=None, host=host, port=port, install_signal_handlers=True)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    port = resolve_port()
    asyncio.run(serve(stop_event=None, host=DEFAULT_HOST, port=port, install_signal_handlers=True))


if __name__ == "__main__":
    main()
