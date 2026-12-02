# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: claude's OWN tools (Bash/Edit/Write/…) behind okuro's approval gate —
#   the host side of the CLI's stdio permission prompt.
# index:
#   imports
#   PERMISSION_PROMPT_ARGS / chat_permission_settings
#   class NativeDecision
#   async def decide
#   def control_response
# AGENT_HEADER_END -->
"""claude's built-in tools behind okuro's approval gate (owner ruling 1, 2026-10-13).

THE MECHANISM, MEASURED. ``claude -p --permission-mode default
--permission-prompt-tool stdio`` with stream-json in and out: when a tool
needs permission the CLI writes a ``control_request`` (``subtype:
can_use_tool``, ``tool_name``, ``input``, ``tool_use_id``) to stdout and
WAITS for a ``control_response`` on stdin. Probe 2026-10-13, claude 2.1.296,
haiku, two turns, $0.0023: ``Write`` raised the request 10 ms after its
``tool_use``; a ``deny`` came back to the model as an error tool_result with
okuro's message and no file was written. The read-only ``echo`` ran without a
request — the CLI auto-allows commands it classifies as read-only — so the
chat spawn adds ``permissions.ask`` for the tools the owner named, which makes
the CLI ask the host for EVERY call of them and leaves the decision to okuro.

WHY NOT THE ALTERNATIVES.
  * ``--permission-prompt-tool <mcp tool>`` — the same request, but as an MCP
    round trip to ourselves, bounded by the CLI's MCP call timeout, and the
    permission tool would itself pass through okuro's dispatcher and gate.
  * A PreToolUse hook returning ask/allow/deny — a shell process that would
    have to block on an HTTP long-poll for a human, with the hook timeout as
    the ceiling, and no session identity except what the env smuggles in.
The adapter already owns the CLI's stdin and stdout; the stdio prompt keeps
the whole round trip inside the process that spawned it.

ONE GATE, ONE CARD. The decision is :meth:`ApprovalGate.consult` — the same
tier matrix, per-session overrides, audit row and ``tool_approval_required``
event an okuro MCP tool gets — keyed by the CLI's ``tool_use_id``, which is
also the ``call_id`` of the card the adapter already opened for that
``tool_use``. So the card the user approves is the card they are looking at,
and ``POST /api/sessions/{id}/approve`` resolves it unchanged.

okuro's OWN tools never come through here: ``mcp__okuro__*`` is allowed in the
spawn's settings, and :func:`decide` allows it outright if it ever arrives —
okuro's ``/mcp/v1`` gate decides those, and asking twice would be two cards
for one call.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: argv for the stdio permission prompt (appended by the adapter).
PERMISSION_PROMPT_ARGS: tuple[str, ...] = ("--permission-prompt-tool", "stdio")

#: Built-ins the CLI must ALWAYS ask about — its own read-only classifier
#: would otherwise run ``ls``/``echo`` without a word to okuro (measured).
ASK_NATIVE_TOOLS: tuple[str, ...] = ("Bash", "Edit", "Write", "NotebookEdit")


def chat_permission_settings(mcp_server_key: str) -> dict[str, Any]:
    """The ``permissions`` block a gated chat spawn merges into ``--settings``.

    ``allow`` lets okuro's own MCP tools through the CLI unasked (okuro's gate
    asks); ``ask`` forces every call of the named built-ins to the host.
    """
    return {
        "allow": [f"mcp__{mcp_server_key}"],
        "ask": list(ASK_NATIVE_TOOLS),
    }


@dataclass
class NativeDecision:
    allow: bool
    status: str  # auto | approved | edited | denied | timeout | passthrough
    args: dict[str, Any] = field(default_factory=dict)
    message: str = ""


async def decide(
    *,
    session_id: str,
    tool_name: str,
    tool_input: Optional[dict[str, Any]],
    tool_use_id: Optional[str],
    mcp_server_key: str = "okuro",
) -> NativeDecision:
    """Run one built-in tool call through okuro's gate. Never raises.

    Fails CLOSED: anything that breaks while deciding is a deny the model
    sees, never a silent allow.
    """
    args = dict(tool_input or {})
    if tool_name.startswith(f"mcp__{mcp_server_key}__"):
        return NativeDecision(True, "passthrough", args)
    try:
        from okuro.mcp._registry import _session_approval_overrides, _session_is_agentic
        from okuro.sense.approval_gate import get_gate
        from okuro.sense.tool_tiers import (
            apply_session_overrides,
            load_tier_overrides,
            merge_tier_rules,
            resolve_tool_policy,
        )

        if _session_is_agentic(session_id):
            # Same doctrine as okuro's dispatcher: nobody is at the gate of an
            # agentic session, so asking would deadlock it.
            return NativeDecision(True, "agentic_auto", args)
        rule_overrides, policy_overrides = load_tier_overrides()
        tier, policy = resolve_tool_policy(
            tool_name,
            args,
            rule_overrides=merge_tier_rules(rule_overrides),
            policy_overrides=policy_overrides,
        )
        policy = apply_session_overrides(
            tool_name, policy, _session_approval_overrides(session_id)
        )
        decision = await get_gate().consult(
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            tier=tier,
            policy=policy,
            invocation_id=tool_use_id or None,
        )
    except Exception as exc:  # noqa: BLE001 — fail closed
        logger.exception("native_approval: deciding %s failed (session=%s)", tool_name, session_id)
        return NativeDecision(False, "error", args, f"okuro could not decide on {tool_name}: {exc}")
    if decision.allow:
        return NativeDecision(True, decision.status, dict(decision.args))
    from okuro.sense.approval_gate import declined_detail

    return NativeDecision(
        False,
        decision.status,
        args,
        f"okuro approval: {declined_detail(tool_name, decision.status)}",
    )


def control_response(request_id: str, decision: NativeDecision) -> dict[str, Any]:
    """The stdin envelope answering one ``can_use_tool`` request."""
    if decision.allow:
        inner: dict[str, Any] = {"behavior": "allow", "updatedInput": decision.args}
    else:
        inner = {"behavior": "deny", "message": decision.message or "denied by okuro"}
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": inner},
    }


def control_error(request_id: str, error: str) -> dict[str, Any]:
    """Answer a control request okuro does not handle, so the CLI never hangs."""
    return {
        "type": "control_response",
        "response": {"subtype": "error", "request_id": request_id, "error": error},
    }


__all__ = [
    "ASK_NATIVE_TOOLS",
    "NativeDecision",
    "PERMISSION_PROMPT_ARGS",
    "chat_permission_settings",
    "control_error",
    "control_response",
    "decide",
]
