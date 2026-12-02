# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Charter proposals API — the owner's approval of a project charter.
#   GET lists the texts waiting on him; POST records his answer. The ONLY
#   caller of okuro.sense.charter_proposals.decide: no CLI verb or MCP tool
#   approves a charter.
# index: router | def list_endpoint | def decide_endpoint
# AGENT_HEADER_END -->
"""Charter proposals — what the Projects page shows and what its buttons post.

An agent's set_project_charter call files a proposal (migration 289); the
charter goes live only when the owner approves it here. The approval is
posted with the ``body_sha`` the page showed, so it covers exactly the text
he read. A text that changed meanwhile is a new proposal, and the old sha is
refused (409). Same shape as role_releases_api.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/charter-proposals", tags=["projects"])

#: Who the ledger records as deciding — the page is his.
ACTOR = "owner (projects page)"


@router.get("")
def list_endpoint() -> dict:
    """Every charter text waiting on the owner, with the live charter and a diff."""
    from okuro.sense import charter_proposals

    try:
        rows = charter_proposals.pending()
    except Exception as exc:  # a ledger read must never 500 the projects page
        logger.exception("charter proposal list failed")
        raise HTTPException(500, f"charter proposal list failed: {exc}") from exc
    return {"pending": rows, "count": len(rows)}


class Decision(BaseModel):
    project: str
    body_sha: str
    approve: bool
    note: str = ""


@router.post("/decide")
def decide_endpoint(payload: Decision) -> dict:
    """Approve the text (it becomes the live charter) or decline it. 409 when
    that text is not waiting (never proposed, already decided, or replaced)."""
    from okuro.sense import charter_proposals

    try:
        return charter_proposals.decide(payload.project, payload.body_sha,
                                        approve=payload.approve, actor=ACTOR,
                                        note=payload.note)
    except charter_proposals.ProposalRefused as exc:
        raise HTTPException(409, str(exc)) from exc
