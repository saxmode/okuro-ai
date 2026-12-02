# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface of the library consensus pass — compare what the
#   ingested sources say about one topic (agreements, contradictions, open
#   questions, with page / slide / timestamp citations) and list past runs.
# index: def get_tools | async def handle_tool (delegates to okuro.library.consensus)
# AGENT_HEADER_END -->
"""Two tools: run a consensus pass, list past passes."""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=data if isinstance(data, str)
                        else json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="library_consensus",
            description=(
                "Compare what the ingested files (books, papers, decks, recordings — see file_ingest) "
                "say about ONE topic. Gathers the top units of each matching file, makes ONE LLM call, "
                "and returns: positions per source, agreements (claims 2+ sources make), "
                "contradictions (source A says / source B says) and open questions — every citation "
                "names a file and its locator (page N / slide N / hh:mm:ss). Writes a report artifact "
                "and a stored run. write_kg=true also writes agreements ('supported by') and "
                "contradictions ('contradicts') to the knowledge graph — off by default."
            ),
            inputSchema={"type": "object", "properties": {
                "topic": {"type": "string", "description": "The question or topic to compare sources on (3+ characters)."},
                "project": {"type": "string", "description": "Only files of this project; omit for every file."},
                "write_kg": {"type": "boolean", "default": False,
                             "description": "Also write agreements and contradictions as knowledge-graph triples."},
            }, "required": ["topic"]},
        ),
        Tool(
            name="library_consensus_runs",
            description=(
                "List past library_consensus runs, newest first: topic, status (ok|partial|failed), "
                "report artifact id, file / agreement / contradiction counts. Pass run_id for one "
                "run in full (sources consulted and the parsed result)."
            ),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "run_id": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            }},
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.library import consensus

    a = arguments or {}
    try:
        if name == "library_consensus":
            return _text(consensus.run_consensus(a.get("topic") or "", a.get("project") or None,
                                                 write_kg=bool(a.get("write_kg"))))
        if name == "library_consensus_runs":
            if a.get("run_id"):
                return _text(consensus.get_consensus_run(a["run_id"]))
            return _text(consensus.list_consensus_runs(a.get("project") or None,
                                                       limit=int(a.get("limit") or 20)))
    except (ValueError, KeyError) as exc:
        return _text({"error": str(exc)})
    return _text({"error": f"unknown tool {name}"})
