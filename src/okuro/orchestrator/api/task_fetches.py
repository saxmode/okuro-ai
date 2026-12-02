# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: POST /api/tasks/{task_id}/fetches — the HTTP door to the task-scoped
#   evidence store. Fetches a URL server-side through the SSRF guard and stores
#   the body against the calling task/subtask, so the reviewer can later refuse
#   a citation to a page this task never opened.
# index:
#   router
#   def _require_localhost_tf
#   class TaskFetchRequest
#   def create_task_fetch
# AGENT_HEADER_END -->
"""The task's side of the evidence store.

``POST /api/roles/knowledge-fetch`` already existed for the daily role-refresh
sweep: hand the server a URL, the server does the HTTP, and what lands in the
store is what the wire returned. This route is the same operation for
DISPATCHED WORK — the difference is only what the stored observation is bound
to, a ``task_id``/``subtask_id`` pair (migration 169) rather than a maintenance
``run_id``.

**It is the same function underneath.** Both routes and the ``fetch_record``
MCP verb call :func:`okuro.roles.evidence.fetch_and_record`. That is the point:
a second fetch implementation would be a second SSRF posture, and the weaker of
two guards is the one an agent finds.

**Why the identity may be supplied in the body here, when the MCP verb refuses
to take it.** The MCP verb resolves the caller's identity at the transport
boundary (``resolve_work_identity``), because a subagent's own claim about
which subtask it is would be exactly the kind of self-certification this whole
mechanism removes. This route has no session to resolve: it is localhost-only,
reached by the engine and by hand. So the ids are arguments, and the route is
as trustworthy as loopback access to the machine — which is the same bar every
other write route here sits behind.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

logger = logging.getLogger("okuro.orchestrator.api.task_fetches")

router = APIRouter(prefix="/api/tasks", tags=["task-fetches"])


def _require_localhost_tf(request: Request) -> None:
    """Loopback only. This route makes an outbound request and writes a body
    into the evidence store; neither belongs on the LAN — nor behind a
    same-box reverse proxy, unless the caller is a verified owner."""
    from okuro.keys.proxy_trust import require_local_or_owner

    require_local_or_owner(request, "localhost only")


class TaskFetchRequest(BaseModel):
    url: str = Field(..., description="The page to fetch and store")
    subtask_id: str | None = Field(
        None,
        description=(
            "The subtask this fetch belongs to. Omit to bind the fetch to the "
            "task as a whole — the reviewer's task-wide lookup will still see "
            "it, a subtask-narrowed lookup will not."
        ),
    )
    name: str | None = Field(
        None, description="Optional human label for the auto-registered source"
    )


@router.post("/{task_id}/fetches")
def create_task_fetch(task_id: str, payload: TaskFetchRequest, request: Request):
    """Fetch a page server-side and store its body against this task.

    The stored body is what makes a citation in this task's deliverables
    checkable: the reviewer's ``quote_verification`` check asks whether each
    quoted sentence appears in a body THIS task stored for THAT url, and a
    quote with no stored body behind it is a finding.

    The task id is NOT validated against the task store. A fetch stored under
    an id that names no task is inert — nothing will ever cite it — and a
    lookup here would couple the evidence store to the orchestrator's on-disk
    task directory for no gain.
    """
    _require_localhost_tf(request)

    from okuro.db import get_db
    from okuro.roles.evidence import (
        FetchNotStored, fetch_and_record, task_run_id,
    )
    from okuro.roles.safe_fetch import UnsafeURL

    task_id = (task_id or "").strip()
    if not task_id:
        raise HTTPException(status_code=400, detail="task_id is required")
    url = (payload.url or "").strip()
    subtask_id = (payload.subtask_id or "").strip() or None

    try:
        return fetch_and_record(
            get_db(),
            url=url,
            run_id=task_run_id(task_id, subtask_id),
            name=payload.name,
            task_id=task_id,
            subtask_id=subtask_id,
        )
    except UnsafeURL as exc:
        logger.warning("task-fetch REFUSED %s: %s", url, exc.detail)
        raise HTTPException(
            status_code=400, detail=f"refused ({exc.reason}): {exc.detail}"
        ) from exc
    except FetchNotStored as exc:
        logger.warning("task-fetch of %s stored nothing: %s", url, exc.detail)
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
