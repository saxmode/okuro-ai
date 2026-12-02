# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Open Textbook Library (University of Minnesota) connector — the
#   textbooks.json listing with its q= search, one call per keyword.
# index: def http_get | def search | def fetch | _to_candidate
# AGENT_HEADER_END -->
"""Open Textbook Library.

Verified live 2026-10-13:

    GET https://open.umn.edu/opentextbooks/textbooks.json?page=1
        → 200 application/json {data: [10 books], links: {total_count: 2015,
          total_pages: 202, next}}. ``term=`` / ``search=`` / ``subject=``
          are IGNORED (same 2015 results); ``q=`` filters
          (q=systems → 381, q=systems thinking → 550).
    Per book: id, title, copyright_year, isbn13, license ("Attribution",
    "Attribution-NonCommercial-ShareAlike" …), language ("eng"), description,
    contributors [{first_name, last_name}], subjects [{name}], formats
    [{type: PDF|Online|eBook|Hardcopy, url}], rating (0-5), url.

The "PDF" format URL is often the publisher's LANDING PAGE (2 of 2 checked
answered text/html), so fetch() refuses HTML instead of scraping it — the page
also links its citations' PDFs, and guessing would ingest the wrong book.
"""

from __future__ import annotations

from typing import Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, FetchError, HttpResult

NAME = "otl"
KINDS = ("textbook", "book")
ENABLED = True
NOTE = ("Open Textbook Library, q= search. Its PDF links are often landing pages; "
        "those are refused at ingest with the link to open.")
API = "https://open.umn.edu/opentextbooks/textbooks.json"
#: keywords queried per intent (one call each)
KEYWORD_CALLS = 3


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    return base.http_get(url, params, headers, **kw)


def _lang(code: Optional[str]) -> Optional[str]:
    code = (code or "").lower()
    return {"eng": "en", "spa": "es", "fre": "fr", "ger": "de", "deu": "de"}.get(code, code[:2] or None)


def _to_candidate(b: dict) -> Candidate:
    pdf = next((f.get("url") for f in b.get("formats") or [] if (f.get("type") or "").upper() == "PDF"), None)
    people = [" ".join(p for p in (c.get("first_name"), c.get("last_name")) if p)
              for c in b.get("contributors") or []]
    return Candidate(
        source=NAME, source_id=str(b.get("id")), title=b.get("title") or "",
        authors=[p for p in people if p][:8], year=b.get("copyright_year"),
        abstract=" ".join((b.get("description") or "").split()), url=b.get("url"),
        pdf_url=pdf, licence=base.normalize_licence(b.get("license")),
        isbn=b.get("isbn13") or None, kind="textbook", language=_lang(b.get("language")),
        subjects=[s.get("name", "") for s in b.get("subjects") or []],
        extra={"rating": b.get("rating"), "licence_raw": b.get("license")},
    )


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    terms = [k for k in (intent.get("keywords") or []) if k.strip()][:KEYWORD_CALLS] or [intent.get("topic", "")]
    seen: dict[str, Candidate] = {}
    errors = []
    for t in terms:
        res = http_get(API, {"q": t, "page": 1})
        if res.status != 200:
            errors.append(f"HTTP {res.status}")
            continue
        for b in res.json().get("data") or []:
            c = _to_candidate(b)
            low = f"{c.title} {c.abstract}".lower()
            if any(x.lower() in low for x in intent.get("exclude_terms") or [] if x.strip()):
                continue
            if any(x.lower() not in low for x in intent.get("must_terms") or [] if x.strip()):
                continue
            seen.setdefault(c.source_id, c)
    if errors and not seen:
        raise FetchError(f"otl search: {errors[0]}")
    return list(seen.values())[:limit]


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    url = candidate.get("pdf_url")
    if not url:
        raise base.RefusedDownload(
            f"the Open Textbook Library lists no PDF for this book — open {candidate.get('url')}",
            reason="no_file", url=candidate.get("url"))
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=300)
    base.expect_document(res, url)
    return res.body, base.pick_filename(candidate, res.content_type, res.url), \
        (res.content_type or "application/pdf").split(";")[0]
