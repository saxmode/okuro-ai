# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: knowledge-fetch's guarded GET. A thin adapter over okuro.net.guard
#   (the one validator + the one pinned fetcher) that returns the poller's
#   HttpResponse, so the body reaches the evidence store unchanged — and a
#   document (PDF …) as its extracted text, led by a provenance line.
# index:
#   re-exports from okuro.net.guard
#   limits
#   class EvidenceResponse
#   def safe_fetch
# AGENT_HEADER_END -->
"""SSRF containment for URLs an AGENT chose.

**The hole this closes.** ``POST /api/roles/knowledge-fetch`` exists so the
daily sweep can prove it read a page: it hands the server a URL and the server
does the HTTP, because an agent that supplies its own body has certified
itself. That design is right and it creates a new problem — the server now
makes outbound requests to addresses chosen by an agent whose whole job is
reading untrusted web pages.

**THE RULES NOW LIVE IN ONE PLACE: :mod:`okuro.net.guard`.** This module used
to carry its own copy of them, and its own fetcher built on ``urllib``. That
fetcher had a gap it documented and shipped with: the resolution that
validated and the resolution the socket performed were two different lookups,
so a DNS record that changed between them was never noticed. ``websearch``
later wrote a stronger fetcher that pinned the connection to the validated
address — and okuro then had two validators, one weaker, which is one too
many. The strong one won; this module is now the adapter that keeps
``knowledge-fetch``'s return shape.

What stayed exactly as it was, because the evidence store depends on it:

* the return type is the poller's ``HttpResponse``, so a fetched body lands in
  the store through the same path it always did;
* an oversize body is REFUSED, never truncated — a cut body in the evidence
  store fails ``verify_quote`` for an HONEST agent, which is worse than no
  body at all;
* the registered-source carve-out on ports, via ``db``.

What got stronger, for free: the connection is pinned to the address that was
checked, so the rebinding window this module used to describe is closed; and
cloud-metadata hosts now refuse by name as well as by address.

**Documents.** A PDF (or docx/pptx/odt/odp) is not a page: its bytes are not a
body any quote can be checked against, and a technical report is routinely
over the page cap. It takes :func:`okuro.net.documents.get_page_or_document`
— the same guard, its body spooled to a file under the document cap — and the
body handed to the store is the EXTRACTED TEXT with ``[page N]`` markers, led
by one provenance line (raw sha256, size, type, pages, reader stamp). That
text keeps a cap of its own and is refused over it, never cut.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from okuro.units import MB

from okuro.net.guard import (  # noqa: F401 — the public names live here now
    CLOUD_METADATA_HOSTS,
    INTERNAL_HOSTS,
    INTERNAL_SUFFIXES,
    PUBLIC_PORTS,
    UnsafeURL,
    assert_safe_url,
)

from .source_poll import HttpResponse

logger = logging.getLogger("okuro.roles.safe_fetch")

#: How much of a document is worth storing. Five megabytes is roughly forty
#: times the largest body in the seeded registry; past it the fetch is not a
#: specification any more and the store is not the right place for it.
MAX_BODY_BYTES = 5 * 1024 * 1024

#: Whole-operation deadline, redirects included. The per-socket timeout cannot
#: bound this on its own: a server dribbling one byte per second never trips a
#: read timeout and holds the API worker open indefinitely.
MAX_TOTAL_SECONDS = 30.0

#: Per-connection socket timeout, necessarily smaller than the total.
CONNECT_TIMEOUT = 10.0

#: Redirect hops allowed. Three is enough for the http→https→canonical-path
#: chain every real vendor uses and short enough that a redirect loop is not a
#: denial of service.
MAX_REDIRECTS = 3

#: Largest stored body made from a document's TEXT (UTF-8 bytes, provenance
#: line included). A dense 1,000-page report is about 5 MB of text; past this
#: the document is refused rather than cut, like an oversize page.
MAX_DOCUMENT_TEXT_BYTES = 20 * MB


@dataclass
class EvidenceResponse(HttpResponse):
    """The poller's ``HttpResponse`` plus, for a document, its provenance —
    a subclass, so the poller's own shape stays "what the poller needs"."""

    document: Optional[dict] = None    # okuro.net.documents.Document.provenance()


def safe_fetch(
    url: str,
    *,
    db=None,
    user_agent: str | None = None,
    client_factory=None,
):
    """One guarded GET, returned as the poller's ``HttpResponse``.

    A document comes back as an :class:`EvidenceResponse`: ``body`` is its
    text with page markers led by the provenance line, ``document`` the same
    provenance as a dict. Raises :class:`okuro.net.documents.DocumentUnreadable`
    when the file arrived and cannot be read.

    ``client_factory`` is a test seam and nothing else. It exists because the
    property that matters most here — that hop two is validated as strictly as
    hop one — cannot be demonstrated against the real internet without finding
    a public site that redirects into a private range, and a security control
    nobody can test is a security control nobody can trust.
    """
    from okuro.net.documents import get_page_or_document
    from okuro.net.guard import USER_AGENT as GUARD_UA

    from .source_poll import USER_AGENT

    result, document = get_page_or_document(
        url,
        db=db,
        max_bytes=MAX_BODY_BYTES,
        oversize="refuse",  # evidence is refused, never cut
        total_seconds=MAX_TOTAL_SECONDS,
        connect_seconds=CONNECT_TIMEOUT,
        max_redirects=MAX_REDIRECTS,
        user_agent=user_agent or USER_AGENT or GUARD_UA,
        client_factory=client_factory,
    )
    status = int(result.status)
    if document is None:
        body = result.body.decode("utf-8", "replace")
    else:
        body = f"{document.header()}\n\n{document.text}"
        size = len(body.encode("utf-8"))
        if size > MAX_DOCUMENT_TEXT_BYTES:
            raise UnsafeURL(
                "too_large",
                f"the document's text is {size} bytes, over the {MAX_DOCUMENT_TEXT_BYTES} "
                f"stored-text cap",
            )
    fields = dict(
        status=status,
        body=body,
        final_url=result.final_url,
        headers=dict(result.headers),
        # A 4xx/5xx is an answer about the page, and the caller already turns
        # it into a 502 with its own sentence. UnsafeURL stays reserved for
        # answers about okuro's safety.
        error=None if 200 <= status < 400 else f"HTTP {status}",
    )
    if document is None:
        return HttpResponse(**fields)
    return EvidenceResponse(**fields, document=document.provenance())
