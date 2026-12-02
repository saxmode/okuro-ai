# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: An upload that arrives EMPTY is said as what it is, for every
#   upload route at once (Make image upload 422, 2026-11-15). WebKit (Safari
#   26.5-26.7, every iPad/iPhone browser) can send a multipart POST with
#   Content-Length: 0 — WebKit bugs 319985 / 319396. FastAPI then answered
#   "file: Field required" (422) and the task routes "description is
#   required" (400): a framework sentence about a field the page DID send,
#   and nothing in the log to tell the two apart. EmptyUploadMiddleware
#   answers an empty multipart write with one plain 400 and logs it;
#   multipart_validation_logged logs every other multipart 422 (path, the
#   field NAMES received, size, browser) and answers as FastAPI does.
# index: EMPTY_UPLOAD_MESSAGE | def is_empty_multipart | class EmptyUploadMiddleware
#   | async def multipart_validation_logged
# AGENT_HEADER_END -->
"""Empty and malformed uploads, said plainly and logged (one seam for all routes)."""

from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)

#: What the owner reads when the browser sent the upload without its bytes.
EMPTY_UPLOAD_MESSAGE = ("The file arrived empty: the browser sent no bytes. "
                        "Reload the page and add the file again.")

_WRITES = frozenset({"POST", "PUT", "PATCH"})


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers") or []}


def is_empty_multipart(method: str, headers: dict[str, str]) -> bool:
    """A multipart write that carries no body: Content-Length 0, or neither a
    length nor a chunked body. Header-only — the stream is never read."""
    if method not in _WRITES:
        return False
    if not headers.get("content-type", "").lower().startswith("multipart/form-data"):
        return False
    length = headers.get("content-length")
    if length is not None:
        return length.strip() == "0"
    return "transfer-encoding" not in headers


class EmptyUploadMiddleware:
    """Pure ASGI: an empty multipart write under /api/ is answered 400 before
    any route parses it (so no route can mistake it for a missing field)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not (scope.get("path") or "").startswith("/api/"):
            return await self.app(scope, receive, send)
        headers = _headers(scope)
        if not is_empty_multipart(scope.get("method") or "", headers):
            return await self.app(scope, receive, send)
        log.warning("upload arrived empty: %s %s (content-length=%s, user-agent=%s)",
                    scope.get("method"), scope.get("path"), headers.get("content-length"),
                    headers.get("user-agent", "?"))
        from okuro.notify.vocab import plain

        body = json.dumps({"detail": {
            "message": plain(EMPTY_UPLOAD_MESSAGE),
            "details": "multipart/form-data request with an empty body (content-length: "
                       f"{headers.get('content-length', 'none')})",
        }}).encode("utf-8")
        await send({"type": "http.response.start", "status": 400, "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("latin-1")),
            (b"cache-control", b"no-store"),
        ]})
        await send({"type": "http.response.body", "body": body})


async def multipart_validation_logged(request, exc):
    """FastAPI's own 422, plus one log line when the request was multipart —
    the field NAMES it carried (never a value), its size and the browser, so a
    page/route field drift is told apart from a browser that sent nothing."""
    from fastapi.exception_handlers import request_validation_exception_handler

    ctype = request.headers.get("content-type", "")
    if ctype.lower().startswith("multipart/form-data"):
        body = getattr(exc, "body", None)
        names = sorted(body.keys()) if hasattr(body, "keys") else []
        missing = [".".join(str(p) for p in e.get("loc", ())[1:])
                   for e in exc.errors() if e.get("type") == "missing"]
        log.warning("upload refused (422): %s %s missing=%s received=%s "
                    "content-length=%s user-agent=%s", request.method, request.url.path,
                    missing, names, request.headers.get("content-length"),
                    request.headers.get("user-agent", "?"))
    return await request_validation_exception_handler(request, exc)


__all__ = ["EMPTY_UPLOAD_MESSAGE", "EmptyUploadMiddleware", "is_empty_multipart",
           "multipart_validation_logged"]
