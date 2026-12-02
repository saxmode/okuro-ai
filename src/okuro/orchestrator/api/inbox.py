# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Inbox REST API — thin read-only wrapper over okuro.sense.inbox (Phase 1).
# index: imports | router | def list_inbox_route | def reduce_inbox_route | def surface_inbox_route
# AGENT_HEADER_END -->
"""Inbox REST API — HTTP surface for the unified inbox overlay (Phase 1).

Thin wrapper over :mod:`okuro.sense.inbox`. All ranking/projection logic
lives in the sense layer; this module only adapts it to HTTP.

Endpoints
---------
GET    /api/inbox            ranked list (default: state='surfaced', limit=50) — a pure read
POST   /api/inbox/impression the showing pane says its items were on screen
POST   /api/inbox/reduce     manual reduce trigger (ops / verification)
POST   /api/inbox/surface    manual surfacing-gate trigger (ops / verification)

Auth: inherits the global ``BearerAuthMiddleware`` — no per-router auth.
"""

from __future__ import annotations

import logging
from typing import Optional

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from okuro.sense import inbox as inbox_svc

logger = logging.getLogger("okuro.orchestrator.api.inbox")

router = APIRouter(prefix="/api/inbox", tags=["inbox"])


class DisposeBody(BaseModel):
    action: str
    snooze_until: Optional[str] = None


@router.get("")
def list_inbox_route(
    state: str = "surfaced",
    kind: Optional[str] = None,
    project: Optional[str] = None,
    limit: int = 50,
) -> dict:
    # A PURE READ. Until 2026-11-20 this logged an impression on every call,
    # so the NOW strip (mounted on every app load), the inbox page's own count
    # query, the shell gates and agent walks all counted as "he opened the
    # inbox". Impressions are now POSTed by the pane that shows the items.
    rows = inbox_svc.inbox_list(state=state, kind=kind, project=project, limit=limit)
    return {"inbox": rows}


_SURFACE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")


class ImpressionBody(BaseModel):
    surface: str
    item_ids: list[str] = Field(default_factory=list, max_length=500)
    state: Optional[str] = None
    kind: Optional[str] = None


@router.post("/impression")
def impression_route(body: ImpressionBody, request: Request) -> dict:
    """The showing pane's statement that these items were on screen.

    Fired once per activation of the pane, never by a read. A request that
    identifies itself as automation (``okuro.sense.attention``) is answered
    and NOT logged, so gates and agent walks cannot count as the owner.
    """
    from okuro.sense.attention import is_automated

    if not _SURFACE.match(body.surface):
        raise HTTPException(status_code=400, detail="surface must be a short slug")
    if is_automated(request.headers):
        return {"logged": False, "reason": "automation"}
    inbox_svc.log_impression(
        [{"id": i} for i in body.item_ids],
        state=body.state, kind=body.kind, surface=body.surface,
    )
    return {"logged": True}


@router.post("/reduce")
def reduce_inbox_route() -> dict:
    """Run one inbox-reduce pass now and return its summary.

    Manual trigger for ops / verification — the daemon runs this every 30m
    and on startup. Read/projection only; preserves user disposition.
    """
    return inbox_svc.reduce_once()


@router.post("/surface")
def surface_inbox_route() -> dict:
    """Run one surfacing-gate pass now and return its summary.

    Manual trigger for ops / verification — the daemon ``inbox-heartbeat``
    runs this every 30m and on startup. Promotes high-value 'new' rows to
    'surfaced'; silent-when-empty, defer-when-busy.
    """
    return inbox_svc.surface_pass()


@router.get("/detail")
def inbox_detail_route(ref_table: str, ref_id: str) -> dict:
    """Resolve an inbox row's source body → markdown for inline expansion.

    Works for any ref_table (todos / thoughts / commitments / signals /
    reminder_suggestions); unknown tables return ``{"body": null}``.
    """
    return inbox_svc.inbox_detail(ref_table, ref_id)


@router.post("/{item_id}/dispose")
def dispose_inbox_route(item_id: str, body: DisposeBody) -> dict:
    """Apply a user disposition (act / defer / dismiss) to one inbox row.

    400 on an invalid action; 404 if no row matches ``item_id``.
    """
    try:
        row = inbox_svc.inbox_dispose(
            item_id, body.action, snooze_until=body.snooze_until
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not row:
        raise HTTPException(status_code=404, detail=f"inbox item {item_id} not found")
    return row
