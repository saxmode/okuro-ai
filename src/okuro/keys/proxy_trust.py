# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A same-box reverse proxy reaches okuro over loopback, so by address
#          it looks local. It is not: it forwards whoever reached IT. This
#          module tells a proxied request from a local one (the proxy's socket
#          UID, or forwarding headers) and grants a proxied request local trust
#          only for an owner identity the proxy verified and okuro was
#          separately configured to accept.
# index:
#   def proxy_uids            (security.proxy_uids + env OKURO_PROXY_UID; never okuro's own UID)
#   def identity_config       (security.proxy_identity: header · logins · loopback)
#   def own_addresses         (this host's interface addresses; bridges/veth excluded)
#   class Origin / def classify  (local · owner · proxied · remote)
#   def request_origin        (classify a Starlette/FastAPI request)
#   def require_local_or_owner (403 unless local or a verified owner)
# AGENT_HEADER_END -->
"""Proxied requests are not local (F1, 2026-10-04).

Measured: with ``OKURO_PROXY_UID`` = Caddy's UID, every request Caddy forwarded
passed the loopback + peer-UID check, so ``GET /api/auth/token`` handed okuro's
global bearer to anyone who could reach Caddy.

Rule:

- a request whose socket a **proxy UID** owns, or which carries forwarding
  headers, is *proxied* — never local, whatever its address;
- a proxied request counts as the **owner** only when the socket is a proven
  proxy AND either the identity header (set by the proxy's auth gate) names a
  configured login, or ``loopback`` is on and the proxy says the original
  client was THIS HOST — loopback or one of its own interface addresses;
- nothing is trusted by default: with no ``security.proxy_identity`` every
  proxied request is refused where loopback is required.

Config (``conventions.security``)::

    security:
      proxy_uids: [997]                  # also env OKURO_PROXY_UID (comma-separated)
      proxy_identity:
        header: Tailscale-Login          # the proxy MUST strip client-sent copies
        logins: [owner@example.com]
        loopback: true                   # X-Forwarded-For = this host (see own_addresses)

THIS HOST IS MORE THAN LOOPBACK (2026-10-04). A browser on the box opening
https://okuro.example.com reaches Caddy at the host's tailnet or LAN
address, so the client Caddy forwards is 100.64.0.1 or 192.0.2.10, not
127.0.0.1. Caddy's owner_gate treats those as local, skips forward_auth and
strips Tailscale-Login — and okuro answered 403 (measured with playwright,
01:54). The owner's own machine is the owner, so ``loopback`` now covers every
address of this host's interfaces, read live. Docker/LXD bridge and veth
interfaces are NOT this host for this purpose: a container's source address
is its own bridge address, and a container is never the owner.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger("okuro.keys.proxy_trust")

FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")
_PROXY_ENV = "OKURO_PROXY_UID"

LOCAL, OWNER, PROXIED, REMOTE = "local", "owner", "proxied", "remote"


def _conv(key: str, default=None, conv: Optional[dict] = None):
    from okuro.keys.local_trust import _conv as conv_get

    return conv_get(key, default, conv)


def proxy_uids(conv: Optional[dict] = None) -> set[int]:
    """UIDs whose sockets are a reverse proxy: ``security.proxy_uids`` plus
    env ``OKURO_PROXY_UID``. okuro's own UID is never one."""
    out: set[int] = set()
    raw = _conv("security.proxy_uids", None, conv)
    for u in (raw if isinstance(raw, (list, tuple)) else ()):
        try:
            out.add(int(u))
        except (TypeError, ValueError):
            pass
    for u in os.environ.get(_PROXY_ENV, "").split(","):
        if u.strip().isdigit():
            out.add(int(u.strip()))
    if hasattr(os, "getuid"):          # Windows: no UIDs, nothing of ours to drop
        out.discard(os.getuid())
    return out


def identity_config(conv: Optional[dict] = None) -> dict:
    """``security.proxy_identity`` normalised: header (lower-case), logins
    (lower-case set), loopback (bool). Empty = trust no proxied request."""
    raw = _conv("security.proxy_identity", None, conv)
    raw = raw if isinstance(raw, dict) else {}
    logins = raw.get("logins") or []
    return {"header": str(raw.get("header") or "").strip().lower(),
            "logins": {str(x).strip().lower() for x in logins if str(x).strip()}
            if isinstance(logins, (list, tuple)) else set(),
            "loopback": raw.get("loopback") is True}


# Interfaces that carry containers or VMs, not this host's own clients. Linux
# marks a bridge with /sys/class/net/<if>/bridge; the names are the fallback
# for veth pairs and non-Linux hosts.
_VIRTUAL_PREFIXES = ("docker", "br-", "veth", "virbr", "lxdbr", "lxcbr", "cni", "flannel",
                     "podman", "vmnet", "bridge")
_OWN_TTL_S = 60.0
_own_cache: tuple[float, frozenset] = (0.0, frozenset())


def _is_virtual(ifname: str) -> bool:
    return ifname.startswith(_VIRTUAL_PREFIXES) or os.path.isdir(f"/sys/class/net/{ifname}/bridge")


def _norm(host: str) -> Optional[ipaddress._BaseAddress]:
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def own_addresses() -> frozenset:
    """Every address of this host's own interfaces — loopback, LAN, tailnet,
    global IPv6 — minus bridge/veth interfaces and link-local. Read from the
    interfaces (cached 60 s: IPv6 privacy addresses rotate), never configured."""
    global _own_cache
    now = time.monotonic()
    if now - _own_cache[0] < _OWN_TTL_S:
        return _own_cache[1]
    import socket

    import psutil

    out = set()
    for ifname, addrs in psutil.net_if_addrs().items():
        if _is_virtual(ifname):
            continue
        for a in addrs:
            if a.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = _norm(a.address)
            if ip is not None and not ip.is_link_local:
                out.add(ip)
    _own_cache = (now, frozenset(out))
    return _own_cache[1]


def is_this_host(host: Optional[str]) -> bool:
    """``host`` is loopback or one of :func:`own_addresses`."""
    from okuro.keys import peer_uid as PU

    if PU.is_loopback(host):
        return True
    ip = _norm(host) if host else None
    return ip is not None and ip in own_addresses()


@dataclass(frozen=True)
class Origin:
    kind: str                     # local · owner · proxied · remote
    via: str = ""                 # why: socket · header · forwarded-loopback · ...
    login: Optional[str] = None
    uid: Optional[int] = None

    @property
    def trusted(self) -> bool:
        return self.kind in (LOCAL, OWNER)


def _last_forwarded(headers: Mapping) -> str:
    # the proxy appends the client it saw; earlier hops are client-supplied
    xff = str(headers.get("x-forwarded-for") or "")
    return xff.split(",")[-1].strip() if xff else ""


def classify(client_host: Optional[str], client_port, server_port, headers: Mapping, *,
             uid_of: Optional[Callable] = None, conv: Optional[dict] = None) -> Origin:
    """Where a request came from. ``headers`` keys must be lower-case."""
    from okuro.keys import peer_uid as PU

    if not PU.is_loopback(client_host):
        return Origin(REMOTE, "address")
    uid = None
    if isinstance(client_port, int) and client_port and isinstance(server_port, int) and server_port:
        uid = (uid_of or PU.peer_uid)(client_host, client_port, server_port)
    forwarded = any(headers.get(h) for h in FORWARD_HEADERS)
    if uid is not None and uid in proxy_uids(conv):
        ident = identity_config(conv)
        login = str(headers.get(ident["header"]) or "").strip().lower() if ident["header"] else ""
        if login and login in ident["logins"]:
            return Origin(OWNER, "header", login, uid)
        if ident["loopback"]:
            fwd = _last_forwarded(headers)
            if PU.is_loopback(fwd):
                return Origin(OWNER, "forwarded-loopback", None, uid)
            if is_this_host(fwd):
                return Origin(OWNER, "forwarded-own-address", None, uid)
        return Origin(PROXIED, "proxy-uid", None, uid)
    if forwarded:
        return Origin(PROXIED, "forward-headers", None, uid)
    return Origin(LOCAL, "socket", None, uid)


def _headers_of(request) -> dict:
    h = getattr(request, "headers", None)
    if not isinstance(h, Mapping):
        return {}
    return {str(k).lower(): v for k, v in h.items()}


def request_origin(request, *, uid_of: Optional[Callable] = None,
                   conv: Optional[dict] = None) -> Origin:
    client = getattr(request, "client", None)
    if client is None:
        return Origin(REMOTE, "no-client")
    scope = getattr(request, "scope", None)
    server = scope.get("server") if isinstance(scope, dict) else None
    server_port = server[1] if isinstance(server, (tuple, list)) and len(server) > 1 else None
    return classify(getattr(client, "host", None), getattr(client, "port", None), server_port,
                    _headers_of(request), uid_of=uid_of, conv=conv)


def require_local_or_owner(request, detail: str = "This endpoint is loopback-only", *,
                           uid_of: Optional[Callable] = None) -> Origin:
    """403 unless the request is local or a proxied request from a verified
    owner. Returns the Origin for callers that need it."""
    from fastapi import HTTPException

    origin = request_origin(request, uid_of=uid_of)
    if origin.trusted:
        return origin
    if origin.kind == PROXIED:
        log.warning("refused proxied request to %s (%s): no verified owner identity",
                    getattr(getattr(request, "url", None), "path", "?"), origin.via)
        raise HTTPException(403, f"{detail} — proxied request without a verified owner identity")
    raise HTTPException(403, detail)


__all__ = ["FORWARD_HEADERS", "LOCAL", "OWNER", "Origin", "PROXIED", "REMOTE", "classify",
           "identity_config", "is_this_host", "own_addresses", "proxy_uids", "request_origin",
           "require_local_or_owner"]
