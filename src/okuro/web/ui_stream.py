# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: ACT IN CONTEXT — the act targets (note, flow) and ui_stream(), the one
#   MCP tool that streams content into the page the user is looking at.
# index:
#   imports
#   ACT_TARGETS
#   class UiStreamError
#   def validate
#   def publish
# AGENT_HEADER_END -->
"""Act in context, as a class (owner ruling 4, 2026-10-13).

When the user asks the chat to do something in okuro, the chat (a) moves the
UI to that context, (b) does it with okuro's tools, (c) the user SEES it
happen. Three parts, one of them here:

  * the ACTION ROUTER (browser, ``shell/chat/action-router.ts``) — a map
    tool-name → {route, live view}, driven by the session's own
    ``tool_call_start`` / ``tool_call_done`` events (already on the SSE);
  * ``ui_stream(target, op, payload)`` (this module) — content as it is
    written, published on the session's event stream as a ``ui_stream`` event
    the open page renders;
  * the NORMAL write tool (``note_create`` / ``note_update`` /
    ``flow_designer_save``) persists the result, behind the normal gate.
    ``ui_stream`` writes NOTHING durable — it is a display channel, which is
    why it is read tier and needs no approval.

ONE TABLE. :data:`ACT_TARGETS` names every target kind, the tools that act on
it (they join the chat's core tool scope, so a chat can act from any page)
and how a payload is checked. A third case is one entry here plus a map
entry and a renderer on the page side.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

#: Every act-in-context target kind.
#:   tools    — the okuro tools that act on it (added to every chat scope)
#:   payload  — "text" (markdown chunks) | "jsonl" (one JSON object per line,
#:              each with a ``type`` in ``line_types``)
ACT_TARGETS: dict[str, dict[str, Any]] = {
    "note": {
        "label": "note",
        "tools": ("note_create", "note_update", "note_get"),
        "payload": "text",
    },
    "flow": {
        "label": "flow diagram",
        "tools": ("flow_designer_save", "flow_designer_get"),
        "payload": "jsonl",
        # The same line grammar the flow designer's own draw stream speaks
        # (lib/flow-stream.ts): meta → nodes → edges.
        "line_types": ("meta", "node", "edge"),
    },
}

OPS = ("begin", "append", "end")
#: One call's payload ceiling. A long note streams in several appends.
MAX_PAYLOAD_CHARS = 16_000
_TARGET = re.compile(r"^([a-z]+):([A-Za-z0-9][A-Za-z0-9_.\-]{0,127})$")


class UiStreamError(ValueError):
    """A ui_stream call that cannot be rendered — returned to the model."""


def act_tools() -> tuple[str, ...]:
    """Every tool any act target needs, in table order."""
    out: list[str] = []
    for spec in ACT_TARGETS.values():
        for name in spec["tools"]:
            if name not in out:
                out.append(name)
    return tuple(out)


def validate(target: Any, op: Any, payload: Any = None) -> dict[str, Any]:
    """Check one call; return the event body. Raises :class:`UiStreamError`."""
    if not isinstance(target, str) or not (m := _TARGET.match(target.strip())):
        raise UiStreamError(
            "target must be '<kind>:<id>' — "
            + " | ".join(f"{k}:<id>" for k in ACT_TARGETS)
            + " (id 'new' for a record not saved yet)"
        )
    kind, ident = m.group(1), m.group(2)
    spec = ACT_TARGETS.get(kind)
    if spec is None:
        raise UiStreamError(f"unknown target kind {kind!r} (have: {', '.join(ACT_TARGETS)})")
    if op not in OPS:
        raise UiStreamError(f"op must be one of {', '.join(OPS)}")
    text = "" if payload is None else payload
    if not isinstance(text, str):
        raise UiStreamError("payload must be a string")
    if len(text) > MAX_PAYLOAD_CHARS:
        raise UiStreamError(
            f"payload is {len(text)} chars; at most {MAX_PAYLOAD_CHARS} per call — "
            "split it over several appends"
        )
    if op == "append" and not text:
        raise UiStreamError("append needs a payload")
    lines: Optional[list[dict]] = None
    if spec["payload"] == "jsonl" and text:
        lines = []
        for n, raw in enumerate(text.splitlines(), 1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError as exc:
                raise UiStreamError(f"payload line {n} is not JSON: {exc}") from exc
            if not isinstance(obj, dict) or obj.get("type") not in spec["line_types"]:
                raise UiStreamError(
                    f"payload line {n} must be an object with type in "
                    f"{', '.join(spec['line_types'])}"
                )
            lines.append(obj)
    body: dict[str, Any] = {"target": f"{kind}:{ident}", "kind": kind, "id": ident, "op": op}
    if lines is not None:
        body["lines"] = lines
    elif text:
        body["payload"] = text
    return body


def publish(session_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Put one validated call on the session's event stream (SSE + transcript)."""
    from okuro.bridge.streaming import get_registry

    event = get_registry().publish_session_event(session_id, {"type": "ui_stream", **body})
    return {"ok": True, "target": body["target"], "op": body["op"], "seq": event.get("seq")}


__all__ = [
    "ACT_TARGETS",
    "MAX_PAYLOAD_CHARS",
    "OPS",
    "UiStreamError",
    "act_tools",
    "publish",
    "validate",
]
