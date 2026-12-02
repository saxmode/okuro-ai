# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.trace — raw execution-trace store backing Meta-Harness P1.
# index: def ingest_all | def run_detectors | def ingest_task
# AGENT_HEADER_END -->
"""okuro.trace — raw agent execution-trace store.

Backs Meta-Harness P1 (full-trace access): prior agent sessions are
stored as raw events, not summaries, so a future agent can inspect
what actually happened (tool calls, errors, decisions) rather than
rely on the compressed gotchas/decisions in :mod:`okuro.sense`.

Provider-agnostic: tables distinguish sessions via a ``provider``
column. Each provider has its own ingester because CLIs store
transcripts differently on disk, but the query surface (MCP tools
in :mod:`okuro.trace.mcp_tools`) is unified.

Implemented providers:

* ``claude-code`` — reads ``~/.claude/projects/**/*.jsonl``
* ``codex``       — reads ``~/.codex/sessions/**/rollout-*.jsonl``
* ``antigravity`` — reads ``~/.gemini/antigravity-cli/conversations/*.db`` (JSON transcript first)
* ``cursor``      — reads ``~/.cursor/projects/*/agent-transcripts/**/*.jsonl``
* ``gemini``      — reads ``~/.gemini/tmp/**/chats/session-*.json``
                    (HISTORICAL: the Gemini CLI was retired 2026-07-18; the
                    165 archived files are frozen but still the only record
                    of those 167 sessions, so the ingester stays)
"""

from __future__ import annotations

import logging

from .antigravity import ingest_antigravity
from .claude_code import ingest as ingest_claude_code
from .codex import ingest as ingest_codex
from .cursor import ingest as ingest_cursor
from .gemini import ingest as ingest_gemini

logger = logging.getLogger(__name__)


def ingest_all(*, force: bool = False) -> dict:
    """Run every known provider ingester. Returns a per-provider summary.

    Each provider runs in its own try/except so one failed ingester does
    not silently kill the others — partial coverage is better than none.
    Failures are surfaced as ``{"error": "<Type>: <msg>"}`` in the result dict
    and logged with their traceback.

    The exception TYPE is in both, deliberately. ``str(KeyError(0))`` is the
    single character ``0``; the antigravity walk reported exactly that for
    seven weeks and it named neither the fault nor the line. A report that
    cannot be acted on is the same as no report.

    ``force`` re-reads sources whose mtime the store already holds. It lives
    HERE rather than at the caller because ``trace_index`` used to hand-roll
    its own forced pass over a hand-written provider list — and that list had
    dropped antigravity, so a forced re-index silently skipped the one
    provider whose data was stale. One list, in the module that owns it.
    """
    results: dict = {}
    for name, fn in (
        ("claude-code", ingest_claude_code),
        ("codex", ingest_codex),
        ("antigravity", ingest_antigravity),
        ("cursor", ingest_cursor),
        ("gemini", ingest_gemini),
    ):
        try:
            results[name] = fn(force=force)
        except Exception as e:
            logger.exception("trace: ingester %s failed", name)
            results[name] = {"error": f"{type(e).__name__}: {e}"}
    return results


def run_detectors(*, since: str | None = None) -> dict:
    """The two Stop-time detectors over what ingest just stored, every
    provider (:mod:`okuro.trace.detectors`), then the agent-protocol rule
    detectors over every session, subagents included
    (:mod:`okuro.trace.rule_detectors`, under ``"rules"``; log only). A rule
    run that crashes is one more error of this unit, never a lost result.
    A module attribute so the ingest-task tests can stand it in without
    touching a live store."""
    from . import rule_detectors
    from .detectors import run

    out = run(since=since)
    try:
        out["rules"] = rule_detectors.run(since=since)
        out["errors"] = out.get("errors", 0) + out["rules"].get("errors", 0)
    except Exception as e:  # noqa: BLE001 — the profile detectors' result stands
        logger.exception("trace: rule detectors failed")
        out["rules"] = {"error": f"{type(e).__name__}: {e}"}
        out["errors"] = out.get("errors", 0) + 1
    return out


def ingest_task() -> dict:
    """Daemon entry for ``trace-ingest`` (``trace_index`` keeps :func:`ingest_all`).

    The scheduler never reads a handler's return value (it records how the
    handler ENDED), so the per-provider ``{"error": ...}`` and an ingester's
    ``errors`` count were invisible on this path. Now a crashed ingester, or
    one whose files failed, makes the run partial — all of them, skipped
    (okuro.system.job_status).

    After the ingesters, the profile-compliance and codebase-intel detectors
    score the replies just stored (``results["detectors"]``). They run HERE,
    not in :func:`ingest_all`, so a manual ``trace_index`` never appends to
    the violations log as a side effect. A detector failure counts as one
    failed unit, like an ingester's.
    """
    import time

    from okuro.system.job_status import finish

    # indexed_at's format and clock (SQLite datetime('now') is system UTC):
    # a first detector run covers what THIS ingest touched, nothing older.
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    results = ingest_all()
    try:
        results["detectors"] = run_detectors(since=since)
    except Exception as e:
        logger.exception("trace: ingest-time detectors failed")
        results["detectors"] = {"error": f"{type(e).__name__}: {e}"}
    failed = []
    ingesters_failed = 0
    for name, r in results.items():
        if not isinstance(r, dict):
            continue
        if r.get("error"):
            failed.append(f"{name}: {r['error']}")
        elif isinstance(r.get("errors"), int) and r["errors"] > 0:
            unit = "session(s)" if name == "detectors" else "file(s)"
            failed.append(f"{name}: {r['errors']} {unit} failed")
        else:
            continue
        ingesters_failed += name != "detectors"
    # `done` counts INGESTERS only. The detectors succeeding over nothing new
    # must not turn a run whose every ingester crashed into a partial one;
    # the detectors failing still makes a run partial.
    ingesters = sum(1 for k in results if k != "detectors")
    finish(ingesters - ingesters_failed, len(failed), "trace ingesters",
           why="; ".join(failed)[:300])
    return results


__all__ = [
    "ingest_all",
    "ingest_task",
    "run_detectors",
    "ingest_antigravity",
    "ingest_claude_code",
    "ingest_codex",
    "ingest_cursor",
    "ingest_gemini",
]
