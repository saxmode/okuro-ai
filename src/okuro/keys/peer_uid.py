# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Who is on the other end of a loopback TCP connection — by the UID
#          that owns the peer's socket, not by its address. Shared by every
#          okuro surface that trusts a local caller: the orchestrator's token
#          endpoint (NF-4) and the GPU owner's serving door (K6).
# index:
#   def peer_uid            (/proc/net/tcp + tcp6: the peer socket's owner UID)
#   def allowed_uids        (this process's UID + configured / OKURO_PROXY_UID-style extras)
#   def is_loopback         (address check, IPv4-mapped included)
# AGENT_HEADER_END -->
"""Peer identity for loopback TCP.

An address says nothing about WHO connects: any local process — and any local
reverse proxy forwarding the LAN, e.g. one running as its own system user —
reaches 127.0.0.1. ``SO_PEERCRED`` answers only for unix sockets (measured
2026-10-02: on a TCP socket it returns pid 0, uid -1). The kernel's TCP tables
do answer, unprivileged: ``/proc/net/tcp`` and ``/proc/net/tcp6`` list every
socket with its owner UID (column 8). The peer's socket is the row whose LOCAL
address is the peer's address and whose REMOTE address is ours.

A lookup that finds nothing (the peer closed in between, no /proc) returns
None; callers decide — the trust checks built on it treat None as "not
proven", i.e. not trusted.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Iterable, Optional

_ESTABLISHED = "01"


def is_loopback(host: Optional[str]) -> bool:
    """The peer is this computer — okuro.net.loopback decides (one predicate, todo 0eb63cc4)."""
    from okuro.net.loopback import is_loopback as _one

    return _one(host)


def _hex_v4(ip: ipaddress.IPv4Address, port: int) -> str:
    # /proc/net/tcp: the address as one little-endian 32-bit word, port big-endian
    return f"{int.from_bytes(ip.packed, 'little'):08X}:{int(port):04X}"


def _hex_v6(ip: ipaddress.IPv6Address, port: int) -> str:
    # /proc/net/tcp6: four 32-bit words, each little-endian
    b = ip.packed
    words = "".join(f"{int.from_bytes(b[i:i + 4], 'little'):08X}" for i in range(0, 16, 4))
    return f"{words}:{int(port):04X}"


def peer_uid(peer_host: str, peer_port: int, our_port: int, *,
             proc_net: str = "/proc/net") -> Optional[int]:
    """The UID owning the peer's end of an ESTABLISHED TCP connection to
    ``our_port``, or None when it cannot be found. IPv4, IPv6 and
    IPv4-mapped IPv6 peers (a dual-stack listener) are all looked up."""
    try:
        peer = ipaddress.ip_address(peer_host)
    except ValueError:
        return None
    candidates: list[tuple[str, str]] = []
    v4 = peer if peer.version == 4 else getattr(peer, "ipv4_mapped", None)
    if v4 is not None:
        candidates.append(("tcp", _hex_v4(v4, peer_port)))
    candidates.append(("tcp6", _hex_v6(peer if peer.version == 6
                                       else ipaddress.IPv6Address(f"::ffff:{peer}"), peer_port)))
    our_tail = f":{int(our_port):04X}"
    for table, peer_hex in candidates:
        try:
            with open(os.path.join(proc_net, table)) as fh:
                next(fh, None)
                for line in fh:
                    parts = line.split()
                    if len(parts) < 8 or parts[3] != _ESTABLISHED:
                        continue
                    # the peer's socket: its local end is the peer address, its
                    # remote end our port (a source port may be reused towards
                    # other destinations, so both sides are matched)
                    if parts[1] == peer_hex and parts[2].endswith(our_tail):
                        try:
                            return int(parts[7])
                        except ValueError:
                            return None
        except OSError:
            continue
    return None


def allowed_uids(extra: Iterable = (), *, env: Optional[str] = None) -> set[int]:
    """This process's UID, plus ``extra`` UIDs, plus the comma-separated UIDs
    in the environment variable ``env`` (when named).

    Windows has no UIDs (and no ``os.getuid``): the set holds only the
    configured ones there, and :func:`peer_uid` — which needs
    ``/proc/net/tcp`` — proves no caller, so every caller shows a token."""
    out = {os.getuid()} if hasattr(os, "getuid") else set()
    for u in extra or ():
        try:
            out.add(int(u))
        except (TypeError, ValueError):
            pass
    raw = os.environ.get(env, "").strip() if env else ""
    for u in raw.split(","):
        if u.strip().isdigit():
            out.add(int(u.strip()))
    return out


__all__ = ["allowed_uids", "is_loopback", "peer_uid"]
