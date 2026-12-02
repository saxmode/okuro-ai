# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: What every library-discover connector shares — the Candidate
#   record, the polite HTTP GET (User-Agent, per-host spacing, size cap) and
#   the licence gate that lets only open-licence works through.
# index: USER_AGENT | class HttpResult | class FetchError | class RefusedDownload | def http_get |
#        class Candidate | def normalize_licence | def is_open | def pick_filename |
#        def expect_document
# AGENT_HEADER_END -->
"""Shared connector plumbing.

Every connector module defines its OWN module-level ``http_get`` that calls
:func:`http_get` here — tests monkeypatch the connector's name, never the
network. Nothing in this package executes downloaded bytes: they go to
okuro.files extractors only.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from okuro import __version__
from okuro.resolve import coerce

USER_AGENT = f"okuro-library/{__version__} (+local)"
#: seconds between two requests to the same host unless a connector asks for more
DEFAULT_SPACING_S = 1.0
#: largest download fetch_and_ingest accepts
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
#: largest API answer (JSON / XML) a search reads
MAX_API_BYTES = 8 * 1024 * 1024

_last_call: dict[str, float] = {}
_lock = threading.Lock()


class FetchError(RuntimeError):
    """A download or API call that did not give us what we asked for."""


#: why a source would not hand the file to this host (RefusedDownload.reason)
REFUSAL_REASONS = ("http_403", "web_page", "no_file")


class RefusedDownload(FetchError):
    """The source will not give the file to this host, but a person can get it
    in a browser: HTTP 403, a web page where a document was expected, or no
    file listed at all. ``reason`` is one of :data:`REFUSAL_REASONS`; ``url``
    is the address that was refused (or the landing page for ``no_file``).
    The attach route (run.ingest_candidate_bytes, how="attach") takes the
    file the owner downloaded instead."""

    def __init__(self, message: str, *, reason: str, url: Optional[str] = None):
        super().__init__(message)
        self.reason = coerce(reason, REFUSAL_REASONS, "web_page",
                             what="library.discover.refusal_reason")
        self.url = url


@dataclass
class HttpResult:
    status: int
    content_type: str
    body: bytes
    url: str
    #: response headers, lower-cased names (rate-limit budgets, Retry-After)
    headers: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        import json

        return json.loads(self.body)


def _space(host: str, spacing: float) -> None:
    """Sleep so two calls to one host are at least ``spacing`` seconds apart."""
    with _lock:
        last = _last_call.get(host, 0.0)
        wait = last + spacing - time.monotonic()
        _last_call[host] = max(time.monotonic(), last + spacing)
    if wait > 0:
        time.sleep(wait)


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None, *,
             max_bytes: int = MAX_API_BYTES, spacing: float = DEFAULT_SPACING_S,
             timeout: float = 60.0) -> HttpResult:
    """GET with okuro's User-Agent, per-host spacing and a byte cap.

    The body is streamed; past ``max_bytes`` the call raises FetchError
    instead of filling memory. Non-2xx answers are returned, not raised —
    the connector decides what a 403 means.

    THROUGH okuro.net.guard. A download URL is whatever the catalogue's
    metadata says (a DOAB record, an OTL listing), so okuro did not choose
    it: every hop is validated and pinned, and a link into loopback or the
    LAN is a FetchError, not a request.
    """
    import httpx

    from okuro.net.guard import UnsafeURL, default_client, guarded_get

    if params:
        url = str(httpx.URL(url, params=params))
    host = urlparse(url).netloc
    _space(host, spacing)

    def _client():
        # The guard's own client (no redirects, no env proxy), with this
        # module's User-Agent, timeout and any extra headers.
        client = default_client(connect_seconds=min(timeout, 10.0), read_seconds=timeout,
                                user_agent=USER_AGENT, accept="*/*")
        client.headers.update(headers or {})
        return client

    cap = f"{max_bytes // (1024 * 1024)} MB cap"
    try:
        resp = guarded_get(url, max_bytes=max_bytes, total_seconds=timeout,
                           max_redirects=10, user_agent=USER_AGENT, client_factory=_client)
    except UnsafeURL as exc:
        if exc.reason == "too_large":
            raise FetchError(f"{url} is over the {cap}") from None
        raise FetchError(f"{url} was not fetched: {exc.detail}") from None
    # GuardedResponse.headers are already lower-cased (rate-limit budgets, Retry-After).
    return HttpResult(resp.status, resp.content_type, resp.body, resp.final_url,
                      dict(resp.headers))


@dataclass
class Candidate:
    """One work a connector found. ``id`` is ``<source>:<source_id>``."""
    source: str
    source_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: Optional[int] = None
    abstract: str = ""
    url: Optional[str] = None
    pdf_url: Optional[str] = None
    licence: Optional[str] = None
    doi: Optional[str] = None
    isbn: Optional[str] = None
    kind: str = "book"
    language: Optional[str] = None
    byte_size: Optional[int] = None
    subjects: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"

    def to_dict(self) -> dict:
        out = asdict(self)
        out["key"] = self.id
        return out


# --- licence gate ------------------------------------------------------------

_CC_URL = re.compile(r"creativecommons\.org/licenses/([a-z\-]+)/(\d(?:\.\d)?)", re.I)
_CC_ZERO = re.compile(r"creativecommons\.org/publicdomain/(zero|mark)", re.I)
_CC_WORDS = [  # (pattern, SPDX stem) — order matters: longest first
    (r"attribution[\s\-]*non[\s\-]*commercial[\s\-]*share[\s\-]*alike", "CC-BY-NC-SA"),
    (r"attribution[\s\-]*non[\s\-]*commercial[\s\-]*no[\s\-]*deriv", "CC-BY-NC-ND"),
    (r"attribution[\s\-]*non[\s\-]*commercial", "CC-BY-NC"),
    (r"attribution[\s\-]*share[\s\-]*alike", "CC-BY-SA"),
    (r"attribution[\s\-]*no[\s\-]*deriv", "CC-BY-ND"),
    (r"attribution", "CC-BY"),
]
_CC_SPDX = re.compile(r"\bcc[\s\-_]*(by(?:[\s\-_]*(?:nc|sa|nd))*)[\s\-_]*(\d\.\d)?", re.I)
#: licences (normalised) that count as open besides CC-* — public domain,
#: the IETF Trust's RFC licence, arXiv's per-paper distribution licence,
#: GNU FDL and the common open-source licences used for manuals.
_OPEN_EXACT = {"CC0-1.0", "PDM", "public-domain", "IETF-Trust", "arXiv",
               "GFDL", "MIT", "Apache-2.0", "BSD"}
_CLOSED = re.compile(r"all\s+rights\s+reserved|proprietary|copyright\s*\(c\)\s*only", re.I)


def normalize_licence(raw: Optional[str]) -> Optional[str]:
    """A source's licence string → an SPDX-ish id, or None when unknown/closed."""
    s = " ".join((raw or "").split())
    if not s or _CLOSED.search(s):
        return None
    m = _CC_URL.search(s)
    if m:
        return f"CC-{m.group(1).upper()}-{m.group(2) if '.' in m.group(2) else m.group(2) + '.0'}"
    if _CC_ZERO.search(s):
        return "CC0-1.0" if "zero" in s.lower() else "PDM"
    low = s.lower()
    if "cc0" in low or "cc zero" in low:
        return "CC0-1.0"
    if "public domain" in low:
        return "public-domain"
    if "ietf trust" in low or "bcp 78" in low or low == "ietf-trust":
        return "IETF-Trust"
    if low.startswith("arxiv"):
        return "arXiv"
    if "gnu free documentation" in low or low.startswith("gfdl"):
        return "GFDL"
    m = _CC_SPDX.search(s)
    if m:
        parts = re.split(r"[\s\-_]+", m.group(1).upper())
        stem = "CC-" + "-".join(p for p in parts if p)
        return f"{stem}-{m.group(2)}" if m.group(2) else stem
    if "creative commons" in low or low.startswith("attribution"):
        for pat, stem in _CC_WORDS:
            if re.search(pat, low):
                ver = re.search(r"(\d\.\d)", s)
                return f"{stem}-{ver.group(1)}" if ver else stem
    if low in {"mit", "apache-2.0", "apache 2.0", "bsd"}:
        return {"mit": "MIT", "bsd": "BSD"}.get(low, "Apache-2.0")
    return None


def is_open(licence: Optional[str]) -> bool:
    """True for a normalised licence okuro may download: CC-*, public domain,
    IETF Trust, arXiv, GFDL, common open-source. False for None/unknown."""
    if not licence:
        return False
    return licence.startswith("CC-") or licence in _OPEN_EXACT


# --- downloads ---------------------------------------------------------------

_DOC_TYPES = {"application/pdf": ".pdf", "text/plain": ".txt", "application/epub+zip": ".epub"}


def pick_filename(cand: dict, content_type: str, url: str) -> str:
    """A filename okuro.files can pick a reader from: slug of the title + the
    extension the content type (or the URL) says."""
    ext = _DOC_TYPES.get((content_type or "").split(";")[0].strip().lower())
    if not ext:
        path = urlparse(url).path.lower()
        ext = next((e for e in (".pdf", ".txt") if path.endswith(e)), ".pdf")
    slug = re.sub(r"[^a-z0-9]+", "-", (cand.get("title") or "document").lower()).strip("-")[:80]
    return f"{slug or 'document'}{ext}"


def expect_document(res: HttpResult, url: str) -> None:
    """Raise FetchError unless ``res`` is a 2xx answer carrying a document.

    A web page is refused on purpose: many catalogues link a landing page as
    "PDF", and scraping that page for a .pdf link picks up the citations'
    PDFs as often as the book's own (seen live on an Open Textbook Library
    entry, 2026-10-13). The owner opens the url instead.
    """
    if res.status == 403:
        raise RefusedDownload(f"the source refused the download from this address (HTTP 403) — "
                              f"open {url} in a browser", reason="http_403", url=url)
    if not 200 <= res.status < 300:
        raise FetchError(f"download failed: HTTP {res.status} for {url}")
    ctype = (res.content_type or "").split(";")[0].strip().lower()
    if ctype in ("text/html", "application/xhtml+xml") or res.body[:64].lstrip().lower().startswith(
            (b"<!doctype html", b"<html")):
        raise RefusedDownload(f"the source answered with a web page, not the file — open {url}",
                              reason="web_page", url=url)
    if not res.body:
        raise FetchError(f"the download from {url} was empty")


__all__ = ["USER_AGENT", "HttpResult", "FetchError", "RefusedDownload", "REFUSAL_REASONS", "http_get", "Candidate",
           "normalize_licence", "is_open", "pick_filename", "expect_document",
           "MAX_DOWNLOAD_BYTES"]
