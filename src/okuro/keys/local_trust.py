# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE rule for every okuro listener that used to grant something
#          because the caller was on loopback: a caller is trusted by the UID
#          that owns its socket (okuro.keys.peer_uid), never by its address;
#          everyone else presents a scoped token. One config key for the
#          trusted UIDs, with a per-surface mapping.
# index:
#   SURFACES / def trusted_uids_for   (security.trusted_uids → per-surface set; legacy keys mapped)
#   class IdentityGuard               (ASGI: open paths · trusted UID · else scoped token · counts)
# AGENT_HEADER_END -->
"""Trust by identity on every loopback listener (K6).

Config — one key, ``conventions.security.trusted_uids``, default empty (only
the UID okuro runs as is trusted)::

    security:
      trusted_uids: [1001]                 # a list: every surface
      # or per surface ("*" = every surface):
      trusted_uids: {"*": [], gaso: [1001], orchestrator: [997]}

Mapped legacy sources, kept so nothing configured today changes meaning:

=============  =====================================  ==========================
surface        listener                               also read
=============  =====================================  ==========================
serving        GPU owner's OpenAI door (gpu.serving)   ``gpu.serving.trusted_uids``
gateway        okuro-daemon's local model gateway      —
gpu_api        GPU owner's native lease API (GETs)     —
gaso           GPU owner's GASO-protocol stand-in       —
embed          okuro-embed                             —
orchestrator   /api/auth/token (+ rotate)              —
=============  =====================================  ==========================

A trusted UID is never a widening on a surface that demanded a token before
(the native API's POST/DELETE still need one); it replaces "any local
process" where loopback alone used to be enough.

A reverse proxy's UID (``security.proxy_uids`` / env ``OKURO_PROXY_UID``,
okuro.keys.proxy_trust) is never trusted on any surface: the proxy forwards
whoever reached it. ``OKURO_PROXY_UID`` used to be the orchestrator's trusted
list — that made every proxied request local (measured 2026-10-04).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.keys.local_trust")

SURFACES = ("serving", "gateway", "gpu_api", "gaso", "embed", "orchestrator")


def _conv(key: str, default=None, conv: Optional[dict] = None):
    try:
        from okuro.inference.gpu_governor import _conv as conv_get
    except Exception:  # noqa: BLE001 — no config reader: defaults
        return default
    try:
        return conv_get(key, default, conv)
    except Exception:  # noqa: BLE001 — unreadable config: defaults
        return default


def trusted_uids_for(surface: str, conv: Optional[dict] = None) -> set[int]:
    """The UIDs trusted on ``surface``: okuro's own, ``security.trusted_uids``
    (a list for every surface, or ``{surface|"*": [...]}``) and the surface's
    legacy source (see the module table) — minus every reverse-proxy UID."""
    from okuro.keys.peer_uid import allowed_uids

    extra: list = []
    raw = _conv("security.trusted_uids", None, conv)
    if isinstance(raw, (list, tuple)):
        extra += list(raw)
    elif isinstance(raw, dict):
        extra += list(raw.get("*") or []) + list(raw.get(surface) or [])
    if surface == "serving":
        extra += list(_conv("gpu.serving.trusted_uids", None, conv) or [])
    from okuro.keys.proxy_trust import proxy_uids

    return allowed_uids(extra) - proxy_uids(conv)


class IdentityGuard:
    """ASGI middleware: who may use a listener without a token.

    - ``open_paths`` (``/health``) answer anyone;
    - a loopback peer whose socket a trusted UID owns passes;
    - everyone else — another local user, a local reverse proxy, the
      network, a lookup that found nothing — needs a scoped token with
      ``scope`` (401 otherwise);
    - ``methods``: only these HTTP methods are guarded here (None = all);
      the app enforces its own rule for the rest (the native lease API keeps
      its token on every POST/DELETE);
    - counts requests in flight (a restart gate reads ``in_flight``).
    """

    def __init__(self, app, *, surface: str, tokens=None, scope: Optional[str] = None,
                 trusted_uids: Optional[Iterable] = None, uid_of: Optional[Callable] = None,
                 open_paths: Iterable[str] = ("/health",), methods: Optional[Iterable[str]] = None,
                 conv: Optional[dict] = None):
        from okuro.keys.peer_uid import allowed_uids, peer_uid
        from okuro.keys.scoped_tokens import INFERENCE

        self.app = app
        self.surface = surface
        self.scope = scope or INFERENCE
        self._tokens = tokens
        self.trusted_uids = (trusted_uids_for(surface, conv) if trusted_uids is None
                             else allowed_uids(trusted_uids))
        self._uid_of = uid_of or peer_uid
        self.open_paths = tuple(open_paths)
        self.methods = None if methods is None else {m.upper() for m in methods}
        self.in_flight = 0
        self.served = 0
        self.refused = 0
        #: loopback peers that were NOT a trusted user (served only with a token)
        self.untrusted_local = 0

    @property
    def tokens(self):
        if self._tokens is None:
            from okuro.keys.scoped_tokens import TokenStore

            self._tokens = TokenStore()
        return self._tokens

    async def trusted(self, scope) -> bool:
        """A loopback peer run by a trusted user (by its socket's UID). A
        forwarded client (port 0 after a proxy-header rewrite) is never
        trusted: there is no socket to prove it."""
        from okuro.keys.peer_uid import is_loopback

        client = scope.get("client") or (None, None)
        server = scope.get("server") or (None, None)
        if not is_loopback(client[0]) or not client[1] or not server or not server[1]:
            return False
        uid = await asyncio.to_thread(self._uid_of, client[0], int(client[1]), int(server[1]))
        if uid is not None and uid in self.trusted_uids:
            return True
        self.untrusted_local += 1
        log.info("%s: loopback peer %s:%s runs as uid %s (not trusted) — token required",
                 self.surface, client[0], client[1], uid)
        return False

    def _guarded(self, scope) -> bool:
        if scope.get("path") in self.open_paths:
            return False
        return self.methods is None or str(scope.get("method") or "").upper() in self.methods

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if self._guarded(scope) and not await self.trusted(scope):
            from okuro.keys.scoped_tokens import token_from_headers

            headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                       for k, v in scope.get("headers") or []}
            who = await asyncio.to_thread(self.tokens.verify, token_from_headers(headers), self.scope)
            if who is None:
                self.refused += 1
                return await self._deny(send)
        self.in_flight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.in_flight -= 1
            self.served += 1

    def _deny_body(self) -> dict:
        return {"error": f"okuro {self.surface}: this caller is not a trusted local user — a "
                         f"scoped token with the {self.scope!r} scope is required (Authorization: "
                         f"Bearer <token>; `okuro tokens issue --tool <name> --scope {self.scope}`)"}

    async def _deny(self, send):
        body = json.dumps(self._deny_body()).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", f'Bearer realm="okuro {self.scope}"'.encode())]})
        await send({"type": "http.response.body", "body": body})


__all__ = ["IdentityGuard", "SURFACES", "trusted_uids_for"]
