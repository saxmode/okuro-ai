# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: An argument a tool's input schema does not name is refused at dispatch, before the handler runs.
# index: imports | declared_names | unknown_argument_refusal
# AGENT_HEADER_END -->
"""Unknown tool arguments are refused at dispatch, not by the handler.

Most ``handle_tool`` branches splat ``**arguments`` into the implementation,
so an argument the tool does not take surfaced as a raw ``TypeError: got an
unexpected keyword argument`` — or, in a branch that reads ``args.get(...)``,
was dropped without a word and the call ran as if it had not been passed
(found 2026-11-03, review N3; only the three people write tools had a check
of their own).

The tool's input schema is the contract the client was shown, so it is the
one source of the names a call may carry. ``okuro.mcp._registry`` checks every
call to one of okuro's own tools against it before the approval gate and the
handler, so nothing runs and nobody is asked to approve a call that cannot
succeed. A schema that declares no ``properties``, or allows additional ones,
names no closed set and is not checked.
"""

from __future__ import annotations

from typing import Any, Mapping


def declared_names(schema: Any) -> frozenset[str] | None:
    """The argument names a schema closes over, or None when it is open."""
    if not isinstance(schema, Mapping):
        return None
    props = schema.get("properties")
    if not isinstance(props, Mapping):
        return None
    if schema.get("additionalProperties") not in (None, False):
        return None
    return frozenset(props)


def unknown_argument_refusal(tool: str, schema: Any, arguments: Mapping | None) -> str | None:
    """The refusal for arguments ``schema`` does not name, or None when all are known."""
    known = declared_names(schema)
    if known is None or not arguments:
        return None
    unknown = sorted(k for k in arguments if k not in known)
    if not unknown:
        return None
    names = ", ".join(f"`{k}`" for k in unknown)
    takes = ", ".join(sorted(known)) or "no arguments"
    noun = "argument" if len(unknown) == 1 else "arguments"
    return f"Refused: unknown {noun} {names} for {tool} — nothing was done. It takes: {takes}."
