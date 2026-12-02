# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: CodexStreamAdapter — spawn-per-turn codex CLI subprocess + unified-event translator.
# index:
#   imports
#   def translate_codex_event
#   def resolve_codex_model
#   def okuro_global_server_keys
#   def inline_mcp_server_name
#   def inline_bearer_env_name
#   def needs_rmcp_flag
#   def turn_scoped_ids
#   class CodexStreamAdapter
# AGENT_HEADER_END -->
"""Codex CLI streaming adapter for inline web sessions.

Codex shares gemini's spawn-per-turn semantics (contract §1.1, §7-B) but
differs in two important ways from the gemini adapter:

  1. Codex assigns its own thread_id on the first turn (emitted as
     ``thread.started.thread_id`` in the JSONL stream). Subsequent turns
     must use ``codex exec resume <thread_id> --json``. The adapter
     captures that id from the stream and exposes it via the
     :attr:`thread_id` property; the registry persists it to
     ``sessions_inline.provider_session_id`` so a backend restart can
     resume the same conversation.

  2. The inline okuro MCP server is injected PER-SPAWN via ``-c`` config
     overrides (not a persistent ``codex mcp add`` registration, which
     leaks one entry per session into the global ``~/.codex/config.toml``
     forever). Codex builds before 0.163 only complete the streamable-HTTP
     handshake when ``experimental_use_rmcp_client=true`` is set, so that
     flag ships alongside the server table unless the installed codex is
     known to ignore it (:func:`needs_rmcp_flag`):
     ``-c experimental_use_rmcp_client=true``,
     ``-c mcp_servers.<key>.url="…/mcp/v1/"``,
     ``-c mcp_servers.<key>.bearer_token_env_var="OKURO_INLINE_BEARER_<short>"``.
     The bearer itself is env-var-indirect: codex reads it from that env
     var at spawn time; the adapter sets it in ``_build_env``. The server
     key is session-unique so it never collides with the user's own
     ``[mcp_servers.okuro]`` stdio entry in the global config — and that
     same global entry is SHADOWED for the spawn (see
     :func:`okuro_global_server_keys`), because not colliding is exactly
     what left two okuro surfaces live at once.

Sandbox decision (contract Q5, recommendation A): inline sessions
always run with sandbox ``workspace-write`` — passed as
``-c sandbox_mode="workspace-write"``, because ``codex exec resume`` has no
``--sandbox`` flag (codex-cli 0.163.0). The okuro tier matrix
inside the MCP middleware is the primary gate for okuro tool calls;
the codex sandbox is the backstop for the CLI's built-in shell
tooling. ``--skip-git-repo-check`` is set so inline sessions work
outside a git workspace.

Per-turn invocation (verified against codex-cli 0.163.0):

  First turn:
    ``codex exec --json -c sandbox_mode="workspace-write" --skip-git-repo-check
        --dangerously-bypass-approvals-and-sandbox -m <model> "<msg>"``

  Subsequent turns (thread_id assigned by first turn):
    ``codex exec resume <thread_id> --json -c sandbox_mode="workspace-write"
        --skip-git-repo-check
        --dangerously-bypass-approvals-and-sandbox -m <model> "<msg>"``

The ``--dangerously-bypass-approvals-and-sandbox`` is intentional: we
gate at okuro's MCP layer, not codex's. Contract §1.4.

Stderr discipline matches gemini/claude: tee to transcript, never to
the SSE stream.

Item-level events only: ``thread.started`` / ``turn.started`` /
``item.completed`` / ``turn.completed`` — no token deltas (contract Q3).
No partial tool arguments either: an ``mcp_tool_call`` item arrives whole,
so codex never emits ``tool_input_delta`` and the browser renders a call at
its ``tool_call_start`` (no simulated growth).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import signal
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from okuro.keyring.redact import redact_event

from .announce import AdapterAnnouncementFilter, AnnouncementPolicy
from .claude import turn_end_event
from .failure import StderrTail, turn_failed_event

logger = logging.getLogger(__name__)


async def _guarded_spawn(*cmd, **kwargs):
    """Default subprocess factory: okuro.orchestrator.product_guard.spawn."""
    from okuro.orchestrator.product_guard import spawn

    return await spawn(*cmd, **kwargs)


#: What a codex shell command is called on the unified event stream. Codex's
#: own item type is ``command_execution``; "shell" is what it IS, and the
#: dispatcher matches tool names by equality (``artifact_write``), so this
#: must not collide with an okuro tool name.
COMMAND_EXECUTION_TOOL_NAME = "shell"


# ---------------------------------------------------------------------------
# Translator (pure function — easy to unit-test in isolation)
# ---------------------------------------------------------------------------


def _command_execution_start(item: dict, envelope: Any) -> dict:
    """The ``tool_call_start`` for one codex shell command.

    Shared by the ``item.started`` branch and nothing else today; it is a
    function so the start's shape has one definition if a second caller
    ever appears.
    """
    return envelope(
        {
            "type": "tool_call_start",
            "call_id": item.get("call_id") or item.get("id"),
            "tool_name": COMMAND_EXECUTION_TOOL_NAME,
            "args": {"command": item.get("command")},
            # Same wave-2 placeholder every adapter uses. It is NOT a claim
            # that a shell command is read-only — okuro's approval gate sits
            # on its own /mcp/v1 mount and never sees codex's built-in
            # shell, so there is no tier to report. Do not "correct" this to
            # "write": that would imply a gate that does not exist.
            "tier": "read",
            "mcp_server": None,
        }
    )


def translate_codex_event(raw: dict, *, seq: int, session_id: str, ts: str) -> list[dict]:
    """Translate one codex `exec --json` line into unified events.

    Pure function: no I/O, no clock reads. Mirrors the claude / gemini
    translator structure.

    Codex event shapes (contract §1.2):

      ``{"type":"thread.started", "thread_id":"…"}``
      ``{"type":"turn.started"}``
      ``{"type":"item.completed", "item":{"id":"…", "type":"agent_message", "text":"…"}}``
      ``{"type":"item.completed", "item":{"id":"…", "type":"function_call", "name":"…", "arguments":"…"}}``
      ``{"type":"item.completed", "item":{"id":"…", "type":"function_call_output", "output":"…", "call_id":"…"}}``
      ``{"type":"item.completed", "item":{"id":"…", "type":"mcp_tool_call", "server":"…", "tool":"…", "arguments":{…}, "result":{"content":[…]}, "status":"completed"}}``
      ``{"type":"turn.completed", "usage":{"input_tokens":…, "output_tokens":…}}``
      ``{"type":"turn.failed", "error":{"message":"…"}}``
      ``{"type":"error", "error":"…"}`` / ``{"type":"error","message":"…"}``

    WHAT CODEX EMITS AND WHAT THIS TRANSLATES ARE NOT THE SAME SET, and the
    gap is silent — an unhandled shape is a no-op, indistinguishable from a
    CLI that never said anything. Read against the vendor's own
    ``codex-rs/exec/src/exec_events.rs`` (``ThreadEvent`` /
    ``ThreadItemDetails``) and confirmed live on codex 0.159.0 on 2026-09-30:

    ====================  ==========  ===================================
    codex emits           translated  note
    ====================  ==========  ===================================
    thread.started        yes
    turn.started          no-op       deliberate; turn boundaries are
                                      inferred from the surrounding pair
    turn.completed        yes         usage only — the turn's END marker
                                      (claude.turn_end_event) is the
                                      adapter's, at the spawn's exit, so a
                                      turn that fails ends too
    turn.failed           yes         ADDED 2026-09-30. It carries the
                                      provider's own verdict; dropping it
                                      is why a failing codex turn used to
                                      surface as "exited rc=1" and nothing
                                      more, with the reason only readable
                                      by re-running codex by hand.
    item.started          partial     command_execution only — every other
                                      item type stays a no-op here, which
                                      is what keeps mcp_tool_call from
                                      emitting a duplicate start.
    item.updated          no-op       progress only, no terminal fact
    item.completed        partial     see the item table
    error                 yes
    ====================  ==========  ===================================

    Item types inside ``item.started`` / ``item.completed``:

    ====================  ==========  ===================================
    agent_message         yes
    command_execution     yes         ADDED 2026-09-30. Shell work a codex
                                      session ran was absent from the
                                      okuro transcript entirely, which is
                                      why a smoke transcript could look
                                      emptier than the rollout file.
    mcp_tool_call         yes
    error                 yes         ADDED 2026-09-30. A NON-FATAL error
                                      item — codex 0.159.0 reports a bad
                                      ``--model`` here first, before the
                                      fatal ``error`` event.
    reasoning             no          NOT A DEFECT — a summary of the
                                      model's thinking; no unified event
                                      type owns it and inventing one is a
                                      contract change, not a translator
                                      branch.
    file_change           no          KNOWN GAP, out of scope 2026-09-30
    web_search            no          KNOWN GAP, out of scope 2026-09-30
    todo_list             no          KNOWN GAP, out of scope 2026-09-30
    function_call         yes         NOT in the current vendor enum. Kept
    function_call_output  yes         for older codex builds — check the
                                      installed version before removing.
    ====================  ==========  ===================================

    Unknown shapes → no-op; raw line still hits the transcript.
    """
    if not isinstance(raw, dict):
        return []

    kind = raw.get("type")
    out: list[dict] = []

    def _envelope(payload: dict) -> dict:
        evt: dict[str, Any] = {
            "type": payload["type"],
            "session_id": session_id,
            "seq": seq + len(out),
            "ts": ts,
        }
        for key, value in payload.items():
            if key == "type":
                continue
            evt[key] = value
        return evt

    # --- thread.started -----------------------------------------------
    if kind == "thread.started":
        out.append(
            _envelope(
                {
                    "type": "status",
                    "state": "running",
                    "detail": {
                        "subtype": "thread_started",
                        "codex_thread_id": raw.get("thread_id"),
                    },
                }
            )
        )
        return out

    # --- turn.started -------------------------------------------------
    if kind == "turn.started":
        # No unified equivalent — turn boundaries are inferred from
        # the surrounding user_echo + assistant message_stop pair. We
        # could emit a 'status:running' here, but the noise outweighs
        # the value. Stays a no-op.
        return out

    # --- item.started -------------------------------------------------
    if kind == "item.started":
        # ONE item type only. A shell command is the sole item whose START
        # is worth an event: MEASURED on codex 0.159.0, `item.started`
        # arrives with `status: "in_progress"` and `exit_code: null`, and
        # `item.completed` can be minutes later for a build or a test run —
        # so pairing start with done is the difference between a live card
        # and a session that looks idle while it works. Every other item
        # type stays a no-op here on purpose; mcp_tool_call in particular
        # synthesises its own matched pair from `item.completed` and would
        # emit a duplicate start if this branch claimed it.
        item = raw.get("item") or {}
        if not isinstance(item, dict) or item.get("type") != "command_execution":
            return out
        out.append(_command_execution_start(item, _envelope))
        return out

    # --- item.completed -----------------------------------------------
    if kind == "item.completed":
        item = raw.get("item") or {}
        if not isinstance(item, dict):
            return out
        itype = item.get("type")
        item_id = item.get("id")

        if itype == "agent_message":
            text = item.get("text") or item.get("content") or ""
            out.append(
                _envelope(
                    {
                        "type": "message_start",
                        "message_id": item_id,
                        "role": "assistant",
                    }
                )
            )
            out.append(
                _envelope(
                    {
                        "type": "message_stop",
                        "message_id": item_id,
                        "text": text if isinstance(text, str) else json.dumps(text),
                        "stop_reason": item.get("stop_reason"),
                    }
                )
            )
            return out

        if itype == "function_call":
            args_raw = item.get("arguments")
            # codex serialises function arguments as a JSON string; parse
            # so the unified event surfaces a structured object.
            if isinstance(args_raw, str):
                try:
                    args = json.loads(args_raw)
                except (TypeError, ValueError):
                    args = {"_raw": args_raw}
            elif isinstance(args_raw, dict):
                args = args_raw
            else:
                args = {}
            out.append(
                _envelope(
                    {
                        "type": "tool_call_start",
                        "call_id": item.get("call_id") or item_id,
                        "tool_name": item.get("name"),
                        "args": args,
                        "tier": "read",
                        "mcp_server": item.get("mcp_server"),
                    }
                )
            )
            return out

        if itype == "function_call_output":
            output = item.get("output")
            is_error = bool(item.get("is_error") or item.get("error"))
            out.append(
                _envelope(
                    {
                        "type": "tool_call_done",
                        "call_id": item.get("call_id") or item_id,
                        "outcome": "error" if is_error else "auto",
                        "result": output,
                        "error": (output if is_error else None),
                        "duration_ms": item.get("duration_ms"),
                    }
                )
            )
            return out

        if itype == "mcp_tool_call":
            # Codex 0.142 reports MCP tool calls as a SINGLE item that
            # transitions item.started(in_progress) → item.completed. The
            # fields differ from function_call/function_call_output: `tool`
            # (not `name`), `server` (not `mcp_server`), `arguments` already a
            # dict, and a `result` MCP envelope {"content":[{type,text}]}.
            # We emit a matched tool_call_start + tool_call_done pair off the
            # single completed item (call_id = the stable item id) so the
            # streaming dispatcher can pair them and trigger the reviewer on
            # artifact_write. Without this the whole codex MCP tool surface is
            # invisible to the engine: no review, no FE feed, await_review
            # polls forever. item.started for mcp_tool_call stays a no-op to
            # avoid a duplicate start.
            args_raw = item.get("arguments")
            if isinstance(args_raw, str):
                try:
                    args = json.loads(args_raw)
                except (TypeError, ValueError):
                    args = {"_raw": args_raw}
            elif isinstance(args_raw, dict):
                args = args_raw
            else:
                args = {}
            call_id = item.get("call_id") or item_id
            status = item.get("status")
            err = item.get("error")
            is_error = bool(err) or status in {"failed", "error"}
            # Normalise the MCP result envelope to the TextContent-list shape
            # _extract_artifact_id (and claude's tool_call_done) already speak.
            raw_result = item.get("result")
            if isinstance(raw_result, dict) and isinstance(
                raw_result.get("content"), list
            ):
                result_payload: Any = raw_result["content"]
            else:
                result_payload = raw_result
            out.append(
                _envelope(
                    {
                        "type": "tool_call_start",
                        "call_id": call_id,
                        "tool_name": item.get("tool") or item.get("name"),
                        "args": args,
                        "tier": "read",
                        "mcp_server": item.get("server") or item.get("mcp_server"),
                    }
                )
            )
            out.append(
                _envelope(
                    {
                        "type": "tool_call_done",
                        "call_id": call_id,
                        "outcome": "error" if is_error else "auto",
                        "result": result_payload,
                        "error": (err or (result_payload if is_error else None)),
                        "duration_ms": item.get("duration_ms"),
                    }
                )
            )
            return out

        if itype == "command_execution":
            # SHELL WORK USED TO BE INVISIBLE. codex 0.159.0's exec sandbox
            # reports every command it runs as this item type, and with no
            # branch for it the okuro transcript showed an agent that
            # thought and spoke but never touched the machine.
            #
            # Shape MEASURED on 0.159.0, not inferred:
            #   started   command="/bin/bash -lc 'echo hi'"
            #             aggregated_output="" exit_code=null
            #             status="in_progress"
            #   completed same command, aggregated_output="hi\n"
            #             exit_code=0 status="completed"
            #
            # `aggregated_output` is stdout and stderr interleaved, which is
            # what a reader wants and the only form codex offers.
            #
            # MEASURED for a command that fails: `ls` on a missing path came
            # back status="failed" WITH exit_code=2 — so codex's own status
            # is a truthful discriminator and is read first. The extra
            # `bool(exit_code)` test is defensive redundancy for a build that
            # reports the code without moving the status; it has NOT been
            # observed doing that, and it is cheap insurance against a silent
            # "a failed build looked like a clean tool call".
            #
            # THE START COMES FROM `item.started`, NOT FROM HERE. The vendor
            # guarantees the pair ("the item starts when the command is
            # spawned, and completes when the process exits" —
            # ThreadItemDetails::CommandExecution), so synthesising a second
            # start here would duplicate the card. `tool_name` rides along
            # anyway because the browser's reducer materialises a card from a
            # start-less done (SSE reconnect replay, bus jitter) and names it
            # from this field.
            exit_code = item.get("exit_code")
            failed = item.get("status") in {"failed", "error"} or bool(exit_code)
            output = item.get("aggregated_output")
            out.append(
                _envelope(
                    {
                        "type": "tool_call_done",
                        "call_id": item.get("call_id") or item_id,
                        "tool_name": COMMAND_EXECUTION_TOOL_NAME,
                        "outcome": "error" if failed else "auto",
                        "result": output,
                        "error": (output if failed else None),
                        "duration_ms": item.get("duration_ms"),
                        "exit_code": exit_code,
                    }
                )
            )
            return out

        if itype == "error":
            # A NON-FATAL error item, distinct from the fatal top-level
            # `error` event. MEASURED on codex 0.159.0: a bad `--model`
            # produces this FIRST ("Model metadata for `…` not found.
            # Defaulting to fallback metadata"), and only then the fatal
            # 400. Dropping it discarded the earliest and most specific
            # warning codex gives.
            out.append(
                _envelope(
                    {
                        "type": "error",
                        "code": "item_error",
                        "message": item.get("message") or item.get("error") or "",
                        "recoverable": True,
                        "detail": {"item_id": item_id, "source": "item.completed"},
                    }
                )
            )
            return out

        # Unknown item type — no-op (caller still archives the raw line).
        # See the table in this function's docstring for which types that
        # silently covers; the no-op is a decision per type, not an oversight.
        return out

    # --- turn.completed -----------------------------------------------
    if kind == "turn.completed":
        usage = raw.get("usage") or {}
        if usage:
            out.append(
                _envelope(
                    {
                        "type": "usage",
                        # turn.completed IS the terminal accounting for codex —
                        # same role claude's `result` plays, so it carries the
                        # same marker and the dispatcher treats both alike.
                        "final": True,
                        "input_tokens": usage.get("input_tokens", 0),
                        "output_tokens": usage.get("output_tokens", 0),
                        # Present on codex builds that report caching; absent
                        # ones read 0, which is honest rather than missing.
                        "cache_read_input_tokens": usage.get(
                            "cached_input_tokens",
                            usage.get("cache_read_input_tokens", 0),
                        ),
                        "cache_creation_input_tokens": usage.get(
                            "cache_creation_input_tokens", 0
                        ),
                        "cost_usd": 0,  # subscription — contract §9
                    }
                )
            )
        return out

    # --- turn.failed --------------------------------------------------
    if kind == "turn.failed":
        # THE EVENT THAT WAS COSTING REAL TIME. Until 2026-09-30 this shape
        # had no branch at all, so a failing codex turn reached the stream
        # as `_wait_turn`'s bare "codex turn exited rc=1" — and codex's own
        # verdict, which it had already written to stdout, was discarded.
        #
        # MEASURED on codex 0.159.0 with a bogus `-m`:
        #   {"type":"turn.failed","error":{"message":"{\"type\":\"error\",
        #    \"status\":400,...\"The 'x' model is not supported when using
        #    Codex with a ChatGPT account.\"}"}}
        #
        # `error` is an object (ThreadErrorEvent), not a string — reading it
        # as a string is the mistake this branch exists to not make. The
        # message is frequently a JSON document the provider returned; it is
        # passed through verbatim rather than parsed, because guessing at
        # someone else's error envelope is how the reason gets lost twice.
        #
        # `rc=None` is deliberate: the turn has not exited yet, and claiming
        # an exit code here would be inventing one.
        err = raw.get("error")
        if isinstance(err, dict):
            reason = err.get("message") or err.get("error") or ""
        else:
            reason = str(err or "")
        out.append(
            _envelope(
                turn_failed_event(
                    cli="codex",
                    rc=None,
                    reason=reason,
                    detail={"source": "turn.failed"},
                )
            )
        )
        return out

    # --- error (defensive) --------------------------------------------
    if kind == "error":
        out.append(
            _envelope(
                {
                    "type": "error",
                    "code": raw.get("code", "codex_error"),
                    "message": raw.get("error") or raw.get("message") or "",
                    "recoverable": False,
                }
            )
        )
        return out

    return out


# ---------------------------------------------------------------------------
# MCP attachment helpers — best-effort wrappers around the codex CLI
# ---------------------------------------------------------------------------


def _codex_config_path() -> Path:
    """The config file the SPAWNED codex will read.

    ``_build_env`` strips every ``CODEX*`` var from the child environment,
    so ``CODEX_HOME`` never reaches codex and it always falls back to
    ``~/.codex``. Resolving from the same place keeps this function honest
    about what the child will actually see.
    """
    return Path.home() / ".codex" / "config.toml"


def resolve_codex_model(config_path: Optional[Path] = None) -> str:
    """The model codex is configured to use, read from the user's own config.

    This used to be the literal ``gpt-5-codex``. On a ChatGPT-account
    install that name is not servable and the turn dies on the first
    request with, verbatim::

        {"type":"error","status":400,"error":{"type":"invalid_request_error",
         "message":"The 'gpt-5-codex' model is not supported when using Codex
         with a ChatGPT account."}}

    while ``~/.codex/config.toml`` names the model the account really has.
    A per-provider literal can only ever be right by luck; the user's
    config is the fact.

    Returns ``""`` when nothing is configured, which makes
    :meth:`CodexStreamAdapter._build_cmd` emit no ``-m`` at all and lets
    codex pick its own default. Unreadable or malformed config degrades to
    the same empty string — never to a guess.

    NOT the tier map. ``okuro.bridge.config`` encodes codex TIERS as
    ``model_reasoning_effort=<level>`` directives passed via ``-c``, never
    as model names; the two must not be conflated.
    """
    path = config_path or _codex_config_path()
    try:
        import tomllib

        with open(path, "rb") as fh:
            doc = tomllib.load(fh)
    except (OSError, ValueError):
        return ""

    if not isinstance(doc, dict):
        return ""

    # An active `profile = "<name>"` wins over the top-level model — that is
    # codex's own precedence, and a profile is how a user pins a different
    # model without touching the default.
    profile = doc.get("profile")
    if isinstance(profile, str) and profile:
        profiles = doc.get("profiles")
        if isinstance(profiles, dict):
            entry = profiles.get(profile)
            if isinstance(entry, dict):
                model = entry.get("model")
                if isinstance(model, str) and model.strip():
                    return model.strip()

    model = doc.get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return ""


def okuro_global_server_keys() -> tuple[str, ...]:
    """``mcp_servers`` keys okuro's own installer writes to codex's config.

    The inline server is registered under a session-unique key precisely so
    it cannot collide with these. The consequence nobody costed: a spawned
    session then carries TWO okuro surfaces — the inline HTTP one, whose
    calls are keyed to the inline session id and land in
    ``tool_invocations``, and the user's global stdio one, whose calls take
    the legacy dispatcher path and land nowhere. Measured 2026-09-20: codex
    reaches for the global one by name, and the inline ledger reads zero
    while the model is demonstrably calling tools.

    So every spawn that wires the inline server also shadows these keys with
    ``-c mcp_servers.<key>.enabled=false``. That override is spawn-local —
    ``~/.codex/config.toml`` is the user's file and is never written.
    """
    try:
        from okuro.cli.mcp_config import SERVERS

        keys = tuple(str(k) for k in SERVERS if str(k).strip())
        if keys:
            return keys
    except Exception:  # noqa: BLE001
        logger.debug("codex-stream: okuro server registry unavailable", exc_info=True)
    return ("okuro",)


def _short_session(session_id: str) -> str:
    return session_id.replace("-", "")[:12]


def inline_mcp_server_name(session_id: str) -> str:
    """Session-unique MCP server key injected per-spawn via ``-c``.

    Used as the ``mcp_servers.<key>`` table name in the codex config
    override. Session-scoped so it never collides with the user's own
    ``[mcp_servers.okuro]`` entry in the global ``~/.codex/config.toml``.
    """
    return f"okuro-inline-{_short_session(session_id)}"


def inline_bearer_env_name(session_id: str) -> str:
    """Env-var name codex reads at spawn time for the bearer token.

    codex mcp add's ``--bearer-token-env-var`` plumbs an env var name
    rather than the bearer itself; the adapter sets the env var on
    every spawn (see :meth:`CodexStreamAdapter._build_env`).
    """
    return f"OKURO_INLINE_BEARER_{_short_session(session_id).upper()}"


#: The first codex build MEASURED to ignore ``experimental_use_rmcp_client``
#: (2026-11-05, codex-cli 0.163.0: streamable-HTTP MCP is on by default and
#: every turn opened with a non-fatal item error, "`experimental_use_rmcp_client`
#: is ignored", which the panel drew as the turn's error). Older builds —
#: 0.142 measured — still need the flag for the handshake, so it is dropped
#: only from this version on, and kept whenever the version is unknown.
RMCP_FLAG_IGNORED_FROM: tuple[int, int, int] = (0, 163, 0)


def parse_codex_version(text: Optional[str]) -> Optional[tuple[int, int, int]]:
    """``codex-cli 0.163.0`` → ``(0, 163, 0)``; None when there is none."""
    import re

    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


@functools.lru_cache(maxsize=8)
def codex_cli_version(binary: str) -> Optional[str]:
    """``<binary> --version``, once per process and binary. None on failure."""
    try:
        proc = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = (proc.stdout or proc.stderr or "").strip()
    return out.splitlines()[0] if out else None


def needs_rmcp_flag(version: Optional[str]) -> bool:
    """Whether this codex build still needs ``experimental_use_rmcp_client``."""
    parsed = parse_codex_version(version)
    return parsed is None or parsed < RMCP_FLAG_IGNORED_FROM


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@dataclass
class _StreamState:
    """Mutable runtime state for one codex adapter.

    Duplicated from claude / gemini by design — three small dataclasses
    is clearer than one shared with optional fields.
    """

    seq: int = 0
    status: str = "running"
    last_event_at: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    thread_id: Optional[str] = None  # codex-assigned; populated on first turn
    turn_count: int = 0
    #: Set when THIS turn's JSON stream carried a ``turn.failed``, so the
    #: exit-code path does not emit a second, vaguer explanation of the same
    #: failure. Cleared when a turn STARTS (see ``send_input``) and never at
    #: the end — an end-of-turn reset is skipped by a cancel and wedges the
    #: suppression on for the next turn.
    explained_failure: bool = False
    #: A fresh token per turn; codex's item ids are scoped by it (see
    #: :func:`turn_scoped_ids`).
    turn_tag: str = ""


#: Event fields that carry codex's per-turn item ids.
_ITEM_ID_FIELDS = ("message_id", "call_id")


def turn_scoped_ids(event: dict, turn_tag: str) -> dict:
    """Make codex's item ids unique within the session.

    MEASURED on codex-cli 0.163.0 (panel session, 2026-11-05): ``codex
    exec`` numbers items from ``item_0`` again on EVERY spawn, and a chat
    spawns once per turn. The browser keys a message bubble by
    ``message_id`` and a tool card by ``call_id``, so turn two's ``item_0``
    answer was written INTO turn one's bubble (the reducer upserts by id),
    and a second ``shell`` call landed on the first one's card. The tag is
    fresh per turn — not the turn number, which restarts at 1 when a session
    is rehydrated after a restart and would collide with its own transcript.
    """
    if not turn_tag:
        return event
    for key in _ITEM_ID_FIELDS:
        value = event.get(key)
        if isinstance(value, str) and value:
            event[key] = f"{value}@{turn_tag}"
    return event


class CodexStreamAdapter:
    """Spawn-per-turn codex CLI subprocess + unified-event translator.

    Lifecycle:
      * ``start()`` — primes transcript, attaches per-session MCP entry.
      * ``send_input(msg)`` — first turn spawns ``codex exec --json …``;
        subsequent turns spawn ``codex exec resume <thread_id> --json …``.
        The thread_id is captured from the first ``thread.started`` event.
      * ``cancel()`` — SIGTERM/SIGKILL any in-flight subprocess, detach
        MCP entry, push terminal sentinel.

    Public protocol matches claude + gemini.
    """

    DEFAULT_BINARY = "codex"
    DEFAULT_SANDBOX = "workspace-write"  # contract Q5 recommendation A

    def __init__(
        self,
        *,
        session_id: str,
        model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        transcript_path: Path,
        mcp_endpoint_url: Optional[str] = None,
        mcp_bearer_token: Optional[str] = None,
        binary: Optional[str] = None,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        subprocess_factory: Optional[Any] = None,
        mcp_runner: Any = subprocess.run,
        terminate_grace_sec: float = 2.0,
        sandbox: Optional[str] = None,
        thread_id: Optional[str] = None,
        cli_version: Optional[str] = None,
    ) -> None:
        self.session_id = session_id
        # None = "nobody pinned one" → read the user's config. An explicit
        # "" still means "pass no -m and let codex decide", which is what a
        # config with no model resolves to anyway.
        self.model = resolve_codex_model() if model is None else model
        self.system_prompt = system_prompt
        self.transcript_path = transcript_path
        self.mcp_endpoint_url = mcp_endpoint_url
        self.mcp_bearer_token = mcp_bearer_token
        self.binary = binary or self.DEFAULT_BINARY
        self.cwd = cwd
        self._extra_env = dict(env or {})
        # A task process (OKURO_TASK_ID in spawn env) starts behind the
        # read-only product shim: okuro's own code is not the run's to change.
        self._subprocess_factory = subprocess_factory or _guarded_spawn
        self._mcp_runner = mcp_runner
        self._terminate_grace_sec = terminate_grace_sec
        self.sandbox = sandbox or self.DEFAULT_SANDBOX
        #: ``codex --version`` (``None`` = ask the binary on first spawn).
        self._cli_version = cli_version

        self._state = _StreamState()
        if thread_id:
            # Allows the registry to rehydrate an existing session — first
            # turn skips the create-new path and goes straight to resume.
            self._state.thread_id = thread_id
        self._process: Any = None
        self._event_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
        self._readers: list[asyncio.Task] = []
        # Retained for the failure path only — never emitted live, and a
        # BACKSTOP rather than the fix: MEASURED 2026-09-30 against codex
        # 0.159.0, a failing turn puts nothing useful on stderr (just
        # "Reading additional input from stdin...") and states its verdict
        # on STDOUT as a typed `turn.failed` event. The tail is here for the
        # failures that never reach the JSON stream at all — a binary that
        # is missing, a config codex rejects before it starts.
        self._stderr_tail = StderrTail()
        self._transcript_lock = asyncio.Lock()
        self._on_event_callbacks: list[Any] = []
        # The registry installs a session-wide seq allocator here
        # (set_seq_allocator). None = standalone use; the adapter then
        # numbers from its own counter, which is correct only when nothing
        # else writes into this session's transcript.
        self._seq_allocator: Optional[Any] = None
        # ONE ANNOUNCER PER CALL — okuro's MCP dispatcher announces every
        # call that reaches this session's own /mcp/v1 mount; this adapter
        # announces codex's built-ins and any other MCP server the user
        # configured. See okuro.bridge.streaming.announce.
        self._announce_filter = AdapterAnnouncementFilter(
            AnnouncementPolicy(
                server_key=(
                    inline_mcp_server_name(session_id)
                    if (mcp_endpoint_url and mcp_bearer_token)
                    else None
                )
            )
        )
        self._closed = False
        self._mcp_attached = False
        #: Set the moment ``cancel`` begins: the turn its SIGTERM ends is the
        #: session's end (``cancelled``), not a turn the chat waits on.
        self._cancel_requested = False

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        if self._state.started_at is not None:
            raise RuntimeError(
                f"CodexStreamAdapter for session {self.session_id!r} already started"
            )

        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.transcript_path.exists():
            self.transcript_path.touch(mode=0o600)

        self._state.started_at = _iso_now()
        self._state.last_event_at = self._state.started_at

        # The inline MCP server is injected per-spawn via `-c` in
        # _build_cmd (no global `codex mcp add` registration), so there is
        # nothing to attach here — just record whether it will be wired.
        self._mcp_attached = bool(self.mcp_endpoint_url and self.mcp_bearer_token)

        # F1 = A (owner 2026-10-10) — report the model codex RUNS. An effort
        # directive (`model_reasoning_effort=<level>`) is passed via `-c` and
        # codex runs the account model from config.toml, so that is the
        # model; with nothing configured codex picks its own default, which
        # okuro cannot know — reported empty, never guessed.
        _m = (self.model or "").strip()
        _effort = _m if _m.startswith("model_reasoning_effort=") else ""
        _ran = resolve_codex_model() if _effort else _m

        await self._emit(
            {
                "type": "status",
                "state": "running",
                "detail": {
                    "model": _ran,
                    "effort": _effort,
                    "provider": "codex",
                    "sandbox": self.sandbox,
                    "mcp_attached": self._mcp_attached,
                    "codex_thread_id": self._state.thread_id,
                },
            }
        )

    async def send_input(
        self,
        message: str,
        preamble: Optional[str] = None,
        client_id: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> None:
        """Spawn one codex turn — exec on first turn, exec resume after.

        ``preamble`` (the chat side panel's view block) reaches the model
        ahead of ``message`` but never the ``user_echo``: the transcript
        shows what the user typed, not what okuro added.
        ``client_id`` (the sending browser's bubble id) rides the
        ``user_echo`` so that bubble is adopted, not drawn twice.
        ``origin`` ("guide": okuro's report on a guide the user just followed,
        shell/chat/guide.ts) rides the ``user_echo`` too, so the page shows it
        as okuro's note — never as words the user typed.
        """
        if self._state.started_at is None:
            raise RuntimeError("send_input before start()")
        if self._state.status in {"done", "cancelled", "error"}:
            raise RuntimeError(
                f"session {self.session_id!r} is terminal ({self._state.status})"
            )

        await self._emit(
            {
                "type": "user_echo",
                "text": message,
                **({"client_id": client_id} if client_id else {}),
                **({"origin": origin} if origin else {}),
            }
        )

        self._state.turn_count += 1
        # Spawn-per-turn: without this, turn two's failure is explained
        # with turn one's noise.
        self._stderr_tail.clear()
        # RESET AT THE TURN BOUNDARY, NOT AT THE END OF `_wait_turn`. The
        # first cut reset it there and the critique pass caught the wedge:
        # `_wait_turn` awaits `proc.wait()`, and a cancel raises
        # asyncio.CancelledError — a BaseException, so its `except Exception`
        # does NOT catch it and the reset line is never reached. A turn that
        # codex explained and that was then cancelled would leave this True,
        # and the NEXT turn's genuine bare-rc failure would be suppressed
        # with nothing but a log line to show for it. Clearing on entry is
        # idempotent and cannot bleed forward.
        self._state.explained_failure = False
        self._state.turn_tag = uuid.uuid4().hex[:8]
        # THE TURN ENDS ON THE STREAM, however it ends (claude.turn_end_event):
        # codex says `turn.completed`, but a turn that fails, or whose spawn
        # raises, says nothing the chat could read as "over".
        ok = False
        try:
            ok = await self._run_turn(message, preamble)
        finally:
            await self._end_turn(ok)

    async def _run_turn(self, message: str, preamble: Optional[str]) -> bool:
        """Spawn this turn's codex and wait for it. True = it succeeded."""
        cmd = self._build_cmd(f"{preamble}\n\n{message}" if preamble else message)
        spawn_env = self._build_env()

        logger.info(
            "codex-stream: spawning turn=%d session=%s thread=%s",
            self._state.turn_count,
            self.session_id,
            self._state.thread_id,
        )
        # See claude.py for why we override asyncio's 64 KB line buffer.
        # codex stream-json shares the same large-line shape (cortex_read
        # results inlined into tool_call_done envelopes etc.); without the
        # override, _read_stdout dies on the first overrun and the
        # session goes dark.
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

        # codex exec takes its prompt as a positional arg and does not read
        # stdin; with an open stdin pipe it prints "Reading additional input
        # from stdin..." and blocks. Close it so the turn proceeds.
        if self._process.stdin is not None:
            with contextlib.suppress(Exception):
                self._process.stdin.close()

        proc = self._process
        readers = [
            asyncio.create_task(
                self._read_stdout(proc),
                name=f"codex-{self.session_id}-stdout-{self._state.turn_count}",
            ),
            asyncio.create_task(
                self._read_stderr(proc),
                name=f"codex-{self.session_id}-stderr-{self._state.turn_count}",
            ),
        ]
        self._readers.extend(readers)
        return await self._wait_turn(proc, readers)

    async def _end_turn(self, ok: bool) -> None:
        """Tell the chat this turn is over — unless a cancel ended the session
        (its ``cancelled`` status says so; a ``running`` after it would bring
        the session back to life in the registry row)."""
        if self._cancel_requested or self._closed or self._state.status != "running":
            return
        await self._emit(turn_end_event(ok=ok))

    async def cancel(self) -> None:
        if self._closed:
            return
        self._cancel_requested = True

        if self._process is not None:
            try:
                self._process.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(
                    self._process.wait(), timeout=self._terminate_grace_sec
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "codex-stream: SIGTERM grace expired session=%s — SIGKILL",
                    self.session_id,
                )
                with contextlib.suppress(ProcessLookupError):
                    self._process.kill()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._process.wait(), timeout=2.0)

        if self._state.status not in {"done", "error"}:
            self._state.status = "cancelled"

        await self._emit(
            {
                "type": "status",
                "state": self._state.status,
                "detail": {"reason": "cancel-requested"},
            }
        )

        # No global MCP registration to remove — the inline server is
        # spawn-local (injected via `-c`), so it evaporates when the codex
        # process exits.
        self._mcp_attached = False

        await self._cleanup_readers()
        await self._event_queue.put(None)
        self._closed = True

    async def aclose(self) -> None:
        await self.cancel()

    # -- streaming surface ---------------------------------------------------

    async def stream(self) -> AsyncIterator[dict]:
        while True:
            evt = await self._event_queue.get()
            if evt is None:
                return
            yield evt

    def poll_events(self, since_seq: int = 0) -> list[dict]:
        if not self.transcript_path.exists():
            return []
        from .claude import UNIFIED_EVENT_TYPES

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
    def seq(self) -> int:
        return self._state.seq

    @property
    def thread_id(self) -> Optional[str]:
        """Codex-assigned thread id captured from the first turn.

        ``None`` until the first ``thread.started`` event fires. The
        registry reads this after each ``send_input`` to persist the
        value to ``sessions_inline.provider_session_id``.
        """
        return self._state.thread_id

    @property
    def turn_count(self) -> int:
        return self._state.turn_count

    # -- internals -----------------------------------------------------------

    def _codex_version(self) -> Optional[str]:
        """The CLI's version string, asked of the binary once and cached."""
        if self._cli_version is None:
            self._cli_version = codex_cli_version(self.binary) or ""
        return self._cli_version or None

    def _build_cmd(self, message: str) -> list[str]:
        """Render the per-turn codex command.

        First turn → ``codex exec``; subsequent turns →
        ``codex exec resume <thread_id>``. Both carry the sandbox
        backstop (workspace-write) and bypass codex's own approval/sandbox
        in favour of okuro's MCP middleware gate (contract §1.4).
        """
        if self._state.thread_id:
            base = [
                self.binary,
                "exec",
                "resume",
                self._state.thread_id,
            ]
        else:
            base = [self.binary, "exec"]

        # THE SANDBOX TRAVELS AS CONFIG, NOT AS ``--sandbox``. ``codex exec
        # resume`` has no ``--sandbox`` flag — MEASURED on codex-cli 0.163.0,
        # every second turn of a chat died with rc=2 "unexpected argument
        # '--sandbox' found" — while ``-c`` is accepted by both subcommands
        # and sets the same config key. One shape for every turn.
        base.extend(
            [
                "--json",
                "-c",
                f'sandbox_mode="{self.sandbox}"',
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
            ]
        )
        # Inline okuro MCP over streamable-HTTP. Two things codex needs that
        # the global `codex mcp add` path did NOT give us:
        #   1. experimental_use_rmcp_client=true — codex gates its
        #      streamable-HTTP MCP client behind this flag. Without it the
        #      client never completes the handshake to okuro's /mcp/v1 mount
        #      and the turn hangs >600s with zero tool calls.
        #   2. The server injected PER-SPAWN via `-c` (ephemeral, like
        #      claude's --mcp-config file) instead of a persistent
        #      `codex mcp add` entry in ~/.codex/config.toml. The global
        #      registry leaks one server per session forever and every codex
        #      turn then re-loads all of them. Per-spawn -c has no global
        #      state and no cross-session leak. The server key is
        #      session-unique so it never collides with the user's own
        #      `[mcp_servers.okuro]` stdio entry in the global config.
        if self.mcp_endpoint_url and self.mcp_bearer_token:
            server_key = inline_mcp_server_name(self.session_id)
            bearer_var = inline_bearer_env_name(self.session_id)
            if needs_rmcp_flag(self._codex_version()):
                base.extend(["-c", "experimental_use_rmcp_client=true"])
            base.extend(
                [
                    "-c",
                    f'mcp_servers.{server_key}.url="{self.mcp_endpoint_url}"',
                    "-c",
                    f'mcp_servers.{server_key}.bearer_token_env_var="{bearer_var}"',
                ]
            )
            #   3. Shadow the user's own global okuro entry for THIS spawn.
            #      Without it the session carries two okuro surfaces offering
            #      the same tool names, codex reaches for the short familiar
            #      one, and every call it makes there bypasses the inline
            #      session id — so `list_tool_invocations` reads zero while
            #      the model is visibly calling tools. `-c` is spawn-local;
            #      ~/.codex/config.toml belongs to the user and is not
            #      touched. Verified against codex-cli 0.155.1: the override
            #      flips the entry to Status=disabled in `codex mcp list`.
            for global_key in okuro_global_server_keys():
                if global_key == server_key:
                    continue
                base.extend(["-c", f"mcp_servers.{global_key}.enabled=false"])
        # Codex tiers by reasoning EFFORT, not model name. When the resolved
        # "model" is a `model_reasoning_effort=<level>` directive, pass it via
        # `-c` and let codex use the account model from ~/.codex/config.toml
        # (auto-updates on subscription upgrade). A real model name still goes
        # via `-m`; empty → codex's own default.
        m = (self.model or "").strip()
        if m.startswith("model_reasoning_effort="):
            base.extend(["-c", m])
        elif m:
            base.extend(["-m", m])
        base.append(message)
        return base

    def _build_env(self) -> dict[str, str]:
        """Sanitised env for codex spawn.

        - Strip CODEX*-prefixed env so we don't nest.
        - Set the per-session bearer env var so codex can read it for
          MCP authentication (codex mcp add --bearer-token-env-var).
        """
        from okuro.bridge.child_env import without_provider_credentials

        env = {
            key: value
            for key, value in without_provider_credentials(os.environ).items()
            if not key.startswith("CODEX")
        }
        if self.mcp_bearer_token:
            env[inline_bearer_env_name(self.session_id)] = self.mcp_bearer_token
        env.update(self._extra_env)
        return env

    async def _read_stdout(self, proc: Any) -> None:
        if proc.stdout is None:
            return
        try:
            async for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug(
                        "codex-stream: non-json stdout ignored session=%s line=%r",
                        self.session_id,
                        line[:200],
                    )
                    continue
                # Capture the codex thread id on first sight.
                if (
                    isinstance(parsed, dict)
                    and parsed.get("type") == "thread.started"
                    and parsed.get("thread_id")
                    and not self._state.thread_id
                ):
                    self._state.thread_id = parsed.get("thread_id")
                # Codex states its own verdict here. Remember that it did,
                # so `_wait_turn` does not follow a precise reason with a
                # bare exit code for the same failure.
                if isinstance(parsed, dict) and parsed.get("type") == "turn.failed":
                    self._state.explained_failure = True
                events = translate_codex_event(
                    parsed,
                    seq=self._state.seq,
                    session_id=self.session_id,
                    ts=_iso_now(),
                )
                for evt in events:
                    await self._emit(turn_scoped_ids(evt, self._state.turn_tag))
        except Exception:  # noqa: BLE001
            logger.exception(
                "codex-stream: stdout reader crashed session=%s", self.session_id
            )

    async def _read_stderr(self, proc: Any) -> None:
        if proc.stderr is None:
            return
        try:
            async for raw_line in proc.stderr:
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
                "codex-stream: stderr reader crashed session=%s", self.session_id
            )

    async def _wait_turn(self, proc: Any, readers: list[asyncio.Task]) -> bool:
        """Wait for the turn's codex to exit. True = it succeeded."""
        try:
            rc = await proc.wait()
        except Exception:  # noqa: BLE001
            rc = -1
        for task in readers:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=1.0)
        self._process = None
        if rc not in (0, -15):
            # A BARE rc IS NOT A DIAGNOSIS — this event used to be exactly
            # "codex turn exited rc=1" and nothing else. Codex normally
            # explains itself on the JSON stream, and the `turn.failed`
            # branch in the translator has already emitted that verdict by
            # the time we get here; `_state.explained_failure` keeps this
            # from repeating it. What survives is the case the stream cannot
            # cover: a codex that died before producing parseable output.
            if self._state.explained_failure:
                logger.info(
                    "codex-stream: rc=%s session=%s already explained by a "
                    "turn.failed event — not repeating it",
                    rc,
                    self.session_id,
                )
            else:
                await self._emit(
                    turn_failed_event(
                        cli="codex",
                        rc=rc,
                        tail=self._stderr_tail.snapshot(),
                        tail_truncated=self._stderr_tail.truncated,
                        detail={"source": "process_exit"},
                    )
                )
        return rc == 0 and not self._state.explained_failure

    async def _cleanup_readers(self) -> None:
        for task in list(self._readers):
            if task is asyncio.current_task():
                continue
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)

    async def _emit(self, payload: dict) -> None:
        # Dropped before it costs a seq or reaches the transcript — the
        # SSE route replays the transcript, so a later filter would show
        # the duplicate again after a reconnect.
        if self._announce_filter(payload):
            return
        # NO SECRET VALUE IS PERSISTED OR BROADCAST (owner rule 2026-10-14):
        # transcript, queue, SSE bus and listeners all get the redacted event.
        # In place, so a caller holding this dict still sees its stamped seq.
        payload.update(redact_event(payload))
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
                logger.exception("codex-stream: callback error session=%s", self.session_id)

    async def _append_transcript_raw(self, record: dict) -> None:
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
        self._on_event_callbacks.append(callback)


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
