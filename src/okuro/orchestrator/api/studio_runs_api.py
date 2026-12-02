# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of Studio flow RUNS (okuro-studio v2 S1-b,
#          media/studio_runs): estimate, start, follow and steer a run made on
#          the server by a `studio_flow` job, and choose / lock a node's take.
#          Under /api/make/flows on purpose: a PRODUCE path, so
#          IsolationMiddleware enters an isolation's scope — the run, its
#          takes and its job's Make work stay in that isolation (the job is
#          stamped with it: jobs.runner ISO_ARG). This module only maps the
#          store's errors to HTTP.
# index:
#   router  POST /api/make/flows/{id}/estimate {targets} -> {seconds|null, per_node[{node, seconds, basis}]}
#           POST /api/make/flows/{id}/runs {targets: [node] | "all", started_by?, new_take?: [node]}
#                -> 202 {run}  (new_take: those nodes get a fresh seed — a NEW take)
#           GET  /api/make/flows/{id}/runs -> {active: <GET /runs/{run} body> | null,
#                recent: [{run, state, started_at, finished_at}] newest first, max 10}
#           GET  /api/make/flows/{id}/runs/{run} -> {state, hold, nodes{node: {state, job,
#                pct, message, error, take, asset_ids, chosen, locked, stale, stale_why,
#                facts?}}, ...} (facts: the step's fact check — lost / anyway / ok, Film plan A3)
#                (hold {by, says}: you | locked | ended = parked, Resume; quiet | gpu = it
#                waits and goes on by itself)
#           POST /api/make/flows/{id}/runs/{run}/cancel | pause | resume -> {run}
#           POST /api/make/flows/{id}/runs/{run}/anyway -> {run} (MAKE ANYWAY, Film plan A3: a run
#                parked on lost facts is recorded on its take and resumes; 409 nothing_lost)
#           POST /api/make/flows/{id}/runs/{run}/again | keep -> {run} (Character I: a run parked
#                on a same-person check — MAKE AGAIN plans a new take of that step with a fresh
#                seed, KEEP IT ANYWAY is recorded on the take; both resume; 409 nothing_parked ·
#                seed_pinned) — nodes[].identity / takes[].identity carry the check
#           GET  /api/make/flows/{id}/nodes/{node} -> node view (its takes, newest first)
#           POST /api/make/flows/{id}/nodes/{node}/takes {} -> 202 {run} (a NEW take: one run of
#                that node, a fresh seed the server chooses; 409 busy / locked as POST /runs)
#           POST /api/make/flows/{id}/nodes/{node}/takes/{take}/choose | lock | unlock -> node view
#           POST /api/make/flows/{id}/nodes/{node}/takes/adopt {asset} -> node view (REPLACE ON A
#                MAKER, owner F18b "A": the Library item becomes a chosen take of the Maker — no
#                run, no Make job; 409 no_item / wrong_medium / busy / locked, 422 not a Maker)
#           GET  /api/make/flows/{id}/nodes/{node}/request -> the node's request PREVIEW (Studio S1
#                §3: media/studio_request.build — {ability, engine, words, files, roles, lines,
#                settings, camera, quality, needs[], refused[], unused[], badges, path, waiting})
#   router_studio  GET /api/make/studio/kinds -> the Studio kinds table (media/studio_kinds:
#                {kinds: [{id, label, group, makes, outputs, outputs_by?, models: [{id, name,
#                module, waiting?, inputs: [{key, label, meaning, accepts, required, enters,
#                how}]}], says?}]})
#           404 no such flow / run / take here · 409 {code, error, ...} (busy, nothing_to_run,
#           refused, locked, not_made, not_started, seed_pinned, other_scope) · 422 bad targets
#           ({message, details} in plain words — okuro.notify.errors.plain_error) ·
#           422 what a run cannot make, at run start only ({message, details, problems[{edge,
#           node, port, ports, rule, says}]}: a Module node off the palette / not ready here,
#           or a wire the page's rules refuse — "Draw has no port 'prompt' — its ports are
#           text, image")
# AGENT_HEADER_END -->
"""/api/make/flows/{id}/runs … — Studio flow runs made on the server."""

from __future__ import annotations

from typing import Literal, Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/make/flows", tags=["studio"])
#: what the Studio page reads beside its flows: the kinds table (Studio S1 §2)
router_studio = APIRouter(prefix="/api/make/studio", tags=["studio"])

OTHER_SCOPE = "other_scope"


class TargetsBody(BaseModel):
    targets: Union[Literal["all"], list[str]]


class NewTakeBody(BaseModel):
    started_by: Optional[str] = "page"


class AdoptBody(BaseModel):
    #: the Made item (asset id) that becomes the Maker's chosen take
    asset: str


class RunBody(TargetsBody):
    started_by: Optional[str] = "page"
    #: nodes of this run that get a NEW take (a fresh seed); a plain re-run
    #: keeps a node's stored seed
    new_take: Optional[list[str]] = None


def _missing(flow_id: str, what: str = "flow") -> HTTPException:
    """404 — or 409 when another scope keeps the flow (never "no such flow":
    a page that re-creates it would carry it across scopes)."""
    from okuro.extensions import isolation

    if what == "flow" and isolation.elsewhere("studio_flows", flow_id):
        return HTTPException(status_code=409, detail={
            "code": OTHER_SCOPE, "scope": isolation.scope_name(),
            "error": "This flow was written in another scope, so it is not run here."})
    return HTTPException(status_code=404, detail=f"there is no such {what}")


def _unreadable(message: str, exc) -> HTTPException:
    """422 in plain words: ``{message, details}`` (okuro.notify.errors), the
    store's own reason worked into the sentence."""
    from okuro.notify.errors import plain_error

    return plain_error(422, message, exc, with_reason=True)


def _bad_flow(exc, doing: str = "Couldn't run this flow") -> HTTPException:
    """422 for what a run cannot make: ``{message, details, problems}`` — the
    message names the node (and for a wire, the port and the node's real
    ports): the first problem, "and N more"; ``problems`` = every one ``{edge,
    node, port, ports, rule, says}`` for the page to point at. Built from the
    palette's own names, so they are not reworded (notify.vocab.plain would
    rename a port that shares a word with its map)."""
    first, more = exc.problems[0]["says"], len(exc.problems) - 1
    message = f"{doing}: {first}" + (f" (and {more} more)" if more else "") + "."
    return HTTPException(status_code=422, detail={"message": message, "details": str(exc),
                                                  "problems": exc.problems})


def _conflict(exc) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": exc.code, "error": str(exc),
                                                  **exc.extra})


@router_studio.get("/kinds")
def studio_kinds() -> dict:
    """THE kinds table: every node kind, its outputs, and per model the inputs
    that model takes (owner Q6 A) — in the scope the page asks in."""
    from okuro.media import studio_kinds

    return studio_kinds.table()


@router.post("/{flow_id}/estimate")
def studio_flow_estimate(flow_id: str, body: TargetsBody) -> dict:
    from okuro.media import studio_runs as RUNS

    try:
        return RUNS.estimate(flow_id, body.targets)
    except KeyError:
        raise _missing(flow_id)
    except RUNS.BadTargets as exc:
        raise _unreadable("Couldn't time this flow", exc)


@router.post("/{flow_id}/runs", status_code=202)
def studio_flow_run(flow_id: str, body: RunBody) -> dict:
    from okuro.jobs.kinds import JobRefused
    from okuro.media import studio_runs as RUNS

    try:
        return {"run": RUNS.start_run(flow_id, body.targets,
                                      started_by=body.started_by or "page",
                                      new_take=body.new_take)}
    except KeyError:
        raise _missing(flow_id)
    except RUNS.BadTargets as exc:
        raise _unreadable("Couldn't run this flow", exc)
    except RUNS.BadFlow as exc:
        raise _bad_flow(exc)
    except RUNS.Refusal as exc:
        raise _conflict(exc)
    except JobRefused as exc:
        raise HTTPException(status_code=409, detail={"code": "not_started", "error": str(exc)})


@router.get("/{flow_id}/runs")
def studio_flow_runs(flow_id: str) -> dict:
    """How a reopened page finds its run: the active one (or null) and the
    flow's last runs."""
    from okuro.media import studio_runs as RUNS

    try:
        return RUNS.runs_of(flow_id)
    except KeyError:
        raise _missing(flow_id)


@router.get("/{flow_id}/runs/{run_id}")
def studio_flow_run_status(flow_id: str, run_id: str) -> dict:
    from okuro.media import studio_runs as RUNS

    got = RUNS.status(run_id)
    if got is None or got["flow_id"] != flow_id:
        raise _missing(run_id, "run")
    return got


@router.post("/{flow_id}/runs/{run_id}/{action}")
def studio_flow_run_control(flow_id: str, run_id: str,
                            action: Literal["cancel", "pause", "resume", "anyway", "again",
                                            "keep"]) -> dict:
    from okuro.media import studio_facts
    from okuro.media import studio_identity
    from okuro.media import studio_runs as RUNS

    do = {"cancel": RUNS.cancel_run, "pause": RUNS.pause_run, "resume": RUNS.resume_run,
          "anyway": studio_facts.make_anyway, "again": studio_identity.make_again,
          "keep": studio_identity.keep_anyway}[action]
    try:
        return {"run": do(flow_id, run_id)}
    except KeyError:
        raise _missing(run_id, "run")
    except RUNS.Refusal as exc:
        raise _conflict(exc)


@router.get("/{flow_id}/nodes/{node_id}")
def studio_flow_node(flow_id: str, node_id: str) -> dict:
    from okuro.media import studio_runs as RUNS

    try:
        return RUNS.node_view(flow_id, node_id)
    except KeyError:
        raise _missing(flow_id)


@router.get("/{flow_id}/nodes/{node_id}/request")
def studio_flow_node_request(flow_id: str, node_id: str) -> dict:
    """The node's REQUEST now (Studio S1 §3, media/studio_request.build): what Run
    sends, and why it cannot (needs, refused, unused) — the one builder the run,
    the stale check and the estimate use. Nothing is read, cut or made for it."""
    from okuro.media import studio_request

    try:
        return studio_request.preview(flow_id, node_id)
    except KeyError:
        raise _missing(flow_id)


@router.post("/{flow_id}/nodes/{node_id}/takes", status_code=202)
def studio_flow_new_take(flow_id: str, node_id: str,
                         body: Optional[NewTakeBody] = None) -> dict:
    """A NEW take of one node: one run of that node with a fresh seed the
    server chooses. 409 busy / locked / seed_pinned as POST /runs."""
    from okuro.jobs.kinds import JobRefused
    from okuro.media import studio_runs as RUNS

    try:
        return {"run": RUNS.new_take(flow_id, node_id,
                                     started_by=(body.started_by if body else None) or "page")}
    except KeyError:
        raise _missing(flow_id)
    except RUNS.BadTargets as exc:
        raise _unreadable("Couldn't make a new take", exc)
    except RUNS.BadFlow as exc:
        raise _bad_flow(exc, "Couldn't make a new take")
    except RUNS.Refusal as exc:
        raise _conflict(exc)
    except JobRefused as exc:
        raise HTTPException(status_code=409, detail={"code": "not_started", "error": str(exc)})


@router.post("/{flow_id}/nodes/{node_id}/takes/adopt")
def studio_flow_adopt(flow_id: str, node_id: str, body: AdoptBody) -> dict:
    """REPLACE ON A MAKER: a Library item becomes a take of this Maker node and is
    chosen, so it flows downstream (media/studio_runs.adopt). No run, no GPU."""
    from okuro.media import studio_runs as RUNS

    try:
        return RUNS.adopt(flow_id, node_id, body.asset)
    except KeyError:
        raise _missing(flow_id)
    except RUNS.BadTargets as exc:
        raise _unreadable("Couldn't replace what this node made", exc)
    except RUNS.Refusal as exc:
        raise _conflict(exc)


@router.post("/{flow_id}/nodes/{node_id}/takes/{take_id}/{action}")
def studio_flow_take(flow_id: str, node_id: str, take_id: str,
                     action: Literal["choose", "lock", "unlock"]) -> dict:
    from okuro.media import studio_flows
    from okuro.media import studio_runs as RUNS

    do = {"choose": RUNS.choose, "lock": RUNS.lock, "unlock": RUNS.unlock}[action]
    try:
        return do(flow_id, node_id, take_id)
    except KeyError:
        if studio_flows.get(flow_id) is None:
            raise _missing(flow_id)
        raise _missing(take_id, "take")
    except RUNS.Refusal as exc:
        raise _conflict(exc)
