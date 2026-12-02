# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE WRITE SEAM — no keyring secret value is stored by okuro, from
#   any caller. Two places, each the only one of its kind: every write
#   statement on an okuro.db connection (RedactingConnection), and every
#   non-read okuro MCP tool's arguments before its handler runs.
# index: constants | _snapshot | redact_value | is_write_sql | redact_params |
#   RedactingConnection | tool_args_need_redaction | redact_tool_write_args
# AGENT_HEADER_END -->
"""Caller-supplied text never reaches an okuro store with a secret value in it.

Owner rules 98357b4c + 2e01d825 (2026-10-14). The persistence seam in
:mod:`okuro.keyring.redact` covered what a SESSION said or did. It did not
cover what a caller asks okuro to store — write_memory, artifact_write,
note_create, todo_add, … — and measured on 2026-10-14 that is how values got
into agent_memory (3 rows) and artifacts (4 rows), from where bootstrap and
read_memory served them into later sessions.

TWO SEAMS, NOT ONE PER TOOL
1. :class:`RedactingConnection` — the connection class of every okuro.db
   connection (``SQLiteDB._make_conn``). Every INSERT / UPDATE / REPLACE (also
   behind a ``WITH``) has its STRING parameters redacted. That is every store
   write from every caller — MCP handler, web API, CLI, daemon job — because
   okuro writes through these connections and nothing else (no ``.cursor()``
   in the code base; checked 2026-10-14). No table stores a credential VALUE:
   the credential columns (sources.secret_key, managed_corpora.token_key,
   managed_repos.token_key) hold keyring NAMES.
2. :func:`redact_tool_write_args` — called by the MCP dispatcher right before
   an okuro tool's handler runs, for every tool whose tier is not ``read``
   (unknown tools are ``write``, so a new tool is covered by default). It
   also covers what never touches the DB: a delivery sent out, a prompt
   handed to another model, a file a tool writes.

EXEMPT: the keyring tools themselves — keyring_set must store the real value.

FAIL OPEN, LOUDLY. A redaction bug must not stop every okuro write; it logs
once and lets the write through. A locked vault has no values to compare.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any, Iterable, Mapping, Optional

from okuro.keyring import redact as _redact

logger = logging.getLogger(__name__)

#: Tools whose arguments must keep the real value.
EXEMPT_TOOLS = frozenset(
    {
        "keyring_set", "keyring_get", "keyring_delete", "keyring_list",
        "mcp__okuro__keyring_set", "mcp__okuro__keyring_get",
        "mcp__okuro__keyring_delete", "mcp__okuro__keyring_list",
    }
)

_LEAD = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.S)
_VERB = re.compile(r"(INSERT|UPDATE|REPLACE|WITH)\b", re.I)
_DML = re.compile(r"\b(INSERT|UPDATE|REPLACE)\b", re.I)

_warned = False
_values_for: tuple[int, list[str]] = (0, [])


def _snapshot() -> Optional[tuple[Any, dict[str, str], list[str]]]:
    """(pattern, value->name, values) of the current value set, or None."""
    global _values_for
    pattern, names = _redact._SECRETS.current()
    if pattern is None:
        return None
    if _values_for[0] != id(pattern):
        _values_for = (id(pattern), sorted(names, key=len, reverse=True))
    return pattern, names, _values_for[1]


def _sub(s: str, snap) -> str:
    pattern, names, values = snap
    if len(s) < _redact.MIN_LEN or not any(v in s for v in values):
        return s
    return pattern.sub(lambda m: f"[secret:{names[m.group(0)]}]", s)


def redact_value(value: Any, snap) -> Any:
    """``value`` with every secret replaced — str only; bytes etc. unchanged."""
    return _sub(value, snap) if isinstance(value, str) else value


def is_write_sql(sql: Any) -> bool:
    """True for INSERT / UPDATE / REPLACE, also behind leading comments or WITH."""
    if not isinstance(sql, str):
        return False
    m = _VERB.match(sql, _LEAD.match(sql).end())
    if not m:
        return False
    if m.group(1).upper() == "WITH":
        return _DML.search(sql) is not None
    return True


def redact_params(sql: Any, params: Any) -> Any:
    """The parameters of one statement, safe to store. Never raises."""
    global _warned
    if not params or not is_write_sql(sql):
        return params
    try:
        snap = _snapshot()
        if snap is None:
            return params
        if isinstance(params, Mapping):
            return {k: redact_value(v, snap) for k, v in params.items()}
        if isinstance(params, (list, tuple)):
            out = [redact_value(v, snap) for v in params]
            return type(params)(out) if isinstance(params, tuple) else out
        return params
    except Exception:  # noqa: BLE001 — never block a write on a redaction bug
        if not _warned:
            logger.warning("write seam: redaction failed — write passed through unredacted")
            _warned = True
        return params


class RedactingConnection(sqlite3.Connection):
    """sqlite3 connection whose write statements never store a secret value."""

    def execute(self, sql, parameters=(), /):  # type: ignore[override]
        return super().execute(sql, redact_params(sql, parameters))

    def executemany(self, sql, seq_of_parameters, /):  # type: ignore[override]
        if is_write_sql(sql):
            seq_of_parameters = (redact_params(sql, p) for p in seq_of_parameters)
        return super().executemany(sql, seq_of_parameters)


def tool_args_need_redaction(tool_name: str, args: Optional[Mapping[str, Any]] = None) -> bool:
    """Every okuro tool that is not tier ``read`` and not a keyring tool."""
    if tool_name in EXEMPT_TOOLS:
        return False
    from okuro.sense.tool_tiers import classify_tool

    try:
        return classify_tool(tool_name, args or {}) != "read"
    except Exception:  # noqa: BLE001 — unknown means write: redact
        return True


def redact_tool_write_args(tool_name: str, args: Any) -> Any:
    """``args`` of one okuro tool call, redacted when the tool writes."""
    global _warned
    if not isinstance(args, Mapping) or not tool_args_need_redaction(tool_name, args):
        return args
    try:
        if _snapshot() is None:
            return args
        return _redact.redact(args)
    except Exception:  # noqa: BLE001
        if not _warned:
            logger.warning("write seam: tool-argument redaction failed — passed through")
            _warned = True
        return args


__all__ = [
    "EXEMPT_TOOLS",
    "RedactingConnection",
    "is_write_sql",
    "redact_params",
    "redact_tool_write_args",
    "tool_args_need_redaction",
]
