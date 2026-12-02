# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The quality gate of library discover — resolve every candidate of
#   every source in OpenAlex (DOI, arXiv id, title as the last resort) into
#   a ``quality`` record, and sort it into a tier: reviewed · preprint ·
#   unknown · retracted. Conventions library.quality.min_tier and
#   library.quality.min_citations_per_year set the gate.
# index: tiers + thresholds | def min_tier | def min_citations_per_year | def max_title_lookups |
#        def tiers_at_or_above | def passes | def base_tier | def title_similarity |
#        def published_location | def from_work | def assign_tier | def enrich | def is_fresh
# AGENT_HEADER_END -->
"""Quality = what OpenAlex says about a work, and the tier that follows.

    quality = {openalex_id, type, venue, venue_type, cited_by_count,
               citations_per_year, is_retracted, published_version_doi,
               oa_pdf_url, oa_pdf_version, oa_pdf_license, year,
               resolved_by: doi|arxiv|title|None, confidence (title similarity),
               fetched_at, tier, tier_reason, reason? (unresolved), error? (lookup failed)}

Tiers, best first (TIER_RANK):

    reviewed   a journal / conference / book-series / ebook-platform venue with
               an explicit published version, OR listed by DOAB, OAPEN,
               OpenStax or the RFC Editor (their inclusion policies review)
    unknown    resolved but no reviewed venue, or not found in OpenAlex
    preprint   repository-only (arXiv, Zenodo …) with no published version
    retracted  OpenAlex is_retracted — kept on the row, never suggested

The citation floor (min_citations_per_year, default 0) applies only to works
older than RECENT_YEARS: a reviewed work under it becomes ``unknown`` with
the numbers in tier_reason.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Optional

from okuro.library.discover import openalex
from okuro.library.discover.connectors.base import FetchError
from okuro.library.discover.openalex import arxiv_doi, norm_doi

log = logging.getLogger("okuro.library.discover.quality")

TIERS = ("reviewed", "unknown", "preprint", "retracted")
TIER_RANK = {"reviewed": 3, "unknown": 2, "preprint": 1, "retracted": 0}
#: the three a run and the candidates list group by (retracted is hidden)
GROUPS = ("reviewed", "preprint", "unknown")

#: sources whose listing IS the review (inclusion policies, checked 2026-10-13)
LISTING_REVIEWED = {
    "doab": "listed by DOAB — peer-reviewed books only (inclusion policy)",
    "oapen": "listed by OAPEN — peer-reviewed books only (inclusion policy)",
    "openstax": "OpenStax — peer-reviewed textbooks",
    "rfc": "IETF RFC — consensus standard, reviewed by the IETF/IESG",
}
#: sources that hold preprints only: unresolved, they are still preprints
PREPRINT_SOURCES = {"arxiv"}
#: OpenAlex source types (measured group_by) that review what they publish
REVIEWED_VENUES = {"journal", "conference", "ebook platform", "book series"}
#: OpenAlex work types that are a work in their own right on such a venue
REVIEWED_TYPES = {"article", "book", "book-chapter", "review", "conference-paper", "report", "standard"}

#: a reviewed work this many years old or younger gets the full tier base at 0 citations,
#: and the citation floor does not apply to it
RECENT_YEARS = 2
#: a title match must be at least this similar (SequenceMatcher on normalised titles)
TITLE_MATCH_MIN = 0.90
#: below this confidence a match's citation count is not trusted for scoring
CONFIDENCE_MIN = 0.50
#: a stored quality younger than this is reused instead of asked again
QUALITY_TTL_DAYS = 7
DEFAULT_MIN_TIER = "reviewed"
DEFAULT_MAX_TITLE_LOOKUPS = 10


def _conv(key: str, default):
    try:
        from okuro.yu.conventions import get_convention

        return get_convention(key, default)
    except Exception:  # noqa: BLE001
        return default


def min_tier() -> str:
    """Convention ``library.quality.min_tier`` — reviewed (default) | unknown | preprint."""
    v = str(_conv("library.quality.min_tier", DEFAULT_MIN_TIER) or DEFAULT_MIN_TIER).strip().lower()
    return v if v in TIER_RANK and v != "retracted" else DEFAULT_MIN_TIER


def min_citations_per_year() -> float:
    """Convention ``library.quality.min_citations_per_year`` (default 0)."""
    try:
        return max(0.0, float(_conv("library.quality.min_citations_per_year", 0) or 0))
    except (TypeError, ValueError):
        return 0.0


def max_title_lookups() -> int:
    """Convention ``library.quality.max_title_lookups`` — title searches per
    enrichment (10 credits each), default 10."""
    try:
        return max(0, int(_conv("library.quality.max_title_lookups", DEFAULT_MAX_TITLE_LOOKUPS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_TITLE_LOOKUPS


def tiers_at_or_above(tier: str) -> list[str]:
    """``reviewed`` → [reviewed]; ``preprint`` → [reviewed, unknown, preprint].
    Retracted is never included unless asked for by name."""
    floor = TIER_RANK.get(tier, TIER_RANK[DEFAULT_MIN_TIER])
    return [t for t in TIERS if t != "retracted" and TIER_RANK[t] >= floor]


def parse_tiers(spec: Optional[str]) -> list[str]:
    """A ``tier=`` query value → tiers. None/"" → the min_tier gate; "all" →
    every tier but retracted; a comma list → exactly those."""
    s = (spec or "").strip().lower()
    if not s:
        return tiers_at_or_above(min_tier())
    if s == "all":
        return [t for t in TIERS if t != "retracted"]
    out = [t.strip() for t in s.split(",") if t.strip()]
    bad = [t for t in out if t not in TIER_RANK]
    if bad:
        raise ValueError(f"unknown tier(s): {', '.join(bad)} — one of {', '.join(TIERS)}, all")
    return out


def base_tier(source: Optional[str]) -> tuple[str, str]:
    """The tier a candidate has before (or without) an OpenAlex lookup."""
    if source in LISTING_REVIEWED:
        return "reviewed", LISTING_REVIEWED[source]
    if source in PREPRINT_SOURCES:
        return "preprint", f"{source} holds preprints; no published version found"
    return "unknown", "not enriched yet"


def tier_of(c: dict) -> str:
    q = c.get("quality") or {}
    return q.get("tier") or base_tier(c.get("source"))[0]


def passes(c: dict, tiers: Optional[list[str]] = None) -> bool:
    return tier_of(c) in (tiers if tiers is not None else tiers_at_or_above(min_tier()))


# --- matching ------------------------------------------------------------------------

def _norm_title(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))


#: one title holding the other whole (an edition or subtitle added) counts as this similar
CONTAINED_SIMILARITY = 0.92


def title_similarity(a: str, b: str) -> float:
    """SequenceMatcher ratio of the normalised titles; when the shorter one
    (≥ 2 words) sits whole inside the longer — "Pro Git" vs "Pro Git (Second
    Edition)", measured live — at least CONTAINED_SIMILARITY."""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    short, long_ = sorted((na, nb), key=len)
    if len(short.split()) >= 2 and f" {short} " in f" {long_} ":
        ratio = max(ratio, CONTAINED_SIMILARITY)
    return round(ratio, 3)


def published_location(work: dict) -> Optional[dict]:
    """The first location (primary first) on a reviewed venue that SAYS it is
    the published version. A location with is_published = null does not
    count: mis-merged records carry unrelated journal DOIs that way (BERT,
    measured 2026-10-13)."""
    locs = [work.get("primary_location") or {}] + list(work.get("locations") or [])
    for loc in locs:
        src = (loc or {}).get("source") or {}
        if src.get("type") in REVIEWED_VENUES and (
                loc.get("is_published") is True or loc.get("version") == "publishedVersion"):
            return loc
    return None


def _short_id(oa_id: Optional[str]) -> Optional[str]:
    return str(oa_id).rsplit("/", 1)[-1] if oa_id else None


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def from_work(work: dict, *, resolved_by: str, cand_title: str = "",
              this_year: Optional[int] = None, confidence: Optional[float] = None) -> dict:
    """An OpenAlex work → the quality record (no tier yet)."""
    this_year = this_year or datetime.now(timezone.utc).year
    pl = work.get("primary_location") or {}
    pub = published_location(work)
    venue_loc = pub or pl
    src = (venue_loc or {}).get("source") or {}
    year = work.get("publication_year")
    cited = int(work.get("cited_by_count") or 0)
    age = max(1, this_year - int(year)) if isinstance(year, int) else None
    pub_doi = None
    if pub is not None:
        pub_doi = norm_doi(pub.get("doi")) or (norm_doi(work.get("doi")) if pub is pl or
                                               pub.get("id") == pl.get("id") else None)
    if pub_doi and pub_doi.startswith("10.48550/"):
        pub_doi = None
    if pub is not None and pub.get("is_oa") and pub.get("pdf_url"):
        oa_loc = pub
    else:
        oa_loc = work.get("best_oa_location") or {}
    if confidence is None:
        confidence = title_similarity(cand_title, work.get("title") or "") if cand_title else 1.0
    return {
        "openalex_id": _short_id(work.get("id")),
        "type": work.get("type"),
        "venue": src.get("display_name"),
        "venue_type": src.get("type"),
        "cited_by_count": cited,
        "citations_per_year": round(cited / age, 2) if age else None,
        "is_retracted": bool(work.get("is_retracted")),
        "published_version_doi": pub_doi,
        "oa_pdf_url": oa_loc.get("pdf_url"),
        "oa_pdf_version": oa_loc.get("version"),
        "oa_pdf_license": oa_loc.get("license"),
        "year": year,
        "resolved_by": resolved_by,
        "confidence": round(float(confidence), 3),
        "fetched_at": now_iso(),
    }


def assign_tier(source: Optional[str], q: dict, *, min_cpy: Optional[float] = None,
                this_year: Optional[int] = None) -> dict:
    """Set ``tier`` + ``tier_reason`` on ``q`` (and return it)."""
    min_cpy = min_citations_per_year() if min_cpy is None else min_cpy
    this_year = this_year or datetime.now(timezone.utc).year
    if q.get("is_retracted"):
        tier, why = "retracted", "OpenAlex marks this work retracted"
    elif source in LISTING_REVIEWED:
        tier, why = "reviewed", LISTING_REVIEWED[source]
    elif not q.get("resolved_by"):
        tier, why = base_tier(source)
        if source not in PREPRINT_SOURCES:
            why = q.get("reason") or "not found in OpenAlex"
    else:
        wtype, vtype = q.get("type"), q.get("venue_type")
        if q.get("published_version_doi") and vtype in REVIEWED_VENUES:
            tier, why = "reviewed", f"published version in {q.get('venue') or vtype} ({vtype})"
        elif vtype in REVIEWED_VENUES and wtype in REVIEWED_TYPES:
            tier, why = "reviewed", f"{wtype} in {q.get('venue') or vtype} ({vtype})"
        elif wtype == "preprint" or vtype == "repository" or source in PREPRINT_SOURCES:
            tier, why = "preprint", f"repository only ({q.get('venue') or 'no venue'}); no published version"
        else:
            tier, why = "unknown", f"no reviewed venue in OpenAlex (type {wtype}, venue {vtype or 'none'})"
    year, cpy = q.get("year"), q.get("citations_per_year")
    if (tier == "reviewed" and min_cpy > 0 and isinstance(year, int) and cpy is not None
            and this_year - year > RECENT_YEARS and cpy < min_cpy):
        tier, why = "unknown", (f"reviewed venue, but {cpy} citations/year < floor {min_cpy:g} "
                                f"(library.quality.min_citations_per_year)")
    q["tier"], q["tier_reason"] = tier, why
    return q


def is_fresh(q: Optional[dict], *, ttl_days: int = QUALITY_TTL_DAYS) -> bool:
    if not q or q.get("error") or not q.get("fetched_at"):
        return False
    try:
        at = datetime.strptime(q["fetched_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return datetime.now(timezone.utc) - at < timedelta(days=ttl_days)


def _key(c: dict) -> str:
    return f"{c.get('source')}:{c.get('source_id')}"


def _cand_dois(c: dict) -> tuple[Optional[str], Optional[str]]:
    """(the candidate's own DOI, its arXiv DOI) — for an arXiv entry the own
    DOI is the journal version the authors recorded (arxiv:doi)."""
    own = norm_doi(c.get("doi"))
    ax = arxiv_doi(c.get("source_id")) if c.get("source") == "arxiv" else None
    if own and own.startswith("10.48550/"):
        ax, own = ax or own, None
    return own, ax


def enrich(cands: list[dict], *, cached: Optional[dict[str, dict]] = None, force: bool = False,
           title_cap: Optional[int] = None, this_year: Optional[int] = None) -> dict:
    """Give every candidate dict a ``quality`` (with tier), in place.

    Order: a quality the connector already carries (openalex) → a fresh
    stored one (``cached`` by ``source:source_id``, unless ``force``) → one
    batched DOI lookup for the rest (own DOI + arXiv DOI) → a title search
    for what is still unresolved, only where the tier depends on it (not a
    listing source) and at most ``title_cap`` (convention) times.
    Never raises for OpenAlex trouble: the error is in the stats and on each
    affected quality (``error``), which is then not reused next time.
    Returns stats {candidates, seeded, cached, looked_up, resolved, by,
    unresolved, title_lookups, tiers, http_calls, credits, budget_remaining,
    budget_limit, errors}.
    """
    this_year = this_year or datetime.now(timezone.utc).year
    cap = max_title_lookups() if title_cap is None else title_cap
    min_cpy = min_citations_per_year()
    usage = openalex.Usage()
    stats = {"candidates": len(cands), "seeded": 0, "cached": 0, "looked_up": 0,
             "by": {"doi": 0, "arxiv": 0, "title": 0}, "title_lookups": 0}
    need: list[dict] = []
    for c in cands:
        seed = (c.get("extra") or {}).pop("quality", None)
        if isinstance(seed, dict) and seed.get("resolved_by"):
            c["quality"] = seed
            stats["seeded"] += 1
            continue
        old = (cached or {}).get(_key(c))
        if not force and is_fresh(old):
            c["quality"] = dict(old)
            stats["cached"] += 1
            continue
        need.append(c)
    stats["looked_up"] = len(need)

    failure: Optional[str] = None
    works: dict[str, dict] = {}
    dois = [d for c in need for d in _cand_dois(c) if d]
    if dois:
        try:
            works = openalex.lookup_dois(dois, usage=usage)
        except FetchError as exc:
            failure = str(exc)[:300]
            usage.errors.append(failure)
            log.info("discover quality: doi lookup failed: %s", exc)

    unresolved: list[dict] = []
    for c in need:
        own, ax = _cand_dois(c)
        own_w, ax_w = works.get(own) if own else None, works.get(ax) if ax else None
        q = None
        if own_w is not None and (ax_w is None or published_location(own_w) is not None
                                  or (own_w.get("type") in REVIEWED_TYPES)):
            q = from_work(own_w, resolved_by="doi", cand_title=c.get("title") or "", this_year=this_year)
            if ax_w is not None:
                q["preprint_openalex_id"] = _short_id(ax_w.get("id"))
                if q.get("venue_type") in REVIEWED_VENUES and not q.get("published_version_doi"):
                    q["published_version_doi"] = own
            stats["by"]["doi"] += 1
        elif ax_w is not None:
            q = from_work(ax_w, resolved_by="arxiv", cand_title=c.get("title") or "", this_year=this_year)
            stats["by"]["arxiv"] += 1
        if q is None:
            unresolved.append(c)
        else:
            c["quality"] = q

    for c in unresolved:
        reason = None
        if failure:
            reason = f"openalex unavailable: {failure}"
        elif c.get("source") in LISTING_REVIEWED:
            reason = "no DOI match; listing source — no title search spent"
        elif c.get("source") in PREPRINT_SOURCES:
            reason = "arXiv id not found in OpenAlex"
        elif not c.get("title"):
            reason = "no DOI and no title"
        elif stats["title_lookups"] >= cap:
            reason = f"title search budget for this run used ({cap}, library.quality.max_title_lookups)"
        if reason is None:
            stats["title_lookups"] += 1
            try:
                hits = openalex.search_title(c["title"], usage=usage)
            except FetchError as exc:
                failure = str(exc)[:300]
                usage.errors.append(failure)
                hits = []
                reason = f"openalex unavailable: {failure}"
            best, sim = None, 0.0
            for w in hits:
                s = title_similarity(c["title"], w.get("title") or "")
                y, wy = c.get("year"), w.get("publication_year")
                if isinstance(y, int) and isinstance(wy, int) and abs(y - wy) > 1:
                    continue
                if s > sim:
                    best, sim = w, s
            if best is not None and sim >= TITLE_MATCH_MIN:
                c["quality"] = from_work(best, resolved_by="title", this_year=this_year, confidence=sim)
                stats["by"]["title"] += 1
                continue
            reason = reason or (f"no OpenAlex title match ≥ {TITLE_MATCH_MIN}"
                                + (f" (best {sim:.2f})" if best is not None else ""))
        q = {"resolved_by": None, "reason": reason, "fetched_at": now_iso()}
        if failure and reason.startswith("openalex unavailable"):
            q["error"] = failure
        c["quality"] = q

    tiers = dict.fromkeys(TIERS, 0)
    for c in cands:
        assign_tier(c.get("source"), c["quality"], min_cpy=min_cpy, this_year=this_year)
        tiers[c["quality"]["tier"]] += 1
    resolved = sum(1 for c in cands if (c.get("quality") or {}).get("resolved_by"))
    stats.update(resolved=resolved, unresolved=len(cands) - resolved, tiers=tiers, **usage.as_dict())
    return stats


__all__ = ["TIERS", "TIER_RANK", "GROUPS", "LISTING_REVIEWED", "enrich", "assign_tier", "from_work",
           "published_location", "title_similarity", "tiers_at_or_above", "parse_tiers", "base_tier",
           "tier_of", "passes", "min_tier", "min_citations_per_year", "max_title_lookups", "is_fresh"]
