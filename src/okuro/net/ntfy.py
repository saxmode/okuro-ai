# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ONE way okuro posts to an ntfy server: plain-text POST with a
#          Title header and, when the keyring holds `ntfy-publisher-token`,
#          `Authorization: Bearer <token>`. No token → anonymous post plus one
#          warning per process, so a missing secret never silences an alert.
# index:
#   KEYRING_NAME / def publisher_token   (keyring read; found token cached, missing one warned once)
#   def publish                       (POST → HTTP status, 0 on transport error)
# AGENT_HEADER_END -->
"""ntfy publishing for every okuro notifier (GPU owner, Docker GPU gate)."""

from __future__ import annotations

import logging
import urllib.error
import urllib.request
from typing import Callable, Optional

log = logging.getLogger("okuro.net.ntfy")

KEYRING_NAME = "ntfy-publisher-token"

_cache: dict = {}


def _keyring_get(name: str) -> Optional[str]:
    from okuro.keyring.storage import KeyringStorage

    return KeyringStorage().get_key(name)


def _header(text: str) -> str:
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        import base64

        return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def publisher_token(*, get: Optional[Callable[[str], Optional[str]]] = None) -> Optional[str]:
    """The ntfy publisher token from okuro's keyring, or None. A found token is
    kept for the process; a missing one is looked up again on the next post
    (stored later = used without a restart) but warned about only once."""
    if _cache.get("token"):
        return _cache["token"]
    try:
        token = (get or _keyring_get)(KEYRING_NAME) or None
    except Exception as exc:  # noqa: BLE001 — a locked keyring must not stop an alert
        log.debug("keyring read for %s failed: %s", KEYRING_NAME, exc)
        token = None
    if token:
        _cache["token"] = token
    elif not _cache.get("warned"):
        _cache["warned"] = True
        log.warning("ntfy: keyring has no %r — posting anonymously (store it with "
                    "`okuro keys set %s`)", KEYRING_NAME, KEYRING_NAME)
    return token


def publish(url: str, body: str, title: str = "", *, timeout: float = 5.0,
            token: Optional[str] = None, priority: Optional[int] = None,
            tags: str = "") -> int:
    """POST ``body`` to ``url`` (``<server>/<topic>``). Returns the HTTP
    status, or 0 when the server could not be reached. Callers outside
    ``okuro.notify`` are refused by tests/notify/test_lint.py."""
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    if title:
        # RFC 2047 keeps non-ASCII (ä, —, →) readable instead of "?"
        headers["Title"] = _header(title)
    if priority:
        headers["Priority"] = str(int(priority))
    if tags:
        headers["Tags"] = tags
    token = token if token is not None else publisher_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body.encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            log.warning("ntfy refused the post to %s (%s) — check %r", url, exc.code, KEYRING_NAME)
        return int(exc.code)
    except (urllib.error.URLError, OSError, ValueError):
        return 0


__all__ = ["KEYRING_NAME", "publish", "publisher_token"]
