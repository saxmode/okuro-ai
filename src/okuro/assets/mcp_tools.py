# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface for the unified media bucket (okuro.assets.store) — list +
#   tag media of ANY kind (image|video|audio|icon|illustration) from one
#   filestore. Complements the icon-only tools in okuro.assets.icons.mcp_tools
#   (which stay pointed at the licensed read-only library). Registered under the
#   "assets_media" key in okuro.mcp._registry._MODULES.
#   Made folders (okuro.media.made_folders): read the user's folder tree and
#   Tries, file results into a folder by path. Rename, move and delete stay
#   the owner's (PRODUCE · Made). MCP never runs in an isolated scope, so
#   these tools only ever see okuro.db — never an isolation's store.
# index: imports | _text | get_tools | handle_tool | _file
# AGENT_HEADER_END -->
"""MCP tools for the unified media bucket.

    assets_list       list media assets across kinds, filter by kind/source/folder/tag
    assets_tag        add/remove tags on a media asset (tagging across all kinds)
    made_folders      the user's Made folders (tree + counts) and Tries per model
    made_folder_file  file results (ids, or one model's Tries) into a folder by path
"""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="assets_list",
            description=(
                "List media assets from okuro's single media bucket, across all "
                "kinds (image, video, audio, icon, illustration). Everything the "
                "Studio generates lands here (source='studio', folder="
                "'studio-generations'). Filter by kind, source (studio|upload|"
                "import), folder, tag, or a title substring. `folder` here is "
                "where a file CAME FROM, not the user's Made folders (those: "
                "made_folders). Returns rows with "
                "id, kind, source, folder, mime, tags, meta (prompt/model/preset "
                "for studio images), and created_at. Newest first."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(_kinds())},
                    "source": {"type": "string", "enum": ["studio", "upload", "import"]},
                    "folder": {"type": "string", "description": "e.g. 'studio-generations'"},
                    "tag": {"type": "string", "description": "Require this tag (case-insensitive)"},
                    "q": {"type": "string", "description": "Title substring match"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "default 60"},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        ),
        Tool(
            name="assets_tag",
            description=(
                "Add and/or remove tags on a media asset in the bucket (works for "
                "every kind, not just icons). Returns the asset's resulting tag list."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Asset id (from assets_list)"},
                    "add": {"type": "array", "items": {"type": "string"}},
                    "remove": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="made_folders",
            description=(
                "The user's own Made folders (PRODUCE · Made's tree): every folder "
                "{id, name, parent_id, path, count}, the Runs the owner sees beside "
                "them — every run of several results by its neutral name {key, kind, "
                "name, count, latest} — and the Tries — one entry per model with test "
                "results (an onboarding's test batches) {engine, name, count}. Not "
                "assets_list's `folder` (where a file came from). File results with "
                "made_folder_file."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="made_folder_file",
            description=(
                "File Made results into one of the user's Made folders, named by "
                "its PATH from the top (e.g. [\"Onboarding\", \"Portraits\"]) — folders "
                "missing on the path are made. Give `ids` (asset ids, e.g. from "
                "assets_list) and/or `tries` (a model's engine id from made_folders: "
                "all its test results). An empty path takes them out of every "
                "folder. A result sits in one folder; filing moves it. Never "
                "deletes or renames — the owner does that in Made. Never name a "
                "folder after a model (the owner's list must not show model names): "
                "use the run's name from made_folders `runs`."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "path": {"type": "array", "items": {"type": "string"},
                             "description": "folder names from the top level down; [] = no folder"},
                    "ids": {"type": "array", "items": {"type": "string"}},
                    "tries": {"type": "string", "description": "engine id: file all its test results"},
                },
                "required": ["path"],
            },
        ),
    ]


def _kinds():
    from okuro.assets.store import KINDS
    return KINDS


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.assets import store

    if name == "assets_list":
        try:
            store.sync_studio_dir()
        except Exception:
            pass
        items = store.list_assets(
            kind=arguments.get("kind"), source=arguments.get("source"),
            folder=arguments.get("folder"), tag=arguments.get("tag"),
            q=arguments.get("q"), limit=arguments.get("limit", 60),
            offset=arguments.get("offset", 0))
        return _text({"count": len(items), "items": items,
                      "kinds": store.kinds_summary()})
    if name == "assets_tag":
        aid = arguments["id"]
        for t in arguments.get("add") or []:
            store.add_tags(aid, [t])
        for t in arguments.get("remove") or []:
            store.remove_tag(aid, t)
        a = store.get_asset(aid)
        if not a:
            return _text({"error": "not found", "id": aid})
        return _text({"id": aid, "tags": a["tags"]})
    if name == "made_folders":
        from okuro.media import made_folders as mf

        folders = mf.tree()
        for f in folders:
            f["path"] = mf.path_of(f["id"])
        from okuro.media import made_runs

        return _text({"folders": folders, "runs": made_runs.named(), "tries": mf.tries()})
    if name == "made_folder_file":
        return _text(_file(arguments))
    return _text({"error": f"unknown tool: {name}"})


def _file(arguments: dict) -> dict:
    from okuro.media import made_folders as mf

    path = [str(p) for p in arguments.get("path") or [] if str(p).strip()]
    ids = [str(i) for i in arguments.get("ids") or [] if i]
    if arguments.get("tries"):
        ids += mf.try_ids(str(arguments["tries"]))
    if not ids:
        return {"error": "nothing to file: give ids and/or tries"}
    try:
        folder = mf.ensure_path(path) if path else None
        filed = mf.put(ids, folder)
    except mf.FolderError as exc:
        return {"error": str(exc)}
    return {"filed": filed, "of": len(dict.fromkeys(ids)), "folder_id": folder,
            "path": mf.path_of(folder) if folder else []}
