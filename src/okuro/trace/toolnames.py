# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One logical tool, one name — strips the MCP server envelope every provider spells differently.
# index: SQL_EXPR | normalise | RESIDUE_NOTE
# AGENT_HEADER_END -->
"""The canonical name of a tool, independent of which front-end recorded it.

WHY THIS EXISTS, MEASURED
=========================

``bootstrap`` is stored under SEVEN different names. Counted on the live store
2026-09-30 (1,533,966 events, 489,936 of them tool calls, 646 distinct
``tool_name`` values)::

    5799  mcp__okuro__bootstrap          claude-code, current server label
     263  mcp__tm-launcher__bootstrap    claude-code, the pre-rename server
     140  bootstrap                      codex, which records no server at all
      16  mcp__okuro-sense__bootstrap    claude-code, the split-server era
      11  mcp__tm_launcher__bootstrap    same server, underscore spelling
       1  okuro:bootstrap
       1  okuro_bootstrap

Nothing unified them, so ``GROUP BY tool_name`` reported the largest spelling
as if it were the whole truth and every other spelling as a separate tool.
A cross-provider figure read off the exact name was not a small undercount —
it was a confident zero for every provider but one, indistinguishable from a
provider that never called the tool.

WHAT THE RULE IS, AND WHAT IT DELIBERATELY IS NOT
=================================================

It strips the MCP *server envelope* and keeps the tool's own name. Three
envelope shapes exist in the corpus, and each is recognised by a literal
prefix, never by a heuristic:

* ``mcp__<server>__<tool>`` — claude-code and codex. 532 of the 646 spellings.
* ``mcp_<server>_<tool>``   — gemini, which writes single underscores.
* ``<server>:<tool>``       — one event, but the shape is free to recognise.

IT DOES NOT STRIP A BARE ``<word>_`` PREFIX, and that is a measured decision,
not caution. ``playwright_evaluate`` looks exactly like a server prefix plus a
tool: it is not. ``mcp__playwright-ea__playwright_evaluate`` carries 637 events
in which ``playwright_evaluate`` is the whole tool name, against 1 event of the
bare spelling. A rule that stripped ``playwright_`` would split 637 rows away
from the tool they belong to in order to rescue 1. The same rule would swallow
``bootstrap_project`` into ``bootstrap`` and ``agent_bootstrap`` with it.

So ``okuro_bootstrap`` (1 event) stays unnormalised. It is named here as a
known, bounded residue rather than fixed by a rule that costs more than it buys.

THE GEMINI ARM CAN OVER-STRIP, AND THAT IS THE ONE LATENT HAZARD HERE
=====================================================================

``mcp_<server>_<tool>`` cannot be parsed unambiguously when the SERVER name
itself contains an underscore. Every gemini server name on disk today is
hyphenated — ``mcp_tm-launcher_session_report``, ``mcp_tm-cortex_cortex_search``
— so the split at the first underscore is correct for all 43 names measured
2026-09-30. But the store already holds an underscore spelling of that same
server from another front-end (``mcp__tm_launcher__bootstrap``, 11 events), so
a gemini install that wrote ``mcp_tm_launcher_bootstrap`` would normalise to
``launcher_bootstrap`` — over-stripped, and carrying no envelope, so the
"does an envelope survive" tripwire would pass it.

``tests/trace/test_toolnames.py::test_no_gemini_name_is_over_stripped`` is
aimed at exactly that: every one of the 43 measured gemini names must
normalise either to a key that also exists on claude-code/codex or to a name
in ``GEMINI_NATIVE`` there. A new gemini server whose name contains ``_``
fails it loudly instead of inventing a tool.

THE OTHER RESIDUE IS A FALSE MERGE, AND IT IS ALSO BOUNDED
==========================================================

Dropping the server means two unrelated servers exposing the same tool name
collapse into one key. Measured across the whole corpus, that happens to
generic verbs and nothing else::

    authenticate   Figma (2 server spellings) + Gmail       9 events
    view_image     codex builtin + mcp__comfyui__          122 events
    cortex_search  okuro + one mcp__context7__ event          1 event

Raw ``tool_name`` is kept on the row, unchanged, so a caller who needs the
server reads it from there. Nothing is lost; one column simply answers the
question 489,925 of 489,936 rows are actually asking.

WHY THE SQL EXPRESSION LIVES HERE TOO
=====================================

``agent_events.tool_norm`` is a SQLite GENERATED column, so the rule executes
inside the database and no ingester can forget to apply it. That leaves two
copies of one rule — this module's Python and the migration's SQL — and two
copies of a rule drift. :data:`SQL_EXPR` is the single source: migration 171
embeds this string literally, and ``tests/trace/test_toolnames.py`` asserts
both that the migration still contains it verbatim and that the SQL and
:func:`normalise` agree on every spelling in the corpus.
"""

from __future__ import annotations

# The normalisation rule, as SQLite. Embedded verbatim by migration
# 171_agent_events_tool_norm.sql — change it here and the parity test fails
# until the migration is regenerated.
#
# NOT `LIKE`, AND THAT IS THE WHOLE REASON THIS USES substr(). An earlier draft
# wrote the prefix tests as ``tool_name LIKE 'mcp\_\_%' ESCAPE '\'``, which is
# wrong twice over and silently:
#
#   * SQLite's LIKE folds ASCII case. ``'MCP__Srv__Tool' LIKE 'mcp\_\_%'`` is
#     1, so the SQL yielded 'Tool' where Python's startswith yielded the name
#     unchanged — the two copies of one rule disagreed on any capitalised name,
#     and `_tool_filter` comparing `tool_norm = normalise(tool)` would then
#     match nothing at all.
#   * ``PRAGMA case_sensitive_like`` is per-CONNECTION, so with LIKE the value
#     this expression computes depends on a connection setting. For an INDEXED
#     generated column that is a stale-index bug waiting to happen: the index
#     would hold values the expression no longer produces, and every lookup
#     through it would be quietly wrong.
#
# ``substr(tool_name, 1, 5) = 'mcp__'`` is a plain comparison. It is
# case-SENSITIVE, needs no ESCAPE, and no PRAGMA can change it.
#
# Branch order matters: ``mcp__a__b`` also starts with ``mcp_``, so the
# double-underscore arm must be tried first and the single-underscore arm must
# exclude it.
SQL_EXPR = """CASE
    WHEN tool_name IS NULL OR tool_name = '' THEN NULL

    -- mcp__<server>__<tool>  (claude-code, codex)
    WHEN substr(tool_name, 1, 5) = 'mcp__'
         AND instr(substr(tool_name, 6), '__') > 0
         AND substr(substr(tool_name, 6), instr(substr(tool_name, 6), '__') + 2) <> ''
        THEN substr(substr(tool_name, 6), instr(substr(tool_name, 6), '__') + 2)

    -- mcp_<server>_<tool>  (gemini). The second underscore is required, which
    -- is what keeps okuro's own mcp_health and mcp_catalog out of this arm.
    WHEN substr(tool_name, 1, 4) = 'mcp_'
         AND substr(tool_name, 1, 5) <> 'mcp__'
         AND instr(substr(tool_name, 5), '_') > 0
         AND substr(substr(tool_name, 5), instr(substr(tool_name, 5), '_') + 1) <> ''
        THEN substr(substr(tool_name, 5), instr(substr(tool_name, 5), '_') + 1)

    -- <server>:<tool>
    WHEN substr(tool_name, 1, 4) <> 'mcp_'
         AND instr(tool_name, ':') > 0
         AND substr(tool_name, instr(tool_name, ':') + 1) <> ''
        THEN substr(tool_name, instr(tool_name, ':') + 1)

    ELSE tool_name
END"""


def normalise(name: str | None) -> str | None:
    """The canonical name of ``name``, or None when there is no tool name.

    Mirrors :data:`SQL_EXPR` exactly; the parity test in
    ``tests/trace/test_toolnames.py`` is what keeps that true.

    >>> normalise("mcp__okuro__bootstrap")
    'bootstrap'
    >>> normalise("mcp_tm-cortex_cortex_search")
    'cortex_search'
    >>> normalise("okuro:bootstrap")
    'bootstrap'
    >>> normalise("playwright_evaluate")      # NOT a server prefix
    'playwright_evaluate'
    >>> normalise("mcp_health")               # okuro's own tool
    'mcp_health'
    """
    if not name:
        return None

    if name.startswith("mcp__"):
        rest = name[5:]
        head, sep, tail = rest.partition("__")
        if sep and tail:
            return tail
        return name

    if name.startswith("mcp_"):
        rest = name[4:]
        head, sep, tail = rest.partition("_")
        if sep and tail:
            return tail
        return name

    if ":" in name:
        head, _, tail = name.partition(":")
        if tail:
            return tail

    return name


# Spellings the rule knowingly leaves alone, with their measured event counts
# on the live store as of 2026-09-30. Quoted by the tests so a change to the
# rule has to face them.
RESIDUE_NOTE = {
    "okuro_bootstrap": "1 event — a bare server_tool prefix is unstrippable "
                       "without swallowing playwright_evaluate (637) and "
                       "bootstrap_project (1024)",
    "mcp__okuro": "1 event — server with no tool part; malformed, not a tool",
}

__all__ = ["SQL_EXPR", "normalise", "RESIDUE_NOTE"]
