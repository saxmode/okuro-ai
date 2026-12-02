# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: POST /api/health/triage/{hide,snooze,restore,fix,agent,plan} — the bell's
#   four actions on one health cause. Thin wrapper over okuro.system.health_triage;
#   "agent" reuses the todo Solve path (todos_solve) — no second spawn path.
# index:
#   router
#   class TriageBody
#   def _current_alert
#   def _fresh_alerts_next_read
#   def triage_route
#   def _answer_plan        (approve / reject the agent's plan — the orchestrator's gate route)
# AGENT_HEADER_END -->
"""Health triage REST surface.

The cause is named by its ``key`` in the BODY, not the path: keys carry ``/``
and ``*`` (``mount-failed:/mnt/nas``, ``unit-failed:user:app-*``).

Every action except ``restore`` re-reads the live causes first and answers 404
when the cause has cleared since the bell drew it — a decision about a cause
that no longer exists would be a row nothing ever closes.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from okuro.notify.errors import plain_error

logger = logging.getLogger("okuro.orchestrator.api.health_triage")

router = APIRouter(prefix="/api/health/triage", tags=["health"])


class TriageBody(BaseModel):
    key: str
    reason: Optional[str] = None
    #: "1h" | "1d" | "change"
    snooze: Optional[str] = None
    #: any other snooze length (>= 60 s)
    seconds: Optional[int] = None
    #: plan: "approve" | "reject" the agent's plan (its PLAN_GATE_ID gate)
    decision: Optional[str] = None


def _current_alert(key: str) -> dict:
    from okuro.system.health_alerts import collect_alerts

    for a in collect_alerts():
        if a.get("key") == key:
            return a
    raise HTTPException(status_code=404, detail=f"{key} is not a current health cause")


def _fresh_alerts_next_read() -> None:
    """The bell re-reads at once after an action; drop the 15 s cache."""
    import sys

    # Only when main is loaded (it owns the cache): importing it would build
    # the whole app, and a router mounted without it has no cache to drop.
    main = sys.modules.get("okuro.orchestrator.api.main")
    cache = getattr(main, "_health_alerts_cache", None)
    if isinstance(cache, dict):
        cache["at"] = 0.0


@router.post("/{action}")
def triage_route(action: Literal["hide", "snooze", "restore", "fix", "agent", "plan"],
                 body: TriageBody, request: Request) -> dict:
    from okuro.system import health_triage as triage

    try:
        if action == "restore":
            row = triage.restore(body.key)
            out: dict = {"key": body.key, "restored": row is not None}
        elif action == "hide":
            sig = triage.hide(_current_alert(body.key), body.reason or "")
            out = {"key": body.key, "signal_id": sig["id"], "state": "hidden"}
        elif action == "snooze":
            sig = triage.snooze(_current_alert(body.key), choice=body.snooze,
                                seconds=body.seconds)
            out = {"key": body.key, "signal_id": sig["id"], "state": "snoozed",
                   "until": sig.get("expires_at") or "change"}
        elif action == "plan":
            out = _answer_plan(triage, body.key, body.decision or "", request)
        elif action == "fix":
            out = {"key": body.key, "state": "fixing", **triage.fix(_current_alert(body.key))}
        else:
            out = _ask_agent(triage, _current_alert(body.key))
    except triage.TriageConflict as exc:
        raise plain_error(409, "Couldn't apply this decision", exc, with_reason=True)
    except ValueError as exc:
        raise plain_error(400, "Couldn't apply this decision", exc, with_reason=True)
    _fresh_alerts_next_read()
    return out


def _resolve_gate(task_id: str, gate_id: str, option_id: str, request: Request) -> dict:
    """The orchestrator's own resolve route — the same code the task view's
    gate panel calls (resume included). Its HTTPExceptions pass through. B1:
    the answer's actor is bound from THIS request's credential, as there."""
    from okuro.orchestrator.api.main import GateResolveRequest, resolve_gate_as
    from okuro.orchestrator.api.recipes_api import _is_master, _presented_token
    from okuro.orchestrator.authority import answer_surface

    actor, surface = answer_surface(request.headers,
                                    is_master=_is_master(_presented_token(request)))
    return resolve_gate_as(task_id, gate_id, GateResolveRequest(
        selected_option_id=option_id,
        rationale="answered from the okuro health bell"), actor=actor, surface=surface)


def _answer_plan(triage, key: str, decision: str, request: Request) -> dict:
    """Approve or Reject the plan the cause's agent is waiting on."""
    from okuro.orchestrator.state import PLAN_GATE_APPROVE, PLAN_GATE_ID, PLAN_GATE_REJECT

    option = {"approve": PLAN_GATE_APPROVE, "reject": PLAN_GATE_REJECT}.get(decision)
    if option is None:
        raise ValueError("decision must be 'approve' or 'reject'")
    task_id = triage.agent_task_of(key)
    if not task_id:
        raise HTTPException(status_code=404, detail=f"no agent is working on {key}")
    res = _resolve_gate(task_id, PLAN_GATE_ID, option, request)
    return {"key": key, "task_id": task_id, "decision": decision,
            "status": res.get("status") if isinstance(res, dict) else None}


def _ask_agent(triage, alert: dict) -> dict:
    """Fix (the todo), then Solve that todo with the orchestrator behind the
    owner's plan approval. The todo's lease is "one agent at a time": a
    second ask while its task runs (or waits for approval) is 409."""
    from okuro.orchestrator.api.todos_solve import SolveRequest, solve_route

    linked = triage.fix(alert)
    # The owner approves the plan before any step runs (engine --plan-gate);
    # steps that cross his boundaries ask again one by one.
    res = solve_route(linked["todo_id"], SolveRequest(mode="orchestrator", plan_gate=True))
    triage.mark_agent(str(alert["key"]), res["orchestrator_id"])
    return {"key": alert["key"], "state": "fixing", "todo_id": linked["todo_id"],
            "task_id": res["orchestrator_id"], "status_url": res["status_url"]}
