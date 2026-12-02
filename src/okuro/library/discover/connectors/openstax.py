# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: OpenStax connector — the whole book catalogue is one CMS call
#   (~130 books), cached for a day and matched locally against the intent.
# index: def http_get | def catalogue | def search | def fetch | _match | _to_candidate
# AGENT_HEADER_END -->
"""OpenStax.

Verified live 2026-10-13 (one curl):

    GET https://openstax.org/apps/cms/api/v2/pages/?type=books.Book&fields=*&limit=3
        → 200 application/json {meta: {total_count: 129}, items: [...]}.
        ``limit`` is accepted; the full catalogue (no limit) is ~100 KB per
        few items, so it is fetched once and cached (CACHE_S).
    Per item: title, book_state (live|retired|…), license_name, license_url
    (https://creativecommons.org/licenses/by-nc-sa/4.0/), high_resolution_pdf_url,
    low_resolution_pdf_url, description (HTML), publish_date, book_subjects
    [{subject_name}], book_categories [{subject_name, subject_category}],
    authors [{value: {name}}], digital_isbn_13, webview_rex_link, meta.slug.
    GET https://assets.openstax.org/…/AlgebraAndTrigonometry-….pdf
        → 200 application/pdf, 86 MB.

There is no server-side search, so matching is local: an intent matches a book
when any keyword appears in its title, description or subjects (case-folded)
and every must_term does too. OpenStax books are peer-reviewed textbooks.
"""

from __future__ import annotations

import html
import re
import time
from typing import Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, FetchError, HttpResult

NAME = "openstax"
KINDS = ("textbook", "book")
ENABLED = True
NOTE = "OpenStax CMS catalogue (one call, cached a day), matched locally."
API = "https://openstax.org/apps/cms/api/v2/pages/"
CACHE_S = 24 * 3600
#: catalogue entries asked for — above the 129 counted on 2026-10-13
CATALOGUE_LIMIT = 500

_cache: dict = {"at": 0.0, "items": None}


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    return base.http_get(url, params, headers, **kw)


def catalogue(*, refresh: bool = False) -> list[dict]:
    if not refresh and _cache["items"] is not None and time.time() - _cache["at"] < CACHE_S:
        return _cache["items"]
    res = http_get(API, {"type": "books.Book", "fields": "*", "limit": CATALOGUE_LIMIT})
    if res.status != 200:
        raise FetchError(f"openstax catalogue: HTTP {res.status}")
    items = [b for b in (res.json().get("items") or []) if b.get("book_state") in (None, "live", "new_edition_available")]
    _cache.update(at=time.time(), items=items)
    return items


def _text(b: dict) -> str:
    desc = re.sub(r"<[^>]+>", " ", html.unescape(b.get("description") or ""))
    subj = " ".join(s.get("subject_name", "") for s in b.get("book_subjects") or [])
    cats = " ".join(f"{c.get('subject_name', '')} {c.get('subject_category', '')}"
                    for c in b.get("book_categories") or [])
    return f"{b.get('title', '')} {desc} {subj} {cats}".lower()


def _match(b: dict, intent: dict) -> int:
    """Keyword hits, 0 when a must_term or the subject filter fails."""
    text = _text(b)
    if any(t.lower() not in text for t in intent.get("must_terms") or [] if t.strip()):
        return 0
    if any(t.lower() in text for t in intent.get("exclude_terms") or [] if t.strip()):
        return 0
    subjects = [s.lower() for s in ((intent.get("vocab") or {}).get("openstax_subjects") or [])]
    if subjects and not any(s in text for s in subjects):
        return 0
    return sum(1 for k in intent.get("keywords") or [] if k.strip() and k.lower() in text)


def _to_candidate(b: dict) -> Candidate:
    pub = b.get("publish_date") or ""
    return Candidate(
        source=NAME, source_id=(b.get("meta") or {}).get("slug") or str(b.get("id")),
        title=b.get("title") or "", authors=[(a.get("value") or {}).get("name", "")
                                             for a in b.get("authors") or []][:8],
        year=int(pub[:4]) if pub[:4].isdigit() else None,
        abstract=" ".join(re.sub(r"<[^>]+>", " ", html.unescape(b.get("description") or "")).split()),
        url=b.get("webview_rex_link") or f"https://openstax.org/details/books/{(b.get('meta') or {}).get('slug', '')}",
        pdf_url=b.get("high_resolution_pdf_url") or b.get("low_resolution_pdf_url"),
        licence=base.normalize_licence(b.get("license_url") or b.get("license_name")),
        isbn=b.get("digital_isbn_13") or b.get("print_isbn_13") or None,
        kind="textbook", language="en",
        subjects=[s.get("subject_name", "") for s in b.get("book_subjects") or []],
        extra={"peer_reviewed": True, "licence_raw": b.get("license_name")},
    )


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    ranked = sorted(((n, b) for b in catalogue() if (n := _match(b, intent)) > 0),
                    key=lambda nb: -nb[0])
    return [_to_candidate(b) for _, b in ranked[:limit]]


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    url = candidate.get("pdf_url")
    if not url:
        raise base.RefusedDownload(f"OpenStax has no PDF for this book — read it at {candidate.get('url')}",
                                   reason="no_file", url=candidate.get("url"))
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=600)
    base.expect_document(res, url)
    return res.body, base.pick_filename(candidate, res.content_type, res.url), "application/pdf"
