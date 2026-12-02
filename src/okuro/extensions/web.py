# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The web side of okuro extensions.
#          (1) :class:`IsolationMiddleware` — a request runs in an isolated scope
#          (okuro.extensions.isolation) only when its path is one of PRODUCE's
#          own surfaces (:data:`PRODUCE_PATHS`, okuro's list — an extension
#          cannot widen it) AND an extension's request scope answers an
#          Isolation for it. Chat, memory, the orchestrator and every other
#          path never run isolated. Pure ASGI, innermost: the scope is set in
#          the request's own task, and the threadpool a sync endpoint runs in
#          copies it. A PRODUCE WRITE stamped with the scope the page's state
#          belongs to (isolation.SCOPE_HEADER) runs only in that scope: a stamp
#          naming another one is refused (409, the running scope in the same
#          header) before the route runs — nothing a page read or typed in one
#          scope is ever written in the other (isolation-carryover, 2026-11-01). No
#          stamp = no claim; an extension's own routes are not asked for one.
#          (2) GET /api/extensions/ui — what PRODUCE's page shows for the
#          extensions: header switches, a banner, Made card actions, panels
#          (a header button opening a side panel whose view the extension
#          serves: headings, text, forms, tables, buttons), links under a
#          failure reason that matches an extension's pattern (they open one
#          of its panels), and the scope the page's requests run in. Generic
#          data; every word comes from the extension.
# index:
#   PRODUCE_PATHS / def produce_path / _UNSTAMPED / class IsolationMiddleware
#   def read_only_refused    (409 read_only_normal: a write on normal okuro's row
#                             from inside an isolation — the app's one handler)
#   router  GET /api/extensions/ui · def ui
#           GET /api/extensions/isolations/{name} (installed? open now?)
# AGENT_HEADER_END -->
"""Extensions on the web: the isolation middleware and the UI contributions."""

from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, Request

log = logging.getLogger(__name__)

#: The only paths an extension may run isolated — PRODUCE's own surfaces.
PRODUCE_PATHS = (
    re.compile(r"^/api/make(?:/|$)"),
    re.compile(r"^/api/made(?:/|$)"),
    # a result's bytes and its small preview (assets/thumbs) — the preview is
    # kept in the files folder of the store that holds the result
    re.compile(r"^/api/assets/media/[^/]+/(?:file|thumb)$"),
    re.compile(r"^/api/models/discoveries(?:/|$)"),
    re.compile(r"^/api/extensions(?:/|$)"),
    re.compile(r"^/api/x/"),                     # an extension's own routes
    # class fix 2026-11-01: list runs and the model shelf ran unisolated while
    # an isolation was unlocked (results in okuro.db, words to the cloud)
    re.compile(r"^/api/prompt-sets(?:/|$)"),
    re.compile(r"^/api/model-shelf(?:/|$)"),
    # isolation-make-seams 2026-11-02: the Abilities tab ran unisolated inside an
    # unlocked isolation and hid its own models. The overview only reads (the
    # ability map, estimates, offers); the rest of /api/abilities stays out —
    # its writes (better offers, settings, removals) keep okuro.db state that
    # an isolation's models must never enter.
    re.compile(r"^/api/abilities/overview$"),
    # golive-by-test 2026-11-19: a go-live confirm names a version by its test
    # and the owner's ratings of its results — the scope's own results. Read only.
    re.compile(r"^/api/recipes/.+/proof$"),
)


def produce_path(path: str) -> bool:
    return any(rx.match(path or "") for rx in PRODUCE_PATHS)


#: PRODUCE paths whose writes are not asked for a scope stamp: an extension's
#: own routes switch the scope (unlock / lock) or move rows between stores —
#: they carry nothing of the page's state, and lock must work after a session
#: already ended.
_UNSTAMPED = (re.compile(r"^/api/x/"), re.compile(r"^/api/extensions(?:/|$)"))
_WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _stamp(scope) -> "str | None":
    from okuro.extensions.isolation import SCOPE_HEADER

    want = SCOPE_HEADER.encode("latin-1")
    for k, v in scope.get("headers") or []:
        if k.lower() == want:
            return v.decode("latin-1").strip() or None
    return None


def _named(name: str) -> str:
    from okuro.extensions.isolation import UNSCOPED

    return "normal okuro" if name == UNSCOPED else f"“{name}”"


async def _refuse_stale(send, stamped: str, actual: str) -> None:
    from okuro.extensions.isolation import SCOPE_HEADER

    body = json.dumps({"detail": {
        "error": (f"This page was showing {_named(stamped)}, but okuro now answers "
                  f"{_named(actual)} — so this change was refused. Nothing was saved or made."),
        "scope": actual}}).encode("utf-8")
    await send({"type": "http.response.start", "status": 409, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("latin-1")),
        (b"cache-control", b"no-store"),
        (SCOPE_HEADER.encode("latin-1"), actual.encode("utf-8")),
    ]})
    await send({"type": "http.response.body", "body": body})


def _would_isolate(extensions, scope, Isolation) -> "str | None":
    for fn in extensions.request_scopes():
        try:
            got = fn(scope)
        except Exception:  # noqa: BLE001 — a failing extension isolates nothing
            continue
        if isinstance(got, Isolation):
            return got.name
    return None


class IsolationMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        from okuro import extensions
        from okuro.extensions.isolation import Isolation, denied_scope, entered

        if not produce_path(scope.get("path") or ""):
            # A request an extension WOULD isolate on a path that cannot run
            # isolated: its Make and GPU jobs refuse (isolation.refuse_if_denied)
            # instead of running outside the isolation — fail closed.
            name = _would_isolate(extensions, scope, Isolation)
            if name is None:
                return await self.app(scope, receive, send)
            with denied_scope(name):
                return await self.app(scope, receive, send)

        iso = None
        for fn in extensions.request_scopes():
            try:
                got = fn(scope)
            except Exception as exc:  # noqa: BLE001 — a failing extension isolates nothing
                log.warning("extensions: a request scope failed (%s)", type(exc).__name__)
                continue
            if isinstance(got, Isolation):
                iso = got
                break
        stamped = _stamp(scope)
        if (stamped and scope.get("method") in _WRITES
                and not any(rx.match(scope.get("path") or "") for rx in _UNSTAMPED)):
            from okuro.extensions.isolation import UNSCOPED

            actual = iso.name if iso is not None else UNSCOPED
            if stamped != actual:
                # the page's state belongs to another scope: refused, never written here
                return await _refuse_stale(send, stamped, actual)
        if iso is None:
            return await self.app(scope, receive, send)
        with entered(iso):
            return await self.app(scope, receive, send)


def read_only_refused(request: Request, exc):
    """The ONE answer to a write from inside an isolation on normal okuro's row
    (isolation.ReadOnlyNormal), whichever route hit it: 409 ``{detail: {code:
    read_only_normal, error, ids}}`` — the shape of every PRODUCE 409 with a
    code. Registered on the API app (orchestrator/api/main.py)."""
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, headers={"cache-control": "no-store"}, content={"detail": {
        "code": getattr(exc, "code", "read_only_normal"), "error": str(exc),
        "ids": list(getattr(exc, "ids", []) or [])}})


router = APIRouter(prefix="/api/extensions", tags=["extensions"])


#: The keys of a panel and of a reason link an extension must give.
_PANEL_KEYS = ("id", "label", "path")
_LINK_KEYS = ("id", "match", "label", "panel")


def _complete(items, keys: tuple) -> list:
    """The entries that carry every key in ``keys`` (an extension's
    half-formed entry is dropped, never shown broken)."""
    return [x for x in (items or []) if isinstance(x, dict) and all(x.get(k) for k in keys)]


def ui(request: Request) -> dict:
    """``{switches: [...], banner: {...} | None, item_actions: [...],
    panels: [...], reason_links: [...], hidden_label: str | None, scope: str}``
    — the extensions' contributions, merged; a failing one adds nothing.

    ``panels``: ``{id, label, path[, title]}`` — a header button that opens a
    side panel showing the view the extension answers at GET ``path`` (a
    PRODUCE path: its own routes, ``/api/x/...``). ``reason_links``: ``{id,
    match, label, panel[, label_many, param]}`` — under a failure reason
    whose text matches ``match`` (a regular expression; its first group is
    the value), a link that opens panel ``panel`` with ``?{param}=`` the
    values of the reasons it stands under. ``scope``: the scope this request
    ran in (isolation.scope_name) — what the page stamps its writes with."""
    from okuro import extensions
    from okuro.extensions.isolation import active, scope_name

    out: dict = {"switches": [], "banner": None, "item_actions": [], "panels": [],
                 "reason_links": [], "hidden_label": None, "scope": scope_name()}
    for fn in extensions.ui_sources():
        try:
            part = fn(request, active()) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("extensions: a UI source failed (%s)", type(exc).__name__)
            continue
        out["switches"] += list(part.get("switches") or [])
        out["item_actions"] += list(part.get("item_actions") or [])
        out["panels"] += _complete(part.get("panels"), _PANEL_KEYS)
        out["reason_links"] += _complete(part.get("reason_links"), _LINK_KEYS)
        if part.get("banner") and out["banner"] is None:
            out["banner"] = part["banner"]
        if part.get("hidden_label") and out["hidden_label"] is None:
            # the word for rows okuro hides elsewhere, where they are listed
            out["hidden_label"] = str(part["hidden_label"])
    return out


@router.get("/ui")
def extensions_ui(request: Request) -> dict:
    return ui(request)


@router.get("/isolations/{name}")
def extensions_isolation(name: str) -> dict:
    """``{name, installed, open}`` — may work run inside the isolation ``name``
    NOW (Isolation.open: an extension may say it is locked)? Asked by a job
    started inside it (jobs/work), another process: it waits while closed.
    Names and booleans only."""
    from okuro import extensions

    iso = extensions.isolation_named(name)
    return {"name": name, "installed": iso is not None,
            "open": bool(iso is not None and iso.open())}


__all__ = ["IsolationMiddleware", "PRODUCE_PATHS", "produce_path", "read_only_refused", "router", "ui"]
