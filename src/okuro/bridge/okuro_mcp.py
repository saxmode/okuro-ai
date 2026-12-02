# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: An --mcp-config file that gives a spawned CLI exactly one MCP server: this okuro install.
# index: imports | def okuro_stdio_mcp_config | def codex_read_only_overrides
# AGENT_HEADER_END -->
"""okuro's own MCP server as an explicit ``--mcp-config`` file.

A read-only agent (bridge ``read_only_tools``) runs with no settings sources,
which also drops the user-scoped MCP servers — so okuro must be handed back
explicitly. Written from THIS interpreter, so the spawned server is the same
install and venv as the caller.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def okuro_stdio_mcp_config() -> Path:
    """Write (idempotently) and return the stdio MCP config for okuro."""
    from okuro.db.engine import okuro_home

    body = json.dumps({
        "mcpServers": {
            "okuro": {
                "type": "stdio",
                "command": sys.executable,
                "args": ["-m", "okuro.mcp.server"],
                "env": {"OKURO_PROVIDER": "claude-code"},
            }
        }
    }, indent=2)
    path = okuro_home() / "bridge" / "okuro-mcp-stdio.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != body:
        path.write_text(body)
    return path


def _toml_str(value: str) -> str:
    return json.dumps(value)            # a JSON string is a valid TOML basic string


def codex_read_only_overrides(tools: list[str]) -> list[str]:
    """``-c`` overrides that give a read-only ``codex exec`` exactly okuro.

    The read-only route runs with ``--ignore-user-config`` (the user's MCP
    servers include writers), which also drops the account's ``model`` — so it
    is read from ``~/.codex/config.toml`` and passed back. okuro is the only MCP
    server, restricted to ``tools`` (bare okuro tool names) via codex's
    ``enabled_tools``; an empty list leaves it no tool at all.
    """
    import os
    import tomllib

    out: list[str] = []
    try:
        cfg = tomllib.loads((Path(os.path.expanduser("~")) / ".codex" / "config.toml").read_text())
    except (OSError, ValueError):
        cfg = {}
    if isinstance(cfg.get("model"), str) and cfg["model"].strip():
        out += ["-c", f"model={_toml_str(cfg['model'].strip())}"]
    out += [
        "-c", f"mcp_servers.okuro.command={_toml_str(sys.executable)}",
        "-c", 'mcp_servers.okuro.args=["-m", "okuro.mcp.server"]',
        "-c", 'mcp_servers.okuro.env={OKURO_PROVIDER="codex"}',
        "-c", "mcp_servers.okuro.enabled_tools=[" + ", ".join(_toml_str(t) for t in tools) + "]",
    ]
    return out
