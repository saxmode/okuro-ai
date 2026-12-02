# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Rank library-discover candidates for one intent — relevance
#   (embedding cosine, keyword overlap when the embedder is down), novelty
#   (not already in the library: exact identifiers, then near-duplicate text)
#   and authority (quality tier + citations per year + recency) — into one
#   score with a "why" that carries the quality fields.
# index: weights | TIER_BASE + citation scale | def score | def relevance | def novelty |
#        def authority | def why_quality | _cos | _keyword_overlap
# AGENT_HEADER_END -->
"""Scoring.

    final = W_RELEVANCE · relevance + W_NOVELTY · novelty + W_AUTHORITY · authority

Relevance dominates because a perfectly authoritative book on the wrong topic
is worth nothing; novelty is next because re-finding what the library holds
wastes the owner's attention; authority only breaks near-ties.

Every Scored row carries ``why``: the intent (topic + origin needs), the three
component scores, how relevance was measured (``embed`` | ``keyword``), and
``covered_by`` when the library already holds something very close.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("okuro.library.discover.score")

# --- weights (sum to 1.0) ------------------------------------------------------
W_RELEVANCE = 0.60
W_NOVELTY = 0.25
W_AUTHORITY = 0.15

#: a library file whose best unit is at least this similar to the candidate
#: "already covers" it (the brief's 0.92)
NEAR_DUPLICATE_SIMILARITY = 0.92
#: below this best-unit similarity the library has nothing like it (novelty 1.0);
#: between this and NEAR_DUPLICATE_SIMILARITY novelty falls linearly to 0.5
NOVELTY_FLOOR_SIMILARITY = 0.60
#: novelty of a near duplicate — low, not zero: a newer edition may still matter
NEAR_DUPLICATE_NOVELTY = 0.10

#: authority base per quality tier (okuro.library.discover.quality): a
#: reviewed venue or a reviewing listing (DOAB/OAPEN/OpenStax/RFC) first,
#: unresolved next, repository-only preprints below, retracted at zero.
TIER_BASE = {"reviewed": 0.90, "unknown": 0.50, "preprint": 0.40, "retracted": 0.0}
#: citations per year blend in on a log scale: log1p(cpy) / log1p(CPY_FULL),
#: capped at 1; the blend is (1 − CITATION_WEIGHT)·base + CITATION_WEIGHT·signal.
#: No citation data (unresolved, or a match below quality.CONFIDENCE_MIN) →
#: the neutral signal, so a lookup that fails neither helps nor hurts.
CPY_FULL = 50.0
CITATION_WEIGHT = 0.30
NEUTRAL_CITATION_SIGNAL = 0.5
#: inside the intent's recency window → +RECENCY_BONUS; older than it → −RECENCY_PENALTY
RECENCY_BONUS = 0.10
RECENCY_PENALTY = 0.20
#: OTL average review rating (0-5) at or above this → +OTL_RATING_BONUS
OTL_RATING_MIN, OTL_RATING_BONUS = 4.0, 0.10

_QUERY_INSTRUCTION = ("Given a reading need, retrieve the book, paper or standard "
                      "whose title and abstract answer it.")


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (s or "").lower())}


def _keyword_overlap(intent: dict, text: str) -> float:
    """Share of the intent's keywords found in ``text`` (phrase or all words)."""
    kws = [k for k in intent.get("keywords") or [] if k.strip()] or [intent.get("topic", "")]
    low, words = text.lower(), _words(text)
    hits = sum(1 for k in kws if k.lower() in low or (_words(k) and _words(k) <= words))
    return round(hits / max(1, len(kws)), 4)


def _intent_text(intent: dict) -> str:
    return f"{intent.get('topic', '')} — {intent.get('rationale', '')} ({', '.join(intent.get('keywords') or [])})"


def _cand_text(c: dict) -> str:
    return f"{c.get('title', '')}\n{(c.get('abstract') or '')[:1500]}"


def relevance(intent: dict, cands: list[dict]) -> tuple[list[float], str]:
    """Cosine of intent ↔ title+abstract via okuro.embed.client, or keyword
    overlap when the embedder is unavailable. Returns (scores, method)."""
    try:
        from okuro.embed.client import embed, embed_query

        q = embed_query(_intent_text(intent), instruction=_QUERY_INSTRUCTION)
        vecs = embed([_cand_text(c) for c in cands])
        return [round(max(0.0, _cos(q, v)), 4) for v in vecs], "embed"
    except Exception as exc:  # noqa: BLE001 — degrade, and say so in every why
        log.info("discover scoring falls back to keyword overlap: %s", exc)
        return [_keyword_overlap(intent, _cand_text(c)) for c in cands], "keyword"


def novelty(c: dict, known: dict[str, dict]) -> tuple[float, Optional[dict], bool]:
    """``(novelty, covered_by, exact)``. Exact = an identifier (DOI, ISBN, URL,
    source ref) of a file already in the library. Near = the library's best
    unit for title+abstract is ≥ NEAR_DUPLICATE_SIMILARITY similar."""
    from okuro.library.discover.store import identifier_keys

    for k in identifier_keys(c):
        if k in known:
            return 0.0, {**known[k], "match": k.split(":", 1)[0]}, True
    try:
        from okuro.files import search_files

        hits = search_files(_cand_text(c), project=None, limit=1)
    except Exception as exc:  # noqa: BLE001
        log.debug("near-duplicate check unavailable: %s", exc)
        hits = []
    sim = hits[0].get("similarity") if hits else None
    if sim is None:
        return 1.0, None, False
    if sim >= NEAR_DUPLICATE_SIMILARITY:
        return NEAR_DUPLICATE_NOVELTY, {"title": hits[0].get("title"), "file_id": hits[0].get("file_id"),
                                        "match": "near", "similarity": sim}, False
    span = NEAR_DUPLICATE_SIMILARITY - NOVELTY_FLOOR_SIMILARITY
    drop = max(0.0, sim - NOVELTY_FLOOR_SIMILARITY) / span * 0.5
    return round(1.0 - drop, 4), None, False


def citation_signal(c: dict) -> Optional[float]:
    """0..1 from citations per year (log scale), None without trusted data."""
    from okuro.library.discover.quality import CONFIDENCE_MIN

    q = c.get("quality") or {}
    cpy = q.get("citations_per_year")
    if cpy is None or not q.get("resolved_by") or float(q.get("confidence") or 0) < CONFIDENCE_MIN:
        return None
    return round(min(1.0, math.log1p(max(0.0, float(cpy))) / math.log1p(CPY_FULL)), 4)


def authority(intent: dict, c: dict, *, this_year: Optional[int] = None) -> float:
    """Tier base blended with citations per year; a reviewed work from the
    last quality.RECENT_YEARS years keeps its full base at 0 citations; the
    intent's recency window adds or takes; retracted is 0 whatever else."""
    from okuro.library.discover.quality import RECENT_YEARS, tier_of

    this_year = this_year or datetime.now(timezone.utc).year
    tier = tier_of(c)
    if tier == "retracted":
        return 0.0
    base = TIER_BASE.get(tier, TIER_BASE["unknown"])
    sig = citation_signal(c)
    a = (1 - CITATION_WEIGHT) * base + CITATION_WEIGHT * (NEUTRAL_CITATION_SIGNAL if sig is None else sig)
    year = c.get("year") or (c.get("quality") or {}).get("year")
    if tier == "reviewed" and year and this_year - int(year) <= RECENT_YEARS:
        a = max(a, base)
    if c.get("source") == "otl" and (c.get("extra") or {}).get("rating") is not None:
        try:
            if float(c["extra"]["rating"]) >= OTL_RATING_MIN:
                a += OTL_RATING_BONUS
        except (TypeError, ValueError):
            pass
    window = intent.get("recency_years")
    if window and year:
        a += RECENCY_BONUS if this_year - int(year) <= int(window) else -RECENCY_PENALTY
    return round(min(1.0, max(0.0, a)), 4)


#: quality fields copied into every why
WHY_QUALITY = ("tier", "tier_reason", "venue", "venue_type", "type", "cited_by_count",
               "citations_per_year", "published_version_doi", "resolved_by", "confidence", "openalex_id")


def why_quality(c: dict) -> dict:
    from okuro.library.discover.quality import tier_of

    q = c.get("quality") or {}
    out = {k: q.get(k) for k in WHY_QUALITY if q.get(k) is not None}
    out["tier"] = tier_of(c)
    return out


def score(intent: dict, candidates: list[dict], project: Optional[str] = None, *,
          known: Optional[dict[str, dict]] = None) -> list[dict]:
    """Score candidate dicts for one intent, best first.

    Each Scored = the candidate + ``score``, ``scores`` {relevance, novelty,
    authority}, ``duplicate`` (exact match in the library) and ``why``.
    ``known`` defaults to store.known_identifiers(project).
    """
    if not candidates:
        return []
    if known is None:
        from okuro.library.discover.store import known_identifiers
        known = known_identifiers(project or "")
    rel, method = relevance(intent, candidates)
    out = []
    for c, r in zip(candidates, rel):
        nov, covered, exact = novelty(c, known)
        auth = authority(intent, c)
        final = round(W_RELEVANCE * r + W_NOVELTY * nov + W_AUTHORITY * auth, 4)
        why = {"intent_id": intent.get("id"), "intent": intent.get("topic"),
               "origin": intent.get("origin") or [], "relevance_method": method,
               "relevance": r, "novelty": nov, "authority": auth,
               "weights": {"relevance": W_RELEVANCE, "novelty": W_NOVELTY, "authority": W_AUTHORITY},
               "quality": why_quality(c)}
        if covered:
            why["covered_by"] = covered
        out.append({**c, "intent_id": intent.get("id"), "score": final, "duplicate": exact,
                    "scores": {"relevance": r, "novelty": nov, "authority": auth}, "why": why})
    out.sort(key=lambda s: s["score"], reverse=True)
    return out


__all__ = ["score", "relevance", "novelty", "authority", "citation_signal", "why_quality",
           "W_RELEVANCE", "W_NOVELTY", "W_AUTHORITY", "TIER_BASE", "NEAR_DUPLICATE_SIMILARITY"]
