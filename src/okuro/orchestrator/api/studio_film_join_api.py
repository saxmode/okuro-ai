# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of JOINING A FILM (Film plan A4, media/studio_film_join):
#          a film's locked clips, in shot order, into one Made clip — a new
#          version per cut. Under /api/make on purpose: a PRODUCE path, so a join
#          started inside an isolation runs and stores there. Only maps errors.
# index:
#   router  GET /api/make/films/{id}/join -> {complete, missing[n], key, job{id, state, reason,
#               not_before} | null, joining, versions[{asset, version, made_at, duration_s,
#               shots, matches, url}], current, can_join, says} · 404
#           POST /api/make/films/{id}/join -> 202 {job_id, kind, label, status, poll, key, shots}
#               (follow it with GET /api/jobs/{job_id}); 409 {code: cut_incomplete | clip_missing,
#               error, shots[n]} · {code: busy, error, job_id} · {code: joined, error, version,
#               asset} · {code: read_only_normal | other_scope, …} · {code: not_started, error} · 404
# AGENT_HEADER_END -->
"""/api/make/films/{id}/join — a film's locked shots joined into one clip."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/make/films", tags=["studio"])


def _missing(film_id: str) -> HTTPException:
    from okuro.orchestrator.api.studio_films_api import _missing as films_missing

    return films_missing(film_id)


@router.get("/{film_id}/join")
def studio_film_join_get(film_id: str) -> dict:
    from okuro.media import studio_film_join as FJ

    got = FJ.view(film_id)
    if got is None:
        raise HTTPException(status_code=404, detail="there is no such film")
    return got


@router.post("/{film_id}/join", status_code=202)
def studio_film_join_start(film_id: str) -> dict:
    from okuro.extensions.isolation import READ_ONLY_NORMAL, ReadOnlyNormal
    from okuro.jobs.kinds import JobRefused
    from okuro.media import studio_film_join as FJ
    from okuro.orchestrator.api.studio_films_api import _conflict

    try:
        return FJ.start(film_id)
    except ReadOnlyNormal as exc:
        raise _conflict(READ_ONLY_NORMAL, ids=exc.ids)
    except KeyError:
        raise _missing(film_id)
    except FJ.JoinRefused as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "error": exc.says,
                                                     "shots": exc.shots, **exc.extra})
    except JobRefused as exc:
        raise HTTPException(status_code=409, detail={"code": "not_started", "error": str(exc)})
