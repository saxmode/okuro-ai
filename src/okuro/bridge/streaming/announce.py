# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One announcer per tool call — which side of an inline session owns a tool card.
# index:
#   class AnnouncementPolicy
#   class AdapterAnnouncementFilter
# AGENT_HEADER_END -->
"""Who announces a tool call in an inline session.

THE DEFECT THIS EXISTS TO END. An inline session has two independent
announcers and, until this module, no shared identity between them:

* the provider's stream adapter announces every tool call the CLI makes,
  keyed by the CLI's own call id (``toolu_…`` for claude, ``call_…`` for
  codex, the model's id for the local loop);
* okuro's MCP dispatcher announces every call that reaches the session's
  own ``/mcp/v1`` mount, keyed by its ``invocation_id``.

An okuro tool called from a chat is BOTH. The browser keys tool cards by
``call_id`` (``lib/inline-reducer.ts``), so it drew two cards for one call.
Measured live 2026-09-23 on local (session 61f9565a…, seq 5/6) and on
claude (session d7c5eb1a…, seq 28/30).

THE RULE. **A call that reaches okuro's dispatcher is announced by okuro;
everything else is announced by the CLI's adapter.** Note "reaches", not
"is gated": measurement showed two calls that reach okuro and are never
gated — one refused by the middleware before the gate runs (claude session
d7c5eb1a… seq 9), and every call in an agentic session, where the gate is
skipped on purpose. Both still get their card from okuro, because okuro is
the only side that knows their result and outcome.

WHY A POLICY OBJECT AND NOT A NAME TEST PER ADAPTER. The *mechanism* is
one thing and lives here; only the *naming* is per-provider, because each
CLI decorates okuro's tools its own way:

    claude        ``mcp__okuro__read_memory``      (mcp-config server key)
    codex / agy   ``mcp_server="okuro-inline-…"``  (per-session config key)
    local         ``read_memory`` + ``mcp_server`` set by the surface

So each adapter declares its wiring in ONE expression
(:class:`AnnouncementPolicy`) and routes its ``_emit`` through ONE filter
(:class:`AdapterAnnouncementFilter`). A new adapter that forgets is caught
by ``tests/bridge/streaming/test_announcement_identity.py``.

SUPPRESSION IS AT ``_emit``, NOT AT THE BUS. Each adapter writes its own
transcript, and the SSE route replays that transcript on reconnect — a bus
filter would hide the duplicate from a live viewer and show it again after
a refresh.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

#: Event types a filter may suppress. Everything else (tokens, status,
#: usage, errors) belongs to the adapter unconditionally.
TOOL_EVENT_TYPES: frozenset[str] = frozenset(
    {"tool_call_start", "tool_approval_required", "tool_call_done"}
)


@dataclass(frozen=True)
class AnnouncementPolicy:
    """How ONE adapter recognises a call that goes to okuro's own mount.

    ``server_key``
        The MCP server key the adapter wired okuro's per-session
        ``/mcp/v1`` under. ``None`` when the adapter routes no calls to
        okuro (no endpoint, no bearer) — the policy is then inert and the
        adapter announces everything, which is correct.

    ``bare_names_are_okuro``
        The local loop is not a CLI with an MCP client: it calls okuro's
        tools by their real names over the session bearer, so there is no
        prefix to match. Its surface stamps ``mcp_server`` on every call
        it actually routes (``okuro`` for okuro's own tools, the server's
        label for an allowlisted outside server proxied on the same
        mount), and leaves it unset for a call that never left the loop.

    ``local_only_tools``
        Names the loop answers by itself and never sends to okuro — the
        tool-search meta tool. They keep their adapter card.
    """

    server_key: Optional[str] = None
    bare_names_are_okuro: bool = False
    local_only_tools: frozenset[str] = field(default_factory=frozenset)

    def okuro_announces(
        self, tool_name: Optional[str], mcp_server: Optional[str]
    ) -> bool:
        """True when okuro's dispatcher owns this call's card."""
        name = tool_name or ""
        if name in self.local_only_tools:
            return False
        if self.server_key:
            if mcp_server and mcp_server == self.server_key:
                return True
            return name.startswith(f"mcp__{self.server_key}__")
        if self.bare_names_are_okuro:
            # A routed call carries the surface it was routed to; an
            # unroutable one (unknown name, malformed arguments) never
            # reached okuro and stays the adapter's to announce.
            return bool(mcp_server)
        return False


#: Inert policy — every event is the adapter's to announce.
ADAPTER_ANNOUNCES_EVERYTHING = AnnouncementPolicy()


class AdapterAnnouncementFilter:
    """Decide, per event, whether the adapter must stay silent.

    Stateful on purpose. A ``tool_call_done`` usually carries only a
    ``call_id`` — claude's ``tool_result`` block and codex's
    ``function_call_output`` item both drop the tool name — so the close
    of a suppressed call can only be recognised by remembering which ids
    were suppressed on the way in.

    Callable so an adapter stores one object and asks it one question.
    Never raises: an observability decision must not be able to kill a
    stream, so an unexpected shape means "let it through".
    """

    def __init__(self, policy: AnnouncementPolicy) -> None:
        self.policy = policy
        self._suppressed: set[str] = set()

    def __call__(self, event: Any) -> bool:
        try:
            if not isinstance(event, dict):
                return False
            etype = event.get("type")
            if etype not in TOOL_EVENT_TYPES:
                return False
            call_id = str(event.get("call_id") or "")
            if etype == "tool_call_done":
                # Closing a call we suppressed on the way in. Discard the
                # id so a provider that reuses ids across turns cannot
                # silence a later, different call.
                if call_id and call_id in self._suppressed:
                    self._suppressed.discard(call_id)
                    return True
                return False
            if self.policy.okuro_announces(
                event.get("tool_name"), event.get("mcp_server")
            ):
                if call_id:
                    self._suppressed.add(call_id)
                return True
            return False
        except Exception:  # noqa: BLE001 — never break a stream over a card
            return False


__all__ = [
    "ADAPTER_ANNOUNCES_EVERYTHING",
    "AdapterAnnouncementFilter",
    "AnnouncementPolicy",
    "TOOL_EVENT_TYPES",
]
