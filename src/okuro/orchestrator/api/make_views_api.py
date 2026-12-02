# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of MAKE VIEWS (media/views): one request makes a set of
#          views of one picture (front, half-right, right, back, left, half-left
#          by default) with the same model. Under /api/make on purpose: a PRODUCE
#          path (extensions/web.py PRODUCE_PATHS), so inside an isolation the set
#          runs on its queue, lands in its Made and joins its kept thing. This
#          module only maps the media layer's refusals to HTTP.
# index:
#   router  GET  /api/make/views/plan?asset=|cast= -> {module, engine, engine_name,
#                rule, says, mechanism, mechanism_says, refs, angles[{side, label,
#                ticked}], frame, words, room, asset, cast}
#           POST /api/make/views {asset? | cast?, keep?{name, role?, facts?}, sides?,
#                height?, words?} -> 202 {views{set, total, mechanism, since, cast,
#                engine, rule, says}, jobs[job]}; 422 a set okuro will not make;
#                400 a view Make refuses; 409 the Edit cannot run now
#           GET  /api/make/views/{set}?since= -> {set, total, mechanism, cast, of,
#                frame, views[{index, side, label, state, job, asset, pct, message,
#                error}]} · 404
# AGENT_HEADER_END -->
"""/api/make/views — a set of views of one picture, one model."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from okuro.notify.errors import plain_error
from okuro.orchestrator.api.make_api import _not_ready, _who_asks

router = APIRouter(prefix="/api/make/views", tags=["make"], dependencies=[Depends(_who_asks)])


class ViewsBody(BaseModel):
    #: the picture (a Made item id); or ``cast`` — a kept thing's main picture
    asset: Optional[str] = None
    cast: Optional[str] = None
    #: keep the picture first as a new kept thing: {name, role?, facts?}
    keep: Optional[dict[str, Any]] = None
    #: the ticked angles (okuro's frame, the subject's own side); absent = the six
    sides: Optional[list[Any]] = None
    height: Optional[int] = None
    words: Optional[str] = None


@router.get("/plan")
def make_views_plan(asset: Optional[str] = Query(None), cast: Optional[str] = Query(None)) -> dict:
    from okuro.media import views

    if not asset and not cast:
        raise HTTPException(status_code=422, detail="name the picture or the kept thing")
    try:
        return views.plan(asset, cast=cast)
    except views.ViewsError as exc:
        raise plain_error(422, "Couldn't make views of this", exc, with_reason=True)


@router.post("", status_code=202)
def make_views_submit(body: ViewsBody) -> dict:
    from okuro.media import make, studio_cast, views

    if not body.asset and not body.cast:
        raise HTTPException(status_code=422, detail="name the picture or the kept thing")
    try:
        out = views.submit(body.asset, cast=body.cast, keep=body.keep, sides=body.sides,
                           height=body.height, words=body.words)
    except make.NotReady as exc:
        raise _not_ready(exc)
    except (views.ViewsError, studio_cast.CastError) as exc:
        raise plain_error(422, "Couldn't make views of this", exc, with_reason=True)
    except ValueError as exc:
        raise plain_error(400, "Couldn't start these views", exc, with_reason=True)
    return {"views": out["views"],
            "jobs": [j.to_dict(ahead=make.QUEUE.ahead_of(j.id)) for j in out["jobs"]]}


@router.get("/{set_id}")
def make_views_status(set_id: str, since: Optional[float] = Query(None)) -> dict:
    from okuro.media import views

    try:
        return views.status(set_id, since=since)
    except KeyError:
        raise HTTPException(status_code=404, detail="there is no such set of views here")
