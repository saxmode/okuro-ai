# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The thin relay's stdio shim — owns the client's MCP session and forwards each request to okuro-daemon's /mcp/relay.
# index:
#   constants (pinned equal to relay_identity / work_identity / http_server by tests)
#   class RelayConfig | def config_from_env | def relay_headers
#   outcomes (_Retry, _NotSent, _Lost) and JSON-RPC errors
#   class Shim (dispatch, hold, stream, list_changed)
#   stdio plumbing (_claim_stdout, _start_stdin_reader)
#   def run | def main
# AGENT_HEADER_END -->
"""The stdio shim of okuro's thin relay.

A client launches ``python -m okuro.mcp.server``; when the relay is on, that
process becomes this shim (:func:`okuro.mcp.server.run` decides). The shim
owns the client's stdio JSON-RPC session for the client's whole life and sends
each request as one POST to okuro-daemon's stateless ``/mcp/relay``. The tools
run in the daemon, so a deploy restarts the service under the session instead
of leaving the session on stale code.

What the client sees:

========================================  ====================================
Situation                                  Shim behaviour
========================================  ====================================
``initialize``                             forwarded once, answered by the shim
                                           with ``capabilities.tools.listChanged
                                           = true`` (SDK 1.27 says false, and
                                           Claude Code then ignores
                                           ``list_changed``)
``ping``                                   answered by the shim
client notifications                       kept (the shim owns the session)
daemon down or HTTP 503 BEFORE the call    HELD: retried up to :data:`HOLD_S`,
was sent (connect refused / 503)           then the call goes through; past the
                                           window, an error saying nothing ran
call lost AFTER it was sent (the daemon    honest JSON-RPC error: it may or may
went away mid-call)                        not have completed. Never retried
HTTP 401 / 403, isError results,           surfaced as they are, never retried:
JSON-RPC errors (e.g. unsupported          they will not change on a retry
protocol version)
a response from a NEW daemon process       reply first, then
(``x-okuro-instance`` changed)             ``notifications/tools/list_changed``
========================================  ====================================

Stdout carries JSON-RPC and nothing else: :func:`_claim_stdout` points fd 1
and ``sys.stdout`` at stderr, so a stray print cannot corrupt the session.

IMPORT RULE: stdlib and httpx only, plus :mod:`okuro.mcp.relay_budget` — an
stdlib-only leaf holding the one time budget this shim shares with the daemon's
deploy drain. A change to this file stales every running shim (they never
reload), so it stays small, and it must not drag okuro's modules into a process
meant to be ~35 MB. The header names, protocol number, session shape and env
allowlist are COPIES; tests/mcp/test_relay_shim.py pins them equal to
:mod:`okuro.mcp.relay_identity`, :mod:`okuro.sense.work_identity` and
:mod:`okuro.mcp.http_server`.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

import httpx

# The one okuro import (IMPORT RULE): a stdlib-only leaf, shared with the daemon.
from okuro.mcp.relay_budget import HOLD_S

log = logging.getLogger("okuro.mcp.relay")

# ---------------------------------------------------------------------------
# Constants — copies, pinned equal by tests (see module docstring)
# ---------------------------------------------------------------------------

HDR_SESSION = "x-okuro-relay-session"
HDR_PROTOCOL = "x-okuro-relay-protocol"
HDR_PROVIDER = "x-okuro-provider"
#: The pid of the client that started this shim (relay_identity.HDR_CLIENT_PID).
HDR_CLIENT_PID = "x-okuro-relay-client-pid"
ENV_HEADER_PREFIX = "x-okuro-env-"
#: The daemon process that answered (http_server.RELAY_INSTANCE_HEADER).
HDR_INSTANCE = "x-okuro-instance"
#: The relay protocol this shim speaks (relay_identity.RELAY_PROTOCOL_CURRENT).
RELAY_PROTOCOL = 1
#: The relay session id shape (relay_identity._SESSION_RE).
SESSION_PATTERN = r"[A-Za-z0-9_-]{1,128}"
#: Caller environment the daemon's gates read (work_identity.RELAY_ENV_ALLOWLIST).
#: Only these are forwarded, and only when set: the daemon refuses any other.
ENV_ALLOWLIST: frozenset[str] = frozenset({
    "OKURO_PROVIDER",
    "TM_PROVIDER",
    "OKURO_SESSION_TYPE",
    "TM_SESSION_TYPE",
    "OKURO_AGENT_NONINTERACTIVE",
    "OKURO_PARENT_SESSION_ID",
    "OKURO_SUBTASK_ROLE",
    "OKURO_LEGACY_ROLE_INJECTION",
    "OKURO_ALLOW_UNCONSULTED_WRITE",
    "OKURO_TASK_ID",
    "OKURO_SUBTASK_ID",
    "OKURO_DISPATCH_EPOCH",
    "OKURO_AGENT_PID",
    "OKURO_LEGACY_BOOTSTRAP",
})
#: Path of the relay mount, with the trailing slash the Mount serves directly.
RELAY_PATH = "/mcp/relay/"
#: Bearer token file under the okuro home (http_server.TOKEN_PATH.name).
TOKEN_FILE = "mcp_http_token"

#: Claude Code sets this in the environment of its stdio MCP children, and it
#: is stable for the session — the durable key the relay state is stored under.
CLIENT_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
PROVIDER_ENV = "OKURO_PROVIDER"
#: The OTHER CLIs okuro installs itself into (their MCP config sets
#: ``OKURO_PROVIDER`` to one of these). :data:`CLIENT_SESSION_ENV` names a
#: Claude Code session, and every process that session starts inherits it — an
#: `agy` or `codex` run from its Bash tool too, and that CLI's okuro shim after
#: it. A shim whose client is one of these therefore holds its Claude ANCESTOR's
#: id, and adopting it put both CLIs on one relay state: the nested CLI's
#: bootstrap took over the Claude session's id and provider, and the Claude
#: session's next log_progress was filed as antigravity-cli on the agy session
#: (todo d79f7b0c, 2026-11-08). Pinned to the telemetry provider set by
#: tests/mcp/test_relay_shim.py. Anything else (claude-code, an orchestrator
#: ``orch-<role>`` Claude subagent, unset) keeps the variable, as before.
NON_CLAUDE_CLIENTS: frozenset[str] = frozenset({"antigravity", "antigravity-cli", "codex", "cursor", "gemini"})
MCP_PROTOCOL_HEADER = "mcp-protocol-version"

# HOLD_S — how long a call that could not be SENT (503 during a deploy drain,
# or connection refused while the daemon restarts) is held before it is
# answered with an error — is NOT a copy: it is imported above from the one
# budget the daemon's drain also uses (HOLD_S >= drain cap + restart).
_BACKOFF_FIRST_S = 0.1
_BACKOFF_MAX_S = 0.5

#: JSON-RPC error codes the shim itself answers with (implementation range).
ERR_NOT_SENT = -32001
ERR_LOST = -32002
ERR_REFUSED = -32003
ERR_PARSE = -32700
ERR_INVALID = -32600

_SESSION_RE = re.compile(SESSION_PATTERN)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RelayConfig:
    """Everything one shim process sends with every call. Fixed at start."""

    url: str
    token_path: Path
    session: str
    session_source: str
    provider: Optional[str]
    env: Mapping[str, str] = field(default_factory=dict)
    protocol: int = RELAY_PROTOCOL
    hold_s: float = HOLD_S
    #: The client process that started this shim (its parent), or None.
    client_pid: Optional[int] = None


def _require_loopback(url: str) -> None:
    """The bearer goes to this URL, so it must be this machine."""
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(f"the okuro relay shim only talks to loopback, not {host!r}")


def config_from_env(
    url: str,
    token_path: Path | str,
    environ: Optional[Mapping[str, str]] = None,
    hold_s: float = HOLD_S,
    parent_pid: Optional[int] = None,
) -> RelayConfig:
    """The shim's configuration from its own environment.

    The session id is ``CLAUDE_CODE_SESSION_ID`` when it has the relay shape
    and the client is not another CLI (:data:`NON_CLAUDE_CLIENTS`, whose copy
    of the variable was inherited from a Claude Code ancestor), else a uuid
    minted once here, for this process's life.

    The client pid is this process's parent, read ONCE here: the client starts
    the shim as its own stdio child (measured 2026-11-27: the parent of every
    running shim was its ``claude`` or ``codex`` process). Read per call it
    would turn into init or a subreaper once the client died, and name a live
    process for a dead chat. A parent pid of 1 or less is no client.
    """
    _require_loopback(url)
    env = os.environ if environ is None else environ
    session = (env.get(CLIENT_SESSION_ENV) or "").strip()
    source = CLIENT_SESSION_ENV
    client = (env.get(PROVIDER_ENV) or "").strip()
    if session and client in NON_CLAUDE_CLIENTS:
        log.info("%s is set but this client is %s, so it names a Claude Code "
                 "ancestor's session; minting a relay session id instead",
                 CLIENT_SESSION_ENV, client)
        session = ""
    if not _SESSION_RE.fullmatch(session):
        if session:
            log.warning("%s is not 1-128 letters, digits, '-' or '_'; minting a "
                        "relay session id instead", CLIENT_SESSION_ENV)
        session, source = uuid.uuid4().hex, "minted"
    forwarded = {name: env[name] for name in sorted(ENV_ALLOWLIST) if name in env}
    ppid = os.getppid() if parent_pid is None else parent_pid
    return RelayConfig(
        url=url,
        token_path=Path(token_path),
        session=session,
        session_source=source,
        provider=env.get(PROVIDER_ENV),
        env=forwarded,
        hold_s=hold_s,
        client_pid=ppid if ppid > 1 else None,
    )


def relay_headers(cfg: RelayConfig) -> dict[str, str]:
    """The identity headers every relay POST carries (never the bearer)."""
    headers = {HDR_SESSION: cfg.session, HDR_PROTOCOL: str(cfg.protocol)}
    if cfg.provider is not None:
        headers[HDR_PROVIDER] = cfg.provider
    if cfg.client_pid is not None:
        headers[HDR_CLIENT_PID] = str(cfg.client_pid)
    for name, value in cfg.env.items():
        headers[ENV_HEADER_PREFIX + name.lower().replace("_", "-")] = value
    return headers


# ---------------------------------------------------------------------------
# Outcomes of one attempt
# ---------------------------------------------------------------------------

class _Retry(Exception):
    """The call did not reach a handler (connect refused, 503): safe to resend."""


class _NotSent(Exception):
    """Held for the whole window and never sent."""


class _Lost(Exception):
    """Sent, then the connection died: it may or may not have run."""


def _error(rid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _lost_sentence(cause: str) -> str:
    return (f"The okuro service went away while this call was running ({cause}), "
            "so the call may or may not have completed. Check its effect before "
            "repeating it.")


def _excerpt(data: bytes, limit: int = 300) -> str:
    text = data.decode("utf-8", errors="replace").strip()
    return text if len(text) <= limit else text[:limit] + "…"


async def _sse_data(resp: httpx.Response):
    """The ``data`` of each server-sent event in ``resp``."""
    lines: list[str] = []
    async for line in resp.aiter_lines():
        if line == "":
            if lines:
                yield "\n".join(lines)
                lines = []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if name == "data":
            lines.append(value[1:] if value.startswith(" ") else value)
    if lines:
        yield "\n".join(lines)


# ---------------------------------------------------------------------------
# The shim
# ---------------------------------------------------------------------------

class Shim:
    """One client session, relayed. ``write`` takes one encoded JSON-RPC line."""

    def __init__(self, cfg: RelayConfig, write: Callable[[bytes], None]) -> None:
        self.cfg = cfg
        self._write = write
        self._identity = relay_headers(cfg)
        self._client: Optional[httpx.AsyncClient] = None
        self._tasks: set[asyncio.Task] = set()
        self._instance: Optional[str] = None
        self._list_changed_due = False
        self._mcp_protocol: Optional[str] = None

    # -- output -------------------------------------------------------------

    def emit(self, message: dict) -> None:
        # ensure_ascii: one line of plain ASCII whatever the payload holds.
        self._write(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")

    # -- input --------------------------------------------------------------

    async def serve(self, lines: "asyncio.Queue[Optional[bytes]]") -> None:
        """Pump client lines until stdin closes, then drop what is in flight."""
        # No keep-alive: a pooled connection to a daemon that restarted fails
        # AFTER the request was written, which reads as a lost call. A fresh
        # loopback connection fails at connect instead, which is safely held.
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=None, write=30.0, pool=None),
            limits=httpx.Limits(max_keepalive_connections=0, max_connections=None),
            trust_env=False,
        ) as client:
            self._client = client
            while True:
                raw = await lines.get()
                if raw is None:
                    break
                self.handle_line(raw)
            # stdin closed: the client is leaving and reads no more answers.
            for task in list(self._tasks):
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def handle_line(self, raw: bytes) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            message = json.loads(raw)
        except ValueError as exc:
            log.warning("unparseable line from the client: %s", exc)
            self.emit(_error(None, ERR_PARSE, f"Parse error: {exc}"))
            return
        for item in message if isinstance(message, list) else [message]:
            self._dispatch(item)

    def _dispatch(self, message: Any) -> None:
        if not isinstance(message, dict):
            self.emit(_error(None, ERR_INVALID, "Invalid request: not a JSON object"))
            return
        method = message.get("method")
        if method is None:
            log.warning("dropped a response from the client (id=%r): okuro sends "
                        "clients no requests", message.get("id"))
            return
        if "id" not in message:
            # notifications/initialized, cancelled, …: the shim owns the session.
            return
        if method == "ping":
            self.emit({"jsonrpc": "2.0", "id": message["id"], "result": {}})
            return
        task = asyncio.create_task(self._forward(message))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- one request --------------------------------------------------------

    async def _forward(self, message: dict) -> None:
        rid = message["id"]
        try:
            reply = await self._exchange(message)
        except _NotSent as exc:
            reply = _error(rid, ERR_NOT_SENT, str(exc))
        except _Lost as exc:
            log.warning("call id=%r lost in flight: %s", rid, exc)
            reply = _error(rid, ERR_LOST, str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a shim fault must answer, never hang
            log.exception("relay shim fault on call id=%r", rid)
            reply = _error(rid, ERR_LOST, _lost_sentence(f"shim fault {type(exc).__name__}"))
        if message.get("method") == "initialize":
            self._adopt_initialize(reply)
        self.emit(reply)
        if self._list_changed_due:
            self._list_changed_due = False
            self.emit({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    def _adopt_initialize(self, reply: dict) -> None:
        """Advertise ``tools.listChanged`` and keep the negotiated version."""
        result = reply.get("result")
        if not isinstance(result, dict):
            return
        caps = result.get("capabilities")
        if not isinstance(caps, dict):
            caps = result["capabilities"] = {}
        tools = caps.get("tools")
        if not isinstance(tools, dict):
            tools = caps["tools"] = {}
        tools["listChanged"] = True
        version = result.get("protocolVersion")
        if isinstance(version, str) and version:
            self._mcp_protocol = version

    async def _exchange(self, message: dict) -> dict:
        """POST ``message``; hold while it cannot be sent, at most ``hold_s``."""
        rid = message["id"]
        body = json.dumps(message, separators=(",", ":")).encode("utf-8")
        start = time.monotonic()
        deadline = start + self.cfg.hold_s
        delay = _BACKOFF_FIRST_S
        held = False
        while True:
            try:
                reply = await self._attempt(rid, body)
            except _Retry as exc:
                now = time.monotonic()
                if not held:
                    held = True
                    log.warning("okuro service unavailable (%s); holding call id=%r "
                                "for up to %g s", exc, rid, self.cfg.hold_s)
                if now >= deadline:
                    raise _NotSent(
                        f"The okuro service did not take this call for "
                        f"{self.cfg.hold_s:g} s ({exc}). It was never sent, so "
                        "nothing ran. The daemon may be down: `systemctl --user "
                        "status okuro-daemon`.") from None
                await asyncio.sleep(min(delay, deadline - now))
                delay = min(delay * 2, _BACKOFF_MAX_S)
                continue
            if held:
                log.warning("released call id=%r after %.0f ms held", rid,
                            (time.monotonic() - start) * 1000)
            return reply

    def _note_instance(self, value: Optional[str]) -> None:
        if not value:
            return
        if self._instance is not None and value != self._instance:
            log.warning("okuro service restarted; telling the client to re-fetch tools")
            self._list_changed_due = True
        self._instance = value

    async def _attempt(self, rid: Any, body: bytes) -> dict:
        """One POST. Returns the reply for ``rid``; relays what comes before it."""
        try:
            token = self.cfg.token_path.read_text().strip()
        except OSError as exc:
            return _error(rid, ERR_REFUSED, (
                f"The okuro relay shim could not read its bearer token file "
                f"{self.cfg.token_path} ({type(exc).__name__}). Restart the okuro "
                "daemon, which writes it, then reconnect this MCP server."))
        headers = {
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            **self._identity,
        }
        if self._mcp_protocol:
            headers[MCP_PROTOCOL_HEADER] = self._mcp_protocol
        assert self._client is not None
        try:
            async with self._client.stream("POST", self.cfg.url, content=body,
                                           headers=headers) as resp:
                self._note_instance(resp.headers.get(HDR_INSTANCE))
                return await self._read_reply(rid, resp)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise _Retry(type(exc).__name__) from None
        except httpx.TransportError as exc:
            raise _Lost(_lost_sentence(type(exc).__name__)) from None
        except UnicodeEncodeError:
            # Raised while building the request, so nothing was sent.
            return _error(rid, ERR_REFUSED, (
                "The okuro relay shim cannot send this session's identity: a "
                "forwarded environment value is not plain ASCII. Nothing was sent."))

    async def _read_reply(self, rid: Any, resp: httpx.Response) -> dict:
        status = resp.status_code
        if status == 503:
            raise _Retry("HTTP 503")
        if status in (401, 403):
            detail = _excerpt(await resp.aread())
            return _error(rid, ERR_REFUSED, (
                f"The okuro service refused this call with HTTP {status} "
                f"({detail}). A retry would get the same answer."))
        if status != 200:
            data = await resp.aread()
            try:
                parsed = json.loads(data)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                # A JSON-RPC refusal (e.g. an unsupported protocol version):
                # surfaced as the service wrote it, under this call's id.
                return {"jsonrpc": "2.0", "id": rid, "error": parsed["error"]}
            return _error(rid, ERR_REFUSED, (
                f"The okuro service answered HTTP {status}: {_excerpt(data)}"))
        if "text/event-stream" in resp.headers.get("content-type", ""):
            async for data in _sse_data(resp):
                reply = self._take(rid, data)
                if reply is not None:
                    return reply
            raise _Lost(_lost_sentence("the stream ended before the reply"))
        reply = None
        parsed = json.loads(await resp.aread())
        for item in parsed if isinstance(parsed, list) else [parsed]:
            found = self._take(rid, item)
            reply = reply or found
        if reply is None:
            raise _Lost(_lost_sentence("the answer held no reply"))
        return reply

    def _take(self, rid: Any, item: Any) -> Optional[dict]:
        """The reply to ``rid``, or None after relaying/dropping ``item``."""
        if isinstance(item, str):
            if not item.strip():
                return None
            try:
                item = json.loads(item)
            except ValueError:
                log.warning("dropped an unparseable event from the okuro service")
                return None
        if not isinstance(item, dict):
            return None
        if "method" not in item:
            if item.get("id") == rid:
                return item
            log.warning("dropped a reply for id=%r while waiting for id=%r",
                        item.get("id"), rid)
            return None
        if "id" in item:
            log.warning("dropped server request %r: the relay has no way back for "
                        "its answer", item.get("method"))
            return None
        self.emit(item)  # progress heartbeat, log message, …
        return None


# ---------------------------------------------------------------------------
# stdio plumbing
# ---------------------------------------------------------------------------

def _claim_stdout() -> Callable[[bytes], None]:
    """Keep the real stdout for JSON-RPC; send fd 1 and ``sys.stdout`` to stderr."""
    sys.stdout.flush()
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    lock = threading.Lock()

    def write(line: bytes) -> None:
        with lock:
            out.write(line)
            out.flush()

    return write


def _start_stdin_reader(loop: asyncio.AbstractEventLoop,
                        queue: "asyncio.Queue[Optional[bytes]]", fd: int = 0) -> None:
    """Read client lines on a thread; ``None`` marks stdin closed.

    Raw ``os.read`` on the fd, not ``sys.stdin.buffer``: a daemon thread
    parked inside a BufferedReader holds its lock, which can abort the
    interpreter at exit.
    """
    def put(item: Optional[bytes]) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:  # loop already closed
            pass

    def pump() -> None:
        buf = bytearray()
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                start = len(buf)
                buf += chunk
                while (nl := buf.find(b"\n", start)) >= 0:
                    put(bytes(buf[:nl + 1]))
                    del buf[:nl + 1]
                    start = 0
            if buf:
                put(bytes(buf))
        except OSError:
            pass
        finally:
            put(None)

    threading.Thread(target=pump, name="okuro-relay-stdin", daemon=True).start()


def _log_to_stderr() -> None:
    if log.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


async def _amain(cfg: RelayConfig, write: Callable[[bytes], None]) -> None:
    queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
    _start_stdin_reader(asyncio.get_running_loop(), queue, sys.stdin.fileno())
    await Shim(cfg, write).serve(queue)


def run(url: str, token_path: Path | str, *, hold_s: float = HOLD_S) -> None:
    """Be the shim for this process's stdio until the client closes stdin."""
    _log_to_stderr()
    cfg = config_from_env(url, token_path, hold_s=hold_s)
    write = _claim_stdout()
    log.info("okuro relay shim up: upstream %s, session from %s, relay protocol %d, "
             "%d env name(s) forwarded", cfg.url, cfg.session_source, cfg.protocol,
             len(cfg.env))
    asyncio.run(_amain(cfg, write))


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m okuro.mcp.relay",
        description="okuro's stdio relay shim. Clients start it through "
                    "`python -m okuro.mcp.server`; this entry is for tests and "
                    "debugging.")
    parser.add_argument("--url", required=True, help="the daemon's /mcp/relay/ URL")
    parser.add_argument("--token-file", required=True, help="bearer token file")
    parser.add_argument("--hold-s", type=float, default=HOLD_S)
    args = parser.parse_args(argv)
    run(args.url, args.token_file, hold_s=args.hold_s)


if __name__ == "__main__":
    main()
