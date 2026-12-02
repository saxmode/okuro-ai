# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Scoped per-tool tokens — okuro issues one revocable token per tool
#          and scope (GPU lease / ComfyUI / text inference) so no other tool
#          ever holds okuro's master API token. Only a SHA-256 of each token
#          is stored. A reverse proxy asks okuro to verify a request
#          (forward_auth → /auth/verify?scope=...); a browser answers the
#          Basic prompt with the token as password, so ComfyUI's UI works.
# index:
#   SCOPES / class TokenStore (issue / verify / revoke / list / touch)
#   def token_from_headers        (Bearer · Basic password · cookie)
#   async def verify_endpoint     (Starlette handler for forward_auth)
#   def caddy_snippet             (forward_auth config text, never applied here)
# AGENT_HEADER_END -->
"""Scoped per-tool tokens.

Rules this module enforces:

- a token carries one or more scopes from :data:`SCOPES` and belongs to one
  named tool; it verifies ONLY for its scopes;
- the value is shown once at issue (optionally stored in the keyring under
  ``okuro/tokens/<tool>`` so the tool reads it from there); the store keeps
  ``sha256(token)`` and an 8-char prefix for display;
- revocation is immediate (the next verify fails);
- okuro's master API token is never accepted here — it is not a tool token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional

GPU_LEASE, COMFYUI, INFERENCE = "gpu.lease", "comfyui", "inference"
SCOPES = (GPU_LEASE, COMFYUI, INFERENCE)
TOKEN_PREFIX = "okt_"
COOKIE = "okuro_token"
KEYRING_PREFIX = "okuro/tokens/"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scoped_tokens (
    id           TEXT PRIMARY KEY,
    tool         TEXT NOT NULL,
    scopes       TEXT NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    revoked_at   REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0
);
"""


def _default_db() -> Path:
    env = os.environ.get("OKURO_SCOPED_TOKENS_DB")
    if env:
        return Path(env)
    from okuro.db.engine import okuro_home

    return okuro_home() / "scoped_tokens.db"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TokenStore:
    def __init__(self, db_path=None, *, clock=time.time):
        self.db_path = Path(db_path) if db_path is not None else _default_db()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        with self._connect() as con:
            con.executescript(_SCHEMA)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def issue(self, tool: str, scopes, *, note: str = "") -> tuple[str, str]:
        """New token for ``tool`` with ``scopes`` → ``(id, token)``. The token
        value is returned once and never stored."""
        tool = str(tool or "").strip()
        if not tool:
            raise ValueError("a token needs a tool name")
        scopes = sorted({str(s).strip() for s in ([scopes] if isinstance(scopes, str) else scopes)})
        bad = [s for s in scopes if s not in SCOPES]
        if bad or not scopes:
            raise ValueError(f"unknown scope(s) {bad or scopes}; known: {', '.join(SCOPES)}")
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        tid = uuid.uuid4().hex[:8]
        with self._connect() as con:
            con.execute("INSERT INTO scoped_tokens (id, tool, scopes, token_hash, prefix, note, "
                        "created_at) VALUES (?,?,?,?,?,?,?)",
                        (tid, tool, ",".join(scopes), _hash(token), token[:8], note, self._clock()))
        return tid, token

    def verify(self, token: Optional[str], scope: str) -> Optional[dict]:
        """The token's row when it is live and carries ``scope``, else None."""
        if not token or scope not in SCOPES:
            return None
        h = _hash(token)
        with self._connect() as con:
            row = con.execute("SELECT * FROM scoped_tokens WHERE token_hash=?", (h,)).fetchone()
            if row is None or not hmac.compare_digest(row["token_hash"], h):
                return None
            if row["revoked_at"] or scope not in row["scopes"].split(","):
                return None
            con.execute("UPDATE scoped_tokens SET last_used_at=? WHERE id=?",
                        (self._clock(), row["id"]))
        return _public(row)

    def revoke(self, token_id: str = "", *, tool: str = "") -> int:
        """Revoke by id, or every live token of ``tool``. Returns how many."""
        with self._connect() as con:
            if token_id:
                cur = con.execute("UPDATE scoped_tokens SET revoked_at=? WHERE id=? AND revoked_at=0",
                                  (self._clock(), token_id))
            elif tool:
                cur = con.execute("UPDATE scoped_tokens SET revoked_at=? WHERE tool=? AND revoked_at=0",
                                  (self._clock(), tool))
            else:
                raise ValueError("revoke needs a token id or a tool")
            return cur.rowcount

    def list(self, *, include_revoked: bool = False) -> list[dict]:
        q = "SELECT * FROM scoped_tokens"
        if not include_revoked:
            q += " WHERE revoked_at=0"
        with self._connect() as con:
            return [_public(r) for r in con.execute(q + " ORDER BY created_at").fetchall()]


def _public(row) -> dict:
    return {"id": row["id"], "tool": row["tool"], "scopes": row["scopes"].split(","),
            "prefix": row["prefix"], "note": row["note"], "created_at": row["created_at"],
            "revoked": bool(row["revoked_at"]), "last_used_at": row["last_used_at"] or None}


def token_from_headers(headers, cookies: Optional[dict] = None) -> Optional[str]:
    """The presented token: ``Authorization: Bearer <t>``, ``Authorization:
    Basic base64(any-user:<t>)`` (what a browser sends after the prompt), or
    the ``okuro_token`` cookie."""
    auth = (headers.get("authorization") or "").strip()
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip() or None
    if auth[:6].lower() == "basic ":
        try:
            raw = base64.b64decode(auth[6:].strip()).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        _, _, password = raw.partition(":")
        return password or None
    if cookies and cookies.get(COOKIE):
        return cookies[COOKIE]
    return None


def make_verify_endpoint(store: Optional[TokenStore] = None):
    """Starlette handler for a reverse proxy's forward_auth:
    ``GET /auth/verify?scope=comfyui`` → 200 (tool token with that scope) or
    401 with a Basic challenge, so a browser asks for the token once."""
    from starlette.responses import JSONResponse

    holder = {"store": store}

    async def verify_endpoint(request):
        scope = request.query_params.get("scope", "")
        st = holder["store"] or TokenStore()
        holder["store"] = st
        if scope not in SCOPES:
            return JSONResponse({"ok": False, "error": f"unknown scope {scope!r}"}, status_code=400)
        row = st.verify(token_from_headers(request.headers, request.cookies), scope)
        if row is None:
            return JSONResponse({"ok": False, "error": "token missing, revoked or without this scope"},
                                status_code=401,
                                headers={"WWW-Authenticate": f'Basic realm="okuro {scope}", charset="UTF-8"'})
        return JSONResponse({"ok": True, "tool": row["tool"], "scope": scope},
                            headers={"X-Okuro-Tool": row["tool"]})

    return verify_endpoint


def caddy_snippet(host_matchers: dict[str, tuple[str, str]], verify_at: str) -> str:
    """forward_auth config text for Caddy — PRINTED for the owner to apply,
    never written by okuro. ``host_matchers``: ``{matcher: (scope, upstream)}``."""
    blocks = []
    for matcher, (scope, upstream) in host_matchers.items():
        blocks.append(
            f"handle @{matcher} {{\n"
            f"    forward_auth {verify_at} {{\n"
            f"        uri /auth/verify?scope={scope}\n"
            f"        copy_headers X-Okuro-Tool\n"
            # a WebSocket request's Upgrade headers must not reach the verify
            # call (it would be taken for a handshake → 403); the proxied
            # request itself still upgrades (ComfyUI's /ws, measured 101)
            f"        header_up -Connection\n"
            f"        header_up -Upgrade\n"
            f"    }}\n"
            f"    reverse_proxy {upstream}\n"
            f"}}")
    return "\n".join(blocks)


def store_in_keyring(tool: str, token: str) -> str:
    """Put a tool's token in okuro's keyring (the tool reads it from there)."""
    from okuro.keyring.storage import KeyringStorage

    name = KEYRING_PREFIX + tool
    KeyringStorage().add_key(name, token)
    return name


__all__ = ["COMFYUI", "COOKIE", "GPU_LEASE", "INFERENCE", "SCOPES", "TokenStore", "caddy_snippet",
           "make_verify_endpoint", "store_in_keyring", "token_from_headers"]
