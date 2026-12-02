# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Keyring module tools — encrypted secrets vault.
# index: imports | def _get_storage | def get_tools
# AGENT_HEADER_END -->
"""Keyring module tools — encrypted secrets vault.

Extracted from keyring/mcp_server.py for use by the unified okuro.mcp.server.
"""

import json

from mcp.types import Tool, TextContent


_storage = None


def _get_storage():
    global _storage
    if _storage is None:
        from okuro.keyring.storage import KeyringStorage
        _storage = KeyringStorage()
    return _storage


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="keyring_get",
            description=(
                "Check a secret by NAME: returns {name, exists, updated_at, usage} — "
                "NEVER the value, in any session. To USE a secret, pass its name to the "
                "tool that needs it (token_key / secret_key / password_key / secret) or "
                "run a shell command under `okuro secret run VAR=<name> -- <command>`; "
                "okuro resolves the value server-side."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The secret name"}
                },
                "required": ["name"],
            },
        ),
        Tool(
            name="keyring_set",
            description="Store a secret in the encrypted keyring.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The secret name"},
                    "value": {"type": "string", "description": "The secret value"},
                },
                "required": ["name", "value"],
            },
        ),
        Tool(
            name="keyring_list",
            description="List all secret names in the keyring (no values returned).",
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="keyring_delete",
            description="Delete a secret from the keyring.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The secret name"}
                },
                "required": ["name"],
            },
        ),
    ]


async def handle_metadata(name: str, arguments: dict) -> list[TextContent]:
    """``keyring_get`` for EVERY session: ``{name, exists, updated_at, usage}``.

    No value, prefix, length or hash — the model never sees the secret, so no
    transcript can hold it (owner rule 98357b4c, secrets by name 2e01d825).
    Server-side code that needs the value calls ``okuro.keyring.refs.resolve``.
    """
    from okuro.keyring import refs

    try:
        storage = _get_storage()
    except Exception as e:  # noqa: BLE001
        result = {"name": str(arguments.get("name") or ""), "error": type(e).__name__,
                  "usage": refs.USAGE}
    else:
        result = refs.metadata(str(arguments.get("name") or ""), storage)
    return [TextContent(type="text", text=json.dumps(result, indent=2))]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        storage = _get_storage()
    except RuntimeError as e:
        return [TextContent(type="text", text=json.dumps({"error": str(e)}))]

    try:
        if name == "keyring_get":
            # Metadata only, for every session type — see handle_metadata.
            return await handle_metadata(name, arguments)
        elif name == "keyring_set":
            storage.add_key(arguments["name"], arguments["value"])
            result = {"success": True, "name": arguments["name"]}
        elif name == "keyring_list":
            keys = storage.list_keys()
            result = {"keys": keys, "count": len(keys)}
        elif name == "keyring_delete":
            deleted = storage.delete_key(arguments["name"])
            result = {"success": deleted, "name": arguments["name"]}
        else:
            result = {"error": f"Unknown tool: {name}"}
    except Exception as e:
        result = {"error": str(e)}

    return [TextContent(type="text", text=json.dumps(result, indent=2))]
