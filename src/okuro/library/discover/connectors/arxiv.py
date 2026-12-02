# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: arXiv connector — the export API (Atom). Keywords become an
#   all:"…" OR-query, the intent's arxiv categories an AND cat:… filter.
# index: def http_get | def build_query | def search | def fetch | _parse
# AGENT_HEADER_END -->
"""arXiv.

Verified live 2026-10-13 (one curl):

    GET http://export.arxiv.org/api/query?search_query=all:"retrieval augmented"
        +AND+cat:cs.CL&max_results=2
        → 301 to https://export.arxiv.org/api/query?… → 200 application/atom+xml
    Per <entry>: <id>http://arxiv.org/abs/2507.23334v2</id>, <title>, <summary>,
    <published>, <author><name>, <category term=cs.CL>, <arxiv:primary_category>,
    <link title="pdf" href="https://arxiv.org/pdf/2507.23334v2">, optional
    <arxiv:doi>.
    GET https://arxiv.org/pdf/2507.23334v2 → 200 application/pdf

arXiv asks API clients to wait 3 seconds between calls (arxiv.org/help/api/
tou), hence SPACING_S. The Atom feed carries no licence; every arXiv paper is
at least under arXiv's non-exclusive distribution licence, which the brief
counts as open — the per-paper licence is on the abs page.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, FetchError, HttpResult

NAME = "arxiv"
KINDS = ("paper",)
ENABLED = True
NOTE = "arXiv export API (Atom). Licence: arXiv distribution licence; per-paper licence on the abs page."
API = "https://export.arxiv.org/api/query"
SPACING_S = 3.0

_NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_CAT = re.compile(r"^[a-z\-]+(\.[A-Za-z\-]+)?$")


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    kw.setdefault("spacing", SPACING_S)
    return base.http_get(url, params, headers, **kw)


def _phrase(t: str) -> str:
    t = t.replace('"', "").strip()
    return f'all:"{t}"' if " " in t else f"all:{t}"


def build_query(intent: dict) -> str:
    kws = [k for k in (intent.get("keywords") or []) if k.strip()][:6] or [intent.get("topic", "")]
    q = "(" + " OR ".join(_phrase(k) for k in kws) + ")"
    for t in intent.get("must_terms") or []:
        if t.strip():
            q += f" AND {_phrase(t)}"
    cats = [c for c in ((intent.get("vocab") or {}).get("arxiv") or []) if _CAT.match(c)]
    if cats:
        q += " AND (" + " OR ".join(f"cat:{c}" for c in cats[:6]) + ")"
    for t in intent.get("exclude_terms") or []:
        if t.strip():
            q += f" ANDNOT {_phrase(t)}"
    return q


def _parse(xml_text: str) -> list[Candidate]:
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", _NS):
        abs_url = (e.findtext("a:id", "", _NS) or "").strip()
        m = re.search(r"arxiv\.org/abs/(.+)$", abs_url)
        if not m:
            continue
        pdf = next((ln.get("href") for ln in e.findall("a:link", _NS) if ln.get("title") == "pdf"), None)
        pub = e.findtext("a:published", "", _NS) or ""
        out.append(Candidate(
            source=NAME, source_id=m.group(1),
            title=" ".join((e.findtext("a:title", "", _NS) or "").split()),
            authors=[(n.text or "").strip() for n in e.findall("a:author/a:name", _NS)],
            year=int(pub[:4]) if pub[:4].isdigit() else None,
            abstract=" ".join((e.findtext("a:summary", "", _NS) or "").split()),
            url=abs_url.replace("http://", "https://"), pdf_url=pdf,
            licence="arXiv", doi=(e.findtext("arxiv:doi", None, _NS) or None),
            kind="paper", language="en",
            subjects=[c.get("term") for c in e.findall("a:category", _NS) if c.get("term")],
        ))
    return out


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    res = http_get(API, {"search_query": build_query(intent), "start": 0,
                         "max_results": max(1, min(int(limit), 50)), "sortBy": "relevance"})
    if res.status != 200:
        raise FetchError(f"arxiv search: HTTP {res.status}")
    return _parse(res.text)[:limit]


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    url = candidate.get("pdf_url") or f"https://arxiv.org/pdf/{candidate['source_id']}"
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=300)
    base.expect_document(res, url)
    return res.body, base.pick_filename(candidate, res.content_type, res.url), "application/pdf"
