# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Role releases API — the owner's release of role text to public.
#   GET lists the texts waiting on him; POST records his answer. The ONLY
#   caller of okuro.roles.release.decide: no CLI verb or MCP tool releases.
# index: router | def list_endpoint | def decide_endpoint
# AGENT_HEADER_END -->
"""Role releases — what the roles page shows and what its buttons post.

A role's text may enter a repo only after the owner released it (owner rule
2026-11-03, okuro.roles.release). The commit guard and the export gate file a
request for every text they refuse; this router serves those requests to the
roles page and takes the owner's answer back.

The release is posted with the ``body_sha`` the page showed, so it covers
exactly the text the owner read. A text that changed meanwhile is a new
request, and the old sha is refused (409).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/role-releases", tags=["roles"])

#: Who the ledger records as deciding — the page is his.
ACTOR = "owner (roles page)"


@router.get("")
def list_endpoint() -> dict:
    """Every role text waiting on the owner: full text, what changed since the
    role's last released text, and the words from his private token list it
    carries."""
    from okuro.roles import release

    try:
        rows = release.pending()
    except Exception as exc:  # a ledger read must never 500 the roles page
        logger.exception("role release list failed")
        raise HTTPException(500, f"role release list failed: {exc}") from exc
    return {"pending": rows, "count": len(rows)}


class Decision(BaseModel):
    role_id: str
    body_sha: str
    release: bool
    note: str = ""


@router.post("/decide")
def decide_endpoint(payload: Decision) -> dict:
    """Release the text to public, or keep it private. 409 when that text is
    not waiting (never asked, already decided, or replaced by a newer text)."""
    from okuro.roles import release

    try:
        return release.decide(release._db(), payload.role_id, payload.body_sha,
                              release=payload.release, actor=ACTOR, note=payload.note)
    except release.ReleaseRefused as exc:
        raise HTTPException(409, str(exc)) from exc
