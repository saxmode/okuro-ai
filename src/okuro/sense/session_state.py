# SPDX-License-Identifier: Apache-2.0
"""Per-session MCP state, keyed by session id.

Every module that tracks compliance (bootstrap called, tools used, flags set,
etc.) MUST get its state dict from here — no private copies.

Enforced by tests/sense/test_session_state.py which greps the codebase for
duplicate `_state = {` / `_session_state = {` literals.

Transport is not identity
-------------------------
One transport can carry several agents in sequence. Under stdio MCP the
server is a child of the client process, so a nested agent the client spawns
in-process reuses the parent's connection and therefore the "stdio" dict.
Keying compliance purely on the transport made those agents share one
counter; ``_rotate_for_new_agent`` re-keys on the bootstrap that mints a new
telemetry session id, which is the only agent-level boundary okuro can
observe without knowing which provider spawned what.

HTTP transport wiring
---------------------
Under HTTP MCP, a single long-running daemon serves many clients. The
transport middleware sets ``current_session_id`` (a contextvar) from the
``Mcp-Session-Id`` header; every compliance lookup in this request's call
chain then sees the right per-client dict automatically without threading
the id through every signature.

The module-level ``_state`` dict IS the "stdio" session's state. Code that
imported it before the HTTP rework (and tests that grep for its literal) keep
working; new HTTP sessions get sibling dicts registered in ``_sessions``.

Relay sessions outlive the process
----------------------------------
A relay session (``relay:<sid>``, served by ``/mcp/relay`` on okuro-daemon)
outlives every daemon restart, and the daemon restarts on each deploy. So the
keys a gate decides on are DURABLE (:data:`DURABLE_KEYS`): they are written to
``mcp_relay_sessions`` when they change and loaded back on a cache miss. Caches
and per-call counters are EPHEMERAL (:data:`EPHEMERAL_KEYS`) and start fresh.
Every key the dict can hold is declared in exactly one of the two sets —
tests/sense/test_relay_state.py fails on an undeclared one. An ``inline:`` key
(an orchestrator subagent or chat behind a bearer) is durable the same way: the
daemon restarts on every deploy while those agents keep running. stdio and
``/mcp`` keys never touch the table.
"""

import json
import os
import re
import threading
import time as _time
from contextvars import ContextVar

from okuro.sense.providers._instruction_ledger import KNOWN_AGENT_LABELS


# The active session id for the current request. Stdio callers never touch it
# and get the "stdio" default. HTTP callers set it from the MCP header.
current_session_id: ContextVar[str] = ContextVar(
    "okuro_session_id", default="stdio"
)

#: True when the TRANSPORT bound ``current_session_id`` for this call — set by
#: the MCP server factory from the ``mcp-session-id`` header, reset after.
#:
#: WHAT IT PROTECTS. ``adopt_caller_identity`` overwrites ``current_session_id``
#: from a file in the real HOME. That is correct under stdio, where one
#: connection carries the parent and every nested agent and the file is the only
#: signal separating them. Under HTTP it was wrong and measured wrong: the
#: transport had already bound the authenticated per-session id, and adoption
#: replaced it with whatever the LOCAL CLI's hook last wrote — "stdio" for an
#: empty file. Every concurrent HTTP session then shared one state dict, which
#: is precisely the collapse the per-call header binding was written to fix
#: (session B riding session A's bootstrap).
#:
#: A value-shape heuristic cannot separate the two cases: after one stdio
#: adoption the contextvar holds ``agent:<id>``, which is indistinguishable from
#: a transport-bound id by inspection, and skipping adoption there would break
#: the nested-agent isolation adoption exists for. So the transport says so
#: explicitly instead.
transport_bound_session: ContextVar[bool] = ContextVar(
    "okuro_transport_bound_session", default=False
)

#: Key prefix of a relay session — one client session behind the stdio shim,
#: served by ``/mcp/relay`` on okuro-daemon. See :func:`relay_state_key`.
RELAY_KEY_PREFIX = "relay:"

#: The relay session's BASE key for this call (``relay:<sid>``), or None.
#:
#: Set by the relay transport (okuro.mcp.relay_identity) instead of
#: ``transport_bound_session``, because a relay session is the stdio case moved
#: into a shared process: one connection still carries the top-level agent AND
#: its nested agents, so caller adoption must still run. What changes is the
#: base it adopts onto. Under stdio the base is the process-wide "stdio" dict;
#: under the relay that same key would be shared by EVERY client session the
#: daemon serves, so an empty hook file must keep ``relay:<sid>`` and a nested
#: agent becomes ``relay:<sid>/agent:<id>``.
relay_base_session: ContextVar["str | None"] = ContextVar(
    "okuro_relay_base_session", default=None
)

#: The relay protocol the calling shim stated for this call, or None outside a
#: relay call. Bound beside ``relay_base_session``; recorded on the session's
#: row so a later reader knows which shim wrote it.
relay_protocol: ContextVar["int | None"] = ContextVar(
    "okuro_relay_protocol", default=None
)

#: The pid of the client process behind this relay call (the shim's parent,
#: header X-Okuro-Relay-Client-Pid), or None — outside a relay call, or from a
#: shim that does not send it. A liveness hint for the chat's agent row
#: (okuro.sense.agents.caller_identity), never part of any key.
relay_client_pid: ContextVar["int | None"] = ContextVar(
    "okuro_relay_client_pid", default=None
)


def relay_state_key(relay_session: str) -> str:
    """The state-dict key for one relay client session."""
    return f"{RELAY_KEY_PREFIX}{relay_session}"


#: Where the provider hook publishes the calling agent's id. Overridable so the
#: test suite can be HERMETIC with respect to it.
#:
#: Why this seam exists: ``adopt_caller_identity`` reads a file in the real
#: HOME, and ``pre_tool_call`` calls it FIRST, before reading any state. The
#: suite sandboxes ``OKURO_HOME`` and did not sandbox this, so the result of a
#: test run depended on whether any okuro-hooked agent had recently made an MCP
#: call on the same machine. Measured: flipping only this file, with no ordering
#: change at all, flips 9 tests across test_middleware, test_per_turn_rule_prefix,
#: test_session_state, test_subagent_policy — and two full-suite runs at
#: effectively the same commit differed by 13 failures. A suite that reads live
#: host state is not a gate; it is a coin flip that usually lands the same way.
#:
#: SCOPE, stated because getting this wrong is silent: the WRITER is the
#: provider hook (Claude Code's ``check-agent-bootstrap.py``), which lives
#: outside this repo and hardcodes the default directory. So this is a TEST
#: seam. Pointing it somewhere else in production redirects the reader without
#: moving the writer, which costs ISOLATION, never correctness — the same
#: degradation ``adopt_caller_identity`` already documents for a missing or
#: unreadable file, because the value only ever SELECTS a state dict and never
#: grants anything.
AGENT_STATE_DIR_ENV = "OKURO_AGENT_STATE_DIR"
_DEFAULT_AGENT_STATE_DIR = "~/.cache/okuro-agent-bootstrap"


def agent_state_dir() -> str:
    """Directory the provider hook publishes caller identity into."""
    return os.path.expanduser(
        os.environ.get(AGENT_STATE_DIR_ENV) or _DEFAULT_AGENT_STATE_DIR
    )


#: The variable Claude Code exports to the processes it starts, naming the
#: CLIENT session — the same value its hook payload carries as ``session_id``
#: (measured 2026-10-19: the relay sid of a live session is its transcript's
#: ``sessionId``) and the relay shim sends as the relay session.
CLIENT_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"

#: The OTHER CLIs okuro installs itself into. Every descendant of a Claude Code
#: session inherits :data:`CLIENT_SESSION_ENV`, so a stdio okuro server whose
#: ``OKURO_PROVIDER`` is one of these (an `agy` or `codex` run from Claude's
#: Bash tool) holds its Claude ANCESTOR's id, and keying the hook slots by it
#: hands that session's caller identity and cortex marker to the nested CLI.
#: The relay shim applies the same rule to the relay session
#: (okuro.mcp.relay.NON_CLAUDE_CLIENTS, pinned equal; todo d79f7b0c).
NON_CLAUDE_CLIENTS: frozenset[str] = KNOWN_AGENT_LABELS - {"claude-code"}

#: The shape a client session id must have to name a file — the relay's own
#: rule (relay_identity._SESSION_RE), applied identically by the hooks.
_CLIENT_SESSION_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")

#: The shape an agent id must have to be adopted or keyed — :func:`adopt_caller_identity`'s rule, and the hooks'.
_AGENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def client_session_id() -> "str | None":
    """The CLIENT session this call belongs to, as the provider hook names it.

    THE KEY OF EVERY HOOK SLOT. ``.current`` and ``cortex-used.*`` used to sit
    in one directory under keys every session shares (the bare ``.current``,
    ``cortex-used.stdio``), so one session's state decided another's: one
    session's cortex call unlocked grep for all of them, and under the relay
    one session's nested agent id was adopted by another session's call.
    Keying both by the client session id ends that, on both transports:

    * the session the provider hook's payload named for THIS call, from the
      call's own slot (:func:`_call_slot`) — the client's own word, so the hook
      and the server key by the same value on every transport. Everything below
      is a value some process CAPTURED, and the client's id can change under
      it: Claude Code's ``/clear`` mints a new session id inside the same
      process and never restarts its MCP children, so a shim kept its start-time
      id for days while every hook payload carried the new one. Measured
      2026-11-28: shim ``a014d6af…`` (started Nov 25), payloads ``7c93d48a…``,
      transcript ``derived-from … via clear``; every grep stayed refused after
      cortex (todo 170f6940);
    * relay call — the relay session the shim stated (``relay:<sid>``);
    * stdio call — :data:`CLIENT_SESSION_ENV` from this process's environment,
      which under stdio IS the client's — unless ``OKURO_PROVIDER`` is one of
      :data:`NON_CLAUDE_CLIENTS`, whose copy of the variable was inherited
      from a Claude Code ancestor: None, as below;
    * any other transport-bound call (``/mcp``, ``/mcp/v1``), or a client that
      names no session — None: the legacy shared slots, today's behaviour.
    """
    hooked = _call_client_session()
    if hooked:
        return hooked
    base = relay_base_session.get()
    if base:
        return base[len(RELAY_KEY_PREFIX):]
    if transport_bound_session.get():
        return None
    from okuro.sense.work_identity import caller_env

    if (caller_env("OKURO_PROVIDER") or "").strip() in NON_CLAUDE_CLIENTS:
        return None
    raw = (os.environ.get(CLIENT_SESSION_ENV) or "").strip()
    return raw if _CLIENT_SESSION_RE.fullmatch(raw) else None


def caller_identity_path() -> str:
    """The file :func:`adopt_caller_identity` reads. Resolved per call, never
    cached at import, so a test may redirect it after this module is loaded.

    ``.current.<sid>`` when the client session is known — the slot the provider
    hook writes for exactly that session — else the legacy shared ``.current``.
    A known session never falls back to the shared file: that file names
    whichever session's agent called last, which is the cross-session adoption
    this slot exists to end. A missing slot means the top-level session.
    """
    sid = client_session_id()
    name = f".current.{sid}" if sid else ".current"
    return os.path.join(agent_state_dir(), name)


def hook_state_key(session_key: "str | None" = None) -> str:
    """The key a provider hook knows this session by.

    The hook sees only its payload: the client ``session_id`` and, for a nested
    agent, its ``agent_id``. So the key has ONE shape on both transports —
    ``relay:<sid>`` and ``relay:<sid>/agent:<id>`` — and the hook needs one rule
    whatever transport the server runs on. The shape is the relay's own key,
    reused for an in-process session on purpose. With no client session known,
    the session key is returned as it is (``stdio``, ``agent:<id>``, …).

    THE ONE KEY RULE. For the call being served, when its hook published the
    payload's session (:func:`_call_slot`), the key is built from the hook's
    own two words — that session and that agent — and nothing the server
    holds: not the relay session the shim was started with, not the state
    key's base. The reader (``_gate_contract.CORTEX_SEQUENCE_SRC``) builds the
    same key from the same payload, so writer and reader cannot disagree. The
    STATE key (:data:`current_session_id`) is not touched: which okuro session
    a call belongs to stays the relay session's, durable rows included.
    """
    if session_key is None:
        slot = _call_slot()
        if slot is not None and slot[1]:
            agent, sid = slot
            base = relay_state_key(sid)
            return f"{base}/agent:{agent}" if agent and _AGENT_ID_RE.fullmatch(agent) else base
    key = session_key or current_session_id.get() or "stdio"
    if key.startswith(RELAY_KEY_PREFIX):
        return key
    if key == "stdio" or key.startswith("agent:"):
        sid = client_session_id()
        if sid:
            base = relay_state_key(sid)
            return base if key == "stdio" else f"{base}/{key}"
    return key


#: Longest hook marker name. Longer keys keep a readable prefix plus a hash.
_HOOK_NAME_MAX = 80


def hook_marker_name(key: str) -> str:
    """A filename for ``key``, shared rule with the provider hooks.

    Filename-safe characters only. A key longer than 80 characters keeps its
    first 63 and a 16-hex sha256 of the WHOLE key: the old rule cut at 80, and a
    nested relay key (``relay_<36-char uuid>_agent_<34-char id>`` is 85 long)
    lost the end of its agent id, so two agents sharing a prefix collided and
    the hook, which never cut, looked for a different name. Keys of 80 or less
    are unchanged, so existing marker names stay valid. The hooks re-derive
    this inline (_gate_contract.CORTEX_SEQUENCE_SRC); a test runs both ends.
    """
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in key)
    if len(safe) <= _HOOK_NAME_MAX:
        return safe
    import hashlib

    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"{safe[:_HOOK_NAME_MAX - 17]}_{digest}"


# Module-level canonical dict — the "stdio" session. Historical name preserved
# so external importers and the test_session_state grep guard keep working.
_state: dict = {
    "bootstrapped": False,
    "session_id": None,
    "provider": "unknown",
    # MCP handshake name (clientInfo.name), the provider FALLBACK when a
    # client never bootstraps. See note_client_name + telemetry._my_provider.
    "client_name": None,
    "task_hint": "",
    "project": None,
    "tool_calls": 0,
    "memory_written": False,
    "progress_logged": False,
    "cortex_used": False,
    # Set when read_memory SUCCEEDS. Gates the consult-before-claim refusal in
    # mcp_middleware: a session may not persist a claim about the system until
    # it has asked the brain in this session.
    #
    # Only read_memory sets it. NOT bootstrap: bootstrap surfaces a generic
    # top-N against a task hint, and the failure this gate exists for happened
    # WITH bootstrap having run — the correcting memory existed, was indexed,
    # and was never queried. NOT cortex_*: cortex returns CODE, and the whole
    # point of the P0 requirement is that a line of code may be a fallback,
    # dead, or overridden upstream, so only the brain or the runtime knows
    # which.
    "memory_consulted": False,
    "session_reported": False,
    # Stream A telemetry — set when a write_role_handover call succeeds.
    # Surfaces in compliance_scorecard alongside memory_written /
    # progress_logged. R4 (atomic switch): same PR as the dispatcher
    # cutover so the switch produces signal from day one.
    "handover_written": False,
    # Stream C telemetry — set when delivery_send produces a successful
    # row. Telemetry-only; not a hard requirement (most subagents don't
    # have a recipient).
    "delivery_sent": False,
    # Set when artifact_write succeeds. Consumed by the session-end mandate
    # so a session that already shipped its deliverable is not told to ship
    # one again — and one that has not is reminded by name.
    "artifact_written": False,
    # The project slug whose bootstrap HALF this session still owes. Set by
    # mark_bootstrapped when the core bootstrap resolved a project; cleared by
    # mark_project_half_fetched. While it is set, mcp_middleware refuses every
    # tool outside a small allow-list.
    #
    # WHY A GATE AND NOT A SUGGESTION. Measured over 1,383 sessions: cortex is
    # instructed on every surface okuro emits, and was used in 194. The gated
    # bootstrap, instructed in the same places, was called in 845 over the same
    # corpus. Instruction is not a delivery mechanism;
    # the refusal is. Splitting the packet without gating the second half would
    # have deleted the project context from the session rather than moved it.
    #
    # None when the hint resolved to no project — there is nothing to fetch, so
    # there is nothing to hold.
    "project_half_pending": None,
    # Telemetry-only evidence of a shared transport: the session id that
    # occupied this dict before the current agent bootstrapped over it.
    # None for a root session. See `_rotate_for_new_agent`.
    "predecessor_session_id": None,
    "start_time": _time.time(),
    "compliance_gaps": [],
    "cortex_nudged": False,
    # How many times the strict-freshness gate has refused this session.
    # Surfaced in the refusal message so a repeated refusal reads
    # differently from the first one. UNPROVEN: the A/B that validated the
    # rest of that message could not isolate the counter's effect — every
    # single-shot scenario has to state the refusal history, which hands
    # the control arm the same information. Kept on judgement, not
    # evidence; drop it if it ever costs anything.
    "stale_refusals": 0,
    # Counter consumed by the rule-prefix throttle in mcp_middleware.
    # The prefix anchors agent attention at session start; after the
    # cap is reached, the prefix only fires when an episodic compliance
    # nudge also fires (so re-anchoring rides the corrective signal
    # rather than tagging every routine tool call).
    "prefix_emit_count": 0,
    # The subagent contract at okuro's own seams (contract_seams). Set by
    # bootstrap when it took a brief or okuro dispatched the session; the
    # closeout block check reads the brief's KIND and UNITS from here.
    "subagent": False,
    "brief_kind": None,
    "brief_units": [],
}


# session_id -> state dict. "stdio" aliases the module-level `_state` above.
_sessions: dict[str, dict] = {"stdio": _state}


def _new_state() -> dict:
    """Fresh state dict for a newly-seen session id."""
    return {
        "bootstrapped": False,
        "session_id": None,
        "provider": "unknown",
    # MCP handshake name (clientInfo.name), the provider FALLBACK when a
    # client never bootstraps. See note_client_name + telemetry._my_provider.
    "client_name": None,
        "task_hint": "",
        "project": None,
        "tool_calls": 0,
        "memory_written": False,
        "progress_logged": False,
        "cortex_used": False,
        "memory_consulted": False,
        "session_reported": False,
        "handover_written": False,
        "delivery_sent": False,
        "artifact_written": False,
        "project_half_pending": None,
        "predecessor_session_id": None,
        "start_time": _time.time(),
        "compliance_gaps": [],
        "cortex_nudged": False,
        "stale_refusals": 0,
        "prefix_emit_count": 0,
        "_behavioral_pool": None,
        "_per_turn_rule_prefix": None,
        "subagent": False,
        "brief_kind": None,
        "brief_units": [],
    }


_STR_OR_NONE = (str, type(None))

#: State keys that survive a restart of the process serving a relay session,
#: each with the value types a stored row may give it (anything else is ignored
#: on load). THE RULE: a key is durable when losing it changes what a gate
#: refuses, what the session is told it still owes, or which session a row is
#: filed under. All of them change a few times per session, so writing on
#: change costs a few writes per session, not one per call.
DURABLE_KEYS: dict[str, tuple[type, ...]] = {
    # Who the session is. A8 reads `bootstrapped`; telemetry and session_report
    # file every row under `session_id`; bootstrap_project defaults its slug and
    # hint from `project` / `task_hint`.
    "bootstrapped": (bool,),
    "session_id": _STR_OR_NONE,
    "provider": (str,),
    "task_hint": (str,),
    "project": _STR_OR_NONE,
    "predecessor_session_id": _STR_OR_NONE,
    "start_time": (int, float),
    # Gates the agent clears by calling something (mcp_middleware._GATE_CLEARED_BY).
    "project_half_pending": _STR_OR_NONE,
    "assigned_role_fetched": (bool,),
    "memory_consulted": (bool,),
    # What the session has delivered — the session-end mandate reads these, so
    # losing one re-asks for work already done.
    "memory_written": (bool,),
    "progress_logged": (bool,),
    "session_reported": (bool,),
    "handover_written": (bool,),
    "delivery_sent": (bool,),
    "artifact_written": (bool,),
    # Once-per-session flags.
    "cortex_used": (bool,),
    "cortex_nudged": (bool,),
    # The subagent contract (contract_seams): session_closeout refuses a
    # subagent session without a valid closeout block, so losing these changes
    # what is refused.
    "subagent": (bool,),
    "brief_kind": _STR_OR_NONE,
    "brief_units": (list,),
}

#: State keys that start fresh after a restart. THE RULE: caches of what the
#: brain can answer again, and counters that change on every call — persisting
#: those would be one write per tool call, which is the cost this split avoids.
EPHEMERAL_KEYS: frozenset[str] = frozenset({
    "tool_calls",             # +1 on every call; usage.jsonl is the record
    "compliance_gaps",        # recomputed by nudges on every call
    "stale_refusals",         # refusal tally; the restart heals what it counts
    "prefix_emit_count",      # rule-prefix throttle; re-anchoring is harmless
    "_behavioral_pool",       # cache of rules read from the brain
    "_per_turn_rule_prefix",  # cache of the rendered prefix
    "rehydrated_calls",       # diagnostic of the inline rebuild
    "client_name",            # re-stamped from the transport's MCP handshake on every call
    "_end_checked_at",        # closeout: when the sessions row was last asked whether it ended
})


def cortex_used_marker_path(session_key: str | None = None) -> str:
    """The file that tells a PROVIDER HOOK this session has already used cortex.

    THE REVERSE CHANNEL, and it exists because the routing rule changed shape.
    The owner, 2026-09-09: "grep can be used if cortex has been tried first." That
    is a SEQUENCE, so enforcing it needs one bit the enforcer cannot currently
    see — ``cortex_used`` lives in this process's session state, while
    ``check-grep.py`` is a separate process spawned per tool call by the
    provider. Without this file the hook can only block unconditionally, which
    is stricter than the rule it enforces: a gate contradicting its own contract
    is the defect class the 2026-09-08 surface audit was written about.

    DIRECTION. ``adopt_caller_identity`` reads what the hook WRITES
    (``.current``). This is the other way: the server writes, the hook reads.
    Same directory on purpose — one channel, one lifecycle, one thing to reason
    about — and the key is the same identity the hook already publishes, so the
    two ends cannot disagree about whose session it is.

    STALENESS IS BOUNDED BY BOOTSTRAP, not by time. ``clear_cortex_used`` runs
    when a session bootstraps, so a marker can never let a LATER session skip
    cortex on the strength of an earlier one's work. That matters: the per-agent
    bootstrap markers in this same directory are months old, and a permission
    marker with that lifetime would quietly disarm the gate for good.

    FAILS CLOSED. Every error path here returns as if the marker were absent, so
    the hook keeps blocking. A missing or unreadable file costs an agent one
    redirect to cortex; a wrongly-present one costs the rule.

    KEYED BY THE CLIENT SESSION (:func:`hook_state_key`), not by the shared
    ``stdio`` key: every top-level in-process session used to write
    ``cortex-used.stdio``, so one session's cortex call released grep for every
    session on the machine. Measured 2026-10-19.
    """
    key = hook_state_key(session_key)
    return os.path.join(agent_state_dir(), f"cortex-used.{hook_marker_name(key)}")


def mark_cortex_used(session_key: str | None = None) -> None:
    """Publish 'this session has tried cortex' for the provider hooks."""
    try:
        os.makedirs(agent_state_dir(), exist_ok=True)
        with open(cortex_used_marker_path(session_key), "w"):
            pass
    except OSError:
        # Best-effort: the in-process flag is still set, and a missing marker
        # only means the hook keeps redirecting. Never break a tool call.
        pass


def clear_cortex_used(session_key: str | None = None) -> None:
    """Drop the marker so a new session starts owing cortex its first look."""
    try:
        os.unlink(cortex_used_marker_path(session_key))
    except OSError:
        pass


#: The per-CALL slot the provider hook writes: ``.call.<tool_use_id>`` holds
#: the calling agent's id ('' for the top-level session). See
#: :func:`_take_call_slot`.
CALL_SLOT_PREFIX = ".call."

#: Its sibling ``.call.<tool_use_id>.sid``: the client session the hook's
#: payload named for that call. A second FILE, not a second line in the agent
#: file: a server that predates it reads the agent file whole, and a two-line
#: value fails its shape check and adopts the top-level session for a nested
#: agent. The hook writes this one first, so the agent file is the commit.
CALL_SESSION_SUFFIX = ".sid"

_CALL_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")

#: call id -> (agent, client session) its slot said, for the life of a few
#: hundred calls. A call can be adopted twice (a background job re-enters
#: pre_tool_call under the same call id) and the slot is gone after the first
#: read; its session is read again by every hook-slot key of the call.
_call_slot_seen: "dict[str, tuple[str, str | None]]" = {}
_CALL_SLOT_SEEN_MAX = 512
_call_slot_lock = threading.Lock()


def _provider_call_id() -> "str | None":
    """The client's id for the MCP call being served (``_meta``
    ``claudecode/toolUseId``, bound by ``okuro.mcp._registry``), or None.

    Read through ``sys.modules``: when the registry is not loaded no MCP call
    is being served, and importing it here would load the whole tool surface.
    """
    import sys

    reg = sys.modules.get("okuro.mcp._registry")
    var = getattr(reg, "current_provider_call_id", None) if reg is not None else None
    try:
        return var.get() if var is not None else None
    except Exception:  # noqa: BLE001 — identity plumbing never fails a call
        return None


def _call_slot() -> "tuple[str, str | None] | None":
    """``(agent, client session)`` the provider hook published for THIS call,
    or None for no slot. The session is None when the hook wrote none (one
    older than the ``.sid`` half) or an off-shape one.

    PER CALL, NOT PER SESSION. ``.current.<sid>`` is one slot per client
    session, and parallel nested agents of one session overwrite it: between
    agent A's hook write and A's call reaching the server, agent B can write
    B, and A's call adopts B. Measured 2026-10-19 (relay P6, one real
    ``claude -p`` with two parallel subagents): their calls interleaved on one
    MCP server, and the hook payload's ``tool_use_id`` was the call's
    ``_meta["claudecode/toolUseId"]`` verbatim, 8 of 8. So the hook writes
    ``.call.<tool_use_id>`` and this reads exactly that slot, then deletes it.

    The SAME correlation carries the client session: the payload names it, the
    server cannot know it (see :func:`client_session_id`), and this call id is
    the one value both ends hold for the call.
    """
    call_id = _provider_call_id()
    if not call_id or not _CALL_ID_RE.fullmatch(call_id):
        return None
    with _call_slot_lock:
        if call_id in _call_slot_seen:
            return _call_slot_seen[call_id]
    path = os.path.join(agent_state_dir(), CALL_SLOT_PREFIX + call_id)
    try:
        with open(path) as fh:
            raw = fh.read().strip()
    except OSError:
        return None
    session = None
    try:
        with open(path + CALL_SESSION_SUFFIX) as fh:
            named = fh.read().strip()
        session = named if _CLIENT_SESSION_RE.fullmatch(named) else None
    except OSError:
        pass
    for done in (path, path + CALL_SESSION_SUFFIX):
        try:
            os.unlink(done)
        except OSError:
            pass
    slot = (raw, session)
    with _call_slot_lock:
        if len(_call_slot_seen) >= _CALL_SLOT_SEEN_MAX:
            _call_slot_seen.pop(next(iter(_call_slot_seen)))
        _call_slot_seen[call_id] = slot
    return slot


def _take_call_slot() -> "str | None":
    """The calling agent the provider hook published for THIS call ('' = the
    top-level session), or None for no slot. See :func:`_call_slot`."""
    slot = _call_slot()
    return slot[0] if slot is not None else None


def _call_client_session() -> "str | None":
    """The client session the provider hook named for THIS call, or None."""
    slot = _call_slot()
    return slot[1] if slot is not None else None


def adopt_caller_identity() -> str:
    """Point this request at the CALLING AGENT's state dict, not the transport's.

    Under stdio the MCP server is a child of the client, so the top-level
    session and every nested agent share one connection — and therefore one
    state dict. ``_rotate_for_new_agent`` stopped a child inheriting the
    parent's counters, but left the mirror defect: when the parent resumes
    after the child exits it is holding the CHILD's state. Its own
    ``memory_consulted``, ``tool_calls`` and compliance flags are simply gone.
    Forcing subagents to bootstrap (the check-agent-bootstrap gate) turned that
    from rare into routine.

    The prior analysis concluded the fix "needs a parent signal stdio does not
    carry". The TRANSPORT does not carry one — but the provider hook layer
    does: Claude Code's PreToolUse payload has ``agent_id`` for a nested agent
    and omits it for the top-level session. The hook publishes it to a file
    before the server sees the call, and this reads it back: the call's own
    ``.call.<tool_use_id>`` slot first (:func:`_take_call_slot`), else the
    session's ``.current.<sid>``.

    Degrades to today's behaviour in every failure mode — no hook installed,
    another provider, unreadable file, unexpected content — because the value
    is only ever used to SELECT a dict, never to grant anything. A wrong or
    missing read costs isolation, not correctness.
    """
    import re as _re

    # The transport already bound an authenticated per-session identity for
    # this call. It outranks the hook file unconditionally: the file describes
    # whichever local CLI wrote it last, not the client on the other end of
    # this request. Overwriting here collapsed every concurrent HTTP session
    # onto one state dict — see `transport_bound_session`.
    if transport_bound_session.get():
        return current_session_id.get()

    # The top-level key adoption returns to. "stdio" for a stdio server; the
    # relay session's own key under the relay, where "stdio" would be one dict
    # shared by every client the daemon serves — see `relay_base_session`.
    base = relay_base_session.get()

    # This call's own slot first (race-free between parallel agents of one
    # session); the session slot only when the hook wrote none for it.
    raw = _take_call_slot()
    if raw is None:
        path = caller_identity_path()
        try:
            with open(path) as fh:
                raw = fh.read().strip()
        except OSError:
            return current_session_id.get()

    # Empty file = the top-level session called last. Anything not matching the
    # expected shape is treated the same way: fall back rather than mint a key
    # from unvalidated bytes.
    if not raw or not _re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw):
        top = base or "stdio"
        current_session_id.set(top)
        return top

    key = f"{base}/agent:{raw}" if base else f"agent:{raw}"
    current_session_id.set(key)
    return key


def get_session_state(session_id: str | None = None) -> dict:
    """Return the live state dict for a session (mutable reference).

    With no argument, reads the current request's session from the contextvar;
    under stdio this is always "stdio" so behaviour is unchanged. Pass an
    explicit session_id only when you need to inspect another session's state
    (e.g. in diagnostics).
    """
    sid = session_id if session_id is not None else current_session_id.get()
    state = _sessions.get(sid)
    if state is None:
        state = _new_state()
        if isinstance(sid, str) and sid.startswith(INLINE_KEY_PREFIX):
            _rehydrate_inline(state, sid[len(INLINE_KEY_PREFIX):], sid)
        elif isinstance(sid, str) and sid.startswith(RELAY_KEY_PREFIX):
            _rehydrate_relay(state, sid)
        # setdefault, not assignment: a concurrent first call on the same key
        # may have registered its dict while this one was rehydrating, and two
        # dicts for one agent is the split this module exists to prevent.
        state = _sessions.setdefault(sid, state)
    return state


#: Key prefix for a bearer-verified inline agent. See `state_key_for_call`.
INLINE_KEY_PREFIX = "inline:"


def _rehydrate_inline(state: dict, inline_session_id: str, key: "str | None" = None) -> None:
    """Rebuild a cache-missed inline agent's state: its durable row first, its recorded calls second.

    THE ROW (since 2026-11-22). An inline agent's DURABLE keys are written to
    ``mcp_relay_sessions`` on change, exactly like a relay session's, so a restart
    gives back the whole of them — session_id, the delivered-work flags,
    session_reported and the follow-on link included. The ledger replay below
    rebuilt only the GATE flags: after a deploy restart an orchestrator subagent
    kept running but its dict had no session_id, so its progress rows were
    stamped with whichever session last bootstrapped in the new daemon, its
    memories with NULL, its session_report with "unknown", and no follow-on
    could start. The replay stays as the fallback for an agent that has no row
    yet (started before this shipped).

    THE MISS IS NOT ALWAYS A NEW AGENT. ``_sessions`` is process memory; a
    restart of the process serving ``/mcp/v1`` empties it while the subagent
    CLIs — engine children — live on and reconnect with the same bearer. Their
    next call landed on a fresh dict and A8 refused it: 3 of 11 mid-spawn
    refusals 2026-10-03..08 (artifact 238d50b1), each costing a re-bootstrap.

    Only an ``inline:`` key reaches here, i.e. only a caller whose identity the
    store can vouch for: the bearer resolved to a ``sessions_inline`` row and
    ``tool_invocations`` holds that row's calls. stdio, a nested ``agent:`` key
    and the daemon's own unauthenticated HTTP transport have no durable record
    of a bootstrap and keep the hard gate.

    Fails closed: any error leaves the fresh, un-bootstrapped dict — exactly
    the behaviour before this existed.

    THEN THE CHAT PRESET. A chat-page / side-panel conversation owes no setup
    call (``mcp_middleware.apply_chat_gate_preset``); it runs after the replay so
    a bootstrap the conversation really made on demand keeps its project-half
    gate, and in its own ``try`` so a failed replay cannot take the preset down
    with it (nor the preset the replay).
    """
    loaded = False
    if key is not None:
        _rehydrate_relay(state, key)
        loaded = _relay_meta.get(key, {}).get("written") is not None
    if not loaded:
        try:
            from okuro.sense.mcp_middleware import rehydrate_gate_state

            rehydrate_gate_state(state, inline_session_id)
        except Exception:  # noqa: BLE001 — a rebuild is an optimisation, never a gate
            state.clear()
            state.update(_new_state())
    try:
        from okuro.sense.mcp_middleware import apply_chat_gate_preset

        apply_chat_gate_preset(state, inline_session_id)
    except Exception:  # noqa: BLE001 — fails to today's behaviour: gated
        pass


# ---------------------------------------------------------------------------
# Relay sessions: durable state in mcp_relay_sessions
# ---------------------------------------------------------------------------

#: Every key the relay persists: a client session, optionally one nested agent
#: of it (adoption builds ``{base}/agent:<id>``). At most 6+128+7+64 = 205
#: characters. Any other key is never written or loaded.
_RELAY_KEY_RE = re.compile(
    r"relay:([A-Za-z0-9_-]{1,128})(?:/agent:[A-Za-z0-9_-]{1,64})?"
)

#: An inline (bearer-verified) agent's key is durable the same way. Group 1 is
#: the inline session id, stored as the row's ``client_session_id``.
_INLINE_KEY_RE = re.compile(r"inline:([A-Za-z0-9_-]{1,128})")


def _durable_key_match(key: str):
    """The match of a key whose state is written to the table, or None."""
    return _RELAY_KEY_RE.fullmatch(key) or _INLINE_KEY_RE.fullmatch(key)

#: ``last_seen_at`` is refreshed at most this often per row. A state change
#: writes it too, for free.
RELAY_SEEN_DEBOUNCE_S = 30.0

#: An in-memory relay dict untouched this long leaves ``_sessions``; its row
#: stays and the next call loads it back. Bounds the daemon's memory, which
#: otherwise keeps one dict per relay session for its whole lifetime.
RELAY_IDLE_EVICT_S = 3600.0

#: How often a write-through also sweeps for idle dicts.
_RELAY_SWEEP_EVERY_S = 60.0

#: Wall clock for every relay timestamp. A name of its own so a test can move
#: time without patching the ``time`` module for everyone.
_relay_clock = _time.time

#: key -> {"written": the durable JSON last stored (None = no row known),
#:         "touched": when last_seen_at was last written,
#:         "seen":    when this process last served the key}
_relay_meta: dict[str, dict] = {}

#: base key (``relay:<sid>``) -> calls in flight. An idle sweep never evicts a
#: dict of a session with a call running: that call still holds a reference.
_relay_inflight: dict[str, int] = {}

#: Serialises snapshot-and-write per process, so a write started from a worker
#: thread (bootstrap) and one from the serving loop (post_tool_call) cannot
#: land in the wrong order and leave an older snapshot in the row.
_relay_lock = threading.Lock()
_relay_inflight_lock = threading.Lock()
_relay_last_sweep = [0.0]


def _guard(name: str, exc: BaseException) -> None:
    try:
        from okuro.sense.guard_log import guard_failed

        guard_failed(name, exc)
    except Exception:  # noqa: BLE001 — a recorder never raises
        pass


def _encode_durable(state: dict) -> str:
    """The durable keys of ``state`` as the JSON the row stores.

    ``ensure_ascii`` stays at its default on purpose: the write seam matches a
    secret both raw and in the form ``json.dumps(value)`` gives it, which is
    this encoding.
    """
    return json.dumps(
        {k: state[k] for k in DURABLE_KEYS if k in state},
        sort_keys=True, separators=(",", ":"), default=str,
    )


def _accepts(types: tuple[type, ...], value) -> bool:
    if isinstance(value, bool) and bool not in types:
        return False
    return isinstance(value, types)


def _relay_base_of(key: str) -> str:
    return key.split("/agent:", 1)[0]


def _rehydrate_relay(state: dict, key: str) -> None:
    """Load a cache-missed relay key's DURABLE fields from its row.

    The miss is usually a restart: okuro-daemon restarts on every deploy while
    the client session — and the shim holding its calls — lives on. Without
    this the next call met a fresh dict and A8 refused it.

    Only declared durable keys are taken, and only with an accepted type, so a
    row cannot plant an ephemeral or unknown key. Fails CLOSED: any error
    leaves the fresh, un-bootstrapped dict — the behaviour before this existed.
    """
    meta = {"written": None, "touched": 0.0, "seen": _relay_clock()}
    if _durable_key_match(key):
        try:
            from okuro.sense import relay_store

            raw = relay_store.load(key)
            if raw is not None:
                data = json.loads(raw)
                if isinstance(data, dict):
                    for k, types in DURABLE_KEYS.items():
                        if k in data and _accepts(types, data[k]):
                            state[k] = data[k]
                # What the row holds, in the encoding persist compares against,
                # so an unchanged session is not written back on its next call.
                meta["written"] = _encode_durable(state)
        except Exception as exc:  # noqa: BLE001 — a load is an optimisation
            _guard("relay_state_load", exc)
            state.clear()
            state.update(_new_state())
            meta["written"] = None
    _relay_meta[key] = meta


def _relay_provider(state: dict) -> str:
    provider = state.get("provider")
    if provider and provider != "unknown":
        return provider
    try:
        from okuro.sense.work_identity import caller_env

        return caller_env("OKURO_PROVIDER") or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def persist_relay_state(key: str | None = None) -> bool:
    """Write one relay session's DURABLE keys through, when they changed.

    THE WRITE RULES (each one a write the daemon's writer lock does not see):

    * not a relay or inline key, or no dict for it -> nothing;
    * the durable JSON differs from the last one stored -> one upsert, which
      also stamps ``last_seen_at``;
    * unchanged, and ``last_seen_at`` older than :data:`RELAY_SEEN_DEBOUNCE_S`
      -> one ``last_seen_at`` update;
    * otherwise -> nothing.

    A failed write is logged and changes nothing in memory, so the next call
    retries it. Never raises. Returns True when it wrote.
    """
    k = key if key is not None else current_session_id.get()
    if not isinstance(k, str) or not k.startswith((RELAY_KEY_PREFIX, INLINE_KEY_PREFIX)):
        return False
    match = _durable_key_match(k)
    state = _sessions.get(k)
    if match is None or state is None:
        return False

    now = _relay_clock()
    wrote = False
    with _relay_lock:
        meta = _relay_meta.setdefault(
            k, {"written": None, "touched": 0.0, "seen": now}
        )
        meta["seen"] = now
        try:
            from okuro.sense import relay_store

            encoded = _encode_durable(state)
            if encoded != meta["written"]:
                relay_store.upsert(
                    k,
                    client_session_id=match.group(1),
                    provider=_relay_provider(state),
                    relay_protocol=relay_protocol.get(),
                    state_json=encoded,
                    ts=now,
                )
                meta["written"] = encoded
                meta["touched"] = now
                wrote = True
            elif now - meta["touched"] >= RELAY_SEEN_DEBOUNCE_S:
                relay_store.touch(k, ts=now)
                meta["touched"] = now
                wrote = True
        except Exception as exc:  # noqa: BLE001 — never break a tool call
            _guard("relay_state_write", exc)

    if now - _relay_last_sweep[0] >= _RELAY_SWEEP_EVERY_S:
        _relay_last_sweep[0] = now
        evict_idle_relay_states(now=now)
    return wrote


def evict_idle_relay_states(
    now: float | None = None, idle_s: float | None = None
) -> list[str]:
    """Drop idle relay dicts from memory. Their rows are never touched.

    A dict leaves only when all three hold: unseen for ``idle_s``
    (:data:`RELAY_IDLE_EVICT_S`), no call of its session in flight, and its
    durable keys equal what the row holds — a dict whose last write failed is
    the only copy of that change and stays until a write lands.

    Returns the evicted keys.
    """
    now = _relay_clock() if now is None else now
    idle = RELAY_IDLE_EVICT_S if idle_s is None else idle_s
    evicted: list[str] = []
    with _relay_lock:
        for key, meta in list(_relay_meta.items()):
            if not key.startswith(RELAY_KEY_PREFIX):
                # Inline dicts were never evicted and still are not: their
                # transport counts no calls in flight, so an idle sweep could
                # drop a dict a long call (await_review) is still holding.
                continue
            if now - meta.get("seen", now) < idle:
                continue
            if _relay_inflight.get(_relay_base_of(key), 0) > 0:
                continue
            state = _sessions.get(key)
            if state is not None:
                if meta.get("written") is None or _encode_durable(state) != meta["written"]:
                    continue
                if _sessions.get(key) is state:
                    _sessions.pop(key, None)
            _relay_meta.pop(key, None)
            evicted.append(key)
    return evicted


def prune_idle_relay_rows(
    days: float | None = None, *, now: float | None = None
) -> list[str]:
    """Delete relay rows idle past the retention window; returns their keys.

    The owner's 30-day rule (relay_store.RETENTION_DAYS), run by the daemon's
    session-hygiene task — the process that also serves the relay. So a pruned
    key can still have bookkeeping here: its ``written`` snapshot claims the
    row is current, and the next unchanged call would only refresh
    ``last_seen_at`` on a row that is gone. Forgetting the snapshot makes that
    call write the whole row again. The dict itself stays: a session that is in
    memory is not idle, and its next call is served from it as before.
    """
    from okuro.sense import relay_store

    window = relay_store.RETENTION_DAYS if days is None else days
    removed = relay_store.delete_idle(
        window, ts=_relay_clock() if now is None else now
    )
    if removed:
        with _relay_lock:
            for key in removed:
                meta = _relay_meta.get(key)
                if meta is not None:
                    meta["written"] = None
                    meta["touched"] = 0.0
    return removed


def relay_call_started(base_key: str) -> None:
    """Count a relay call in flight for ``base_key`` (``relay:<sid>``)."""
    with _relay_inflight_lock:
        _relay_inflight[base_key] = _relay_inflight.get(base_key, 0) + 1


def relay_call_finished(base_key: str) -> None:
    """Undo :func:`relay_call_started`."""
    with _relay_inflight_lock:
        left = _relay_inflight.get(base_key, 0) - 1
        if left > 0:
            _relay_inflight[base_key] = left
        else:
            _relay_inflight.pop(base_key, None)


def all_session_states() -> dict[str, dict]:
    """All per-session dicts. Used by the HTTP daemon's /health endpoint."""
    return _sessions


def current_audit_session_id() -> str | None:
    """Return the bootstrap-minted telemetry session id for the active session.

    Audit-table writers (role_knowledge, memories, progress entries, …) call
    this to default ``session_id`` when the caller didn't pass one. Without
    this default, the audit column relies on agent prompt-discipline — every
    role-maintenance bulk run before 2026-04-26 wrote ``session_id = NULL``
    because the maintenance mandate didn't instruct the agent to forward it.
    """
    return get_session_state().get("session_id")


def state_key_for_call(
    mcp_session_id: str | None, inline_session_id: str | None
) -> str | None:
    """The state-dict key for one HTTP tool call: the AGENT, not the connection.

    ``mcp-session-id`` names a transport session, and a transport session is
    not an agent. The client re-initialises it — new id, same process, same
    bearer — whenever its stream breaks. Measured 2026-10-04 (task-20261004-
    232736 / 2.1): the dispatcher SIGTERMs the CLI on a CAP / NEEDS_USER
    verdict, the in-flight ``await_review`` stream dies, the CLI opens a fresh
    MCP session and RETRIES the call on it, and the A8 gate — keyed on the new
    id — finds an empty dict and refuses "not available before bootstrap".
    Eight such refusals in five days, every one within 0.4 s of a terminal
    verdict.

    The bearer-verified inline session id is the identity that survives the
    reconnect: it is bound at spawn to exactly one subagent and re-presented on
    every connection that subagent opens. When it is known it is the key;
    without it (the daemon's own HTTP transport, which authenticates no agent)
    the transport id remains the best available answer.
    """
    if inline_session_id:
        return f"{INLINE_KEY_PREFIX}{inline_session_id}"
    return mcp_session_id


def drop_session(session_id: str) -> None:
    """Release a session's state. Call when the transport closes the session."""
    if session_id == "stdio":
        # Don't let anyone evict the canonical dict.
        return
    _sessions.pop(session_id, None)


def _rotate_for_new_agent(state: dict, session_id: str | None) -> str | None:
    """Hand a freshly-bootstrapped agent a clean slate on a shared transport.

    One transport does not mean one agent. Under stdio MCP the server is a
    child of the client process, so EVERY agent that client runs — the root
    session and any nested agent it spawns in-process — speaks over the same
    connection and lands on the same state dict. Before this rotation a
    nested agent inherited whatever its predecessor had accumulated:

    * ``tool_calls`` was already past ``_SESSION_END_THRESHOLD``, so the
      session-end mandate fired on the nested agent's FIRST okuro call —
      an instruction to wrap up, delivered before it had done any work;
    * ``memory_written`` / ``progress_logged`` / ``session_reported`` were
      already satisfied by work it never did, so its own gaps went unnudged;
    * ``session_id`` was overwritten, so both agents' rows were attributed
      to whichever bootstrapped last.

    The rotation trigger is a second bootstrap carrying a DIFFERENT telemetry
    session id. That is protocol-level evidence read from okuro's own
    bootstrap contract — every agent of every provider calls bootstrap — so
    it holds without knowing, or asking, which CLI is on the other end.
    Contrast the convention it replaces: an env var only okuro's own
    dispatcher set, which by construction could only ever see okuro's own
    children.

    Cleared IN PLACE, never by rebinding: ``mcp_middleware`` (and the
    invariant test that guards it) alias this dict at import time, and
    swapping the object detaches them silently. Same trap ``reset()``
    documents at length.

    Returns the predecessor's session id, or None when nothing rotated.
    """
    if not state.get("bootstrapped") or session_id is None:
        return None
    previous = state.get("session_id")
    if previous is None or previous == session_id:
        return None

    state.clear()
    state.update(_new_state())
    state["predecessor_session_id"] = previous
    return previous


def bind_minted_session(session_id: str) -> str | None:
    """Make a freshly MINTED okuro session id this state dict's session — rotating first.

    THE ONE PLACE A NEW SESSION ID ENTERS THE STATE. The assembler mints the id
    and binds it BEFORE the packet builders run, so their surfacings carry it.
    It used to write ``state["session_id"]`` itself, and ``mark_bootstrapped``,
    which runs after, detected a new agent by comparing the new id with that
    very field — already the new id. So ``_rotate_for_new_agent`` never fired
    on a real bootstrap (measured 2026-11-22: 0 of 862 relay rows had ever
    recorded a predecessor), and a re-bootstrap after ``session_report`` kept
    ``session_reported`` and every other flag of the ended session:
    ``session_closeout`` then refused the new session as "already closed".

    Rotating here, at the boundary, also makes a REFUSED (incomplete) bootstrap
    honest: it minted a session row, so the dict now belongs to that row and is
    not bootstrapped — what the refusal tells the agent — instead of staying
    bootstrapped while silently filing later writes under the orphan.

    Returns the predecessor's session id, or None when nothing rotated.
    """
    state = get_session_state()
    previous = _rotate_for_new_agent(state, session_id)
    state["session_id"] = session_id
    return previous


#: What a FOLLOW-ON session inherits from the session whose session_report ended
#: it (owner decision B2, 2026-11-22). The follow-on is the SAME agent run, still
#: holding its bootstrap contract in context, so what the agent KNOWS carries
#: over; what the ended session DELIVERED or COUNTED does not. Every key not
#: named here starts from ``_new_state()``, exactly as a rotation would.
#:
#:   identity / binding   bootstrapped, provider, client_name, task_hint, project
#:   gates cleared by     project_half_pending, assigned_role_fetched,
#:   what is in context   memory_consulted, cortex_used
#:   once-per-run notes   cortex_nudged, design_brief_sent, prefix_emit_count
#:   caches               _behavioral_pool, _per_turn_rule_prefix
#:   the run's brief      subagent, brief_kind, brief_units
#:
#: RESET (and why): session_reported / memory_written / progress_logged /
#: handover_written / delivery_sent / artifact_written — the new session has
#: delivered nothing yet, so its close-out must ask for all of it; tool_calls,
#: compliance_gaps, stale_refusals, start_time — per-session counters, or the
#: session-end mandate would fire on the follow-on's first call.
FOLLOW_ON_INHERITS: frozenset[str] = frozenset({
    "bootstrapped", "provider", "client_name", "task_hint", "project",
    "project_half_pending", "assigned_role_fetched", "memory_consulted", "cortex_used",
    "cortex_nudged", "design_brief_sent", "prefix_emit_count",
    "_behavioral_pool", "_per_turn_rule_prefix",
    "subagent", "brief_kind", "brief_units",
})


def rotate_to_follow_on(state: dict, session_id: str) -> str | None:
    """Turn an ENDED session's dict into its follow-on session ``session_id``, in place.

    Inherits :data:`FOLLOW_ON_INHERITS`, resets the rest, links
    ``predecessor_session_id`` to the ended session. In place for the same
    reason as ``_rotate_for_new_agent``: importers alias this dict. Returns the
    predecessor's id. The caller mints the session row (closeout.start_follow_on).
    """
    previous = state.get("session_id")
    keep = {k: state[k] for k in FOLLOW_ON_INHERITS if k in state}
    state.clear()
    state.update(_new_state())
    state.update(keep)
    state["session_id"] = session_id
    state["predecessor_session_id"] = previous
    return previous


def mark_bootstrapped(
    provider: str = "unknown",
    task_hint: str = "",
    project: str | None = None,
    session_id: str | None = None,
) -> None:
    """Record that the agent has bootstrapped.

    ``session_id`` (when provided) is the telemetry session id minted by
    ``write_bootstrap_marker()`` — it's stored in the state dict so
    ``session_report`` uses the in-process id and doesn't get clobbered by a
    parallel process's bootstrap.

    A bootstrap that arrives with a NEW session id on an already-bootstrapped
    dict means a different agent now owns this transport; its counters and
    compliance flags are reset first — see ``_rotate_for_new_agent``. On the
    real bootstrap path that already happened when the id was minted
    (``bind_minted_session``), so the call here is a no-op kept for direct
    callers.
    """
    # Provider from the RESOLVER, not os.environ — on the HTTP transport one
    # shared daemon serves every caller and its environment names none of them,
    # so an env read collapsed every subagent into the argument default. The
    # resolver checks the per-request session binding first (migration 128) and
    # falls back to the environment for stdio, where it is genuinely the
    # caller's.
    from okuro.sense.work_identity import known_agent_provider, resolve_agent_provider

    # A provider okuro never minted is "unknown": the label becomes part of
    # every people writer ("<provider>:<session>"), and a caller-chosen one
    # like "self" would write as the person (review 887ded27 M-2).
    candidate = resolve_agent_provider() or provider
    resolved_provider = candidate if known_agent_provider(candidate) else "unknown"
    state = get_session_state()
    _rotate_for_new_agent(state, session_id)
    state["bootstrapped"] = True
    state["task_hint"] = task_hint
    state["provider"] = resolved_provider
    state["project"] = project
    # Arm the project-half gate. The packet this call marks as delivered is the
    # CORE half only; the project half is a second call, and the gate is what
    # makes it happen. No project resolved => nothing owed => no block (the
    # bootstrap protocol must not invent a hurdle for a task that has no
    # project).
    state["project_half_pending"] = project or None
    if session_id is not None:
        state["session_id"] = session_id
    # A NEW SESSION OWES CORTEX ITS FIRST LOOK. `_rotate_for_new_agent` resets
    # the in-process `cortex_used` flag; this drops the on-disk marker the
    # provider hooks read, so the two cannot disagree. Without it a marker from
    # an earlier session would let a later one hunt with grep having never
    # asked cortex — the gate would look armed and be disarmed. The per-agent
    # bootstrap markers in the same directory are months old, which is exactly
    # the lifetime a permission marker must not have.
    clear_cortex_used()
    # A relay session's bootstrap must survive the next daemon restart. Written
    # here, not only in post_tool_call, so it lands before the packet returns.
    persist_relay_state()


def mark_project_half_fetched() -> None:
    """Clear the project-half gate. Called by the ``bootstrap_project`` handler
    after the half is successfully assembled — the same actor model as
    ``mark_bootstrapped``: the AGENT clears it, in one call, by doing the thing
    the gate asks for."""
    get_session_state()["project_half_pending"] = None
    persist_relay_state()


def reset() -> None:
    """Reset the CURRENT request's session to initial values. Tests only.

    Clears IN PLACE, then repopulates. Both halves matter:

    * clear() first, because ``update()`` alone MERGES — keys not in
      ``_new_state()`` survived a "reset to initial values". ``role_fetched_for``
      is the one that bit: the role-gate fixture could not get a clean slate
      from this function, so it reached for ``_sessions.clear()`` instead.
    * in place, never by rebinding or clearing ``_sessions``, because other
      modules alias the live dict at import time (mcp_middleware.py does
      ``_session_state = get_session_state()``). Dropping the registry entry
      DETACHES those aliases rather than resetting them: get_session_state()
      mints a fresh dict while importers keep the orphan, and writes through
      one become invisible to the other.

    That pair is a small trap with a long fuse — the autouse fixture's
    detach leaked into every later test in the run and surfaced as an
    unrelated failure under full-suite ordering only. A reset that does not
    fully reset invites callers to reach past it for something that does.
    """
    state = get_session_state()
    state.clear()
    state.update(_new_state())
    state["_behavioral_pool"] = None


def _sanitize_client_name(name: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in (name or "").strip())
    return safe.strip("-_")[:64]


def note_client_name(name: "str | None") -> None:
    """Record the MCP client's handshake name (``clientInfo.name``) as THIS
    session's provider FALLBACK — used when the client never called bootstrap.

    Class fix: every MCP client (the spec requires clientInfo on initialize)
    becomes identifiable in telemetry and in every DB row it writes
    (source_agent = provider), with no per-client config and no reliance on the
    model following an instruction. Bootstrap's richer provider always wins
    (telemetry._my_provider resolves provider before client_name). Idempotent —
    fills an empty slot only, so a client cannot rewrite its attribution
    mid-session.
    """
    if not name:
        return
    safe = _sanitize_client_name(name)
    if not safe:
        return
    st = get_session_state()
    if not st.get("client_name"):
        st["client_name"] = safe
