# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The JSON-RPC methods okuro's MCP servers serve, and the -32601
#   "Method not found" answer for any other request — read from the MCP SDK's
#   own ClientRequest union, so the list can never drift from the SDK. Called
#   by the one ASGI gate every HTTP MCP mount runs through (drain.gated).
# index: ERR_METHOD_NOT_FOUND | def served_methods | def method_not_found
# AGENT_HEADER_END -->
"""Answer an unknown JSON-RPC method the way JSON-RPC 2.0 says: -32601.

WHY (todo d2da5348, class 6, measured 2026-11-24..28). Claude Code's MCP
client (SDK 1.27) opens every connection with a ``server/discover`` probe. The
SDK's server validates the request against the ``ClientRequest`` union BEFORE it
looks at the method, so an unknown method comes back -32602 "Invalid request
parameters" with 31 validation errors, not -32601. The client reads -32602 as a
broken server instead of an older one, so it never records okuro as a legacy
server and probes again on every connect (301 probes in the daemon journal on
2026-11-28, 30.7 % of its lines). On the stateful mounts (``/mcp``, ``/mcp/v1``)
each probe also opens an SDK session that nothing closes.

Answered here, before the SDK sees the request: no session, no validation, the
code the client expects.
"""

from __future__ import annotations

import json
import typing
from functools import lru_cache
from typing import Any, Optional

#: JSON-RPC 2.0: "The method does not exist / is not available."
ERR_METHOD_NOT_FOUND = -32601


@lru_cache(maxsize=1)
def served_methods() -> frozenset[str]:
    """Every request method the installed MCP SDK's server accepts — the
    ``method`` literals of ``mcp.types.ClientRequest`` (17 in SDK 1.27)."""
    from mcp import types

    union = types.ClientRequest.model_fields["root"].annotation
    methods: set[str] = set()
    for request_type in typing.get_args(union):
        methods.update(typing.get_args(request_type.model_fields["method"].annotation))
    return frozenset(methods)


def method_not_found(body: bytes) -> Optional[bytes]:
    """The -32601 reply for a single JSON-RPC request whose method no okuro MCP
    server serves, else None (a known method, a notification, a response, a
    batch, an unparsable body: the SDK answers those itself)."""
    try:
        message: Any = json.loads(body)
    except ValueError:
        return None
    if not isinstance(message, dict) or "id" not in message:
        return None
    method = message.get("method")
    if not isinstance(method, str) or method in served_methods():
        return None
    return json.dumps({
        "jsonrpc": "2.0",
        "id": message["id"],
        "error": {"code": ERR_METHOD_NOT_FOUND, "message": f"Method not found: {method}"},
    }, separators=(",", ":")).encode()


__all__ = ["ERR_METHOD_NOT_FOUND", "served_methods", "method_not_found"]
