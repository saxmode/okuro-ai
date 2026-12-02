# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface of okuro.library — the gap map: what a project asks
#   about that no ingested document covers. Run one, or read the latest.
# index: def get_tools | async def handle_tool (delegates to okuro.library.gaps)
# AGENT_HEADER_END -->
"""Two tools: ``library_gaps`` runs a gap map, ``library_gaps_latest`` reads one."""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=data if isinstance(data, str)
                        else json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="library_gaps",
            description=(
                "Gap map for a project: what its open todos, charter, progress, thoughts and "
                "role handovers ask about that no ingested file (file_ingest) covers. One LLM "
                "call distils the project's knowledge needs (cached; refresh=true re-distils), "
                "then each need is searched in the file library — project files and untagged "
                "ones — and classed covered (best ≥0.62 and 2+ files) / thin / missing (<0.50), "
                "with the top 3 hits (title, locator, similarity) as evidence. Writes a report "
                "artifact and stores the run. Embed service down → needs are 'unscored', never "
                "'missing'."
            ),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string", "description": "okuro project slug."},
                "refresh": {"type": "boolean", "default": False,
                            "description": "Re-distil the needs from the current sources (1 LLM call). "
                                           "Default reuses the needs of the last run when there is one."},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_gaps_latest",
            description=(
                "The latest stored gap map of a project — needs, coverage class per need with "
                "evidence, counts, report artifact id. No LLM call, no search. run=null when the "
                "project has none yet."
            ),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
            }, "required": ["project"]},
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.library import gaps

    a = arguments or {}
    try:
        if name == "library_gaps":
            return _text(gaps.run_gap_map(a["project"], refresh=bool(a.get("refresh")),
                                          created_by="mcp.library_gaps"))
        if name == "library_gaps_latest":
            return _text({"run": gaps.latest_gap_map(a["project"])})
    except (ValueError, KeyError) as exc:
        return _text({"error": str(exc)})
    return _text({"error": f"unknown tool {name}"})
