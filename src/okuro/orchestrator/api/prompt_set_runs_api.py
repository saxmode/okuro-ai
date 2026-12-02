# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of Prompt Sets P3 — the run (plan 98062cf7 §3; owner
#          decisions 11a7699f every run asks first, 119d44b4 Q3 the time,
#          a6f9ceed one image seed). propose -> the exact rows, the Recipe
#          version a yes pins, the time with its basis, the translations, a
#          token; confirm {token} -> 409 when the Prompt, a list or the live
#          Recipe changed since, else the run is FROZEN (one image seed, every
#          row) and the make_set job starts. "Try 3 first" = limit 3; "Run the
#          rest" = propose {run} on the same run. Its OWN router, mounted in
#          main.py BEFORE P1's prompt_sets_router, so `GET /api/prompt-sets/runs`
#          never reaches P1's `GET /{prompt_id}` (tests/media/prompt_sets/
#          test_run_routes.py checks it on the real app). Nothing here names a
#          Module, a model or a list.
# index:
#   router  POST /api/prompt-sets/runs/propose  {prompt | prompt_id | run, lists?, module?, quality?, limit?}
#           POST /api/prompt-sets/runs/confirm  {token}
#           GET  /api/prompt-sets/runs (said yes to; ?proposed=true adds the
#                proposed ones) · GET /api/prompt-sets/runs/{run_id}
#           POST /api/prompt-sets/runs/{run_id}/cancel (stop it: its job, the
#                rows not made yet; made rows stay)
#           POST /api/prompt-sets/runs/{run_id}/pause|resume|remove ·
#                /skip {rows} · /retry {rows?} (the owner's controls, 2026-11-04;
#                404 unknown run, 409 a control that does not apply now)
#   MAKE_SIDE / START_JOB   test seams (what a proposal asks Make; how the job starts)
# AGENT_HEADER_END -->
"""/api/prompt-sets/runs — ask first, then freeze and run."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from okuro.notify.errors import plain_error
from okuro.media.prompt_sets.model import Prompt, PromptList
from okuro.media.prompt_sets.options import RunOptions

router = APIRouter(prefix="/api/prompt-sets/runs", tags=["prompt-sets"])

#: test seams: what a proposal asks Make, and how the job starts
MAKE_SIDE = None
START_JOB = None


class ProposeBody(BaseModel):
    """ONE of: ``prompt`` (its words), ``prompt_id`` (a stored Prompt) or
    ``run`` (the rest of a frozen run)."""

    model_config = ConfigDict(extra="forbid")

    prompt: Optional[Prompt] = None
    prompt_id: Optional[str] = None
    run: Optional[str] = None
    lists: list[PromptList] = Field(default_factory=list)
    module: Optional[str] = None
    quality: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1)
    #: what a single Make sends beside its words — the camera, the Module's knobs, the picture or
    #: sound it starts from (``input``) — carried by EVERY row of the run; only with ``prompt`` /
    #: ``prompt_id`` (the rest of a run keeps its own)
    options: Optional[RunOptions] = None


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1)
    #: the research chip's choice (owner 2026-11-03): {"search": [phrases
    #: ticked], "deepen": bool}; absent = okuro decides (an isolation: none)
    research: Optional[dict] = None
    #: the options the caller is saying yes to; not the proposal's = 409 changed
    options: Optional[RunOptions] = None


def _refused(exc) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@router.post("/propose")
def prompt_set_runs_propose(body: ProposeBody) -> dict:
    """Ask first: what a yes would run, how long it takes, and its token."""
    from okuro.media.prompt_sets import propose as P

    try:
        if body.run is not None:
            if body.prompt is not None or body.prompt_id is not None:
                raise P.Refused("the rest of a run takes no Prompt — the run keeps its own")
            if body.options is not None:
                raise P.Refused("the rest of a run takes no options — the run keeps its own")
            return P.propose_rest(body.run, limit=body.limit, make_side=MAKE_SIDE)
        return P.propose(prompt=body.prompt, prompt_id=body.prompt_id, lists=body.lists,
                         module=body.module, quality=body.quality, limit=body.limit,
                         make_side=MAKE_SIDE, options=body.options)
    except P.Refused as exc:
        raise _refused(exc)


@router.post("/confirm")
def prompt_set_runs_confirm(body: ConfirmBody) -> dict:
    """The owner's yes: freeze and start — or 409 when the proposal is stale."""
    from okuro.media.prompt_sets import propose as P

    try:
        return P.confirm(body.token, make_side=MAKE_SIDE, start_job=START_JOB,
                         research=body.research, options=body.options)
    except P.Refused as exc:
        raise _refused(exc)


@router.get("")
def prompt_set_runs_list(proposed: bool = False) -> dict:
    """The runs said yes to, the most recent first. A run still ``proposed``
    (an ask-first card nobody said yes to) is left out unless ``proposed=true``
    asks for it too — each run carries its ``state``."""
    from okuro.media.prompt_sets import run as RUNS

    return {"runs": RUNS.all_runs(proposed=proposed)}


@router.get("/{run_id}")
def prompt_set_runs_get(run_id: str) -> dict:
    """The run, every row with its state, and how many rows are in each state."""
    from okuro.media.prompt_sets import propose as P

    try:
        return P.run_view(run_id)
    except P.Refused as exc:
        raise _refused(exc)


@router.post("/{run_id}/cancel")
def prompt_set_runs_cancel(run_id: str) -> dict:
    """Stop the run: its job, every row not made yet (its Make job too) and
    the run. Rows already made stay in Made."""
    from okuro.media.prompt_sets import run as RUNS

    try:
        out = RUNS.cancel_run(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown run")
    return {"cancelled": out["cancelled_rows"], "state": out["run"]["state"]}


# --- the owner's controls (owner decisions 2026-11-04) ----------------------------------

class RowsBody(BaseModel):
    """Which rows (their ``idx``); absent = every row it applies to (Retry)."""

    model_config = ConfigDict(extra="forbid")

    rows: Optional[list[int]] = None


def _control(fn):
    from okuro.media.prompt_sets import run as RUNS

    try:
        return fn()
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown run")
    except RUNS.Refusal as exc:
        raise plain_error(409, "Couldn't change this run", exc, with_reason=True)


def _answer(run: dict) -> dict:
    return {"state": run["state"], "hold": run.get("hold"), "job_id": run.get("job_id")}


@router.post("/{run_id}/pause")
def prompt_set_runs_pause(run_id: str) -> dict:
    """Pause: the run takes no new row (the one being made finishes); the
    hold is kept in the store and survives a restart."""
    from okuro.media.prompt_sets import run as RUNS

    return _answer(_control(lambda: RUNS.pause_run(run_id)))


@router.post("/{run_id}/resume")
def prompt_set_runs_resume(run_id: str) -> dict:
    """Resume a paused or stopped run: one job for exactly the rows still to
    make (prompts already written are reused). Inside an isolation: the
    owner's click in its unlocked scope (this path is a PRODUCE path)."""
    from okuro.media.prompt_sets import run as RUNS

    out = _control(lambda: RUNS.resume_run(run_id))
    return {**_answer(out["run"]), "started": out["started"]}


@router.post("/{run_id}/skip")
def prompt_set_runs_skip(run_id: str, body: RowsBody) -> dict:
    """Skip rows still to make (a row being made finishes)."""
    from okuro.media.prompt_sets import run as RUNS

    n = _control(lambda: RUNS.skip_rows(run_id, body.rows or []))
    return {"skipped": n, **_answer(RUNS.get_run(run_id))}


@router.post("/{run_id}/retry")
def prompt_set_runs_retry(run_id: str, body: Optional[RowsBody] = None) -> dict:
    """Retry failed rows — the ones named, else every failed row: made again
    by the run (its job, or a new one)."""
    from okuro.media.prompt_sets import run as RUNS

    out = _control(lambda: RUNS.retry_rows(run_id, body.rows if body else None))
    return {"retried": out["retried"], **_answer(out["run"]), "started": out["started"]}


@router.post("/{run_id}/remove")
def prompt_set_runs_remove(run_id: str) -> dict:
    """Remove a finished run's bar from Make's list for good (Made keeps it)."""
    from okuro.media.prompt_sets import run as RUNS

    run = _control(lambda: RUNS.remove_run(run_id))
    return {"removed": True, **_answer(run)}


__all__ = ["router"]
