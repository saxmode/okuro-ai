# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow — the DECK DRIFT REPORT (P1.4, G6). At save time,
#   one record of every statement the deck shows — hero title and subtext, each
#   L1-L3 block, each L4 section — with the source span it cites and a supported
#   / unsupported / unverified verdict, plus the counts. Reuses the verify node's
#   verdicts where the text is unchanged and judges the rest (the hero text, any
#   topic that arrives unverified) against the artifact body. Stored on the deck
#   as ``drift``; the viewer shows the unsupported count. refuse_drift is the
#   prism.strict refusal.
# index: deck_drift | refuse_drift
# AGENT_HEADER_END -->
"""The final check the owner specified: "is the content true, and does it not
drift from reality" — asked of the deck as saved, not of an intermediate.

Two sources of verdicts, one report:

* **Verified upstream.** The verify node (``workflow.entail``) judged every
  authored statement against its topic's source. A verdict is reused only for
  the exact text it was reached on (``sha``); changed text is judged again.
* **Judged here.** The hero title and subtext are written at assemble time, by
  the agent, and reach no other gate. They — and anything unverified — are
  judged against the whole artifact body. Without a body the topic's own
  evidence spans (literal source slices) are the fallback; with neither, the
  statement is UNVERIFIED. Nothing is ever reported supported without a verdict.

Judgements made here are memoised per process on (source, statements), because
an agent may call assemble several times while it fixes component choices and
the hero text does not change between those calls.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional

from okuro.prism.authoring.audience import Statement, check_statements
from okuro.prism.workflow.entail import GATE, statement_rows, text_sha, verdict_of

logger = logging.getLogger(__name__)

VERSION = 1

#: (source + statements) digest -> {path: (verdict, added, note)}.
_MEMO: dict[str, dict[str, tuple[str, list[dict[str, str]], str]]] = {}


def _body_for(artifact_id: str) -> str:
    if not artifact_id:
        return ""
    try:
        from okuro.prism.workflow import gather as _gather   # the reader gather used
        return _gather.fetch_artifact_body(artifact_id)[1] or ""
    except Exception as exc:  # noqa: BLE001 — no body means UNVERIFIED, reported
        logger.warning("drift: could not read artifact %s: %s", artifact_id, exc)
        return ""


def _evidence(topics: list[Any]) -> str:
    spans = [f.evidence for t in topics for f in (getattr(t, "facts", None) or [])
             if getattr(f, "evidence", "")]
    return "\n\n".join(dict.fromkeys(spans))


def _judge(pending: list[Statement], *, provider: Optional[str],
           batch_fn) -> dict[str, tuple[str, list[dict[str, str]], str]]:
    if batch_fn is None:
        from okuro.prism.critic import critique_entailment_batch as batch_fn
    judge_id = f"{getattr(batch_fn, '__module__', '')}.{getattr(batch_fn, '__qualname__', '')}" \
               f"@{id(batch_fn)}"
    out: dict[str, tuple[str, list[dict[str, str]], str]] = {}
    by_source: dict[str, list[Statement]] = {}
    for s in pending:
        # An empty source goes to the judge too: it answers UNVERIFIED for it,
        # and a test double can stand in for that decision like any other.
        by_source.setdefault(s.source, []).append(s)
    for source, group in by_source.items():
        key = hashlib.sha256("\x00".join(
            [judge_id, source]
            + [f"{s.path}\x01{s.text}\x01{'|'.join(s.cites)}" for s in group]
        ).encode()).hexdigest()
        if key in _MEMO:
            out.update(_MEMO[key])
            continue
        report = check_statements(group, provider=provider, batch_fn=batch_fn)
        got = {c.path: (verdict_of(c), list(c.added), c.note) for c in report.checks}
        # An outage is worth retrying on the next assemble; a verdict is not.
        if not any(c.unverified for c in report.checks):
            _MEMO[key] = got
        out.update(got)
    return out


def deck_drift(
    authored: list[Any],
    *,
    title: str,
    subtext: str = "",
    body: Optional[str] = None,
    artifact_id: str = "",
    provider: Optional[str] = None,
    batch_fn=None,
) -> dict[str, Any]:
    """Every statement the deck shows, with its source span and a verdict.

    Returns ``{version, gate, counts: {statements, supported, unsupported,
    unverified, repaired}, statements: [{path, topic, col, level, text,
    spans, verdict, added, note, repaired, before?}]}``. Levels are the
    reader's L1-L4; hero rows carry level "hero" and col -1.
    """
    if body is None:
        body = _body_for(artifact_id)

    rows: list[dict[str, Any]] = []
    pending: list[Statement] = []
    for col, t in enumerate(authored):
        tid = getattr(t, "topic_id", "") or "?"
        verified = {c.get("path"): c for c in
                    ((getattr(t, "entailment", None) or {}).get("checks") or [])}
        source = body or _evidence([t])
        for r in statement_rows(t):
            row = {"path": r["path"], "topic": tid, "col": col, "level": r["level"],
                   "text": r["text"], "spans": list(r["cites"]), "repaired": False}
            v = verified.get(r["path"])
            if v and v.get("sha") == text_sha(r["text"]):
                row.update(verdict=v.get("verdict", "unverified"),
                           added=list(v.get("added") or []), note=v.get("note", ""),
                           repaired=bool(v.get("repaired")))
                if v.get("before"):
                    row["before"] = v["before"]
            else:
                pending.append(Statement(r["path"], r["text"], source, r["cites"]))
            rows.append(row)

    hero_source = body or _evidence(authored)
    hero: list[dict[str, Any]] = []
    for key, text in (("title", title), ("subtext", subtext)):
        if (text or "").strip():
            path = f"hero/{key}"
            hero.append({"path": path, "topic": "", "col": -1, "level": "hero",
                         "text": text.strip(), "spans": [], "repaired": False})
            pending.append(Statement(path, text.strip(), hero_source))
    rows = hero + rows

    judged = _judge(pending, provider=provider, batch_fn=batch_fn) if pending else {}
    for row in rows:
        if "verdict" not in row:
            verdict, added, note = judged.get(
                row["path"], ("unverified", [], "the statement was not judged"))
            row.update(verdict=verdict, added=added, note=note)

    counts = {v: sum(1 for r in rows if r["verdict"] == v)
              for v in ("supported", "unsupported", "unverified")}
    counts["statements"] = len(rows)
    counts["repaired"] = sum(1 for r in rows if r["repaired"])
    return {"version": VERSION, "gate": GATE, "counts": counts, "statements": rows}


def refuse_drift(drift: dict[str, Any]) -> None:
    """Refuse under prism.strict when any statement is not supported by the
    source; with strict off the same finding ships with the deck as a warning.

    ONE refusal naming every offending statement, not one per round trip."""
    from okuro.prism.config import warn_or_fail

    bad = [r for r in drift.get("statements") or [] if r.get("verdict") == "unsupported"]
    unv = [r for r in drift.get("statements") or [] if r.get("verdict") == "unverified"]
    if not bad and not unv:
        return
    n = (drift.get("counts") or {}).get("statements", 0)
    first = (bad or unv)[0]
    warn_or_fail(
        "entailment_unsupported" if bad else "entailment_unverified",
        f"{len(bad)} of {n} statement(s) assert facts the source does not support and "
        f"{len(unv)} could not be verified — first: {first['path']} "
        f"{[a.get('fact') for a in first.get('added') or []] or first.get('note', '')}. "
        "Facts never change: re-author the topic (prism_deck_author) or remove the "
        "claim from the title/subtext.",
        statements=[{"path": r["path"], "verdict": r["verdict"],
                     "added": [a.get("fact") for a in r.get("added") or []]}
                    for r in (bad + unv)[:20]],
    )


__all__ = ["VERSION", "deck_drift", "refuse_drift"]
