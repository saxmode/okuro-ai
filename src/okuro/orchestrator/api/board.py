# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Board REST API — GET /api/board, one swimlane per project that has a
#   card, five lanes and a done count (okuro.sense.board). Read-only.
# index: imports | router | def board_route
# AGENT_HEADER_END -->
"""GET /api/board — the board section of START · INBOX (okuro-kanban b6).

Thin wrapper; the aggregate and the lane rules live in
:mod:`okuro.sense.board`. Reads only — every verb on a card goes through the
endpoints that already own it (inbox dispose, todo solve, the task page).
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from okuro.sense import board as board_svc

router = APIRouter(prefix="/api/board", tags=["board"])


@router.get("")
def board_route(per_lane: int = Query(board_svc.PER_LANE, ge=1, le=50)) -> dict:
    return board_svc.board(per_lane=per_lane)
