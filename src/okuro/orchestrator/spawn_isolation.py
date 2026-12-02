# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Build the claude streaming-subagent spawn isolation options (strict MCP, no user settings, okuro --settings).
# index:
#   imports
#   def build_claude_adapter_options
#   def headless_options
#   def claude_adapter_options_for
#   def _user_mcp_servers
#   def _role_tools
# AGENT_HEADER_END -->
"""Isolated spawn shape for orchestrator subagents on the streaming path.

WHY. The streaming claude spawn inherited the user's whole Claude Code
environment: ~/.claude.json MCP servers, claude.ai connectors, skills, agents,
~/.claude/CLAUDE.md, output style, every settings.json hook. MEASURED
2026-10-08 (claude 2.1.294, sonnet, one turn): 44,487 turn-1 tokens and a
34.3 s start (blocked on an inherited HTTP MCP's 30 s connect timeout). With
``--strict-mcp-config --setting-sources "" --settings <okuro file>``: 22,164
tokens, 3.8 s, okuro MCP connected, Stop hooks from the file fired.

WHAT THE FILE PUTS BACK. okuro's PreToolUse + Stop gate hooks (the same
declaration ``install_hooks`` merges into ~/.claude/settings.json), plus
``alwaysThinkingEnabled`` / ``effortLevel``. Effort also goes on argv as
``--effort`` (a documented CLI flag) because whether ``claude -p`` honours
either settings key from ``--settings`` is UNVERIFIED.

WHAT IS TAKEN AWAY. ``disallowed_tools`` goes on argv as ``--disallowedTools``
(default: Agent — a subagent may not start subagents of its own), always
together with ``job_park.HEADLESS_BLOCKED_TOOLS`` (timers / watches / schedules
that never fire in a headless session). Those are blocked on EVERY spawn:
isolation off and isolation failed still pass ``--disallowedTools`` alone.

WHAT IS RE-ADDED PER ROLE. A user-scope MCP server named in
``passthrough_mcp_servers`` AND in the role's ``tools`` column (e.g.
playwright for frontend-engineer / qa-engineer). Its definition is read from
~/.claude.json at spawn time — one source of truth, nothing copied into
okuro config.

The bootstrap gate is server-side (sense/mcp_middleware.py) and the approval
gate rides the per-session bearer in --mcp-config; neither depends on user
settings, so both survive isolation.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

#: okuro_hook name of the Context Relay script (one script, four events).
RELAY_HOOK = "context-relay"


def build_claude_adapter_options(
    iso: dict[str, Any],
    *,
    role_tools: Iterable[str],
    user_mcp_servers: dict[str, Any],
    hook_entries: dict[str, list],
    effort_args: list[str],
) -> Optional[dict[str, Any]]:
    """Pure core: config + gathered inputs -> ClaudeStreamAdapter kwargs.

    Isolation disabled: only ``headless_options()`` — the inherited spawn
    minus the tools a headless session can never use.
    """
    if not iso or not iso.get("enabled"):
        return headless_options()

    settings: dict[str, Any] = {}
    if hook_entries:
        settings["hooks"] = hook_entries
    if "always_thinking" in iso and iso["always_thinking"] is not None:
        settings["alwaysThinkingEnabled"] = bool(iso["always_thinking"])
    effort = (iso.get("effort") or "").strip()
    if effort:
        settings["effortLevel"] = effort

    wanted = {str(t).strip().lower() for t in role_tools if isinstance(t, str)}
    extra: dict[str, Any] = {}
    for name in iso.get("passthrough_mcp_servers") or []:
        if str(name).lower() not in wanted:
            continue
        spec = user_mcp_servers.get(name)
        if spec is None:
            logger.warning(
                "spawn_isolation: role declares MCP server %r but ~/.claude.json "
                "has no such server — spawning without it", name,
            )
            continue
        extra[name] = spec

    options: dict[str, Any] = {
        "strict_mcp_config": True,
        "setting_sources": str(iso.get("setting_sources", "")),
    }
    if settings:
        options["settings"] = settings
    if extra:
        options["extra_mcp_servers"] = extra
    extra_args = list(effort_args)
    from okuro.orchestrator.job_park import blocked_tools

    extra_args += ["--disallowedTools", ",".join(blocked_tools(iso.get("disallowed_tools")))]
    options["extra_args"] = extra_args
    return options


def headless_options() -> dict[str, Any]:
    """The adapter options every claude subagent spawn carries, isolated or
    not: ``--disallowedTools`` with ``job_park.HEADLESS_BLOCKED_TOOLS``."""
    from okuro.orchestrator.job_park import blocked_tools

    return {"extra_args": ["--disallowedTools", ",".join(blocked_tools())]}


def claude_adapter_options_for(
    config: Any,
    role: str,
    *,
    claude_json: Optional[Path] = None,
    hooks_dir: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Gather inputs for ``role`` and build the options. Never raises.

    Any failure returns ``headless_options()``, i.e. today's un-isolated
    spawn minus the headless-dead tools: a subagent that starts slow and fat
    is recoverable; one that starts without its gates because the hook
    export broke is not.
    """
    try:
        tool = config.cli_tools.get("claude")
        iso = dict(getattr(tool, "stream_isolation", {}) or {})
        if not iso.get("enabled"):
            return headless_options()

        from okuro.sense.providers.claude import ClaudeAdapter

        # The Context Relay rides every spawn: --setting-sources "" drops the
        # user's hooks, and a subagent that compacts without the relay gets no
        # save request and no reload pointer (todo 3157f463). Not a config
        # knob — the relay's save is not optional.
        hook_entries = ClaudeAdapter().okuro_gate_hook_entries(
            events=tuple(iso.get("hook_events") or ()),
            hooks_dir=hooks_dir,
            always=(RELAY_HOOK,),
        )

        effort_args: list[str] = []
        effort = (iso.get("effort") or "").strip()
        if effort:
            from okuro.orchestrator.config import get_cli_effort_parts

            effort_args = get_cli_effort_parts("claude", effort, config)

        passthrough = iso.get("passthrough_mcp_servers") or []
        role_tools = _role_tools(role) if passthrough else []
        user_servers = _user_mcp_servers(claude_json) if role_tools else {}

        return build_claude_adapter_options(
            iso,
            role_tools=role_tools,
            user_mcp_servers=user_servers,
            hook_entries=hook_entries,
            effort_args=effort_args,
        )
    except Exception:  # noqa: BLE001 — degrade to the inherited spawn
        logger.exception(
            "spawn_isolation: building options for role %r failed — "
            "spawning WITHOUT isolation (inherited user environment)", role,
        )
        return headless_options()


def _user_mcp_servers(claude_json: Optional[Path] = None) -> dict[str, Any]:
    """Top-level ``mcpServers`` of ~/.claude.json (user scope). Read-only."""
    path = claude_json or Path(os.path.expanduser("~/.claude.json"))
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return dict(servers) if isinstance(servers, dict) else {}


def _role_tools(role: str) -> list[str]:
    """The role's ``tools`` column (JSON list); [] when unknown."""
    if not role:
        return []
    from okuro.roles.registry import get_role_info

    info = get_role_info(role) or {}
    tools = info.get("tools") or []
    return [t for t in tools if isinstance(t, str)]
