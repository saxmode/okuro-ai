# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The tool surface a LOCAL model sees — a small hot core of okuro
#          tools plus two meta tools (okuro_tool_search / okuro_tool_call),
#          every call made over okuro's per-session HTTP MCP mount so the tier
#          matrix and approval gate apply.
# index:
#   constants (HOT_CORE / SMALL_CORE / BLOCKED_TOOLS / meta tool specs)
#   def clean_result_text
#   def compact_tool_spec / def _first_sentence
#   class ToolOutcome / class CallView
#   class McpConnection            (one MCP client session on its own task)
#   class OkuroToolSurface
# AGENT_HEADER_END -->
"""Tools for local models.

WHY NOT ALL ~300. A local model cannot take every okuro schema: measured
2026-09-22 the full ``tools/list`` is ~300 KB of JSON, several times the whole
context of the ``fast`` tier (8,192 tokens), and tool-choice accuracy falls
with the size of the menu long before the context is full. The shape here is
the one decided in memory "Lazy tool loading strategy" (2026-06): a small
native surface + a HOT CORE + search/call meta tools for the long tail.

THE HOT CORE IS TELEMETRY, NOT TASTE. ``tool_performance`` over the last 30
days (read through the daemon, 2026-09-22), read-tier tools by calls:
``read_memory`` 2,475 · ``cortex_search_code`` 1,707 · ``artifact_get``
1,251 · ``cortex_read_section`` 535 · ``cortex_search`` 251 (155 sessions) ·
``artifact_search`` 203. Those six, plus ``web_search`` / ``web_fetch`` (the
owner's requirement; exposed only when the server actually serves them). Left
out on purpose: the close-out writes (``write_memory`` 2,402, ``log_progress``,
``artifact_write``, ``session_report``) are protocol for CLI agents and are
write-tier — reachable through ``okuro_tool_call``, where the gate asks;
``bootstrap`` / ``bootstrap_project`` are done by the loop itself and would put
a 50,000-char packet into an 8k context. A model under 16k context gets
:data:`SMALL_CORE`.

ONE GATE. Every okuro call — hot core AND meta — is a real ``tools/call`` of
the REAL tool name on ``/mcp/v1`` with the session's own bearer, so the server
resolves the tier, consults the approval gate and writes the audit row exactly
as it does for claude/codex/antigravity. The tier this module computes is for
DISPLAY only (the ``tier`` field of ``tool_call_start``); enforcement is the
server's.

ONE GATE FOR OUTSIDE SERVERS TOO, which is why this module no longer opens
them itself. An allowlisted external MCP server is published on okuro's own
``/mcp/v1`` surface as ``ext__<server>__<tool>``
(:mod:`okuro.mcp.external_servers`), so it arrives in ``tools/list`` here like
any other tool and its calls take the same gated path. The earlier version
connected to those servers directly from this file: it worked, but only for
local models, and it bypassed the tier matrix, the approval gate and the audit
row — the allowlist was the ONLY authorisation. One proxied surface fixes both
halves at once (DP10).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import contextvars
from dataclasses import dataclass
from typing import Any, Callable, Optional

#: The local loop's id for the tool call being run (set by
#: ``local_agent._call_as``); sent to okuro as ``_meta.okuro/providerCallId``.
current_provider_call_id: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "okuro_local_provider_call_id", default=None
)

log = logging.getLogger("okuro.bridge.local_tools")

#: Native tools for a model with >= 16k context, in telemetry order — plus
#: ``make`` (the abilities: picture, clip, voice, text, See), the owner's
#: requirement since "Chat joins" (okuro-ai-abilities p5, C4): a chat asked
#: to make a picture must not first have to search for how.
HOT_CORE: tuple[str, ...] = (
    "read_memory",
    "cortex_search",
    "cortex_search_code",
    "cortex_read_section",
    "artifact_search",
    "artifact_get",
    "web_search",
    "web_fetch",
    "make",
)
#: Native tools for a small-context model (< 16k tokens).
SMALL_CORE: tuple[str, ...] = ("read_memory", "cortex_search", "web_search", "make")
SMALL_CONTEXT_TOKENS = 16_384

META_SEARCH = "okuro_tool_search"
META_CALL = "okuro_tool_call"

#: Never callable from a local agent, whatever the gate would say. Recursion
#: (an agent starting agents), a second LLM spend path, or a packet no local
#: context can hold.
BLOCKED_TOOLS: dict[str, str] = {
    "local_agent_run": "a local agent cannot start another local agent",
    "bridge_invoke": "a local agent does not call other LLMs",
    "bridge_stream_start": "a local agent does not open streaming sessions",
    "bridge_stream_input": "a local agent does not drive streaming sessions",
    "bridge_stream_cancel": "a local agent does not drive streaming sessions",
    "bridge_stream_approve": "a local agent cannot approve its own tool calls",
    "bootstrap": "the loop bootstraps its own MCP session",
    "bootstrap_project": "the project packet is larger than a local context",
}

_DESC_CHARS = 300
_PARAM_DESC_CHARS = 120
_SEARCH_DESC_CHARS = 160
_RULE_PREFIX_TAG = "[okuro·rules]"
_SEPARATOR = "\n\n---\n\n"


def _meta_specs() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": META_SEARCH,
                "description": (
                    "Find an okuro tool that is not in your list. Returns tool "
                    "names, what each does and its parameters. Then call it with "
                    f"{META_CALL}."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string",
                                  "description": "What you need, in a few words"},
                        "limit": {"type": "integer", "description": "Max results (default 6)"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": META_CALL,
                "description": (
                    f"Call any okuro tool by name (find names with {META_SEARCH}). "
                    "Write tools may need the user's approval or be denied."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Exact tool name"},
                        "arguments": {"type": "object",
                                      "description": "The tool's arguments as a JSON object"},
                    },
                    "required": ["name"],
                },
            },
        },
    ]


# ---------------------------------------------------------------------------
# Result hygiene + schema compaction
# ---------------------------------------------------------------------------


def clean_result_text(text: str) -> str:
    """Drop the per-turn guidance okuro attaches for CLI agents.

    The middleware prefixes the first few results with a one-line
    ``[okuro·rules] …`` banner and can add ``_compliance_warning`` to JSON
    results. Both are addressed to a CLI agent's protocol (close-out calls,
    reply format) and cost a small context on every call; the local loop's own
    system prompt carries what applies to it. Nothing else is touched.
    """
    if not isinstance(text, str):
        return text
    out = text
    if out.startswith(_RULE_PREFIX_TAG) and _SEPARATOR in out:
        out = out.split(_SEPARATOR, 1)[1]
    stripped = out.lstrip()
    if stripped.startswith("{") and "_compliance_warning" in stripped:
        try:
            data = json.loads(stripped)
        except (TypeError, ValueError):
            return out
        if isinstance(data, dict) and "_compliance_warning" in data:
            data.pop("_compliance_warning", None)
            return json.dumps(data, indent=1, default=str)
    return out


def _first_sentence(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    dot = max(cut.rfind(". "), cut.rfind("; "))
    if dot >= limit // 2:
        return cut[: dot + 1]
    return cut.rstrip() + "…"


def _compact_schema(schema: Any) -> dict:
    """Shorten property descriptions; keep types, enums, required, defaults."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out: dict = {"type": schema.get("type", "object")}
    props = schema.get("properties") or {}
    new_props: dict = {}
    for key, prop in props.items():
        if not isinstance(prop, dict):
            new_props[key] = prop
            continue
        p = {k: v for k, v in prop.items() if k not in ("description", "examples", "title")}
        if prop.get("description"):
            p["description"] = _first_sentence(str(prop["description"]), _PARAM_DESC_CHARS)
        new_props[key] = p
    out["properties"] = new_props
    if schema.get("required"):
        out["required"] = list(schema["required"])
    return out


def compact_tool_spec(name: str, description: str, input_schema: Any) -> dict:
    """An MCP tool as an OpenAI ``tools`` entry, sized for a local context."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": _first_sentence(description or "", _DESC_CHARS),
            "parameters": _compact_schema(input_schema),
        },
    }


def _param_line(schema: Any) -> str:
    if not isinstance(schema, dict):
        return ""
    req = set(schema.get("required") or [])
    parts = []
    for key, prop in (schema.get("properties") or {}).items():
        typ = prop.get("type", "any") if isinstance(prop, dict) else "any"
        parts.append(f"{key}:{typ}{'*' if key in req else ''}")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@dataclass
class ToolOutcome:
    """What one tool call produced, as the loop and the event stream need it.

    ``outcome`` uses the unified vocabulary of ``tool_call_done``: auto |
    approved | denied | edited | timeout | error.
    """

    text: str
    outcome: str = "auto"
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.outcome in ("auto", "approved", "edited")


@dataclass
class CallView:
    """How a call is SHOWN: the real tool behind a meta call, its tier, server."""

    tool_name: str
    args: dict
    tier: str
    #: The surface the call is routed to; None when it never leaves the loop.
    server: Optional[str]
    via: Optional[str] = None


# ---------------------------------------------------------------------------
# One MCP client session, owned by one task
# ---------------------------------------------------------------------------

#: The MCP client-session factories live in :mod:`okuro.mcp.external_servers`
#: now that they serve two callers — this surface's connection to okuro's own
#: ``/mcp/v1``, and the proxy that publishes an outside server's tools ON that
#: mount. Re-exported so existing importers of this module keep working.
from okuro.mcp.external_servers import (  # noqa: E402
    SessionFactory,
    http_session_factory,
    stdio_session_factory,
)


class McpConnection:
    """An MCP client session that lives on ONE task.

    The SDK's transports are anyio task groups: they must be exited by the
    task that entered them. A loop that opened the session in one turn and
    used it from the next would trip that. So a runner task owns the
    ``async with`` and serves requests from a queue until :meth:`aclose`.
    Requests are served one at a time — the loop runs tools sequentially.
    """

    def __init__(self, factory: SessionFactory, *, name: str = "okuro",
                 call_timeout_s: float = 900.0) -> None:
        self.name = name
        self._factory = factory
        self._call_timeout_s = call_timeout_s
        self._queue: "asyncio.Queue[Optional[tuple]]" = asyncio.Queue()
        self._ready: Optional[asyncio.Future] = None
        self._task: Optional[asyncio.Task] = None

    async def open(self) -> None:
        if self._task is not None:
            return
        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        self._task = asyncio.create_task(self._run(), name=f"mcp-{self.name}")
        await self._ready

    async def _run(self) -> None:
        assert self._ready is not None
        try:
            async with self._factory() as session:
                if not self._ready.done():
                    self._ready.set_result(True)
                while True:
                    item = await self._queue.get()
                    if item is None:
                        return
                    fut, fn = item
                    if fut.cancelled():
                        continue
                    try:
                        result = await fn(session)
                    except Exception as exc:  # noqa: BLE001 — handed to the caller
                        if not fut.done():
                            fut.set_exception(exc)
                    else:
                        if not fut.done():
                            fut.set_result(result)
        except Exception as exc:  # noqa: BLE001 — connect failure surfaces on open()
            if self._ready is not None and not self._ready.done():
                self._ready.set_exception(exc)
            else:
                log.warning("mcp connection %s closed: %s", self.name, exc)
        finally:
            # Fail anything still queued rather than leave a caller waiting.
            while not self._queue.empty():
                item = self._queue.get_nowait()
                if item is not None and not item[0].done():
                    item[0].set_exception(ConnectionError(f"mcp {self.name} closed"))

    async def _submit(self, fn: Callable[[Any], Any]) -> Any:
        if self._task is None or self._task.done():
            raise ConnectionError(f"mcp {self.name} is not open")
        fut = asyncio.get_running_loop().create_future()
        await self._queue.put((fut, fn))
        return await asyncio.wait_for(fut, timeout=self._call_timeout_s)

    async def list_tools(self) -> list[Any]:
        async def fn(session):
            out, cursor = [], None
            while True:
                res = await session.list_tools(cursor) if cursor else await session.list_tools()
                out.extend(res.tools)
                cursor = getattr(res, "nextCursor", None)
                if not cursor:
                    return out
        return await self._submit(fn)

    async def call_tool(self, name: str, arguments: dict) -> tuple[bool, str]:
        """``(is_error, text)`` — text blocks joined; non-text blocks summarised.

        The loop's id for the call (``current_provider_call_id``) rides in the
        request ``_meta`` as ``okuro/providerCallId`` — read HERE, on the
        caller's task, because ``fn`` runs on the connection's own task.
        """
        call_id = current_provider_call_id.get()
        meta = {"okuro/providerCallId": call_id} if call_id else None

        async def fn(session):
            # meta only when there is one: a call outside the loop (or a
            # session double) keeps the two-argument call it always made.
            res = (await session.call_tool(name, arguments, meta=meta) if meta
                   else await session.call_tool(name, arguments))
            parts = []
            for block in res.content or []:
                text = getattr(block, "text", None)
                if text is not None:
                    parts.append(text)
                else:
                    parts.append(f"[{getattr(block, 'type', 'content')} block omitted]")
            return bool(getattr(res, "isError", False)), "\n".join(parts)
        return await self._submit(fn)

    async def aclose(self) -> None:
        if self._task is None:
            return
        if not self._task.done():
            await self._queue.put(None)
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=5.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task
        self._task = None


# ---------------------------------------------------------------------------
# The surface
# ---------------------------------------------------------------------------


def _display_tier(name: str, args: dict) -> str:
    try:
        from okuro.sense.tool_tiers import (
            load_tier_overrides,
            merge_tier_rules,
            resolve_tool_policy,
        )

        rules, policies = load_tier_overrides()
        tier, _policy = resolve_tool_policy(
            name, args, rule_overrides=merge_tier_rules(rules), policy_overrides=policies)
        return tier
    except Exception:  # noqa: BLE001 — display only
        return "read"


def _inner_arguments(args: dict) -> Any:
    """The wrapped tool's arguments of an ``okuro_tool_call``: a dict, a JSON
    string of one (models send both), or — anything else — returned as is
    for the caller to refuse."""
    inner = args.get("arguments", {})
    if isinstance(inner, str):
        try:
            return json.loads(inner or "{}")
        except ValueError:
            return None
    return inner


def _server_of(name: str) -> str:
    """Which MCP surface a tool name belongs to — ``okuro`` or a server name."""
    try:
        from okuro.mcp.external_servers import server_label_for_tool

        return server_label_for_tool(name)
    except Exception:  # noqa: BLE001 — display only
        return "okuro"


def _denial_status(text: str) -> Optional[str]:
    """``denied`` / ``timeout`` when the server's gate refused the call."""
    stripped = (text or "").lstrip()
    if not stripped.startswith("{") or "approval_denied" not in stripped:
        return None
    try:
        data = json.loads(stripped)
    except (TypeError, ValueError):
        return None
    if isinstance(data, dict) and data.get("error") == "approval_denied":
        return "timeout" if data.get("status") == "timeout" else "denied"
    return None


class OkuroToolSurface:
    """okuro's tools (+ allowlisted externals) as a local model sees them."""

    def __init__(
        self,
        okuro: McpConnection,
        *,
        core: Optional[tuple[str, ...]] = None,
        bootstrap: bool = True,
        provider_label: str = "okuro-local",
        extra_core: tuple[str, ...] = (),
    ) -> None:
        self.okuro = okuro
        self._core_override = core
        #: Native on top of the core, for one KIND of session (the chat's
        #: co-presence tools — see LocalStreamAdapter.CHAT_NATIVE_TOOLS).
        self._extra_core = tuple(extra_core)
        self._bootstrap = bootstrap
        self._provider_label = provider_label
        self._catalog: dict[str, dict] = {}       # tool name -> {description, schema}
        self._native: list[str] = []
        self.behavioral_contract: Optional[str] = None
        self.opened = False

    # -- lifecycle ---------------------------------------------------------

    async def open(self, *, context_tokens: Optional[int] = None) -> None:
        await self.okuro.open()
        if self._bootstrap:
            # okuro's A8 gate refuses every tool on an MCP session that has not
            # bootstrapped. The FILTERED form (behavioral only, no task hint so
            # no project half) clears it for ~4.5 KB instead of ~50 KB, and its
            # one section is the owner's behavioral contract — kept for the
            # interactive system prompt.
            is_error, text = await self.okuro.call_tool(
                "bootstrap", {"sections": ["behavioral"], "provider": self._provider_label})
            if is_error:
                raise RuntimeError(f"okuro bootstrap refused: {text[:300]}")
            self.behavioral_contract = _extract_section(text, "## Behavioral Contract")
        for tool in await self.okuro.list_tools():
            self._catalog[tool.name] = {
                "description": getattr(tool, "description", "") or "",
                "schema": getattr(tool, "inputSchema", None) or {},
            }
        core = self._core_override
        if core is None:
            small = context_tokens is not None and context_tokens < SMALL_CONTEXT_TOKENS
            core = SMALL_CORE if small else HOT_CORE
        core = tuple(core) + tuple(n for n in self._extra_core if n not in core)
        self._native = [n for n in core if n in self._catalog and n not in BLOCKED_TOOLS]
        self.opened = True

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self.okuro.aclose()

    # -- what the model sees -----------------------------------------------

    @property
    def native_tools(self) -> list[str]:
        return list(self._native)

    def openai_tools(self) -> list[dict]:
        specs = [
            compact_tool_spec(n, self._catalog[n]["description"], self._catalog[n]["schema"])
            for n in self._native
        ]
        return specs + _meta_specs()

    def knows(self, name: str) -> bool:
        return name in self._native or name in (META_SEARCH, META_CALL)

    def describe_call(self, name: str, args: dict) -> CallView:
        if name == META_CALL:
            # THE CARD IS THE WRAPPED TOOL'S, with the arguments okuro will
            # actually run it with — parsed exactly as _meta_call parses them
            # (a JSON-string ``arguments`` used to show as {}).
            target = str(args.get("name") or "")
            inner = _inner_arguments(args)
            # A call _meta_call refuses itself (unknown, blocked, the meta
            # tools, unreadable arguments) never reaches okuro, so okuro
            # never announces it: no server, and the loop's own card stays.
            # With "okuro" stamped on it, its card was suppressed AND okuro
            # never drew one — the call vanished from the conversation.
            routed = (isinstance(inner, dict) and target in self._catalog
                      and target not in BLOCKED_TOOLS
                      and target not in (META_CALL, META_SEARCH))
            shown = inner if isinstance(inner, dict) else {}
            return CallView(target or META_CALL, shown, _display_tier(target, shown),
                            _server_of(target) if routed else None, via=META_CALL)
        if name == META_SEARCH:
            return CallView(name, args, "read", "okuro-local")
        return CallView(name, args, _display_tier(name, args), _server_of(name))

    # -- execution ---------------------------------------------------------

    async def call(self, name: str, args: dict) -> ToolOutcome:
        if name == META_SEARCH:
            return self._search(args)
        if name == META_CALL:
            return await self._meta_call(args)
        if name in self._native:
            return await self._call_okuro(name, args)
        return ToolOutcome(
            text=json.dumps({"error": "unknown_tool", "tool": name,
                             "hint": f"use {META_SEARCH} to find tools"}),
            outcome="error", error="unknown_tool")

    async def _meta_call(self, args: dict) -> ToolOutcome:
        target = args.get("name")
        inner = _inner_arguments(args)
        if not isinstance(target, str) or not target:
            return _err("missing_name", f"{META_CALL} needs the tool name")
        if not isinstance(inner, dict):
            return _err("bad_arguments", "arguments must be a JSON object")
        if target in BLOCKED_TOOLS:
            return _err("blocked", f"{target}: {BLOCKED_TOOLS[target]}")
        if target in (META_CALL, META_SEARCH):
            return _err("blocked", "call the meta tool directly, not through itself")
        if target not in self._catalog:
            return _err("unknown_tool", f"no okuro tool named {target!r} — use {META_SEARCH}")
        return await self._call_okuro(target, inner)

    async def _call_okuro(self, name: str, args: dict) -> ToolOutcome:
        return await self._call_conn(self.okuro, name, args)

    async def _call_conn(self, conn: McpConnection, name: str, args: dict) -> ToolOutcome:
        try:
            is_error, text = await conn.call_tool(name, args)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — reported to the model, not raised
            return ToolOutcome(text=json.dumps({"error": "tool_call_failed", "detail": str(exc)}),
                               outcome="error", error=str(exc))
        text = clean_result_text(text)
        denial = _denial_status(text)
        if denial:
            return ToolOutcome(text=text, outcome=denial, error="approval_denied")
        if is_error:
            return ToolOutcome(text=text, outcome="error", error=_first_sentence(text, 200))
        return ToolOutcome(text=text, outcome="auto")

    def _search(self, args: dict) -> ToolOutcome:
        query = str(args.get("query") or "").strip()
        try:
            limit = max(1, min(12, int(args.get("limit") or 6)))
        except (TypeError, ValueError):
            limit = 6
        if not query:
            return _err("missing_query", "okuro_tool_search needs a query")
        hits = rank_tools(query, self._search_entries(), limit=limit)
        return ToolOutcome(text=json.dumps({
            "query": query,
            "tools": hits,
            "how": f"call one with {META_CALL}(name, arguments); * = required",
        }, indent=1))

    def _search_entries(self) -> dict[str, dict]:
        # The catalog already carries an allowlisted external server's tools:
        # they are published on okuro's own /mcp/v1 surface under
        # ``ext__<server>__<tool>``, so ``tools/list`` returns them like any
        # other. That is the point of proxying rather than connecting twice.
        return {n: e for n, e in self._catalog.items() if n not in BLOCKED_TOOLS}


def rank_tools(query: str, entries: dict[str, dict], *, limit: int = 6) -> list[dict]:
    """Rank tools for a free-text query.

    Tier 1 is ``get_catalog``'s own rule — the whole query as a
    case-insensitive substring of ``name + description`` — so anything
    ``mcp_catalog(search=…)`` finds ranks first. A local model rarely asks in
    one exact phrase, so tier 2 scores keyword overlap (name hits weigh 3×).
    """
    needle = query.lower()
    words = [w for w in re.findall(r"[a-z0-9]+", needle) if len(w) >= 3]
    scored = []
    for name, entry in entries.items():
        desc = str(entry.get("description") or "")
        hay_name = name.lower()
        hay = f"{hay_name} {desc.lower()}"
        score = 0.0
        if needle == hay_name:
            score += 100
        if needle in hay:
            score += 50
        for w in words:
            if w in hay_name:
                score += 3
            elif w in hay:
                score += 1
        if score:
            scored.append((score, name, entry))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [
        {"name": name,
         "does": _first_sentence(str(entry.get("description") or ""), _SEARCH_DESC_CHARS),
         "params": _param_line(entry.get("schema"))}
        for _s, name, entry in scored[:limit]
    ]


def _err(code: str, detail: str) -> ToolOutcome:
    return ToolOutcome(text=json.dumps({"error": code, "detail": detail}),
                       outcome="error", error=code)


def _extract_section(packet: str, heading: str) -> Optional[str]:
    """One ``## `` section of a bootstrap packet, heading included."""
    start = (packet or "").find(heading)
    if start < 0:
        return None
    rest = packet[start + len(heading):]
    nxt = rest.find("\n## ")
    body = rest if nxt < 0 else rest[:nxt]
    return (heading + body).strip()


__all__ = [
    "BLOCKED_TOOLS", "CallView", "HOT_CORE", "META_CALL", "META_SEARCH",
    "McpConnection", "OkuroToolSurface", "SMALL_CORE", "SessionFactory", "ToolOutcome",
    "clean_result_text", "compact_tool_spec", "http_session_factory", "rank_tools",
    "stdio_session_factory",
]
