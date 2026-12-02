# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The match-decision log — one JSON line per decision of every matcher
#   that maps words to things (project resolver, role matcher): the query, the
#   candidates with their scores, the rule that decided and what it chose. So a
#   miss is found by reading the log, not by accident.
# index: LOG_NAME | MAX_BYTES | def log_path | def record | def read
# AGENT_HEADER_END -->
"""Match decisions, logged.

``~/.okuro/telemetry/match-decisions.jsonl`` (``$OKURO_HOME`` honoured, at call
time). Append-only, one decision per line::

    {"ts": "...", "kind": "project", "query": "implement okuro-action-bar",
     "chosen": "okuro", "rule": "compound-head",
     "candidates": [{"id": "okuro", "score": 5}], ...}

When the file passes :data:`MAX_BYTES` it is moved to ``<name>.1`` (one
generation kept). :func:`record` never raises: a matcher must answer even when
its log cannot be written.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

LOG_NAME = "match-decisions.jsonl"
MAX_BYTES = 5 * 1024 * 1024
#: A query is logged up to this many characters — enough to label it later.
QUERY_CHARS = 400
#: Candidates kept per decision, best first.
MAX_CANDIDATES = 8


def log_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "telemetry" / LOG_NAME


def record(kind: str, query: str, chosen: Optional[str], *, rule: Optional[str],
           candidates: Iterable[dict] = (), **extra: Any) -> None:
    """Append one decision. ``candidates`` are ``{"id", "score", ...}`` dicts,
    best first; ``extra`` carries the matcher's own bars (threshold, margin,
    why it declined). Never raises."""
    try:
        row = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "kind": kind,
            "query": (query or "")[:QUERY_CHARS],
            "chosen": chosen,
            "rule": rule,
            "candidates": list(candidates)[:MAX_CANDIDATES],
            **extra,
        }
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > MAX_BYTES:
            os.replace(p, p.with_name(LOG_NAME + ".1"))
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except Exception as exc:  # noqa: BLE001 — the log must never break a match
        log.debug("match decision not logged: %s", exc)


def read(kind: Optional[str] = None, limit: int = 500) -> list[dict]:
    """The most recent decisions, newest last; ``kind`` filters. Unreadable
    lines are skipped."""
    p = log_path()
    if not p.exists():
        return []
    out: list[dict] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if kind is None or row.get("kind") == kind:
            out.append(row)
    return out[-limit:] if limit else out


__all__ = ["LOG_NAME", "MAX_BYTES", "log_path", "record", "read"]
