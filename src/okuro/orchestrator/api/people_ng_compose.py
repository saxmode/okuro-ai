# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG COMPOSE API (/api/people-ng/compose…) — build contract
#   §4.4 (claim ledger) and §4.5 (compose, specific / general).
# index: models | POST /compose/ledger | POST /compose
# AGENT_HEADER_END -->
"""COMPOSE routes, beside the PEOPLE-NG router (same prefix, same rules).

Thin: peer.profile_v2.compose holds the logic. Both routes call a model, so
both are mutations — localhost-only through the PEOPLE-NG guard — and the
error convention is PEOPLE-NG's: ValueError → 400, LookupError → 404, a
compose whose every render failed at the bridge → 502. Refused and blocked
renders are results (200), each with its receipt.

A separate module so the profile routes (§4.1–4.3, people_ng.py) and these
can land from parallel branches without editing one file.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from okuro.orchestrator.api.people_ng import _call, _guard
from okuro.orchestrator.api.people_owner import level_gate

router = APIRouter(prefix="/api/people-ng", tags=["people-ng"],
                   dependencies=[Depends(level_gate)])


class LedgerIn(BaseModel):
    text: str


class ClaimIn(BaseModel):
    id: str
    text: str
    tier: Literal["must", "may_demote"]
    kind: Optional[str] = None
    source: Optional[str] = None


class ConfirmedLedger(BaseModel):
    """The /compose/ledger answer, confirmed: bound to its text by
    source_hash (a mismatch or a missing hash is a 400)."""

    source_hash: Optional[str] = None
    claims: list[ClaimIn]


class RecipientIn(BaseModel):
    person_id: str
    channel_id: Optional[str] = None


class ComposeIn(BaseModel):
    text: str
    mode: Literal["specific", "general"]
    recipients: list[RecipientIn] = Field(default_factory=list)
    ledger: Optional[ConfirmedLedger] = None
    context: Optional[str] = None


@router.post("/compose/ledger")
def compose_ledger(body: LedgerIn, request: Request) -> dict:
    """§4.4 — {source_hash, claims:[{id, text, tier, kind, source}], partial, lang}."""
    _guard(request)
    from okuro.peer.profile_v2.compose import ledger_view

    return _call(ledger_view, body.text)


@router.post("/compose")
def compose_route(body: ComposeIn, request: Request) -> dict:
    """§4.5 — one source, n recipients. Every render is a draft: logged as
    ``compose_draft``, never sent and never counted as an interaction."""
    _guard(request)
    from okuro.peer.profile_v2.compose import compose

    out = _call(compose, body.text, body.mode,
                [r.model_dump() for r in body.recipients],
                ledger=body.ledger.model_dump() if body.ledger else None,
                context=body.context)
    # Only an outage is a 502: every render failed at the bridge. A refused
    # or blocked render is a RESULT — the owner keeps every receipt (V2
    # review m8).
    results = out.get("results") or []
    if results and all("render_failed" in (r.get("flags") or []) for r in results):
        raise HTTPException(502, next((r.get("error") for r in results if r.get("error")),
                                      "every render failed"))
    return out
