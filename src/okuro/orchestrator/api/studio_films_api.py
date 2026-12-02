# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of a film's SHOT PLAN (Film plan A2, media/studio_films
#          + media/studio_film_plan). Under /api/make on purpose: a PRODUCE
#          path (extensions/web.py PRODUCE_PATHS), so a film made inside an
#          isolation, its flow, its runs and their Make work stay in that
#          isolation's store. This module only maps errors to HTTP.
# index:
#   router  GET /api/make/films -> [{id, name, shots (count), version, updated_at,
#               from_scope?, read_only?}]
#           POST /api/make/films {name?, cast?, shots?} -> 201 film
#           GET /api/make/films/{id} -> film + {plan: {steps{key, clip}, length, camera,
#               shots[{id, n, nodes, start, roles[{role, label, cast?, name?, steps{key,
#               clip: {how, says, port?}}}], words{key, clip}, seconds{asked, snapped,
#               knob}, camera, blocked}]}, takes{shot: {key, clip: node view}}, cut{complete,
#               shots[{shot, n, take, asset, seconds}]}} · 404
#           PUT /api/make/films/{id} {version, name?, cast?, shots?} -> film (a film that has a
#               flow is planned again, so the flow's takes say what changed); 409 {code:
#               version_conflict, error, current} · {code: other_scope, error, scope} · 404
#           DELETE /api/make/films/{id} -> {deleted} (soft; its flow, runs and takes go with it,
#               never its Made items) · 409 {code: run_open} (its flow's run is still going) · 404
#           POST /api/make/films/{id}/copy {name?} -> 201 film (normal okuro's made the scope's own)
#           POST /api/make/films/{id}/run {shots: "all" | [shot id]} -> 202 {run, skipped[{shot,
#               n, says}], flow_id}; 409 {code: nothing_to_run, error, skipped} · busy ·
#               not_started; 422 BadFlow / bad shots
#           POST /api/make/films/{id}/shots/{shot}/{step}/takes -> 202 {run, flow_id} (a NEW take
#               of the keyframe or the clip, a fresh seed)
#           POST /api/make/films/{id}/shots/{shot}/{step}/takes/{take}/choose | lock | unlock
#               -> the film's view (a locked clip is the next shot's start from now on)
#           Inside an isolation the list and GET also give normal okuro's films, ``from_scope:
#           "normal"``, ``read_only: true``; every write or run naming one is 409 {code:
#           read_only_normal, error, ids}. 422 {message, details} in plain words.
# AGENT_HEADER_END -->
"""/api/make/films — a film's shot plan, run on the Studio runner."""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from okuro.extensions.isolation import READ_ONLY_NORMAL, READ_ONLY_WORDS
from okuro.media.studio_films import VERSION_CONFLICT
from okuro.media.studio_flows import RUN_OPEN

log = logging.getLogger("okuro.orchestrator.api.studio_films_api")

router = APIRouter(prefix="/api/make/films", tags=["studio"])

OTHER_SCOPE = "other_scope"
NOTHING_TO_RUN = "nothing_to_run"
_SAYS = {
    VERSION_CONFLICT: "This film changed since it was opened, so the change was not saved.",
    OTHER_SCOPE: "This film was made in another scope, so it is not changed here.",
    READ_ONLY_NORMAL: READ_ONLY_WORDS,
    RUN_OPEN: "This film's flow has a run still going — stop it first, then delete the film.",
}


class FilmCreate(BaseModel):
    name: Optional[str] = None
    cast: Optional[list[Any]] = None
    shots: Optional[list[Any]] = None


class FilmUpdate(BaseModel):
    version: int
    name: Optional[str] = None
    cast: Optional[list[Any]] = None
    shots: Optional[list[Any]] = None


class FilmCopy(BaseModel):
    name: Optional[str] = None


class FilmRun(BaseModel):
    shots: Union[Literal["all"], list[str]] = "all"


def _refused(message: str, exc) -> HTTPException:
    from okuro.notify.errors import plain_error

    return plain_error(422, message, exc, with_reason=True)


def _conflict(code: str, **extra) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "error": _SAYS[code], **extra})


def _missing(film_id: str) -> HTTPException:
    """404 — or 409 when normal okuro (read through) or another scope keeps it."""
    from okuro.extensions import isolation
    from okuro.media import studio_films

    if studio_films.in_normal(film_id):
        return _conflict(READ_ONLY_NORMAL, ids=[film_id])
    if isolation.elsewhere("studio_films", film_id):
        return _conflict(OTHER_SCOPE, scope=isolation.scope_name())
    return HTTPException(status_code=404, detail="there is no such film")


def _run_errors(exc: Exception, film_id: str, doing: str) -> HTTPException:
    """A run's refusal, as the flow runs API answers it."""
    from okuro.extensions.isolation import ReadOnlyNormal
    from okuro.jobs.kinds import JobRefused
    from okuro.media import studio_film_plan as FP
    from okuro.media import studio_runs as RUNS
    from okuro.orchestrator.api.studio_runs_api import _bad_flow
    from okuro.orchestrator.api.studio_runs_api import _conflict as _run_conflict

    if isinstance(exc, ReadOnlyNormal):
        return _conflict(READ_ONLY_NORMAL, ids=exc.ids)
    if isinstance(exc, KeyError):
        return _missing(film_id)
    if isinstance(exc, FP.Blocked):
        return HTTPException(status_code=409, detail={"code": NOTHING_TO_RUN, "error": str(exc),
                                                      "skipped": exc.skipped})
    if isinstance(exc, RUNS.BadFlow):
        return _bad_flow(exc, doing)
    if isinstance(exc, RUNS.Refusal):
        return _run_conflict(exc)
    if isinstance(exc, (RUNS.BadTargets, ValueError)):
        return _refused(doing, exc)
    if isinstance(exc, JobRefused):
        return HTTPException(status_code=409, detail={"code": "not_started", "error": str(exc)})
    raise exc


@router.get("")
def studio_films_list() -> list[dict]:
    from okuro.media import studio_films

    return studio_films.list_films()


@router.post("", status_code=201)
def studio_films_create(body: FilmCreate) -> dict:
    from okuro.media import studio_films

    try:
        return studio_films.create(body.name, body.cast, body.shots)
    except studio_films.FilmError as exc:
        raise _refused("Couldn't keep this film", exc)


@router.get("/{film_id}")
def studio_films_get(film_id: str) -> dict:
    from okuro.media import studio_film_plan

    got = studio_film_plan.view(film_id)
    if got is None:
        raise HTTPException(status_code=404, detail="there is no such film")
    return got


@router.post("/{film_id}/copy", status_code=201)
def studio_films_copy(film_id: str, body: Optional[FilmCopy] = None) -> dict:
    from okuro.media import studio_films

    try:
        got = studio_films.copy(film_id, body.name if body else None)
    except studio_films.FilmError as exc:
        raise _refused("Couldn't copy this film", exc)
    if got is None:
        raise HTTPException(status_code=404, detail="there is no such film")
    return got


@router.put("/{film_id}")
def studio_films_update(film_id: str, body: FilmUpdate) -> dict:
    from okuro.media import studio_film_plan, studio_films

    try:
        got = studio_films.update(film_id, body.version, body.name, body.cast, body.shots)
    except studio_films.FilmError as exc:
        raise _refused("Couldn't save this film", exc)
    except studio_films.FilmConflict as exc:
        raise _conflict(VERSION_CONFLICT, current=exc.current)
    if got is None:
        raise _missing(film_id)
    if got.get("flow_id"):
        # the film's flow follows the film, so its takes say what changed (stale)
        try:
            studio_film_plan.sync_flow(got, studio_film_plan.Port())
        except Exception as exc:  # noqa: BLE001 — saved; planned again when it runs
            log.warning("film %s saved, its flow not planned again: %s", film_id, exc)
    return got


@router.delete("/{film_id}")
def studio_films_delete(film_id: str) -> dict:
    from okuro.media import studio_films, studio_flows

    try:
        gone = studio_films.delete(film_id)
    except studio_flows.FlowConflict:
        raise _conflict(RUN_OPEN)
    if not gone:
        raise _missing(film_id)
    return {"deleted": film_id}


@router.post("/{film_id}/run", status_code=202)
def studio_films_run(film_id: str, body: Optional[FilmRun] = None) -> dict:
    from okuro.media import studio_film_plan

    try:
        return studio_film_plan.run(film_id, body.shots if body else "all")
    except Exception as exc:  # noqa: BLE001 — each refusal mapped, the rest raised
        raise _run_errors(exc, film_id, "Couldn't run these shots")


@router.post("/{film_id}/shots/{shot_id}/{step}/takes", status_code=202)
def studio_films_new_take(film_id: str, shot_id: str, step: str) -> dict:
    from okuro.media import studio_film_plan

    try:
        return studio_film_plan.new_take(film_id, shot_id, step)
    except Exception as exc:  # noqa: BLE001
        raise _run_errors(exc, film_id, "Couldn't make another take")


@router.post("/{film_id}/shots/{shot_id}/{step}/takes/{take_id}/{action}")
def studio_films_take(film_id: str, shot_id: str, step: str, take_id: str,
                      action: Literal["choose", "lock", "unlock"]) -> dict:
    from okuro.media import studio_film_plan

    try:
        return studio_film_plan.take_action(film_id, shot_id, step, take_id, action)
    except KeyError:
        from okuro.media import studio_films

        if studio_films.get(film_id) is None:
            raise _missing(film_id)
        raise HTTPException(status_code=404, detail="there is no such take of this shot")
    except Exception as exc:  # noqa: BLE001
        raise _run_errors(exc, film_id, "Couldn't change this take")
