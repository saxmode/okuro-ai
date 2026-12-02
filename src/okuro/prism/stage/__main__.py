# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Command line for the prism_stage tools, so any agent CLI (or a person) can
#   drive a motion-deck run without okuro's MCP server: same handlers, JSON in and out.
# index: main
# AGENT_HEADER_END -->
"""python -m okuro.prism.stage <tool> '<json arguments>'

    <tool> is open | build | check | factcheck | rule | page | launch (the prism_stage_* MCP tools).
    Example: python -m okuro.prism.stage open '{"source_path": "src.txt", "readers": ["Ada"]}'
"""

from __future__ import annotations

import asyncio
import json
import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    from okuro.prism.stage.mcp_tools import handle_tool
    args = json.loads(argv[1]) if len(argv) > 1 else {}
    out = json.loads(asyncio.run(handle_tool(f"prism_stage_{argv[0]}", args))[0].text)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
