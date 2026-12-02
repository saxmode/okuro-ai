# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE size ceiling for an okuro tool reply — derived from the measured size at which a client drops the whole okuro connection; cuts an oversized reply and says so.
# index: measured inputs (CLIENT_STDIO_KILL_BYTES, LARGEST_USEFUL_REPLY_BYTES) | REPLY_CEILING_BYTES | NOTE_RESERVE_BYTES | def encoded_size | def cut_to_encoded | def ceiling_note
# AGENT_HEADER_END -->
"""How big one okuro tool reply may get.

WHY A CEILING AT ALL. Claude Code reads a stdio MCP server line by line and
drops the WHOLE server when one message passes its buffer. Measured
2026-11-25T09:52:22Z (session 1ea224b2, MCP log): "wrote >16MB to stdout
without a JSON-RPC message boundary ... Disconnecting to prevent unbounded
memory growth". One ``cortex_search_code`` reply carried a 27.9 MB line of a
base64 research page; the agent lost every ``mcp__okuro__*`` tool. Four such
drops on record (10-29, 11-03, 11-24, 11-25), all one tool — but nothing stops
any tool that echoes file or web content from doing the same.

ONE INPUT SETS THE LIMIT, ONE CHECKS IT:

* :data:`CLIENT_STDIO_KILL_BYTES` — the client's cliff, measured (above). The
  log says "16MB" without saying MiB, so the smaller reading is used.
* :data:`LARGEST_USEFUL_REPLY_BYTES` — the largest reply a model actually
  worked through that was NOT a line-echo accident: ``assets_list`` at
  2,218,485 bytes (Claude Code tool-results files, 226 okuro results over its
  50,000-char preview limit, 2026-10-25..11-25; the four larger ones were all
  ``cortex_search_code`` hits inside base64 lines). Claude Code saves results
  over 50,000 chars to a file the model reads in chunks, so a reply above that
  preview limit is still read — the ceiling must sit above real use.

:data:`REPLY_CEILING_BYTES` is a quarter of the cliff. A test pins that it
stays above the largest useful reply, so a re-measurement that breaks the
order fails loudly instead of silently cutting real results.

SIZE IS MEASURED AS THE SHIM WRITES IT: ``json.dumps`` with ASCII escaping
(okuro.mcp.relay ``Shim.emit``), the most expansive encoding okuro's
transports use — a non-ASCII character costs 6-12 bytes there, not 1.

This module is stdlib-only, like the relay's budget module: it holds numbers
and pure text functions, and :mod:`okuro.mcp._registry` applies them at the
one seam every tool result passes (``call_tool_impl``).
"""

from __future__ import annotations

import json

#: Measured: the size at which Claude Code drops a stdio MCP server (see above).
CLIENT_STDIO_KILL_BYTES: int = 16_000_000

#: Measured: the largest reply a model worked through in normal use (see above).
LARGEST_USEFUL_REPLY_BYTES: int = 2_218_485

#: Derived: the most one okuro tool reply may weigh once encoded.
REPLY_CEILING_BYTES: int = CLIENT_STDIO_KILL_BYTES // 4

#: Room kept for the note that says a reply was cut.
NOTE_RESERVE_BYTES: int = 1_000


def encoded_size(text: str) -> int:
    """Bytes ``text`` takes inside a JSON-RPC line, as the stdio shim writes it."""
    return len(json.dumps(text))


def cut_to_encoded(text: str, budget: int) -> str:
    """The longest prefix of ``text`` whose encoded size fits ``budget``.

    Binary search on the prefix length: encoded size grows with the prefix,
    and escaping makes the char-to-byte ratio uneven, so no single ratio
    estimate is exact. Runs only on the oversized path.
    """
    if budget <= 2:
        return ""
    if encoded_size(text) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if encoded_size(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def ceiling_note(tool: str, encoded: int, ceiling: int = REPLY_CEILING_BYTES) -> str:
    """What the model is told when a reply was cut — what, why, what to do."""
    return (
        f"[okuro: the `{tool}` reply was {encoded:,} bytes once encoded; okuro cut it "
        f"to {ceiling:,} bytes (okuro.mcp.reply_limit). A reply over about "
        f"{CLIENT_STDIO_KILL_BYTES:,} bytes makes the client drop the whole okuro "
        "connection. Narrow the call — a smaller n or limit, a path, an offset — "
        "to see the rest.]"
    )


__all__ = [
    "CLIENT_STDIO_KILL_BYTES",
    "LARGEST_USEFUL_REPLY_BYTES",
    "NOTE_RESERVE_BYTES",
    "REPLY_CEILING_BYTES",
    "ceiling_note",
    "cut_to_encoded",
    "encoded_size",
]
