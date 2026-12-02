# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro-flow MCP tools — let agents author the generic node-graph canvas
#   that renders live in okuro.web at /flow.
# index: imports | SCHEMA_DOC | def get_tools | async def handle_tool
# AGENT_HEADER_END -->
"""okuro-flow MCP tools — ``flow_designer_*``.

Agents design diagrams (architecture maps, workflows, topologies) that render in
okuro.web at ``/flow``. A save here appends to the change-feed, so an open canvas
live-updates the moment an agent writes. Graph schema is ReactFlow-shaped and
documented in ``SCHEMA_DOC`` below so authoring agents emit valid nodes/edges.
"""

import json

from mcp.types import TextContent, Tool

_ORIGIN = "agent"

# Authoring contract handed to agents so they emit a valid graph.
SCHEMA_DOC = (
    "GRAPH = {nodes: Node[], edges: Edge[], viewport?: {x,y,zoom}}. "
    "Node = {id: str, type: 'node'|'group', position?: {x: number, y: number}, "
    "data: {cat: 'process'|'input'|'output'|'decision'|'note'|'title'|'mdnote', "
    "tag: str (short chip, e.g. 'PROC'), title: str, sub?: str, "
    "body?: str (markdown, only used by 'mdnote'), "
    "color?: 'category-1'..'category-5' | 'additional-1'..'additional-10' "
    "(a design-engine palette SLOT, never a hex: category-1 blue, 2 green, "
    "3 amber, 4 pink, 5 violet; additional-N only when the active kit defines "
    "it; omit for the accent), "
    "orient?: 'h'|'v' (default port sides: h = in-left/out-right, v = in-top/"
    "out-bottom), ports?: Port[], ins?: Port[], outs?: Port[]}}. "
    "POSITION IS OPTIONAL — omit it and the server auto-lays the node out: it "
    "estimates every node's RENDERED width from its content and places nodes "
    "left-to-right by edge depth, so a long title can never overlap its "
    "neighbour. Omitting position for the whole graph is the recommended way "
    "to author one. A position you DO supply is kept, unless the supplied "
    "positions overlap — then the overlapping nodes are laid out. "
    "Two annotation categories carry no ports and need no edges: "
    "'title' renders data.title as a large standalone heading (use for "
    "section labels / banners; data.sub is an optional subheading); "
    "'mdnote' renders data.body (falls back to data.sub) as GitHub-flavoured "
    "Markdown — bold, italic, lists, inline code, headings, links, tables. "
    "Port = {id: str (unique within node), label?: str, "
    "t?: 'flow'|'data'|'control'|'value'|'signal'|'asset', "
    "dir: 'in'|'out', side?: 'left'|'right'|'top'|'bottom'}. "
    "CANONICAL port shape = ONE ordered list in data.ports[], each carrying its "
    "own dir — the only shape okuro itself emits or stores. LEGACY input is "
    "still accepted and read (data.ins[]/data.outs[] with no dir field) and is "
    "converted to ports[] on the way in. Author ports[]. "
    "Edge = {id: str, source: nodeId, target: nodeId, sourceHandle: portId, "
    "targetHandle: portId, type: 'labeled', data?: {label?: str, "
    "pstyle?: 'default'|'smoothstep'|'step'|'straight'|'simplebezier'}}. "
    "Connect an OUT port to an IN port. Keep ids stable across updates so "
    "positions/edges survive. "
    "NODE ICON + SCREENSHOTS (optional; icon on every card incl. mdnote, "
    "screenshots on process/input/output/decision/note cards): "
    "data.icon = an icon from okuro's icon library, drawn in the node header "
    "next to the tag chip in the node's colour — pass the uuid from "
    "assets_icon_search, or '<set>/<name>' (e.g. 'lucide/camera'; sets via "
    "assets_icon_sets), or a bare name that exists in one set only; it is "
    "stored as the uuid. NEVER an emoji. "
    "data.images = [{path: '/abs/file.png', source: 'where it was taken (URL, "
    "route or command)', caption?: str}] — local PNG/JPEG/GIF/WebP files are "
    "stored in okuro's image store and the graph keeps only {id, caption}; "
    "the node shows the first as a thumbnail (+N for more), a click opens all "
    "with captions. On a re-save pass the stored {id, caption} back (or the "
    "same path again — identical bytes are never stored twice). Max 12 per node. "
    "LINKED ARTIFACTS + ANCHORS (optional): pass `artifacts` = [artifact ids] "
    "(okuro artifacts from artifact_write — reports, plans, evidence; find ids "
    "with artifact_search / artifact_list) to show them in the /flow READER "
    "beside the canvas, one tab each; omit `artifacts` on an update to keep the "
    "current links, [] clears them. A node may set data.anchor = a heading of a "
    "linked artifact — its text ('3. Pitfall catalogue'), its slug, or a leading "
    "part of it ('4d' finds '4d. Marketing migration …'); prefix "
    "'<artifact id>#' to pick the artifact when several are linked. It is "
    "stored as '<artifact id>#<heading slug>'; selecting the node scrolls the "
    "reader there and the heading highlights its nodes. ROW-LEVEL: an anchor "
    "may name a BLOCK of a heading's own text instead — stored "
    "'<artifact id>#<heading slug>/row:<key>' (a table row, keyed by its first "
    "cell: '| P07 | …' -> row:p07), '…/item:<n>' or '…/item:<n>.<m>' (a list "
    "item by position in the section, nested by parent.child) or '…/p:<n>' "
    "(the n-th paragraph). Loose input resolves to exactly ONE block: 'P07', "
    "'row P07', 'Stage 1 row P07', '4d item 2', '4d/item:2.1'; none or several "
    "-> refused with the candidates. The reader then marks that row/item, not "
    "the whole section. An unknown artifact id, heading or block is refused "
    "with what exists. Decoration only — nothing executes anchors."
)

_NODE_ITEM = {
    "type": "object",
    "description": "ReactFlow node. See the tool description for the full shape.",
    "additionalProperties": True,
}
_EDGE_ITEM = {
    "type": "object",
    "description": "ReactFlow edge connecting an out-port to an in-port.",
    "additionalProperties": True,
}


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="flow_designer_list",
            description=(
                "List all okuro-flow diagrams (summary: id, name, description, "
                "node_count, edge_count, timestamps). okuro-flow is the visual "
                "node-graph canvas at /flow."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="flow_designer_get",
            description="Get one okuro-flow diagram by id, including its full graph (nodes + edges).",
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Flow id (slug)."}
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="flow_designer_save",
            description=(
                "Create or update an okuro-flow diagram. Renders live in the web "
                "canvas at /flow on save. Pass `id` to update an existing flow "
                "(omit to create; a slug is derived from `name`). " + SCHEMA_DOC
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Existing flow id to update. Omit to create a new flow.",
                    },
                    "name": {"type": "string", "description": "Human title of the diagram."},
                    "description": {"type": "string", "description": "Optional one-line description."},
                    "nodes": {
                        "type": "array",
                        "items": _NODE_ITEM,
                        "description": "Graph nodes (see schema in tool description).",
                    },
                    "edges": {
                        "type": "array",
                        "items": _EDGE_ITEM,
                        "description": "Graph edges connecting node ports.",
                    },
                    "viewport": {
                        "type": "object",
                        "description": "Optional camera {x, y, zoom}.",
                        "additionalProperties": True,
                    },
                    "artifacts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "okuro artifact ids shown in the flow's reader (tabs, in this "
                            "order). Omit on update to keep the current links; [] clears."
                        ),
                    },
                },
                "required": ["name", "nodes"],
            },
        ),
        Tool(
            name="flow_designer_sync",
            description=(
                "The SYNC POINT between a flow and the okuro artifacts it links "
                "(reports shown in its reader). action 'status' (default): per "
                "linked artifact, whether the flow, the report or both moved past "
                "the point where they last agreed — state in-sync | flow-changed | "
                "report-changed | both | anchors-broken — with what changed: nodes "
                "added/removed/edited (title, sub, tag, body, section), report "
                "sections added/removed/edited, and anchors_broken: nodes whose "
                "section is not a heading of the report's newest version (with a "
                "suggested heading when one has the same section number). action "
                "'mark': call it LAST, after you made the two agree — it re-points "
                "a link at the newest version of its artifact (an updated report is "
                "a NEW artifact written with artifact_write(..., supersedes=<old "
                "id>); node anchors follow) and records the new sync point, so "
                "neither side reports a change. mark REFUSES while any node would "
                "point at a heading the newest version lacks: re-anchor those nodes "
                "first (flow_designer_save with artifacts=[<newest version>]). "
                "Pass artifact_id to act on one linked artifact only."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Flow id (slug)."},
                    "action": {"type": "string", "enum": ["status", "mark"],
                               "description": "status (default) or mark."},
                    "artifact_id": {"type": "string",
                                    "description": "One linked artifact (default: all)."},
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="flow_designer_delete",
            description="Delete an okuro-flow diagram by id.",
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Flow id (slug)."}
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="flow_designer_history",
            description=(
                "List prior-graph snapshots of an okuro-flow (newest first). Every "
                "overwrite snapshots the previous graph, so this is the recovery "
                "trail when a flow was cleared or clobbered. Pair with "
                "flow_designer_restore."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Flow id (slug)."}
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="flow_designer_restore",
            description=(
                "Restore an okuro-flow's graph from a history snapshot. Get the "
                "snapshot `seq` from flow_designer_history. The restore is itself "
                "reversible (it snapshots the current graph first)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Flow id (slug)."},
                    "seq": {
                        "type": "integer",
                        "description": "History snapshot seq to restore.",
                    },
                },
                "required": ["id", "seq"],
            },
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.flow_designer import storage
    from okuro.flow_designer.layout import apply_layout
    from okuro.flow_designer.links import artifact_counts, normalize_links
    from okuro.flow_designer.media import normalize_nodes

    try:
        if name == "flow_designer_list":
            flows = storage.list_flows()
            counts = artifact_counts()
            result = {"flows": [{**f.to_summary(), "artifact_count": counts.get(f.id, 0)}
                                for f in flows], "count": len(flows)}

        elif name == "flow_designer_get":
            flow = storage.get_flow(arguments["id"])
            result = flow.to_detail() if flow else {"error": f"Flow '{arguments['id']}' not found"}

        elif name == "flow_designer_save":
            # An agent has no renderer, so it cannot know how wide a node will
            # be — position is optional and the server places what was left
            # out (and untangles what was placed on top of something else).
            edges = arguments.get("edges") or []
            # icon names -> library ids, screenshot files -> image-store refs,
            # BEFORE layout: the estimate sizes a node by what it will show.
            nodes = normalize_nodes(arguments.get("nodes") or [], allow_paths=True)
            graph = {
                "nodes": apply_layout(nodes, edges, only_missing=True),
                "edges": edges,
            }
            if isinstance(arguments.get("viewport"), dict):
                graph["viewport"] = arguments["viewport"]
            # artifact links + node anchors: an anchor is resolved against the
            # links this save names, or — when it names none — the stored ones
            if "artifacts" in arguments:
                graph["artifacts"] = arguments.get("artifacts")
            links = graph.get("artifacts")
            if links is None and arguments.get("id"):
                current = storage.get_flow(arguments["id"])
                links = (current.graph or {}).get("artifacts") if current else None
            checked = normalize_links({**graph, "artifacts": links or []})
            graph["nodes"] = checked["nodes"]
            if "artifacts" in graph:
                graph["artifacts"] = checked["artifacts"]
            saved = storage.save_flow(
                id=arguments.get("id"),
                name=arguments["name"],
                description=arguments.get("description", ""),
                graph=graph,
                origin=_ORIGIN,
            )
            result = {
                "success": True,
                "flow": saved.to_summary(),
                "artifacts": (saved.graph or {}).get("artifacts") or [],
                "url": f"/flow?id={saved.id}",
                "reader_url": f"/work/flow/{saved.id}?reader=1",
            }

        elif name == "flow_designer_sync":
            from okuro.flow_designer import sync

            if (arguments.get("action") or "status") == "mark":
                try:
                    result = sync.mark_synced(arguments["id"], arguments.get("artifact_id") or None,
                                              by="reconcile", origin=_ORIGIN)
                except sync.AnchorsBroken as exc:
                    result = {"error": str(exc), "anchors_broken": exc.broken}
            else:
                result = sync.status(arguments["id"])
            if result is None:
                result = {"error": f"Flow '{arguments['id']}' not found"}

        elif name == "flow_designer_delete":
            ok = storage.delete_flow(arguments["id"], origin=_ORIGIN)
            result = {"success": ok, "id": arguments["id"]}

        elif name == "flow_designer_history":
            result = {
                "id": arguments["id"],
                "history": storage.list_history(arguments["id"]),
            }

        elif name == "flow_designer_restore":
            saved = storage.restore_history(
                arguments["id"], int(arguments["seq"]), origin=_ORIGIN
            )
            result = {"success": True, "flow": saved.to_summary()}

        else:
            result = {"error": f"Unknown tool: {name}"}
    except Exception as e:
        result = {"error": str(e)}

    return [TextContent(type="text", text=json.dumps(result, indent=2))]
