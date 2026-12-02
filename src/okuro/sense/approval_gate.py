# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Async approval gate + tool_invocations audit writer for inline MCP sessions.
# index:
#   imports
#   contextvars (current_inline_session_id)
#   constants
#   _Pending dataclass
#   class ApprovalGate
#   def get_gate / reset_gate_for_tests
#   helpers (record_*)
# AGENT_HEADER_END -->
"""Approval gate — pauses MCP tool calls during inline web sessions.

The gate is invoked from :mod:`okuro.sense.mcp_middleware.pre_tool_call`
whenever the request belongs to an inline session (the contextvar
:data:`current_inline_session_id` is non-None — set by the FastAPI MCP
mount when the session-scoped bearer token matches a live session).

Semantics:

  auto       — execute immediately, write 'auto' audit row, return ok.
  ask-once   — first time this session asks for the tool, suspend on an
               asyncio Event until the browser approves / denies / edits.
               Subsequent calls for the same tool re-use the cached
               decision in the session state ("approved-once").
  ask-every  — suspend on every call; the cache is bypassed.
  deny       — never suspend; write a 'denied' row + return a deny error.

The 5-minute timeout (configurable via ``OKURO_INLINE_APPROVAL_TIMEOUT_SEC``)
flips the row to ``timeout`` and rejects the call. The contract calls
this default-deny on timeout — implemented here.

The browser-facing resolver lives in :mod:`okuro.bridge.mcp_tools` as
``bridge_stream_approve`` which calls :meth:`ApprovalGate.resolve` to
fire the event.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Per-request contextvar — set by the FastAPI inline-MCP mount.
# ---------------------------------------------------------------------------
#
# When non-None, the active request is an inline-session HTTP MCP call;
# pre_tool_call routes through the gate. When None (stdio MCP, direct
# claude/codex/gemini terminal sessions), the gate is bypassed entirely so
# legacy behaviour is preserved.

current_inline_session_id: ContextVar[Optional[str]] = ContextVar(
    "okuro_inline_session_id", default=None
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_TIMEOUT_SEC = 300.0

#: How many decided invocations the gate remembers in memory for the
#: idempotent second approve/deny. Past this the audit row answers.
_RESOLVED_MEMORY = 4096

#: ``already`` vocabulary on the wire: what the user sees a decided call as.
#: approved/edited ran (or will run); denied/timeout/expired did not.
_ALREADY = {
    "approved": "approved",
    "edited": "approved",
    "denied": "denied",
    "timeout": "denied",
    "expired": "denied",
}


def _timeout_sec() -> float:
    raw = os.environ.get("OKURO_INLINE_APPROVAL_TIMEOUT_SEC", "")
    try:
        return float(raw) if raw else _DEFAULT_TIMEOUT_SEC
    except ValueError:
        return _DEFAULT_TIMEOUT_SEC


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# Pending-approval record
# ---------------------------------------------------------------------------


@dataclass
class _Pending:
    """A tool call paused awaiting human decision."""

    invocation_id: str
    session_id: str
    tool_name: str
    tier: str
    policy: str
    args: dict[str, Any]
    created_at: str
    event: asyncio.Event = field(default_factory=asyncio.Event)
    # Loop that owns ``event`` — captured when consult() starts so that
    # resolve() can wake the waiter even when called from a different
    # thread / loop (the FastAPI request loop vs. the consult's loop).
    loop: Optional[asyncio.AbstractEventLoop] = None
    decision: Optional[str] = None  # 'approve' | 'deny' | 'edit' | 'timeout'
    edited_args: Optional[dict[str, Any]] = None


@dataclass
class GateDecision:
    """Result returned from :meth:`ApprovalGate.consult`.

    The dispatcher consumes this to know whether to execute, with which
    args, and what approval status to stamp on the audit row.
    """

    invocation_id: str
    status: str  # 'auto' | 'approved' | 'denied' | 'edited' | 'timeout'
    args: dict[str, Any]
    tier: str
    policy: str

    @property
    def allow(self) -> bool:
        return self.status in {"auto", "approved", "edited"}


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


class ApprovalGate:
    """Process-local approval-gate.

    Holds:

    * a map of pending invocations keyed by ``invocation_id`` so
      ``bridge_stream_approve`` can resolve them by id.
    * a per-session set of tool names already approved this session (for
      the ``ask-once`` cache).
    * a per-session list of recent invocations the SSE stream / audit
      tool can read.

    Thread-safety: every mutation goes through ``self._lock`` (a regular
    threading.Lock — the gate is called from both the HTTP dispatcher
    coroutine and the in-memory MCP tool entry point). The asyncio
    primitives (Event) are only awaited from the dispatch coroutine; the
    resolve path sets the event via ``loop.call_soon_threadsafe`` so it
    works even when the resolver is on a different loop.
    """

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self._approved_once: dict[str, set[str]] = {}  # session_id -> tool_name set
        # invocation_id -> (session_id, final status) for calls already
        # decided — what makes a SECOND approve/deny a no-op instead of an
        # error (resolve). Bounded: oldest entries go first; past the bound
        # (or after a restart) the tool_invocations row answers instead.
        self._resolved: "OrderedDict[str, tuple[str, str]]" = OrderedDict()
        self._lock = threading.Lock()
        self._listeners: list[Any] = []

    # -- listeners ----------------------------------------------------------

    def add_event_listener(self, callback: Any) -> None:
        """Register a synchronous callback fired on every gate event.

        THE GATE DECIDES; THE DISPATCHER ANNOUNCES. Until 2026-09-23 this
        class emitted ``tool_call_start`` and ``tool_call_done`` of its
        own, which made it a SECOND announcer beside the provider's stream
        adapter — two ids, two cards for one call (measured live on local
        session 61f9565a… seq 5/6 and claude session d7c5eb1a… seq 28/30).
        It also announced nothing at all on the two paths that never reach
        it: a middleware refusal, and an agentic session.

        So ``consult`` now emits only ``tool_approval_required`` — the one
        event that is genuinely the gate's, because only the gate knows a
        call is waiting for a human. The lifecycle events are emitted by
        :func:`okuro.mcp._registry.call_tool_impl` through
        :meth:`emit_call_start` / :meth:`emit_call_done`, at the one place
        that sees EVERY call, gated or not, and its outcome.

        Callbacks must NOT raise — the gate swallows + logs.
        """
        with self._lock:
            self._listeners.append(callback)

    def remove_event_listener(self, callback: Any) -> None:
        with self._lock:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

    def _emit(self, payload: dict) -> None:
        # THE WIRE FIELD IS ``call_id``, NOT ``invocation_id``.
        #
        # Every consumer of these events keys a tool call by ``call_id`` —
        # the unified streaming contract (types/inline.ts), the browser's
        # reducer (lib/inline-reducer.ts, `patchCard(cards, call_id)`), and
        # the orchestrator's own stream dispatcher. The gate only ever set
        # ``invocation_id``, so every gate-originated card arrived keyed
        # `undefined`: they collapsed onto ONE card for the whole session and
        # the approve/deny round-trip had no id to send back.
        #
        # For a gate event the invocation id IS the call id — it is the
        # handle `bridge_stream_approve` / POST /approve resolve — so it is
        # carried under both names rather than renamed, which would break
        # every existing reader of ``invocation_id``. Stamped here, at the
        # one place gate events are born, so no future emit site can forget.
        if payload.get("invocation_id") and not payload.get("call_id"):
            payload = {**payload, "call_id": payload["invocation_id"]}
        # WHICH SURFACE RAN IT. okuro can proxy allowlisted MCP servers that
        # are not its own; their tools arrive here under `ext__<server>__…`.
        # The browser must be able to say so on the card — a tool from
        # somebody else's server looks exactly like okuro's without it.
        # Stamped at the one place gate events are born, for the same reason
        # `call_id` is: every provider's events pass through here, so no
        # adapter has to learn about external servers to attribute them.
        if payload.get("tool_name") and not payload.get("mcp_server"):
            from okuro.mcp.external_servers import server_label_for_tool

            payload = {
                **payload,
                "mcp_server": server_label_for_tool(str(payload["tool_name"])),
            }
        # NO SECRET VALUE LEAVES THE GATE (owner rule 2026-10-14): every
        # listener — the registry's transcript + SSE writer among them — gets
        # the redacted event. The call itself keeps its real arguments.
        from okuro.keyring.redact import redact_event

        payload = redact_event(payload)
        listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(payload)
            except Exception:  # noqa: BLE001
                logger.exception("approval_gate: listener crashed")

    def emit_call_start(
        self,
        *,
        invocation_id: str,
        session_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        tier: str,
        policy: str,
        provider_call_id: Optional[str] = None,
    ) -> None:
        """Announce that a tool call ARRIVED at okuro's dispatcher.

        Called from the top of ``mcp/_registry.call_tool_impl``, before the
        middleware and before the gate, because that is the first moment a
        call exists as far as okuro is concerned — and every later exit
        (middleware refusal, unknown tool, denial, error, success) closes
        THIS card rather than opening one of its own.

        ``provider_call_id`` is the client's own id for the call (claude's
        ``toolu_…``, from the tools/call ``_meta``): the id its argument
        fragments (``tool_input_delta``) streamed under before the call got
        here. The browser hands that draft to this card by it.
        """
        payload: dict[str, Any] = {
            "type": "tool_call_start",
            "session_id": session_id,
            "invocation_id": invocation_id,
            "tool_name": tool_name,
            "args": dict(args),
            "tier": tier,
            "policy": policy,
            "ts": _utc_iso(),
        }
        if provider_call_id:
            payload["provider_call_id"] = provider_call_id
        self._emit(payload)

    def emit_call_done(
        self,
        *,
        invocation_id: str,
        session_id: str,
        tool_name: str,
        outcome: str,
        duration_ms: Optional[int] = None,
        result: Any = None,
        error: Optional[str] = None,
        provider_call_id: Optional[str] = None,
        result_ids: Optional[list[str]] = None,
    ) -> None:
        """Announce that a tool call FINISHED, with its result and outcome.

        Paired with :meth:`emit_call_start` by ``invocation_id``, which is
        the ``call_id`` on the wire. Called by the dispatcher at every exit
        so a card can never be left running — the state the browser used to
        sit in when only the refusal path emitted a close.
        """
        payload: dict[str, Any] = {
            "type": "tool_call_done",
            "session_id": session_id,
            "invocation_id": invocation_id,
            "tool_name": tool_name,
            "outcome": outcome,
            "ts": _utc_iso(),
        }
        if duration_ms is not None:
            payload["duration_ms"] = int(duration_ms)
        if result is not None:
            payload["result"] = result
        if error:
            payload["error"] = error
        if provider_call_id:
            payload["provider_call_id"] = provider_call_id
        # The ids of a result cut at the event's size (mcp/_registry.py
        # _EVENT_RESULT_IDS): the page follows them (co-presence watch).
        if result_ids:
            payload["result_ids"] = list(result_ids)
        self._emit(payload)

    # -- core consult coroutine --------------------------------------------

    async def consult(
        self,
        *,
        session_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        tier: str,
        policy: str,
        timeout_sec: Optional[float] = None,
        invocation_id: Optional[str] = None,
    ) -> GateDecision:
        """Decide whether ``tool_name`` may run inside ``session_id``.

        Writes a ``tool_invocations`` row at decision time so the audit
        ledger reflects every gated tool call regardless of whether it
        eventually executes. Status is one of ``auto``, ``approved``,
        ``denied``, ``edited``, ``timeout``.

        ``invocation_id`` is supplied by the dispatcher, which mints it
        before the middleware runs so the audit row, the approval
        round-trip and the browser's card all carry ONE identity for the
        call. Left out (direct callers, tests) the gate mints its own.
        """
        invocation_id = invocation_id or uuid.uuid4().hex
        created_at = _utc_iso()
        args_dict: dict[str, Any] = dict(args)

        # ----- auto / deny short-circuits -----
        if policy == "auto":
            self._record_invocation(
                invocation_id=invocation_id,
                session_id=session_id,
                tool_name=tool_name,
                args=args_dict,
                approval_status="auto",
                approved_at=None,
            )
            return GateDecision(
                invocation_id=invocation_id,
                status="auto",
                args=args_dict,
                tier=tier,
                policy=policy,
            )

        if policy == "deny":
            self._record_invocation(
                invocation_id=invocation_id,
                session_id=session_id,
                tool_name=tool_name,
                args=args_dict,
                approval_status="denied",
                approved_at=_utc_iso(),
            )
            return GateDecision(
                invocation_id=invocation_id,
                status="denied",
                args=args_dict,
                tier=tier,
                policy=policy,
            )

        # ----- the session's AUTO-APPROVE switch (chat side panel) -----
        # Every ask becomes an approval the owner gave in advance. Checked
        # here, in the ONE gate, so okuro's tools, outside servers' tools and
        # claude's own Bash/Edit/Write (native_approval) all obey it. ``deny``
        # returned above: a refused tool is not an approval question.
        if policy in ("ask-once", "ask-every") and session_auto_approve(session_id):
            self._record_invocation(
                invocation_id=invocation_id,
                session_id=session_id,
                tool_name=tool_name,
                args=args_dict,
                approval_status="approved",
                approved_at=_utc_iso(),
            )
            return GateDecision(
                invocation_id=invocation_id,
                status="approved",
                args=args_dict,
                tier=tier,
                policy=policy,
            )

        # ----- ask-once cache check -----
        if policy == "ask-once" and self._session_already_approved(
            session_id, tool_name
        ):
            self._record_invocation(
                invocation_id=invocation_id,
                session_id=session_id,
                tool_name=tool_name,
                args=args_dict,
                approval_status="approved",
                approved_at=_utc_iso(),
            )
            return GateDecision(
                invocation_id=invocation_id,
                status="approved",
                args=args_dict,
                tier=tier,
                policy=policy,
            )

        # ----- suspend on event -----
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        pending = _Pending(
            invocation_id=invocation_id,
            session_id=session_id,
            tool_name=tool_name,
            tier=tier,
            policy=policy,
            args=args_dict,
            created_at=created_at,
            loop=running_loop,
        )
        with self._lock:
            self._pending[invocation_id] = pending

        # Insert a placeholder audit row so the audit list reflects the
        # pause state. Status is filled in by _finalise_pending below.
        self._record_invocation(
            invocation_id=invocation_id,
            session_id=session_id,
            tool_name=tool_name,
            args=args_dict,
            approval_status="auto",  # temporary; overwritten on resolve
            approved_at=None,
            placeholder=True,
        )
        self._emit(
            {
                "type": "tool_approval_required",
                "session_id": session_id,
                "invocation_id": invocation_id,
                "tool_name": tool_name,
                "args": args_dict,
                "tier": tier,
                "policy": policy,
                "expires_at": _expires_at(timeout_sec or _timeout_sec()),
                "default_action": "deny",
                "ts": created_at,
            }
        )

        # Wait for resolve (browser approval) or timeout.
        try:
            await asyncio.wait_for(
                pending.event.wait(), timeout=timeout_sec or _timeout_sec()
            )
        except asyncio.TimeoutError:
            pending.decision = "timeout"

        # Remove from pending map regardless of outcome.
        with self._lock:
            self._pending.pop(invocation_id, None)

        decision = pending.decision or "deny"
        status_map = {
            "approve": "approved",
            "deny": "denied",
            "edit": "edited",
            "timeout": "timeout",
        }
        status = status_map.get(decision, "denied")

        if status == "edited" and pending.edited_args is not None:
            args_dict = dict(pending.edited_args)

        # Update the audit row to the final state.
        self._update_invocation_status(
            invocation_id=invocation_id,
            approval_status=status,
            approved_at=_utc_iso(),
            edited_args=args_dict if status == "edited" else None,
        )

        # Cache the approval for ask-once policies.
        if status in {"approved", "edited"} and policy == "ask-once":
            with self._lock:
                self._approved_once.setdefault(session_id, set()).add(tool_name)
        self._remember_resolved(invocation_id, session_id, status)

        # THE DECISION IS AN EVENT. Without it the card had nothing to move
        # on between the click and the tool's own done — it sat as an
        # approval card for the whole run, inviting a second click — and a
        # replay of the transcript re-raised an approval nobody was waiting
        # on any more. Persisted like every gate event (registry listener),
        # so a reconnect replays the decision right after the ask.
        self._emit(
            {
                "type": "tool_approval_resolved",
                "session_id": session_id,
                "invocation_id": invocation_id,
                "tool_name": tool_name,
                "status": status,
                "already": _ALREADY.get(status, "denied"),
                "args": args_dict,
                "ts": _utc_iso(),
            }
        )

        # No announcement here. The card already exists — the dispatcher
        # opened it and ``tool_approval_required`` above flipped it to
        # awaiting-approval — and the dispatcher closes it on every exit,
        # including the denial it is about to return.
        return GateDecision(
            invocation_id=invocation_id,
            status=status,
            args=args_dict,
            tier=tier,
            policy=policy,
        )

    # -- resolve from the browser -------------------------------------------

    def resolve(
        self,
        *,
        invocation_id: str,
        decision: str,
        edited_args: Optional[Mapping[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Resolve a pending invocation.

        ``decision`` must be one of ``approve`` | ``deny`` | ``edit``.
        Edited args replace the original args before execution. Returns
        ``{"ok": True}`` on success; ``{"ok": True, "already":
        "approved"|"denied"}`` when the call was decided before (see the
        comment inside); a structured error otherwise.

        ``session_id`` — the session the caller is authorised for (the
        browser's per-session bearer). An invocation of ANOTHER session is
        answered as unknown: one session's token must not decide another
        session's call. ``None`` (in-process callers) skips the check.
        """
        if decision not in {"approve", "deny", "edit"}:
            return {"ok": False, "error": "bad_decision", "decision": decision}

        # IDEMPOTENT (owner ruling 2026-10-14: a second approve must never
        # fail). The FIRST decision wins and every later one — a double
        # click, a key repeat, a stale card from a replay — answers what
        # that decision was, as a success. The check and the write happen
        # under one lock: two near-simultaneous calls used to both pass the
        # lookup, and the second overwrote the first's decision before the
        # waiter woke (approve-then-deny could run a denied call).
        with self._lock:
            pending = self._pending.get(invocation_id)
            if pending is not None and session_id and pending.session_id != session_id:
                pending = None
                foreign = True
            else:
                foreign = False
            if pending is not None and pending.decision is None:
                pending.decision = decision
                if decision == "edit":
                    pending.edited_args = dict(edited_args or {})
                first = True
            else:
                first = False
        if foreign:
            return {"ok": False, "error": "unknown_invocation"}
        if pending is not None and not first:
            status = {"approve": "approved", "deny": "denied", "edit": "edited"}.get(
                pending.decision or "", "denied"
            )
            return self._already(invocation_id, pending.session_id, status)
        if pending is None:
            return self._resolve_settled(invocation_id, session_id)
        # Cross-loop safety: when the consult coroutine is awaiting on a
        # loop different from the caller's (e.g. the consult ran on the
        # MCP HTTP dispatcher loop and resolve() arrives from the
        # FastAPI request loop on a different thread), setting the
        # asyncio.Event directly is undefined. Schedule the .set() onto
        # the consult's loop via call_soon_threadsafe — falls back to a
        # direct set() when the caller IS on the consult's loop.
        target_loop = pending.loop
        if target_loop is not None and target_loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is target_loop:
                pending.event.set()
            else:
                target_loop.call_soon_threadsafe(pending.event.set)
        else:
            pending.event.set()
        return {
            "ok": True,
            "invocation_id": invocation_id,
            "decision": decision,
            "session_id": pending.session_id,
        }

    def _remember_resolved(self, invocation_id: str, session_id: str, status: str) -> None:
        with self._lock:
            self._resolved[invocation_id] = (session_id, status)
            self._resolved.move_to_end(invocation_id)
            while len(self._resolved) > _RESOLVED_MEMORY:
                self._resolved.popitem(last=False)

    @staticmethod
    def _already(invocation_id: str, session_id: str, status: str) -> dict[str, Any]:
        return {
            "ok": True,
            "invocation_id": invocation_id,
            "session_id": session_id,
            "already": _ALREADY.get(status, "denied"),
            "status": status,
        }

    def _resolve_settled(
        self, invocation_id: str, session_id: Optional[str]
    ) -> dict[str, Any]:
        """Answer a decision for a call nobody is waiting on any more.

        Memory first (decided in this process), then the audit row (decided
        before a restart, or pushed out of memory). A row whose decision was
        never written is an ask whose waiter died with its process: nothing
        will ever run it, so it reads as ``expired`` (= denied), and the
        resolution is announced so the transcript stops re-asking on replay.
        No row at all is a genuinely unknown id.
        """
        with self._lock:
            hit = self._resolved.get(invocation_id)
        if hit is not None:
            owner, status = hit
            if session_id and owner != session_id:
                return {"ok": False, "error": "unknown_invocation"}
            return self._already(invocation_id, owner, status)
        row = _invocation_row(invocation_id)
        if row is None or (session_id and row.get("session_id") != session_id):
            return {"ok": False, "error": "unknown_invocation"}
        owner = str(row.get("session_id") or "")
        status = str(row.get("approval_status") or "")
        if row.get("approved_at") and status in _ALREADY:
            self._remember_resolved(invocation_id, owner, status)
            return self._already(invocation_id, owner, status)
        if status in {"agentic_auto"} or (status == "auto" and row.get("executed_at")):
            # Never asked (auto / agentic) and already ran.
            return self._already(invocation_id, owner, "approved")
        # Placeholder row, waiter gone: expired.
        self._remember_resolved(invocation_id, owner, "expired")
        self._emit(
            {
                "type": "tool_approval_resolved",
                "session_id": owner,
                "invocation_id": invocation_id,
                "tool_name": row.get("tool_name"),
                "status": "expired",
                "already": "denied",
                "ts": _utc_iso(),
            }
        )
        return self._already(invocation_id, owner, "expired")

    def settled_status(self, invocation_id: str) -> Optional[str]:
        """The final status of a call no one is waiting on, else ``None``.

        ``None`` while the call is still pending (somebody may yet decide).
        Used by the SSE replay to close an ask whose resolution never made
        it into the transcript (the process died between ask and decision).
        """
        with self._lock:
            if invocation_id in self._pending:
                return None
            hit = self._resolved.get(invocation_id)
        if hit is not None:
            return hit[1]
        row = _invocation_row(invocation_id)
        if row is None:
            return "expired"
        status = str(row.get("approval_status") or "")
        if row.get("approved_at") and status in _ALREADY:
            return status
        if status == "auto" and row.get("executed_at"):
            return "approved"
        return "expired"

    # -- audit + cache --------------------------------------------------

    def _session_already_approved(self, session_id: str, tool_name: str) -> bool:
        with self._lock:
            return tool_name in self._approved_once.get(session_id, set())

    def reset_session(self, session_id: str) -> None:
        with self._lock:
            self._approved_once.pop(session_id, None)
            for inv_id in list(self._pending.keys()):
                if self._pending[inv_id].session_id == session_id:
                    pending = self._pending.pop(inv_id)
                    pending.decision = "deny"
                    loop = pending.loop
                    if loop is not None and loop.is_running():
                        try:
                            running = asyncio.get_running_loop()
                        except RuntimeError:
                            running = None
                        if running is loop:
                            pending.event.set()
                        else:
                            loop.call_soon_threadsafe(pending.event.set)
                    else:
                        pending.event.set()

    def pending_for_session(self, session_id: str) -> list[dict[str, Any]]:
        # A snapshot leaves the process (status route, bridge_stream_status):
        # redacted arguments only — the waiting call keeps its real ones.
        from okuro.keyring.redact import redact_tool_args

        with self._lock:
            return [
                {
                    "invocation_id": p.invocation_id,
                    # Same pairing as _emit — a reader that keys by call_id
                    # (the whole browser side) must find one here too.
                    "call_id": p.invocation_id,
                    "tool_name": p.tool_name,
                    "tier": p.tier,
                    "policy": p.policy,
                    "args": redact_tool_args(p.tool_name, dict(p.args)),
                    "created_at": p.created_at,
                }
                for p in self._pending.values()
                if p.session_id == session_id
            ]

    # -- DB writers ----------------------------------------------------------

    def _record_invocation(
        self,
        *,
        invocation_id: str,
        session_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        approval_status: str,
        approved_at: Optional[str],
        placeholder: bool = False,
    ) -> None:
        """Insert one tool_invocations row.

        ``placeholder=True`` is used for ask-* policies: the row gets a
        provisional ``approval_status='auto'`` so we have a stable PK
        when the SSE event fires; the final status is patched by
        :meth:`_update_invocation_status` once the user decides. We pin
        to 'auto' temporarily because the schema CHECK constraint pins
        the closed vocabulary — anything outside the 5 valid values
        would fail the INSERT.
        """
        # When the placeholder is being written, we still record it so
        # the audit reflects 'something was asked'. The final state is
        # patched in _update_invocation_status. To respect the CHECK
        # constraint we record provisional 'auto' and then update.
        record_invocation(
            invocation_id=invocation_id,
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            approval_status=approval_status if not placeholder else "auto",
            approved_at=approved_at,
            executed_at=None,
            result=None,
            error=None,
            cost_ms=None,
        )

    def _update_invocation_status(
        self,
        *,
        invocation_id: str,
        approval_status: str,
        approved_at: Optional[str],
        edited_args: Optional[Mapping[str, Any]] = None,
    ) -> None:
        update_invocation(
            invocation_id=invocation_id,
            approval_status=approval_status,
            approved_at=approved_at,
            args=edited_args,
        )


# ---------------------------------------------------------------------------
# Stand-alone audit-writer helpers (also used from the dispatcher to
# stamp the final executed_at / result / error / cost_ms).
# ---------------------------------------------------------------------------


def record_invocation(
    *,
    invocation_id: str,
    session_id: str,
    tool_name: str,
    args: Mapping[str, Any],
    approval_status: str,
    approved_at: Optional[str] = None,
    executed_at: Optional[str] = None,
    result: Optional[str] = None,
    error: Optional[str] = None,
    cost_ms: Optional[int] = None,
) -> None:
    """Insert one ``tool_invocations`` row. Idempotent on PK collision."""
    try:
        from okuro.db import get_db
    except Exception:  # noqa: BLE001
        logger.debug("approval_gate: db unavailable, skipping audit write")
        return

    # NO SECRET VALUE IN THE AUDIT TABLE (okuro.keyring.redact).
    from okuro.keyring.redact import redact_text, redact_tool_args

    try:
        payload = json.dumps(redact_tool_args(tool_name, dict(args)), default=str)
    except Exception:  # noqa: BLE001
        payload = json.dumps({"_unencodable": True})
    result = redact_text(result)
    error = redact_text(error)

    db = get_db()
    try:
        with db.write():
            db.execute(
                """
                INSERT OR REPLACE INTO tool_invocations (
                    id, session_id, tool_name, args,
                    approval_status, approved_at, executed_at,
                    result, error, cost_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invocation_id,
                    session_id,
                    tool_name,
                    payload,
                    approval_status,
                    approved_at,
                    executed_at,
                    result,
                    error,
                    cost_ms,
                ),
            )
    except Exception:  # noqa: BLE001
        logger.exception("approval_gate: insert invocation failed")


def update_invocation(
    *,
    invocation_id: str,
    approval_status: Optional[str] = None,
    approved_at: Optional[str] = None,
    executed_at: Optional[str] = None,
    result: Optional[str] = None,
    error: Optional[str] = None,
    cost_ms: Optional[int] = None,
    args: Optional[Mapping[str, Any]] = None,
) -> None:
    """Patch a tool_invocations row by id. Only non-None fields are written."""
    try:
        from okuro.db import get_db
    except Exception:  # noqa: BLE001
        return

    # NO SECRET VALUE IN THE AUDIT TABLE (okuro.keyring.redact).
    from okuro.keyring.redact import redact_text, redact_tool_args

    result = redact_text(result)
    error = redact_text(error)
    fields: dict[str, Any] = {}
    if approval_status is not None:
        fields["approval_status"] = approval_status
    if approved_at is not None:
        fields["approved_at"] = approved_at
    if executed_at is not None:
        fields["executed_at"] = executed_at
    if result is not None:
        fields["result"] = result
    if error is not None:
        fields["error"] = error
    if cost_ms is not None:
        fields["cost_ms"] = cost_ms
    if args is not None:
        row = _invocation_row(invocation_id) or {}
        try:
            fields["args"] = json.dumps(
                redact_tool_args(row.get("tool_name"), dict(args)), default=str
            )
        except Exception:  # noqa: BLE001
            fields["args"] = "{}"
    if not fields:
        return

    cols = ", ".join(f"{k} = ?" for k in fields)
    params = list(fields.values()) + [invocation_id]
    db = get_db()
    try:
        with db.write():
            db.execute(
                f"UPDATE tool_invocations SET {cols} WHERE id = ?",
                tuple(params),
            )
    except Exception:  # noqa: BLE001
        logger.exception("approval_gate: update invocation failed")


def _invocation_row(invocation_id: str) -> Optional[dict[str, Any]]:
    """One tool_invocations row by id, or ``None`` (missing / no DB)."""
    try:
        from okuro.db import get_db

        row = get_db().fetchone(
            "SELECT id, session_id, tool_name, approval_status, approved_at, executed_at "
            "FROM tool_invocations WHERE id = ?",
            (invocation_id,),
        )
    except Exception:  # noqa: BLE001
        logger.debug("approval_gate: invocation row lookup failed", exc_info=True)
        return None
    return dict(row) if row else None


def list_invocations(
    session_id: str, limit: int = 50
) -> list[dict[str, Any]]:
    """Return the tool_invocations rows for ``session_id`` (newest first)."""
    try:
        from okuro.db import get_db
    except Exception:  # noqa: BLE001
        return []
    db = get_db()
    try:
        rows = db.fetchall(
            """
            SELECT id, session_id, tool_name, args, approval_status,
                   approved_at, executed_at, result, error, cost_ms
            FROM tool_invocations
            WHERE session_id = ?
            ORDER BY COALESCE(executed_at, approved_at, id) DESC
            LIMIT ?
            """,
            (session_id, max(1, min(limit, 500))),
        )
    except Exception:  # noqa: BLE001
        logger.exception("approval_gate: list_invocations failed")
        return []
    return [dict(r) for r in rows]


def _expires_at(timeout_sec: float) -> str:
    return time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + timeout_sec)
    )


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------


_gate: Optional[ApprovalGate] = None
_gate_lock = threading.Lock()


def get_gate() -> ApprovalGate:
    """Return the process-local ApprovalGate, creating on first call."""
    global _gate
    with _gate_lock:
        if _gate is None:
            _gate = ApprovalGate()
    return _gate


def reset_gate_for_tests() -> None:
    global _gate
    with _gate_lock:
        _gate = None


def declined_detail(tool_name: str, status: str) -> str:
    """What the AGENT is told when a call did not run because of the gate.

    Plain words, no tier or policy: the agent repeats what it is told, and in
    okuro's chat that turned into "denied under its approval policy
    (shell-write, ask-every)" in front of the user (measured 2026-11-05). The
    structured fields stay on the payload for logs; this is the sentence.
    """
    if status == "timeout":
        return f"Nobody answered the request to use {tool_name} in time, so it did not run."
    if status == "denied":
        # NO TOOL NAME IN THE SENTENCE. Measured on the panel 2026-11-05:
        # agy (gemini-3.8-flash-low) read "said not now to note_delete" back
        # as "permission was denied for `note_delete`"; claude and codex
        # paraphrased. The name stays on the payload's own field.
        return (
            "The user said not now, so it did not run. Tell them in plain words "
            "what did not happen (\"Okay, I won't delete it.\") without naming "
            "tools, permissions or approvals, and do not retry unless they ask."
        )
    return f"{tool_name} did not run ({status})."


# ---------------------------------------------------------------------------
# Per-session AUTO-APPROVE (sessions_inline.auto_approve, migration 245)
# ---------------------------------------------------------------------------


def session_auto_approve(session_id: Optional[str]) -> bool:
    """True when the owner switched this session to auto-approve.

    Read on every ASK (never cached — the switch is flipped mid-session and
    must hold from the next call). False on any error or missing row: the
    card then asks, which is the fail-safe direction.
    """
    if not session_id:
        return False
    try:
        from okuro.db import get_db

        row = get_db().fetchone(
            "SELECT auto_approve FROM sessions_inline WHERE id = ?",
            (session_id,),
        )
    except Exception:  # noqa: BLE001 — a missing column (pre-245 db) is "off"
        return False
    return bool(row and int(row["auto_approve"] or 0) == 1)


def set_session_auto_approve(session_id: str, on: bool) -> int:
    """Write the switch. Switching ON also approves every card that is
    waiting in this session right now — "auto-approve" with a card still
    asking would be two answers at once. Returns how many it released.
    Raises LookupError for an unknown session.
    """
    from okuro.db import get_db

    db = get_db()
    with db.write():
        cur = db.execute(
            "UPDATE sessions_inline SET auto_approve = ? WHERE id = ?",
            (1 if on else 0, session_id),
        )
    if getattr(cur, "rowcount", 1) == 0:
        raise LookupError(session_id)
    if not on:
        return 0
    gate = get_gate()
    released = 0
    for pending in gate.pending_for_session(session_id):
        out = gate.resolve(
            invocation_id=pending["invocation_id"],
            decision="approve",
            session_id=session_id,
        )
        if out.get("ok") and not out.get("already"):
            released += 1
    return released


__all__ = [
    "ApprovalGate",
    "GateDecision",
    "current_inline_session_id",
    "get_gate",
    "list_invocations",
    "record_invocation",
    "reset_gate_for_tests",
    "declined_detail",
    "session_auto_approve",
    "set_session_auto_approve",
    "update_invocation",
]
