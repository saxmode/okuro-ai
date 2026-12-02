# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: DOAB (Directory of Open Access Books) and OAPEN connector — both
#   are DSpace 6 repositories. Search through OpenSearch Atom, then one OAI-PMH
#   GetRecord per hit for licence, DOI, ISBN, language and the file link.
# index: SITES | def http_get | def search | def fetch | def _search | _parse_feed |
#        _parse_oai | _query | _resolve_bitstream
# AGENT_HEADER_END -->
"""DOAB + OAPEN.

Verified live 2026-10-13 from this host (one curl each):

    GET https://directory.doabooks.org/rest/search?query=…&expand=metadata,bitstreams
        → 403, body "You address is not allowed to access this API."
    GET https://library.oapen.org/rest/search?query=…   → 403, same body
    GET https://library.oapen.org/bitstream/<handle>/1/<file>.pdf → 403
        (the DSpace REST API and OAPEN's file downloads are IP-gated for
        this address; the brief's REST endpoints cannot be used here)

    GET https://directory.doabooks.org/open-search/discover?query=Q&format=atom&rpp=N
    GET https://library.oapen.org/open-search/discover?query=Q&format=atom&rpp=N
        → 200 application/atom+xml. Per <entry>: <title>, <link rel=alternate
          href=…/handle/20.500.12854/68958>, <author><name>, <published>,
          <summary> = "title\\nauthors; …\\nabstract". No licence, no files.

    GET https://directory.doabooks.org/oai/request?verb=GetRecord
          &metadataPrefix=oai_dc&identifier=oai:directory.doabooks.org:<handle>
    GET https://library.oapen.org/oai/request?…identifier=oai:library.oapen.org:<handle>
        → 200 text/xml. oai_dc with <dc:title>, <dc:contributor>/<dc:creator>,
          <dc:description>, <dc:date type=Issued>, <dc:language>eng,
          <dc:alternateIdentifier type=ISBN|DOI>, <oaire:licenseCondition
          uri=https://creativecommons.org/licenses/by/4.0/>, <dc:identifier>
          (DOAB: the publisher's PDF/landing URL), <oaire:resourceType>book.

    GET https://library.oapen.org/oai/request?verb=GetRecord&metadataPrefix=ore&…
        → ORE map whose rdf:about URLs name the bitstreams
          (…/bitstream/20.500.12657/109022/1/9781997468356.pdf).

So a search here costs 1 OpenSearch call + 1 OAI call per hit. Both sites
publish only peer-reviewed books (their inclusion policy), which score.py
counts as authority. Downloads from OAPEN are refused from this address
today (403); fetch() says so instead of pretending.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import Candidate, FetchError, HttpResult

log = logging.getLogger("okuro.library.discover.doab")

NAME = "doab"
KINDS = ("book",)
ENABLED = True
NOTE = ("DOAB via OpenSearch + OAI-PMH (the REST API answers 403 to this address). "
        "Files come from the publisher link in the record; an MDPI link answered a web "
        "page on 2026-10-13, so ingest may be refused with the link to open.")
#: seconds between calls to one host — DSpace asks for restraint, not a number
SPACING_S = 1.0

_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "os": "http://a9.com/-/spec/opensearch/1.1/",
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "oaire": "https://raw.githubusercontent.com/rcic/openaire4/master/schemas/4.0/oaire.xsd",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
}


@dataclass(frozen=True)
class Site:
    name: str
    base_url: str
    oai_host: str        # the identifier prefix: oai:<oai_host>:<handle>


SITES = {
    "doab": Site("doab", "https://directory.doabooks.org", "directory.doabooks.org"),
    "oapen": Site("oapen", "https://library.oapen.org", "library.oapen.org"),
}


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    """The one network call of this module — tests patch it."""
    kw.setdefault("spacing", SPACING_S)
    return base.http_get(url, params, headers, **kw)


def _query(intent: dict) -> str:
    """Solr query: keywords OR-ed as phrases, must_terms AND-ed, exclude NOT-ed."""
    kws = [k for k in (intent.get("keywords") or []) if k.strip()][:6]
    q = " OR ".join(f'"{k}"' if " " in k else k for k in kws) or intent.get("topic", "")
    if intent.get("must_terms"):
        q = f"({q})" + "".join(f' AND "{t}"' for t in intent["must_terms"] if t.strip())
    for t in intent.get("exclude_terms") or []:
        if t.strip():
            q += f' NOT "{t}"'
    return q


def _parse_feed(xml_text: str) -> list[dict]:
    """OpenSearch Atom → [{handle, title, url, authors, year, abstract}]."""
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", _NS):
        link = e.find("a:link[@rel='alternate']", _NS)
        url = link.get("href") if link is not None else (e.findtext("a:id", "", _NS))
        m = re.search(r"/handle/(\S+)$", url or "")
        if not m:
            continue
        summary = (e.findtext("a:summary", "", _NS) or "").strip()
        lines = summary.splitlines()
        authors = [n.text.strip() for n in e.findall("a:author/a:name", _NS) if n.text and n.text.strip()]
        if not authors and len(lines) > 1 and ";" in lines[1]:
            authors = [a.strip() for a in lines[1].split(";") if a.strip()]
        abstract = "\n".join(lines[2:] if len(lines) > 2 and authors else lines[1:]).strip()
        pub = e.findtext("a:published", "", _NS) or ""
        out.append({
            "handle": m.group(1), "title": (e.findtext("a:title", "", _NS) or "").strip(),
            "url": url, "authors": authors, "abstract": abstract,
            "year": int(pub[:4]) if pub[:4].isdigit() else None,
        })
    return out


def _lang(code: Optional[str]) -> Optional[str]:
    code = (code or "").strip().lower()
    return {"eng": "en", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr", "spa": "es",
            "ita": "it", "dut": "nl", "nld": "nl", "por": "pt"}.get(code, code[:2] or None)


def _parse_oai(xml_text: str) -> dict:
    """oai_dc GetRecord → licence, doi, isbn, language, year, kind, links, subjects."""
    root = ET.fromstring(xml_text)
    dc = root.find(".//{http://www.openarchives.org/OAI/2.0/oai_dc/}dc")
    if dc is None:
        return {}
    lic = dc.find("oaire:licenseCondition", _NS)
    licence_raw = (lic.get("uri") or lic.text or "") if lic is not None else ""
    if not licence_raw:
        rights = [r.get("uri", "") + " " + (r.text or "") for r in dc.findall("dc:rights", _NS)]
        licence_raw = " ".join(r for r in rights if "creativecommons" in r.lower())
    ids: dict[str, str] = {}
    for a in dc.findall("dc:alternateIdentifier", _NS):  # first of each type wins
        ids.setdefault((a.get("type") or "").upper(), (a.text or "").strip())
    links = [(i.text or "").strip() for i in dc.findall("dc:identifier", _NS)
             if (i.text or "").strip().startswith("http") and "/handle/" not in (i.text or "")]
    issued = next((d.text for d in dc.findall("dc:date", _NS) if d.get("type") == "Issued"), None)
    people = [(c.text or "").strip() for c in dc.findall("dc:creator", _NS) + dc.findall("dc:contributor", _NS)]
    return {
        "licence_raw": licence_raw.strip(),
        "doi": ids.get("DOI") or None,
        "isbn": ids.get("ISBN") or None,
        "language": _lang(dc.findtext("dc:language", None, _NS)),
        "year": int(issued[:4]) if issued and issued[:4].isdigit() else None,
        "resource_type": (dc.findtext("oaire:resourceType", "", _NS) or "").strip() or None,
        "links": links,
        "source_file": (dc.findtext("dc:source", "", _NS) or "").strip() or None,
        "authors": [p for p in people if p],
        "subjects": [(s.text or "").strip() for s in dc.findall("dc:subject", _NS) if (s.text or "").strip()][:12],
        "abstract": (dc.findtext("dc:description", "", _NS) or "").strip(),
    }


def _search(site: Site, intent: dict, limit: int) -> list[Candidate]:
    res = http_get(f"{site.base_url}/open-search/discover",
                   {"query": _query(intent), "format": "atom", "rpp": max(1, min(int(limit), 50))})
    if res.status != 200:
        raise FetchError(f"{site.name} search: HTTP {res.status}")
    out: list[Candidate] = []
    for hit in _parse_feed(res.text)[:limit]:
        meta: dict = {}
        try:
            rec = http_get(f"{site.base_url}/oai/request",
                           {"verb": "GetRecord", "metadataPrefix": "oai_dc",
                            "identifier": f"oai:{site.oai_host}:{hit['handle']}"})
            if rec.status == 200:
                meta = _parse_oai(rec.text)
        except Exception as exc:  # noqa: BLE001 — one record must not sink the search
            log.info("%s record %s unreadable: %s", site.name, hit["handle"], exc)
        pdf = next((u for u in meta.get("links", []) if "pdf" in u.lower()), None) \
            or (meta.get("links") or [None])[0]
        out.append(Candidate(
            source=site.name, source_id=hit["handle"], title=hit["title"],
            authors=meta.get("authors") or hit["authors"], year=meta.get("year") or hit["year"],
            abstract=meta.get("abstract") or hit["abstract"], url=hit["url"],
            pdf_url=pdf if site.name == "doab" else None,
            licence=base.normalize_licence(meta.get("licence_raw")) if meta else None,
            doi=meta.get("doi"), isbn=meta.get("isbn"), kind="book",
            language=meta.get("language"), subjects=meta.get("subjects", []),
            extra={"peer_reviewed": True, "licence_raw": meta.get("licence_raw"),
                   "source_file": meta.get("source_file"),
                   "resource_type": meta.get("resource_type")},
        ))
    return out


def _resolve_bitstream(site: Site, cand: dict) -> Optional[str]:
    """OAPEN keeps the PDF as a bitstream; the ORE map names it."""
    res = http_get(f"{site.base_url}/oai/request",
                   {"verb": "GetRecord", "metadataPrefix": "ore",
                    "identifier": f"oai:{site.oai_host}:{cand['source_id']}"})
    if res.status != 200:
        return None
    urls = re.findall(r'rdf:about="([^"]+/bitstream/[^"]+)"', res.text)
    return next((u for u in urls if u.lower().endswith(".pdf")), None)


def _fetch(site: Site, cand: dict) -> tuple[bytes, str, str]:
    url = cand.get("pdf_url") or (_resolve_bitstream(site, cand) if site.name == "oapen" else None)
    if not url:
        raise base.RefusedDownload(f"{site.name} lists no downloadable file for this book — open {cand.get('url')}",
                                   reason="no_file", url=cand.get("url"))
    res = http_get(url, max_bytes=base.MAX_DOWNLOAD_BYTES, timeout=300)
    base.expect_document(res, url)
    return res.body, base.pick_filename(cand, res.content_type, res.url), \
        (res.content_type or "application/pdf").split(";")[0]


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    return _search(SITES["doab"], intent, limit)


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    return _fetch(SITES["doab"], candidate)
