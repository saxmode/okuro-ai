# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the model shelf's rules (okuro-produce plan 4697741f
#          M1): a Module's kinds (read, a draft edit, a proposal from its own
#          facts, the owner's confirm with edits), the owner's favourite per
#          (Module, kind), the bench per (Module, engine id), and the pick preview —
#          Make's own ladder for words, without a make. What M2-M4 build on.
#          Owner-only writes (confirm, favourite, bench) need the owner's web
#          UI session or the master API token (recipes_api.owner_caller); a
#          confirm may also carry a resolved gate the owner answered.
# index:
#   router  GET  /api/model-shelf/modules/{id}/kinds
#           PUT  /api/model-shelf/modules/{id}/kinds            (a draft: unconfirmed)
#           POST /api/model-shelf/modules/{id}/kinds/propose    (from the Module's data)
#           POST /api/model-shelf/modules/{id}/kinds/confirm    (owner / resolved gate)
#           PUT|DELETE /api/model-shelf/modules/{id}/favourites/{kind}   (owner)
#           GET  /api/model-shelf/modules/{id}/bench
#           PUT|DELETE /api/model-shelf/modules/{id}/bench/{engine}      (owner)
#           POST /api/model-shelf/pick   (which model a make of these words would run, and why;
#                                         may guess the kind — only for words the person typed)
#           GET  /api/model-shelf/pick?ability=&quality=&words=&kind=&engine=
#                                        (the same answer, READ ONLY: a remembered guess or unsure —
#                                         nothing is asked or stored; class A11)
#   M3 (shelf facts, ai_models/shelf_facts):
#           GET  /api/model-shelf/modules/{id}/facts            (one record per installed model)
#           GET  /api/model-shelf/models                        (every installed model, per Module)
#           GET  /api/model-shelf/modules/{id}/nudges           (the favourite nudge as data)
#           POST /api/model-shelf/modules/{id}/nudges/dismiss   (owner: away for 30 days)
#           GET|PUT|DELETE /api/model-shelf/modules/{id}/research/{engine}
#                                                (the Recipe <-> research report link; owner writes)
#           GET|PUT|DELETE /api/model-shelf/compare/{group}/pick (the owner's pick: a win)
#   M4a (the screens' backend half):
#           GET  /api/model-shelf/modules/{id}/shelf            (kinds + facts + nudges, one read)
#           GET  /api/model-shelf/modules/{id}/good-at/candidates?engine=
#                                                (lines QUOTED from the model's report)
#           PUT|DELETE /api/model-shelf/modules/{id}/good-at    (owner: confirm / trim / remove)
# AGENT_HEADER_END -->
"""/api/model-shelf — kinds, favourites, bench, and the pick preview.

Mounted in main.py BEFORE the Make routers: its prefix is its own, and the
route test on the real app (tests/media/test_model_shelf_api.py) proves each
literal path reaches its handler.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from okuro.notify.errors import plain_error

router = APIRouter(prefix="/api/model-shelf", tags=["model-shelf"])

#: Test seam: () -> the ability map (Make's engines; the live one by default).
AMAP: Optional[Callable[[], dict]] = None


def _amap() -> dict:
    if AMAP is not None:
        return AMAP()
    from okuro.ai_models.abilities import ability_map

    return ability_map()


def _fail(exc: Exception) -> HTTPException:
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import recipes as R

    if isinstance(exc, R.DecisionRefused):
        return plain_error(403, "Couldn't change this", exc, with_reason=True)
    if isinstance(exc, S.ProposalFailed):
        return plain_error(502, "Couldn't get a proposal right now", exc, with_reason=True)
    if isinstance(exc, S.ShelfRefused) and str(exc).startswith("there is no Module"):
        return plain_error(404, "Couldn't find this Module", exc, with_reason=True)
    return plain_error(409, "Couldn't change this", exc, with_reason=True)


def _owner(request: Request) -> dict:
    from okuro.orchestrator.api.recipes_api import owner_caller

    return owner_caller(request)


# --- kinds ----------------------------------------------------------------------------

@router.get("/modules/{module_id}/kinds")
def shelf_kinds(module_id: str) -> dict:
    """A Module's kinds in order, each with the owner's favourite, and
    whether the owner confirmed the list (until then: "kind: unsure")."""
    from okuro.ai_models import model_shelf as S

    try:
        return S.kinds_of(module_id)
    except S.ShelfRefused as exc:
        raise _fail(exc)


class KindsBody(BaseModel):
    #: [{name, description[, id]}] in order
    kinds: list[dict]


@router.put("/modules/{module_id}/kinds")
def shelf_kinds_put(module_id: str, body: KindsBody) -> dict:
    """Replace the list as a DRAFT — any change clears the confirmation."""
    from okuro.ai_models import model_shelf as S

    try:
        return S.put_kinds(module_id, body.kinds, actor="api")
    except S.ShelfRefused as exc:
        raise _fail(exc)


class ProposeBody(BaseModel):
    #: replace a list the owner already confirmed
    force: bool = False


@router.post("/modules/{module_id}/kinds/propose")
def shelf_kinds_propose(module_id: str, body: Optional[ProposeBody] = None) -> dict:
    """A draft list from the Module's own facts, through the bridge — what
    came back, never padded, unconfirmed (502 when nothing usable came)."""
    from okuro.ai_models import model_shelf as S

    try:
        return S.propose_kinds(module_id, force=bool(body and body.force), actor="api")
    except (S.ShelfRefused, S.ProposalFailed) as exc:
        raise _fail(exc)


class ConfirmBody(BaseModel):
    """The owner's edits (``kinds``; absent = the stored list) and exactly
    one of ``owner_action`` (master token) or ``decision_ref`` (a gate)."""
    kinds: Optional[list[dict]] = None
    decision_ref: Optional[str] = None
    owner_action: bool = False


@router.post("/modules/{module_id}/kinds/confirm")
def shelf_kinds_confirm(module_id: str, body: ConfirmBody, request: Request) -> dict:
    """The owner confirms the list (with edits) — the lever-vocabulary rule."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import recipes as R
    from okuro.orchestrator.api.recipes_api import _decision

    ref, surface, actor = _decision(request, body.decision_ref, body.owner_action)
    try:
        return S.confirm_kinds(module_id, ref, kinds=body.kinds, surface=surface, actor=actor)
    except (S.ShelfRefused, R.DecisionRefused) as exc:
        raise _fail(exc)


# --- favourites -------------------------------------------------------------------------

def _engines_of(module_id: str) -> Optional[set]:
    """The engine ids the ability map lists for this Module (None: not on it)."""
    for a in _amap().get("abilities") or []:
        if a.get("id") == module_id:
            return {e.get("id") for e in (a.get("details") or {}).get("engines") or []}
    return None


class FavouriteBody(BaseModel):
    engine: str


@router.put("/modules/{module_id}/favourites/{kind}")
def shelf_favourite_set(module_id: str, kind: str, body: FavouriteBody,
                        request: Request) -> dict:
    """The owner's favourite model for one kind (okuro never sets one)."""
    from okuro.ai_models import model_shelf as S

    _owner(request)
    try:
        return S.set_favourite(module_id, kind, body.engine,
                               engines=_engines_of(module_id) or set())
    except S.ShelfRefused as exc:
        raise _fail(exc)


@router.delete("/modules/{module_id}/favourites/{kind}")
def shelf_favourite_clear(module_id: str, kind: str, request: Request) -> dict:
    from okuro.ai_models import model_shelf as S

    _owner(request)
    try:
        return S.clear_favourite(module_id, kind)
    except S.ShelfRefused as exc:
        raise _fail(exc)


# --- the bench (per Module: owner decision 1c3348c3) ----------------------------------

@router.get("/modules/{module_id}/bench")
def shelf_bench(module_id: str) -> dict:
    """The engines the owner benched for this Module, oldest first."""
    from okuro.ai_models import model_shelf as S

    try:
        return {"module": module_id, "bench": S.bench_list(module_id)}
    except S.ShelfRefused as exc:
        raise _fail(exc)


@router.put("/modules/{module_id}/bench/{engine_id:path}")
def shelf_bench_set(module_id: str, engine_id: str, request: Request) -> dict:
    """Out of okuro's picks for this Module; still pickable by hand, still
    picked in every other Module it belongs to; files untouched. The engine
    must be one of the Module's (as for a favourite)."""
    from okuro.ai_models import model_shelf as S

    _owner(request)
    try:
        return S.bench(module_id, engine_id, engines=_engines_of(module_id) or set())
    except S.ShelfRefused as exc:
        raise _fail(exc)


@router.delete("/modules/{module_id}/bench/{engine_id:path}")
def shelf_bench_clear(module_id: str, engine_id: str, request: Request) -> dict:
    from okuro.ai_models import model_shelf as S

    _owner(request)
    try:
        return S.unbench(module_id, engine_id)
    except S.ShelfRefused as exc:
        raise _fail(exc)


# --- the pick preview -----------------------------------------------------------------

class PickBody(BaseModel):
    ability: str
    words: str = ""
    quality: str = "quick"
    #: the user's kind (else okuro guesses it from the words)
    kind: Optional[str] = None
    #: a pin for this make
    engine: Optional[str] = None
    #: the request's inputs (a picture / sound id: the run's mode)
    settings: Optional[dict[str, Any]] = None


@router.get("/pick")
def shelf_pick_read(ability: str, quality: str = "quick", words: str = "",
                    kind: Optional[str] = None, engine: Optional[str] = None) -> dict:
    """The pick preview, READ ONLY (class A11: opening a page never writes):
    Make's own ladder and the user's kind, else a guess REMEMBERED for these
    words — never a new guess, so no model is asked and nothing is stored.
    What a page asks for words it RESTORED (a stored Prompt on load) and for
    no words at all; the POST, which may guess and remember, is sent only for
    words the person typed."""
    return _pick(PickBody(ability=ability, words=words, quality=quality, kind=kind,
                          engine=engine), ask=False)


@router.post("/pick")
def shelf_pick(body: PickBody) -> dict:
    """Which model a make of these words would run, and why — Make's own
    ladder and kind guess (``media/make.pick_for``), without a make. The
    guess is remembered, so the make that follows reads the same answer.
    Inside an isolation it guesses nothing (kind unsure): no typed word
    reaches a model before the isolation's word check, which runs on the
    make (``isolation.words_passed``)."""
    return _pick(body, ask=True)


def _pick(body: PickBody, *, ask: bool) -> dict:
    from okuro.media import make

    amap = _amap()
    runnable = make.RUNNABLE + tuple(make.NEEDS) + tuple(make.data_modules())
    try:
        engine, pick, _ = make.pick_for(body.ability, body.words, body.quality, amap,
                                        kind=body.kind, engine=body.engine or None,
                                        given=body.settings or {}, runnable=runnable, ask=ask)
    except make.NotReady as exc:
        row = exc.ability
        raise HTTPException(status_code=409, detail={
            "state": row.get("state"), "reason": row.get("reason"),
            "message": row.get("message"), "ability": row.get("id")})
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown ability {body.ability!r}")
    except ValueError as exc:
        raise plain_error(400, "Couldn't pick a model for this", exc, with_reason=True)
    return {"ability": body.ability, "quality": body.quality, "pick": pick}


# --- M3: shelf facts, the research link, wins, the favourite nudge --------------------

def _owner_ref(request: Request) -> tuple[str, str]:
    """(decision_ref, actor) of the owner's own action — or 403."""
    from okuro.ai_models import recipes as R

    who = _owner(request)
    return R.owner_token(who["surface"]), who["actor"]


@router.get("/modules/{module_id}/facts")
def shelf_facts(module_id: str, last: Optional[int] = None) -> dict:
    """What okuro knows about each installed model of this Module, from
    records only: good-at (its research report, else "not researched yet"),
    weaknesses (its Recipe), the owner's thumbs per kind, speed (the
    ask-first reader), last results, bench, favourite kinds, wins per kind."""
    from okuro.ai_models import shelf_facts as F

    try:
        return F.module_facts(module_id, amap=_amap(),
                              last=F.LAST_RESULTS if last is None else last)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"there is no Module {module_id!r} on Make")


@router.get("/models")
def shelf_models(last: Optional[int] = None) -> dict:
    """Every installed model across the Modules, with its facts per Module
    it serves (the Models page)."""
    from okuro.ai_models import shelf_facts as F

    return F.models(amap=_amap(), last=F.LAST_RESULTS if last is None else last)


@router.get("/modules/{module_id}/nudges")
def shelf_nudges(module_id: str) -> dict:
    """The favourite nudges of this Module and the rule they follow — okuro
    suggests, the owner accepts with the call each nudge carries."""
    from okuro.ai_models import shelf_facts as F

    try:
        return F.nudges(module_id, amap=_amap())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"there is no Module {module_id!r} on Make")


class DismissBody(BaseModel):
    kind: str
    model: str


@router.post("/modules/{module_id}/nudges/dismiss")
def shelf_nudge_dismiss(module_id: str, body: DismissBody, request: Request) -> dict:
    """The owner says "not now": this nudge stays away for the rule's days."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    ref, actor = _owner_ref(request)
    try:
        return F.dismiss_nudge(module_id, body.kind, body.model, decision_ref=ref, actor=actor)
    except S.ShelfRefused as exc:
        raise _fail(exc)


@router.get("/modules/{module_id}/research/{engine_id:path}")
def shelf_research(module_id: str, engine_id: str) -> dict:
    """What the shelf says the model is good at, and the report behind it."""
    from okuro.ai_models import shelf_facts as F

    return {"module": module_id, "model": engine_id,
            "good_at": F.research_of(module_id, engine_id)}


class ResearchBody(BaseModel):
    #: the research report (an artifact id)
    report: str
    #: the lines taken from it, each as the report says it
    good_at: list[str] = []


@router.put("/modules/{module_id}/research/{engine_id:path}")
def shelf_research_link(module_id: str, engine_id: str, body: ResearchBody,
                        request: Request) -> dict:
    """Link the model's Recipe to its research report with the good-at lines
    taken from it (409 for a line the report does not say)."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    ref, actor = _owner_ref(request)
    try:
        got = F.link_research(module_id, engine_id, body.report, body.good_at,
                              decision_ref=ref, actor=actor)
    except S.ShelfRefused as exc:
        raise _fail(exc)
    return {"module": module_id, "model": engine_id, "good_at": got}


@router.delete("/modules/{module_id}/research/{engine_id:path}")
def shelf_research_unlink(module_id: str, engine_id: str, request: Request) -> dict:
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    ref, actor = _owner_ref(request)
    try:
        got = F.unlink_research(module_id, engine_id, decision_ref=ref, actor=actor)
    except S.ShelfRefused as exc:
        raise _fail(exc)
    return {"module": module_id, "model": engine_id, "good_at": got}


@router.get("/compare/{group}/pick")
def shelf_compare_pick(group: str) -> dict:
    """The owner's pick in one compare group (``picked`` None: none yet)."""
    from okuro.ai_models.better import compare_pick_of

    return compare_pick_of(group)


class PickInCompareBody(BaseModel):
    asset: str


@router.put("/compare/{group}/pick")
def shelf_compare_pick_set(group: str, body: PickInCompareBody, request: Request) -> dict:
    """The owner picks the result he prefers in one compare group — a win
    for its model (one pick per group; another pick moves it)."""
    from okuro.ai_models.better import pick_in_compare

    _owner(request)
    try:
        return pick_in_compare(group, body.asset)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown item")
    except ValueError as exc:
        raise plain_error(409, "Couldn't save this pick", exc, with_reason=True)


@router.delete("/compare/{group}/pick")
def shelf_compare_pick_clear(group: str, request: Request) -> dict:
    from okuro.ai_models.better import pick_in_compare

    _owner(request)
    return pick_in_compare(group, None)


# --- M4a: one read for a Module's shelf; good-at lines quoted from the report ----------

@router.get("/modules/{module_id}/shelf")
def shelf_one(module_id: str, last: Optional[int] = None) -> dict:
    """A Module's whole shelf in one read — the readers of GET .../kinds,
    .../facts and .../nudges composed over ONE ability map, nothing derived:
    ``{module, name, kinds: <kinds body>, models: <facts models>, nudges:
    <nudges body>}``."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    amap = _amap()
    try:
        facts = F.module_facts(module_id, amap=amap,
                               last=F.LAST_RESULTS if last is None else last)
        nudges = F.nudges(module_id, amap=amap)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"there is no Module {module_id!r} on Make")
    try:
        kinds = S.kinds_of(module_id)
    except S.ShelfRefused as exc:
        raise _fail(exc)
    return {"module": facts["module"], "name": facts["name"], "kinds": kinds,
            "models": facts["models"], "nudges": nudges}


@router.get("/modules/{module_id}/good-at/candidates")
def shelf_good_at_candidates(module_id: str, engine: str) -> dict:
    """The good-at lines okuro offers for one model: sentences QUOTED from its
    research report (exact substrings, each with its section and anchor) —
    "not researched yet" only when it has no report. No language model."""
    from okuro.ai_models import shelf_facts as F

    return F.good_at_candidates(module_id, engine)


class GoodAtLine(BaseModel):
    #: the line, as the report says it (a quote or a trimmed quote)
    text: str
    section: Optional[str] = None
    anchor: Optional[str] = None


class GoodAtBody(BaseModel):
    engine: str
    lines: list[GoodAtLine] = []


@router.put("/modules/{module_id}/good-at")
def shelf_good_at_confirm(module_id: str, body: GoodAtBody, request: Request) -> dict:
    """The owner confirms (or trims) quoted lines — stored with the report,
    their section and anchor by the research link's one writer (409 for a
    line the report does not say, or a model with no report)."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    ref, actor = _owner_ref(request)
    try:
        return F.confirm_good_at(module_id, body.engine, [x.model_dump() for x in body.lines],
                                 decision_ref=ref, actor=actor)
    except S.ShelfRefused as exc:
        raise _fail(exc)


@router.delete("/modules/{module_id}/good-at")
def shelf_good_at_remove(module_id: str, engine: str, request: Request) -> dict:
    """The owner removes the model's good-at lines."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import shelf_facts as F

    ref, actor = _owner_ref(request)
    try:
        return F.remove_good_at(module_id, engine, decision_ref=ref, actor=actor)
    except S.ShelfRefused as exc:
        raise _fail(exc)
