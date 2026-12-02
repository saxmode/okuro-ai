# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: POST /api/todos/{id}/solve — mint inline session or kick orchestrator;
#   GET /api/todos/solve/providers — the providers a Solve session can start.
# index:
#   imports
#   router
#   models
#   def _claim_todo
#   def _release_claim
#   def session_providers / solve_providers_route (GET /api/todos/solve/providers)
#   def solve_route
# AGENT_HEADER_END -->
"""Solve route — opens the chosen resolution path for a todo.

Two modes:

* ``mode='session'`` — calls :meth:`StreamRegistry.create` with
  ``return_token=True`` to mint a session-scoped bearer + sessions_inline
  row. Returns ``{session_id, bearer, inline_url}`` so the browser can
  open ``/inline/{session_id}`` and pass the bearer via ``postMessage``
  (avoids leaking the token into history via ``?t=``).

* ``mode='orchestrator'`` — spawns the orchestrator engine with
  ``--source-todo-id``. Returns ``{orchestrator_id, status_url}``.

Concurrency: a todo can only have one active resolution at a time.
``todos.claimed_session_id`` and ``todos.claimed_orchestrator_id``
(migration 042) are the lease — only one is set, both cleared when the
resolution terminates. The route refuses to mint a second resolution
on top of an existing claim (409).
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

logger = logging.getLogger("okuro.orchestrator.api.todos_solve")

router = APIRouter(prefix="/api/todos", tags=["todos"])


# ── Models ───────────────────────────────────────────────────────────


class SolveRequest(BaseModel):
    mode: Literal["session", "orchestrator"] = "session"
    provider: str = Field(default="claude")
    model: Optional[str] = None
    intelligence: Optional[str] = None
    #: orchestrator mode: the owner approves the plan before any subtask runs
    #: (engine --plan-gate → state.arm_plan_gate)
    plan_gate: bool = False


# ── Internal helpers ─────────────────────────────────────────────────


def orchestrator_task_status(task_id: str) -> Optional[str]:
    """The task's task.yaml status, or None when it has none (yet)."""
    from okuro.orchestrator.api.main import TASKS_DIR
    from okuro.orchestrator.yamlfast import yload

    try:
        data = yload((TASKS_DIR / task_id / "task.yaml").read_text()) or {}
    except (OSError, ValueError):
        return None
    return str(data.get("status") or "") or None if isinstance(data, dict) else None


def orchestrator_task_ended(task_id: str) -> bool:
    """Has the task that holds a todo's lease ended?

    Nothing released ``claimed_orchestrator_id`` when its task finished, failed
    or was halted (only a failed spawn did), so after ONE run every further
    Solve on that todo answered 409 forever. The lease is checked lazily here,
    the same way a claimed session is: terminal status, or no task.yaml and no
    live engine (a spawn that died before writing one)."""
    from okuro.orchestrator.state import TERMINAL_TASK_STATUSES

    status = orchestrator_task_status(task_id)
    if status is not None:
        return status in TERMINAL_TASK_STATUSES
    from okuro.orchestrator.api.main import _is_orchestrator_running

    return not _is_orchestrator_running(task_id)


def _claim_todo(todo_id: str, *, session_id: Optional[str], orchestrator_id: Optional[str]) -> None:
    """Atomically mark a todo as claimed by one resolution.

    Sets exactly one of ``claimed_session_id`` / ``claimed_orchestrator_id``.
    Raises HTTPException(409) when either is already set.
    """
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone(
        "SELECT claimed_session_id, claimed_orchestrator_id, status "
        "FROM todos WHERE id = ?",
        (todo_id,),
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"todo {todo_id} not found")
    if row["status"] in ("done", "dropped"):
        raise HTTPException(
            status_code=409,
            detail=f"todo is {row['status']}, refusing to resolve a closed todo",
        )
    if row["claimed_session_id"]:
        sess = db.fetchone(
            "SELECT status FROM sessions_inline WHERE id = ?",
            (row["claimed_session_id"],),
        )
        if sess is None or sess["status"] in ("done", "cancelled", "error"):
            db.execute(
                "UPDATE todos SET claimed_session_id = NULL WHERE id = ?",
                (todo_id,),
            )
        else:
            raise HTTPException(
                status_code=409,
                detail=f"todo already has an active session ({row['claimed_session_id']})",
            )
    if row["claimed_orchestrator_id"]:
        if orchestrator_task_ended(row["claimed_orchestrator_id"]):
            db.execute(
                "UPDATE todos SET claimed_orchestrator_id = NULL WHERE id = ?",
                (todo_id,),
            )
        else:
            raise HTTPException(
                status_code=409,
                detail=f"todo already has an active orchestrator ({row['claimed_orchestrator_id']})",
            )

    db.execute(
        """
        UPDATE todos
           SET claimed_session_id = ?,
               claimed_orchestrator_id = ?,
               status = 'doing',
               updated_at = datetime('now')
         WHERE id = ?
        """,
        (session_id, orchestrator_id, todo_id),
    )


def _release_claim(todo_id: str) -> None:
    """Clear the claim columns. Called on session/orchestrator spawn failure."""
    from okuro.db import get_db

    db = get_db()
    db.execute(
        """
        UPDATE todos
           SET claimed_session_id = NULL,
               claimed_orchestrator_id = NULL,
               updated_at = datetime('now')
         WHERE id = ?
        """,
        (todo_id,),
    )


# ── Providers a Solve session can start ──────────────────────────────


def session_providers() -> list[dict]:
    """The agent CLIs a direct Solve session can start — the ONE list the
    Solve dialog offers, in the bridge's order, each with ``available``
    (its binary is on this computer).

    Todo d5f6df13: the dialog hard-coded claude / gemini / codex. gemini was
    retired as dispatchable (2026-07-18, f3d096c3), so every pick of it
    answered HTTP 400 (AdapterNotImplemented), while antigravity — the
    supported Google path — was never offered. Derived here, a provider's
    retirement or arrival is data, never a frontend edit:

    * a bridge provider (``okuro.bridge.list_providers``) of type ``cli``,
    * that has a streaming adapter (``StreamRegistry.SUPPORTED_PROVIDERS``,
      the set ``registry.create`` accepts).

    ``cli`` keeps the set the dialog always meant — agent CLIs. ``local``
    (type ``local-http``) has a streaming adapter too but was never offered
    for a Solve; offering it is a product decision, not this fix.
    """
    from okuro.bridge import list_providers
    from okuro.bridge.streaming.registry import StreamRegistry

    out: list[dict] = []
    for prov in list_providers():
        pid = str(prov.get("id") or "")
        if prov.get("type") != "cli" or pid not in StreamRegistry.SUPPORTED_PROVIDERS:
            continue
        out.append({"id": pid, "available": bool(prov.get("available"))})
    return out


# ── Endpoints ────────────────────────────────────────────────────────


@router.get("/solve/providers")
def solve_providers_route() -> dict:
    """``{"providers": [{id, available}]}`` — what the Solve dialog offers."""
    try:
        return {"providers": session_providers()}
    except Exception as exc:  # noqa: BLE001
        logger.exception("solve_providers: listing failed")
        raise HTTPException(status_code=500, detail=f"solve_providers_failed: {exc}")


@router.post("/{todo_id}/solve")
def solve_route(todo_id: str, body: SolveRequest) -> dict:
    """Open a resolution path for the todo.

    Returns shape depends on mode:
      - session       → {mode, session_id, bearer, inline_url}
      - orchestrator  → {mode, orchestrator_id, status_url}
    """
    from okuro.sense import todos as todos_svc

    try:
        todo = todos_svc.todo_get(todo_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"todo {todo_id} not found")

    if body.mode == "session":
        return _open_session(todo_id, todo, body)
    return _open_orchestrator(todo_id, todo, body)


def _open_session(todo_id: str, todo: dict, body: SolveRequest) -> dict:
    """Mint a streaming session and return the bearer + inline URL."""
    from okuro.bridge.streaming import (
        AdapterNotImplemented,
        get_registry,
    )

    # Pre-flight the claim so we don't leak a session if the todo is busy.
    # The real claim row update happens after registry.create() succeeds
    # so we have the session id to record.
    from okuro.db import get_db

    db = get_db()
    pre = db.fetchone(
        "SELECT claimed_session_id, claimed_orchestrator_id, status FROM todos WHERE id = ?",
        (todo_id,),
    )
    if pre is None:
        raise HTTPException(status_code=404, detail=f"todo {todo_id} not found")
    if pre["claimed_session_id"]:
        sess = db.fetchone(
            "SELECT status FROM sessions_inline WHERE id = ?",
            (pre["claimed_session_id"],),
        )
        if sess is None or sess["status"] in ("done", "cancelled", "error"):
            db.execute(
                "UPDATE todos SET claimed_session_id = NULL WHERE id = ?",
                (todo_id,),
            )
        else:
            raise HTTPException(
                status_code=409,
                detail="todo already has an active resolution",
            )
    if pre["claimed_orchestrator_id"] and not orchestrator_task_ended(pre["claimed_orchestrator_id"]):
        raise HTTPException(
            status_code=409,
            detail="todo already has an active resolution",
        )
    if pre["status"] in ("done", "dropped"):
        raise HTTPException(
            status_code=409,
            detail=f"todo is {pre['status']}, refusing to resolve a closed todo",
        )

    initial_prompt = todo["title"]
    if todo.get("detail"):
        initial_prompt = f"{todo['title']}\n\n{todo['detail']}"

    try:
        result = get_registry().create(
            provider=body.provider,
            model=body.model,
            messages=[{"role": "user", "content": initial_prompt}],
            todo_id=todo_id,
            return_token=True,
        )
    except AdapterNotImplemented as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("solve_route: registry.create failed for todo %s", todo_id)
        raise HTTPException(status_code=500, detail=f"session_create_failed: {exc}")

    if not isinstance(result, tuple) or len(result) != 2:
        # Defensive: should never happen with return_token=True.
        raise HTTPException(status_code=500, detail="registry did not return token")
    session_id, bearer = result

    try:
        _claim_todo(todo_id, session_id=session_id, orchestrator_id=None)
    except HTTPException:
        # Race: another caller claimed between pre-flight and now. Cancel
        # the session we just spawned so we don't strand an LLM child.
        try:
            get_registry().cancel(session_id)
        except Exception:  # noqa: BLE001
            logger.warning("solve_route: lost-race cleanup cancel failed for %s", session_id)
        raise

    return {
        "mode": "session",
        "session_id": session_id,
        "bearer": bearer,
        "inline_url": f"/inline/{session_id}",
        "provider": body.provider,
    }


def _open_orchestrator(todo_id: str, todo: dict, body: SolveRequest) -> dict:
    """Spawn the orchestrator engine with the todo as the task description."""
    # Lazy-import the engine spawn helper from main.py — avoids a cyclic
    # import at module load (main.py imports this router on startup).
    from okuro.orchestrator.api.main import (
        TASKS_DIR,
        spawn_orchestrator,
    )

    description = todo["title"]
    if todo.get("detail"):
        description = f"{todo['title']}\n\n{todo['detail']}"

    task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{todo_id[:8]}"

    # B9 — the one option set; the engine reads it back into create_task.
    from okuro.orchestrator.run_options import RunOptions

    cmd = RunOptions(
        source_todo_id=todo_id,
        intelligence=body.intelligence or "",
        preferred_cli=body.provider or "",
        plan_gate=bool(body.plan_gate),
        source="todo",
    ).engine_argv(task_id, description)

    try:
        _claim_todo(todo_id, session_id=None, orchestrator_id=task_id)
    except HTTPException:
        raise

    try:
        pid = spawn_orchestrator(cmd, task_id)
    except Exception as exc:  # noqa: BLE001
        _release_claim(todo_id)
        logger.exception("solve_route: spawn_orchestrator failed for todo %s", todo_id)
        raise HTTPException(status_code=500, detail=f"orchestrator_spawn_failed: {exc}")

    if not pid:
        _release_claim(todo_id)
        raise HTTPException(status_code=500, detail="orchestrator_spawn_failed")

    # Ensure the task directory exists so /work/{id} renders something.
    (TASKS_DIR / task_id).mkdir(parents=True, exist_ok=True)

    return {
        "mode": "orchestrator",
        "orchestrator_id": task_id,
        "status_url": f"/work/{task_id}",
        "pid": pid,
    }
