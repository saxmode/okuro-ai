# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bridge module tools — unified LLM bridge.
# index: imports | def _text | def get_tools
# AGENT_HEADER_END -->
"""Bridge module tools — unified LLM bridge.

Extracted from bridge/mcp_server.py for use by the unified okuro.mcp.server.
"""

import asyncio
import json
import logging

from mcp.types import Tool, TextContent

logger = logging.getLogger(__name__)

# Per-MCP-process serialization for bridge_invoke. Without this, a
# subagent that fires multiple bridge_invoke calls in rapid succession
# (observed: 3 calls in 11s during a deliberate task) spawns
# concurrent nested CLI subprocesses that collide on the parent's
# process group (start_new_session=True) and end up SIGTERM-ing the
# subagent itself with exit 143. One in-flight at a time keeps the
# nested-CLI tree well-formed; queued calls add latency but never
# corrupt the run.
_BRIDGE_INVOKE_LOCK = asyncio.Lock()


def _text(data) -> list[TextContent]:
    if isinstance(data, str):
        return [TextContent(type="text", text=data)]
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


#: The okuro tools a read-only bridge call keeps (``read_only: true``): reading
#: memory, artifacts, todos and code — nothing that writes, spends or spawns.
READ_ONLY_TOOLS: tuple[str, ...] = (
    "read_memory", "artifact_get", "artifact_list", "artifact_search",
    "todo_list", "todo_get", "get_project", "get_progress", "project_status",
    "cortex_scope", "cortex_search", "cortex_search_code", "cortex_route",
    "cortex_read_header", "cortex_read_section", "cortex_read_file",
    "cortex_navigate", "cortex_context",
)


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="bridge_invoke",
            description=(
                "Route a prompt to the best LLM provider based on capability. "
                "Pass `images` to have the model LOOK at local image files and "
                "answer about them (capability='vision')."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "The prompt to send (or use prompt_file)"},
                    "prompt_file": {"type": "string", "description": "Path to a file whose contents are the prompt — for large prompts (e.g. full bootstrap packets). Takes precedence over prompt."},
                    "capability": {"type": "string", "description": "Routing capability", "default": "quality"},
                    "provider": {"type": "string", "description": "Force specific provider"},
                    "images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Absolute paths to local images (png/jpg/jpeg/webp/gif) "
                            "for the model to look at. Use capability='vision'. "
                            "This is image INPUT — for image GENERATION the tool "
                            "is comfy_generate / illustrate, not this."
                        ),
                    },
                    "system_prompt": {"type": "string", "description": "System prompt for the model"},
                    "temperature": {
                        "type": "number",
                        "description": (
                            "Sampling temperature. Only some routes honour it — the "
                            "result's `params` says whether this one did."
                        ),
                    },
                    "read_only": {
                        "type": "boolean",
                        "description": (
                            "The call only READS — pass true for a review, critique or "
                            "question about code. The route then runs in the provider's "
                            "own read-only mode (codex: --sandbox read-only; claude: "
                            "dontAsk with read tools) with okuro's read tools only. A "
                            "provider without a read-only mode is skipped, or the call is "
                            "refused — never run with its full surface."
                        ),
                    },
                    "require": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Parameters the call must not run without (e.g. "
                            "['temperature']): a route that cannot honour them is "
                            "skipped, or the call is refused with the reason."
                        ),
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="local_agent_run",
            description=(
                "Run a task on okuro's activated LOCAL model as an agent: it may "
                "call okuro's tools (memory, codebase, artifacts, web search, and "
                "any other okuro tool via search) and returns its answer plus a "
                "compact tool trace. Unattended: read tools run; any tool that "
                "would need approval is DENIED unless named in allow_tools; "
                "secrets/destructive tools are always denied. Errors with "
                "local_inference_unavailable when no local model is activated."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": (
                            "What the agent should do, as an okuro brief: `FIELD:` lines (KIND, SCOPE, "
                            "CONTEXT-ONLY, DELIVERABLE, DONE-WHEN, OUT-OF-SCOPE, INPUTS, PREREQUISITES). "
                            "An incomplete brief is refused with the template."
                        ),
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Activated bundle id or tier: fast | standard | quality "
                            "| long-ctx (default standard)"
                        ),
                    },
                    "system": {"type": "string", "description": "Optional extra instructions"},
                    "allow_tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Exact names of write-tier tools the agent may run without "
                            "approval (e.g. ['artifact_write']). No wildcards."
                        ),
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Model calls before tools are withdrawn (default 8, max 24)",
                    },
                    "timeout_s": {
                        "type": "integer",
                        "description": "Wall-clock limit in seconds (default 600)",
                    },
                },
                "required": ["task"],
            },
        ),
        Tool(
            name="coding_agent_run",
            description=(
                "Run okuro's native CODING agent on an activated local model: a "
                "tool-calling loop (bash / read_file / write_file) confined to a "
                "given working directory, driven by a tiny system prompt. Returns "
                "a transcript dict (turns, tokens, tool_calls, wall_time_s, "
                "stop_reason, passed). Unattended and sandbox-confined: file tools "
                "refuse paths outside workdir and bash runs with cwd/HOME=workdir "
                "— NOT an OS sandbox, so point it at a THROWAWAY directory. This is "
                "the `local-agentic` provider groundwork (interactive mode, a web "
                "Code surface and a hardened container are later increments). "
                "Errors with local_inference_unavailable when no local model is "
                "activated."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "model": {
                        "type": "string",
                        "description": (
                            "Activated bundle id or tier (e.g. a text.* id, or "
                            "fast | standard | quality | long-ctx)."
                        ),
                    },
                    "workdir": {
                        "type": "string",
                        "description": "Absolute path to the throwaway sandbox dir (created if missing).",
                    },
                    "task": {
                        "type": "string",
                        "description": (
                            "What the agent should build or fix, as an okuro brief: `FIELD:` lines (KIND, "
                            "SCOPE, CONTEXT-ONLY, DELIVERABLE, DONE-WHEN, OUT-OF-SCOPE, INPUTS, PREREQUISITES; "
                            "build/fix add REPO = workdir, BRANCH, COMMITS, CLOSE-OUT). An incomplete brief "
                            "is refused with the template."
                        ),
                    },
                    "max_turns": {
                        "type": "integer",
                        "description": "Model calls before the loop stops (default 24, max 100).",
                    },
                    "check_cmd": {
                        "type": "string",
                        "description": (
                            "Optional shell command run in workdir; exit code 0 marks "
                            "objective success (sets `passed`). Omitted -> passed is null."
                        ),
                    },
                    "seed": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional files copied flat into workdir before the run.",
                    },
                    "fresh": {
                        "type": "boolean",
                        "description": "Wipe workdir before seeding (default false).",
                    },
                },
                "required": ["model", "workdir", "task"],
            },
        ),
        Tool(
            name="bridge_decide",
            description=(
                "DECIDE mode: typed decisions instead of text. Give a state and named "
                "questions — choice (pick one option), noul (is this statement true?), "
                "score (rate on ordered levels) — and get a probability for every option "
                "plus a confidence to threshold on. Runs on okuro's local decision model "
                "(one forward pass per question, calibrated) and falls back to an LLM "
                "(calibrated=false) when none is available."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "state": {"description": "What the decision is about: text or a JSON object"},
                    "questions": {
                        "type": "object",
                        "description": (
                            "{id: {type: choice|noul|score, instructions: str, criteria: "
                            "{option: description|null} for choice, [levels] or "
                            "{level: description} for score, optional {true:…, false:…} for noul}}"
                        ),
                    },
                    "model": {"type": "string", "description": "A local decision bundle id (default: the fastest activated one)"},
                    "provider": {"type": "string", "enum": ["auto", "local", "llm"], "default": "auto"},
                },
                "required": ["state", "questions"],
            },
        ),
        Tool(
            name="bridge_providers",
            description="List available LLM providers and routing table.",
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="bridge_quota",
            description=(
                "Subscription budget per cloud provider the user is logged in to: "
                "used % per plan window, when it resets, and whether the current pace "
                "runs out first. Codex only — claude and antigravity read "
                "'quota not available' (their terms keep the login to their own app). "
                "NOT bridge_status, which only says whether a CLI is installed."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "refresh": {"type": "boolean", "default": False,
                                "description": "Poll the providers now instead of the last stored reading (<=5 min old)."},
                    "history_hours": {"type": "number",
                                      "description": "Also return the usage series of the last N hours."},
                },
            },
        ),
        Tool(
            name="bridge_status",
            description="Check bridge health and provider availability.",
            inputSchema={"type": "object", "properties": {}},
        ),
        # ------------------------------------------------------------------
        # Wave 2 — streaming surface (claude only). gemini/codex return a
        # structured ``adapter_not_implemented`` error. Wave 3 wires real
        # MCP HTTP target + approval gate; wave 4 promotes polling to SSE.
        # ------------------------------------------------------------------
        Tool(
            name="bridge_stream_start",
            description=(
                "Spawn a streaming CLI session for inline web chat. "
                "Returns the session_id used by the other bridge_stream_* tools."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "provider": {
                        "type": "string",
                        "description": (
                            "claude | codex | antigravity | local (local = an "
                            "activated local model running okuro's agent loop)"
                        ),
                    },
                    "model": {"type": "string", "description": "Provider model (e.g. sonnet)"},
                    "system": {"type": "string", "description": "Optional system prompt"},
                    "messages": {
                        "type": "array",
                        "description": "Optional initial user turns",
                        "items": {"type": "object"},
                    },
                    "tools": {
                        "type": "array",
                        "description": "Reserved for wave-3 MCP-tool whitelist; ignored in wave 2",
                        "items": {"type": "object"},
                    },
                    "todo_id": {
                        "type": "string",
                        "description": "Parent todos.id; a stub is created when omitted",
                    },
                },
                "required": ["provider"],
            },
        ),
        Tool(
            name="bridge_stream_event",
            description=(
                "Poll unified events from a streaming session. "
                "Returns events with seq >= since_seq, plus next_seq and a done flag. "
                "Polling delivery — SSE upgrade is wave 4."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "since_seq": {"type": "integer", "default": 0},
                },
                "required": ["session_id"],
            },
        ),
        Tool(
            name="bridge_stream_input",
            description="Push one user message into a running streaming session.",
            inputSchema={
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["session_id", "message"],
            },
        ),
        Tool(
            name="bridge_stream_cancel",
            description="SIGTERM the streaming session's CLI subprocess (2s grace, then SIGKILL).",
            inputSchema={
                "type": "object",
                "properties": {"session_id": {"type": "string"}},
                "required": ["session_id"],
            },
        ),
        # ------------------------------------------------------------------
        # Wave 3a — approval gate + audit ledger
        # ------------------------------------------------------------------
        Tool(
            name="bridge_stream_approve",
            description=(
                "Resolve a pending tool-approval request on a streaming session. "
                "decision ∈ approve|deny|edit. edited_args replaces the original "
                "args when decision='edit'. Returns {ok, invocation_id, decision}."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "invocation_id": {"type": "string"},
                    "decision": {
                        "type": "string",
                        "enum": ["approve", "deny", "edit"],
                    },
                    "edited_args": {
                        "type": "object",
                        "description": "Required when decision='edit'.",
                    },
                },
                "required": ["session_id", "invocation_id", "decision"],
            },
        ),
        Tool(
            name="list_tool_invocations",
            description=(
                "Audit ledger for an inline session — returns rows from "
                "tool_invocations newest-first. Used by the approval UI and "
                "the cost dashboard."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["session_id"],
            },
        ),
        Tool(
            name="ui_context",
            description=(
                "What the user has on screen in okuro RIGHT NOW, for the chat "
                "session you are in: page title, route, the file/item in focus, "
                "selection, search and filters (ids + titles, no bodies). The "
                "same view block okuro prepends to a user turn when the view "
                "changed — call this mid-turn when the user may have navigated "
                "since their message. Only works inside an okuro chat session; "
                "fetch bodies with the domain tools (file_search, note_get, …)."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="ui_stream",
            description=(
                "Stream content INTO the okuro page the user is looking at, as you "
                "write it — they watch it appear. Display only: nothing is saved; "
                "persist with the normal tool afterwards (note_create/note_update, "
                "flow_designer_save). target: 'note:<id>' or 'flow:<id>' ('new' "
                "for a record not saved yet). op: 'begin' (opens the page on that "
                "target), 'append' (payload = the next chunk), 'end'. A note's "
                "payload is markdown text; a flow's payload is JSON lines, each "
                '{"type":"meta","name","description"} | {"type":"node",...} | '
                '{"type":"edge",...} in the flow designer\'s node/edge shape. '
                "At most 16,000 chars per call. Only inside an okuro chat session."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "note:<id> | flow:<id> (id 'new' before the first save)"},
                    "op": {"type": "string", "enum": ["begin", "append", "end"]},
                    "payload": {"type": "string", "description": "The chunk for 'append'."},
                },
                "required": ["target", "op"],
            },
        ),
        Tool(
            name="ui_manual",
            description=(
                "okuro's MANUAL OF ITS OWN APP. Call it FIRST whenever the user asks "
                "where something is in okuro or how to do something in okuro ('where "
                "do I …', 'how do I …', 'find me the page …', 'which page …') — "
                "before any code search, and before answering from memory: the "
                "source code is not the app. query: the user's words. Returns up to "
                "four pages, controls and how-tos with what each is for, the steps "
                "and `point` — pass that to ui_point and okuro opens the page and "
                "lands there, from any page. Read only; small answer."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What the user wants to find or do, in their words."},
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="ui_walk",
            description=(
                "WALK the user through the okuro page they are looking at: okuro's "
                "blob goes over the page's parts in order — its sections, rows and "
                "cards — opening the collapsed ones and highlighting each, while "
                "you answer. Use it ONLY when the user explicitly asks to be walked "
                "through the page, shown around or given a tour — not to explain "
                "the page or what happened on it (okuro already follows what your "
                "research reads). No arguments. Display only; changes nothing. "
                "Only inside an okuro chat session."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="ui_point",
            description=(
                "SHOW the user something in okuro: okuro's blob leaves the chat, "
                "flies to it, brings it into view and waits there until the user "
                "clicks. Use it when the user asks where something is or how to do "
                "something ('where do I make a new note?'). target: one of the 'can "
                "show (ui_point)' ids in the <okuro-view> block (ui:<page>.<control>), "
                "a `point` from ui_manual (a ui:<page>.<control> or a page:<id> on "
                "ANY page — okuro opens that page first), or an item on the page "
                "(note:<id>, flow:<id>, task:<id>, person:<id>, todo:<id>, "
                "file:<id>, corpus:<id>, node:<view>.<doc>.<node> — a node on a "
                "flow or workflow canvas, as the view block lists it — or "
                "section:<artifact id>.<heading slug> — a section of a report "
                "shown in a /flow reader). label: "
                "two to five words shown beside the blob. SEVERAL THINGS — 'which / "
                "show me … nodes, steps, items', 'the critical path', 'these three "
                "services': pass stops instead of target, [{target, label}, …] in "
                f"the order to show them, at most {_UI_POINT_MAX_STOPS}; okuro "
                "visits each in turn. To point at LINES "
                "inside a note ('which lines say X?'), target note:<id> and set "
                "quote to those lines copied exactly from the note's body "
                "(note_get), at most 300 characters: okuro opens the note and "
                "highlights them. Then answer in one sentence. Display only; "
                "changes nothing. Only inside an okuro chat session."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "ONE thing: ui:<page>.<control> | page:<id> | note:<id> | flow:<id> "
                                       "| task:<id> | person:<id> | todo:<id> | file:<id> | corpus:<id> "
                                       "| node:<view>.<doc>.<node> | section:<artifact id>.<slug>",
                    },
                    "label": {"type": "string", "description": "Two to five words, e.g. 'New note is here'."},
                    "stops": {
                        "type": "array",
                        "maxItems": _UI_POINT_MAX_STOPS,
                        "description": "SEVERAL things, in the order to show them (instead of target).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "string", "description": "Same forms as target."},
                                "label": {"type": "string", "description": "Two to five words for this stop."},
                            },
                            "required": ["target"],
                        },
                    },
                    "quote": {
                        "type": "string",
                        "description": "Only with target note:<id>: the exact text to point at inside that "
                                       "note, copied from its body (note_get); at most 300 characters.",
                    },
                },
            },
        ),
        Tool(
            name="ui_guide",
            description=(
                "GUIDE the user through doing something in okuro, on the page, step by step: "
                "okuro opens the page, shows its parts for ~3 s, then goes to each control in "
                "turn, waits for the user's OWN click or typing (it never clicks for them), says "
                "what it understood and moves on. Use it when the user asks HOW to do something "
                "('how do I add …', 'show me how to …'): call ui_manual first, then "
                "ui_guide(howto=<the hit's guide>). A how-to on an open item (its hit says "
                "guide_needs) takes open=<kind>:<id> when you already know the item; without it "
                "the guide lets the user open one. Without a how-to, plan the steps "
                f"yourself: steps [{{target, do, wait}}, ...], at most {_UI_GUIDE_MAX_STEPS}, targets "
                "as ui_point takes them. ONE call plans the whole guide; the page runs it and "
                "reports back when the user is done, so answer in one short sentence now and do "
                "not list the steps. 'Where is …' stays ui_point; 'walk me through this page' "
                "stays ui_walk. Display only; changes nothing. Only inside an okuro chat session."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "howto": {"type": "string", "description": "A how-to's guide id from ui_manual (e.g. 'notes.new')."},
                    "open": {
                        "type": "string",
                        "description": "An item to open first, for a how-to on an open item: flow:<id> | note:<id> "
                                       "| task:<id> | person:<id> | file:<id>.",
                    },
                    "title": {"type": "string", "description": "Your own steps only: what the guide does, a few words."},
                    "steps": {
                        "type": "array",
                        "maxItems": _UI_GUIDE_MAX_STEPS,
                        "description": "Your own steps, in order (instead of howto).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "string", "description": "Same forms as ui_point's target."},
                                "do": {"type": "string", "description": "What the user does there, in a few plain words."},
                                "wait": {"type": "string", "enum": list(_UI_GUIDE_WAITS),
                                         "description": "click | choose | input | submit | none (read, then Next)."},
                                "submit": {"type": "string", "description": "choose/input: the ui: control that confirms it (Next, Save)."},
                                "ack": {"type": "string", "description": "What okuro says once done; {value} = what the user picked or typed."},
                                "optional": {"type": "boolean", "description": "Skipped when the page does not show it."},
                            },
                            "required": ["target", "do"],
                        },
                    },
                },
            },
        ),
    ]


def _ui_stream(arguments: dict) -> dict:
    """Validate + publish one ui_stream call on the calling chat session."""
    from okuro.bridge.streaming.registry import SessionNotFound
    from okuro.sense.approval_gate import current_inline_session_id
    from okuro.web import ui_stream

    session_id = current_inline_session_id.get()
    if not session_id:
        return {
            "error": "no_chat_session",
            "detail": "ui_stream renders only inside an okuro chat session "
                      "(inline /mcp/v1 with a session bearer).",
        }
    try:
        body = ui_stream.validate(
            arguments.get("target"), arguments.get("op"), arguments.get("payload")
        )
    except ui_stream.UiStreamError as exc:
        return {"error": "invalid_ui_stream", "detail": str(exc)}
    try:
        return ui_stream.publish(session_id, body)
    except SessionNotFound:
        return {"error": "session_not_live", "detail": "this chat session has no live page stream"}


#: What ui_point may target besides a ``ui:`` control — the web's CO_KINDS
#: (shell/chat/copresence-tools.ts). tests/bridge/test_ui_point.py reads that
#: file and fails when the two lists differ.
_UI_POINT_KINDS = ("note", "flow", "task", "person", "todo", "file", "corpus", "node", "section")

#: A node on a graph canvas is ``node:<view>.<doc>.<node>`` — the web's
#: NODE_VIEWS: ``flow`` (a flow_designer flow: the /flow editor and the tasks
#: gantt) and ``workflow`` (an orchestrator workflow). Every flow, workflow and
#: node id in the store is [A-Za-z0-9_-], so the dots split it.
_UI_NODE_VIEWS = ("flow", "workflow")
_UI_ID_PART = r"[A-Za-z0-9][A-Za-z0-9_\-]{0,127}"
_UI_NODE_TARGET = rf"node:({'|'.join(_UI_NODE_VIEWS)})\.({_UI_ID_PART})\.({_UI_ID_PART})"

#: A ui_point TOUR (``stops``) shows at most this many things — the web's
#: MAX_STOPS (shell/chat/copresence-tools.ts).
_UI_POINT_MAX_STOPS = 6

#: The kinds whose editor can point at words (ui_point ``quote``) — the web's
#: QUOTE_KINDS (shell/chat/copresence-tools.ts).
_UI_QUOTE_KINDS = ("note",)
#: How long a quote may be once its whitespace is collapsed — a few lines.
_UI_QUOTE_MAX = 300


def _quote_words(text: str) -> str:
    """The words a rendered note shows, letters and digits only, case-folded —
    the page's LOOSE match (shell/chat/quote.ts looseNeedle): an image shows no
    text, a link its text, a list item's number is drawn, not text."""
    import re

    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(^|\n)[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+", r"\1", text)
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _ui_quote(target: str, raw: object) -> tuple[dict, dict | None]:
    """Validate ui_point's ``quote``: ({quote, title} for the event, or an error).

    The words must be IN the note: a quote the page cannot find lands okuro at
    the note's end with an apology, so a paraphrase is refused here, where the
    model can still copy the real lines. Compared on letters and digits only —
    the page finds the words in the rendered note, where the markdown is gone.
    Newlines are kept (the page drops list numbers at a line's start); every
    other whitespace run is one space.
    """
    import re

    quote = re.sub(r"[^\S\n]*\n\s*", "\n", str(raw or "").strip())
    quote = re.sub(r"[^\S\n]+", " ", quote)
    if not quote:
        return {}, None
    kind, _, note_id = target.partition(":")
    if kind not in _UI_QUOTE_KINDS:
        return {}, {
            "error": "quote_needs_note",
            "detail": "quote points at lines inside a note: use target note:<id>, or drop quote.",
        }
    if len(quote) > _UI_QUOTE_MAX:
        return {}, {
            "error": "quote_too_long",
            "detail": f"quote is {len(quote)} characters; keep it to {_UI_QUOTE_MAX} or fewer — "
                      "just the lines that answer the question.",
        }
    from okuro import notes

    try:
        note = notes.get_note(note_id)
    except Exception:  # the store is down: point anyway, the page checks too
        logger.exception("ui_point: note lookup failed (note=%s)", note_id)
        return {"quote": quote}, None
    if not note:
        return {}, {
            "error": "note_not_found",
            "detail": f"no note with id {note_id!r} — take the id from note_search or note_list.",
        }
    words = _quote_words(quote)
    if not words or words not in _quote_words(str(note.get("body") or "")):
        return {}, {
            "error": "quote_not_in_note",
            "detail": "those words are not in the note — copy the lines exactly from its body (note_get).",
        }
    title = " ".join(str(note.get("title") or "").split())[:120]
    return {"quote": quote, **({"title": title} if title else {})}, None


def _ui_walk(arguments: dict) -> dict:  # noqa: ARG001 — no arguments, by design
    """Publish one ui_walk on the calling chat session: the page okuro walks."""
    from okuro.bridge.streaming import get_registry
    from okuro.bridge.streaming.registry import SessionNotFound
    from okuro.sense.approval_gate import current_inline_session_id

    session_id = current_inline_session_id.get()
    if not session_id:
        return {"error": "no_chat_session", "detail": "ui_walk works only inside an okuro chat session."}
    try:
        event = get_registry().publish_session_event(session_id, {"type": "ui_walk"})
    except SessionNotFound:
        return {"error": "session_not_live", "detail": "this chat session has no live page stream"}
    return {"ok": True, "seq": event.get("seq"),
            "detail": "okuro is walking the user through the page, part by part. Answer now; "
                      "do not describe the walk."}


def _ui_section(target: str) -> tuple[str, dict | None]:
    """``section:<artifact id>.<heading slug>`` — a heading of a report a /flow
    reader shows. The artifact and the heading must exist (an invented slug
    would fly the blob nowhere), so a refusal names the real slugs."""
    import re

    m = re.fullmatch(r"section:([0-9a-f-]{36})\.([a-z0-9-]+)", target)
    if not m:
        return "", {"error": "bad_target",
                    "detail": "a section is section:<artifact id>.<heading slug> (slugs from flow_designer_sync "
                              "or the reader's headings)"}
    try:
        from okuro.flow_designer.links import parse_headings
        from okuro.sense.artifacts import artifact_get

        art = artifact_get(m.group(1))
    except Exception:  # the store is down: point anyway, the page checks too
        logger.exception("ui_point: section lookup failed (%s)", target)
        return target, None
    if not art:
        return "", {"error": "section_not_found", "detail": f"no artifact {m.group(1)!r}"}
    slugs = [h["slug"] for h in parse_headings(art.get("body"))]
    if m.group(2) not in slugs:
        return "", {"error": "section_not_found",
                    "detail": f"artifact {m.group(1)!r} has no heading {m.group(2)!r}. Its slugs: "
                              + ", ".join(slugs[:40])}
    return target, None


def _ui_target(raw: object) -> tuple[str, dict | None]:
    """A ui_point target, checked: (target, None) or ("", the refusal).

    A node's document and node must exist — a node id the model made up would
    fly the blob nowhere, so the refusal names the real ids to copy instead.
    """
    import re

    target = str(raw or "").strip()
    other = "|".join(("ui", "page", *(k for k in _UI_POINT_KINDS if k != "node")))
    if re.fullmatch(rf"({other}):[A-Za-z0-9][A-Za-z0-9_.\-]{{0,127}}", target):
        # A control or page is one okuro's manual knows (every registered ui:
        # target has an entry — shell/tests/ui-manual.test.ts): an invented id
        # is refused here, where the model can still look it up.
        from okuro.web import ui_manual

        if target.split(":", 1)[0] in ("ui", "page") and not ui_manual.known_target(target):
            return "", {
                "error": "unknown_target",
                "detail": f"okuro has no {target!r} — call ui_manual with the user's words and use a hit's point.",
            }
        if target.startswith("section:"):
            return _ui_section(target)
        return target, None
    node = re.fullmatch(_UI_NODE_TARGET, target)
    if not node:
        forms = [f"{k}:<id>" for k in _UI_POINT_KINDS if k != "node"] + ["node:<view>.<doc>.<node>"]
        return "", {
            "error": "bad_target",
            "detail": "target is ui:<page>.<control> (from the view block's 'can show' list), "
                      "a point from ui_manual (ui:… or page:…), or an item: "
                      + " | ".join(forms) + f" (view {' or '.join(_UI_NODE_VIEWS)})",
        }
    view, doc_id, node_id = node.groups()
    try:
        if view == "flow":
            from okuro.flow_designer import storage

            doc = storage.get_flow(doc_id)
        else:
            from okuro.orchestrator import workflow_store

            doc = workflow_store.get_workflow(doc_id)
    except Exception:  # the store is down: point anyway, the page checks too
        logger.exception("ui_point: %s lookup failed (%s)", view, doc_id)
        return target, None
    if doc is None:
        return "", {"error": "node_not_found", "detail": f"no {view} with id {doc_id!r} — copy the node "
                                                         "from the view block or the document's own tool."}
    ids = [str(n.get("id")) for n in (doc.graph or {}).get("nodes") or [] if isinstance(n, dict)]
    if node_id not in ids:
        shown = ", ".join(ids[:60]) + (" …" if len(ids) > 60 else "")
        return "", {"error": "node_not_found",
                    "detail": f"{view} {doc_id!r} has no node {node_id!r}. Its node ids: {shown}"}
    return target, None


def _ui_point(arguments: dict) -> dict:
    """Publish one ui_point on the calling chat session (co-presence spike):
    one ``target``, or a TOUR — ``stops``, several targets shown in order."""
    from okuro.bridge.streaming import get_registry
    from okuro.bridge.streaming.registry import SessionNotFound
    from okuro.sense.approval_gate import current_inline_session_id

    session_id = current_inline_session_id.get()
    if not session_id:
        return {"error": "no_chat_session", "detail": "ui_point works only inside an okuro chat session."}
    raw_stops = arguments.get("stops")
    if raw_stops:
        return _ui_tour(session_id, raw_stops, arguments.get("quote"))
    target, refused = _ui_target(arguments.get("target"))
    if refused:
        return refused
    label = " ".join(str(arguments.get("label") or "").split())[:60]
    quoted, refused = _ui_quote(target, arguments.get("quote"))
    if refused:
        return refused
    try:
        event = get_registry().publish_session_event(
            session_id, {"type": "ui_point", "target": target, **({"label": label} if label else {}), **quoted}
        )
    except SessionNotFound:
        return {"error": "session_not_live", "detail": "this chat session has no live page stream"}
    if quoted:
        # Said where the model reads it last: the lines are on screen, so the
        # answer points at them instead of repeating them.
        return {"ok": True, "target": target, "seq": event.get("seq"),
                "detail": "okuro is highlighting those lines in the note. Answer in one sentence "
                          "and do not repeat the lines — the user sees them."}
    return {"ok": True, "target": target, "seq": event.get("seq"),
            "detail": "okuro is showing it; the user clicks to send okuro back to the chat."}


def _ui_tour(session_id: str, raw_stops: object, quote: object) -> dict:
    """A ui_point TOUR: every stop checked like a target, in the model's order,
    a repeat dropped, at most ``_UI_POINT_MAX_STOPS``; one event for them all."""
    from okuro.bridge.streaming import get_registry
    from okuro.bridge.streaming.registry import SessionNotFound

    if str(quote or "").strip():
        return {"error": "quote_needs_one_target",
                "detail": "quote points at lines in ONE note: use target note:<id> with quote, not stops."}
    if not isinstance(raw_stops, list) or not all(isinstance(s, dict) for s in raw_stops):
        return {"error": "bad_stops", "detail": "stops is a list of {target, label} objects, in the order to show them."}
    if len(raw_stops) > _UI_POINT_MAX_STOPS:
        return {"error": "too_many_stops",
                "detail": f"{len(raw_stops)} stops; show at most {_UI_POINT_MAX_STOPS} — pick the ones that answer."}
    stops: list[dict] = []
    for i, raw in enumerate(raw_stops, 1):
        target, refused = _ui_target(raw.get("target"))
        if refused:
            return {**refused, "detail": f"stop {i}: {refused['detail']}"}
        if any(s["target"] == target for s in stops):
            continue
        label = " ".join(str(raw.get("label") or "").split())[:60]
        stops.append({"target": target, **({"label": label} if label else {})})
    try:
        event = get_registry().publish_session_event(session_id, {"type": "ui_point", "stops": stops})
    except SessionNotFound:
        return {"error": "session_not_live", "detail": "this chat session has no live page stream"}
    return {"ok": True, "stops": len(stops), "seq": event.get("seq"),
            "detail": "okuro is showing them one after another; a click moves on. Answer now, "
                      "naming them in the same order."}


#: A ui_guide plan has at most this many steps — the web's GUIDE_MAX_STEPS
#: (shell/chat/guide.ts).
_UI_GUIDE_MAX_STEPS = 8
#: What a guide step waits for — okuro/web/ui_manual.STEP_WAITS, the web's
#: GUIDE_WAITS (shell/chat/guide.ts).
_UI_GUIDE_WAITS = ("click", "choose", "input", "submit", "none")
#: An item a guide may open first (``open``): kinds whose page shows ONE item.
_UI_GUIDE_OPEN_KINDS = ("note", "flow", "task", "person", "file")
#: Where the USER picks one when the model does not know which (a how-to on
#: an open item without ``open``): the kind's list page. Measured 2026-11-08:
#: haiku asked to "add a node to my flow <name>" guessed the flow's id, got
#: refused and gave up — the user knows which flow; the guide lets them open it.
_UI_GUIDE_OPEN_PAGES = {
    "flow": "page:work.flow.flows", "note": "page:know.notes", "task": "page:work.tasks.runs",
    "person": "page:deliver.people.directory", "file": "page:know.corpora.files",
}


def _guide_words(raw: object, cap: int) -> str:
    return " ".join(str(raw or "").split())[:cap]


def _guide_steps(raw_steps: object) -> tuple[list[dict], dict | None]:
    """The model's own steps, checked like ui_point targets: (steps, None) or ([], the refusal)."""
    if not isinstance(raw_steps, list) or not raw_steps or not all(isinstance(x, dict) for x in raw_steps):
        return [], {"error": "bad_steps", "detail": "steps is a list of {target, do, wait} objects, in order."}
    if len(raw_steps) > _UI_GUIDE_MAX_STEPS:
        return [], {"error": "too_many_steps",
                    "detail": f"{len(raw_steps)} steps; a guide has at most {_UI_GUIDE_MAX_STEPS}."}
    steps: list[dict] = []
    for i, raw in enumerate(raw_steps, 1):
        target, refused = _ui_target(raw.get("target"))
        if refused:
            return [], {**refused, "detail": f"step {i}: {refused['detail']}"}
        do = _guide_words(raw.get("do"), 140)
        if len(do) < 3:
            return [], {"error": "bad_step", "detail": f"step {i}: do says what the user does there, in plain words."}
        wait = str(raw.get("wait") or ("click" if target.startswith("ui:") else "none")).strip().lower()
        if wait not in _UI_GUIDE_WAITS:
            return [], {"error": "bad_step", "detail": f"step {i}: wait is one of {', '.join(_UI_GUIDE_WAITS)}."}
        step: dict = {"do": do, "target": target, "wait": wait}
        if raw.get("submit"):
            submit, refused = _ui_target(raw.get("submit"))
            if refused or not submit.startswith("ui:"):
                return [], {"error": "bad_step",
                            "detail": f"step {i}: submit is the ui: control that confirms it (Next, Save)."}
            step["submit"] = submit
        for key, cap in (("ack", 80), ("why", 160)):
            words = _guide_words(raw.get(key), cap)
            if words:
                step[key] = words
        if raw.get("optional") is True:
            step["optional"] = True
        steps.append(step)
    return steps, None


def _ui_guide(arguments: dict) -> dict:
    """Publish one ui_guide on the calling chat session: the page runs the
    whole plan (shell/chat/guide.ts) and reports back when the user is done."""
    import re
    import secrets

    from okuro.bridge.streaming import get_registry
    from okuro.bridge.streaming.registry import SessionNotFound
    from okuro.sense.approval_gate import current_inline_session_id
    from okuro.web import ui_manual

    session_id = current_inline_session_id.get()
    if not session_id:
        return {"error": "no_chat_session", "detail": "ui_guide works only inside an okuro chat session."}
    howto_id = str(arguments.get("howto") or "").strip()
    if howto_id and arguments.get("steps"):
        return {"error": "howto_or_steps", "detail": "pass howto (a guide from ui_manual) OR your own steps, not both."}
    if howto_id:
        plan = ui_manual.guide_plan(howto_id)
        if plan is None:
            return {"error": "unknown_howto",
                    "detail": f"okuro has no how-to {howto_id!r} — call ui_manual with the user's words and "
                              "use a hit's guide."}
        h = ui_manual.howto(howto_id) or {}
        needs = ui_manual.howto_needs(h)
    else:
        steps, refused = _guide_steps(arguments.get("steps"))
        if refused:
            return refused
        first = next((st["target"] for st in steps if st["target"].split(":", 1)[0] in ("ui", "page")), None)
        plan = {"title": _guide_words(arguments.get("title"), 80) or steps[0]["do"],
                "overview": ui_manual.page_overview(first) if first else [], "steps": steps}
        needs = next((c["needs"] for c in (ui_manual.control(st["target"]) for st in steps) if c and c.get("needs")),
                     None)
    raw_open = str(arguments.get("open") or "").strip()
    if raw_open:
        target, refused = _ui_target(raw_open)
        if refused:
            return {**refused, "detail": f"open: {refused['detail']}"}
        if target.split(":", 1)[0] not in _UI_GUIDE_OPEN_KINDS:
            return {"error": "bad_open", "detail": "open is the item to open first: "
                                                   + " | ".join(f"{k}:<id>" for k in _UI_GUIDE_OPEN_KINDS)}
        if needs and not target.startswith(f"{needs}:"):
            return {"error": "bad_open", "detail": f"this guide works on an open {needs}: open={needs}:<id>."}
        plan["open"] = target
    elif needs:
        # The model does not know which one: the user opens it, the guide
        # goes on once one is open (shell/chat/guide.ts skips this step then).
        page = _UI_GUIDE_OPEN_PAGES.get(needs)
        if not page or not ui_manual.known_target(page):
            return {"error": "needs_item",
                    "detail": f"this guide works on an open {needs}: pass open={needs}:<id>."}
        first = {"do": f"Open the {needs} you want to use", "target": page, "wait": "none", "optional": True,
                 "why": f"okuro goes on as soon as a {needs} is open."}
        plan["steps"] = [first, *plan["steps"]][:_UI_GUIDE_MAX_STEPS]
        plan["overview"] = ui_manual.page_overview(page)
        if plan.get("done"):
            # the closing line names steps by number: they moved down one
            plan["done"] = re.sub(r"\{(\d)\}", lambda m: "{%d}" % (int(m.group(1)) + 1), plan["done"])
    plan["id"] = "g" + secrets.token_hex(4)
    try:
        event = get_registry().publish_session_event(session_id, {"type": "ui_guide", "guide": plan})
    except SessionNotFound:
        return {"error": "session_not_live", "detail": "this chat session has no live page stream"}
    return {"ok": True, "guide": plan["id"], "steps": len(plan["steps"]), "seq": event.get("seq"),
            "detail": "okuro is guiding the user on the page now; it waits for their own clicks and "
                      "reports back when they finish. Answer with ONE short sentence like \"I'll walk you "
                      "through it on the page.\" Do NOT list or describe the steps: the page shows each "
                      "one as the user gets there."}


def _ui_context() -> dict:
    """The calling session's last view packet (chat side panel, D5 pull)."""
    from okuro.sense.approval_gate import current_inline_session_id
    from okuro.web import view_context

    session_id = current_inline_session_id.get()
    if not session_id:
        return {
            "error": "no_chat_session",
            "detail": "ui_context answers only inside an okuro chat session "
                      "(inline /mcp/v1 with a session bearer).",
        }
    state = view_context.get(session_id)
    if state is None:
        return {"error": "session_not_found"}
    if not state["packet"]:
        return {"packet": None, "detail": "the page has not reported a view yet"}
    return {
        "packet": state["packet"],
        "seq": state["seq"],
        "already_in_conversation": state["seq"] <= state["injected_seq"],
        "block": view_context.render_block(state["packet"], state["seq"]),
    }


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    if name == "bridge_invoke":
        from okuro.bridge import invoke
        async with _BRIDGE_INVOKE_LOCK:
            # invoke is sync (spawns nested CLI subprocess). Run it in a
            # threadpool so the MCP event loop stays responsive to other
            # tool calls while the LLM works.
            # Route parameters only when asked: the result's `params` then
            # says whether the route honoured them (okuro.bridge.params).
            extra = {k: arguments[k] for k in ("system_prompt", "temperature", "require")
                     if arguments.get(k) is not None}
            if arguments.get("read_only"):
                # The call declares its reach; read-only is never a best effort.
                extra["read_only_tools"] = list(READ_ONLY_TOOLS)
                extra["require"] = sorted({*(extra.get("require") or []), "read_only_tools"})
            result = await asyncio.to_thread(
                invoke,
                prompt=arguments.get("prompt"),
                prompt_file=arguments.get("prompt_file"),
                capability=arguments.get("capability", "quality"),
                provider=arguments.get("provider"),
                images=arguments.get("images"),
                **extra,
            )
        return _text(result)

    if name == "local_agent_run":
        return _text(await _local_agent_run(arguments))

    if name == "coding_agent_run":
        return _text(await _coding_agent_run(arguments))

    if name == "bridge_decide":
        from okuro.bridge.decide import decide
        result = await asyncio.to_thread(
            decide,
            arguments.get("state"),
            arguments.get("questions") or {},
            model=arguments.get("model"),
            provider=arguments.get("provider") or "auto",
        )
        return _text(result)

    if name == "bridge_providers":
        from okuro.bridge import list_providers, get_routing_table
        return _text({"providers": list_providers(), "routing": get_routing_table()})

    if name == "bridge_quota":
        from okuro.bridge import quota
        out = quota.snapshot(refresh=bool(arguments.get("refresh")))
        if arguments.get("history_hours"):
            out["history"] = quota.history(hours=float(arguments["history_hours"]))
        return _text(out)

    if name == "ui_context":
        return _text(_ui_context())

    if name == "ui_stream":
        return _text(_ui_stream(arguments))

    if name == "ui_point":
        return _text(_ui_point(arguments))
    if name == "ui_manual":
        from okuro.web import ui_manual

        return _text(ui_manual.answer(arguments.get("query") or ""))
    if name == "ui_walk":
        return _text(_ui_walk(arguments))
    if name == "ui_guide":
        return _text(_ui_guide(arguments))

    if name == "bridge_status":
        from okuro.bridge import list_providers
        providers = list_providers()
        return _text({"status": "ok", "providers": len(providers)})

    # ----------------------------------------------------------------------
    # Streaming surface — wave 2 + wave 3a
    # ----------------------------------------------------------------------
    if name in (
        "bridge_stream_start",
        "bridge_stream_event",
        "bridge_stream_input",
        "bridge_stream_cancel",
        "bridge_stream_approve",
        "list_tool_invocations",
    ):
        return await _handle_stream_tool(name, arguments)

    return _text(f"Unknown tool: {name}")


async def _local_agent_run(arguments: dict) -> dict:
    """``local_agent_run`` — an unattended agent run on a local model.

    A DEDICATED tool rather than a flag on ``bridge_invoke``: bridge_invoke
    routes one prompt to one provider and returns its text, serialised under
    ``_BRIDGE_INVOKE_LOCK`` because it spawns nested CLI process groups. An
    agent run is a different contract — a tool allowlist, a step budget, a
    trace in the answer — and it spawns nothing (HTTP to the gateway, HTTP to
    /mcp/v1), so it needs neither the lock nor the overloaded schema. It is
    still classified like bridge_invoke (write tier).

    Runs in a worker thread: ``run_local_agent`` blocks on the registry's own
    loop and must not stall this server's.
    """
    task = arguments.get("task")
    if not isinstance(task, str) or not task.strip():
        return {"error": "missing_task"}
    allow = arguments.get("allow_tools") or []
    if not isinstance(allow, list):
        return {"error": "bad_allow_tools", "detail": "allow_tools must be a list of names"}
    try:
        max_steps = int(arguments.get("max_steps") or 8)
        timeout_s = float(arguments.get("timeout_s") or 600)
    except (TypeError, ValueError):
        return {"error": "bad_arguments", "detail": "max_steps / timeout_s must be numbers"}
    # The subagent contract at the MCP boundary only: run_local_agent's own Python callers are not checked.
    from okuro.sense.contract_seams import tool_brief_refusal

    refused = tool_brief_refusal("local_agent_run", task)
    if refused:
        return refused
    from okuro.bridge.local_agent import run_local_agent

    return await asyncio.to_thread(
        run_local_agent,
        task,
        model=str(arguments.get("model") or "standard"),
        system=arguments.get("system"),
        allow_tools=allow,
        max_steps=max_steps,
        timeout_s=max(10.0, min(timeout_s, 3600.0)),
    )


async def _coding_agent_run(arguments: dict) -> dict:
    """``coding_agent_run`` — okuro's native CODING agent on a local model.

    Sibling of ``local_agent_run``: that loop calls okuro's OWN tools; this one
    calls file + shell tools confined to a workdir, for actually editing code.
    It spawns no nested CLI (HTTP to the gateway + subprocess inside the worker
    thread), so it needs neither ``_BRIDGE_INVOKE_LOCK`` nor the serving loop —
    it runs in a worker thread because ``run_coding_agent`` blocks on its own
    asyncio loop and must not stall this server's. Classified write tier.

    GROUNDWORK for the `local-agentic` bridge provider. Remaining increments:
    interactive mode, the okuro web "Code" surface + ``okuro code`` CLI, and a
    hardened container sandbox for untrusted models.
    """
    model = arguments.get("model")
    workdir = arguments.get("workdir")
    task = arguments.get("task")
    if not isinstance(model, str) or not model.strip():
        return {"error": "missing_model", "detail": "model is an activated bundle id or tier"}
    if not isinstance(workdir, str) or not workdir.strip():
        return {"error": "missing_workdir", "detail": "workdir is the absolute throwaway sandbox path"}
    if not isinstance(task, str) or not task.strip():
        return {"error": "missing_task"}
    seed = arguments.get("seed") or []
    if not isinstance(seed, list) or not all(isinstance(s, str) for s in seed):
        return {"error": "bad_seed", "detail": "seed must be a list of file paths"}
    try:
        max_turns = int(arguments.get("max_turns") or 24)
    except (TypeError, ValueError):
        return {"error": "bad_arguments", "detail": "max_turns must be a number"}
    check_cmd = arguments.get("check_cmd")
    if check_cmd is not None and not isinstance(check_cmd, str):
        return {"error": "bad_check_cmd", "detail": "check_cmd must be a shell command string"}
    # The subagent contract at the MCP boundary only; the workdir is created by the run, so a brief naming it
    # as REPO is not told it does not exist yet.
    from okuro.sense.contract_seams import tool_brief_refusal

    refused = tool_brief_refusal("coding_agent_run", task, created_paths=(workdir,))
    if refused:
        return refused

    from okuro.bridge.coding_agent import run_coding_agent

    try:
        return await asyncio.to_thread(
            run_coding_agent,
            model=model,
            workdir=workdir,
            task=task,
            max_turns=max_turns,
            check_cmd=check_cmd,
            seed=seed,
            fresh=bool(arguments.get("fresh")),
        )
    except Exception as exc:  # noqa: BLE001 — surface as structured error, never a 500
        logger.exception("coding_agent_run failed")
        return {"error": "coding_agent_failed", "detail": str(exc)}


async def _handle_stream_tool(name: str, arguments: dict) -> list[TextContent]:
    """Dispatch the four bridge_stream_* tools.

    All errors are caught and surfaced as structured JSON payloads so
    the web layer (and downstream agents) can branch on the ``error``
    discriminator rather than parsing free-text.
    """
    from okuro.bridge.streaming import (
        AdapterNotImplemented,
        SessionAlreadyTerminal,
        SessionNotFound,
        get_registry,
    )

    registry = get_registry()

    try:
        if name == "bridge_stream_start":
            provider = arguments.get("provider")
            if not provider:
                return _text({"error": "missing_provider"})
            session_id = registry.create(
                provider=provider,
                model=arguments.get("model"),
                system=arguments.get("system"),
                messages=arguments.get("messages"),
                tools=arguments.get("tools"),
                todo_id=arguments.get("todo_id"),
            )
            return _text({"session_id": session_id})

        if name == "bridge_stream_event":
            session_id = arguments.get("session_id")
            if not session_id:
                return _text({"error": "missing_session_id"})
            since_seq = int(arguments.get("since_seq", 0) or 0)
            return _text(registry.events(session_id, since_seq=since_seq))

        if name == "bridge_stream_input":
            session_id = arguments.get("session_id")
            message = arguments.get("message")
            if not session_id or message is None:
                return _text({"error": "missing_args"})
            return _text(registry.send_input(session_id, message))

        if name == "bridge_stream_cancel":
            session_id = arguments.get("session_id")
            if not session_id:
                return _text({"error": "missing_session_id"})
            return _text(registry.cancel(session_id))

        if name == "bridge_stream_approve":
            session_id = arguments.get("session_id")
            invocation_id = arguments.get("invocation_id")
            decision = arguments.get("decision")
            edited_args = arguments.get("edited_args")
            if not session_id or not invocation_id or not decision:
                return _text({"error": "missing_args"})
            from okuro.sense.approval_gate import get_gate

            return _text(
                get_gate().resolve(
                    invocation_id=invocation_id,
                    decision=decision,
                    edited_args=edited_args,
                )
            )

        if name == "list_tool_invocations":
            session_id = arguments.get("session_id")
            if not session_id:
                return _text({"error": "missing_session_id"})
            limit = int(arguments.get("limit", 50) or 50)
            from okuro.sense.approval_gate import list_invocations

            return _text(
                {
                    "session_id": session_id,
                    "invocations": list_invocations(session_id, limit=limit),
                }
            )

    except AdapterNotImplemented as exc:
        from okuro.bridge.streaming.registry import ProviderSwitchedOff

        if isinstance(exc, ProviderSwitchedOff):
            # Has an adapter; this install switched it off (agy — Google's terms).
            return _text({"error": "provider_switched_off", "provider": exc.provider,
                          "detail": str(exc)})
        return _text(
            {
                "error": "adapter_not_implemented",
                "provider": exc.provider,
                "wave": exc.wave,
            }
        )
    except SessionNotFound:
        return _text({"error": "session_not_found"})
    except SessionAlreadyTerminal as exc:
        return _text({"error": "session_already_terminal", "detail": str(exc)})
    except Exception as exc:  # noqa: BLE001
        logger.exception("bridge_stream tool %s failed", name)
        return _text({"error": "internal", "detail": str(exc)})

    return _text({"error": "unknown_tool", "tool": name})
