# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Shared MCP tool dispatch — stdio and HTTP servers both mount this.
# index: imports | _MODULES | dispatch state | _probe_handler_imports | _load_all | getters | build_mcp_server
# AGENT_HEADER_END -->
"""Shared MCP tool dispatch.

Both the stdio server (``okuro.mcp.server``) and the HTTP server
(``okuro.mcp.http_server``) delegate here. The MCP Server instance exposed
by :func:`build_mcp_server` is the one the SDK's transport layers wrap —
StreamableHTTPSessionManager for HTTP, ``stdio_server`` for stdio.

Adding a new server module means:
  1. Append to ``_MODULES``.
  2. The module must expose ``get_tools()`` and ``async handle_tool(name, args)``.
  3. Tool names must be globally unique across modules (first wins on conflict).

Failure policy
--------------
Default ("lenient") mode: if a module fails to import, fails the AST probe,
or raises while ``get_tools()`` is called, that module is dropped, the
failure is recorded in ``FAILED_MODULES``, and the rest of the registry
continues to load. Duplicate tool names follow first-wins and are recorded
in ``DUPLICATE_TOOL_NAMES``. The synthetic ``mcp_health`` tool surfaces
both lists at runtime so operators can see what happened.

Strict mode (``OKURO_MCP_STRICT=1``): legacy behavior — raise on the first
failure or duplicate. Used in CI / dev so regressions don't quietly slip
into production.
"""

import ast
import importlib
import inspect
import json
import logging
import os
import re
import time as _time
from typing import Any, Awaitable, Callable


def _iso_now() -> str:
    return _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())


# Cache: session_id -> is_agentic. Sessions are immutable on this field
# (set at create time, never updated), so a process-lifetime cache is
# safe and avoids a DB read per tool call. Size grows with the number
# of distinct sessions seen during one okuro lifetime — trivial.
_AGENTIC_SESSION_CACHE: dict[str, bool] = {}


def _session_is_agentic(session_id: str) -> bool:
    """True if the inline session was created by an orchestrator subagent
    (i.e. there is no human at the approval gate). Cached for the
    process lifetime — column is immutable post-create.

    Defaults to False (gate ACTIVE) on any error / missing row so
    human-driven sessions never accidentally bypass the gate.
    """
    cached = _AGENTIC_SESSION_CACHE.get(session_id)
    if cached is not None:
        return cached
    try:
        from okuro.db import get_db
        row = get_db().fetchone(
            "SELECT is_agentic FROM sessions_inline WHERE id = ?",
            (session_id,),
        )
        agentic = bool(row and int(row["is_agentic"] or 0) == 1)
    except Exception:
        agentic = False
    _AGENTIC_SESSION_CACHE[session_id] = agentic
    return agentic


# Cache: session_id -> is a chat (session_type chat|panel). Immutable after
# create like is_agentic; a missing row is NOT cached (it may race the INSERT).
_CHAT_SESSION_CACHE: dict[str, bool] = {}


def _session_is_chat(session_id: str) -> bool:
    """True for a chat-page or side-panel conversation (tool_tiers chat layer).

    False on any error or missing row — the matrix's own, stricter policy then
    stays in force (the fail-safe direction).
    """
    cached = _CHAT_SESSION_CACHE.get(session_id)
    if cached is not None:
        return cached
    try:
        from okuro.db import get_db
        from okuro.sense.tool_tiers import is_chat_session_type

        row = get_db().fetchone(
            "SELECT session_type FROM sessions_inline WHERE id = ?",
            (session_id,),
        )
    except Exception:
        return False
    if not row:
        return False
    chat = is_chat_session_type(row["session_type"])
    _CHAT_SESSION_CACHE[session_id] = chat
    return chat


# Cache: session_id -> parsed approval_overrides. Same immutability argument
# as _AGENTIC_SESSION_CACHE (written once at create, never updated) — but a
# MISSING row is not cached, so a lookup that races the INSERT is re-read on
# the next call instead of pinning "no overrides" for the process lifetime.
_SESSION_OVERRIDES_CACHE: dict[str, dict] = {}


def _session_approval_overrides(session_id: str) -> dict:
    """The session's validated ``approval_overrides`` (see tool_tiers).

    Empty on any error or missing row — which leaves the matrix's own policy
    in force, the fail-safe direction: an override can only ever be LOST
    here, never invented.
    """
    cached = _SESSION_OVERRIDES_CACHE.get(session_id)
    if cached is not None:
        return cached
    try:
        from okuro.db import get_db
        from okuro.sense.tool_tiers import parse_session_overrides

        row = get_db().fetchone(
            "SELECT approval_overrides FROM sessions_inline WHERE id = ?",
            (session_id,),
        )
    except Exception:
        return {}
    if not row:
        return {}
    parsed = parse_session_overrides(row["approval_overrides"])
    _SESSION_OVERRIDES_CACHE[session_id] = parsed
    return parsed

from mcp.server import Server
from mcp.types import CallToolResult, Tool, TextContent


class ToolResult(list):
    """``list[TextContent]`` that can additionally carry ``isError``.

    A plain list cannot express failure, and returning a bare CallToolResult
    instead breaks every in-process caller: iterating a pydantic model yields
    (key, value) tuples, so ``for c in result: c.text`` raises AttributeError.
    That regression was caught by tests/mcp/test_agentic_bypass_logs_invocations
    — call_tool_impl's contract is "surface the error rather than crash", and
    it must therefore keep returning something list-shaped.

    So the flag rides ALONGSIDE the list. In-process callers see exactly what
    they saw before (indexing, iteration, ``result[0].text``); the transport
    wrapper in build_mcp_server reads ``is_error`` and emits a real
    CallToolResult. One shape everywhere, isError where it matters.
    """

    is_error: bool = False


def _error(msg: str) -> "ToolResult":
    """A tool result the client can actually recognise as a failure.

    Every failure path here previously returned a plain list[TextContent],
    which the MCP SDK wraps as isError=False. Measured 2026-07-19: a bogus
    argument, an unknown tool name, a missing keyring key and a missing
    project ALL came back isError=False — `get_project` on a nonexistent slug
    returned the 4 bytes `null`, indistinguishable from "this project has no
    data".

    Client retry logic, the model's own error-awareness, and okuro's telemetry
    all key off isError. Held permanently false, a broken tool is
    indistinguishable from an empty world — which is precisely how a retrieval
    outage stayed invisible for two months.

    Returns a ToolResult (a list) rather than a CallToolResult; the transport
    wrapper in build_mcp_server does the conversion. See ToolResult for why.
    """
    r = ToolResult([TextContent(type="text", text=msg)])
    r.is_error = True
    return r

from okuro.sense.approval_gate import (
    current_inline_session_id,
    declined_detail,
    record_invocation,
    update_invocation,
)
# THE GATE IS LOOKED UP PER CALL, through the module — never bound here. A
# `from … import get_gate` froze whatever the getter was at THIS module's first
# import: a test that patched it and imported _registry inside the patch left
# every later call consulting that test's private gate (2026-11-28, the merge
# gate's tests/bridge run: the e2e ask went to a dead gate and timed out).
import okuro.sense.approval_gate as _approval_gate
import contextvars as _contextvars

#: The CLIENT's id for the call being dispatched (``_meta`` of tools/call).
current_provider_call_id: "_contextvars.ContextVar[str | None]" = _contextvars.ContextVar(
    "okuro_provider_call_id", default=None
)

#: ``_meta`` keys a client names its own call id under. claude sends
#: ``claudecode/toolUseId`` = the ``toolu_…`` id of its tool_use block
#: (measured 2026-10-14, claude 2.1.299: ``{"progressToken": 4,
#: "claudecode/toolUseId": "toolu_012z…"}``); okuro's local loop sends
#: ``okuro/providerCallId``.
PROVIDER_CALL_ID_META_KEYS: tuple[str, ...] = ("claudecode/toolUseId", "okuro/providerCallId")


def provider_call_id_from_meta(meta: object) -> str | None:
    """The client's call id from a tools/call ``_meta``, or None. Never raises.

    WHY OKURO WANTS IT. okuro announces its own tools' cards keyed by its
    ``invocation_id`` (``okuro.bridge.streaming.announce``), but the
    client's argument fragments (``tool_input_delta``) stream BEFORE the call
    reaches okuro and can only carry the client's id. Stamped on okuro's
    card as ``provider_call_id``, it lets the browser hand the growing draft
    to the real card instead of drawing two.
    """
    try:
        if meta is None:
            return None
        data = meta if isinstance(meta, dict) else (
            getattr(meta, "model_dump", lambda: {})() or {}
        )
        if not isinstance(data, dict):
            return None
        extra = getattr(meta, "model_extra", None)
        if isinstance(extra, dict):
            data = {**data, **extra}
        for key in PROVIDER_CALL_ID_META_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    except Exception:  # noqa: BLE001
        return None
    return None


from okuro.sense.mcp_middleware import (
    _prepend_warning,
    _text,
    post_tool_call,
    pre_tool_call,
)
from okuro.features import withheld_tools as features_withheld_tools
from okuro.mcp import tool_scope as _tool_scope
from okuro.mcp._offload import run_handler_off_loop
from okuro.mcp._progress import heartbeat as progress_heartbeat
from okuro.mcp.relay_identity import (
    RelayRefusal,
    bind_relay_identity,
    is_relay_request,
    parse_relay_headers,
)
from okuro.mcp import external_servers as _external
from okuro.mcp.tool_args import unknown_argument_refusal
from okuro.sense.tool_tiers import (
    apply_session_overrides,
    chat_tool_policy,
    load_tier_overrides,
    merge_tier_rules,
    resolve_tool_policy,
)

logger = logging.getLogger(__name__)


# ``mcp_health`` MUST stay first — it has zero okuro-internal imports so it
# is the one tool guaranteed to load even when every downstream module fails.
_MODULES = {
    "health":  "okuro.mcp.health_tool",
    "jobs":    "okuro.mcp.jobs_tools",
    "sense":   "okuro.sense.mcp_tools",
    "cortex":  "okuro.cortex.mcp_tools",
    "keyring": "okuro.keyring.mcp_tools",
    "roles":   "okuro.roles.mcp_tools",
    "bridge":  "okuro.bridge.mcp_tools",
    "system":  "okuro.system.mcp_tools",
    "canon":   "okuro.canon.mcp_tools",
    "stack":   "okuro.stack.mcp_tools",
    "assets":  "okuro.assets.icons.mcp_tools",
    "assets_media": "okuro.assets.mcp_tools",
    "trace":   "okuro.trace.mcp_tools",
    "preview": "okuro.orchestrator.preview.mcp_tools",
    "flow_designer": "okuro.flow_designer.mcp_tools",
    "slides": "okuro.slides.mcp_tools",
    "notes": "okuro.notes.mcp_tools",
    "media": "okuro.media.mcp_tools",
    "prism": "okuro.prism.mcp_tools",
    "prism_library": "okuro.prism.library.mcp_tools",
    "prism_workflow": "okuro.prism.workflow.mcp_tools",
    "prism_stage": "okuro.prism.stage.mcp_tools",
    "handover": "okuro.handover.mcp_tools",
    "critic": "okuro.critic.mcp_tools",
    "sources": "okuro.sources.mcp_tools",
    "files":   "okuro.files.mcp_tools",
    "library": "okuro.library.mcp_tools",
    "library_consensus": "okuro.library.mcp_consensus",
    "library_discover": "okuro.library.mcp_discover",
    "infra":   "okuro.sense.infra_tools",
}

# THE TOOLS THAT STAY ON THE SERVING LOOP. Everything else is dispatched to a
# worker thread with its own event loop (okuro.mcp._offload), so one long call
# can no longer hold the connection. Two reasons put a tool back on the loop,
# and every entry states which:
#
#   (a) LOOP-BOUND STATE — the handler awaits an asyncio primitive that binds
#       to the first loop that touches it. A module-level Lock, or a queue the
#       daemon's HTTP surface drives on the serving loop. A fresh loop would
#       raise "attached to a different loop".
#   (b) A LONG COOPERATIVE WAIT — the handler awaits rather than blocks, so it
#       never held the loop in the first place. Offloading it would park a
#       worker thread for the whole wait and exhaust a bounded pool, which is
#       the outage this fix exists to prevent, one layer down.
#
# tests/mcp/test_dispatch_offload.py re-derives category (a) from the source
# of every registered tool module and fails when a new module-level primitive
# appears that is not accounted for here.
SERVING_LOOP_TOOLS: dict[str, str] = {
    "bridge_invoke": (
        "(a) module-level _BRIDGE_INVOKE_LOCK serialises nested CLI "
        "subprocesses; already offloads its own blocking work via "
        "asyncio.to_thread, so it never held the loop"
    ),
    "critique": (
        "(a) module-level _CRITIQUE_LOCK, same nested-CLI reason as "
        "bridge_invoke; already offloads via asyncio.to_thread"
    ),
    "bridge_stream_start": "(a) StreamRegistry adapter queues — see below",
    "bridge_stream_event": "(a) StreamRegistry adapter queues — see below",
    "bridge_stream_input": "(a) StreamRegistry adapter queues — see below",
    "bridge_stream_cancel": "(a) StreamRegistry adapter queues — see below",
    "bridge_stream_approve": "(a) StreamRegistry adapter queues — see below",
    "job_start": (
        "(a) a job IS an asyncio.Task on the serving loop; created on a "
        "worker's throwaway loop it would die when that call returned"
    ),
    "job_status": "(a) reads the same loop's tasks — see job_start",
    "job_result": "(a) awaits the same loop's tasks — see job_start",
    "await_review": (
        "(b) waits on a review verdict for up to 1800s. review_queue IS "
        "cross-loop safe (it records each waiter's loop and wakes it with "
        "call_soon_threadsafe), so this is a thread-budget call, not a "
        "correctness one"
    ),
    "local_agent_run": (
        "(b) already hands its whole body to asyncio.to_thread, so it never "
        "held the loop; offloading it again would occupy two worker threads "
        "for one call"
    ),
}
# TOOLS WHOSE RESULT IS ANOTHER TOOL'S RESULT. The compliance wrapper and the
# empty-reason annotation both edit the payload a handler returns. A job's
# result was already dispatched through this same function and already carries
# both, so wrapping it again prints the rules banner twice with a `---` between
# them — measured on the first live job_result. Declared rather than hardcoded
# at the call site, because the next tool that relays a stored tool result
# inherits the same hole.
PASSTHROUGH_TOOLS: frozenset[str] = frozenset({"job_result"})

#: How much of a tool's result the ``tool_call_done`` EVENT carries. Separate
#: from the audit row's own 2,000-character preview — see the two caps beside
#: ``update_invocation`` in ``call_tool_impl``.
_EVENT_RESULT_CHARS = 16_000

#: THE IDS A CUT RESULT NAMES ARE NOT CUT (co-presence, 2026-11-06). The page
#: follows what the research reads by the ids it names (a task's subtask ids
#: name its steps), and a task's snapshot spends 12,000 of the event's 16,000
#: characters on its description: the steps' ids fell past the cut (measured,
#: task-20261105-034339: 2 of 6 left). A result longer than the cut also
#: sends the values of its id fields — ``id``, ``ids``, ``*_id``, ``*_ids`` —
#: in document order, at most this many. Values only, never a field's prose.
_EVENT_RESULT_IDS = 200
_ID_KEY = re.compile(r"(^|_)ids?$", re.IGNORECASE)
_ID_FIELD = re.compile(r'"(id|ids|[A-Za-z0-9]+_ids?)"\s*:\s*"([^"\n]{1,80})"')


def _result_ids(body: str) -> list[str]:
    """The values of ``body``'s id fields, in order, unique, capped. JSON is
    walked; anything else is read for ``"…_id": "…"`` pairs. Never raises."""
    out: list[str] = []
    seen: set[str] = set()

    def add(v: Any) -> None:
        if isinstance(v, str):
            s = v.strip()
            if 1 <= len(s) <= 80 and s not in seen and len(out) < _EVENT_RESULT_IDS:
                seen.add(s)
                out.append(s)

    def walk(v: Any, depth: int) -> None:
        if depth > 12 or len(out) >= _EVENT_RESULT_IDS:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                if isinstance(k, str) and _ID_KEY.search(k):
                    for y in x if isinstance(x, list) else [x]:
                        add(y)
                walk(x, depth + 1)
        elif isinstance(v, list):
            for x in v:
                walk(x, depth + 1)

    try:
        walk(json.loads(body), 0)
    except (ValueError, TypeError, RecursionError):
        for m in _ID_FIELD.finditer(body):
            add(m.group(2))
    return out

# The five bridge_stream_* tools share one reason: each adapter holds an
# asyncio.Queue/Lock/Event created when its session starts, and the SAME
# registry is driven by web/session_sse.py and orchestrator/api/chat_sessions.py
# on the daemon's serving loop. Split those across two loops and the queue
# raises on whichever touches it second. They are thin bookkeeping calls, so
# there is nothing to gain by moving them.

# One line per module, keyed exactly as ``_MODULES``. Lives here, next to
# the module map, so adding a module and forgetting its description is a
# one-file oversight rather than a silent gap in the bootstrap packet.
# ``get_module_taxonomy`` is the only consumer — bootstrap renders it, so
# there is no second hand-maintained copy to go stale.
_MODULE_DESCRIPTIONS = {
    "health":         "registry health + the live catalogue of this tool surface",
    "jobs":           "run any okuro tool in the background — start, status, result",
    "sense":          "bootstrap, memory, artifacts, progress, todos, reminders, people, orchestrator, KG",
    "cortex":         "codebase search/navigation/read (semantic + literal)",
    "keyring":        "encrypted secrets vault",
    "roles":          "expert role framework — match tasks to domain specialists",
    "bridge":         "unified LLM routing across providers",
    "system":         "live system state — GPU, storage, Docker, ports, services",
    "canon":          "registry of INSTALLABLE tools (CLIs, MCP servers) — not okuro's own tools",
    "stack":          "tech-stack profiles, brand tokens, component slots",
    "assets":         "icon library search + tagging",
    "assets_media":   "media asset inventory",
    "trace":          "session traces — index, search, stats",
    "preview":        "orchestrator preview servers — start/stop/status/logs",
    "flow_designer":  "saved flow diagrams",
    "slides":         "slide deck generation + editing",
    "notes":          "the user's personal note surface",
    "media":          "image generation + illustration",
    "prism":          "prism decks — build, gather, author, assemble",
    "prism_library":  "prism component library",
    "prism_workflow": "prism deck workflow steps",
    "prism_stage":    "prism motion decks — open, build, render check, fact check, results page, launch",
    "handover":       "cross-agent handover targets + send",
    "critic":         "the uninformed-critic pass — instance-vs-class verdict on your own work",
    "sources":        "followed creators, links, collections — scan, transcribe, mine into todos",
    "files":          "uploaded files as knowledge — ingest (pdf/slides/audio/video), search with locators, rebuild",
    "library":        "the file library seen per project — gap map: what a project asks that no ingested file covers",
    "library_consensus": "compare sources on one topic — agreements, contradictions, open questions, with citations",
    "library_discover": "find open-licence books, papers, standards for a project; ingest them; watch for new releases",
    "infra":          "the installation map — GPUs, runtime images per arch with doors and capabilities, the model store; what provides a node class / loader option / CLI",
}

# Populated lazily on first call.
_dispatch: dict[str, tuple[str, Callable[[str, dict], Awaitable[list[TextContent]]]]] = {}
_all_tools: list[Tool] = []
# Each registered tool's input schema, by name: the one source of the argument
# names a call may carry (okuro.mcp.tool_args), checked before the handler.
_schemas: dict[str, Any] = {}
_loaded = False

# Public diagnostics (read via getters; mcp_health serializes them).
LOADED_MODULES: list[str] = []
FAILED_MODULES: list[dict] = []        # [{"name": str, "module": str, "error": str}]
DUPLICATE_TOOL_NAMES: list[dict] = []  # [{"name": str, "kept": str, "dropped": str}]

# Tools left out because their feature is off (okuro.features). Recorded so
# "where did that tool go" is answerable from the registry rather than from a
# bisect — the same reason DUPLICATE_TOOL_NAMES exists.
WITHHELD_TOOL_NAMES: list[str] = []

# Modules that imported cleanly but ended up contributing NO tool — every one
# of them withheld, or dropped as a duplicate. They are deliberately absent
# from LOADED_MODULES: the catalogue and the taxonomy are both derived from
# _dispatch, so a module with no dispatch entry has no catalogue key, and
# calling it "loaded" made get_module_taxonomy() advertise a module that
# get_catalog() could not describe. Recorded here so the module is still
# ACCOUNTED for — the same "where did it go" contract as the two lists above.
EMPTY_MODULE_NAMES: list[str] = []


def _strict_mode() -> bool:
    """Return True iff OKURO_MCP_STRICT is set to a truthy value."""
    val = os.environ.get("OKURO_MCP_STRICT", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _probe_enabled() -> bool:
    """Whether to run the import probe during ``_load_all``.

    OFF by default since 2026-07-29, and that is the point — see
    ``_probe_handler_imports`` for the measurement. Strict mode still probes
    (CI/dev want the loud version), and ``OKURO_MCP_PROBE=1`` forces it on for
    tests that exercise the drop/raise behaviour directly.
    """
    if _strict_mode():
        return True
    return os.environ.get("OKURO_MCP_PROBE", "").lower() in ("1", "true", "yes")


def _probe_handler_imports(mod_key: str, mod: object) -> list[str]:
    """Eagerly resolve every from-import in one tool module.

    Tool dispatchers use lazy imports inside ``handle_tool`` if-cascades to keep
    startup fast. The cost: a typo like ``from X import wrong_name`` survives
    until a user invokes that specific branch. This probe walks the module's
    AST once at registration time and resolves every ``from X import Y`` —
    surfacing failures so the caller can decide whether to drop or raise.

    NOT RUN AT BOOT BY DEFAULT — it is a test, and it now lives in one
    (``tests/mcp/test_probe_catches_typos.py``). Measured 2026-07-29, the
    reason:

      * Resolving every lazy import at boot means they are no longer lazy.
        Files loaded by ``_load_all``: 272 WITH the probe, 138 without.
      * Everything loaded is everything the strict-freshness gate can be made
        stale by, and that gate refuses server-wide. Over 30 days / 1,026
        commits touching src/okuro, the inflated base turned 386 commits into
        refusals versus 234 — so the probe alone caused 39% of them, for a
        check that never fired in production (FAILED_MODULES is empty).
      * The failure mode it buys is also the harsher one: a single typo'd lazy
        import DROPS THE WHOLE MODULE, taking ~150 sense tools out of the
        surface. Without the probe that same typo is one failed tool call with
        the ImportError in the response — smaller blast radius, and CI catches
        it before it ships either way.

    Policy:
      - ``ImportError`` (target module missing) → log warning, skip. Some
        modules legitimately handle optional deps via try/except.
      - ``AttributeError`` (target module imports but symbol missing) →
        return as a failure string. This is the typo class.

    Returns:
        list[str]: human-readable failure lines (empty if module probes clean).
    """
    failures: list[str] = []

    try:
        source = inspect.getsource(mod)
    except (OSError, TypeError):
        return failures
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        failures.append(f"{mod_key}: AST parse failed: {e}")
        return failures

    mod_package = getattr(mod, "__package__", None) or ""

    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        # Resolve relative imports against the module's package, so
        # ``from .roots import X`` is checked just like absolute imports.
        try:
            if node.level:
                target = importlib.import_module(
                    "." * node.level + node.module, package=mod_package
                )
            else:
                target = importlib.import_module(node.module)
        except ImportError as e:
            logger.warning(
                "registry probe: %s imports from %s (skipped: %s)",
                mod_key, node.module, e,
            )
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            if hasattr(target, alias.name):
                continue
            # ``from pkg import name`` is valid when ``name`` is a submodule
            # that the package __init__ doesn't eagerly re-export. hasattr on
            # the (already-imported) package misses it, so attempt the submodule
            # import before recording a failure — this is exactly what Python's
            # own import machinery does for ``from pkg import name``.
            target_name = getattr(target, "__name__", node.module)
            try:
                importlib.import_module(f"{target_name}.{alias.name}")
                continue
            except ImportError:
                pass
            failures.append(
                f"{mod_key}: cannot import {alias.name!r} from "
                f"{node.module!r} (line {node.lineno})"
            )

    return failures


def _record_failure(mod_key: str, mod_path: str, error: str) -> None:
    """Append a structured failure record."""
    entry = {"name": mod_key, "module": mod_path, "error": error}
    FAILED_MODULES.append(entry)
    logger.error("MCP registry: dropped module %s (%s): %s", mod_key, mod_path, error)


def _load_all() -> None:
    """Import every module and build the flat dispatch table.

    Lenient (default) policy:
      - Per-module import / probe / get_tools failures → drop the module,
        record the failure in ``FAILED_MODULES``, continue.
      - Duplicate tool names → first wins, conflict recorded in
        ``DUPLICATE_TOOL_NAMES``.

    Strict policy (``OKURO_MCP_STRICT=1``):
      - Any failure or duplicate raises ``RuntimeError``. Used by CI / dev.
    """
    global _loaded
    if _loaded:
        return

    strict = _strict_mode()
    seen_names: dict[str, str] = {}  # tool_name -> module_name

    for mod_key, mod_path in _MODULES.items():
        # 1. Import the module.
        try:
            mod = importlib.import_module(mod_path)
        except Exception as e:
            err = f"import failed: {e!r}"
            if strict:
                raise RuntimeError(f"MCP module {mod_key} ({mod_path}): {err}") from e
            _record_failure(mod_key, mod_path, err)
            continue

        # 2. Probe handler imports (typo-class detection).
        #    Skipped unless strict/OKURO_MCP_PROBE — running it here defeats the
        #    lazy imports it walks and doubles what the freshness gate watches.
        #    The check itself now runs in CI; see _probe_handler_imports.
        try:
            probe_failures = (
                _probe_handler_imports(mod_key, mod) if _probe_enabled() else []
            )
        except Exception as e:
            err = f"probe crashed: {e!r}"
            if strict:
                raise RuntimeError(f"MCP module {mod_key} ({mod_path}): {err}") from e
            _record_failure(mod_key, mod_path, err)
            continue
        if probe_failures:
            err = "probe failures: " + " | ".join(probe_failures)
            if strict:
                raise RuntimeError(
                    "MCP registry probe found broken handler bindings:\n"
                    + "\n".join(f"  - {f}" for f in probe_failures)
                )
            _record_failure(mod_key, mod_path, err)
            continue

        # 3. Collect tools + handler.
        try:
            tools = mod.get_tools()
            handler = mod.handle_tool
        except Exception as e:
            err = f"get_tools/handle_tool failed: {e!r}"
            if strict:
                raise RuntimeError(f"MCP module {mod_key} ({mod_path}): {err}") from e
            _record_failure(mod_key, mod_path, err)
            continue

        # 4. Register tools (first-wins on duplicate names).
        #
        # A tool belonging to a feature that is OFF is withheld here rather
        # than refused at call time: the tool list is sent once at handshake,
        # so a name that is absent is a name the agent never learns. This is
        # the one place that reaches every tool at any granularity — the
        # largest module returns its tools as a single literal list with no
        # per-tool table inside it, so a filter in the modules would not.
        withheld = features_withheld_tools()
        registered = 0
        for tool in tools:
            if tool.name in withheld:
                WITHHELD_TOOL_NAMES.append(tool.name)
                continue
            if tool.name in seen_names:
                dup = {
                    "name": tool.name,
                    "kept": seen_names[tool.name],
                    "dropped": mod_key,
                }
                if strict:
                    raise RuntimeError(
                        f"Duplicate tool name '{tool.name}' — "
                        f"defined in both '{seen_names[tool.name]}' and '{mod_key}'"
                    )
                DUPLICATE_TOOL_NAMES.append(dup)
                logger.warning(
                    "MCP registry: duplicate tool '%s' kept from '%s', "
                    "dropped from '%s'",
                    tool.name, seen_names[tool.name], mod_key,
                )
                continue
            seen_names[tool.name] = mod_key
            _dispatch[tool.name] = (mod_key, handler)
            _schemas[tool.name] = getattr(tool, "inputSchema", None)
            _all_tools.append(tool)
            registered += 1

        # A module that contributed nothing is not part of the served surface.
        # The first case to reach this was a FEATURE owning a whole module
        # (okuro.features gating all six flow_designer_* tools), but the same
        # hole was already reachable via duplicate-drops — get_catalog() keys
        # off _dispatch, so "loaded" without a dispatch entry made the
        # taxonomy name a module the catalogue had no entry for.
        if registered:
            LOADED_MODULES.append(mod_key)
        else:
            EMPTY_MODULE_NAMES.append(mod_key)
            logger.info(
                "MCP registry: module '%s' contributed no tools "
                "(all withheld or dropped) — not advertised.",
                mod_key,
            )

    _loaded = True
    logger.info(
        "okuro MCP registry loaded %d tools from %d/%d modules "
        "(failed=%d, duplicates=%d, strict=%s)",
        len(_all_tools),
        len(LOADED_MODULES), len(_MODULES),
        len(FAILED_MODULES), len(DUPLICATE_TOOL_NAMES),
        strict,
    )


# --- Public diagnostics getters (read by mcp_health and tests) ---

def get_loaded_modules() -> list[str]:
    """Modules whose tools were successfully registered."""
    return list(LOADED_MODULES)


def get_failed_modules() -> list[dict]:
    """Modules dropped during load. Each: {name, module, error}."""
    return [dict(entry) for entry in FAILED_MODULES]


def get_duplicate_tool_names() -> list[dict]:
    """Duplicate tool names resolved first-wins. Each: {name, kept, dropped}."""
    return [dict(entry) for entry in DUPLICATE_TOOL_NAMES]


def get_tool_count() -> int:
    """Total tools currently exposed by the registry."""
    return len(_all_tools)


def get_module_taxonomy() -> list[dict]:
    """Live module taxonomy for the bootstrap packet.

    Each entry: ``{module, description, tool_count}``, loaded modules only,
    sorted by ``_MODULES`` declaration order. Bootstrap renders this instead
    of carrying its own list — the copies it replaced had drifted to 7
    modules while the registry served 21.
    """
    _load_all()
    counts: dict[str, int] = {}
    for _tool_name, (mod_key, _handler) in _dispatch.items():
        counts[mod_key] = counts.get(mod_key, 0) + 1
    return [
        {
            "module": mod_key,
            "description": _MODULE_DESCRIPTIONS.get(mod_key, ""),
            "tool_count": counts.get(mod_key, 0),
        }
        for mod_key in _MODULES
        if mod_key in LOADED_MODULES
    ]


def get_catalog(
    module: str | None = None,
    search: str | None = None,
    detail: str = "names",
) -> dict:
    """The live catalogue of this server's OWN tool surface.

    Derived from ``_dispatch`` / ``_all_tools`` at call time, so it can
    never drift from what the process actually serves. This exists
    because three places used to hand-maintain a copy of the module
    taxonomy (the two bootstrap builders and the canon ``okuro.yaml``
    entry) and every copy went stale independently — all three still
    listed 7 modules long after the registry reached 21.

    NOT to be confused with ``canon_list_tools``: canon is a registry of
    *installable* tools (CLIs, MCP servers you can deploy). It has no
    entry for an individual okuro tool, so ``canon_get_tool("read_memory")``
    correctly returns "not found" — it was never the schema source.

    Args:
        module: restrict to one registry module key (see ``_MODULES``).
        search: case-insensitive substring match on tool name + description.
        detail: ``"names"`` → module → [tool names]. ``"full"`` → module →
            [{name, description, inputSchema}]. ``"full"`` is only allowed
            with a ``module`` or ``search`` filter; unfiltered it would
            serialize every schema on the server.

    Returns:
        ``{tool_count, module_count, modules, filtered}`` — or an
        ``{error: ...}`` envelope for an unknown module / unfiltered
        ``full``.
    """
    _load_all()

    if detail not in ("names", "full"):
        return {"error": "detail must be 'names' or 'full'"}
    if module is not None and module not in _MODULES:
        return {
            "error": f"unknown module {module!r}",
            "known_modules": sorted(_MODULES),
        }
    if detail == "full" and not module and not search:
        return {
            "error": (
                "detail='full' requires a module or search filter — "
                "returning every schema on the server would be ~300 KB. "
                "Call with detail='names' first to find the module."
            ),
            "known_modules": sorted(_MODULES),
        }

    needle = search.lower() if search else None
    by_name = {t.name: t for t in _all_tools}

    modules: dict[str, list] = {}
    matched = 0
    for tool_name, (mod_key, _handler) in _dispatch.items():
        if module and mod_key != module:
            continue
        tool = by_name.get(tool_name)
        if needle:
            haystack = f"{tool_name} {getattr(tool, 'description', '') or ''}".lower()
            if needle not in haystack:
                continue
        matched += 1
        if detail == "names":
            modules.setdefault(mod_key, []).append(tool_name)
        else:
            modules.setdefault(mod_key, []).append({
                "name": tool_name,
                "description": getattr(tool, "description", None),
                "inputSchema": getattr(tool, "inputSchema", None),
            })

    if detail == "names":
        for names in modules.values():
            names.sort()
    else:
        for entries in modules.values():
            entries.sort(key=lambda e: e["name"])

    return {
        "tool_count": matched,
        "module_count": len(modules),
        "modules": dict(sorted(modules.items())),
        "filtered": bool(module or search),
    }


def is_strict_mode() -> bool:
    """Whether OKURO_MCP_STRICT is set."""
    return _strict_mode()


def _reset_for_tests() -> None:
    """Test hook: clear cached registry state so _load_all reruns cleanly."""
    global _loaded
    _dispatch.clear()
    _all_tools.clear()
    _schemas.clear()
    LOADED_MODULES.clear()
    FAILED_MODULES.clear()
    DUPLICATE_TOOL_NAMES.clear()
    WITHHELD_TOOL_NAMES.clear()
    EMPTY_MODULE_NAMES.clear()
    _SESSION_OVERRIDES_CACHE.clear()
    _loaded = False


async def list_tools_impl() -> list[Tool]:
    """okuro's own tools, plus the allowlisted tools of any external server.

    THE EXTERNAL HALF IS PER SESSION. ``current_inline_session_id`` is set by
    the ``/mcp/v1`` middleware before this runs, so a server the user switched
    off for this conversation is not listed to the model at all. A stdio CLI
    session (contextvar None) sees whatever the install's config enables — the
    switch narrows a conversation, it is not an install-wide setting.
    """
    _load_all()
    session_id = current_inline_session_id.get()
    try:
        extra = await _external.list_external_tools(session_id)
    except Exception:  # noqa: BLE001 — an outside server never breaks the surface
        logger.exception("external MCP listing failed — serving okuro's tools only")
        extra = []
    tools = [*_all_tools, *extra] if extra else _all_tools
    # THE SESSION'S TOOL SCOPE (okuro.mcp.tool_scope, owner ruling 2): a
    # scoped chat session is LISTED only its core + section tools. Enforced
    # on the call too (call_tool_impl), so the listing is not the only wall.
    allow = _tool_scope.session_allow(session_id) if session_id else None
    if allow is not None:
        tools = [t for t in tools if _tool_scope.allowed(t.name, allow)]
    # A CONVERSATION'S OWN TOOLS LOAD UPFRONT (no ToolSearch round trip). Claude
    # Code defers every MCP tool; the panel's ui_* tools are what almost every panel
    # turn opens with, so their schemas ride the first prompt. A per-listing COPY —
    # `_all_tools` is shared by every session and must not carry the mark.
    if session_id and _session_is_chat(session_id):
        tools = [
            _load_upfront(t) if t.name in _tool_scope.PANEL_UPFRONT_TOOLS else t
            for t in tools
        ]
    return tools


def _load_upfront(tool: Tool) -> Tool:
    """``tool`` with ``_meta["anthropic/alwaysLoad"] = true`` (a copy)."""
    meta = dict(tool.meta or {})
    meta[_tool_scope.ALWAYS_LOAD_META_KEY] = True
    return tool.model_copy(update={"meta": meta})


def tool_names() -> list[str]:
    """Every okuro tool name this registry serves (no outside servers)."""
    _load_all()
    return [t.name for t in _all_tools]


def _announce_call_start(
    invocation_id: str | None,
    session_id: str | None,
    tool_name: str,
    args: dict,
    tier: str,
    policy: str,
    provider_call_id: str | None = None,
) -> None:
    """Open THE card for this call on the event stream. Never raises.

    ONE ANNOUNCER PER CALL. The provider's stream adapter announces the
    tool calls the CLI runs itself; okuro announces the ones that reach
    this dispatcher, and the adapters suppress those (see
    ``okuro.bridge.streaming.announce``). Emitted at the TOP of
    ``call_tool_impl`` — before the middleware, before the gate — because
    "reached okuro" is the boundary, not "was gated": a call the
    middleware refuses and a call in an agentic session both reach here
    and neither is ever gated, and both used to end up with no card of
    okuro's at all.
    """
    if not invocation_id or not session_id:
        return
    try:
        from okuro.sense.approval_gate import get_gate

        get_gate().emit_call_start(
            invocation_id=invocation_id,
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            tier=tier,
            policy=policy,
            provider_call_id=provider_call_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "tool_call_start emit failed (session=%s tool=%s)", session_id, tool_name
        )


def _announce_call_done(
    invocation_id: str | None,
    session_id: str | None,
    tool_name: str,
    outcome: str,
    duration_ms: int | None,
    result: str | None,
    error: str | None,
    provider_call_id: str | None = None,
    result_ids: list[str] | None = None,
) -> None:
    """Close a gate-announced tool call on the event stream. Never raises.

    Observability must not be able to fail a tool call, so every failure
    mode here is a log line — the same discipline the ``agentic_auto``
    audit INSERT above follows.
    """
    if not invocation_id or not session_id:
        return
    try:
        from okuro.sense.approval_gate import get_gate

        get_gate().emit_call_done(
            invocation_id=invocation_id,
            session_id=session_id,
            tool_name=tool_name,
            outcome=outcome,
            duration_ms=duration_ms,
            result=result,
            error=error,
            provider_call_id=provider_call_id,
            result_ids=result_ids,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "tool_call_done emit failed (session=%s tool=%s)", session_id, tool_name
        )


def _redact_result(result: Any) -> Any:
    """``result`` with every keyring value in its text blocks replaced by
    ``[secret:<name>]`` (okuro.keyring.redact). Keeps the list's type and its
    ``is_error``; non-text blocks pass through. Never raises."""
    if not isinstance(result, list):
        return result
    try:
        from okuro.keyring.redact import redact_text

        changed = False
        out = []
        for block in result:
            text = getattr(block, "text", None)
            if isinstance(text, str):
                masked = redact_text(text)
                if masked != text:
                    block = block.model_copy(update={"text": masked})
                    changed = True
            out.append(block)
        if not changed:
            return result
        redacted = type(result)(out) if isinstance(result, ToolResult) else out
        if isinstance(result, ToolResult):
            redacted.is_error = result.is_error
        return redacted
    except Exception:  # noqa: BLE001
        # Fail CLOSED: a result we could not check must not reach the model.
        logger.warning("tool result redaction failed — result withheld")
        return _error("the tool's result could not be checked for secret values and was withheld")


async def call_tool_impl(name: str, arguments: dict) -> list[TextContent]:
    """Every okuro tool result, on its way back to the MODEL, passes the
    redaction seam — the return-path half of "no secret value in model
    context" (owner rules 98357b4c + 2e01d825).

    The persistence seam (okuro.keyring.redact at each writer) masks what okuro
    STORES; this masks what the model RECEIVES, which no store-side redaction
    can take back: the provider has it, and the CLI writes it into its own
    session files. A handler that resolves a secret by name
    (okuro.keyring.refs.resolve) and echoes it by accident — an API error
    that quotes the Authorization header, a file that holds a hardcoded key —
    still returns ``[secret:<name>]``. Every exit of the dispatcher is covered,
    error paths included, because the wrapper sits outside all of them.

    The same seam bounds the reply's SIZE (okuro.mcp.reply_limit): one reply
    over the client's line buffer makes it drop the whole okuro connection, so
    no tool may send more than the ceiling. Bounded after redaction, so the
    cut never splits a secret's mask from its value.
    """
    return _bound_result(_redact_result(await _call_tool_impl_unredacted(name, arguments)), name)


def _bound_result(result: Any, tool: str) -> Any:
    """``result`` cut to :data:`okuro.mcp.reply_limit.REPLY_CEILING_BYTES`.

    Under the ceiling it is returned as it is (the normal path costs one size
    measurement per text block). Over it, blocks are kept in order until the
    budget runs out, the crossing text block is cut to fit, later blocks are
    dropped, and a note says what was cut and how to narrow the call. Keeps the
    list's type and ``is_error``. A reply whose size cannot be measured is
    withheld rather than risked: sending it could drop the connection.
    """
    if not isinstance(result, list):
        return result
    try:
        from okuro.mcp import reply_limit as rl

        sizes = [
            rl.encoded_size(block.text) if isinstance(getattr(block, "text", None), str)
            else len(block.model_dump_json())
            for block in result
        ]
        total = sum(sizes)
        if total <= rl.REPLY_CEILING_BYTES:
            return result
        budget = rl.REPLY_CEILING_BYTES - rl.NOTE_RESERVE_BYTES
        out = []
        for block, size in zip(result, sizes):
            if size <= budget:
                out.append(block)
                budget -= size
                continue
            text = getattr(block, "text", None)
            if isinstance(text, str) and budget > 2:
                out.append(block.model_copy(update={"text": rl.cut_to_encoded(text, budget)}))
            budget = 0
        out.append(TextContent(type="text", text=rl.ceiling_note(tool, total)))
        logger.warning("reply of %s cut: %d bytes encoded, ceiling %d", tool, total,
                       rl.REPLY_CEILING_BYTES)
        bounded = type(result)(out) if isinstance(result, ToolResult) else out
        if isinstance(result, ToolResult):
            bounded.is_error = result.is_error
        return bounded
    except Exception:  # noqa: BLE001
        logger.warning("reply size check failed for %s — reply withheld", tool)
        return _error("the tool's reply could not be size-checked and was withheld; "
                      "an oversized reply would drop the okuro connection")


async def _call_tool_impl_unredacted(name: str, arguments: dict) -> list[TextContent]:
    """Dispatch one tool call through the middleware chain.

    The current session id must already be set in the contextvar (by the
    transport layer) before this is called. Middleware reads it implicitly
    via ``get_session_state()``.

    Wave 3a — when the request is an inline-session HTTP MCP call (the
    contextvar ``current_inline_session_id`` is set), the dispatcher
    consults the tier-based approval gate BEFORE running the handler and
    stamps the resulting ``tool_invocations`` audit row with executed_at
    / result / error / cost_ms on completion. Direct stdio MCP (legacy
    CLI sessions) bypasses the gate entirely — the contextvar stays None.
    """
    _load_all()

    t0 = _time.time()
    ok = True
    inline_session_id = current_inline_session_id.get()
    provider_call_id = current_provider_call_id.get()
    invocation_id: str | None = None
    card_closed = False
    # Resolved once, at the top, for every inline session — the card shows
    # the tier, and the gate branch below reuses these rather than
    # resolving a second time (two resolutions is two answers waiting to
    # drift). Only the external-server tier override needs a value the
    # middleware has not produced yet, and it is applied where it is known.
    tier = "read"
    policy = "auto"
    merged_rules: dict[str, Any] = {}
    policy_overrides: dict[str, Any] = {}

    def _close_card(
        outcome: str, *, result: str | None = None, error: str | None = None,
        result_ids: list[str] | None = None,
    ) -> None:
        """Close THIS call's card exactly once, whatever the exit."""
        nonlocal card_closed
        if card_closed or not invocation_id:
            return
        card_closed = True
        _announce_call_done(
            invocation_id,
            inline_session_id,
            name,
            outcome,
            int((_time.time() - t0) * 1000),
            result,
            error,
            provider_call_id,
            result_ids,
        )

    try:
        if inline_session_id:
            import uuid as _uuid

            invocation_id = _uuid.uuid4().hex
            try:
                rule_overrides, policy_overrides = load_tier_overrides()
                merged_rules = merge_tier_rules(rule_overrides)
                tier, policy = resolve_tool_policy(
                    name,
                    arguments,
                    rule_overrides=merged_rules,
                    policy_overrides=policy_overrides,
                )
                # okuro's OWN tools in a CHAT run without a card, except the
                # irreversible / outward-facing ask-set (owner ruling
                # 2026-10-14, tool_tiers.chat_tool_policy). `name in _dispatch`
                # is what makes it okuro's: an external server's tool is not.
                if name in _dispatch and _session_is_chat(inline_session_id):
                    policy = chat_tool_policy(name, tier, policy)
                policy = apply_session_overrides(
                    name, policy, _session_approval_overrides(inline_session_id)
                )
            except Exception:  # noqa: BLE001 — a card label never blocks a call
                logger.warning("tier resolution for the card failed (tool=%s)", name)
            _announce_call_start(
                invocation_id, inline_session_id, name, arguments, tier, policy,
                provider_call_id,
            )

        # OUT OF SCOPE is refused before anything runs — a tool the session
        # was never listed (okuro.mcp.tool_scope) cannot be reached by a model
        # that remembers its name. The card says why.
        if inline_session_id:
            scope_allow = _tool_scope.session_allow(inline_session_id)
            if scope_allow is not None and not _tool_scope.allowed(name, scope_allow):
                ok = False
                detail = (
                    f"`{name}` is outside this chat's tool scope. The user can "
                    "widen it with the \"All okuro tools\" switch at the top of "
                    "the chat panel (or /tools all)."
                )
                _close_card("error", error=detail)
                return _text({"error": "tool_out_of_scope", "tool_name": name, "detail": detail})

        # AN ARGUMENT THE SCHEMA DOES NOT NAME is refused before anything runs
        # — middleware, approval gate, handler. A handler that splats
        # **arguments raised a raw TypeError on it; one that reads args.get()
        # dropped it silently (todo 373f7803). okuro's own tools only: an
        # outside server validates against its own schema.
        if name in _dispatch:
            refusal = unknown_argument_refusal(name, _schemas.get(name), arguments)
            if refusal:
                ok = False
                _close_card("error", error=refusal)
                return _error(refusal)

        allow, message = pre_tool_call(name, arguments)
        if not allow:
            ok = False
            # The refusal IS the outcome of this call. Before the card was
            # opened up here it was announced by nobody on okuro's side —
            # only the CLI adapter's own card carried it, and suppressing
            # that card without this would have made a refusal invisible.
            _close_card("error", error=message or f"Tool `{name}` rejected.")
            # A rejection is a failure to execute, so it carries isError too.
            # Without this the gate masks the isError fix entirely: any tool
            # called before bootstrap — including a NONEXISTENT one — is
            # rejected here first and reported as success, so a client still
            # cannot tell a typo'd tool name from a legitimate gate refusal.
            return _error(message or f"Tool `{name}` rejected by middleware.")

        # AN OUTSIDE SERVER'S TOOL IS DISPATCHED HERE AND NOWHERE ELSE, on
        # purpose. Everything below this line — the tier matrix, the approval
        # gate, the tool_invocations row, the tool_call_start/done events the
        # browser renders — is written against `name`, so a proxied tool
        # inherits all of it by being one more name in this function. Giving a
        # CLI its own mcpServers entry instead would have bypassed every one.
        external: Any = None
        if name in _dispatch:
            mod_key, handler = _dispatch[name]
            # keyring_get needs no session-type switch here: its handler
            # answers {name, exists, updated_at, usage} and never a value, for
            # EVERY session (okuro.keyring.refs — secrets by name, 2e01d825).
        else:
            try:
                external = _external.resolve(name)
            except _external.ExternalRefusal as refusal:
                ok = False
                _close_card("error", error=f"{refusal.code}: {refusal.detail}")
                return _text({
                    "error": refusal.code,
                    "detail": refusal.detail,
                    "tool_name": name,
                })
            if external is None:
                ok = False
                _close_card("error", error=f"Unknown tool: {name}")
                return _error(f"Unknown tool: {name}")
            # The per-session switch is enforced on the CALL as well as on the
            # listing: a model that remembers a name from before the user
            # turned the server off must not still reach it.
            if inline_session_id and external.server.name in _external.session_disabled_servers(
                inline_session_id
            ):
                ok = False
                _close_card(
                    "error",
                    error=(
                        f"the external MCP server {external.server.name!r} is "
                        "switched off for this conversation"
                    ),
                )
                return _text({
                    "error": "tool_surface_disabled",
                    "detail": (
                        f"the external MCP server {external.server.name!r} is "
                        "switched off for this conversation"
                    ),
                    "tool_name": name,
                    "mcp_server": external.server.name,
                })
            mod_key, handler = f"external:{external.server.name}", _external.call_external_tool

        # Tier-based approval gate (inline sessions only).
        # SKIP for agentic sessions — there is no human at the gate for
        # orchestrator subagents; consulting it would deadlock every
        # write-tier MCP call. Set at session-creation time via
        # `registry.create(is_agentic=True)`. Audit 2026-05-29 identified
        # this as the root cause of ~all 20 task failures: every
        # artifact_write / log_progress / session_report from a subagent
        # waited 300s for human approval that never came.
        if inline_session_id and not _session_is_agentic(inline_session_id):
            # ``tier`` / ``policy`` / ``merged_rules`` / ``policy_overrides``
            # were resolved at the top of this function (the card needed
            # them). Only the external-server override is added here — it
            # depends on ``external``, which the middleware pass above
            # resolves.
            #
            # A server may declare the tier its own tools sit at (default
            # `write`, so the gate asks). An EXACT-name entry in the user's
            # tool_tiers.yaml still wins — that is the documented precedence
            # and the only way to pin one outside tool differently.
            if external is not None and name not in merged_rules:
                from okuro.sense.tool_tiers import TIERS, default_policy_for_tier

                if external.server.tier in TIERS:
                    tier = external.server.tier
                    policy = policy_overrides.get(tier, default_policy_for_tier(tier))
                    # The per-SESSION layer (sessions_inline.approval_overrides)
                    # sits ON TOP of the server's tier, same precedence as for
                    # okuro's own tools: named tools lifted or tightened for
                    # this session only, and an `@ask` fallback that turns every
                    # remaining ask into a deny when nobody is at the gate.
                    # Never lifts a deny — see tool_tiers.
                    policy = apply_session_overrides(
                        name, policy, _session_approval_overrides(inline_session_id)
                    )
            decision = await _approval_gate.get_gate().consult(
                session_id=inline_session_id,
                tool_name=name,
                args=arguments,
                tier=tier,
                policy=policy,
                invocation_id=invocation_id,
            )
            invocation_id = decision.invocation_id
            if not decision.allow:
                ok = False
                # ``denied`` and ``timeout`` are the card's own vocabulary
                # (types/inline.ts) — passed through rather than flattened
                # so a timeout still reads as a timeout.
                _close_card(
                    decision.status,
                    error=f"approval_{decision.status}",
                )
                return _text(
                    {
                        "error": "approval_denied",
                        "detail": declined_detail(name, decision.status),
                        "invocation_id": decision.invocation_id,
                        "tool_name": name,
                        "tier": tier,
                        "policy": policy,
                        "status": decision.status,
                    }
                )
            # Edited args take precedence when the user approved with edits.
            arguments = decision.args
        elif inline_session_id:
            # Theme I — agentic sessions skip the gate (correct, per
            # migration 053) but STILL need a tool_invocations audit row
            # so observability stays intact. Without this INSERT the
            # audit table froze at the pre-spawn count for the duration
            # of every subagent run, gate-bypass regressions stayed
            # invisible (no row → no anomaly detectable), and the
            # approval UI's "what is this agent doing?" view went
            # silent. approval_status='agentic_auto' (migration 054
            # extends the CHECK constraint) keeps the auto-vs-bypass
            # distinction explicit for downstream filters. The row is
            # stamped with executed_at / result / cost_ms below — same
            # code path the consult flow uses, just minted up-front
            # with no human-approval round-trip.
            #
            # The id is the one minted at the top of this function, so the
            # audit row, the card opened before the middleware and the card
            # closed after the handler are all one identity. An agentic
            # session used to mint a SECOND id here, which is why its
            # `tool_call_done` referred to a start that never existed and
            # the browser's reducer dropped it.
            try:
                record_invocation(
                    invocation_id=invocation_id,
                    session_id=inline_session_id,
                    tool_name=name,
                    args=arguments,
                    approval_status="agentic_auto",
                    approved_at=None,
                    executed_at=None,
                    result=None,
                    error=None,
                    cost_ms=None,
                )
            except Exception as _exc:  # noqa: BLE001 — observability never blocks
                logger.warning(
                    "agentic_auto invocation INSERT failed (session=%s "
                    "tool=%s): %r — proceeding with handler",
                    inline_session_id, name, _exc,
                )
                # The LEDGER lost this call; the CARD must not. The id
                # stays so the stream still closes it — the later
                # update_invocation simply matches no row, exactly the
                # empty ledger this branch already produced.

        # NO SECRET VALUE INTO A STORE OR OUT OF THE MACHINE: an okuro tool
        # that is not tier `read` gets its string arguments redacted before
        # its handler runs (okuro.keyring.write_seam; keyring tools exempt).
        # After the gate, so an edited approval is what gets redacted.
        if external is None:
            from okuro.keyring.write_seam import redact_tool_write_args

            arguments = redact_tool_write_args(name, arguments)

        try:
            # THE HANDLER DOES NOT GET TO HOLD THE SERVING LOOP. Nearly every
            # tool body is synchronous work inside an ``async def``, so it
            # never yields and the connection answers nothing else until it
            # returns — measured 45m32s for one prism_deck_author, against a
            # 1800s host silence timeout, which killed the whole session's
            # tool surface. See okuro.mcp._offload for the numbers and for
            # why a fresh loop per call rather than one shared worker loop.
            if name in SERVING_LOOP_TOOLS:
                result = await handler(name, arguments)
            else:
                result = await run_handler_off_loop(handler, name, arguments)
        except Exception as e:
            ok = False
            logger.exception("Tool %s (module %s) failed", name, mod_key)
            if invocation_id:
                latency = int((_time.time() - t0) * 1000)
                update_invocation(
                    invocation_id=invocation_id,
                    executed_at=_iso_now(),
                    error=str(e),
                    cost_ms=latency,
                )
            _close_card("error", error=str(e))
            return _error(f"Error: {e}")

        if invocation_id:
            latency = int((_time.time() - t0) * 1000)
            body = result[0].text if result and result[0].text else None
            # TWO CAPS, BECAUSE THE TWO READERS WANT DIFFERENT THINGS.
            #
            # The audit row is a ledger: 2,000 characters is enough to tell what
            # a call returned when you are reading history, and the column is
            # written for every call the install ever makes.
            #
            # The EVENT is rendered. The card parses it — a web_search result
            # becomes sources and links, an image result becomes an image — and
            # a JSON object cut at 2,000 characters parses as nothing, so the
            # browser printed a fragment of raw JSON instead. One session's
            # transcript is a bounded thing; give it room to arrive whole.
            preview = body[:2000] if body else None
            event_result = body[:_EVENT_RESULT_CHARS] if body else None
            update_invocation(
                invocation_id=invocation_id,
                executed_at=_iso_now(),
                result=preview,
                cost_ms=latency,
            )
            # The AUDIT ROW was the only record of a finished call; the event
            # stream heard the start and never the end, so the browser's card
            # stayed "Running" forever and the tool's RESULT never reached it.
            # Emitted here, beside the row, so the two records cannot drift.
            # Cut: the ids it names still reach the page (_EVENT_RESULT_IDS).
            cut_ids = _result_ids(body) if body and len(body) > _EVENT_RESULT_CHARS else None
            _close_card("auto", result=event_result, result_ids=cut_ids or None)

        # An empty result must say WHY it is empty, before anything else
        # wraps it. Four recorded sessions read a bare `[]` as evidence of
        # absence when it meant "wrong id namespace", "not instrumented on
        # this transport" or "a post-scan filter discarded everything" — see
        # sense/empty_reason.py for each. Keyed on the SHAPE of the payload,
        # not on a list of tool names, so a new list-returning tool inherits
        # the explanation instead of re-opening the hole; tools with a
        # specific answer register an explainer, the rest get the generic one.
        #
        # Sits ahead of the compliance wrapper so the two compose: the
        # annotation lands inside the payload, the warning around it.
        #
        # Both are skipped for a PASSTHROUGH tool: its payload is another
        # tool's result, which already came through here and already carries
        # both. See PASSTHROUGH_TOOLS.
        passthrough = name in PASSTHROUGH_TOOLS

        if result and result[0].text and not passthrough:
            trailing = list(result[1:])
            try:
                import json
                from okuro.sense.empty_reason import annotate_empty, is_empty_payload
                data = json.loads(result[0].text)
                if is_empty_payload(data):
                    result = [
                        *_text(annotate_empty(name, arguments, data)),
                        *trailing,
                    ]
            except (json.JSONDecodeError, ValueError):
                pass  # non-JSON payloads carry their own prose already
            except Exception:  # noqa: BLE001 — a diagnostic never breaks dispatch
                logger.warning("empty_reason annotation failed for %s", name)

        if message and result and not passthrough:
            if result and result[0].text:
                # The warning attaches to the FIRST block, and every block
                # after it is carried through untouched. Both branches used to
                # rebuild `result` from result[0] alone, so any tool returning
                # more than one content block had the rest silently deleted —
                # but only when a compliance message happened to be active, so
                # unit tests (which never see this wrapper) stayed green.
                #
                # Found live 2026-08-04: cortex's worktree disclosure block
                # vanished between the handler and the client. Keyed on the
                # SHAPE, not on a tool name, for the same reason the array
                # branch of _prepend_warning is — a new multi-block tool must
                # not silently re-open the hole.
                trailing = list(result[1:])
                try:
                    import json
                    data = json.loads(result[0].text)
                    data = _prepend_warning(data, message)
                    result = [*_text(data), *trailing]
                except (json.JSONDecodeError, ValueError):
                    result = [
                        TextContent(
                            type="text",
                            text=f"{message}\n\n---\n\n{result[0].text}",
                        ),
                        *trailing,
                    ]

        return result

    except Exception as e:
        ok = False
        logger.exception("Dispatch failed for tool %s", name)
        _close_card("error", error=str(e))
        return _error(f"Error: {e}")
    finally:
        # A card opened here is closed here, on every exit — including one
        # nobody wrote a branch for. Idempotent, so the ordinary paths above
        # have already had their say and this changes nothing for them.
        _close_card("error", error="the call ended without reporting an outcome")
        latency = int((_time.time() - t0) * 1000)
        post_tool_call(name, arguments, latency_ms=latency, ok=ok)


def build_mcp_server() -> Server:
    """Build an MCP Server instance wired up to the shared dispatch table.

    Returns a fresh Server every call. Each transport should own one.
    """
    server: Server = Server("okuro")

    # Snapshot boot-time code content so the freshness gate decides on content
    # (loaded vs disk), not on "any commit after boot". Idempotent + best-effort;
    # if it does not run, detect_code_drift falls back to the date-based proxy.
    try:
        from okuro.system.code_version import prime_baseline
        prime_baseline()
    except Exception:  # noqa: BLE001 — never block server construction
        pass

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return await list_tools_impl()

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict):
        # Per-call session identity — the fix that makes the HTTP transport
        # safe for concurrent sessions. The transport's Starlette middleware
        # sets current_session_id on the REQUEST task, but StreamableHTTP runs
        # each session's tool handler in a separate long-lived task the
        # contextvar never reaches, so without this every HTTP session collapses
        # to the module-level "stdio" state dict (proven: session B rode session
        # A's bootstrap). The low-level Server sets request_ctx in THIS task
        # around the handler and its .request carries the mcp-session-id header,
        # so read it here — the one context that actually reaches call_tool_impl.
        # Stdio has no request → sid stays None → the "stdio" default is correct.
        _sid_tok = None
        _bound_tok = None
        _relay_reset = None
        _pcid_tok = current_provider_call_id.set(
            provider_call_id_from_meta(getattr(server.request_context, "meta", None))
            if _has_request_context(server) else None
        )

        # THE RELAY (/mcp/relay, stateless). Its identity is not optional and
        # its failure is not swallowed: the "never fail a call over session
        # plumbing" fallback below lands on the process-wide "stdio" dict, which
        # under the daemon is shared by every relay client — so a relay call
        # that cannot say whose it is gets refused, in a sentence, instead.
        _req = (
            getattr(server.request_context, "request", None)
            if _has_request_context(server) else None
        )
        if is_relay_request(_req):
            try:
                _relay_reset = bind_relay_identity(parse_relay_headers(_req.headers))
            except RelayRefusal as refusal:
                current_provider_call_id.reset(_pcid_tok)
                logger.warning("relay call to %s refused: %s", name, refusal.code)
                return CallToolResult(
                    content=[TextContent(type="text", text=refusal.sentence)],
                    isError=True,
                )
            except Exception:  # noqa: BLE001 — fail CLOSED, never onto "stdio"
                current_provider_call_id.reset(_pcid_tok)
                logger.exception("relay identity binding failed for %s", name)
                return CallToolResult(
                    content=[TextContent(
                        type="text",
                        text="The okuro relay could not bind this call to its "
                             "session and refused it rather than run it as "
                             "another session. Retry the call; if it repeats, "
                             "the daemon log names the cause.",
                    )],
                    isError=True,
                )

        try:
            from okuro.sense.session_state import (
                current_session_id,
                state_key_for_call,
                transport_bound_session,
            )
            req = getattr(server.request_context, "request", None)
            sid = req.headers.get("mcp-session-id") if req is not None else None
            if _relay_reset is not None:
                # Bound above. A stateless request carries no mcp-session-id,
                # and must not be re-keyed by one if a client sent it anyway.
                sid = None
            if sid:
                # Key on the bearer-verified AGENT when the inline mount
                # authenticated one, not on the transport session: a client
                # reconnect mints a new mcp-session-id for the same agent and
                # would otherwise land on an empty, un-bootstrapped dict.
                _sid_tok = current_session_id.set(
                    state_key_for_call(sid, current_inline_session_id.get())
                )
                # Declare it BOUND, or pre_tool_call's adopt_caller_identity
                # immediately overwrites what we just set with the local hook
                # file's contents — reproduced: an HTTP session id becomes
                # "stdio" (empty file) or "agent:<whoever wrote last>", and
                # every concurrent session shares one state dict again.
                _bound_tok = transport_bound_session.set(True)
            # ATTRIBUTION FALLBACK (class fix): stamp the session with the MCP
            # client's handshake name so a client that never bootstraps is still
            # identifiable in telemetry and every DB row it writes. Bootstrap wins.
            try:
                _sess = getattr(server.request_context, "session", None)
                _cinfo = getattr(getattr(_sess, "client_params", None), "clientInfo", None)
                _cname = getattr(_cinfo, "name", None)
                if _cname:
                    from okuro.sense.session_state import note_client_name
                    note_client_name(_cname)
            except Exception:  # noqa: BLE001 — never fail a call over attribution
                pass
        except Exception:  # noqa: BLE001 — never fail a call over session plumbing
            pass

        try:
            # A long call must not look like a dead server. The heartbeat is
            # a coroutine on the serving loop, so it is only schedulable now
            # that the handler runs off it — see okuro.mcp._offload. It lives
            # HERE rather than in call_tool_impl because a progressToken is a
            # transport fact: the in-process callers of call_tool_impl have no
            # MCP request to carry one.
            async with progress_heartbeat(server, name):
                result = await call_tool_impl(name, arguments)
            # Translate the in-process error flag into a real protocol-level
            # failure. Doing it HERE keeps call_tool_impl's return type
            # homogeneous for every Python caller while still giving clients,
            # retry logic and telemetry an honest isError to key off.
            if getattr(result, "is_error", False):
                return CallToolResult(content=list(result), isError=True)
            return result
        finally:
            current_provider_call_id.reset(_pcid_tok)
            if _sid_tok is not None:
                current_session_id.reset(_sid_tok)
            if _bound_tok is not None:
                transport_bound_session.reset(_bound_tok)
            if _relay_reset is not None:
                _relay_reset()

    return server


def _has_request_context(server: Server) -> bool:
    """``server.request_context`` raises LookupError outside a request."""
    try:
        server.request_context  # noqa: B018
    except LookupError:
        return False
    return True
