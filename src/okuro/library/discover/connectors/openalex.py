# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: OpenAlex connector — search open-access works from reviewed venues
#   (journals, conferences, ebook platforms, book series) with an open
#   licence, as candidates that already carry their quality record.
# index: def http_get | def build_query | def search | def fetch | _to_candidate
# AGENT_HEADER_END -->
"""OpenAlex works search. Request forms and costs: okuro.library.discover.openalex.

One search per intent = 10 OpenAlex credits (the keyless budget is 1000 a
day, measured). The server-side filter keeps only open-access, non-retracted
articles / books / chapters / reviews / conference papers whose primary
venue is a journal, conference, ebook platform or book series, and whose
best OA copy carries a CC or public-domain licence — the licence gate in
run.py still checks every candidate. Each candidate carries
``extra["quality"]`` (resolved_by "openalex"), so enrichment asks nothing
more for it. A DOI another source already returned is dropped in run.py.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from okuro.library.discover import openalex as oa
from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, HttpResult, RefusedDownload, normalize_licence

NAME = "openalex"
KINDS = ("paper", "book", "textbook")
ENABLED = True
NOTE = ("OpenAlex: open-access, open-licence works from journals, conferences and book publishers, "
        "with citations and venue. 10 of the day's OpenAlex credits per topic (1000/day without a key).")
#: OpenAlex limits searches with more than 5 boolean operators to 1 req/s keyless
MAX_OPERATORS = 5


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    """Downloads only — the search goes through okuro.library.discover.openalex."""
    return base.http_get(url, params, headers, **kw)


def _phrase(t: str) -> str:
    t = re.sub(r'["()]', " ", t or "")
    t = " ".join(t.split())
    return f'"{t}"' if " " in t else t


def build_query(intent: dict) -> str:
    """("kw1" OR "kw2" …) AND "must" NOT "exclude", ≤ MAX_OPERATORS operators."""
    must = [t for t in intent.get("must_terms") or [] if t.strip()][:2]
    excl = [t for t in intent.get("exclude_terms") or [] if t.strip()][:2]
    n_kw = max(1, min(5, MAX_OPERATORS + 1 - len(must) - len(excl)))
    kws = [k for k in intent.get("keywords") or [] if k.strip()][:n_kw] or [intent.get("topic", "")]
    q = "(" + " OR ".join(_phrase(k) for k in kws) + ")" if len(kws) > 1 else _phrase(kws[0])
    for t in must:
        q += f" AND {_phrase(t)}"
    for t in excl:
        q += f" NOT {_phrase(t)}"
    return q


def _to_candidate(w: dict, *, this_year: int) -> Optional[Candidate]:
    from okuro.library.discover.quality import from_work

    oa_id = str(w.get("id") or "").rsplit("/", 1)[-1]
    title = " ".join(str(w.get("title") or "").split())
    if not oa_id or not title:
        return None
    best = w.get("best_oa_location") or {}
    q = from_work(w, resolved_by="openalex", this_year=this_year, confidence=1.0)
    # the published copy when it is open, else the best open copy
    pdf = q.get("oa_pdf_url") or best.get("pdf_url")
    lic_raw = q.get("oa_pdf_license") if q.get("oa_pdf_url") else best.get("license")
    doi = oa.norm_doi(w.get("doi"))
    wtype = w.get("type") or ""
    return Candidate(
        source=NAME, source_id=oa_id, title=title,
        authors=[(a.get("author") or {}).get("display_name") for a in (w.get("authorships") or [])
                 if (a.get("author") or {}).get("display_name")],
        year=w.get("publication_year"),
        abstract=oa.abstract_text(w.get("abstract_inverted_index")),
        url=f"https://doi.org/{doi}" if doi else (best.get("landing_page_url") or w.get("id")),
        pdf_url=pdf, licence=normalize_licence(lic_raw or best.get("license")), doi=doi,
        kind="book" if wtype in ("book", "book-chapter") else "paper",
        language=w.get("language"),
        extra={"quality": q, "openalex_type": wtype},
    )


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    this_year = datetime.now(timezone.utc).year
    rec = intent.get("recency_years")
    works = oa.search_works(build_query(intent), per_page=max(1, min(int(limit), 50)),
                            from_year=this_year - int(rec) if rec else None)
    out = [c for c in (_to_candidate(w, this_year=this_year) for w in works) if c]
    return out[:limit]


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    url = candidate.get("pdf_url")
    if not url:
        raise RefusedDownload("OpenAlex lists no open PDF for this work — open its page",
                              reason="no_file", url=candidate.get("url"))
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=300)
    base.expect_document(res, url)
    return res.body, base.pick_filename(candidate, res.content_type, res.url), "application/pdf"
