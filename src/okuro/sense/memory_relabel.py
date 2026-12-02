# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Relabel pre-288 memories that carry a measurement as 'evidence' —
#   gotcha / learning / architecture only, never decision / convention, never
#   owner_decision. Dry run by default; the apply touches 'unverified' rows only.
# index: constants | def measurement | def candidates | def relabel
# AGENT_HEADER_END -->
"""Which pre-288 memories are measured facts — and the one write that says so.

Owner decision 2026-11-28 (A12 option A, todo d9a390f0): migration 288 left
every older memory 'unverified', and every reader prints that label on nearly
every line. A gotcha, learning or architecture row that carries a measurement
— a DATE plus a COMMAND or MEASURED OUTPUT — is labelled 'evidence'.
Decision and convention rows stay 'unverified': some quote real owner
rulings, and only his words may make a row owner_decision.

The test is literal and conservative. A row without an ISO date is never
relabelled, however factual it reads. "Measured output" means a quantity with
a unit, a test/HTTP/exit/traceback line, or a measurement verb next to a
number; code spans are stripped first, so a CSS ``translateY(100%)`` is not a
measurement. A miss stays 'unverified', which is the honest default.
"""

from __future__ import annotations

import re

#: The only topics this relabel may touch.
EVIDENCE_TOPICS = ("gotcha", "learning", "architecture")
#: The migration that added the column; rows saved before it are "pre-288".
AUTHORITY_MIGRATION = "288_memory_authority.sql"

_DATE = re.compile(r"\b20\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b")
_TOOLS = (
    r"pytest|sqlite3|git|curl|python3?|okuro|grep|rg|ls|du|df|find|cat|sed|awk|"
    r"jq|systemctl|journalctl|docker|nvidia-smi|npx|npm|pnpm|vitest|uv|pip|ss|"
    r"lsof|ps|make|bash|ollama|tsc|node|wget|ffmpeg|mdadm|smartctl|lsblk|stat|"
    r"wc|diff|hyperfine|psql|playwright|ssh|rsync|zstd|tar|dig|openssl|caddy|"
    r"adb|gh|flock|timeout|env"
)
#: A shell command WITH arguments, in a code span or on a ``$ `` line.
_COMMAND = re.compile(
    r"`(?:\$ )?(?:[A-Z_]+=\S+\s+)*(?:[\w.~/-]*/)?(?:" + _TOOLS + r")\s+[^`\n]+`"
    r"|(?m:^\s*\$\s+\S+)"
)
_CODE_SPAN = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_UNIT = re.compile(
    r"(?<![\w.])\d[\d,]*(?:\.\d+)?\s?(?:%|ms|µs|us|ns|s|sec|secs|seconds|min|"
    r"mins|minutes|GB|MB|KB|kB|GiB|MiB|KiB|TB|TiB|bytes|B|tok/s|tokens|°C|W|"
    r"MHz|GHz|fps|it/s)(?!\w)"
)
_RUN_OUTPUT = re.compile(
    r"\b\d+\s+(?:passed|failed|errors?|skipped)\b|\bHTTP\s?[1-5]\d\d\b"
    r"|\bexit(?:ed)?\s+(?:code\s+)?\d+\b|\brc=\d+\b|Traceback \(most recent"
    r"|\b[A-Z]\w*(?:Error|Exception):"
)
_VERB = re.compile(
    r"\b(?:measured|measuring|measurement|verified|reproduced|observed|"
    r"benchmarked|counted|probed|re-?ran|re-?run)\b", re.I)
_NUMBER = re.compile(r"(?<![\w.-])\d[\d,]*(?:\.\d+)?(?![\w-])")


def measurement(content: str | None) -> str | None:
    """Why ``content`` counts as a measurement — ``"command"`` or
    ``"output"`` — or None when it does not."""
    text = content or ""
    if not _DATE.search(text):
        return None
    if _COMMAND.search(text):
        return "command"
    prose = _DATE.sub(" ", _CODE_SPAN.sub(" ", text))
    if _UNIT.search(prose) or _RUN_OUTPUT.search(prose):
        return "output"
    if _VERB.search(prose) and _NUMBER.search(prose):
        return "output"
    return None


def _cutoff(db) -> str | None:
    row = db.fetchone("SELECT applied_at FROM _migrations WHERE name = ?",
                      (AUTHORITY_MIGRATION,))
    return row["applied_at"] if row else None


def candidates(db) -> dict:
    """Every pre-288 'unverified' memory, sorted into what the rule decides.

    Returns ``{"cutoff", "eligible": [{id, topic, why}], "counts": {...}}``.
    ``counts`` has one entry per (topic, outcome) so the report can show what
    stayed and why — decision/convention rows are counted, never eligible.
    """
    cutoff = _cutoff(db)
    if cutoff is None:
        return {"cutoff": None, "eligible": [], "counts": {}}
    rows = db.fetchall(
        "SELECT id, topic, content FROM agent_memory "
        "WHERE authority = 'unverified' AND created_at < ?",
        (cutoff,),
    )
    eligible: list[dict] = []
    counts: dict[str, int] = {}
    for r in rows:
        topic = r["topic"] or "?"
        if topic not in EVIDENCE_TOPICS:
            outcome = "stays (topic)"
        else:
            why = measurement(r["content"])
            outcome = f"evidence ({why})" if why else "stays (no measurement)"
            if why:
                eligible.append({"id": r["id"], "topic": topic, "why": why})
        key = f"{topic}: {outcome}"
        counts[key] = counts.get(key, 0) + 1
    return {"cutoff": cutoff, "eligible": eligible, "counts": counts}


def relabel(db, *, apply: bool = False) -> dict:
    """Dry run by default. With ``apply``, sets authority='evidence' on the
    eligible rows in one transaction — and only where the row is still
    'unverified' and of an evidence topic, so a row the owner or an agent
    relabelled in the meantime is left alone."""
    found = candidates(db)
    ids = [e["id"] for e in found["eligible"]]
    changed = 0
    if apply and ids:
        marks = ",".join("?" for _ in EVIDENCE_TOPICS)
        with db.write():
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                cur = db.execute(
                    "UPDATE agent_memory SET authority = 'evidence' "
                    f"WHERE authority = 'unverified' AND topic IN ({marks}) "
                    f"AND id IN ({','.join('?' for _ in chunk)})",
                    (*EVIDENCE_TOPICS, *chunk),
                )
                changed += max(cur.rowcount, 0)
    return {**found, "applied": bool(apply), "changed": changed}
