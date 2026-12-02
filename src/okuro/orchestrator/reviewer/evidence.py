# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The quote check, in ONE place. Does this sentence appear in a body
#   that was actually fetched and stored — for a poll run (roles) or for a
#   dispatched task (reviewer)? Plus the ```citations fence a deliverable
#   declares its sources in.
# index:
#   MIN_QUOTE_WORDS
#   def quote_matches
#   def verify_quote_for_run
#   def verify_quote_for_task
#   class Citation | def parse_citations
# AGENT_HEADER_END -->
"""One matcher, two questions, no second rulebook.

**Why this module exists.** okuro has three recorded fabrication incidents in
role-refresh, and every one passed its own acceptance criteria, because the
criteria were judged by reading the report the fabricating agent wrote. The
cure shipped for roles in migration 157: store the body, and check the quote
against the stored body rather than against the agent's word. The orchestrator
reviewer needs the identical control for a deliverable's citations, and the one
thing it must NOT get is a second implementation of "does this quote check
out" — two matchers drift, and the looser one becomes the one agents aim at.

So the comparison lives here, the reviewer calls it, and
:func:`okuro.roles.source_poll.verify_quote` is now a delegate to
:func:`verify_quote_for_run`.

**What the comparison is, and what it deliberately is not.** Whitespace is
normalised on both sides (:func:`okuro.roles.source_poll.normalise`) and
nothing else is. No case folding, no punctuation stripping, no fuzzy match: a
quote that has been reworded is not a quote, and a matcher generous enough to
accept a paraphrase is generous enough to accept an invention.

**Why prism's resolver is NOT reused here, though it is also "a literal source
slice".** ``okuro.prism.workflow.source.SourceText.quote`` answers a different
question with a deliberately wider fold — case, markdown emphasis and table
markup, typographic dashes — and, since commit 85cd1dbf8, recovers a quote that
misses by one modifier to "the longest verbatim word-run that still clears the
floor". That is right for prism: it is LOCATING a span to show, and a quote
that misses by a modifier still points at a real place. It is wrong for a
fabrication gate: the recovery pass accepts a sentence the source does not
contain, and the wider fold accepts markup-level rewrites. Merging the two
would either weaken this gate or break prism's measured 616-quote behaviour.
Two functions, two contracts, each documented — not one function with a mode
flag that the next caller picks wrong.

**The floor is load-bearing.** A substring assert with no minimum certifies
nothing: the word "tools" appears in every registered body, so a one-word quote
passes and the control becomes a rubber stamp an agent can satisfy without
reading anything. :data:`MIN_QUOTE_WORDS` is the floor, it is stated in the
researcher role's AC2, and the number lives here so both callers read the same
one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

# The whitespace fold, taken FROM the poller rather than restated. A vendor
# rewrapping its markdown at 80 columns instead of 100 changes every byte and
# none of the words. Module-level and downward (orchestrator -> roles) on
# purpose: the reverse direction is lazy, inside ``source_poll.verify_quote``,
# so the pair cannot deadlock at import.
from okuro.roles.source_poll import normalise

#: Shortest quote any caller will consider, in words after normalisation.
#: Moved here from ``source_poll`` so the reviewer and the roles gate cannot
#: hold two different floors; ``source_poll.MIN_QUOTE_WORDS`` still resolves,
#: via that module's ``__getattr__``, to this one.
MIN_QUOTE_WORDS = 6


# ── the comparison ───────────────────────────────────────────────────────


def quote_matches(quoted_sentence: str, body: str) -> bool:
    """Is ``quoted_sentence`` literally in ``body``, whitespace aside?

    Pure — no DB, no network. False for an empty quote, an empty body, and a
    quote under :data:`MIN_QUOTE_WORDS` words: the honest answer to "check this
    against nothing" is no, and so is the answer to "check this scrap".
    """
    needle = normalise(quoted_sentence)
    if len(needle.split()) < MIN_QUOTE_WORDS:
        return False
    if not body:
        return False
    return needle in normalise(body)


def quote_too_short(quoted_sentence: str) -> bool:
    """True when the quote is refused BEFORE any comparison (the floor).

    Callers that must explain a refusal need to tell "not in the body" apart
    from "never compared", and :func:`quote_matches` collapses both to False.
    """
    return len(normalise(quoted_sentence).split()) < MIN_QUOTE_WORDS


# ── the two lookups ──────────────────────────────────────────────────────


def verify_quote_for_run(db, run_id: str, source_id: str,
                         quoted_sentence: str) -> bool:
    """Does this sentence appear in the body THAT RUN fetched from THAT source?

    The roles gate. False when there is no observation for that run, when that
    observation has no body behind it (a failed fetch), when the sentence is
    empty, and when it is too short.
    """
    if quote_too_short(quoted_sentence):
        return False

    row = db.fetchone(
        "SELECT f.body AS body FROM source_fetch_runs r "
        "JOIN source_fetches f ON f.id = r.fetch_id "
        "WHERE r.run_id = ? AND r.source_id = ?",
        (run_id, source_id),
    )
    if not row or row["body"] is None:
        return False

    return quote_matches(quoted_sentence, row["body"])


#: Why a citation did not verify. Distinct reasons, because "no fetch" and
#: "wrong words" are different mistakes and the finding has to say which.
NO_FETCH = "no_fetch_for_this_task"
QUOTE_TOO_SHORT = "quote_too_short"
NOT_IN_BODY = "not_in_stored_body"
VERIFIED = "verified"


def verify_quote_for_task(
    db,
    *,
    task_id: str,
    url: str,
    quoted_sentence: str,
    subtask_id: Optional[str] = None,
) -> dict:
    """Does this sentence appear in a body THIS TASK stored for THIS url?

    The reviewer gate. ``subtask_id`` narrows the question to one agent's own
    fetches; omitted, any fetch made under ``task_id`` counts — a subtask may
    legitimately cite a page a sibling in the same task fetched, and the
    property that matters is that SOMEONE in this run opened it.

    Returns ``{"ok": bool, "reason": <one of the constants above>}`` rather
    than a bare bool: the finding has to distinguish "you cited a page this
    task never fetched" from "you fetched it and then misquoted it", because
    they are different corrections.

    A fetch stored under another task does not count, and neither does one
    stored by the weekly poller or by a roles maintenance run — those rows
    carry ``task_id IS NULL`` (migration 169) and are invisible here.
    """
    if quote_too_short(quoted_sentence):
        return {"ok": False, "reason": QUOTE_TOO_SHORT}

    task_id = (task_id or "").strip()
    url = (url or "").strip()
    if not task_id or not url:
        return {"ok": False, "reason": NO_FETCH}

    sql = (
        "SELECT f.body AS body "
        "  FROM source_fetch_runs r "
        "  JOIN role_structure_sources s ON s.id = r.source_id "
        "  JOIN source_fetches f ON f.id = r.fetch_id "
        " WHERE r.task_id = ? "
        "   AND TRIM(s.url) = ? "
        "   AND f.body IS NOT NULL "
        "   AND LENGTH(f.body) > 0 "
    )
    params: list[Any] = [task_id, url]
    if subtask_id:
        sql += "   AND r.subtask_id = ? "
        params.append(subtask_id)

    rows = db.fetchall(sql, tuple(params)) or []
    if not rows:
        return {"ok": False, "reason": NO_FETCH}

    for row in rows:
        if quote_matches(quoted_sentence, row["body"]):
            return {"ok": True, "reason": VERIFIED}
    return {"ok": False, "reason": NOT_IN_BODY}


# ── the citation fence ───────────────────────────────────────────────────
#
# THE SHAPE, AND WHY IT IS A FENCE. A deliverable had no way to declare where a
# sentence came from. `artifacts` has no metadata column to put one in
# (migration 026 + 077: id, kind, title, summary, body, body_blob, media_type,
# project, timestamps, created_by, parent_id, supersedes, memory_refs,
# confidence, audience), and adding one would put the citation somewhere the
# reviewer's own prompt never shows and no author ever proof-reads.
#
# The numbers ledger already solved this exact problem the other way round: a
# fenced ```numbers block inside the body, parsed in code, harmless when
# absent. A citation block is the same kind of object, so it gets the same
# shape — one convention for "structured claims the reviewer recomputes",
# rather than a second one nobody would remember.
#
#     ```citations
#     source: https://example.com/spec
#     quote: The sentence, copied from the page, at least six words long.
#     quote: A second sentence from the same page.
#
#     source: https://example.com/other
#     quote: One from somewhere else.
#     ```
#
# A `source:` line opens a record; every `quote:` line under it is checked
# against that source. Line-oriented rather than JSON because an author writes
# this by hand and a JSON block with an unescaped quotation mark inside a
# sentence is a parse error instead of a citation.

_CITATION_FENCE_RE = re.compile(
    r"(?:```|~~~)[ \t]*citations[ \t]*\n(.*?)(?:```|~~~)",
    re.DOTALL | re.IGNORECASE,
)
_SOURCE_LINE_RE = re.compile(r"^\s*source\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
_QUOTE_LINE_RE = re.compile(r"^\s*quote\s*:\s*(\S.*?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Citation:
    """One {source, quote} pair a deliverable declared."""

    url: str
    quote: str
    #: 1-based position in the body, so a finding can name WHICH citation.
    index: int


def parse_citations(body: str) -> list[Citation]:
    """Every ``{source, quote}`` pair in every ```citations fence of ``body``.

    No fence, or a fence with no complete pair, returns ``[]`` — which is what
    makes the check harmless on every deliverable that does not use it. A
    ``quote:`` line before any ``source:`` line is dropped rather than guessed
    at: a quote attributed to nothing is the thing this check exists to catch,
    and silently attaching it to the next source would invent the attribution.
    """
    out: list[Citation] = []
    if not body or "citations" not in body.lower():
        return out
    n = 0
    for block in _CITATION_FENCE_RE.findall(body):
        current = ""
        for line in block.splitlines():
            m = _SOURCE_LINE_RE.match(line)
            if m:
                current = m.group(1).strip()
                continue
            m = _QUOTE_LINE_RE.match(line)
            if m and current:
                n += 1
                out.append(Citation(url=current, quote=m.group(1).strip(),
                                    index=n))
    return out


__all__ = [
    "MIN_QUOTE_WORDS",
    "NOT_IN_BODY",
    "NO_FETCH",
    "QUOTE_TOO_SHORT",
    "VERIFIED",
    "Citation",
    "parse_citations",
    "quote_matches",
    "quote_too_short",
    "verify_quote_for_run",
    "verify_quote_for_task",
]
