# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 6 (verify) — the entailment gate on every
#   authored level (P1.3, D7). Author writes the source up FOR THIS READER; that
#   is the workflow's rewording step. Every statement it wrote (each L1-L3 block,
#   each L4 section) is judged against the source document (whole body when it
#   fits one read, else the topic's sections) plus the spans it cites. Unsupported
#   statements get a bounded repair (REPAIR_ROUNDS) naming each offence, then a
#   re-check. Verdicts ride on the AuthoredTopic; assemble refuses what is still
#   unsupported under prism.strict.
# index: GATE | REPAIR_ROUNDS | statement_rows | topic_source | verify_topic | verify_all |
#   judge_sources
# AGENT_HEADER_END -->
"""Node 6 — verify: no invented fact survives authoring.

The 2026-09-21 rack-NAS deck's L4 told the reader a new NAS "sips single-digit
watts" (the source says 15-20 W) and that it "pays for itself within a year or
two" (the source says nothing of the kind). Nothing between author and the slide
compared a written sentence with the document.

This node does, per statement, with the entailment machine the retired compiler
built for its rewrite pass (``authoring.audience.check_statements`` over
``critic``'s judge): one set of rules, one verdict type, a bounded re-ask.

* **What is a statement.** Each authored block at L1-L3 (its sentence plus its
  item rows) and each L4 section (heading plus body) — exactly what the deck
  renders since P1.2.
* **What it is judged against.** The artifact body, verbatim — whole when it
  fits one read, else the sections the topic was gathered from
  (``gather._material_for_topic``) — with the evidence spans of the facts the
  block cites shown as pointers. Never gather's fact sentences: those are a
  rewording, not the source.
* **Repair, bounded.** Failing statements go back to the model with each
  flagged fact named, at most ``REPAIR_ROUNDS`` times, preferring deletion of a
  doubtful clause to a new inference. Only their text changes — block counts,
  item counts, shapes and ids stay, so component choices made on the verified
  output stay valid.
* **No refusal here.** A refusal from inside the author loop would drop the
  topic in ``author_all``'s fail-soft; the verdicts travel instead and
  ``assemble`` refuses under strict, where every other quality refusal lives.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional

from okuro.prism.authoring.audience import Statement, StatementCheck, check_statements
from okuro.prism.compiler import llm
from okuro.prism.workflow.gather import _material_for_topic
from okuro.prism.workflow.source import SourceText
from okuro.prism.workflow.types import (
    AuthoredTopic,
    RecipientBrief,
    Understanding,
    WorkflowTopic,
)

logger = logging.getLogger(__name__)

#: Part of the verify node's cache key: a changed gate re-verifies cached decks.
GATE = "entailment-v5"

#: Repair rounds per topic: each is one repair call for the still-unsupported
#: statements, then a re-judge of what changed. The compiler's rewrite gate
#: re-asks once; measured on the rack-NAS deck (P1 authoring, 84 statements),
#: one round left 6 unsupported — a repair can fix one fact and keep another.
REPAIR_ROUNDS = 2

SLIDE_LEVELS = ("L1", "L2", "L3")


def text_sha(text: str) -> str:
    """Identity of the exact text a verdict was reached on."""
    return hashlib.sha256((text or "").strip().encode()).hexdigest()[:16]


def _row_text(row: Any, columns: list[str]) -> str:
    """One item row as the judge reads it. Every cell, however wide the row: a
    table row carries one cell per column (P1.8), and a cell past the third is
    as much a claim as the first. With column names, each value is labelled
    ("Location: Niederweningen ZH") so the judge knows what it asserts."""
    cells = [str(x) for x in (row or [])]
    if columns:
        parts = [(f"{c}: {v}" if c.strip() else v) for c, v in zip(columns, cells)
                 if v.strip()]
        parts += [v for v in cells[len(columns):] if v.strip()]
    else:
        parts = [v for v in cells if v.strip()]
    return " · ".join(parts)


def _block_text(block: Any) -> str:
    columns = [str(c) for c in (getattr(block, "columns", None) or [])]
    rows = [_row_text(row, columns)
            for row in (getattr(block, "items_content", None) or [])]
    return "\n".join([getattr(block, "text", "") or ""] + [r for r in rows if r]).strip()


def _section_text(section: Any) -> str:
    heading = (getattr(section, "heading", "") or "").strip()
    body = (getattr(section, "body", "") or "").strip()
    return f"## {heading}\n\n{body}".strip() if heading else body


def _short(block_id: str, topic_id: str, level: str) -> str:
    prefix = f"{topic_id}.{level}."
    return block_id[len(prefix):] if block_id.startswith(prefix) else block_id


def statement_rows(topic: Any) -> list[dict[str, Any]]:
    """Every authored statement the deck renders for ``topic``, in deck order.

    ``{path, level, text, cites}`` — path ``<topic>/<L1-L4>/<block|sN>``, cites =
    the verbatim evidence spans of the facts a block draws on. Tolerant of
    partial topics (``getattr`` throughout): a reporting pass must never be the
    reason a save explodes.
    """
    tid = getattr(topic, "topic_id", "") or "?"
    evidence = {f.id: f.evidence for f in (getattr(topic, "facts", None) or [])
                if getattr(f, "evidence", "")}
    rows: list[dict[str, Any]] = []
    levels = getattr(topic, "levels", None) or {}
    for lvl in SLIDE_LEVELS:
        for b in getattr(levels.get(lvl), "blocks", None) or []:
            cites = tuple(dict.fromkeys(evidence[f] for f in (b.fact_ids or [])
                                        if f in evidence))
            rows.append({"path": f"{tid}/{lvl}/{_short(b.id or '', tid, lvl)}",
                         "level": lvl, "text": _block_text(b), "cites": cites})
    l4 = getattr(topic, "l4", None)
    for n, s in enumerate(getattr(l4, "sections", None) or [], 1):
        rows.append({"path": f"{tid}/L4/s{n}", "level": "L4",
                     "text": _section_text(s), "cites": ()})
    return rows


def topic_source(topic: WorkflowTopic, understanding: Understanding, src: SourceText) -> str:
    """The verbatim text this topic's material was gathered from."""
    batches, _refs, _view = _material_for_topic(topic, understanding, src)
    return "\n\n".join(b for b in batches if b).strip()


def verdict_of(check: StatementCheck) -> str:
    if check.passed:
        return "supported"
    return "unverified" if check.unverified else "unsupported"


# ── the bounded repair ────────────────────────────────────────────────────────

_REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["statements"],
    "properties": {
        "statements": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "text"],
                "properties": {
                    "id": {"type": "string"},
                    "heading": {"type": "string"},
                    "text": {"type": "string", "minLength": 1},
                    "items": {"type": "array",
                              "items": {"type": "array", "items": {"type": "string"}}},
                },
            },
        },
    },
}

_REPAIR_SYSTEM = """You are the AUTHOR node of the prism deck workflow, repairing \
your own statements. A judge compared every statement you wrote with the SOURCE — \
the document's own words — and found that the statements below assert facts the \
SOURCE does not support. Each comes with the flagged facts and why.

Rewrite ONLY these statements. Remove or correct every flagged fact so that what \
remains is supported by the SOURCE; keep everything the statement says that IS \
supported, its job on the slide, and its voice for this reader. Never add a new \
fact, figure, name, example, benefit or comparison. Numbers, ranges and \
qualifiers come from the SOURCE exactly.

When a flagged fact cannot be stated from the SOURCE as it stands, DELETE it — do \
not replace it with a different inference, a softer paraphrase or a new \
attribution. A shorter statement that is entirely true beats a longer one with a \
doubtful clause. Keep the SOURCE's own hedges ("est.", "about", "unverified").

A statement with "items" keeps the SAME number of items in the SAME order, each \
with the SAME number of cells (one per column when "columns" is given); blank a \
cell ("") the SOURCE does not support. An L4 section may also return a corrected \
"heading".
Return ONLY {"statements": [{"id", "text", "items"?, "heading"?}]}, one per id."""


def _repair(topic: AuthoredTopic, failing: list[dict[str, Any]],
            checks: dict[str, StatementCheck], source: str, brief: RecipientBrief,
            *, provider: Optional[str], invoke_fn) -> tuple[AuthoredTopic, list[str]]:
    """One repair call for a topic's unsupported statements. Returns the patched
    copy and the paths whose text actually changed. Structure never changes."""
    tid = topic.topic_id
    blocks: dict[str, Any] = {}
    fixed = AuthoredTopic.from_dict(topic.to_dict())          # never mutate the input
    for lvl in SLIDE_LEVELS:
        for b in getattr(fixed.levels.get(lvl), "blocks", None) or []:
            blocks[f"{tid}/{lvl}/{_short(b.id or '', tid, lvl)}"] = b
    sections = {f"{tid}/L4/s{n}": s for n, s in enumerate(fixed.l4.sections, 1)}

    ask: list[dict[str, Any]] = []
    for row in failing:
        p = row["path"]
        entry: dict[str, Any] = {"id": p,
                                 "flagged": [{"fact": a.get("fact", ""), "why": a.get("why", "")}
                                             for a in checks[p].added]}
        if p in blocks:
            entry.update(kind="slide block", level=row["level"], text=blocks[p].text)
            if blocks[p].items_content:
                entry["items"] = blocks[p].items_content
            if getattr(blocks[p], "columns", None):
                entry["columns"] = list(blocks[p].columns)
        elif p in sections:
            entry.update(kind="L4 section", heading=sections[p].heading, text=sections[p].body)
        ask.append(entry)
    if not ask:
        return topic, []

    user = (f"READER: {llm.dumps(brief.project_for_prompt())}\n\n"
            f"SOURCE (the document's own words):\n{source}\n\n"
            f"STATEMENTS TO REPAIR ({len(ask)}):\n{llm.dumps(ask)}\n\n"
            "Return ONLY the JSON.")
    try:
        data = llm.call_json(
            system_prompt=_REPAIR_SYSTEM, user_prompt=user, schema=_REPAIR_SCHEMA,
            stage="wf.verify.repair", provider=provider, capability="standard",
            timeout=600, thinking_tokens=2000, invoke_fn=invoke_fn,
        )
    except Exception as exc:  # noqa: BLE001 — a failed repair leaves the verdicts standing
        logger.warning("verify: repair of %s failed: %s", tid, exc)
        return topic, []

    changed: list[str] = []
    for r in data.get("statements") or []:
        p = str(r.get("id") or "").strip()
        text = (r.get("text") or "").strip()
        if not text:
            continue
        if p in blocks:
            b = blocks[p]
            items = r.get("items")
            new_items = b.items_content
            if isinstance(items, list) and len(items) == len(b.items_content):
                # Each row keeps its own width — three cells for a triple, one
                # per column for a table row. Never cut to three.
                new_items = []
                for row, old in zip(items, b.items_content):
                    width = len(old) or 3
                    cells = [str(x) for x in (row if isinstance(row, list) else [])][:width]
                    new_items.append(cells + [""] * (width - len(cells)))
            if text != b.text or new_items != b.items_content:
                b.text, b.items_content = text, new_items
                changed.append(p)
        elif p in sections:
            s = sections[p]
            heading = (r.get("heading") or "").strip() or s.heading
            if text != s.body or heading != s.heading:
                s.body, s.heading = text, heading
                changed.append(p)
    if changed:
        fixed.l4.word_count = sum(len(s.body.split()) for s in fixed.l4.sections)
    return fixed, changed


# ── the gate ──────────────────────────────────────────────────────────────────


def verify_topic(
    topic: AuthoredTopic,
    source: str,
    brief: RecipientBrief,
    *,
    provider: Optional[str] = None,
    invoke_fn=None,
    batch_fn=None,
    prior: Optional[dict[str, Any]] = None,
) -> AuthoredTopic:
    """Judge every statement of one topic; up to ``REPAIR_ROUNDS`` times, repair
    the unsupported ones and re-judge what changed (and what the judge could not
    answer). Returns the topic with its verdicts in ``entailment``.

    ``prior`` is an earlier ``entailment`` record of this topic (P2.5: the topic
    was re-authored after it). A statement whose exact text (``sha``) that record
    judged keeps its verdict and is not sent to the judge again — only new text
    is judged. Re-judging verified text is not free and not neutral: the judge
    is non-deterministic and can flag more on a second read."""
    rows = statement_rows(topic)
    carried: dict[str, dict[str, Any]] = {}
    if prior and prior.get("gate") == GATE:
        by_path = {c.get("path"): c for c in prior.get("checks") or []}
        for r in rows:
            c = by_path.get(r["path"])
            if c and c.get("sha") == text_sha(r["text"]):
                carried[r["path"]] = c

    def judge(rs: list[dict[str, Any]]) -> dict[str, StatementCheck]:
        if not rs:
            return {}
        stmts = [Statement(r["path"], r["text"], source, r["cites"]) for r in rs]
        report = check_statements(stmts, provider=provider, batch_fn=batch_fn)
        return {c.path: c for c in report.checks}

    checks = {p: StatementCheck(p, passed=c.get("verdict") == "supported",
                                added=list(c.get("added") or []), note=c.get("note", ""),
                                unverified=c.get("verdict") == "unverified")
              for p, c in carried.items()}
    checks.update(judge([r for r in rows if r["path"] not in carried]))
    # the FIRST draft of each repaired path — a carried verdict keeps its history
    before: dict[str, dict[str, Any]] = {p: c["before"] for p, c in carried.items()
                                         if c.get("before")}
    rounds = 0
    while rounds < REPAIR_ROUNDS:
        failing = [r for r in rows if not checks[r["path"]].passed
                   and not checks[r["path"]].unverified]
        unverified = [r["path"] for r in rows if checks[r["path"]].unverified]
        if not failing and not unverified:
            break
        rounds += 1
        changed: list[str] = []
        if failing:
            old_text = {r["path"]: r["text"] for r in rows}
            topic, changed = _repair(topic, failing, checks, source, brief,
                                     provider=provider, invoke_fn=invoke_fn)
            for p in changed:
                before.setdefault(p, {"text": old_text[p], "added": list(checks[p].added)})
            rows = statement_rows(topic)
        again = set(changed) | set(unverified)
        if not again:
            break
        checks.update(judge([r for r in rows if r["path"] in again]))

    out = []
    for r in rows:
        c = checks[r["path"]]
        rec: dict[str, Any] = {"path": r["path"], "level": r["level"],
                               "verdict": verdict_of(c), "added": list(c.added),
                               "note": c.note, "sha": text_sha(r["text"]),
                               "repaired": r["path"] in before}
        if r["path"] in before:
            rec["before"] = before[r["path"]]
        out.append(rec)
    counts = {v: sum(1 for x in out if x["verdict"] == v)
              for v in ("supported", "unsupported", "unverified")}
    counts["statements"] = len(out)
    counts["repaired"] = len(before)
    topic.entailment = {"gate": GATE, "passed": counts["supported"] == len(out),
                        "counts": counts, "rounds": rounds, "checks": out}
    if not topic.entailment["passed"]:
        logger.warning("verify: %s — %d unsupported, %d unverified of %d statements "
                       "after repair", topic.topic_id, counts["unsupported"],
                       counts["unverified"], len(out))
    return topic


def verify_all(
    topics: list[WorkflowTopic],
    understanding: Understanding,
    authored: list[AuthoredTopic],
    brief: RecipientBrief,
    *,
    body: Optional[str] = None,
    provider: Optional[str] = None,
    invoke_fn=None,
    batch_fn=None,
) -> list[AuthoredTopic]:
    """Verify every authored topic against the source document (``judge_sources``)."""
    sources = judge_sources(topics, understanding, [a.topic_id for a in authored], body=body)
    return [verify_topic(a, sources[a.topic_id], brief, provider=provider,
                         invoke_fn=invoke_fn, batch_fn=batch_fn)
            for a in authored]


def judge_sources(topics: list[WorkflowTopic], understanding: Understanding,
                  topic_ids: list[str], *, body: Optional[str] = None) -> dict[str, str]:
    """What each topic's statements are judged against — one rule for the verify
    node and for re-verifying a re-authored topic (P2.5).

    The judge reads the WHOLE body when it fits one read (``gather._MAX_CHARS``,
    the per-call budget gather itself uses), else the sections the topic was
    gathered from. Measured on the rack-NAS deck: judged against its own two
    sections only, a topic lost true statements — "PERC/Smart Array" is in the
    document's avoid list, not in those sections, so the repair deleted it."""
    from okuro.prism.workflow import gather as _gather

    if body is None:
        # The body exactly as gather read it — same reader, so the facts and
        # the verdicts can never be drawn from two different texts.
        _, body = _gather.fetch_artifact_body(understanding.source_artifact_id)
    src = SourceText(body)
    whole = src.body.strip() if len(src.body) <= _gather._MAX_CHARS else ""
    by_id = {t.id: t for t in topics}
    return {tid: whole or (topic_source(by_id[tid], understanding, src) if tid in by_id
                           else src.body)
            for tid in topic_ids}


__all__ = ["GATE", "REPAIR_ROUNDS", "judge_sources", "statement_rows", "text_sha",
           "topic_source", "verdict_of", "verify_topic", "verify_all"]
