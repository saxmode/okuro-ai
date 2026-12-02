# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The budget panel's API (WORK › BRIDGE) — the subscription windows
#          of every cloud CLI the user is logged in to, and their history.
#          Reads okuro.bridge.quota; the daemon task provider-quota fills it.
# index:
#   router: GET /api/quota/now · GET /api/quota/history
# AGENT_HEADER_END -->
"""Provider budget API."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/quota", tags=["quota"])

HISTORY_HOURS_MAX = 90 * 24


@router.get("/now")
def api_quota_now(refresh: bool = False):
    """Last reading per provider (<= 5 min old) with forecasts; ``refresh``
    polls the providers first."""
    from okuro.bridge import quota

    return quota.snapshot(refresh=refresh)


@router.get("/history")
def api_quota_history(hours: float = 168, provider: Optional[str] = None):
    """Usage series per provider window, oldest first."""
    from okuro.bridge import quota

    if not 0 < hours <= HISTORY_HOURS_MAX:
        raise HTTPException(400, f"hours must be in (0, {HISTORY_HOURS_MAX}]")
    return quota.history(hours=hours, provider=provider)


__all__ = ["router"]
