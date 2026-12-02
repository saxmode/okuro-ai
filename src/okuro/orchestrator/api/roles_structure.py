# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: What is left of the roles structure API after S5 — the source
#   registry read and the server-side evidence fetch.
# index:
#   imports
#   router
#   def _require_localhost
#   def _source_rows
#   def structure_sources_endpoint
#   class KnowledgeFetchRequest
#   def knowledge_fetch_endpoint
# AGENT_HEADER_END -->
"""``GET /api/roles/structure-sources`` and ``POST /api/roles/knowledge-fetch``.

**Its own module, registered ahead of the roles router, for the reason
``roles_fit.py`` already documents.** Starlette matches routes in registration
order and ``api/roles.py`` registers ``GET /{role_id}`` partway down its file.
A literal ``/structure-sources`` appended after that is unreachable — every
request lands on the detail route and comes back ``Role 'structure-sources' not
found``. Two literals have already been caught by this trap in that file
(``/maintenance``, ``/fit``); a third module is cheaper than a fourth debugging
session.

**S5 (2026-09-30) removed the structural-maintenance engine this module used to
front.** ``POST /structure-research``, the whole ``/structure-actions`` surface
and the five update-pipeline routes are gone, together with
``roles/actions.py`` and the three ``role_structure_action*`` tables (migration
170). They were a second, hand-rolled orchestrator — dispatch claim, in-flight
scan, state machine, review gate — living beside the real one, and it had been
wedged since 2026-09-21 in a state its own stop could not clear. The replacement
is a normal orchestrator flow definition; until that flow exists the weekly
``structure-watch`` recurring def is disabled. See the plan artifact "S5
dissolve — measured cut list (2026-09-30)".

The two routes that stayed are the two that were never part of that engine: the
registry read has no writer, and the evidence fetch is shared machinery that
``POST /api/tasks/{task_id}/fetches`` and the ``fetch_record`` MCP verb call
through the same function.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

logger = logging.getLogger("okuro.orchestrator.api.roles_structure")

router = APIRouter(prefix="/api/roles", tags=["roles"])

_SOURCE_COLS = (
    "id, name, url, vendor, kind, check_method, anchor_text, "
    "stale_after_months, last_status, last_hash, last_checked_at, enabled"
)


def _require_localhost(request: Request) -> None:
    """Same loopback guard the other role write endpoints use."""
    from okuro.orchestrator.api.main import _require_loopback

    _require_loopback(request)


# ── GET /api/roles/structure-sources ─────────────────────────────────


def _source_rows() -> list[dict]:
    """The registry plus each source's most recent observation.

    The last observation is a separate read rather than a column on the
    source, because ``role_structure_sources`` holds what is TRUE of the
    source and ``source_fetch_runs`` holds what happened on a RUN. Denormalising
    the alarms onto the source row would make "did it alarm" unanswerable for
    any run but the last one.
    """
    from okuro.db import get_db

    db = get_db()
    sources = [
        dict(r)
        for r in db.fetchall(
            f"SELECT {_SOURCE_COLS} FROM role_structure_sources ORDER BY id"
        )
    ]

    latest = {}
    for row in db.fetchall(
        "SELECT r.source_id, r.run_id, r.observed_at, r.http_status, "
        "       r.changed, r.alarms "
        "FROM source_fetch_runs r "
        "JOIN (SELECT source_id, MAX(observed_at) AS newest "
        "      FROM source_fetch_runs GROUP BY source_id) m "
        "  ON m.source_id = r.source_id AND m.newest = r.observed_at"
    ):
        latest[row["source_id"]] = dict(row)

    out = []
    for source in sources:
        seen = latest.get(source["id"])
        alarms: list[str] = []
        if seen:
            try:
                alarms = json.loads(seen.get("alarms") or "[]")
            except (TypeError, ValueError):
                alarms = []
        out.append(
            {
                **source,
                "enabled": bool(source.get("enabled")),
                "last_run_id": (seen or {}).get("run_id"),
                "last_observed_at": (seen or {}).get("observed_at"),
                "last_changed": bool((seen or {}).get("changed")),
                "alarms": alarms,
                # Never polled is NOT "healthy" and NOT "alarmed". A UI that
                # cannot tell those apart shows nine green rows for a registry
                # nothing has ever fetched.
                "never_polled": seen is None,
            }
        )
    return out


@router.get("/structure-sources")
def structure_sources_endpoint():
    """The registry with its last poll state. Read-only, so ungated — same
    class as ``GET /api/roles`` and ``GET /api/roles/fit``."""
    try:
        sources = _source_rows()
    except Exception as exc:  # noqa: BLE001
        logger.exception("structure-sources read failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {
        "sources": sources,
        "count": len(sources),
        "enabled": sum(1 for s in sources if s["enabled"]),
        "alarmed": [s["id"] for s in sources if s["alarms"]],
        "never_polled": [s["id"] for s in sources if s["never_polled"]],
    }


# ── POST /api/roles/knowledge-fetch ──────────────────────────────────
#
# THE DOOR THE DAILY SWEEP NEEDS, AND WHY IT DOES NOT TAKE A BODY.
#
# Amendment A2 says `fetch_verified` may be set only by code that stored the
# fetched body. The structure researcher never writes knowledge at all (AC5 —
# its tool grant excludes `roles_learn`), so without this route the gate would
# sit on an empty road: the one agent that DOES write knowledge, the daily
# role-refresh sweep, had no way to put a body in the store and would score
# `fetch_verified = 0` forever no matter how honestly it worked.
#
# The obvious shape — let the agent POST the body it read — rebuilds the exact
# defect this phase exists to remove. An agent that supplies both the body and
# the quote has certified itself, and `verify_quote` becomes a check that a
# string the agent wrote appears in another string the agent wrote. So this
# route takes a URL and NOTHING ELSE of substance: the server does the HTTP and
# what lands in the store is what the wire returned. The agent is a caller
# here, not a source.
#
# THAT DESIGN BUYS HONESTY AND SELLS AN SSRF PRIMITIVE, so it is paid for.
# The outbound address is now chosen by an agent whose job is reading untrusted
# web pages, and a prompt injected into one of them reaches a fetcher on the
# loopback interface of the machine that owns the keyring, this API and the
# LAN. Validating the scheme — all the first version did — stops none of it:
# `http://127.0.0.1:13333/api/...`, `http://192.168.1.1/` and a public URL that
# 302s to either are all well-formed http. So the fetch goes through
# `roles/safe_fetch.py`, NOT the poller's transport: the host is resolved before
# anything connects, every address it resolves to must be globally routable,
# auto-follow is off and each redirect hop is validated again, ports are an
# allowlist unless the host is a registered source, and the body and the clock
# are both capped.


class KnowledgeFetchRequest(BaseModel):
    url: str = Field(..., description="The page to fetch and store")
    run_id: str = Field(
        ...,
        description=(
            "The maintenance run this fetch belongs to. Cite the SAME id on "
            "the roles_learn call or the entry will not earn fetch_verified."
        ),
    )
    name: str | None = Field(
        None, description="Optional human label for the auto-registered source"
    )


@router.post("/knowledge-fetch")
def knowledge_fetch_endpoint(payload: KnowledgeFetchRequest, request: Request):
    """Fetch a page server-side and store its body against ``run_id``.

    Localhost-only: it makes an outbound request and writes to the store.

    The stored body is what makes a later ``roles_learn`` entry verifiable —
    both through ``fetch_verified`` on the row and through ``verify_quote``,
    which is a substring assert against this exact text.
    """
    _require_localhost(request)

    from okuro.db import get_db
    from okuro.roles.evidence import FetchNotStored, fetch_and_record
    from okuro.roles.safe_fetch import UnsafeURL

    url = (payload.url or "").strip()

    # The guarded fetch AND the three store writes both live in
    # roles/evidence.fetch_and_record — this route is the door, not a second
    # implementation. `POST /api/tasks/{task_id}/fetches` and the
    # `fetch_record` MCP verb call the same function with a task identity
    # instead of a run id, so there is one SSRF posture rather than two.
    try:
        return fetch_and_record(
            get_db(),
            url=url,
            run_id=payload.run_id,
            name=payload.name,
        )
    except UnsafeURL as exc:
        logger.warning("knowledge-fetch REFUSED %s: %s", url, exc.detail)
        raise HTTPException(
            status_code=400, detail=f"refused ({exc.reason}): {exc.detail}"
        ) from exc
    except FetchNotStored as exc:
        logger.warning("knowledge-fetch of %s stored nothing: %s", url, exc.detail)
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc

