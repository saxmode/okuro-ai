# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE names and conversions of search score scales — one home, so no score is named for a scale it is not on. Import-light (no DB, no embedder).
# index:
#   constants UNIT_COSINE | RANK
#   def cosine_distance_to_unit_score
#   STOPWORDS | def query_terms | def term_coverage | DEFAULT_TERM_COVERAGE_FLOOR
# AGENT_HEADER_END -->
"""Which scale a search score is on, said once.

Plan class A13 ("score names lie about their scale"): ``(1+cos)/2`` was called
cosine, a dense list and a rank-derived list were sorted together, and a
lexical-only search returned junk scored 1.0 — so the floors filtered nothing.
Each search score now carries the NAME of its scale:

  UNIT_COSINE  (1 + cos)/2 in [0, 1]: 1.0 identical, 0.5 orthogonal. The cortex
               dense relevance and the icon vec_score. NOT a cosine: a cosine
               ``c`` is the unit score ``(1 + c)/2``.
  RANK         max-scaled reciprocal-rank fusion, ``k0/(k0 + rank)`` for one
               list: WHERE a document ranked, not how relevant it is. Two
               lists on different scales are merged by rank, never by value.

The lexical-only path has no relevance in its score, so it gets a separate,
measured signal: ``term_coverage`` — the share of the query's content words a
result contains — with a floor (DEFAULT_TERM_COVERAGE_FLOOR) set from
scripts/cortex_eval/lexical_floor_sweep.py.
"""

from __future__ import annotations

import re
from typing import Iterable

UNIT_COSINE = "unit_cosine"
RANK = "rank"


def cosine_distance_to_unit_score(distance: float) -> float:
    """Map sqlite-vec cosine *distance* (∈ [0, 2]) to the UNIT cosine score.

    ``unit = 1 - distance/2 = (1 + cos) / 2`` ∈ [0, 1]: 1.0 identical, 0.5
    orthogonal, 0.0 opposite. This is NOT cosine similarity — a cosine value
    ``c`` is the unit score ``(1 + c) / 2``, and a unit score ``s`` is the
    cosine ``2s - 1``. (Cosine distance = 1 - cos, range [0, 2]; the old
    ``1 - distance`` went negative past orthogonal.) Clamped to [0, 1]
    against tiny float overshoot.

    Every score on the UNIT_COSINE scale comes from here (the census in
    tests/cortex/test_score_scale.py refuses a hand-rolled copy), so a
    threshold copied from a true-cosine consumer (memory, thoughts, roles,
    files) is visibly on another scale and must be converted first.
    """
    sim = 1.0 - (distance / 2.0)
    if sim < 0.0:
        return 0.0
    if sim > 1.0:
        return 1.0
    return sim


# ── lexical relevance: term coverage ─────────────────────────────────────────

#: English function words. A query's coverage is counted over its CONTENT
#: words: "what is the capital of mongolia" matched a code corpus on what /
#: is / the / of — 4 of 6 words — while naming nothing in it.
STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been
before being below between both but by can could did do does doing down during
each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself just me more most my myself no nor
not now of off on once only or other our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there these
they this those through to too under until up very was we were what when where
which while who whom why will with would you your yours yourself yourselves
""".split())

# The FTS5 index tokenises with unicode61: letters and digits, everything else
# (underscore included) separates. The same rule here, so a word the BM25 arm
# matched is a word coverage finds.
_TOKEN = re.compile(r"[^\W_]+")


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1]


def query_terms(query: str) -> list[str]:
    """The distinct content words of ``query``, in order. A query of nothing
    but function words keeps them all, so it still has terms to cover."""
    seen: list[str] = []
    for t in _tokens(query):
        if t not in seen:
            seen.append(t)
    content = [t for t in seen if t not in STOPWORDS]
    return content or seen


def term_coverage(terms: list[str], texts: Iterable[str]) -> float:
    """Share of ``terms`` (query_terms) that occur in ``texts``, in [0, 1].
    No terms → 1.0: there is nothing the result could fail to cover."""
    if not terms:
        return 1.0
    have: set[str] = set()
    for text in texts:
        if text:
            have.update(_tokens(text))
    return sum(1 for t in terms if t in have) / len(terms)


# Floor on term_coverage for the LEXICAL-ONLY path (graph-depth repos, a corpus
# not yet embedded).
#
# MEASURED 2026-11-28 on the live index, not guessed —
# scripts/cortex_eval/lexical_floor_sweep.py; report "A13 A14 A19 A20 — small A
# classes". Four graph-depth repos (YAML infra, TS design system, Python tools,
# a small Python repo), 12-word round-trips from tracked files (2 seeds, 474)
# and memory_eval's 8 off-domain junk probes, n=50 rows per query:
#   main (no floor) : junk rejection 0.000 — every probe got a full list
#   junk            : best coverage of any served row 0.33 (1 of 3 terms)
#   0.34 - 0.50     : junk rejection 1.000 on all four; recall@10 and MRR
#                     unchanged on all eight round-trip sets
#   0.60            : first recall loss (0.767 -> 0.750, one set)
# Rule: the highest floor with zero recall loss (0.50), less a 0.1 margin — the
# round-trips cover every query word, so a natural-language query that names
# words a right file lacks (unmeasured: no gold set at graph depth) keeps 2 of 5.
# 0.0 disables it; OKURO_CORTEX_TERM_COVERAGE_FLOOR overrides per install.
DEFAULT_TERM_COVERAGE_FLOOR = 0.4
