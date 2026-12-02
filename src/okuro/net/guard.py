# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro's ONE outbound guard. Validate a user- or model-supplied URL
#   (http(s) only, internal names refused before any lookup, every resolved
#   address globally routable, cloud metadata refused, ports allowlisted),
#   then fetch it PINNED to the address that was validated, re-validating and
#   re-pinning every redirect hop, under size and time caps.
# index:
#   class UnsafeURL
#   constants (ports, internal names, metadata hosts, caps)
#   def _resolved_addresses / _host_is_registered / _inward_kind
#   def assert_safe_url
#   def pinned_request
#   class GuardedResponse
#   class Spool | def _reading | def _first_bytes | def _spool_body
#   def guarded_get
# AGENT_HEADER_END -->
"""The guarded outbound fetch — resolve first, pin what you resolved.

THE THREAT. Several okuro surfaces fetch a URL that okuro did not choose:
``POST /api/roles/knowledge-fetch`` takes one from the maintenance agent,
``web_fetch`` takes one from whatever a model read in a search result, and
``POST /api/onboarding/sources/url`` takes one the user typed. All three run
on the machine that owns the keyring, the orchestrator API on loopback, and
the LAN. Validating the SCHEME stops none of it: ``http://127.0.0.1:13333/…``,
``http://192.168.1.1/`` and a public URL that 302s to either are all
well-formed http.

WHY ONE MODULE. Before this, okuro had three validators and three fetchers.
``websearch.fetch`` had the strong one — it pinned the connection to the
address it had checked. ``roles.safe_fetch`` shared its validator but
connected with ``urllib``, which resolves the name a SECOND time, so a DNS
answer that flipped between the check and the connect was never noticed
(the module said so, in its own docstring, and shipped anyway).
``profile_sources`` had a third policy of its own with a LAN carve-out. Three
implementations of one rule is three chances to be the weak one, and the weak
one is the one an attacker picks. So: one validator, one fetcher, one set of
caps, and per-caller knobs where callers genuinely differ.

THE RULES, and why each exists:

1. **http/https only.** Everything else — file, gopher, ftp, jar, javascript
   — is a different attack surface wearing a URL.
2. **Internal names refuse before any lookup** (``localhost``, ``.lan``,
   ``.local``, ``.internal``, ``.intranet``, ``.home.arpa``,
   ``.localdomain``). The address check below is the real defence, but a
   split-horizon resolver answering with a PUBLIC address for an internal
   name would sail past it.
3. **Every address the name resolves to must be globally routable** — not the
   first one. A name with one public A record and one 127.0.0.1 A record is a
   one-line rebinding attack against any checker that takes ``[0]``.
4. **Cloud-metadata hosts and addresses refuse by name too**, even under the
   internal opt-in. 169.254.169.254 is why this class of bug has a name.
5. **A name that does not resolve REFUSES.** "I cannot tell where this points"
   must never read the same as "this is safe".
6. **Ports are allowlisted to 80/443**, unless the exact host and port are
   already a registered source (a human put it there) or the caller opted in
   to internal addresses (an internal dashboard is a non-standard port by
   definition).
7. **Redirects are followed BY HAND**, each hop validated and pinned exactly
   like the first, and proxies from the environment are ignored — a proxy
   would resolve the name itself and undo the pin.
8. **The connection is PINNED.** The request goes to the validated IP literal
   with the original ``Host`` header, and TLS uses the original hostname for
   SNI and certificate verification. The socket never resolves anything, so
   a record that flips to 127.0.0.1 after validation is never looked up
   again. This is the property the old ``urllib`` path could not have.
9. **Size and time are capped**, both by the caller, and an oversize or late
   body can be refused rather than truncated (evidence must not be silently
   cut — by the byte cap or by the clock).
10. **A file-shaped body may go to a FILE, never around the guard.** A caller
   that reads documents passes a :class:`Spool`: a 2xx body it recognises
   (a PDF, by type or by its first bytes) streams to disk under the spool's
   own cap and deadline instead of into memory. Every rule above has already
   run on every hop by then — the spool only changes where the bytes land.

THE ONE WAY TO REACH INWARD is ``allow_internal=True``, passed at a call
site, in the open. It relaxes rules 2, 3 and 6 for private, link-local and
non-global addresses — and NEVER for loopback or cloud metadata, because
okuro's own API, its auth token and its vault all sit on loopback. A caller
that needs it is expected to gate it on something the user did (an env flag,
a configured domain), not to pass a literal ``True``.
"""

from __future__ import annotations

import ipaddress
import itertools
import logging
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

log = logging.getLogger("okuro.net.guard")


class UnsafeURL(ValueError):
    """A URL that must not be fetched, carrying WHY in machine-readable form."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


#: Ports a caller may name without the URL being registered. Everything else
#: is a service, not a document: 13333 is the orchestrator's own API, and a
#: local database or model runner listens on a port of its own.
PUBLIC_PORTS: frozenset[int] = frozenset({80, 443})

#: Name suffixes that are internal by construction.
INTERNAL_SUFFIXES: tuple[str, ...] = (
    ".lan", ".local", ".internal", ".intranet", ".home.arpa", ".localdomain",
)

#: Hostnames refused outright, before any lookup.
INTERNAL_HOSTS: frozenset[str] = frozenset({"localhost", "localhost.localdomain"})

#: Cloud metadata endpoints, by name and by address. Refused even under
#: ``allow_internal`` — no okuro feature has any business reading these, and
#: they are the single highest-value target a fetch can be steered at.
CLOUD_METADATA_HOSTS: frozenset[str] = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.com",
    "metadata.aws.com",
    "169.254.169.254",
    "fd00:ec2::254",
})

#: Defaults. Every one is overridable per call, because "how much of a page is
#: worth having" is a caller's question, not this module's.
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_TOTAL_SECONDS = 30.0
DEFAULT_CONNECT_SECONDS = 10.0
DEFAULT_READ_SECONDS = 10.0
DEFAULT_MAX_REDIRECTS = 3
USER_AGENT = "okuro/1 (+https://github.com/saxmode/okuro-ai)"


def _resolved_addresses(host: str) -> list[str]:
    """Every address this name resolves to, or raise :class:`UnsafeURL`."""
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return [str(ip)]
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeURL(
            "unresolvable", f"host {host!r} does not resolve: {exc}"
        ) from exc
    addresses = sorted({info[4][0] for info in infos})
    if not addresses:
        raise UnsafeURL("unresolvable", f"host {host!r} resolved to nothing")
    return addresses


def _host_is_registered(db, host: str, port: Optional[int]) -> bool:
    """Whether a registered source already names this host and port.

    Registered sources are the ones a human seeded plus whatever
    ``knowledge-fetch`` auto-registered — and the auto-registered ones only
    exist because a fetch already passed this check, so they cannot be used to
    widen it after the fact.
    """
    if db is None:
        return False
    try:
        rows = db.fetchall("SELECT url FROM role_structure_sources")
    except Exception:  # noqa: BLE001 — a missing registry is not an allowlist
        return False
    for row in rows:
        parts = urlsplit((row["url"] or "").strip())
        if (parts.hostname or "").lower() == host and parts.port == port:
            return True
    return False


def _inward_kind(ip: ipaddress._BaseAddress) -> Optional[str]:
    """What kind of inward this address is, or None when it is globally routable.

    ``is_global`` is the positive form of the whole list and is what is
    actually required; the individual flags exist so a refusal can say WHICH
    kind of inward it was. The explicit terms beside it are NOT redundant, and
    each one is here because it was measured:

    * CPython judges some IPv6 wrappers (NAT64, 6to4, IPv4-mapped) of inward
      IPv4 addresses ``is_global=True``, so loopback/private/reserved are
      re-checked by hand;
    * ``224.0.0.1`` is multicast, is NOT ``is_private``, and CPython calls it
      ``is_global=True`` — an ``is_global``-only check lets the whole
      multicast range through. The old onboarding validator blocked it
      explicitly and would have been weakened without this term.
    """
    if ip.is_global and not (
        ip.is_loopback or ip.is_private or ip.is_reserved
        or ip.is_multicast or ip.is_unspecified or ip.is_link_local
    ):
        return None
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link-local"
    if ip.is_multicast:
        return "multicast"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_private:
        return "private"
    if ip.is_reserved:
        return "reserved"
    return "not globally routable"


def assert_safe_url(
    url: str,
    *,
    db=None,
    allow_internal: bool = False,
) -> tuple[str, list[str]]:
    """Refuse anything okuro must not be made to fetch.

    Returns ``(host, addresses)`` on success so the caller can pin to exactly
    what was validated. Raises :class:`UnsafeURL` otherwise — never returns a
    boolean, because a boolean at a call site is one missing ``not`` away from
    an open proxy.

    ``allow_internal`` is the single, explicit widening. It permits private,
    link-local and other non-global addresses and internal name suffixes, and
    relaxes the port allowlist (an internal dashboard is a non-standard port
    by definition). It NEVER permits loopback or cloud metadata. A caller
    passing it is expected to have gated it on something the user did.
    """
    parts = urlsplit((url or "").strip())

    if parts.scheme not in ("http", "https"):
        raise UnsafeURL(
            "scheme",
            f"only http(s) is fetchable, got {parts.scheme or 'no scheme'!r}",
        )

    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise UnsafeURL("no_host", "the URL names no host")

    if host in CLOUD_METADATA_HOSTS:
        raise UnsafeURL("metadata", f"{host!r} is a cloud-metadata host")

    if host in INTERNAL_HOSTS or host.endswith(INTERNAL_SUFFIXES):
        # Loopback by NAME is still loopback, opt-in or not.
        if not allow_internal or host in INTERNAL_HOSTS:
            raise UnsafeURL("internal_name", f"{host!r} is an internal name")

    try:
        port = parts.port
    except ValueError as exc:  # a port that is not a number
        raise UnsafeURL("bad_port", f"unreadable port in {url!r}") from exc
    if port is not None and port not in PUBLIC_PORTS and not allow_internal:
        if not _host_is_registered(db, host, port):
            raise UnsafeURL(
                "port",
                f"port {port} is not a public web port and {host!r}:{port} is "
                f"not a registered source",
            )

    addresses = _resolved_addresses(host)
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:  # pragma: no cover - getaddrinfo returned junk
            raise UnsafeURL("unresolvable", f"{address!r} is not an address") from exc
        if address in CLOUD_METADATA_HOSTS:
            raise UnsafeURL(
                "metadata",
                f"{host!r} resolves to the cloud-metadata address {address}",
            )
        kind = _inward_kind(ip)
        if kind is None:
            continue
        # The opt-in reaches private and link-local space and nothing else.
        if allow_internal and kind in ("private", "link-local"):
            continue
        raise UnsafeURL(
            "address",
            f"{host!r} resolves to {address} ({kind}) — okuro does not fetch "
            f"addresses that point inward",
        )
    return host, addresses


def pinned_request(
    url: str, addresses: list[str]
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """The request to actually send: IP-literal URL, original Host, SNI name.

    This is what closes the rebinding window. The URL handed to the client
    names an ADDRESS, so no resolver runs at connect time; the ``Host`` header
    carries the original name so virtual hosting still works; and for TLS the
    ``sni_hostname`` extension keeps SNI and certificate verification on the
    real hostname, so pinning costs nothing in authenticity.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").strip("[]")
    v4 = [a for a in addresses if ipaddress.ip_address(a).version == 4]
    addr = (v4 or addresses)[0]
    literal = f"[{addr}]" if ipaddress.ip_address(addr).version == 6 else addr
    netloc = literal if parts.port is None else f"{literal}:{parts.port}"
    pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    host_header = host if parts.port is None else f"{host}:{parts.port}"
    extensions: dict[str, Any] = {}
    if parts.scheme == "https":
        extensions["sni_hostname"] = host
    return pinned, {"Host": host_header}, extensions


@dataclass
class GuardedResponse:
    """What came back, plus what it took to get there."""

    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    body: bytes
    content_type: str = ""
    truncated: bool = False
    redirects: list[str] = field(default_factory=list)
    host: str = ""
    elapsed_ms: int = 0
    #: What the :class:`Spool` recognised the body as (e.g. ``".pdf"``) when
    #: it went to the spool file — ``body`` is then empty. "" = in memory.
    spooled_as: str = ""


@dataclass(frozen=True)
class Spool:
    """Where a recognised 2xx body goes instead of memory, under its own caps.

    ``wants(url, content_type, first_bytes)`` names what the body is (any
    non-empty tag, e.g. ``".pdf"``) or returns ``""`` to keep it on the page
    path with the page caps. ``url`` is the hop that answered, after every
    redirect. The caller owns ``path`` — create it in a directory you delete.

    The spool's ``max_bytes`` and ``total_seconds`` replace the page caps for
    that body only, and both REFUSE: a document cut at a byte or a second
    budget is not a shorter document, it is an unreadable one.
    """

    path: Path
    wants: Callable[[str, str, bytes], str]
    max_bytes: int
    total_seconds: float


#: Bytes a :class:`Spool` sees before deciding: enough for any file signature
#: okuro recognises (``%PDF-`` is five, a zip's ``PK\\x03\\x04`` four).
_SIGNATURE_BYTES = 8


def _reading(chunks: Iterator[bytes], transport_error: type) -> Iterator[bytes]:
    """The body's chunks, with a connection lost mid-body turned into the same
    ``network`` refusal a failed connect is — callers have one exception type,
    and the class name is all that leaves (never the peer's message)."""
    try:
        yield from chunks
    except transport_error as exc:
        raise UnsafeURL(
            "network", f"connection lost while reading the body ({type(exc).__name__})"
        ) from None


def _first_bytes(chunks: Iterator[bytes]) -> bytes:
    head = b""
    for chunk in chunks:
        head += chunk
        if len(head) >= _SIGNATURE_BYTES:
            break
    return head


def _spool_body(
    spool: Spool,
    chunks: Iterator[bytes],
    *,
    host: str,
    declared: str,
    deadline: float,
    clock: Callable[[], float],
) -> None:
    """Stream ``chunks`` into ``spool.path``, refusing over the cap or the clock."""
    if declared.isdigit() and int(declared) > spool.max_bytes:
        raise UnsafeURL(
            "too_large",
            f"document from {host!r} declares {int(declared)} bytes, over {spool.max_bytes}",
        )
    size = 0
    with open(spool.path, "wb") as fh:
        for chunk in chunks:
            size += len(chunk)
            if size > spool.max_bytes:
                raise UnsafeURL(
                    "too_large", f"document from {host!r} exceeds {spool.max_bytes} bytes"
                )
            fh.write(chunk)
            if clock() >= deadline:
                raise UnsafeURL(
                    "timeout",
                    f"document from {host!r} did not finish within "
                    f"{spool.total_seconds:g}s ({size} bytes read)",
                )


def default_client(
    *,
    connect_seconds: float = DEFAULT_CONNECT_SECONDS,
    read_seconds: float = DEFAULT_READ_SECONDS,
    user_agent: str = USER_AGENT,
    accept: str = "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
):
    """The httpx client this module fetches with.

    ``follow_redirects=False`` because following one is a decision this module
    makes after re-validating. ``trust_env=False`` because a proxy from the
    environment would resolve the name itself and silently undo the pin.
    """
    import httpx

    return httpx.Client(
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(read_seconds, connect=connect_seconds),
        headers={"User-Agent": user_agent, "Accept": accept},
    )


def guarded_get(
    url: str,
    *,
    db=None,
    allow_internal: bool = False,
    max_bytes: int = DEFAULT_MAX_BYTES,
    oversize: str = "refuse",
    total_seconds: float = DEFAULT_TOTAL_SECONDS,
    connect_seconds: float = DEFAULT_CONNECT_SECONDS,
    read_seconds: float = DEFAULT_READ_SECONDS,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    accept_types: Optional[tuple[str, ...]] = None,
    user_agent: str = USER_AGENT,
    client_factory: Optional[Callable[[], Any]] = None,
    validator: Optional[Callable[[str], tuple[str, list[str]]]] = None,
    clock: Callable[[], float] = time.monotonic,
    spool: Optional[Spool] = None,
) -> GuardedResponse:
    """One guarded GET, redirects followed by hand and every hop re-pinned.

    ``oversize`` is ``"refuse"`` (raise, the right answer when the body is
    evidence that must not be silently cut) or ``"truncate"`` (stop reading
    and set ``truncated``, the right answer when the body is a page to
    summarise). It governs the deadline as well as the byte cap: a refused
    body is never returned cut by either.

    ``accept_types`` gates on the response's content type BEFORE the body is
    read, so a caller that only wants text never pays to download a video.
    With a ``spool``, the first few bytes of a 2xx body are read first, so a
    document served under a generic type is recognised by its signature; a
    body the spool does not want then meets the gate as before.

    A non-redirect HTTP error is RETURNED, not raised: a 404 is an answer
    about the page, while :class:`UnsafeURL` is an answer about okuro's own
    safety, and a caller must be able to tell them apart. An error body is
    never spooled.
    """
    if oversize not in ("refuse", "truncate"):
        raise ValueError("oversize must be 'refuse' or 'truncate'")
    import httpx

    check = validator or (
        lambda target: assert_safe_url(target, db=db, allow_internal=allow_internal)
    )
    original = (url or "").strip()
    current = original
    started = clock()
    deadline = started + total_seconds
    hops: list[str] = []

    make = client_factory or (
        lambda: default_client(connect_seconds=connect_seconds,
                               read_seconds=read_seconds, user_agent=user_agent)
    )
    with make() as client:
        for hop in range(max_redirects + 1):
            host, addresses = check(current)
            pinned_url, headers, extensions = pinned_request(current, addresses)
            if clock() >= deadline:
                raise UnsafeURL(
                    "timeout",
                    f"exceeded the {total_seconds:g}s budget after {hop} hop(s)",
                )
            try:
                request = client.build_request(
                    "GET", pinned_url, headers=headers, extensions=extensions
                )
                response = client.send(request, stream=True)
            except Exception as exc:  # noqa: BLE001 — one failure type for callers
                raise UnsafeURL(
                    "network", f"could not fetch ({type(exc).__name__})"
                ) from None
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise UnsafeURL(
                            "redirect",
                            f"HTTP {response.status_code} without a Location",
                        )
                    hops.append(current)
                    # Resolve against the URL it came from, then go round and
                    # validate it exactly as if the caller had named it.
                    current = urljoin(current, location.strip())
                    continue

                ctype = response.headers.get("content-type", "").strip()
                base = ctype.split(";")[0].strip().lower()
                declared = response.headers.get("content-length", "")
                chunks: Iterator[bytes] = _reading(response.iter_bytes(), httpx.TransportError)
                spooled_as = ""
                if spool is not None and 200 <= response.status_code < 300:
                    head = _first_bytes(chunks)
                    chunks = itertools.chain([head], chunks)
                    spooled_as = spool.wants(current, base, head)
                if spooled_as:
                    _spool_body(spool, chunks, host=host, declared=declared,
                                deadline=started + spool.total_seconds, clock=clock)
                    return GuardedResponse(
                        url=original,
                        final_url=current,
                        status=response.status_code,
                        headers={k.lower(): v for k, v in response.headers.items()},
                        body=b"",
                        content_type=ctype,
                        redirects=list(hops),
                        host=host,
                        elapsed_ms=int((clock() - started) * 1000),
                        spooled_as=spooled_as,
                    )

                if accept_types is not None and base and not base.startswith(accept_types):
                    raise UnsafeURL(
                        "content_type", f"{base} is not one of {accept_types}"
                    )

                # A body that DECLARES itself over the cap is refused before a
                # byte is read — streaming 200 MB only to throw it away is the
                # cost the cap exists to avoid. Truncate mode still reads.
                if oversize == "refuse" and declared.isdigit() and int(declared) > max_bytes:
                    raise UnsafeURL(
                        "too_large",
                        f"body from {host!r} declares {int(declared)} bytes, over {max_bytes}",
                    )

                buf = bytearray()
                cut = False
                for chunk in chunks:
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        if oversize == "refuse":
                            raise UnsafeURL(
                                "too_large",
                                f"body from {host!r} exceeds {max_bytes} bytes",
                            )
                        del buf[max_bytes:]
                        cut = True
                        break
                    if clock() >= deadline:
                        # The clock cuts as surely as the byte cap, so refuse
                        # mode refuses here too: evidence is never cut.
                        if oversize == "refuse":
                            raise UnsafeURL(
                                "timeout",
                                f"body from {host!r} did not finish within "
                                f"{total_seconds:g}s ({len(buf)} bytes read)",
                            )
                        cut = True
                        break
                return GuardedResponse(
                    url=original,
                    final_url=current,
                    status=response.status_code,
                    headers={k.lower(): v for k, v in response.headers.items()},
                    body=bytes(buf),
                    content_type=ctype,
                    truncated=cut,
                    redirects=list(hops),
                    host=host,
                    elapsed_ms=int((clock() - started) * 1000),
                )
            finally:
                response.close()

    raise UnsafeURL(
        "too_many_redirects",
        f"more than {max_redirects} redirects: {' -> '.join(hops + [current])}",
    )
