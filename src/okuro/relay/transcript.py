# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Incremental, per-provider transcript readers for the Context Relay.
# index: imports | MARKER_RE | Reading | def scan | def _parse_claude | def _parse_claude_subagent |
#   def _parse_codex | def _parse_antigravity | PARSERS | def claude_subagent_path
# AGENT_HEADER_END -->
"""Read what the relay needs from a provider transcript, incrementally.

Each provider writes its own JSONL transcript. The shapes below were MEASURED
on this machine (2026-11-07/08), not taken from docs:

* Claude Code — ``type: assistant`` rows carry ``message.usage``; the context
  size is ``input_tokens + cache_read_input_tokens + cache_creation_input_tokens``
  of the latest one. Compaction is a ``type: system, subtype: compact_boundary``
  row. Sidechain rows are skipped in a session's own transcript.
* Claude Code SUBAGENT — its own file, ``<dir of the parent transcript>/
  <session_id>/subagents/agent-<agent_id>.jsonl``; every row is a sidechain
  row carrying ``agentId``, and it has the same usage and compact_boundary
  rows (measured 2026-11-27, Claude Code 2.1.332: 19 of 543 subagent
  transcripts on this machine had compacted, at up to 850k tokens).
* Codex CLI — ``type: event_msg`` rows whose ``payload.type`` is
  ``token_count`` carry ``payload.info.last_token_usage.input_tokens`` (cached
  input is included) and ``payload.info.model_context_window``. Compaction is
  a top-level ``type: compacted`` row.
* Antigravity (agy) — rows carrying ``input_tokens`` (``PLANNER_RESPONSE``,
  ``CHECKPOINT``); context = ``input_tokens + cache_read_tokens``. Compaction is
  a ``type: CHECKPOINT`` row.

The checkpoint marker (``RELAY-CHECKPOINT ck-<hex12> session=<id>``) is found
by a plain substring search on each new line, whatever the provider wraps it
in, and only counts when its session matches the transcript's session.

A scan never raises. A missing or unreadable file yields an empty ``Reading``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

#: Mirrors okuro.sense.checkpoint.MARKER_RE — duplicated on purpose: this
#: package is stdlib-only and must not import the store.
MARKER_RE = re.compile(r"RELAY-CHECKPOINT (ck-[0-9a-f]{12}) session=([A-Za-z0-9_.:-]{1,128})")

#: First sight of a long transcript: read only its tail. A 198 MB Claude
#: transcript tail-read took 2.6 ms (measured); a full read would take seconds.
FIRST_SCAN_BYTES = 4 * 1024 * 1024
#: Bound on one incremental read, so a hook never stalls on a burst.
MAX_SCAN_BYTES = 32 * 1024 * 1024


@dataclass
class Reading:
    """What one scan learned. ``None`` means "not seen in this scan"."""
    offset: int = 0
    context_tokens: int | None = None
    window: int | None = None
    #: in file order: ("compact", context_before, manual) and
    #: ("checkpoint", id, context_when_seen)
    events: list[tuple] = field(default_factory=list)
    model: str | None = None
    partial: bool = False


def _num(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _parse_claude(row: dict, r: Reading) -> None:
    if row.get("isSidechain"):
        return
    t = row.get("type")
    if t == "assistant":
        msg = row.get("message") or {}
        u = msg.get("usage")
        if isinstance(u, dict):
            ctx = (_num(u.get("input_tokens")) + _num(u.get("cache_read_input_tokens"))
                   + _num(u.get("cache_creation_input_tokens")))
            if ctx:
                r.context_tokens = ctx
        if msg.get("model"):
            r.model = msg["model"]
    elif t == "system" and row.get("subtype") == "compact_boundary":
        meta = row.get("compactMetadata") or {}
        pre = _num(meta.get("preTokens")) or r.context_tokens
        r.events.append(("compact", pre, meta.get("trigger") == "manual"))
        r.context_tokens = _num(meta.get("postTokens")) or None


def _parse_claude_subagent(row: dict, r: Reading) -> None:
    """A subagent's own transcript: all of it is sidechain, all of it counts."""
    _parse_claude({**row, "isSidechain": False}, r)


def _parse_codex(row: dict, r: Reading) -> None:
    t = row.get("type")
    if t == "compacted":
        r.events.append(("compact", r.context_tokens, False))
        r.context_tokens = None
        return
    p = row.get("payload")
    if not isinstance(p, dict):
        return
    if t == "event_msg" and p.get("type") == "token_count":
        info = p.get("info") or {}
        last = info.get("last_token_usage") or {}
        ctx = _num(last.get("input_tokens"))
        if ctx:
            r.context_tokens = ctx
        if info.get("model_context_window"):
            r.window = _num(info["model_context_window"])
    elif t == "turn_context" and p.get("model"):
        r.model = p["model"]


def _parse_antigravity(row: dict, r: Reading) -> None:
    t = row.get("type")
    has_usage = "input_tokens" in row
    ctx = (_num(row.get("input_tokens")) + _num(row.get("cache_read_tokens"))) if has_usage else 0
    if t == "CHECKPOINT":
        r.events.append(("compact", ctx or r.context_tokens, False))
        r.context_tokens = None
        return
    if ctx:
        r.context_tokens = ctx
    if row.get("model"):
        r.model = row["model"]


def _parse_none(row: dict, r: Reading) -> None:
    """Cursor: no transcript shape measured yet. Reading the file still finds the
    checkpoint marker (a plain substring search); sizes come from the hook."""


PARSERS = {
    "claude-code": _parse_claude,
    "claude-code/subagent": _parse_claude_subagent,
    "codex": _parse_codex,
    "antigravity": _parse_antigravity,
    "cursor": _parse_none,
}


def claude_subagent_path(parent_transcript: str | None, session_id: str, agent_id: str) -> str | None:
    """Where Claude Code writes a subagent's own transcript.

    A subagent's hook payload carries the PARENT's ``session_id`` and
    ``transcript_path`` (measured 2026-11-27: every PostToolUse, PreCompact,
    SessionStart and PostCompact of a subagent; only SubagentStop adds
    ``agent_transcript_path``), so the path is derived from them.
    """
    if not parent_transcript or not session_id or not agent_id:
        return None
    return os.path.join(os.path.dirname(parent_transcript), session_id, "subagents",
                        f"agent-{agent_id}.jsonl")


def scan(provider: str, path: str | None, offset: int, session_id: str) -> Reading:
    """Read ``path`` from ``offset`` and return what changed.

    ``offset`` < 0 means first sight: start at most FIRST_SCAN_BYTES before
    the end. A file shorter than ``offset`` was replaced: start over.
    """
    r = Reading(offset=max(offset, 0))
    parse = PARSERS.get(provider)
    if not parse or not path:
        return r
    try:
        size = os.path.getsize(path)
    except OSError:
        return r
    if offset < 0:
        start = max(0, size - FIRST_SCAN_BYTES)
        r.partial = start > 0
    elif offset > size:
        start = 0
    else:
        start = offset
    end = min(size, start + MAX_SCAN_BYTES)
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(end - start)
    except OSError:
        return r
    # Only consume complete lines; a half-written last line is read next time.
    cut = data.rfind(b"\n")
    if cut < 0:
        r.offset = start
        return r
    chunk, r.offset = data[: cut + 1], start + cut + 1
    first = True
    for raw in chunk.split(b"\n"):
        if not raw:
            continue
        line = raw.decode("utf-8", "replace")
        if first and start > 0 and offset < 0:
            first = False
            continue  # a tail read starts mid-line
        first = False
        if "RELAY-CHECKPOINT" in line:
            for m in MARKER_RE.finditer(line.replace('\\"', '"')):
                if m.group(2) == session_id:
                    r.events.append(("checkpoint", m.group(1), r.context_tokens))
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            try:
                parse(row, r)
            except Exception:
                continue
    return r
