# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: IETF RFC connector — search the IETF datatracker API by title,
#   fetch the plain-text RFC from the RFC Editor.
# index: def http_get | def search | def fetch
# AGENT_HEADER_END -->
"""RFCs.

Verified live 2026-10-13:

    GET https://www.rfc-editor.org/rfc-index.xml → 200, 13.7 MB (too large to
        read per search — not used).
    GET https://datatracker.ietf.org/api/v1/doc/document/?type=rfc
          &title__icontains=oauth&format=json&limit=2
        → 200 application/json {meta: {total_count: 33, next}, objects: [{name:
          "rfc5849", title, abstract, rfc_number, pages, time (record update,
          NOT the publication date), std_level: "/api/v1/name/stdlevelname/inf/"}]}
    GET https://www.rfc-editor.org/rfc/rfc6749.json → 200 {title, authors,
        pub_date "October 2012", doi "10.17487/RFC6749", abstract, keywords}
    GET https://www.rfc-editor.org/rfc/rfc6749.txt → 200 text/plain
    GET https://www.rfc-editor.org/rfc/rfc6749.pdf → 404 (no PDF for most RFCs)

One datatracker call per keyword (KEYWORD_CALLS). Licence: RFCs are published
under the IETF Trust Legal Provisions (BCP 78), which the brief counts as open.
"""

from __future__ import annotations

import re
from typing import Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, FetchError, HttpResult

NAME = "rfc"
KINDS = ("standard",)
ENABLED = True
NOTE = "IETF datatracker title search; plain-text RFC from rfc-editor.org."
API = "https://datatracker.ietf.org/api/v1/doc/document/"
KEYWORD_CALLS = 3


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    return base.http_get(url, params, headers, **kw)


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    terms = [k for k in (intent.get("keywords") or []) if k.strip()][:KEYWORD_CALLS] or [intent.get("topic", "")]
    seen: dict[str, Candidate] = {}
    for t in terms:
        res = http_get(API, {"type": "rfc", "title__icontains": t, "format": "json",
                             "limit": max(1, min(int(limit), 50))})
        if res.status != 200:
            raise FetchError(f"rfc search: HTTP {res.status}")
        for o in res.json().get("objects") or []:
            num = o.get("rfc_number") or (re.sub(r"\D", "", o.get("name") or "") or None)
            if not num:
                continue
            text = f"{o.get('title', '')} {o.get('abstract', '')}".lower()
            if any(x.lower() in text for x in intent.get("exclude_terms") or [] if x.strip()):
                continue
            level = (o.get("std_level") or "").rstrip("/").rsplit("/", 1)[-1] or None
            seen.setdefault(str(num), Candidate(
                source=NAME, source_id=str(num), title=f"RFC {num}: {o.get('title', '').strip()}",
                abstract=" ".join((o.get("abstract") or "").split()),
                url=f"https://www.rfc-editor.org/rfc/rfc{num}",
                pdf_url=f"https://www.rfc-editor.org/rfc/rfc{num}.txt",
                licence="IETF-Trust", doi=f"10.17487/RFC{int(num):04d}", kind="standard",
                language="en", extra={"std_level": level, "pages": o.get("pages")},
            ))
    return list(seen.values())[:limit]


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    url = candidate.get("pdf_url") or f"https://www.rfc-editor.org/rfc/rfc{candidate['source_id']}.txt"
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=120)
    base.expect_document(res, url)
    return res.body, f"rfc{candidate['source_id']}.txt", "text/plain"
