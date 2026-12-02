# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Human-queue REST API — GET /api/queue, everything that waits on the
#   owner across every store, live (okuro.sense.human_queue).
# index: imports | router | def queue_route
# AGENT_HEADER_END -->
"""GET /api/queue — the human queue as data, read live.

The inbox carries the same items as ranked rows, refreshed every 30 minutes by
the reducer. This route is the FRESH read: an agent asking "what waits on
the owner right now" or a page that must not lag a just-parked run reads here.
Thin wrapper; all logic lives in :mod:`okuro.sense.human_queue`.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from okuro.sense import human_queue

router = APIRouter(prefix="/api/queue", tags=["queue"])


@router.get("")
def queue_route(
    kind: Optional[str] = Query(None, description="gate | question | ask | model | role | notice | lesson"),
    fresh: bool = Query(False, description="Bypass the 60 s scan cache"),
) -> dict:
    result = human_queue.collect() if fresh else human_queue.collect_cached()
    if kind:
        items = [i for i in result["items"] if i["kind"] == kind]
        return {**result, "items": items, "total": len(items)}
    return result
