# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Every request to THIS computer goes straight to it — never through a
#          proxy env var. One rule for urllib and httpx, read at each call.
# index: def is_loopback (THE predicate) | def is_loopback_url | def urlopen | def httpx_options
# AGENT_HEADER_END -->
"""A loopback request skips every proxy (owner decision 2026-11-28, batch 2
item 13 = A, todo 953eaead).

THE CLASS. "The URL is loopback" does not say where the socket goes. urllib's
default opener and httpx (``trust_env=True``) send a request for 127.0.0.1
through ``http_proxy`` / ``HTTP_PROXY`` when one is set, unless ``no_proxy``
names it (measured for urllib on Python 3.12.12, review e6f692e9). A proxy may
forward the body — a prompt, okuro's state — to another computer, while every
check okuro made on the URL passed. ``bridge.local_only`` closed this for the
``local-only`` capability alone; six other loopback clients stayed open.

THE RULE. A request whose URL names this computer (``localhost``, 127.0.0.0/8,
``::1``) is opened with no proxy at all. Every other request is untouched, so a
proxy set for the internet still applies to the internet.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
import urllib.request
from typing import Any

#: An opener with no proxy handler entries: it never consults a proxy env var.
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ip_loopback(host: str) -> bool | None:
    """True/False for an IP literal (IPv4-mapped IPv6 judged by its IPv4), None for a name."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def is_loopback(endpoint: Any) -> bool:
    """True when ``endpoint`` names THIS computer — the one predicate okuro decides it with.

    ``endpoint`` is a URL, a ``host[:port]``, a bare or bracketed IP (an IPv6
    zone id is ignored), bytes, or a urllib Request. This computer is
    ``localhost``, 127.0.0.0/8, ``::1`` and an IPv4-mapped 127.x; case and a
    trailing dot do not matter. Nothing else is: an empty value, ``0.0.0.0``
    (a listen address, not a destination — a caller that wants it adds it),
    and a NAME that merely starts with ``127.``.

    WHY ONE (todo 0eb63cc4). Twelve hand-written copies drifted: one took
    IPv4-mapped addresses, one only three exact strings, one any host starting
    with ``127.`` — so ``keyring.scope`` let a secret go to
    ``127.attacker.example``. Every other predicate now delegates here, and
    tests/net/test_loopback_predicate.py counts them.
    """
    if isinstance(endpoint, urllib.request.Request):
        endpoint = endpoint.full_url
    if isinstance(endpoint, (bytes, bytearray)):
        endpoint = bytes(endpoint).decode("ascii", "replace")
    raw = str(endpoint or "").strip()
    if not raw:
        return False
    bare = raw.strip("[]").split("%", 1)[0].lower().rstrip(".")
    verdict = _ip_loopback(bare)
    if verdict is not None:
        return verdict
    try:
        host = urllib.parse.urlsplit(raw if "//" in raw else f"//{raw}").hostname or ""
    except ValueError:
        return False
    host = host.split("%", 1)[0].lower().rstrip(".")
    if host == "localhost":
        return True
    return bool(_ip_loopback(host))


def is_loopback_url(url: Any) -> bool:
    """True when ``url`` (a URL, a bare host, or a urllib Request) names this computer."""
    return is_loopback(url)


def _proxied(req) -> bool:
    """Would urllib's default opener send ``req`` through a proxy env var right now?"""
    import urllib.parse

    parts = urllib.parse.urlsplit(req.full_url if isinstance(req, urllib.request.Request) else str(req))
    if not urllib.request.getproxies().get(parts.scheme):
        return False
    return not urllib.request.proxy_bypass(parts.hostname or "")


def urlopen(req, timeout):
    """``urllib.request.urlopen`` — straight to the host when ``req`` names this computer AND a proxy env var would
    otherwise carry it. With no proxy set this IS ``urllib.request.urlopen``, the default opener and everything
    layered on it (a ``no_proxy`` that already names the host included)."""
    if is_loopback_url(req) and _proxied(req):
        return _DIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def httpx_options(url: Any) -> dict:
    """Keyword arguments for an httpx client or request to ``url``: ``trust_env=False`` for a loopback URL, so no
    proxy env var carries it; nothing otherwise."""
    return {"trust_env": False} if is_loopback_url(url) else {}


__all__ = ["httpx_options", "is_loopback", "is_loopback_url", "urlopen"]
