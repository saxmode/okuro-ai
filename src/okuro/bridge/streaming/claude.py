# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: ClaudeStreamAdapter — long-lived claude CLI subprocess + unified-event translator.
# index:
#   imports
#   UNIFIED_EVENT_TYPES
#   def turn_end_event
#   def translate_claude_event
#   class ClaudeStreamAdapter
# AGENT_HEADER_END -->
"""Claude CLI streaming adapter for inline web sessions.

The adapter spawns ``claude -p --include-partial-messages --input-format
stream-json --output-format stream-json --mcp-config <path>`` and shuttles
events between the CLI's stdio and the okuro event protocol defined in
``docs/research/cli-streaming-contract.md`` §2.

Why a long-lived process for claude (vs spawn-per-turn for gemini/codex):
claude alone supports multi-turn input over stdin via ``--input-format
stream-json``. See contract §1.5 and §7 recommendation B. Wave 2 only
ships claude; the gemini/codex spawn-per-turn variants are wave 3.

stderr discipline: every line read from the child's stderr is appended to
the on-disk transcript (with an ``stderr`` envelope marker) and NEVER
forwarded to the unified event stream. The contract calls this out in
§1.5 — gemini emits noisy non-fatal stderr in non-TTY mode and would
poison the SSE channel; we apply the same discipline to every adapter.

Cancel discipline: SIGTERM first with a 2-second grace, then SIGKILL.
The contract suggests 5s grace at the SSE/lifecycle layer; the adapter
itself uses 2s because at the adapter level we want the registry to
observe the terminal state quickly — the longer drain window lives in
:meth:`StreamRegistry.cancel`.

Transcript layout (wave 2):
  ``<okuro_home>/sessions/<session_id>.jsonl`` — one JSON event per line.
The ``sessions_inline.transcript_path`` column stores the RELATIVE path
``sessions/<session_id>.jsonl`` so the row stays portable across
``OKURO_HOME`` moves (contract §5). Contract §5 calls for a
year/month/day partitioned layout under ``sessions/inline/`` — wave 2
ships the flat layout per the brief; the partitioned tree is a wave-4
follow-up tracked in this module's TODO(wave-4) comments.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import time
import uuid


def _as_uuid_dashed(sid: str) -> str:
    """Normalise an okuro session_id (hex32) to a hyphenated UUID claude accepts."""
    try:
        return str(uuid.UUID(sid))
    except ValueError:
        return sid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from okuro.keyring.redact import redact_event

from .announce import AdapterAnnouncementFilter, AnnouncementPolicy
from .failure import StderrTail, turn_failed_event

logger = logging.getLogger(__name__)


async def _guarded_spawn(*cmd, **kwargs):
    """Default subprocess factory: okuro.orchestrator.product_guard.spawn."""
    from okuro.orchestrator.product_guard import spawn

    return await spawn(*cmd, **kwargs)


# ---------------------------------------------------------------------------
# Unified event protocol — names from contract §2.1
# ---------------------------------------------------------------------------

UNIFIED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "status",
        "message_start",
        "token",
        "message_stop",
        "user_echo",
        "tool_call_start",
        "tool_approval_required",
        "tool_call_done",
        "usage",
        "error",
        # okuro-authored: act-in-context content for the open page
        # (okuro.web.ui_stream), replayed on reconnect like the rest.
        "ui_stream",
        # okuro-authored: the blob shows a control on the page (co-presence).
        "ui_point",
        # okuro-authored: the blob walks the page's parts (co-presence).
        "ui_walk",
        # okuro-authored: the page guides the user step by step (co-presence).
        "ui_guide",
        # A tool call's ARGUMENTS as the model writes them (LIVE_ONLY_EVENT_TYPES).
        "tool_input_delta",
    }
)
"""Discriminator values the unified ``type`` field may take.

The contract doc §2.1 is the source of truth. Any change here implies a
matching schema update plus a wave bump for downstream consumers (web
SSE renderer + transcript ingester).

``tool_approval_required`` is reserved — wave 2 never emits it because
the approval gate is wave-3 work. It stays in the vocabulary so the
typed-union code generated for the web SSE renderer doesn't need to be
re-bumped when wave 3 lands.
"""

LIVE_ONLY_EVENT_TYPES: frozenset[str] = frozenset({"tool_input_delta"})
"""Events that exist only while they happen (owner ruling 2026-10-14, chat
streaming option A).

``tool_input_delta`` carries one fragment of a tool call's JSON arguments as
the model writes them, so the browser can show a note's body grow or a flow's
nodes appear before the call completes. The complete arguments still arrive
on the call's ``tool_call_start`` (and okuro's own announcement), so a
fragment is never the record. Hence:

* NO session ``seq`` — a seq is a promise the event can be replayed; these
  never are. A re-attach restarts the counter from the transcript's last
  seq, and a fragment holding a seq the transcript never saw would make the
  browser's seq de-dupe drop the next real event.
* NOT persisted to the transcript — measured on the probe note (263 chars,
  13 fragments): every fragment envelope costs ~250 bytes, so the arguments
  would be stored three times over (fragments, the adapter's start, okuro's
  start). A reconnect replays the final state, which is what it should show.
* Ordered by ``offset`` — the fragment's start, in UTF-16 code units (what a
  browser's ``string.length`` counts), so a client that joined mid-call can
  tell it missed the head and wait for the final arguments instead of
  rendering a torn value.
"""


def _utf16_len(text: str) -> int:
    """Length as a browser counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def turn_end_event(*, ok: bool, **detail: Any) -> dict:
    """THE END OF ONE TURN of a conversation — one shape for every adapter.

    A chat (the chat page, the side panel) keeps its session ``running``
    between turns, so nothing lifecycle-shaped says a turn is over. The
    browser's okuro (the blob at home, the transcript's working row —
    web/frontend/src/lib/turn.ts) needs exactly that: without it, it read
    every ``message_stop`` as "done", and claude sends one before EVERY tool
    call (measured 2026-11-05: the blob idled between the steps of one turn
    and fell still during slow tools).

    So claude (at each ``result``), codex and antigravity (at each spawn's
    exit) and the local loop (after each turn) all end a CONVERSATION turn
    with ``{"type":"status","state":"running","detail":{"turn":…}}`` —
    ``complete``, or ``error`` when the turn failed. One-shot runs keep their
    terminal ``done`` / ``error`` instead. ``detail`` adds what the adapter
    knows about the turn (duration, …).
    """
    return {
        "type": "status",
        "state": "running",
        "detail": {"turn": "complete" if ok else "error", **detail},
    }


#: Events that mean a turn is running: the user's send, and work starting.
_TURN_STARTS = frozenset(
    {"user_echo", "message_start", "token", "tool_call_start", "tool_approval_required"}
)


def turn_transition(event: dict) -> Optional[bool]:
    """Does ``event`` open a turn (True), end it (False), or neither (None)?

    The server's mirror of the browser's web/frontend/src/lib/turn.ts: a turn
    ends on its marker (:func:`turn_end_event`), a terminal status or an
    ``error`` event, and is open from the send — or any work — until then.
    """
    kind = event.get("type")
    if kind == "error":
        return False
    if kind == "status":
        state = event.get("state")
        if state in {"done", "cancelled", "error"}:
            return False
        detail = event.get("detail")
        if state == "running" and isinstance(detail, dict) and detail.get("turn") in {"complete", "error"}:
            return False
        return True if state == "loading" else None
    return True if kind in _TURN_STARTS else None


# ---------------------------------------------------------------------------
# Translator (pure function — easy to unit-test in isolation)
# ---------------------------------------------------------------------------


def _card_tier(tool_name: Any, tool_input: Any) -> str:
    """The tier a ``tool_use`` card is born with — the REAL one where okuro has it.

    Every card used to be born ``read`` (a wave-2 placeholder), so a native
    ``Write`` waiting on the user carried "read" on its approval card
    (measured 2026-10-14) — the gate's ``tool_approval_required`` had the
    right tier and the browser kept the start's. The tool's tier is a fact
    about the tool, so it is stated wherever okuro's matrix classifies it:

      * the built-ins a chat gates (``native_approval.ASK_NATIVE_TOOLS`` —
        Bash/Edit/Write/NotebookEdit; Bash is sniffed by its command);
      * an MCP tool (``mcp__<server>__<tool>``), by its bare name.

    Any other built-in (Read, Grep, Glob, WebFetch, …) runs without asking —
    the CLI auto-allows them — and keeps ``read``: the matrix has no row for
    them, and its unmatched fallback (``write``) would mislabel a Read.
    Never raises: a label must not break the stream.
    """
    name = str(tool_name or "")
    args = tool_input if isinstance(tool_input, dict) else {}
    try:
        from okuro.sense.tool_tiers import classify_tool

        from .native_approval import ASK_NATIVE_TOOLS

        if name in ASK_NATIVE_TOOLS:
            return classify_tool(name, args)
        if name.startswith("mcp__") and name.count("__") >= 2:
            return classify_tool(name.split("__", 2)[2], args)
    except Exception:  # noqa: BLE001
        logger.debug("claude-stream: card tier for %s failed", name, exc_info=True)
    return "read"


def translate_claude_event(
    raw: dict,
    *,
    seq: int,
    session_id: str,
    ts: str,
    multi_turn: bool = False,
    message_id: Optional[str] = None,
    tool_blocks: Optional[dict] = None,
) -> list[dict]:
    """Translate one claude CLI stream-json line into unified events.

    The translator is intentionally pure (no I/O, no clock reads, no
    side effects): the caller is responsible for sequencing ``seq``,
    minting ``ts`` and injecting ``session_id``. This makes the
    translator trivially testable from a captured JSONL fixture.

    One claude line can fan out into multiple unified events. The most
    common fan-out is an ``assistant`` message whose ``content`` carries
    both a text block AND one or more ``tool_use`` blocks — we emit one
    ``message_start`` + one ``message_stop`` for the text payload AND one
    ``tool_call_start`` per ``tool_use``.

    Unknown / future event types degrade to no-ops (empty list). The
    raw line is still persisted to the transcript by the caller, so
    nothing is lost — but we do not invent shapes the contract has not
    defined.

    ``message_id`` is the id of the assistant message currently streaming
    (the caller remembers it from the last ``stream_event`` message_start).
    claude's ``content_block_delta`` carries NO message id, so without it
    every ``token`` went out keyed ``null``: the browser's reducer grew a
    second, id-less bubble beside the ``message_start`` one, and the final
    ``message_stop`` filled the first — every answer rendered TWICE, and a
    later turn's tokens appended to the first turn's id-less bubble.
    MEASURED 2026-10-13 on transcripts 28cfe772… / 314f99bc… (every token
    ``message_id: null``, message_start/stop ``msg_…``).

    ``tool_blocks`` is the caller's map of the streaming message's open
    ``tool_use`` blocks (content index -> call id, name, offset). claude's
    ``input_json_delta`` carries only the block ``index`` — measured
    2026-10-14 on claude 2.1.299, haiku: ``content_block_start`` names the
    block ``{"type": "tool_use", "id": "toolu_…", "name": …}``, then each
    ``content_block_delta`` is ``{"index": 1, "delta": {"type":
    "input_json_delta", "partial_json": "…"}}`` (~25 chars each), and the
    ``assistant`` envelope with the complete ``tool_use`` follows the last
    fragment. Without the map (None) argument fragments are dropped, the
    behaviour before :data:`LIVE_ONLY_EVENT_TYPES`.
    """
    if not isinstance(raw, dict):
        return []

    kind = raw.get("type")
    out: list[dict] = []

    def _envelope(payload: dict) -> dict:
        # Order matters for the on-disk transcript readability (type
        # first, then session/seq, then payload-specific keys). Python
        # 3.7+ preserves dict insertion order — relied on elsewhere in
        # the codebase (cf. write_memory record format).
        evt: dict[str, Any] = {
            "type": payload["type"],
            "session_id": session_id,
            "seq": seq + len(out),  # stable across the fan-out
            "ts": ts,
        }
        for key, value in payload.items():
            if key == "type":
                continue
            evt[key] = value
        return evt

    def _live_delta(slot: dict, fragment: str) -> dict:
        evt = _envelope(
            {
                "type": "tool_input_delta",
                "call_id": slot["call_id"],
                "tool_name": slot["tool_name"],
                "partial_json": fragment,
                "offset": slot["offset"],
                "delta_index": slot["n"],
            }
        )
        evt.pop("seq", None)  # live-only: never a session seq
        slot["offset"] += _utf16_len(fragment)
        slot["n"] += 1
        return evt

    # --- system.init ----------------------------------------------------
    if kind == "system" and raw.get("subtype") == "init":
        out.append(
            _envelope(
                {
                    "type": "status",
                    "state": "running",
                    "detail": {
                        "model": raw.get("model"),
                        "cwd": raw.get("cwd"),
                        "mcp_servers": raw.get("mcp_servers", []),
                        "tools": raw.get("tools", []),
                        "claude_session_id": raw.get("session_id"),
                    },
                }
            )
        )
        return out

    # --- stream_event (partial-message deltas) --------------------------
    # `--include-partial-messages` wraps anthropic SSE deltas. We only
    # care about content_block_delta (text token stream) and
    # message_start / message_stop for the assistant role. Other shapes
    # (ping, message_delta usage updates) become no-ops here — they are
    # captured in the transcript via the caller.
    if kind == "stream_event":
        sub = raw.get("event") or {}
        sub_type = sub.get("type")
        if sub_type == "message_start":
            if tool_blocks is not None:
                tool_blocks.clear()
            msg = sub.get("message") or {}
            out.append(
                _envelope(
                    {
                        "type": "message_start",
                        "message_id": msg.get("id"),
                        "role": msg.get("role", "assistant"),
                    }
                )
            )
        elif sub_type == "content_block_start" and tool_blocks is not None:
            block = sub.get("content_block") or {}
            if block.get("type") == "tool_use" and block.get("id"):
                slot = {"call_id": block.get("id"), "tool_name": block.get("name"),
                        "offset": 0, "n": 0}
                tool_blocks[sub.get("index")] = slot
                # The call EXISTS from here on: an empty first fragment opens
                # its card before a single argument character is written.
                out.append(_live_delta(slot, ""))
        elif sub_type == "content_block_stop" and tool_blocks is not None:
            tool_blocks.pop(sub.get("index"), None)
        elif sub_type == "content_block_delta" and (sub.get("delta") or {}).get(
            "type"
        ) == "input_json_delta":
            slot = tool_blocks.get(sub.get("index")) if tool_blocks is not None else None
            fragment = (sub.get("delta") or {}).get("partial_json") or ""
            if slot is not None and fragment:
                out.append(_live_delta(slot, fragment))
        elif sub_type == "content_block_delta":
            delta = sub.get("delta") or {}
            text = delta.get("text") or ""
            if text:
                out.append(
                    _envelope(
                        {
                            "type": "token",
                            "message_id": sub.get("message_id")
                            or (sub.get("message") or {}).get("id")
                            or message_id,
                            "delta": text,
                        }
                    )
                )
        elif sub_type == "message_stop":
            # Final-text variant of message_stop is emitted from the
            # outer ``assistant`` envelope below — this branch just
            # records that the partial-stream is done; we suppress to
            # avoid duplicate stops.
            pass
        return out

    # --- assistant (final message, may carry tool_use) ------------------
    if kind == "assistant":
        msg = raw.get("message") or {}
        message_id = msg.get("id")
        content = msg.get("content") or []
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text_parts.append(block.get("text") or "")
            elif btype == "tool_use":
                tool_calls.append(block)
        # Suppress the stop event for content-less envelopes (claude
        # emits empty assistants between tool_use and tool_result). The
        # downstream UI does not need to render an empty bubble.
        if text_parts:
            out.append(
                _envelope(
                    {
                        "type": "message_stop",
                        "message_id": message_id,
                        "text": "".join(text_parts),
                        "stop_reason": msg.get("stop_reason"),
                    }
                )
            )
        for tu in tool_calls:
            out.append(
                _envelope(
                    {
                        "type": "tool_call_start",
                        "call_id": tu.get("id"),
                        "tool_name": tu.get("name"),
                        "args": tu.get("input") or {},
                        "tier": _card_tier(tu.get("name"), tu.get("input")),
                        "mcp_server": None,
                    }
                )
            )
        usage = msg.get("usage") or {}
        if usage:
            out.append(
                _envelope(
                    {
                        "type": "usage",
                        "input_tokens": usage.get("input_tokens", 0),
                        "output_tokens": usage.get("output_tokens", 0),
                        # Cache columns are the load-bearing half of per-spawn
                        # cost: cache reads bill at ~10% of the input rate, so
                        # input_tokens alone overstates a warm spawn by an order
                        # of magnitude. Surfaced here so `spawn_usage` can carry
                        # effective billable input rather than a naive count.
                        "cache_read_input_tokens": usage.get(
                            "cache_read_input_tokens", 0
                        ),
                        "cache_creation_input_tokens": usage.get(
                            "cache_creation_input_tokens", 0
                        ),
                        "cost_usd": 0,  # subscription — contract §9
                    }
                )
            )
        return out

    # --- user (tool_result echoes) -------------------------------------
    if kind == "user":
        msg = raw.get("message") or {}
        content = msg.get("content") or []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                result = block.get("content")
                if isinstance(result, list):
                    # claude often nests {"type":"text","text":"..."} inside
                    text_pieces: list[str] = []
                    for piece in result:
                        if isinstance(piece, dict) and piece.get("type") == "text":
                            text_pieces.append(piece.get("text") or "")
                    result_text: Any = "".join(text_pieces) if text_pieces else result
                else:
                    result_text = result
                out.append(
                    _envelope(
                        {
                            "type": "tool_call_done",
                            "call_id": block.get("tool_use_id"),
                            "outcome": "error" if block.get("is_error") else "auto",
                            "result": result_text,
                            "error": (result_text if block.get("is_error") else None),
                            "duration_ms": None,
                        }
                    )
                )
        return out

    # --- result (turn / session terminal) ------------------------------
    if kind == "result":
        is_error = bool(raw.get("is_error"))
        # The AUTHORITATIVE usage for the whole session. Per-assistant-message
        # usage above is per message; this is the CLI's own cumulative total,
        # and it is the only place total_cost_usd exists. Emitted as a `usage`
        # event marked `final` so the dispatcher prefers it over the running
        # sum instead of double-counting.
        _usage = raw.get("usage") or {}
        if _usage or raw.get("total_cost_usd"):
            out.append(
                _envelope(
                    {
                        "type": "usage",
                        "final": True,
                        "input_tokens": _usage.get("input_tokens", 0),
                        "output_tokens": _usage.get("output_tokens", 0),
                        "cache_read_input_tokens": _usage.get(
                            "cache_read_input_tokens", 0
                        ),
                        "cache_creation_input_tokens": _usage.get(
                            "cache_creation_input_tokens", 0
                        ),
                        "cost_usd": raw.get("total_cost_usd") or 0,
                        "duration_ms": raw.get("duration_ms") or 0,
                    }
                )
            )
        # A `result` ends a TURN. For a one-shot caller (orchestrator
        # subagent, bridge_stream_start) that is also the end of the work, so
        # it maps to the terminal `done` the dispatcher waits for. A
        # CONVERSATION (`multi_turn`: chat page, side panel) keeps the same
        # long-lived process for the next user message — mapping its first
        # answer to `done` made registry.send_input refuse turn two and the
        # composer disable itself (measured 2026-10-13, chat side panel live
        # run). There the session stays `running`, and a failed turn is a
        # recoverable error event, not the end of a process that is alive.
        if multi_turn:
            if is_error:
                out.append(_envelope({
                    "type": "error",
                    "code": "turn_failed",
                    "message": str(raw.get("result") or "the turn failed"),
                    "recoverable": True,
                }))
            out.append(_envelope(turn_end_event(
                ok=not is_error,
                duration_ms=raw.get("duration_ms"),
                num_turns=raw.get("num_turns"),
            )))
            return out
        out.append(
            _envelope(
                {
                    "type": "status",
                    "state": "error" if is_error else "done",
                    "detail": {
                        "duration_ms": raw.get("duration_ms"),
                        "num_turns": raw.get("num_turns"),
                        "result": raw.get("result"),
                        "subtype": raw.get("subtype"),
                        # MEASURED 2026-09-30 on a bad --model: `subtype` is
                        # "success" while `is_error` is true, so `subtype` is
                        # NOT the discriminator a reader expects. These two
                        # are — `terminal_reason` was "api_error" and
                        # `api_error_status` carried the HTTP status. Both
                        # were dropped, leaving only the prose in `result`.
                        "terminal_reason": raw.get("terminal_reason"),
                        "api_error_status": raw.get("api_error_status"),
                    },
                }
            )
        )
        return out

    # Anything else (future event shape) → no unified event but caller
    # still records the raw line. Don't invent.
    return out


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@dataclass
class _StreamState:
    """Mutable runtime state for one adapter.

    Lifted into a dataclass so tests can introspect / reset cleanly.
    """

    seq: int = 0
    status: str = "running"  # mirrors sessions_inline.status vocabulary
    pending_user_messages: list[str] = field(default_factory=list)
    last_event_at: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    claude_session_id: Optional[str] = None
    #: The assistant message whose tokens are streaming now (from the last
    #: ``stream_event`` message_start) — stamped onto every ``token``.
    streaming_message_id: Optional[str] = None
    #: The streaming message's open tool_use blocks, by content index — the
    #: argument fragments name only the index (translate_claude_event).
    tool_blocks: dict = field(default_factory=dict)


class ClaudeStreamAdapter:
    """Long-lived claude CLI subprocess + unified-event translator.

    Usage:

        adapter = ClaudeStreamAdapter(
            session_id="abc",
            model="sonnet",
            transcript_path=Path("/tmp/abc.jsonl"),
        )
        await adapter.start()
        await adapter.send_input("hello")
        async for evt in adapter.stream():
            ...
        await adapter.cancel()

    Tests substitute ``subprocess_factory`` to inject a fake subprocess
    that yields canned stdout/stderr lines without invoking a real
    claude binary.
    """

    DEFAULT_BINARY = "claude"
    #: The ``mcpServers`` key okuro's per-session ``/mcp/v1`` is wired under
    #: (see :meth:`_render_mcp_config`). claude names a tool from it
    #: ``mcp__okuro__<tool>``, which is how the announcement filter below
    #: recognises a call that okuro will announce itself.
    INLINE_MCP_SERVER_KEY = "okuro"
    # Wave 3a wires the inline HTTP MCP target (contract §4.2 Option A).
    # When the registry does not provide endpoint+bearer (legacy callers,
    # smoke tests), we fall back to an empty servers map so the CLI
    # spawns without any MCP wiring rather than failing the start.
    EMPTY_MCP_CONFIG = '{"mcpServers": {}}'

    def __init__(
        self,
        *,
        session_id: str,
        model: str = "sonnet",
        system_prompt: Optional[str] = None,
        transcript_path: Path,
        mcp_config_path: Optional[Path] = None,
        mcp_endpoint_url: Optional[str] = None,
        mcp_bearer_token: Optional[str] = None,
        binary: Optional[str] = None,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        subprocess_factory: Optional[Any] = None,
        terminate_grace_sec: float = 2.0,
        strict_mcp_config: bool = False,
        setting_sources: Optional[str] = None,
        settings: Optional[dict] = None,
        extra_mcp_servers: Optional[dict] = None,
        extra_args: Optional[list[str]] = None,
        resume: bool = False,
        multi_turn: bool = False,
        permission_mode: str = "bypassPermissions",
        permission_prompt: bool = False,
    ) -> None:
        """Spawn isolation (all optional, all OFF by default here).

        The adapter is shared by every streaming caller (orchestrator
        subagents, web chat, Solve, ``bridge_stream_start``); the CALLER
        decides how isolated its spawn is. The orchestrator turns these on
        from ``cli.tools.claude.stream_isolation`` (see
        :mod:`okuro.orchestrator.spawn_isolation`).

        * ``strict_mcp_config`` — ``--strict-mcp-config``: only servers from
          our ``--mcp-config`` load. The ONLY deterministic way to drop the
          claude.ai connectors, which load asynchronously (MEASURED
          2026-10-08: 18 vs 1 servers between two otherwise identical runs).
        * ``setting_sources`` — ``--setting-sources <value>``; ``""`` drops
          user/project/local settings: ~/.claude.json MCP servers,
          ~/.claude/CLAUDE.md, skills, agents, output style, ALL hooks.
        * ``settings`` — a settings dict written next to the mcp-config and
          passed as ``--settings <file>``. ``--settings`` still applies under
          ``--setting-sources ""`` (claude --help), so this is how okuro puts
          its own gate hooks back.
        * ``extra_mcp_servers`` — further ``mcpServers`` entries rendered
          into the same ``--mcp-config``. Can never replace the okuro entry.
        * ``extra_args`` — appended verbatim after ``--model`` (``--effort``).

        ``resume`` — spawn with ``--resume <id>`` instead of ``--session-id
        <id>``: claude reloads the conversation it persisted under the same
        id, so a re-attach (``StreamRegistry.reattach``: after a deploy killed
        the CLI, or to switch model) continues the thread on a FRESH MCP
        connection and tool list.

        ``multi_turn`` — a conversation: the CLI's per-turn ``result`` keeps
        the session ``running`` instead of ending it (see
        :func:`translate_claude_event`). Off for one-shot callers, whose
        dispatcher waits for that ``done``.

        ``permission_mode`` / ``permission_prompt`` — whether claude's OWN
        tools (Bash, Edit, Write, …) answer to okuro's approval gate. The
        default keeps every existing caller exactly as it was:
        ``bypassPermissions``, no prompts. A chat spawn passes
        ``permission_mode="default", permission_prompt=True``: the CLI then
        asks the HOST over stdio (``--permission-prompt-tool stdio``) and
        this adapter answers from :mod:`okuro.bridge.streaming.native_approval`
        — the same gate, card and approve route okuro's MCP tools use.
        """
        self.session_id = session_id
        self.model = model
        self.system_prompt = system_prompt
        self.transcript_path = transcript_path
        self.mcp_config_path = mcp_config_path
        self.mcp_endpoint_url = mcp_endpoint_url
        self.mcp_bearer_token = mcp_bearer_token
        self.binary = binary or self.DEFAULT_BINARY
        self.cwd = cwd
        self._extra_env = dict(env or {})
        # A task process (OKURO_TASK_ID in spawn env) starts behind the
        # read-only product shim: okuro's own code is not the run's to change.
        self._subprocess_factory = subprocess_factory or _guarded_spawn
        self._terminate_grace_sec = terminate_grace_sec
        self.strict_mcp_config = bool(strict_mcp_config)
        self.setting_sources = setting_sources
        self.settings = dict(settings) if settings else None
        self.extra_mcp_servers = dict(extra_mcp_servers or {})
        self.extra_args = list(extra_args or [])
        self.resume = bool(resume)
        self.multi_turn = bool(multi_turn)
        self.permission_mode = str(permission_mode or "bypassPermissions")
        self.permission_prompt = bool(permission_prompt)
        #: tool_use ids okuro's gate refused — their tool_call_done says
        #: ``denied``, not ``error`` (the CLI reports a deny as is_error).
        self._denied_calls: set[str] = set()
        self._stdin_lock = asyncio.Lock()
        self._permission_tasks: set[asyncio.Task] = set()

        self._state = _StreamState()
        self._process: Any = None
        self._event_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
        self._readers: list[asyncio.Task] = []
        # Retained for the failure path only — never emitted live. claude is
        # the adapter that needs it most: MEASURED 2026-09-30, a bad
        # --mcp-config kills it with rc=1 and ZERO stdout lines, so stderr
        # is the ONLY place the reason exists. Not cleared per turn — this
        # is one long-lived process for the whole session, unlike the
        # spawn-per-turn adapters.
        self._stderr_tail = StderrTail()
        self._transcript_lock = asyncio.Lock()
        self._on_event_callbacks: list[Any] = []
        # The registry installs a session-wide seq allocator here
        # (set_seq_allocator). None = standalone use; the adapter then
        # numbers from its own counter, which is correct only when nothing
        # else writes into this session's transcript.
        self._seq_allocator: Optional[Any] = None
        # ONE ANNOUNCER PER CALL. okuro's MCP dispatcher announces every
        # call that reaches this session's own /mcp/v1 mount; this adapter
        # announces the rest (claude's built-ins, other MCP servers). See
        # okuro.bridge.streaming.announce for the rule and the measurement.
        self._announce_filter = AdapterAnnouncementFilter(
            AnnouncementPolicy(
                server_key=(
                    self.INLINE_MCP_SERVER_KEY
                    if (self.mcp_endpoint_url and self.mcp_bearer_token)
                    else None
                )
            )
        )
        # Sentinel that .stream() yields when no events are pending but
        # the process is still alive — drained shape lets the registry
        # poll-pump cleanly.
        self._closed = False

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        """Spawn the claude subprocess and start reader tasks.

        Idempotent: calling start twice on the same adapter raises (a
        stream session is single-use; create a new adapter to retry).
        """
        if self._process is not None:
            raise RuntimeError(
                f"ClaudeStreamAdapter for session {self.session_id!r} already started"
            )

        # Ensure transcript directory exists with restrictive permissions
        # — the transcript may carry tool args containing prompts or
        # secrets (contract §5).
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        # Touch the file with 0600 so existing umask doesn't widen it.
        if not self.transcript_path.exists():
            self.transcript_path.touch(mode=0o600)
        # Resolve / create mcp_config_path on demand.
        mcp_arg = self._resolve_mcp_config()
        settings_arg = self._resolve_settings_file(mcp_arg)
        cmd = self._build_argv(mcp_arg, settings_arg)

        spawn_env = self._build_env()

        self._state.started_at = _iso_now()
        self._state.last_event_at = self._state.started_at

        logger.info(
            "claude-stream: spawning session=%s model=%s", self.session_id, self.model
        )
        # asyncio's default StreamReader limit is 64 KB per line. Claude's
        # stream-json regularly emits single lines well above that — large
        # tool_use args, long assistant text deltas, ~70 KB cortex_read
        # results inlined into a tool_call_done envelope. When a line
        # overruns the limit, ``async for raw_line in stdout`` raises
        # ``LimitOverrunError`` and the iterator exits silently; the
        # ``_read_stdout`` task then dies, the transcript stops growing,
        # and the dispatcher_streaming events poll has nothing to return.
        # The subagent keeps running (its stdin is still open) but every
        # downstream observer goes dark — exactly the 4.2 hang pattern.
        # 16 MB covers any realistic single line; reads still stream so
        # the per-line memory cost is bounded by actual content.
        self._process = await self._subprocess_factory(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=spawn_env,
            limit=16 * 1024 * 1024,
            # ROCK-SOLID v5 P4.1/P4.2 — own process group.
            #
            # Without this the subagent lives in the ENGINE's process group,
            # which makes the successor-engine reap unimplementable: a
            # process-group SIGTERM aimed at a subagent would take the engine
            # (and its siblings) with it. The legacy dispatcher.py path has
            # had start_new_session=True at its Popen for a long time; the
            # three streaming adapters — the path most subagents now take —
            # never did.
            #
            # It also stops a Ctrl-C / SIGINT to the engine's terminal being
            # broadcast to every live subagent.
            start_new_session=True,
        )

        # Reader tasks — one for stdout (translates), one for stderr
        # (transcript-only). They die when the streams hit EOF; the
        # process-watcher task observes the proc's wait() and pushes a
        # terminal status event into the queue.
        self._readers = [
            asyncio.create_task(self._read_stdout(), name=f"claude-{self.session_id}-stdout"),
            asyncio.create_task(self._read_stderr(), name=f"claude-{self.session_id}-stderr"),
            asyncio.create_task(self._watch_process(), name=f"claude-{self.session_id}-watch"),
        ]

    async def send_input(
        self,
        message: str,
        preamble: Optional[str] = None,
        client_id: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> None:
        """Push one user message into the CLI's stdin.

        Wraps the text in claude's stream-json input envelope (one
        ``user`` message per line). The CLI replies with a fresh
        ``assistant`` chain on stdout.
        ``preamble`` (the chat side panel's view block) reaches the model
        ahead of ``message`` but never the ``user_echo``: the transcript
        shows what the user typed, not what okuro added.
        ``client_id`` (the sending browser's bubble id) rides the
        ``user_echo`` so that bubble is adopted, not drawn twice. It travels as
        its own text content block, before the user's.
        ``origin`` ("guide": okuro's report on a guide the user just followed,
        shell/chat/guide.ts) rides the ``user_echo`` too, so the page shows it
        as okuro's note — never as words the user typed.
        """
        if self._process is None:
            raise RuntimeError("send_input before start()")
        if self._state.status in {"done", "cancelled", "error"}:
            raise RuntimeError(
                f"session {self.session_id!r} is terminal ({self._state.status})"
            )

        content = [{"type": "text", "text": message}]
        if preamble:
            content.insert(0, {"type": "text", "text": preamble})
        envelope = {
            "type": "user",
            "message": {
                "role": "user",
                "content": content,
            },
        }
        line = (json.dumps(envelope) + "\n").encode("utf-8")
        try:
            assert self._process.stdin is not None
            async with self._stdin_lock:
                self._process.stdin.write(line)
                await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning(
                "claude-stream: stdin closed for session=%s (%s)", self.session_id, exc
            )
            await self._emit_error("stdin_closed", str(exc), recoverable=False)

        # User echo is contract-mandated (§2.1) — the CLI doesn't echo
        # the user message back, so we synthesize one.
        await self._emit(
            {
                "type": "user_echo",
                "text": message,
                **({"client_id": client_id} if client_id else {}),
                **({"origin": origin} if origin else {}),
            }
        )

    async def cancel(self) -> None:
        """Stop the subprocess. SIGTERM with grace, then SIGKILL.

        Idempotent — calling cancel on an already-terminal session is a
        no-op (the status row is the source of truth, set once).
        """
        if self._closed:
            return
        if self._process is None:
            self._closed = True
            return

        # Signal the closed-down state to readers — they short-circuit on
        # the next loop iteration.
        if self._state.status not in {"done", "error"}:
            self._state.status = "cancelled"

        try:
            self._process.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            # Already dead — nothing to do.
            pass
        try:
            await asyncio.wait_for(
                self._process.wait(), timeout=self._terminate_grace_sec
            )
        except asyncio.TimeoutError:
            logger.warning(
                "claude-stream: SIGTERM grace expired for session=%s — escalating to SIGKILL",
                self.session_id,
            )
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._process.wait(), timeout=2.0)

        await self._emit(
            {
                "type": "status",
                "state": self._state.status,
                "detail": {"reason": "cancel-requested"},
            }
        )
        await self._cleanup_readers()
        self._closed = True

    async def aclose(self) -> None:
        """Best-effort cleanup; calls cancel() if not already terminal."""
        await self.cancel()

    # -- streaming surface ---------------------------------------------------

    async def stream(self) -> AsyncIterator[dict]:
        """Yield unified events until the session reaches a terminal status.

        The async iterator drains the internal queue, which is fed by the
        stdout reader + the watch-process task. The watch task pushes a
        sentinel ``None`` after writing the final status event so the
        iterator can break cleanly.
        """
        while True:
            evt = await self._event_queue.get()
            if evt is None:
                return
            yield evt

    def poll_events(self, since_seq: int = 0) -> list[dict]:
        """Synchronous reader of buffered events from disk.

        The polling MCP tool ``bridge_stream_event`` reads the
        transcript instead of draining the async queue — this keeps the
        adapter's queue purely the SSE/web channel (wave 4) and avoids
        cross-coroutine ownership.
        """
        if not self.transcript_path.exists():
            return []
        events: list[dict] = []
        for line in self.transcript_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue
            if int(evt.get("seq", -1)) >= since_seq:
                # Only surface unified-event rows; stderr / raw rows
                # carry an ``_envelope`` marker that the MCP tool layer
                # filters out.
                if evt.get("type") in UNIFIED_EVENT_TYPES:
                    events.append(evt)
        return events

    # -- introspection -------------------------------------------------------

    @property
    def status(self) -> str:
        return self._state.status

    @property
    def started_at(self) -> Optional[str]:
        return self._state.started_at

    @property
    def ended_at(self) -> Optional[str]:
        return self._state.ended_at

    @property
    def last_event_at(self) -> Optional[str]:
        return self._state.last_event_at

    @property
    def claude_session_id(self) -> Optional[str]:
        return self._state.claude_session_id

    @property
    def seq(self) -> int:
        return self._state.seq

    # -- internals -----------------------------------------------------------

    def _build_argv(self, mcp_arg: Path, settings_arg: Optional[Path]) -> list[str]:
        """Compose the claude argv. Pure: no I/O, so tests pin it directly."""
        cmd = [
            self.binary,
            "-p",
            "--verbose",
            "--include-partial-messages",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--mcp-config",
            str(mcp_arg),
        ]
        if self.strict_mcp_config:
            cmd.append("--strict-mcp-config")
        if self.setting_sources is not None:
            # "" is a real value (drop every source) — one argv item, never
            # omitted, never shell-joined.
            cmd.extend(["--setting-sources", self.setting_sources])
        if settings_arg is not None:
            cmd.extend(["--settings", str(settings_arg)])
        cmd.extend([
            "--resume" if self.resume else "--session-id",
            _as_uuid_dashed(self.session_id),
            "--permission-mode",
            self.permission_mode,
            "--model",
            self.model,
        ])
        if self.permission_prompt:
            from .native_approval import PERMISSION_PROMPT_ARGS

            cmd.extend(PERMISSION_PROMPT_ARGS)
        cmd.extend(self.extra_args)
        if self.system_prompt:
            cmd.extend(["--system-prompt", self.system_prompt])
        return cmd

    def _resolve_settings_file(self, mcp_path: Path) -> Optional[Path]:
        """Write ``self.settings`` beside the mcp-config; None when unset.

        Sibling of the mcp-config file (same directory, same session stem)
        so both per-session spawn inputs live and age together. 0600 like
        the mcp-config: it names local hook script paths.
        """
        if not self.settings:
            return None
        target = mcp_path.with_name(f"{mcp_path.stem}.settings.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.settings))
        try:
            target.chmod(0o600)
        except OSError:
            pass
        return target

    def _render_mcp_config(self) -> str:
        """Return the JSON body of the --mcp-config file.

        Wave 3a — when the registry provided an inline HTTP MCP endpoint
        + bearer, render a Streamable-HTTP server entry pointing at it
        with the bearer in the Authorization header. The CLI's MCP client
        then routes every okuro tool call back through the FastAPI mount
        which runs the approval gate. Without an endpoint we fall back
        to an empty map so the spawn doesn't fail.
        """
        # Extra servers first, okuro last: the per-session bearer entry can
        # never be replaced by a passthrough server that shares its key.
        servers: dict[str, Any] = {
            name: spec
            for name, spec in self.extra_mcp_servers.items()
            if name != self.INLINE_MCP_SERVER_KEY
        }
        if not self.mcp_endpoint_url or not self.mcp_bearer_token:
            if not servers:
                return self.EMPTY_MCP_CONFIG
            return json.dumps({"mcpServers": servers})
        servers[self.INLINE_MCP_SERVER_KEY] = {
            "type": "http",
            "url": self.mcp_endpoint_url,
            "headers": {
                "Authorization": f"Bearer {self.mcp_bearer_token}"
            },
        }
        return json.dumps({"mcpServers": servers})

    def _resolve_mcp_config(self) -> Path:
        """Resolve --mcp-config path, materializing the body on disk.

        The body comes from :meth:`_render_mcp_config`. The file mode is
        0600 because the bearer token is plaintext on disk.
        """
        body = self._render_mcp_config()
        if self.mcp_config_path is not None:
            self.mcp_config_path.parent.mkdir(parents=True, exist_ok=True)
            self.mcp_config_path.write_text(body)
            try:
                self.mcp_config_path.chmod(0o600)
            except OSError:
                pass
            return self.mcp_config_path

        default_dir = self.transcript_path.parent.parent / "mcp"
        default_dir.mkdir(parents=True, exist_ok=True)
        target = default_dir / f"{self.session_id}.json"
        target.write_text(body)
        try:
            target.chmod(0o600)
        except OSError:
            pass
        return target

    def _build_env(self) -> dict[str, str]:
        """Return a sanitised env dict for the spawned claude.

        Mirrors :mod:`okuro.bridge.executor` — strip CLAUDE-prefixed
        env vars so the spawned claude does not bootstrap into a
        nested okuro session, then re-inject the caller's overrides.
        """
        from okuro.bridge.child_env import without_provider_credentials

        env = {
            key: value
            for key, value in without_provider_credentials(os.environ).items()
            if not key.startswith("CLAUDE") and key != "CLAUDECODE"
        }
        env.update(self._extra_env)
        # Output-token budget. Large deliverables (e.g. multi-problem decision
        # matrices) were truncating mid-sentence: the spawned claude used the
        # CLI's default output ceiling, so the artifact_write body (the tail of
        # the turn) got cut — review then correctly but UNFIXABLY FAILed the
        # incomplete artifact to the round cap. Raise the ceiling so a full
        # deliverable fits one turn. Re-injected AFTER the CLAUDE* strip above
        # (that strip targets nested-session vars, not this config knob).
        # setdefault so an explicit caller/env override still wins.
        # 64000: CEO-level deliverables (strategy paper + decision matrix +
        # web-doc) exceeded the prior 32000 ceiling — the CLI truncated the
        # artifact_write body mid-turn and the subtask failed with
        # "exceeded the 32000 output token maximum", mislabeled as a review
        # NEEDS_USER. 64000 is within current Claude models' output max.
        env.setdefault("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "64000")
        return env

    async def _read_stdout(self) -> None:
        """Translate each stdout JSONL line into unified events.

        Each raw line is appended to the transcript file as well — keeps
        the on-disk record the canonical replay surface (contract §5).
        """
        assert self._process is not None
        assert self._process.stdout is not None
        try:
            async for raw_line in self._process.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug(
                        "claude-stream: non-json stdout line ignored (session=%s): %r",
                        self.session_id,
                        line[:200],
                    )
                    continue
                # THE CLI ASKS THE HOST: a built-in tool waits for okuro's
                # gate. Answered off the reader so the stream keeps flowing
                # while a human decides (native_approval).
                if isinstance(parsed, dict) and parsed.get("type") == "control_request":
                    self._on_control_request(parsed)
                    continue
                # Capture the claude session id on first sight.
                if (
                    isinstance(parsed, dict)
                    and parsed.get("type") == "system"
                    and parsed.get("subtype") == "init"
                ):
                    self._state.claude_session_id = parsed.get("session_id")
                # The streaming message's id, for the tokens that follow —
                # claude's deltas do not carry one (translate_claude_event).
                if isinstance(parsed, dict) and parsed.get("type") == "stream_event":
                    sub = parsed.get("event") or {}
                    if sub.get("type") == "message_start":
                        self._state.streaming_message_id = (
                            (sub.get("message") or {}).get("id")
                        )
                events = translate_claude_event(
                    parsed,
                    seq=self._state.seq,
                    session_id=self.session_id,
                    ts=_iso_now(),
                    multi_turn=self.multi_turn,
                    message_id=self._state.streaming_message_id,
                    tool_blocks=self._state.tool_blocks,
                )
                for evt in events:
                    if (
                        evt.get("type") == "tool_call_done"
                        and evt.get("call_id") in self._denied_calls
                    ):
                        evt["outcome"] = "denied"
                    await self._emit(evt)
        except Exception:  # noqa: BLE001
            logger.exception(
                "claude-stream: stdout reader crashed (session=%s)", self.session_id
            )

    # -- the stdio permission prompt (native_approval) ------------------------

    def _on_control_request(self, raw: dict) -> None:
        """Schedule the answer to one CLI control request. Never raises."""
        task = asyncio.ensure_future(self._answer_control_request(raw))
        self._permission_tasks.add(task)
        task.add_done_callback(self._permission_tasks.discard)

    async def _answer_control_request(self, raw: dict) -> None:
        from .native_approval import control_error, control_response, decide

        request_id = str(raw.get("request_id") or "")
        req = raw.get("request") or {}
        try:
            if req.get("subtype") != "can_use_tool":
                await self._write_stdin(
                    control_error(request_id, f"unsupported control request {req.get('subtype')!r}")
                )
                return
            decision = await decide(
                session_id=self.session_id,
                tool_name=str(req.get("tool_name") or ""),
                tool_input=req.get("input") if isinstance(req.get("input"), dict) else {},
                tool_use_id=req.get("tool_use_id"),
                mcp_server_key=self.INLINE_MCP_SERVER_KEY,
            )
            if not decision.allow and req.get("tool_use_id"):
                self._denied_calls.add(str(req["tool_use_id"]))
            await self._write_stdin(control_response(request_id, decision))
        except Exception:  # noqa: BLE001 — never leave the CLI waiting
            logger.exception(
                "claude-stream: control request failed (session=%s)", self.session_id
            )
            try:
                await self._write_stdin(control_error(request_id, "okuro failed to decide"))
            except Exception:  # noqa: BLE001
                pass

    async def _write_stdin(self, envelope: dict) -> None:
        """One JSON line onto the CLI's stdin, serialised with user turns."""
        if self._process is None or self._process.stdin is None:
            return
        line = (json.dumps(envelope) + "\n").encode("utf-8")
        async with self._stdin_lock:
            try:
                self._process.stdin.write(line)
                await self._process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                logger.warning(
                    "claude-stream: stdin closed for session=%s (%s)", self.session_id, exc
                )

    async def _read_stderr(self) -> None:
        """Tee stderr to the transcript only — NEVER to the event stream.

        Contract §1.5 — gemini's noisy stderr would poison the SSE
        channel. Apply the same discipline universally so a future
        adapter doesn't accidentally leak.
        """
        assert self._process is not None
        if self._process.stderr is None:
            return
        try:
            async for raw_line in self._process.stderr:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\n")
                if not line:
                    continue
                # Retained for the failure path only — never emitted live.
                self._stderr_tail.append(line)
                await self._append_transcript_raw(
                    {
                        "_envelope": "stderr",
                        "session_id": self.session_id,
                        "ts": _iso_now(),
                        "line": line,
                    }
                )
        except Exception:  # noqa: BLE001
            logger.exception(
                "claude-stream: stderr reader crashed (session=%s)", self.session_id
            )

    async def _watch_process(self) -> None:
        """Watch the subprocess for exit, then close the event stream.

        We don't bake exit-code semantics into a unified event (the
        ``result`` stream-json envelope from claude already carries
        success/error) — but if the process exits without emitting a
        result envelope (e.g. SIGKILL), we synthesize a terminal
        ``status`` event so the registry's lifecycle hook can flip the
        DB row.
        """
        if self._process is None:
            return
        try:
            rc = await self._process.wait()
        except Exception:  # noqa: BLE001
            rc = -1

        # If we already emitted a terminal status (cancel or
        # claude-result), keep it; otherwise synthesize one.
        if self._state.status == "running":
            if rc == 0:
                self._state.status = "done"
            elif self._state.status == "running":
                self._state.status = "error"
            # A BARE rc IS NOT A DIAGNOSIS. Reaching here with a nonzero rc
            # means claude died WITHOUT a `result` envelope, so nothing has
            # said why — and MEASURED 2026-09-30, the most common cause
            # produces no stdout at all: `--mcp-config` pointed at a missing
            # file exits rc=1 with zero stdout lines and
            # "Error: Invalid MCP configuration" on stderr, which until now
            # went to the transcript and nowhere else. The error goes out
            # BEFORE the terminal status so a consumer that stops on a
            # terminal state has already seen the reason.
            # -15 is our own cancel path, not a failure.
            if rc not in (0, -15):
                await self._emit(
                    turn_failed_event(
                        cli="claude",
                        rc=rc,
                        tail=self._stderr_tail.snapshot(),
                        tail_truncated=self._stderr_tail.truncated,
                        detail={"model": self.model, "source": "process_exit"},
                    )
                )
            await self._emit(
                {
                    "type": "status",
                    "state": self._state.status,
                    "detail": {"returncode": rc},
                }
            )
        # Drain the stdout/stderr reader tasks before signalling the
        # consumer.
        for task in list(self._readers):
            if task is asyncio.current_task():
                continue
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=1.0)

        if not self._state.ended_at:
            self._state.ended_at = _iso_now()
        # Sentinel — signals .stream() to break.
        await self._event_queue.put(None)

    async def _cleanup_readers(self) -> None:
        """Cancel any reader tasks still alive and wait for them."""
        for task in list(self._readers):
            if task is asyncio.current_task():
                continue
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)

    async def _emit(self, payload: dict) -> None:
        """Stamp the event with seq/ts, append to transcript, enqueue.

        Mutating ``seq`` lives here so the translator stays pure.
        """
        # A call okuro announces is dropped BEFORE it costs a seq and
        # before it reaches the transcript — the SSE route replays the
        # transcript on reconnect, so a later filter would show the
        # duplicate again after a refresh.
        if self._announce_filter(payload):
            return
        # NO SECRET VALUE IS PERSISTED OR BROADCAST (owner rule 2026-10-14):
        # transcript, queue, SSE bus and listeners all get the redacted event.
        # In place, so a caller holding this dict still sees its stamped seq.
        payload.update(redact_event(payload))
        if payload.get("type") in LIVE_ONLY_EVENT_TYPES:
            # Listeners only (the SSE bus): no seq, no transcript, no queue.
            payload.setdefault("ts", _iso_now())
            payload.setdefault("session_id", self.session_id)
            payload.pop("seq", None)
            for cb in list(self._on_event_callbacks):
                try:
                    cb(payload)
                except Exception:  # noqa: BLE001
                    logger.exception("claude-stream: callback error (session=%s)", self.session_id)
            return
        # The registry's allocator WINS over a pre-stamped seq: the pure
        # translators pre-compute `seq + len(out)` for a fan-out, and those
        # numbers come from the private counter this exists to replace.
        if self._seq_allocator is not None:
            payload["seq"] = self._seq_allocator()
        elif "seq" not in payload:
            payload["seq"] = self._state.seq
        if "ts" not in payload:
            payload["ts"] = _iso_now()
        if "session_id" not in payload:
            payload["session_id"] = self.session_id
        # A USER MESSAGE IS NAMED BY THE SEQ IT GOT, not by this adapter's
        # private counter: a fresh adapter (reattach: /mcp reconnect, /model,
        # /tools) restarts that at 0, and its first echo was `user-0` again —
        # a second message under the first one's id (measured 2026-10-14).
        if payload.get("type") == "user_echo":
            payload["message_id"] = f"user-{payload['seq']}"
        self._state.seq = int(payload["seq"]) + 1
        self._state.last_event_at = payload["ts"]

        # Mirror terminal status into local state so .status reflects
        # what the consumer just saw.
        if payload.get("type") == "status":
            state = payload.get("state")
            if state in {"done", "cancelled", "error", "paused", "running"}:
                self._state.status = state
                if state in {"done", "cancelled", "error"} and not self._state.ended_at:
                    self._state.ended_at = payload["ts"]

        await self._append_transcript_raw(payload)
        await self._event_queue.put(payload)
        for cb in list(self._on_event_callbacks):
            try:
                cb(payload)
            except Exception:  # noqa: BLE001
                logger.exception("claude-stream: callback error (session=%s)", self.session_id)

    async def _emit_error(self, code: str, message: str, recoverable: bool) -> None:
        await self._emit(
            {
                "type": "error",
                "code": code,
                "message": message,
                "recoverable": recoverable,
            }
        )

    async def _append_transcript_raw(self, record: dict) -> None:
        """Append a single JSON line to the on-disk transcript.

        Holds an asyncio lock so concurrent writers (stdout reader +
        stderr reader + emit() callers) cannot interleave bytes mid-line.
        """
        record = redact_event(record)  # stderr tee lines too (okuro.keyring.redact)
        async with self._transcript_lock:
            try:
                line = json.dumps(record, default=str)
            except (TypeError, ValueError):
                line = json.dumps(
                    {
                        "_envelope": "unencodable",
                        "session_id": self.session_id,
                        "ts": _iso_now(),
                    }
                )
            with self.transcript_path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")

    def set_seq_allocator(self, allocator: Any) -> None:
        """Take sequence numbers from ``allocator`` instead of the local counter.

        Installed by :class:`~okuro.bridge.streaming.registry.StreamRegistry`
        at create() time. The registry also stamps the approval gate's events
        from the same allocator, and BOTH write into this transcript — so a
        private counter here would hand out a seq the gate had already used
        and the SSE route's replay de-dupe would drop one of the two events.
        """
        self._seq_allocator = allocator

    def on_event(self, callback: Any) -> None:
        """Register a synchronous callback fired for every emitted event.

        Used by the registry to drive ``sessions_inline.last_event_at``
        bumps without blocking the async pipeline. Callbacks must not
        raise; any exception is logged and swallowed.
        """
        self._on_event_callbacks.append(callback)


def _iso_now() -> str:
    """ISO-8601 UTC timestamp matching the schema's datetime('now') style."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
