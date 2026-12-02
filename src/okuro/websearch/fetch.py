# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: web_fetch — fetch ONE agent-chosen URL and return readable text,
#   behind the SSRF guard: http(s) only, every resolved address must be
#   global, redirects re-validated hop by hop, the connection PINNED to the
#   validated address (no second DNS lookup), size + time caps, text fenced
#   as untrusted data. A PDF (docx, pptx, odt, odp) is read as text with
#   [page N] markers; offset / page read on through a long one.
# index:
#   imports
#   constants
#   class FetchResult
#   def validate_url
#   def _default_client
#   def _requested | def _page_start
#   def web_fetch
# AGENT_HEADER_END -->
"""Read beyond the snippet — safely.

THE THREAT. An agent chooses the URL, and the agent reads untrusted pages.
A prompt injected into a search result can make it fetch
``http://127.0.0.1:13333/api/...`` (okuro's own API, on the machine that
holds the keyring), a LAN admin page, or a public URL that redirects to the
cloud metadata address. The same class burned okuro before: onboarding's
``extract_url`` was an SSRF + prompt-injection primitive (gotcha dd656265).

THE GUARD IS :mod:`okuro.net.guard`, okuro's one outbound path — scheme
http(s), internal names refused before any lookup, EVERY address the name
resolves to globally routable, cloud metadata refused, unresolvable refuses,
ports 80/443 only, redirects followed by hand with each hop re-validated, and
the connection PINNED to the address that was checked so the socket never
resolves anything a second time. The pinning started here; it is now what
every okuro fetch gets, which is the point.

WHAT THIS MODULE ADDS on top of the guard is everything that is about READING
a page rather than reaching one: the content-type gate, readable extraction,
the character cap, and the fence.

DOCUMENTS. A paper is a PDF, often tens of megabytes and often served as
``application/octet-stream``; the page path would refuse it. It goes through
:func:`okuro.net.documents.get_page_or_document` instead — the same guard,
the body spooled to a file under the document cap and read by okuro's file
reader — and comes back as text with ``[page N]`` markers: the SAME text
``fetch_record`` stores, so a sentence copied from here verifies there.

READING ON. Papers run past :data:`MAX_CHARS`. Every reply is an EXACT slice
of the readable text — no notice inside it, so the chunks join back to the
text character for character — and says where it started (``offset``), where
the next one starts (``next_offset``, null at the end), how much is left, and
the hash of the whole text (``text_sha256``). ``offset=`` continues and must
carry that hash: each call fetches again, and a page that changed in between
is refused rather than stitched from two versions. ``page=`` jumps to a page
the READER found — never to a "[page N]" the document printed itself.

THE OUTPUT is data, not instructions: :meth:`FetchResult.public` returns the
text inside a fence with a per-call random id, hidden elements are dropped
by the extractor, and the length is capped.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .readable import extract
from .results import UNTRUSTED_NOTICE, fence

#: Bytes read from the wire at most; the rest of a larger page is not read.
MAX_BYTES = 3 * 1024 * 1024
#: Characters of readable text returned by default / at most.
DEFAULT_MAX_CHARS = 12_000
MAX_CHARS = 50_000
#: Whole-operation deadline (all hops, all reads).
TOTAL_SECONDS = 20.0
CONNECT_SECONDS = 5.0
READ_SECONDS = 10.0
MAX_REDIRECTS = 5
USER_AGENT = "okuro-web-fetch/1 (+https://github.com/saxmode/okuro-ai)"

_TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown",
               "application/json", "text/xml", "application/xml", "text/csv")

class FetchRefused(ValueError):
    """The URL must not be fetched. ``reason`` is machine-readable."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    title: str
    text: str
    truncated: bool
    redirects: list[str] = field(default_factory=list)
    elapsed_ms: int = 0
    #: Where this reply starts in the whole readable text, where the next one
    #: starts (None = nothing left), and the whole text's length.
    offset: int = 0
    next_offset: Optional[int] = None
    total_chars: Optional[int] = None
    #: sha256 of the WHOLE readable text — what a continuation must carry.
    text_sha256: Optional[str] = None
    #: A document's provenance (okuro.net.documents.Document.provenance()).
    document: Optional[dict] = None

    def public(self, *, fenced: bool = True) -> dict[str, Any]:
        total = len(self.text) if self.total_chars is None else self.total_chars
        out = {
            "ok": 200 <= self.status < 300,
            "url": self.url,
            "final_url": self.final_url,
            "status": self.status,
            "content_type": self.content_type,
            "title": self.title,
            "chars": len(self.text),
            "truncated": self.truncated,
            "offset": self.offset,
            "next_offset": self.next_offset,
            "total_chars": total,
            "remaining_chars": total - self.next_offset if self.next_offset is not None else 0,
            "text_sha256": self.text_sha256,
            "redirects": list(self.redirects),
            "elapsed_ms": self.elapsed_ms,
            "notice": UNTRUSTED_NOTICE,
            "text": fence(self.text) if fenced else self.text,
        }
        if self.document is not None:
            out["document"] = dict(self.document)
        return out


def validate_url(url: str) -> tuple[str, list[str]]:
    """``(host, addresses)`` for a fetchable URL, else :class:`FetchRefused`.

    Delegates to okuro's one validator and only sharpens two messages for this
    surface: an IP literal says *loopback* rather than *port*, and the port
    refusal names web_fetch's own rule.
    """
    from okuro.net.guard import UnsafeURL, assert_safe_url

    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").strip("[]")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and parts.scheme in ("http", "https") and not ip.is_global:
        kind = ("loopback" if ip.is_loopback else "link-local" if ip.is_link_local
                else "private" if ip.is_private else "reserved")
        raise FetchRefused("address", f"{host} is a {kind} address — web_fetch reads public pages only")
    try:
        return assert_safe_url(url, db=None)
    except UnsafeURL as exc:
        detail = exc.detail
        if exc.reason == "port":
            detail = f"{detail.split(' is not a public web port')[0]} is not allowed — web_fetch reads ports 80 and 443 only"
        raise FetchRefused(exc.reason, detail) from None


def _default_client():
    from okuro.net.guard import default_client

    return default_client(connect_seconds=CONNECT_SECONDS,
                          read_seconds=READ_SECONDS, user_agent=USER_AGENT)


def _requested(offset: Any, page: Any, text_sha256: Any) -> tuple[Optional[int], Optional[int]]:
    """``(offset, page)`` as integers, checked before anything is fetched."""
    if page is not None and offset is not None:
        raise FetchRefused("bad_argument", "give offset or page, not both")
    if page is not None:
        try:
            n = int(page)
        except (TypeError, ValueError):
            raise FetchRefused("bad_argument", "page must be an integer") from None
        if n < 1:
            raise FetchRefused("bad_argument", "page counts from 1")
        return None, n
    if offset is None:
        return None, None
    try:
        start = int(offset)
    except (TypeError, ValueError):
        raise FetchRefused("bad_argument", "offset must be an integer") from None
    if start < 0:
        raise FetchRefused("bad_argument", f"offset {start} is before the start of the text")
    if start and not text_sha256:
        raise FetchRefused("bad_argument",
                           "offset needs text_sha256 from the reply that gave next_offset — "
                           "each call fetches again, and two versions of a page must not "
                           "be stitched together")
    return start, None


def _page_start(n: int, document: Any, content_type: str) -> int:
    """Where page (or slide) ``n`` starts — from the reader's units only."""
    if document is None:
        raise FetchRefused("bad_argument", f"page applies to a document with pages or "
                                           f"slides — this is {content_type}")
    for label in ("page", "slide"):
        at = document.offset_of(f"{label} {n}")
        if at is not None:
            return at
    if not document.pages:
        raise FetchRefused("bad_argument", f"this {document.format} has no pages — read it "
                                           f"with offset")
    if n > document.pages:
        raise FetchRefused("bad_argument",
                           f"page {n} is past the end — the last is {document.pages}")
    raise FetchRefused("bad_argument", f"page {n} has no text (blank, or only an "
                                       f"image) — try page {n + 1}")


def _charset(content_type: str) -> Optional[str]:
    for part in content_type.split(";")[1:]:
        k, _, v = part.strip().partition("=")
        if k.lower() == "charset" and v:
            return v.strip().strip('"')
    return None


def web_fetch(
    url: str,
    max_chars: Any = DEFAULT_MAX_CHARS,
    *,
    offset: Any = None,
    page: Any = None,
    text_sha256: Optional[str] = None,
    client_factory: Optional[Callable[[], Any]] = None,
    validator: Callable[[str], tuple[str, list[str]]] = validate_url,
    clock: Callable[[], float] = time.monotonic,
) -> FetchResult:
    """Fetch one public page — or document — and return its readable text.

    ``offset`` (chars into the readable text) or ``page`` (a document's page
    or slide, as its reader found them) picks where the reply starts; the
    reply's ``next_offset`` is where the next one would. ``text_sha256`` binds
    the call to the text an earlier reply came from: required with an
    ``offset`` past 0, and when it no longer matches the call is refused with
    reason ``changed``.

    Raises :class:`FetchRefused` for a URL that must not be fetched (and for
    a redirect to one); network failures raise ``FetchRefused("network", …)``
    too, so a caller has one exception type to report. A document that
    cannot be read is ``FetchRefused("unreadable" | "no_text", …)``.
    """
    from okuro.net.documents import DocumentUnreadable, get_page_or_document
    from okuro.net.guard import UnsafeURL

    try:
        limit = max(500, min(MAX_CHARS, int(max_chars if max_chars is not None else DEFAULT_MAX_CHARS)))
    except (TypeError, ValueError):
        raise FetchRefused("bad_argument", "max_chars must be an integer") from None
    start, page_no = _requested(offset, page, text_sha256)

    # THE REACHING half is the shared guard's — validation, pinning, redirect
    # re-validation, the byte cap and the clock. It raises UnsafeURL; this
    # surface speaks FetchRefused, and two of its sentences are better than
    # the generic ones, so they are rewritten rather than reworded upstream.
    try:
        result, document = get_page_or_document(
            url,
            max_bytes=MAX_BYTES,
            oversize="truncate",  # a page is read to be summarised, not quoted
            total_seconds=TOTAL_SECONDS,
            connect_seconds=CONNECT_SECONDS,
            read_seconds=READ_SECONDS,
            max_redirects=MAX_REDIRECTS,
            accept_types=_TEXT_TYPES,
            user_agent=USER_AGENT,
            client_factory=client_factory or _default_client,
            validator=validator,
            clock=clock,
        )
    except UnsafeURL as exc:
        detail = exc.detail
        if exc.reason == "content_type":
            base = detail.split(" is not one of")[0]
            detail = f"{base} is not a text page — web_fetch reads HTML and text"
        elif exc.reason == "timeout":
            detail = f"exceeded {TOTAL_SECONDS:g}s"
        elif exc.reason == "too_many_redirects":
            detail = f"more than {MAX_REDIRECTS} redirects"
        raise FetchRefused(exc.reason, detail) from None
    except DocumentUnreadable as exc:
        raise FetchRefused(exc.reason, exc.detail) from None

    # THE READING half is this module's: decode, extract, cap, report.
    base = result.content_type.split(";")[0].strip().lower()
    if document is not None:
        title, text = "", document.text
    else:
        enc = _charset(result.content_type) or "utf-8"
        try:
            raw = result.body.decode(enc, "replace")
        except LookupError:
            raw = result.body.decode("utf-8", "replace")
        if base in ("text/html", "application/xhtml+xml") or (not base and "<html" in raw[:2000].lower()):
            title, text = extract(raw)
        else:
            title, text = "", raw.strip()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if text_sha256 and text_sha256 != digest:
        raise FetchRefused("changed", "the page changed since the reply that gave this "
                                      "text_sha256 — read it again from the start (no offset)")
    if page_no is not None:
        start = _page_start(page_no, document, base or "unknown")
    start = start or 0
    if start > len(text):
        raise FetchRefused("bad_argument",
                           f"offset {start} is past the end of the text ({len(text)} chars)")
    end = min(len(text), start + limit)
    return FetchResult(
        url=result.url,
        final_url=result.final_url,
        status=result.status,
        content_type=base or "unknown",
        title=title,
        text=text[start:end],             # exact: the notice lives in the fields
        truncated=result.truncated or end < len(text),
        redirects=result.redirects,
        elapsed_ms=result.elapsed_ms,
        offset=start,
        next_offset=end if end < len(text) else None,
        total_chars=len(text),
        text_sha256=digest,
        document=document.provenance() if document is not None else None,
    )
