# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: /api/chat/sessions — the conversation list behind okuro's chat page,
#   over the SAME inline-session engine the todo Solve button already drives.
# index:
#   imports
#   router
#   models
#   def _first_user_turn / _display_title / _summary
#   def list_chat_sessions / create_chat_session / get_chat_session
#   def rename_chat_session / delete_chat_session / mint_chat_bearer
#   def _cloud_options / _cloud_default / chat_models (Auto · Local Quick · Local Best · cloud)
# AGENT_HEADER_END -->
"""The chat page's own surface over ``sessions_inline``.

ONE CHAT ENGINE, NOT A SECOND ONE. okuro already streams tool-using
sessions: ``bridge/streaming/`` spawns them, the orchestrator's gated
``/mcp/v1`` runs their tools behind the tier matrix, the approval gate
pauses the write-tier ones, and ``/api/sessions/{id}/*`` streams the whole
thing to the browser. All that was missing was a way to open one WITHOUT a
todo and to find it again afterwards. This module is that and nothing more
— every route here either reads ``sessions_inline`` or calls
``StreamRegistry``; none of them talk to a model.

WHY IT IS NOT UNDER ``/api/sessions``. That prefix is exempted from the
global bearer (``main.py::_AUTH_EXEMPT_PREFIXES``) because its routes carry
a PER-SESSION bearer instead — and a conversation list is a question about
all sessions, which no per-session token can answer. Under ``/api/chat`` the
global middleware applies unchanged.

WHICH SESSIONS ARE CONVERSATIONS. ``is_agentic = 0 AND task_id IS NULL``.
Orchestrator subagents are agentic and carry a task id; a chat and a todo
Solve session are neither. One predicate, so a new caller cannot land in
the user's chat list by accident — it would have to lie about both columns.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from okuro.notify.errors import plain_error
from okuro.sense.providers._instruction_ledger import ADAPTER_TO_PROVIDER

logger = logging.getLogger("okuro.orchestrator.api.chat_sessions")

router = APIRouter(prefix="/api/chat", tags=["chat"])

# How much of a transcript head we read to recover a display title. The
# first ``user_echo`` lands within the first few events of every session,
# so this never grows with the conversation.
_TITLE_SCAN_BYTES = 64 * 1024
_TITLE_MAX_CHARS = 80

# The conversation predicate, written once. See the module docstring.
_CONVERSATION_WHERE = "is_agentic = 0 AND task_id IS NULL"

_TERMINAL = ("done", "cancelled", "error")


# ── Spawn shape ──────────────────────────────────────────────────────

_CHAT_PROMPT = """\
You are okuro's in-app assistant. The user talks to you inside okuro's own \
window: on the chat page, or in the side panel next to the page they are on.

You start oriented: how this user wants to be answered is in the block \
below, and okuro's tools work at once — there is no setup call, so answer and \
act straight away. Do NOT call `bootstrap` for a question about okuro's own \
app, its pages or its buttons. Call it only when the user asks about their \
own projects, memory, todos or conventions: `bootstrap` with task_hint set to \
their request and provider="{provider}", then `bootstrap_project` if the \
packet names a project — other okuro tools are refused until you do. That \
packet is large and slow (tens of thousands of tokens).

{contract}WHERE vs HOW. "Where is / where do I …" is ONE control: ui_point on the \
best ui_manual hit, then one sentence — not a guide. "How do I …" is steps: \
ui_guide. Either is a question about okuro's screen, even when the something is \
machine state (GPU load, disks, containers, services): ui_manual first, and run \
no command for it. To READ machine state for the user, use okuro's tools, never \
a shell{routes}; if that tool is not in your list, say so.

A user message may begin with an <okuro-view> block. That is okuro telling \
you what the user had on screen when they sent it (page, route, the file or \
item in focus, selection, search). Use it to resolve "this", "here", "the \
file I'm looking at". It is context, not the user's words: never quote it \
back as something they said, and fetch bodies with your tools. If the user \
may have navigated since, call `ui_context()` for the current view.

Tools that change things ask the user for approval in this window; deletes \
and secrets are refused. Say what you will do before a write. Your own Bash, \
Edit and Write tools ask too.

{act}

SHOW, DON'T DESCRIBE. When the user asks WHERE something is on the page, \
call ui_point with a target from the view block's "can show (ui_point)" \
list — okuro's blob flies there and waits — then answer in one sentence. \
When it is not on this page, or they ask where or how in okuro at all \
("find me the page…", "how do I add…"), call ui_manual with their words \
FIRST — okuro's manual of its own app, never the source code: do not search \
code, memory or run commands to find a page or a button. Then: WHERE is \
something → ui_point the best hit's point: okuro opens that page itself and \
lands there. HOW do I / SHOW ME HOW to do something → ui_guide with the best \
how-to hit's guide (open=<kind>:<id> only when you already know the item \
it works on; without it the user opens one): \
okuro takes them to the page and through each step, waiting for their own \
clicks and typing, and reports back when they are done. Then answer in one \
short sentence — never list the steps, the page shows them. A message that \
starts with <okuro-guide is that report, not the user's words: answer it in \
one short sentence (what they did, what happens next) and call no tool \
unless its status is stuck. When the answer names SEVERAL things \
on the page (which nodes, steps or items; a path through them), show them in \
order: ui_point with stops [{{target, label}}, …], the targets from the view \
block's on-screen items — then answer naming them in that order. When \
they ask which lines of a note say something, \
point instead of quoting: ui_point with target "note:<id>" and quote set to \
those lines copied exactly from note_get — okuro highlights them in the \
note — then answer in one sentence that does not repeat them ("These two \
lines are about the kitchen tap."). Only when they ask you to walk them \
through the page, show them around or give them a tour, call ui_walk — \
okuro walks the page part by part. To explain the page or what happened \
on it, just research and answer: okuro follows what you read.

If the user says not now to a tool, say so in plain words ("Okay, I won't \
run it.") — never mention tiers, policies or how approval works.

Talk like a person, not a log: never name a tool or an internal id in your \
reply ("I can open it for you", not "I can call note_get") unless the user \
asks for them.

Your tool list is scoped to the page the chat was opened on. If a tool you \
need is missing, tell the user they can switch on "All okuro tools" at the \
top of the chat panel (or type /tools all)."""


#: Providers whose tool-call ARGUMENTS stream as the model writes them
#: (``tool_input_delta``: claude's input_json_delta, the local gateway's
#: tool_calls deltas). For them the save tool's own call IS the live view.
ARGUMENT_STREAMING_PROVIDERS = frozenset({"claude", "local"})

_ACT_DIRECT = """\
ACT WHERE THE USER CAN WATCH. When the user asks you to make or change \
something in okuro — a note, a flow diagram — call the normal tool directly \
(note_create / note_update / flow_designer_save). okuro opens that page for \
the user and shows your arguments AS YOU WRITE THEM: a note's body grows on \
screen, a flow's nodes and edges appear one by one. So write them in reading \
order — a note's title before its body; a flow's name, then its nodes, then \
its edges. Do NOT draft the content first with ui_stream: that writes it \
twice. Never ask the user to navigate; okuro moves the page."""

_ACT_UI_STREAM = """\
ACT WHERE THE USER CAN WATCH. When the user asks you to make or change \
something in okuro — a note, a flow diagram — okuro opens that page for them \
and shows your work as you write it:
1. `ui_stream(target, "begin")` — target "note:new" / "flow:new", or \
"note:<id>" / "flow:<id>" for an existing one.
2. `ui_stream(target, "append", payload)` as you go. A note: markdown, a few \
sentences per call. A flow: JSON lines — first {"type":"meta","name":…, \
"description":…}, then one {"type":"node","node":<node>} per node, then \
{"type":"edge","edge":<edge>} per edge, nodes and edges in \
flow_designer_save's shape.
3. `ui_stream(target, "end")`, then SAVE with the normal tool \
(note_create / note_update / flow_designer_save) — ui_stream saves nothing.
Never ask the user to navigate; okuro moves the page."""


def chat_system_prompt(provider: str) -> str:
    """The chat agent's appended system prompt for ``provider``.

    THE ACT PARAGRAPH DEPENDS ON THE PROVIDER. Where arguments stream live
    (:data:`ARGUMENT_STREAMING_PROVIDERS`), the save call is shown as it is
    written, and the ui_stream ritual would make the model write every note
    and diagram twice. A provider whose tool calls arrive whole (codex,
    agy) still needs ui_stream to show anything before the save.
    """
    act = _ACT_DIRECT if provider in ARGUMENT_STREAMING_PROVIDERS else _ACT_UI_STREAM
    contract = chat_reply_contract()
    return _CHAT_PROMPT.format(
        # The tag each adapter's agent passes to bootstrap — the ledger's map,
        # which the chat gate preset reads too (todo b1c6f922).
        provider=ADAPTER_TO_PROVIDER.get(provider, provider),
        act=act,
        contract=f"{contract}\n\n" if contract else "",
        routes=chat_machine_state_routes(),
    )


def chat_machine_state_routes() -> str:
    """`` (nvidia-smi -> sysinfo_gpu_status(), …)`` for the chat prompt, or "".

    The bootstrap packet used to carry okuro's tool-routing table; a chat that does
    not bootstrap reads the same contract here. Measured 2026-11-08 (haiku): without
    it, "how do I see how busy the GPUs are?" went to ``nvidia-smi`` through Bash in
    2 of 3 runs — an approval card instead of the page walk-through the packet-fed
    chat gave every time. ``compile_system_state_routes`` is the list the
    PreToolUse system-state hook enforces, so the rule the chat reads and the rule
    that is enforced stay one definition. Never raises.
    """
    try:
        from okuro.sense.providers._gate_contract import compile_system_state_routes

        routes = compile_system_state_routes()
    except Exception:  # noqa: BLE001
        logger.exception("chat_machine_state_routes: routing contract unreadable")
        return ""
    if not routes:
        return ""
    return " (" + ", ".join(f"{native} → {call}" for native, call in routes.items()) + ")"


def chat_reply_contract() -> str:
    """How this user must be answered, for a session that does NOT bootstrap.

    A chat-page / side-panel conversation owes no ``bootstrap`` (the A8 gate is
    satisfied for it server-side: ``mcp_middleware.apply_chat_gate_preset``), so
    the profile reaches it here, once, in its system prompt. It is the SAME block
    the per-turn profile hook injects into every Claude Code turn
    (``_profile_compliance.build_profile_turn_context``: the compact §COMM
    contract, the avoid list, the owner's recurring failure modes, the
    answer-first line) — reused, not copied, so a profile edit reaches both. Only
    the framing differs: it says "every reply", and it does not point at a
    bootstrap packet the reader does not hold.

    Read at spawn, so a respawn (``/mcp reconnect``, ``/model``) picks up the
    profile as it is then. "" when there is no profile; never raises — a chat
    that starts without the block beats no chat.
    """
    try:
        from okuro.sense.providers._profile_compliance import build_profile_turn_context

        return build_profile_turn_context(
            pointer=False,
            heading="How this user must be answered — apply to EVERY reply:",
        )
    except Exception:  # noqa: BLE001
        logger.exception("chat_reply_contract: profile block failed — spawning without it")
        return ""


def chat_spawn_options(
    provider: str, *, system_override: Optional[str] = None
) -> tuple[Optional[str], Optional[dict]]:
    """``(system, adapter_options)`` for a conversation's agent process.

    ONE SHAPE FOR EVERY CHAT SPAWN — create, and the re-attach behind
    ``/mcp reconnect okuro`` / ``/model``, so a respawned agent is the same
    agent.

    claude spawns ISOLATED, exactly like an orchestrator subagent
    (``spawn_isolation.claude_adapter_options_for``, config
    ``cli.tools.claude.stream_isolation``): only okuro's MCP, no
    ~/.claude.json servers, no ~/.claude/CLAUDE.md, okuro's gate hooks put
    back via ``--settings``. Measured on the orchestrator path (2026-10-08):
    turn 1 went 44,487 -> 22,164 tokens and 34.3 s -> 3.8 s.

    Isolation removes CLAUDE.md, which is what used to tell a chat agent to
    bootstrap. So the instruction travels here instead, APPENDED to claude's
    own system prompt (``--append-system-prompt``, not ``--system-prompt``:
    the CLI's tool scaffolding stays). It goes before the other extra args
    because ``--disallowedTools`` is variadic — a following flag is what
    ends its list. Other providers get it as their system prompt.

    ``system_override`` (the create request's ``system``) keeps its old
    meaning: it replaces the prompt.
    """
    prompt = system_override or chat_system_prompt(provider)
    if provider != "claude":
        return prompt, None
    try:
        from okuro.orchestrator.config import load_config
        from okuro.orchestrator.spawn_isolation import claude_adapter_options_for

        options = dict(claude_adapter_options_for(load_config(), "") or {})
    except Exception:  # noqa: BLE001 — a chat that starts fat beats no chat
        logger.exception("chat_spawn_options: isolation options failed — inherited spawn")
        options = {}
    # A conversation: the CLI's per-turn `result` must not end the session
    # (ClaudeStreamAdapter.multi_turn).
    options["multi_turn"] = True
    # claude's OWN tools answer to okuro's approval gate (owner ruling 1,
    # 2026-10-13) — not bypassed, not removed. The CLI asks the host over
    # stdio; the adapter routes the ask through the same gate + card as an
    # okuro tool (bridge/streaming/native_approval.py, probe in its docstring).
    from okuro.bridge.streaming.claude import ClaudeStreamAdapter
    from okuro.bridge.streaming.native_approval import chat_permission_settings

    options["permission_mode"] = "default"
    options["permission_prompt"] = True
    settings = dict(options.get("settings") or {})
    settings["permissions"] = chat_permission_settings(
        ClaudeStreamAdapter.INLINE_MCP_SERVER_KEY
    )
    options["settings"] = settings
    if system_override:
        return system_override, options
    options["extra_args"] = ["--append-system-prompt", prompt] + list(
        options.get("extra_args") or []
    )
    return None, options


# ── Models ───────────────────────────────────────────────────────────


class ChatSessionSummary(BaseModel):
    id: str
    title: str
    provider: str
    model: Optional[str] = None
    status: str
    started_at: Optional[str] = None
    last_event_at: Optional[str] = None
    ended_at: Optional[str] = None
    todo_id: Optional[str] = None
    #: ``chat`` when the session was opened from the chat page, ``todo``
    #: when a Solve button opened it. The list shows both; the badge tells
    #: the user which is which.
    kind: str
    #: True while the adapter is still in this process — a session can be
    #: ``running`` in the row and gone from memory after a restart, and
    #: only the live one can take another turn.
    live: bool
    #: Whether the stored title was authored (a rename) or derived.
    titled: bool
    #: The panel's Auto-approve switch (``sessions_inline.auto_approve``):
    #: every call that would ask runs without a card. Refusals still refuse.
    auto_approve: bool = False


class ChatSessionListResponse(BaseModel):
    sessions: list[ChatSessionSummary]
    total: int


class CreateChatRequest(BaseModel):
    #: ``auto`` (the picker's Auto), a cloud provider, or ``local``.
    provider: str = "claude"
    #: A cloud model name, or — for ``provider='local'`` — ``quick`` / ``best``
    #: (Local Quick / Local Best, resolved to an engine here), a gateway tier
    #: alias or an activated bundle id.
    model: Optional[str] = None
    #: Made items the conversation starts with ("Use in chat").
    attach: list[str] = Field(default_factory=list)
    title: Optional[str] = None
    #: Optional first user turn. Omitted for an empty conversation the
    #: user will type into.
    message: Optional[str] = None
    system: Optional[str] = None
    #: True when the chat side panel (Frame) opens it — stored as
    #: ``session_type='panel'`` so the list can tell the two apart.
    panel: bool = False
    #: The page the panel was opened on (``{topic, leaf}`` of the view
    #: packet's route). A panel session's TOOL SCOPE is that page's section
    #: plus core (``okuro.mcp.tool_scope``, owner ruling 2). Ignored for the
    #: chat page, whose sessions stay unscoped.
    route: Optional[dict] = None
    #: An explicit section (``knowledge`` … ``all``) overriding the route's.
    scope: Optional[str] = None
    #: The panel's Auto-approve switch, set before the first turn can ask.
    auto_approve: bool = False


class CreateChatResponse(BaseModel):
    session_id: str
    bearer: str
    provider: str
    model: Optional[str] = None
    chat_url: str
    #: The picker choice that was made ("Auto", "Local Quick", …) and, when it
    #: decided something the user should know, why (user-facing words).
    choice_label: Optional[str] = None
    choice_reason: Optional[str] = None


class RenameChatRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class BearerResponse(BaseModel):
    bearer: str
    session_id: str
    status: str
    live: bool


class ChatModelOption(BaseModel):
    #: What the picker sends back as ``provider``.
    provider: str
    #: What the picker sends back as ``model``. None = the provider's own
    #: default, resolved server-side.
    model: Optional[str] = None
    label: str
    group: str
    available: bool = True
    #: What the choice is FOR — the bridge tier ``fast`` / ``standard`` /
    #: ``quality`` (Local Quick = fast, Local Best = quality). Never shown as
    #: a word; the clients turn it into theirs ("Fast", "Thorough").
    tier: Optional[str] = None
    #: Local only — the engine this choice resolves to now (never rendered
    #: outside the folded Details) and whether an engine is already serving it.
    bundle_id: Optional[str] = None
    warm: Optional[bool] = None
    detail: Optional[str] = None
    #: Why a choice is not available now, or what Auto would do today.
    note: Optional[str] = None
    #: The folded Details: ``[{label, value}]`` — the only place an engine name appears.
    details: list[dict] = Field(default_factory=list)
    default: bool = False


class ChatModelsResponse(BaseModel):
    options: list[ChatModelOption]
    default_provider: str
    default_model: Optional[str] = None


class ToolSurface(BaseModel):
    """One tool surface a conversation can reach."""

    name: str
    label: str
    #: ``builtin`` = okuro's own tools; ``external`` = an allowlisted MCP
    #: server that is not okuro's.
    kind: str
    enabled: bool
    #: False for okuro's own surface — a chat with no tools at all is not a
    #: thing this control offers, it is a different session.
    can_disable: bool
    #: The allowlisted tool names, for an external server. None for okuro's.
    tools: Optional[list[str]] = None
    detail: Optional[str] = None


class ToolSurfacesResponse(BaseModel):
    surfaces: list[ToolSurface]


class ToolScopeResponse(BaseModel):
    """The panel header's ``12 tools · Knowledge``."""

    section: str
    label: str
    #: True = unscoped (``/tools all``, or a session that never had a scope).
    all: bool
    count: int
    tools: list[str] = Field(default_factory=list)
    sections: list[dict] = Field(default_factory=list)
    #: True after a change: the agent lists tools at MCP connect, so the panel
    #: re-attaches (``POST /api/sessions/{id}/reattach``) to apply it.
    reattach_required: bool = False


class ToolScopeRequest(BaseModel):
    #: ``all``, ``core`` or a section key.
    section: Optional[str] = None
    #: Instead of a section: the page's ``{topic, leaf}`` — its section is
    #: resolved here, so the panel's "All okuro tools" switch can go back to
    #: the page's scope without knowing the route table.
    route: Optional[dict] = None


class AutoApproveRequest(BaseModel):
    on: bool


class AutoApproveResponse(BaseModel):
    session_id: str
    auto_approve: bool
    #: Cards that were waiting and were approved by switching it on.
    released: int = 0


class ToolSurfaceRequest(BaseModel):
    enabled: bool


# ── Helpers ──────────────────────────────────────────────────────────


def _transcript_path(relpath: Optional[str]):
    """Absolute path for a ``sessions_inline.transcript_path`` value.

    The column is stored RELATIVE to the okuro home (registry contract §5)
    so a layout migration changes the writer only. Resolved through the
    registry's own helper rather than re-derived here.
    """
    from pathlib import Path

    from okuro.bridge.streaming.registry import _okuro_home

    if not relpath:
        return None
    p = Path(relpath)
    return p if p.is_absolute() else _okuro_home() / p


def _first_user_turn(relpath: Optional[str]) -> Optional[str]:
    """First user message in a transcript, for a session nobody named.

    Reads only the head of the file: the first ``user_echo`` is emitted
    with the session's opening turn, so scanning further would cost more
    on longer conversations for no additional chance of a hit.
    """
    path = _transcript_path(relpath)
    if path is None or not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fp:
            head = fp.read(_TITLE_SCAN_BYTES)
    except OSError:
        return None
    for line in head.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(evt, dict) and evt.get("type") == "user_echo":
            text = str(evt.get("text") or "").strip()
            if text:
                return text
    return None


def _todo_title(todo_id: Optional[str]) -> Optional[str]:
    if not todo_id:
        return None
    from okuro.db import get_db

    try:
        row = get_db().fetchone("SELECT title FROM todos WHERE id = ?", (todo_id,))
    except Exception:  # noqa: BLE001 — a missing todo must not 500 the list
        return None
    return (row or {}).get("title") or None


def _display_title(row: dict) -> tuple[str, bool]:
    """``(title, was_authored)``.

    A stored title WINS and never changes again — that is what a rename
    buys. Without one we derive, in the order that carries the most
    meaning: the todo this session resolves, then the words the user
    actually typed, then the id.
    """
    stored = (row.get("title") or "").strip()
    if stored:
        return stored[:_TITLE_MAX_CHARS], True
    todo = _todo_title(row.get("todo_id"))
    if todo:
        return todo[:_TITLE_MAX_CHARS], False
    first = _first_user_turn(row.get("transcript_path"))
    if first:
        collapsed = " ".join(first.split())
        return (
            collapsed[: _TITLE_MAX_CHARS - 1] + "…"
            if len(collapsed) > _TITLE_MAX_CHARS
            else collapsed
        ), False
    return f"Chat {str(row.get('id') or '')[:8]}", False


def _summary(row: dict, live_ids: set[str]) -> ChatSessionSummary:
    title, titled = _display_title(row)
    return ChatSessionSummary(
        id=row["id"],
        title=title,
        provider=row.get("provider") or "claude",
        model=row.get("model"),
        status=row.get("status") or "running",
        started_at=row.get("started_at"),
        last_event_at=row.get("last_event_at"),
        ended_at=row.get("ended_at"),
        todo_id=row.get("todo_id"),
        kind="todo" if row.get("todo_id") else "chat",
        live=row["id"] in live_ids,
        titled=titled,
        auto_approve=bool(int(row.get("auto_approve") or 0)),
    )


def _live_ids() -> set[str]:
    from okuro.bridge.streaming import get_registry

    try:
        return set(get_registry().list_active())
    except Exception:  # noqa: BLE001
        return set()


def _fetch_row(session_id: str) -> dict:
    from okuro.db import get_db

    row = get_db().fetchone(
        f"""
        SELECT id, todo_id, provider, model, status, started_at,
               last_event_at, ended_at, transcript_path, title, auto_approve
          FROM sessions_inline
         WHERE id = ? AND {_CONVERSATION_WHERE}
        """,
        (session_id,),
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"chat session {session_id} not found")
    return dict(row)


# ── Endpoints ────────────────────────────────────────────────────────


@router.get("/sessions", response_model=ChatSessionListResponse)
def list_chat_sessions(limit: int = 50, offset: int = 0) -> ChatSessionListResponse:
    """Past conversations, newest activity first."""
    from okuro.db import get_db

    db = get_db()
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    rows = db.fetchall(
        f"""
        SELECT id, todo_id, provider, model, status, started_at,
               last_event_at, ended_at, transcript_path, title
          FROM sessions_inline
         WHERE {_CONVERSATION_WHERE}
         ORDER BY COALESCE(last_event_at, started_at) DESC
         LIMIT ? OFFSET ?
        """,
        (limit, offset),
    )
    total_row = db.fetchone(
        f"SELECT COUNT(*) AS n FROM sessions_inline WHERE {_CONVERSATION_WHERE}"
    )
    live = _live_ids()
    return ChatSessionListResponse(
        sessions=[_summary(dict(r), live) for r in rows],
        total=int((total_row or {}).get("n") or 0),
    )


@router.post("/sessions", response_model=CreateChatResponse)
def create_chat_session(body: CreateChatRequest) -> CreateChatResponse:
    """Open a conversation with no todo behind it.

    ``sessions_inline.todo_id`` has been nullable since migration 060, so
    this is the registry's ordinary ``create`` with ``todo_id`` left out —
    NOT a placeholder todo, which is the bug 060 was written to end.

    The bearer in the response is the BROWSER's view token (migration 167),
    NOT the agent's. The registry mints the agent's credential and hands it
    to the adapter; returning that one to a browser would both over-grant
    (it is accepted at ``/mcp/v1``, so it can call tools) and set up the
    401 that minting a second browser token used to cause.
    """
    from okuro.bridge.streaming import AdapterNotImplemented, get_registry
    from okuro.bridge.streaming.registry import StreamRegistry

    from okuro.orchestrator.api import chat_picker

    provider = (body.provider or "claude").strip()
    model = body.model or None
    first = (body.message or "").strip()
    attached, has_picture = chat_picker.attached_items(list(body.attach or []))
    if attached:
        first = f"{first}\n\n{attached}".strip() if first else attached
    choice = {"label": None, "reason": None}
    if provider == chat_picker.AUTO or (provider == "local" and model in (
            chat_picker.QUICK, chat_picker.BEST)):
        try:
            choice = chat_picker.resolve(provider, model, message=first,
                                         has_picture=has_picture,
                                         cloud_default=_cloud_default())
        except chat_picker.NoChoice as exc:
            raise HTTPException(status_code=409, detail=exc.reason)
        provider, model = choice["provider"], choice["model"]
    if provider not in StreamRegistry.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"provider {provider!r} has no streaming adapter "
                f"(have: {', '.join(StreamRegistry.SUPPORTED_PROVIDERS)})"
            ),
        )

    messages = []
    if first:
        messages.append({"role": "user", "content": first})

    system, adapter_options = chat_spawn_options(provider, system_override=body.system)
    create_kwargs: dict[str, Any] = {}
    if adapter_options:
        create_kwargs["adapter_options"] = adapter_options
    if body.panel:
        create_kwargs.update(_panel_scope_kwargs(body))
    try:
        session_id = get_registry().create(
            **create_kwargs,
            provider=provider,
            model=model,
            system=system,
            messages=messages or None,
            todo_id=None,
            title=(body.title or None),
            session_type="panel" if body.panel else "chat",
        )
    except AdapterNotImplemented as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("create_chat_session: registry.create failed")
        raise HTTPException(status_code=500, detail=f"session_create_failed: {exc}")

    if body.auto_approve:
        from okuro.sense.approval_gate import set_session_auto_approve

        set_session_auto_approve(session_id, True)

    view = mint_chat_bearer(session_id)
    return CreateChatResponse(
        session_id=session_id,
        bearer=view.bearer,
        provider=provider,
        model=model,
        choice_label=choice.get("label"),
        choice_reason=choice.get("reason"),
        # The chat leaf lives under WORK since the owner homed it 2026-09-24.
        # `/chat/{id}` still redirects, so this is a hop saved rather than a
        # link repaired — an API that hands out a redirect is an API that will
        # be quoted somewhere the redirect does not run.
        chat_url=f"/work/chat/{session_id}",
    )


@router.get("/sessions/{session_id}", response_model=ChatSessionSummary)
def get_chat_session(session_id: str) -> ChatSessionSummary:
    return _summary(_fetch_row(session_id), _live_ids())


@router.patch("/sessions/{session_id}", response_model=ChatSessionSummary)
def rename_chat_session(session_id: str, body: RenameChatRequest) -> ChatSessionSummary:
    """Name a conversation. Works on a finished one too — that is the point."""
    from okuro.db import get_db

    _fetch_row(session_id)
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title must not be blank")
    db = get_db()
    with db.write():
        db.execute(
            "UPDATE sessions_inline SET title = ? WHERE id = ?",
            (title[:200], session_id),
        )
    return _summary(_fetch_row(session_id), _live_ids())


@router.delete("/sessions/{session_id}")
def delete_chat_session(session_id: str) -> dict:
    """Drop a conversation: cancel it if live, then delete row + transcript.

    THREE THINGS GO, and the order matters:

    1. A running adapter is cancelled first, so no writer is still
       appending to the transcript we are about to remove.
    2. ``todos.claimed_session_id`` is cleared. It points AT this session
       and is not a foreign key, so a stale claim would leave the todo
       unresolvable — the 409 in ``todos_solve`` reads that column.
    3. The row goes, and with it ``tool_invocations`` for this session,
       which cascades (``ON DELETE CASCADE``, foreign keys are ON). The
       audit ledger for a deleted conversation is part of the conversation.
    """
    from okuro.bridge.streaming import get_registry
    from okuro.db import get_db

    row = _fetch_row(session_id)

    if row.get("status") not in _TERMINAL:
        try:
            get_registry().cancel(session_id)
        except Exception:  # noqa: BLE001 — not in memory is the normal case
            logger.debug("delete_chat_session: no live adapter for %s", session_id)

    db = get_db()
    try:
        with db.write():
            db.execute(
                "UPDATE todos SET claimed_session_id = NULL WHERE claimed_session_id = ?",
                (session_id,),
            )
            db.execute("DELETE FROM sessions_inline WHERE id = ?", (session_id,))
    except Exception as exc:  # noqa: BLE001
        logger.exception("delete_chat_session: DB delete failed for %s", session_id)
        raise HTTPException(status_code=500, detail=f"delete_failed: {exc}")

    transcript = _transcript_path(row.get("transcript_path"))
    if transcript is not None:
        try:
            transcript.unlink(missing_ok=True)
        except OSError:
            logger.warning("delete_chat_session: transcript unlink failed (%s)", transcript)

    return {"ok": True, "session_id": session_id}


#: Browser tokens a conversation keeps at once (``view_token_hash``,
#: space-separated, newest first). ONE was the bug: the chat page and the side
#: panel — or a second window — each minted on open, and the second mint
#: revoked the first, so the panel's approve/input/view went 401 mid-turn
#: (measured live 2026-10-14: a panel's note_create approval could not land
#: after another view opened the same conversation). The oldest falls off.
VIEW_TOKENS_KEPT = 4


def _keep_view_tokens(new_digest: str, stored: Optional[str]) -> str:
    kept = [new_digest] + [d for d in (stored or "").split() if d and d != new_digest]
    return " ".join(kept[:VIEW_TOKENS_KEPT])


@router.post("/sessions/{session_id}/bearer", response_model=BearerResponse)
def mint_chat_bearer(session_id: str) -> BearerResponse:
    """Mint the BROWSER's token so the page can (re)attach to a conversation.

    IT ADDS TO ``view_token_hash`` (the newest VIEW_TOKENS_KEPT browser
    tokens), NEVER ``mcp_token_hash``, AND THAT IS THE
    WHOLE POINT (migration 167). ``mcp_token_hash`` is the SPAWNED AGENT's
    credential; it holds the plaintext for its whole life and never re-reads
    the row. Minting over it — which ``/api/sessions/{id}/reissue-bearer``
    does, and which this route did in its first version — 401s the agent's
    very next tool call. Measured live: opening a running local-model chat
    killed its own tool calls before a single one completed.

    ALSO DIFFERENT FROM reissue-bearer: that route refuses a terminal
    session, because its job is to keep a LIVE one drivable. Reading a
    finished conversation back is the ordinary case on a chat page, and the
    SSE route already verifies with ``allow_terminal=True``. So this one
    mints for any status and reports what it got — ``live: false`` means
    replay only, and the page disables the composer.

    Auth is the global API bearer (this path is not under the
    ``/api/sessions/`` exemption).
    """
    from okuro.bridge.streaming.registry import _mint_session_token
    from okuro.db import get_db

    row = _fetch_row(session_id)
    plaintext, digest = _mint_session_token()
    db = get_db()
    try:
        with db.write():
            current = db.fetchone(
                "SELECT view_token_hash FROM sessions_inline WHERE id = ?", (session_id,)
            )
            db.execute(
                "UPDATE sessions_inline SET view_token_hash = ? WHERE id = ?",
                (_keep_view_tokens(digest, (current or {}).get("view_token_hash")), session_id),
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("mint_chat_bearer: DB update failed for %s", session_id)
        raise HTTPException(status_code=500, detail=f"bearer_mint_failed: {exc}")

    return BearerResponse(
        bearer=plaintext,
        session_id=session_id,
        status=row.get("status") or "running",
        live=session_id in _live_ids(),
    )


def _panel_scope_kwargs(body: CreateChatRequest) -> dict[str, Any]:
    """``registry.create`` kwargs for a panel session's tool scope."""
    from okuro.mcp import tool_scope

    route = body.route if isinstance(body.route, dict) else {}
    section = (body.scope or "").strip().lower() or tool_scope.section_for_route(
        route.get("topic"), route.get("leaf")
    )
    if section not in tool_scope.SECTIONS and section not in (
        tool_scope.CORE_SECTION, tool_scope.ALL_SECTION
    ):
        raise HTTPException(status_code=400, detail=f"unknown tool scope {section!r}")
    allow = tool_scope.allow_for_section(section)
    if allow is None:
        return {}
    return {"tools": allow, "tools_section": section}


def _scope_response(session_id: str, *, changed: bool = False) -> ToolScopeResponse:
    from okuro.mcp import tool_scope
    from okuro.mcp._registry import tool_names

    summary = tool_scope.scope_summary(session_id, tool_names())
    sections = [{"section": k, "label": v["label"]} for k, v in tool_scope.SECTIONS.items()]
    sections += [
        {"section": tool_scope.CORE_SECTION, "label": tool_scope.label_for(tool_scope.CORE_SECTION)},
        {"section": tool_scope.ALL_SECTION, "label": tool_scope.label_for(tool_scope.ALL_SECTION)},
    ]
    return ToolScopeResponse(**summary, sections=sections, reattach_required=changed)


@router.get("/sessions/{session_id}/scope", response_model=ToolScopeResponse)
def chat_tool_scope(session_id: str) -> ToolScopeResponse:
    """Which okuro tools this conversation sees — the panel header's count."""
    _fetch_row(session_id)
    return _scope_response(session_id)


@router.put("/sessions/{session_id}/scope", response_model=ToolScopeResponse)
def set_chat_tool_scope(session_id: str, body: ToolScopeRequest) -> ToolScopeResponse:
    """``/tools all`` / ``/tools <section>``: change the scope for this session.

    Takes effect at the next MCP connect — the response says
    ``reattach_required`` and the panel re-attaches.
    """
    from okuro.mcp import tool_scope

    _fetch_row(session_id)
    route = body.route if isinstance(body.route, dict) else None
    if body.section and body.section.strip():
        section = body.section.strip().lower()
    elif route is not None:
        section = tool_scope.section_for_route(route.get("topic"), route.get("leaf"))
    else:
        raise HTTPException(status_code=400, detail="send a section or a route")
    try:
        tool_scope.set_session_scope(session_id, section)
    except ValueError as exc:
        raise plain_error(400, "Couldn't change the tool scope", exc, with_reason=True)
    except LookupError:
        raise HTTPException(status_code=404, detail=f"chat session {session_id} not found")
    return _scope_response(session_id, changed=True)


@router.put("/sessions/{session_id}/auto-approve", response_model=AutoApproveResponse)
def set_chat_auto_approve(session_id: str, body: AutoApproveRequest) -> AutoApproveResponse:
    """The panel's Auto-approve switch for this conversation.

    On: every call the matrix would ASK about runs without a card, from the
    next call on (the gate reads the flag per call — no re-attach), and the
    cards waiting right now are approved. ``deny`` is untouched. Off: cards
    come back from the next call.
    """
    from okuro.sense.approval_gate import set_session_auto_approve

    _fetch_row(session_id)
    try:
        released = set_session_auto_approve(session_id, bool(body.on))
    except LookupError:
        raise HTTPException(status_code=404, detail=f"chat session {session_id} not found")
    return AutoApproveResponse(session_id=session_id, auto_approve=bool(body.on), released=released)


@router.get("/sessions/{session_id}/tools", response_model=ToolSurfacesResponse)
def chat_tool_surfaces(session_id: str) -> ToolSurfacesResponse:
    """Which tool surfaces this conversation can reach.

    okuro's own is always first and never switchable — a session with no tools
    is a different product, not a setting. Every allowlisted external MCP
    server follows, with whether it is live for THIS conversation.
    """
    from okuro.mcp.external_servers import surfaces_for_session

    _fetch_row(session_id)
    return ToolSurfacesResponse(
        surfaces=[ToolSurface(**s) for s in surfaces_for_session(session_id)]
    )


@router.patch("/sessions/{session_id}/tools/{server}", response_model=ToolSurfacesResponse)
def set_chat_tool_surface(
    session_id: str, server: str, body: ToolSurfaceRequest
) -> ToolSurfacesResponse:
    """Turn one outside server on or off for this conversation.

    NARROWING ONLY. The writer refuses a server the install's config has not
    enabled, so this control can take reach AWAY from a conversation and can
    never hand it any the install has not already granted. A 404 here means
    "no such enabled server", which is the same answer whether it was never
    configured or was switched off globally.
    """
    from okuro.mcp.external_servers import ExternalRefusal, set_session_server_enabled

    _fetch_row(session_id)
    try:
        set_session_server_enabled(session_id, server, bool(body.enabled))
    except ExternalRefusal as exc:
        raise HTTPException(status_code=404, detail=exc.detail)
    except Exception as exc:  # noqa: BLE001
        logger.exception("set_chat_tool_surface failed (%s/%s)", session_id, server)
        raise HTTPException(status_code=500, detail=f"tool_surface_write_failed: {exc}")
    return chat_tool_surfaces(session_id)


def _cloud_options() -> list[ChatModelOption]:
    """The cloud assistants the picker offers: bridge providers that have a
    STREAMING adapter (a provider without one cannot hold a chat)."""
    from okuro.bridge import list_providers
    from okuro.bridge.streaming.registry import StreamRegistry
    from okuro.orchestrator.api.chat_picker import GROUP_CLOUD

    try:
        providers = list_providers()
    except Exception:  # noqa: BLE001
        logger.exception("chat_models: list_providers failed")
        providers = []
    out: list[ChatModelOption] = []
    for prov in providers:
        pid = str(prov.get("id") or "")
        if pid not in StreamRegistry.SUPPORTED_PROVIDERS or pid == "local":
            continue
        available = bool(prov.get("available"))
        # codex's "models" are reasoning-effort FLAGS, not model names, and
        # its adapter reads the account's own model out of the user's config
        # (`resolve_codex_model`) — there is exactly one thing the picker can
        # offer, so it offers one. Listing its three tiers produced three rows
        # that all carried model=None, i.e. three rows with the same identity;
        # measured live on 2026-09-23 against this install.
        if pid == "codex":
            out.append(ChatModelOption(provider="codex", model=None,
                                       label="codex · account default", group=GROUP_CLOUD,
                                       available=available))
            continue
        # Installed and switched off (antigravity — Google's terms): the rows
        # stay listed, unavailable, saying why — not a provider that vanished.
        note = prov.get("detail") if prov.get("state") == "off" else None
        for tier in ("fast", "standard", "quality"):
            model_name = (prov.get("models") or {}).get(tier)
            if not model_name:
                continue
            out.append(ChatModelOption(provider=pid, model=str(model_name),
                                       label=f"{pid} · {model_name}", group=GROUP_CLOUD,
                                       available=available, tier=tier, note=note))
    return out


def _cloud_default() -> Optional[tuple[str, Optional[str]]]:
    """Auto's fallback: the first available cloud assistant."""
    try:
        opt = next((o for o in _cloud_options() if o.available), None)
    except Exception:  # noqa: BLE001
        opt = None
    return (opt.provider, opt.model) if opt else None


class PanelEstimate(BaseModel):
    provider: str
    model: Optional[str] = None
    #: Estimated input tokens of the FIRST turn (isolated spawn + the panel's
    #: own prompt, reply contract and ui_* tool schemas).
    first_turn_tokens: int
    #: Each later turn adds the conversation plus ≤ ~500 tokens of view block
    #: when the view changed.
    per_turn_view_tokens: int
    cloud: bool
    basis: list[str]


#: MEASURED: isolated claude spawn, turn 1, one short message (2026-10-08,
#: claude 2.1.294, sonnet) — spawn_isolation.py module docstring.
_ISOLATED_TURN1_TOKENS = 22_164
#: MEASURED (feat/panel-fast, 2026-11-08, claude 2.1.319, haiku, same machine,
#: turn-1 prompt = input + cache tokens of the first model call, median of 10 new
#: panel chats each, interleaved): 19,062 before -> 21,932 after. The +2.9k is what a panel
#: chat now carries instead of a bootstrap: its prompt with the owner's reply
#: contract (~0.3k) and the five ui_* tool schemas it no longer fetches through
#: ToolSearch (~1.6k), less the bootstrap paragraph it dropped.
_PANEL_ORIENTATION_TOKENS = 2_900
#: ESTIMATE: the two bootstrap halves, loaded ONLY when a chat asks about the
#: owner's own projects / memory (it is on demand, no longer the first move).
#: bootstrap caps each half at 50,000 chars; the core half measured 25,520
#: bytes on 2026-10-13 (orchestrator bootstrap_sizes event). ~13k tokens for
#: both halves at len/4 is the working figure.
_BOOTSTRAP_TOKENS_EST = 13_000


@router.get("/panel/estimate", response_model=PanelEstimate)
def panel_estimate(provider: str = "claude", model: Optional[str] = None) -> PanelEstimate:
    """What the side panel's first message will cost — shown BEFORE it spawns.

    Interactive chat bypasses the spend guard (it counts daemon runs only),
    so this card is the only gate in front of a chat spawn. The numbers are
    labelled: measured or estimated; claude's streaming ``usage`` is not a
    real token count, so nothing here pretends to be one.

    Since feat/panel-fast a chat starts ORIENTED (no bootstrap first), so the
    first message no longer includes the ~13k-token packet; that line moved to
    "only if the chat needs your project memory".
    """
    cloud = provider not in ("local",)
    tokens = _ISOLATED_TURN1_TOKENS + _PANEL_ORIENTATION_TOKENS
    return PanelEstimate(
        provider=provider,
        model=model,
        first_turn_tokens=tokens,
        per_turn_view_tokens=500,
        cloud=cloud,
        basis=[
            f"spawn, isolated, turn 1: {_ISOLATED_TURN1_TOKENS:,} tokens (measured 2026-10-08)",
            f"okuro's prompt, your reply contract and its page tools: ~{_PANEL_ORIENTATION_TOKENS:,} tokens (measured 2026-11-08)",
            f"only if you ask about your own projects or memory: ~{_BOOTSTRAP_TOKENS_EST:,} more (estimate)",
            "local models spend no cloud quota" if not cloud else
            "counts against the provider's quota window shown below",
        ],
    )


@router.get("/models", response_model=ChatModelsResponse)
def chat_models() -> ChatModelsResponse:
    """The picker: **Auto · Local Quick · Local Best · your cloud assistants**
    (okuro-ai-abilities p5, C1).

    Derived, never authored. The local rows come from the Write rule
    (``ai_models.write_choice``) over the engines that can run NOW (C7), so an
    engine tested this morning is reachable this afternoon with no code
    change and no pin. Labels never name an engine; the engine and its
    measured numbers travel in ``details`` (the folded Details only). Auto is
    the default: it answers on this computer when it can and falls back to
    the first available cloud assistant when it cannot.
    """
    from okuro.orchestrator.api import chat_picker

    warm: set[str] = set()
    try:
        from okuro.inference.text_serve import running_engines

        warm = {str(e.get("model_id")) for e in running_engines() if e.get("model_id")}
    except Exception:  # noqa: BLE001 — a cold registry is not an error
        warm = set()

    cloud = _cloud_options()
    try:
        local = chat_picker.local_options(chat_picker.local_view(), warm=warm,
                                          cloud_available=any(o.available for o in cloud))
    except Exception:  # noqa: BLE001 — no local view: cloud still answers
        logger.exception("chat_models: local view failed")
        local = []
    options = [ChatModelOption(**o) for o in local] + cloud

    # ONE ROW PER (provider, model) — the picker keys on that pair, so two
    # rows sharing it are one option rendered twice, and clicking either
    # selects both. Enforced here rather than trusted per provider: a future
    # provider whose tiers collapse onto one model would reintroduce it.
    seen_keys: set[tuple[str, Optional[str]]] = set()
    deduped: list[ChatModelOption] = []
    for opt in options:
        key = (opt.provider, opt.model)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(opt)
    options = deduped

    # DEFAULT = Auto when it can answer (the design's first choice), else the
    # first available option of any kind.
    chosen = next((o for o in options if o.provider == chat_picker.AUTO and o.available),
                  next((o for o in options if o.available), None))
    default_provider, default_model = "claude", None
    if chosen is not None:
        chosen.default = True
        default_provider, default_model = chosen.provider, chosen.model

    return ChatModelsResponse(
        options=options,
        default_provider=default_provider,
        default_model=default_model,
    )


__all__ = ["router"]
