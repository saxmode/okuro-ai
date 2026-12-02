# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The relay's per-request identity — header contract between the stdio shim and /mcp/relay.
# index:
#   constants (header names, protocol floor, scope marker)
#   class RelayRefusal
#   class RelayIdentity
#   def relay_peer_refusal
#   def is_relay_request
#   def parse_relay_headers
#   def bind_relay_identity
# AGENT_HEADER_END -->
"""Who is calling through ``/mcp/relay``, read from the request and nothing else.

The relay endpoint is stateless: every POST is a fresh MCP transport, so the
connection names no session. The stdio shim (P3) runs in the CLIENT's process
tree and states the session on every call instead:

* ``X-Okuro-Relay-Session`` — REQUIRED. The client session id (Claude Code's
  ``CLAUDE_CODE_SESSION_ID``, or a uuid the shim mints). Keys gate state as
  ``relay:<sid>``. A call without it is refused; it never falls back to the
  process-wide ``"stdio"`` dict, which under the daemon is shared by everyone.
* ``X-Okuro-Relay-Protocol`` — REQUIRED integer, at least
  :data:`RELAY_PROTOCOL_MIN`. A shim older than that is refused with the
  remedy (reconnect, which starts the current shim).
* ``X-Okuro-Provider`` — optional; the provider label, bound as the caller's
  ``OKURO_PROVIDER``.
* ``X-Okuro-Relay-Client-Pid`` — optional; the pid of the client process that
  started the shim. The chat's agent row carries it, so the session-hygiene
  reaper ends a chat whose client died at its next 5-minute sweep instead of
  after the 30-minute heartbeat timeout (todo 57963c2e). It is a liveness hint,
  never an identity: the agent stays keyed on the relay session. A shim that
  does not send it (older than this) keeps the timeout. A malformed value is
  refused like every other header.
* ``X-Okuro-Env-<NAME>`` — optional, one per forwarded environment variable,
  ``_`` written as ``-``. ``<NAME>`` must be in
  :data:`okuro.sense.work_identity.RELAY_ENV_ALLOWLIST`; any other name is
  refused, never ignored.

Everything here is read from HTTP headers. Tool ARGUMENTS never reach this
module, so no tool call can set an identity field.

The values only SELECT state and describe the caller; authentication is the
daemon's bearer token plus the loopback peer check, both applied before the
MCP manager sees the request.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

#: ASGI scope key the relay mount sets; only that mount can produce it.
RELAY_SCOPE_KEY = "okuro.relay"

HDR_SESSION = "x-okuro-relay-session"
HDR_PROTOCOL = "x-okuro-relay-protocol"
HDR_PROVIDER = "x-okuro-provider"
HDR_CLIENT_PID = "x-okuro-relay-client-pid"
ENV_HEADER_PREFIX = "x-okuro-env-"

#: The oldest shim protocol this service serves.
RELAY_PROTOCOL_MIN = 1
#: The protocol this service was written against. A higher number from a newer
#: shim is served: anything it adds that this service does not know is an
#: unknown header, and unknown env names are refused on their own terms.
RELAY_PROTOCOL_CURRENT = 1

_SESSION_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ENV_NAME_RE = re.compile(r"[A-Z0-9_]{1,64}")
_MAX_VALUE_LEN = 512
#: A pid: positive, at most 10 digits (Linux pid_max is 2**22; Windows pids
#: are 32-bit).
_PID_RE = re.compile(r"[1-9][0-9]{0,9}")

#: The remedy every refusal names. The shim is the client's child process, so
#: reconnecting the server in the client is what starts the current one.
_RECONNECT = (
    "Reconnect the okuro MCP server in the client (Claude Code: "
    "`/mcp reconnect okuro`), which starts the current okuro shim."
)


class RelayRefusal(Exception):
    """A relay request okuro will not serve. ``sentence`` is shown as-is."""

    def __init__(self, code: str, sentence: str) -> None:
        super().__init__(sentence)
        self.code = code
        self.sentence = sentence


@dataclass(frozen=True)
class RelayIdentity:
    session: str
    protocol: int
    env: Mapping[str, str] = field(default_factory=dict)
    client_pid: Optional[int] = None


def relay_peer_refusal(scope: Mapping[str, Any]) -> Optional[str]:
    """The sentence refusing this peer, or None when it is a local client.

    Defence in depth. okuro-daemon binds 127.0.0.1 today, so no other peer can
    connect; this keeps the relay local if that bind ever changes. A request
    that came through a proxy is refused too: its real peer is not this
    machine's client, and a proxy on loopback would otherwise look local.
    """
    client = scope.get("client")
    host = client[0] if client else None
    if not host:
        return ("The okuro relay serves only clients on this machine, and this "
                "request carried no peer address.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (f"The okuro relay serves only clients on this machine; the peer "
                f"{host!r} is not a loopback address.")
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if not ip.is_loopback:
        return (f"The okuro relay serves only clients on this machine; this "
                f"request came from {ip}.")
    for raw_name, _value in scope.get("headers") or ():
        if raw_name.lower() in (b"forwarded", b"x-forwarded-for", b"x-real-ip"):
            return ("The okuro relay serves only direct clients on this machine; "
                    "this request came through a proxy.")
    return None


def is_relay_request(request: Any) -> bool:
    """True when this MCP request arrived through the ``/mcp/relay`` mount."""
    scope = getattr(request, "scope", None)
    return isinstance(scope, Mapping) and bool(scope.get(RELAY_SCOPE_KEY))


def _one(headers: Any, name: str) -> Optional[str]:
    """The single value of header ``name``; a repeated header is refused."""
    if hasattr(headers, "getlist"):          # starlette (the live request)
        values = headers.getlist(name)
    elif hasattr(headers, "get_list"):       # httpx
        values = headers.get_list(name)
    else:
        values = [headers[name]] if name in headers else []
    if len(values) > 1:
        raise RelayRefusal(
            "relay_header_repeated",
            f"The okuro relay refused this call: header {name} was sent "
            f"{len(values)} times, and okuro will not pick one. {_RECONNECT}",
        )
    return values[0] if values else None


def _check_value(header: str, value: str) -> str:
    value = value.strip()
    if len(value) > _MAX_VALUE_LEN or not value.isprintable():
        raise RelayRefusal(
            "relay_header_value",
            f"The okuro relay refused this call: header {header} is longer than "
            f"{_MAX_VALUE_LEN} characters or holds control characters. {_RECONNECT}",
        )
    return value


def parse_relay_headers(headers: Any) -> RelayIdentity:
    """Read the relay identity from request headers, or raise RelayRefusal."""
    from okuro.sense.work_identity import RELAY_ENV_ALLOWLIST

    session = _one(headers, HDR_SESSION)
    session = session.strip() if session else ""
    if not session:
        raise RelayRefusal(
            "relay_session_missing",
            "The okuro relay refused this call: it carried no "
            "X-Okuro-Relay-Session header, so okuro cannot tell which session "
            f"it belongs to and will not guess. {_RECONNECT}",
        )
    if not _SESSION_RE.fullmatch(session):
        raise RelayRefusal(
            "relay_session_shape",
            "The okuro relay refused this call: X-Okuro-Relay-Session must be "
            f"1-128 letters, digits, '-' or '_'. {_RECONNECT}",
        )

    raw_protocol = _one(headers, HDR_PROTOCOL)
    try:
        protocol = int((raw_protocol or "").strip())
    except ValueError:
        raise RelayRefusal(
            "relay_protocol_missing",
            "The okuro relay refused this call: X-Okuro-Relay-Protocol is "
            f"missing or not a whole number. {_RECONNECT}",
        ) from None
    if protocol < RELAY_PROTOCOL_MIN:
        raise RelayRefusal(
            "relay_protocol_too_old",
            f"The okuro relay refused this call: this session's okuro shim speaks "
            f"relay protocol {protocol}, and this okuro service needs at least "
            f"{RELAY_PROTOCOL_MIN}. {_RECONNECT}",
        )

    env: dict[str, str] = {}
    names = {k.lower() for k in headers.keys()}
    for header in sorted(names):
        if not header.startswith(ENV_HEADER_PREFIX):
            continue
        name = header[len(ENV_HEADER_PREFIX):].upper().replace("-", "_")
        if not _ENV_NAME_RE.fullmatch(name) or name not in RELAY_ENV_ALLOWLIST:
            raise RelayRefusal(
                "relay_env_unknown",
                f"The okuro relay refused this call: header {header} forwards "
                f"`{name}`, which is not an environment variable okuro's gates "
                f"read. Allowed: {', '.join(sorted(RELAY_ENV_ALLOWLIST))}. "
                f"{_RECONNECT}",
            )
        env[name] = _check_value(header, _one(headers, header) or "")

    provider = _one(headers, HDR_PROVIDER)
    if provider is not None:
        provider = _check_value(HDR_PROVIDER, provider)
        forwarded = env.get("OKURO_PROVIDER")
        if forwarded is not None and forwarded != provider:
            raise RelayRefusal(
                "relay_provider_conflict",
                "The okuro relay refused this call: X-Okuro-Provider says "
                f"{provider!r} and the forwarded OKURO_PROVIDER says "
                f"{forwarded!r}, and okuro will not pick one. {_RECONNECT}",
            )
        env["OKURO_PROVIDER"] = provider

    client_pid = None
    raw_pid = _one(headers, HDR_CLIENT_PID)
    if raw_pid is not None:
        raw_pid = raw_pid.strip()
        if not _PID_RE.fullmatch(raw_pid):
            raise RelayRefusal(
                "relay_client_pid_shape",
                "The okuro relay refused this call: X-Okuro-Relay-Client-Pid must "
                f"be a positive whole number. {_RECONNECT}",
            )
        client_pid = int(raw_pid)

    return RelayIdentity(session=session, protocol=protocol, env=env,
                         client_pid=client_pid)


def bind_relay_identity(identity: RelayIdentity) -> Callable[[], None]:
    """Bind ``identity`` for the current call. Returns the function that unbinds.

    Binds the gate-state key (``relay:<sid>``) and the relay base that caller
    adoption returns to, the caller's environment for every gate read, and an
    explicit "no dispatch identity from a session row" so nothing bound by an
    outer context can leak into this call.
    """
    from okuro.sense.session_state import (
        current_session_id,
        relay_base_session,
        relay_call_finished,
        relay_call_started,
        relay_client_pid,
        relay_protocol,
        relay_state_key,
    )
    from okuro.sense.work_identity import (
        bind_caller_env,
        current_caller_env,
        current_work_identity,
    )

    key = relay_state_key(identity.session)
    tokens = [
        (current_session_id, current_session_id.set(key)),
        (relay_base_session, relay_base_session.set(key)),
        (relay_protocol, relay_protocol.set(identity.protocol)),
        (relay_client_pid, relay_client_pid.set(identity.client_pid)),
        (current_work_identity, current_work_identity.set(None)),
        (current_caller_env, bind_caller_env(dict(identity.env))),
    ]
    # In flight until unbound: the idle sweep never evicts the dict of a
    # session with a call still running (session_state.evict_idle_relay_states).
    relay_call_started(key)

    def _reset() -> None:
        relay_call_finished(key)
        for var, token in reversed(tokens):
            var.reset(token)

    return _reset


__all__ = [
    "ENV_HEADER_PREFIX",
    "HDR_CLIENT_PID",
    "HDR_PROTOCOL",
    "HDR_PROVIDER",
    "HDR_SESSION",
    "RELAY_PROTOCOL_CURRENT",
    "RELAY_PROTOCOL_MIN",
    "RELAY_SCOPE_KEY",
    "RelayIdentity",
    "RelayRefusal",
    "bind_relay_identity",
    "is_relay_request",
    "parse_relay_headers",
    "relay_peer_refusal",
]
