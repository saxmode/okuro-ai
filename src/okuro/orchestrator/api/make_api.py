# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of PRODUCE's Make and Made tabs. Make: the page's one
#          read (abilities, set-up offers, measured estimates, the line),
#          submit a request, follow and cancel it, and the item actions (Make
#          again / Make more like this / Animate longer). Made: the one library
#          of every result, filtered in the user's words, searchable.
# index:
#   router_make  GET /api/make (abilities[].models: the model chips) ·
#                GET + POST /api/make/estimate (POST takes ``engines``: per_model +
#                one load each) · POST /api/make (body ``kind`` optional;
#                ``engines`` 2+ = one make per model, {jobs, compare}; every job
#                answer carries ``pick``: the model and why — M1; ``from_asset``
#                = Open in Make: that item's Recipe version pinned while ``engine``
#                is its model — owner 2026-11-04)
#                POST /api/make/input (a dropped picture / sound / video; inside an
#                isolation its input check looks first — isolation.check_upload)
#                GET /api/make/running (?done_since=: every job of Make — this
#                queue's makes + the list runs — with counts, items, time left; media/make_running)
#                GET /api/make/jobs · GET /api/make/jobs/{id} · POST /api/make/jobs/{id}/cancel
#                POST /api/make/jobs/{id}/pause|resume|skip · POST /api/make/jobs/remove
#                {ids} (the owner's controls on a bar — owner 2026-11-04)
#                POST /api/make/from/{asset_id} (again · more · longer · change · edit;
#                change / edit take {"note"} — owner decision C; compare takes
#                {"engines"}: "Try other models", the item index 0 — model shelf M2,
#                _compared; POST /api/make/estimate ``from_asset`` asks first;
#                model shelf M5: change + {"format"} = "Re-make as <format>" (same
#                words + seed, a NEW result), extend + {"format"} = keep the picture,
#                extend it — only while a live Module can, else 404)
#                GET /api/make/from/{asset_id}/formats (the Module's own formats, the
#                result's values, remake, extend_available — M5)
#                more + {"note"?, "count"?} = "More of this" (owner 2026-11-03: same
#                model + Recipe version, 1–32 results, each its own prompt) ·
#                GET /api/make/from/{asset_id}/more (its dialog, prefilled) ·
#                POST /api/make/jobs/{id}/retry (the same request of a failed make)
#                POST /api/make/research (the research chip: the words' terms, stored or
#                new — owner 2026-11-03; POST /api/make, more and its prefill carry
#                the chip's choice / view) · GET /api/make/research?words= (the same
#                chip, read only: the terms already found, ``asked`` false when never
#                asked — restored words; class A11, opening a page never writes)
#   router_made  GET /api/made (items carry their Prompt Set run links, `groups`
#                the summaries of those runs — P5; model chips: items carry
#                `pick` + `compare`, summaries `engines`) · GET /api/made/groups/{run_id}
#                (one run's Made group, row order; items carry `engine`) ·
#                GET /api/made/compare/{group} (one make of several models,
#                index order — model chips) · GET /api/made/{asset_id}
#                GET /api/made/{asset_id}/derived (what okuro derived from it for its
#                own use — a reading's transcript or frame; never listed in Made)
#                POST /api/made/{asset_id}/rating
#                POST /api/made/{asset_id}/comment (a free-text verdict, R5)
#                POST /api/made/{asset_id}/tweak-run (same-seed re-run with lever
#                values, levers W1-runs) · GET /api/made/{asset_id}/tweaks (its group)
#                Made folders (media/made_folders; GET /api/made takes ``folder`` /
#                ``tries``): GET + POST /api/made/folders · PATCH + DELETE
#                /api/made/folders/{id} · POST /api/made/folders/put ·
#                GET /api/made/folders/{id}/ids · GET /api/made/tries/{engine}/ids
#                (both {ids, models: {id: model}} — what a drop of it moves)
#                Made runs (media/made_runs; each takes the view: filter, q, folder,
#                tries; folder "run:<key>" = one run): GET /api/made/runs (a page of
#                RUNS after a keyset cursor, each with its name, models and first
#                results) · GET /api/made/runs/{key} (one run's next results) ·
#                GET /api/made/runs/{key}/details (its name, models, prompts to
#                reuse) · GET /api/made/runs/{key}/ids ·
#                GET /api/made/sequence?id=&run= (the lightbox's place in the whole view)
#                Made playlists (media/made_playlists; clips only, per scope): GET + POST
#                /api/made/playlists · GET + PATCH + DELETE /api/made/playlists/{id}
#                (PATCH takes ``name`` and/or ``ids`` — reorder, remove) · POST
#                /api/made/playlists/{id}/items (add the clips among ``ids``, skip the rest)
#                Inside an isolation every Made listing also reads normal okuro
#                (read through: items `from_scope: "normal"`, `read_only: true` —
#                media/made_scope); ``own=1`` = the scope's own only. A write naming
#                such an item answers 409 read_only_normal (the app's handler,
#                extensions/web.read_only_refused).
# AGENT_HEADER_END -->
"""/api/make + /api/made — PRODUCE (Make · Made).

Make SAYS which model it ran and why (model shelf M1, owner decision
a53b0c2e — this replaces the 2026-10-14 rule "nothing names an engine okuro
picked"): every job answer carries ``pick`` {model, name, kind, kind_name,
kind_by, rule, says} and the result records ``meta.run.pick``. Which model
runs is Make's ladder (``media/make.pick_engine``: the pin, the owner's
favourite for the kind, okuro's suggestion — never a benched model); a
request may name the user's kind (``kind``). The ability card's own words
(label, message, state) still name no model; the user's OWN engines are
offered by name as before. Model chips (owner decisions 672cee4e, 6c6c7dd8):
each ability lists its READY models (``models``), a make may name several
(``engines``), an estimate may time several, and a Made item says which model
made it and why (``pick``) and its place in a make of several (``compare``).
Generation runs through okuro's existing paths.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from okuro.notify.errors import plain_error

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


async def _who_asks(request: Request):
    """WHO asks, for every make a /api/make request creates (owner 2026-11-06:
    "I don't see who started it"): the browser or program behind the
    connection — a person at a page (a browser, the LAN proxy, another
    device), or a local program by its job / task / agent session
    (``door_caller.who_is``). Bound as a resolver, looked up only when a make is
    actually created (make.origin_now), so a read costs nothing."""
    from okuro.media import make

    client = request.client
    server = request.scope.get("server") or (None, None)

    def resolve() -> dict:
        host = str(client.host if client else "")
        if host not in _LOOPBACK and not host.startswith("::ffff:127."):
            return {"by": "page", "from": host or None}
        from okuro.inference.door_caller import who_is

        return make.origin_of_process(who_is(int(client.port), int(server[1] or 0)))

    token = make.current_origin.set(resolve)
    try:
        yield
    finally:
        make.current_origin.reset(token)


router_make = APIRouter(prefix="/api/make", tags=["make"], dependencies=[Depends(_who_asks)])
router_made = APIRouter(prefix="/api/made", tags=["made"], dependencies=[Depends(_who_asks)])


def _not_ready(exc) -> HTTPException:
    from okuro.media import make

    row = exc.ability
    offer = make._setup_offer(row) if row.get("state") != "ready" else None
    return HTTPException(status_code=409, detail={
        "state": row.get("state"), "label": row.get("label"),
        "message": row.get("message"), "ability": row.get("id"),
        "name": row.get("name"), "setup": offer})


@router_make.get("")
def make_state() -> dict:
    """Abilities with state + set-up offer + measured estimates, and the line."""
    from okuro.media import make

    return make.state()


class PromptAssistantSwitch(BaseModel):
    """Make's switch: write prompts with the local prompt assistant."""

    on: bool


@router_make.get("/prompt-assistant")
def prompt_assistant_state() -> dict:
    """What Make's switch shows: on, the model registered (or ``missing``), or
    the isolation that always writes locally (inference/prompt_assistant)."""
    from okuro.inference.prompt_assistant import state

    return state()


@router_make.put("/prompt-assistant")
def prompt_assistant_switch(body: PromptAssistantSwitch) -> dict:
    """Move Make's switch; 409 with no model registered, or inside an isolation."""
    from okuro.inference.prompt_assistant import Refused, set_on

    try:
        return set_on(body.on)
    except Refused as exc:
        raise plain_error(409, "Couldn't change this", exc, with_reason=True)


@router_make.get("/estimate")
def make_estimate(ability: str, quality: str = "quick", words: str = "",
                  seconds: Optional[int] = None, input: Optional[str] = None,
                  shape: Optional[str] = None, count: Optional[int] = None,
                  engine: Optional[str] = None) -> dict:
    """Seconds on this computer from measured speed, or ``seconds: null``.
    ``input`` = a dropped file's id (Listen's time grows with its length;
    Shape from a given picture skips drawing one). Draw: ``shape`` and
    ``count``; any other Module that offers counts: ``count`` (one result's
    measured time, that many times); ``engine`` = one of the user's own
    engines."""
    return _estimate(ability=ability, quality=quality, words=words, seconds=seconds,
                     input=input, shape=shape, count=count, engine=engine)


class EstimateBody(BaseModel):
    """GET /api/make/estimate's fields as a body, plus ``engines``."""

    ability: str
    quality: str = "quick"
    words: str = ""
    seconds: Optional[int] = None
    input: Optional[str] = None
    shape: Optional[str] = None
    count: Optional[int] = None
    engine: Optional[str] = None
    #: model chips: the active chips — the time of one make on each of them
    engines: Optional[list[str]] = None
    #: model shelf M2: a Made item — the time of "Try other models" on it
    #: (``engines``), its own request deciding words, settings and quality
    from_asset: Optional[str] = None


@router_make.post("/estimate")
def make_estimate_post(body: EstimateBody) -> dict:
    """The estimate GET gives; with ``engines`` (the active model chips) the
    time of one make on EACH: ``per_model`` [{model, name, seconds, basis,
    load_s, price}] and ``seconds`` = their sum, one after another on one
    GPU, plus one measured model load each — null when any model's time is
    unknown (``basis`` says which, and names a load never measured).
    ``start_seconds`` is then null: the loads are inside ``seconds``.

    Model shelf M2: ``from_asset`` = the ask-first question of "Try other
    models" on that item — exactly the request POST /api/make/from/{id}
    ?action=compare would queue (``make.compare_from_asset``), timed on
    ``engines``; nothing is queued. ``ability`` must be the item's Module
    (400 otherwise), 404 for an unknown item, 409 for a try that cannot
    run (the item's own model, no model, no recipe)."""
    if body.from_asset:
        return _estimate_from(body)
    return _estimate(**body.model_dump(exclude={"from_asset"}))


def _estimate_from(body: EstimateBody) -> dict:
    from okuro.ai_models.abilities import ability_map
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(body.from_asset)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item")
    try:
        req = make.compare_from_asset(row, body.engines)
        if not req["engines"]:
            raise ValueError("say which models to try")
    except ValueError as exc:
        raise plain_error(409, "Couldn't time this from that item", exc, with_reason=True)
    if req["ability"] != body.ability:
        raise plain_error(400, "Couldn't time this from that item",
                          ValueError(f"that item was made by {req['ability']}, "
                                     f"not {body.ability}"), with_reason=True)
    many = make.estimate_many(req["ability"], req["quality"], req["engines"],
                              amap=ability_map(), settings=req["settings"], words=req["words"])
    return {"ability": req["ability"], "quality": req["quality"],
            "settings": make.settings_for(req["ability"], req["quality"], req["settings"]),
            "seconds": many["seconds"], "basis": many["basis"], "start_seconds": None,
            "per_model": many["per_model"]}


def _estimate(*, ability: str, quality: str, words: str, seconds: Optional[int],
              input: Optional[str], shape: Optional[str], count: Optional[int],
              engine: Optional[str], engines: Optional[list[str]] = None) -> dict:
    from okuro.ai_models.abilities import ability_map
    from okuro.media import make

    settings: dict = {"seconds": seconds} if seconds else {}
    if input:
        settings["audio" if make.NEEDS.get(ability) == "sound" else "image"] = input
    if ability == "draw":
        settings.update({k: v for k, v in (("shape", shape), ("count", count)) if v})
    elif count and count > 1:
        settings["count"] = count       # several results of another kind (counts_for)
    settings = settings or None
    amap = ability_map()
    run = make.settings_for(ability, quality, settings)
    if engines:
        many = make.estimate_many(ability, quality, list(engines), amap=amap,
                                  settings=settings, words=words)
        return {"ability": ability, "quality": quality, "settings": run,
                "seconds": many["seconds"], "basis": many["basis"],
                "start_seconds": None, "per_model": many["per_model"]}
    est = make.estimate(ability, quality, amap=amap, settings=settings, words=words,
                        engine=engine)
    start = None
    try:
        eng = engine or make.choose_engine(ability, quality, amap)
        start = make.start_estimate(ability, eng)
    except (make.NotReady, KeyError):
        start = None
    return {"ability": ability, "quality": quality,
            "settings": run,
            "seconds": est["seconds"] if est else None,
            "basis": est["basis"] if est else None,
            "start_seconds": start["seconds"] if start else None}


class MakeBody(BaseModel):
    words: str
    ability: str
    quality: str = "quick"
    settings: Optional[dict] = None
    seed: Optional[int] = None
    #: one of the user's own engines (``own_engines`` in GET /api/make)
    engine: Optional[str] = None
    #: {lever_id: value} — the only model settings Make takes; checked
    #: against the Recipe version that runs (levers W1-runs)
    lever_values: Optional[dict] = None
    #: camera v1 (inference/camera.py): {"v": 1, "shot": {...} | "move": {...},
    #: "set": [...]}; absent = no camera, the request as before. Checked at
    #: submit (400 with the reason); the Recipe's own camera block tells it
    camera: Optional[dict] = None
    #: model shelf M1: the kind the user chose (an id of the Module's
    #: confirmed kinds); absent = okuro guesses it from the words
    kind: Optional[str] = None
    #: model chips: TWO or more active chips — one make on each (``engine``
    #: stays the field for exactly one)
    engines: Optional[list[str]] = None
    #: research before writing (owner 2026-11-03): the chip's choice —
    #: {"terms", "search", "deepen"} or {"off": true}; absent = okuro decides
    research: Optional[dict] = None
    #: Open in Make (owner 2026-11-04): the Made result the box was filled
    #: from — its Recipe version is pinned while ``engine`` is still the
    #: model that made it (make.open_pin; another model drops the pin)
    from_asset: Optional[str] = None
    #: Studio v2: the opaque ticket id POST /api/make/translate answered
    #: (``preview``). The server loads its own ticket from this scope's store;
    #: when this request is still the one it previewed, the make sends exactly
    #: the previewed words and reuses its research. Anything else (unknown,
    #: expired, another scope's, another request, not an id) is ignored — never
    #: an error. Only for one model (``engine``), not for ``engines``
    preview: Optional[Any] = None


# --- camera (okuro-produce camera slice) -------------------------------------------------

@router_make.get("/camera")
def make_camera_vocabulary() -> dict:
    """The camera vocabulary the Make page draws its control from (inference/camera:
    sizes, side and height steps, lens stops, badges) and the 26-shot library of
    inference/camera_shots. Model-neutral: nothing here names a model."""
    from okuro.inference import camera, camera_shots

    return {**camera.vocabulary(), "shots": camera_shots.SHOTS}


class CameraReadBody(BaseModel):
    ability: str
    #: the model whose Recipe tells the camera; absent = plain English for any model
    engine: Optional[str] = None
    camera: dict


@router_make.post("/camera/read")
def make_camera_read(body: CameraReadBody) -> dict:
    """What a camera will say, before the Make: the plain-English sentence and, per
    attribute, the badge (exact / close / words / none) with its note, read from
    the Recipe of ``engine`` (its ``camera`` group), else the generic English.
    400 with the reason for a camera okuro cannot use."""
    from okuro.inference import camera
    from okuro.media import make

    try:
        cam = make.camera_checked(body.ability, body.camera)
        rec = make.graph_recipe(body.ability, body.engine) if body.engine else None
        if body.engine:
            # the same refusal submit makes: the chip must not read "by words" for a model that
            # cannot carry a camera at all
            why = make.camera_route_refusal(rec)
            if why:
                raise ValueError(why)
        block = camera.check_block((rec or {}).get("camera"))
    except ValueError as exc:
        raise plain_error(400, "Couldn't read this camera", exc, with_reason=True)
    out = camera.render(cam, block)
    return {"camera": cam, "for": body.engine if rec else None, **out,
            "has_block": bool(block)}


def _open_pin(body: "MakeBody") -> Optional[dict]:
    """The Recipe version Open in Make pins (read from the item's own record)."""
    if not body.from_asset:
        return None
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(body.from_asset)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item to make from")
    return make.open_pin(row, body.engine) if not body.engines else None


@router_make.post("", status_code=202)
def make_submit(body: MakeBody) -> dict:
    """Queue one request. 409 + the ability's state/set-up offer when it cannot
    run now (the page shows the inline set-up card from it). The answer's
    ``pick`` names the model that runs and why (model shelf M1).

    Model chips: ``engines`` (two or more) = one make on EACH model — the
    same words and settings, ONE seed, each a pin through the same gate —
    answered ``{"jobs": [job …], "compare": {group, total}}``; each job
    carries ``compare`` {group, index, total}. One model that cannot run
    starts none (400).

    Open in Make (owner 2026-11-04): ``from_asset`` = the Made result the box
    was filled from; its Recipe version is pinned while ``engine`` is still
    its model. The edited request is a NEW request through the same submit
    (an isolation's word check reads the edited words)."""
    from okuro.media import make

    pin = _open_pin(body)
    try:
        if body.engines is not None:
            if body.engine:
                raise ValueError("name the models in engines, or ONE model in engine — "
                                 "not both")
            out = make.QUEUE.submit_many(ability=body.ability, words=body.words,
                                         engines=list(body.engines), quality=body.quality,
                                         settings=body.settings, seed=body.seed,
                                         lever_values=body.lever_values or None,
                                         camera=body.camera or None,
                                         kind=body.kind or None, research=body.research)
            return {"jobs": [j.to_dict(ahead=make.QUEUE.ahead_of(j.id)) for j in out["jobs"]],
                    "compare": out["compare"]}
        job = make.QUEUE.submit(ability=body.ability, words=body.words,
                                quality=body.quality, settings=body.settings,
                                seed=body.seed, engine=body.engine or None,
                                lever_values=body.lever_values or None,
                                camera=body.camera or None,
                                kind=body.kind or None, research=body.research,
                                preview=body.preview,
                                **({"recipe_pin": pin} if pin else {}))
    except make.NotReady as exc:
        raise _not_ready(exc)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown ability {body.ability!r}")
    except ValueError as exc:
        raise plain_error(400, "Couldn't start this", exc, with_reason=True)
    return job.to_dict(ahead=make.QUEUE.ahead_of(job.id))


def _compared(out: dict) -> dict:
    """POST /api/make/from/{id}?action=compare — "Try other models" (model
    shelf M2, owner decision 8e360ef3 place 3), body ``{"engines": [...]}``
    (one or more other models of the item's Module): the item's own words,
    settings, seed and kind on each (``make.compare_from_asset``), ONE new
    compare group whose index 0 is the item itself — joined at once, never
    made again — answered like a make of several models: ``{"jobs": [job …],
    "compare": {group, total}}``. Ask first with POST /api/make/estimate
    ``from_asset``. One model that cannot run queues nothing (409)."""
    from okuro.media import make

    return {"jobs": [j.to_dict(ahead=make.QUEUE.ahead_of(j.id)) for j in out["jobs"]],
            "compare": out["compare"]}


#: Largest file Make takes (a long recording or a phone video).
MAX_INPUT_BYTES = 2 * 1024 ** 3


@router_make.post("/input", status_code=201)
async def make_input(file: UploadFile = File(...)) -> dict:
    """A file dropped on Make — a picture (See, Shape) or a sound / video
    (Listen). Kept as an input, never listed in Made. Inside an isolated
    scope its input check looks at it first (isolation.check_upload): a
    refusal keeps nothing (400)."""
    from okuro.extensions import isolation
    from okuro.media import make

    data = await file.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail="the file is larger than 2 GB")
    try:
        # a look may load a model (seconds to minutes): off the event loop, in
        # the request's own scope (the worker thread copies its context)
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(isolation.check_upload, data,
                                filename=file.filename or "file", mime=file.content_type)
    except ValueError as exc:
        raise plain_error(400, "Couldn't add this file", exc, with_reason=True)
    try:
        return make.save_input(data, filename=file.filename or "file",
                               mime=file.content_type)
    except ValueError as exc:
        raise plain_error(415, "Couldn't add this file", exc, with_reason=True)


class FromBody(BaseModel):
    #: change / edit: the owner's note — what should change
    note: Optional[str] = None
    #: compare ("Try other models", model shelf M2): the other models, one or more
    engines: Optional[list[str]] = None
    #: model shelf M5 — change: re-make in this format ({param: value} of the
    #: Module's own formats); extend: the format to extend the picture to
    format: Optional[dict] = None
    #: more ("More of this", owner 2026-11-03): how many results, 1–32 — each
    #: its own job, Made item, seed and prompt
    count: Optional[int] = None
    #: more: the research chip's choice (as POST /api/make's ``research``)
    research: Optional[dict] = None
    #: more: "new prompts" — the takes are a new set, never the remembered ones
    fresh: Optional[bool] = None


@router_make.post("/from/{asset_id}", status_code=202)
def make_from(asset_id: str,
              action: str = Query(..., pattern="^(again|more|longer|change|edit|compare|extend)$"),
              body: Optional[FromBody] = None) -> dict:
    """Make again (same words and settings, a NEW seed — owner decision
    2026-10-18) · animate longer (a clip twice as long). An identical request
    answers with the existing item (job ``served: "made"``), nothing new is
    stored.

    ``more`` = "More of this" (owner 2026-11-03), what its dialog sends:
    ``{"note"?, "count"?}`` — the same model and Recipe version (pinned), the
    person's words, settings, levers and kind, a new seed each; a note works
    in like "Change it"; ``count`` (1–32) results, each its own job, Made item
    and prompt. The answer is the first job plus ``jobs`` (every one) and
    ``more`` ({group, total}, None for one).

    The ONE "Change" entry (owner decision C) — both take ``{"note"}``:
    ``change`` = "Change it" (the note worked into the words by the Recipe's
    translator; same seed, inputs and Recipe version), ``edit`` = "Edit this"
    (the result + the note to the live Edit of its kind). Their answer adds
    ``says``: what the way does, in plain words (the item's ``change_ways``).

    Model shelf M5 (owner decision 8e360ef3): ``change`` with ``{"format":
    {param: value}}`` (+ an optional note) = "Re-make as <format>" — a NEW
    result from the same words and the SAME seed on the same model, in the
    Module's own format (GET …/formats lists them); ``extend`` with
    ``{"format"}`` = keep the picture and extend it, only while a live Module
    can (404 otherwise — the option is absent). Both answer ``says`` and
    the job's ``run_changes`` (recorded as meta.run.changes)."""
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(asset_id)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item")
    note = body.note if body else None
    fmt = body.format if body else None
    try:
        if action == make.COMPARE_MODE:
            return _compared(make.QUEUE.submit_many(
                **make.compare_from_asset(row, body.engines if body else None)))
        if action == make.EXTEND_MODE:
            req = make.extend_from_asset(row, fmt)
        elif action == make.CHANGE_MODE and fmt is not None:
            req = make.remake_from_asset(row, fmt, note)
        elif action == make.CHANGE_MODE:
            req = make.change_from_asset(row, note)
        elif action == make.EDIT_MODE:
            req = make.edit_from_asset(row, note)
        elif action == make.MORE_MODE:
            # "More of this" (owner 2026-11-03): the dialog's request — the same
            # model and Recipe version, an optional note, 1–32 results
            more = make.QUEUE.submit_more(count=(body.count if body and body.count else 1),
                                          fresh=bool(body.fresh) if body else False,
                                          research=body.research if body else None,
                                          **make.more_from_asset(row, note))
            first = more["jobs"][0]
            out = first.to_dict(ahead=make.QUEUE.ahead_of(first.id))
            out["jobs"] = [j.to_dict(ahead=make.QUEUE.ahead_of(j.id)) for j in more["jobs"]]
            out["more"] = more["more"]
            out["says"] = make.MORE_SAYS
            return out
        else:
            req = make.recipe_from_asset(row, action)
        job = make.QUEUE.submit(**req)
    except make.NoExtend as exc:
        raise plain_error(404, "Couldn't start this from that item", exc, with_reason=True)
    except make.NotReady as exc:
        raise _not_ready(exc)
    except ValueError as exc:
        raise plain_error(409, "Couldn't start this from that item", exc, with_reason=True)
    out = job.to_dict(ahead=make.QUEUE.ahead_of(job.id))
    done = (job.run_changes or {}).get("format")
    if action == make.EXTEND_MODE:
        out["says"] = make.extend_says({"id": job.ability, "label": _label(job.ability)},
                                       row, done)
    elif action == make.CHANGE_MODE and fmt is not None:
        out["says"] = make.remake_says(row, done or {})
    elif action in (make.CHANGE_MODE, make.EDIT_MODE):
        out["says"] = make.says_for(row, action)
    return out


def _label(module_id: str) -> Optional[str]:
    try:
        from okuro.ai_models import recipes as R

        mod = R.get_module(module_id)
        return mod.get("label") if mod else None
    except Exception:  # noqa: BLE001 — the id stands in
        return None


class ResearchBody(BaseModel):
    """The words a research chip looks at."""

    words: str


@router_make.get("/research")
def make_research_stored(words: str = "") -> dict:
    """The research chip of these words as far as it is ALREADY KNOWN — read
    only (class A11: opening a page never writes). The terms the finder gave
    for these words before, each ``stored`` or ``new`` (as the POST), plus
    ``asked``: false when the finder was never asked for them (no terms, no
    chip yet). No writer is asked and nothing is stored: this is what the Make
    box reads for words it restored; the POST, which may ask the writer, is
    sent only after the person changed the words."""
    from okuro.media import research

    terms = research.stored_terms(words)
    return {**research.view(terms or []), "asked": terms is not None}


@router_make.post("/research")
def make_research(body: ResearchBody) -> dict:
    """Research before writing (owner 2026-11-03): what the research chip
    shows for these words — the terms an image / video model probably does
    not know (the scope's own writer finds them; inside an isolation after
    the words passed its word check), each ``stored`` (its latest round is
    reused) or ``new``; ``auto`` (normal mode searches new terms on its own,
    an isolation only the ones ticked), ``ask`` when one was researched
    already, and where the terms go. Nothing is searched here."""
    from okuro.media import research

    try:
        terms = research.find_terms(body.words)
    except ValueError as exc:
        raise plain_error(409, "Couldn't look at these words", exc, with_reason=True)
    return research.view(terms)


@router_make.get("/from/{asset_id}/more")
def make_from_more(asset_id: str) -> dict:
    """"More of this" (owner 2026-11-03): what its dialog shows, prefilled from
    the Made result — the person's words, the model and Recipe version that
    made it, its settings, lever values and kind, its notes, whether a note
    can be worked in (``can_note`` / ``note_why``), the counts (1–32) and what
    it does (``says``). 404 unknown item, 409 an item with no recipe kept."""
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(asset_id)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item")
    try:
        return make.more_prefill(row)
    except ValueError as exc:
        raise plain_error(409, "Couldn't make more of this", exc, with_reason=True)


@router_make.get("/from/{asset_id}/formats")
def make_from_formats(asset_id: str) -> dict:
    """Model shelf M5: the Made result's Module's OWN format choices (read from
    the Module row's user params — Draw: shape and count, Film: seconds, a
    Module with none: []), the result's own values (``current``), whether it
    can be re-made in another format (``remake`` {action, says}, else None +
    ``why``), and ``extend_available`` — true only while a LIVE Module can
    keep the picture and extend it (then ``extend`` {action, module, label,
    formats, says}; absent otherwise)."""
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(asset_id)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item")
    return make.formats_of(row)


@router_make.get("/running")
def make_running(done_since: Optional[str] = None) -> dict:
    """Make's jobs read back from the server, one per job across both job
    systems (this queue's makes, the Prompt Set list runs), oldest first: each
    with its Module, description, done / failed of total, progress, what it
    does now, its items and the time left (the stored estimate and its basis,
    or unknown). Finished jobs only when they finished at or after
    ``done_since`` (an ISO time the answer's ``now`` gave earlier)."""
    from okuro.media import make_running

    return make_running.running(done_since=done_since)


@router_make.get("/jobs")
def make_jobs(limit: int = 20) -> dict:
    from okuro.media import make

    return {"jobs": make.QUEUE.list(limit=limit)}


@router_make.get("/jobs/{job_id}")
def make_job(job_id: str) -> dict:
    from okuro.media import make

    job = make.QUEUE.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown request")
    return job.to_dict(ahead=make.QUEUE.ahead_of(job_id))


@router_make.post("/jobs/{job_id}/cancel")
def make_cancel(job_id: str) -> dict:
    from okuro.media import make

    return {"cancelled": make.QUEUE.cancel(job_id)}


# --- the owner's controls on a job's bar (owner decisions 2026-11-04) ------------------
# The bar calls them for its jobs (``job_ids``; Remove: its items), as Cancel does.

@router_make.post("/jobs/{job_id}/pause")
def make_pause(job_id: str) -> dict:
    """Pause: a job still in line is not taken until Resume (kept in the
    store: it survives a restart); a running one finishes."""
    from okuro.media import make

    return {"paused": make.QUEUE.pause(job_id)}


@router_make.post("/jobs/{job_id}/resume")
def make_resume(job_id: str) -> dict:
    from okuro.media import make

    return {"resumed": make.QUEUE.resume(job_id)}


@router_make.post("/jobs/{job_id}/skip")
def make_skip(job_id: str) -> dict:
    """Skip a take still in line (one already being made finishes)."""
    from okuro.media import make

    return {"skipped": make.QUEUE.withdraw(job_id)}


class RemoveBody(BaseModel):
    ids: list[str]


@router_make.post("/jobs/remove")
def make_remove(body: RemoveBody) -> dict:
    """Remove a finished bar from the running list for good: its jobs (any
    still waiting or running stay); their results in Made stay."""
    from okuro.media import make

    return {"removed": make.QUEUE.remove(body.ids)}


@router_make.post("/jobs/{job_id}/retry", status_code=202)
def make_retry(job_id: str) -> dict:
    """Retry a request that could not be made (owner 2026-11-03): the SAME
    request again — words, model, Recipe version, settings, lever values,
    notes. The answer is the new job; the failed one names it
    (``retried_by``)."""
    from okuro.media import make

    try:
        job = make.QUEUE.retry(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown request")
    except make.NotReady as exc:
        raise _not_ready(exc)
    except ValueError as exc:
        raise plain_error(409, "Couldn't try this again", exc, with_reason=True)
    return job.to_dict(ahead=make.QUEUE.ahead_of(job.id))


@router_made.get("")
def made_list(filter: str = "all", q: Optional[str] = None, limit: int = 60,
              offset: int = 0, folder: Optional[str] = None,
              tries: Optional[str] = None, own: bool = False,
              medium: Optional[str] = None, index: bool = False,
              tz: Optional[str] = None) -> dict:
    """Every result of every kind, newest first, with per-filter counts.
    ``folder`` = a Made folder's id or ``none``; ``tries`` = one model's test
    results (media/made_folders). Inside an isolation normal okuro's results
    come too, marked read-only (media/made_scope); ``own`` = this scope's
    own only (the viewer's filter). STUDIO'S LIBRARY (S4): ``medium`` = one of
    its kinds (made.MEDIA: what an item IS on a wire), ``total`` then counts
    that kind; ``index`` adds ``media`` (a count per kind, the chips) and
    ``days`` (the view cut by the viewer's day, ``tz`` an IANA zone, in list
    order — made.day_runs), so a page at any offset can be laid out unread."""
    from okuro.media import made
    from okuro.media.made_scope import here_only

    made.sync_sources()
    with here_only(own):
        try:
            items = made.list_made(filter_id=filter, q=q, limit=limit, offset=offset,
                                   folder=folder, tries=tries, medium=medium)
        except KeyError as exc:
            what = "kind" if medium is not None and exc.args and exc.args[0] == medium else "filter"
            raise HTTPException(status_code=404, detail=f"unknown {what} {exc.args[0]!r}")
        c = made.counts(q=q, folder=folder, tries=tries)
        total = c.get(filter, 0) if medium is None else made.count(
            filter, q=q, folder=folder, tries=tries, medium=medium)
        extra: dict = {}
        if index:
            extra = {"media": made.media_counts(filter_id=filter, q=q, folder=folder, tries=tries),
                     "days": made.day_runs(filter_id=filter, q=q, folder=folder, tries=tries,
                                           medium=medium, tz=tz)}
    # Prompt Sets P5: one summary per run an item of this page fills a row
    # of — the group card the page shows in place of those items
    groups = made.set_groups({g["run"] for it in items for g in it.get("set_groups") or []})
    return {"items": items, "counts": c, "total": total, "groups": groups,
            "filters": [{"id": k, "label": v[0]} for k, v in made.FILTERS.items()], **extra}


# --- Made runs (media/made_runs): one click's results as one group ------------------
# Every route takes the view the grid shows (filter, q, folder, tries), so a
# page, a run's next results and the lightbox's place all read the same
# sequence. Registered BEFORE GET /{asset_id}, which would take "runs" as an id.

def _view_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=f"unknown filter {exc.args[0]!r}")
    return plain_error(422, "Couldn't show this view", exc, with_reason=True)


@router_made.get("/runs")
def made_runs(filter: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
              tries: Optional[str] = None, cursor: Optional[str] = None,
              limit: int = Query(24, ge=1, le=100), preview: int = Query(12, ge=1, le=200),
              own: bool = False) -> dict:
    """The view as RUNS, newest first, a page after ``cursor``: each run with
    its models, its first ``preview`` results and a marker for the rest.
    ``{runs, next, runs_total, total, entries}`` (media/made_runs.page)."""
    from okuro.media import made, made_runs
    from okuro.media.made_scope import here_only

    made.sync_sources()
    try:
        with here_only(own):
            return made_runs.page(filter_id=filter, q=q, folder=folder, tries=tries,
                                  cursor=cursor, limit=limit, preview=preview)
    except (KeyError, ValueError) as exc:
        raise _view_error(exc)


@router_made.get("/runs/{key}/details")
def made_run_details(key: str, own: bool = False) -> dict:
    """One run's details (owner 2026-11-17): its neutral name, when, how many,
    its MODELS (name, count, quality, Recipe version) and its PROMPTS to reuse
    (each with ``from``, the result "Open in Make" fills the box from) —
    media/made_runs.details, over the whole store."""
    from okuro.media import made_runs
    from okuro.media.made_scope import here_only

    with here_only(own):
        out = made_runs.details(key)
    if out is None:
        raise HTTPException(status_code=404, detail="there is no such run")
    return out


@router_made.get("/runs/{key}/ids")
def made_run_ids(key: str, filter: str = "all", q: Optional[str] = None,
                 folder: Optional[str] = None, tries: Optional[str] = None,
                 own: bool = False) -> dict:
    """Every result of one run in the view, and its model — what a selection
    or a drop of the run moves (as GET /folders/{id}/ids)."""
    from okuro.media import made_runs
    from okuro.media.made_scope import here_only

    try:
        with here_only(own):
            out = made_runs.run_ids(key, filter_id=filter, q=q, folder=folder, tries=tries)
    except (KeyError, ValueError) as exc:
        raise _view_error(exc)
    if out is None:
        raise HTTPException(status_code=404, detail="there is no such run in this view")
    return out


@router_made.get("/runs/{key}")
def made_run(key: str, filter: str = "all", q: Optional[str] = None,
             folder: Optional[str] = None, tries: Optional[str] = None,
             cursor: Optional[str] = None, limit: int = Query(48, ge=1, le=200),
             own: bool = False) -> dict:
    """One run's results in the view, a page after ``cursor`` (lazy loading
    inside its group): ``{key, count, items, next}``."""
    from okuro.media import made_runs
    from okuro.media.made_scope import here_only

    try:
        with here_only(own):
            out = made_runs.run_items(key, filter_id=filter, q=q, folder=folder, tries=tries,
                                      cursor=cursor, limit=limit)
    except (KeyError, ValueError) as exc:
        raise _view_error(exc)
    if out is None:
        raise HTTPException(status_code=404, detail="there is no such run in this view")
    return out


@router_made.get("/sequence")
def made_sequence(id: str, run: Optional[str] = None, filter: str = "all",
                  q: Optional[str] = None, folder: Optional[str] = None,
                  tries: Optional[str] = None, flat: bool = False, own: bool = False) -> dict:
    """The lightbox's place in the WHOLE view, loaded or not: index / total,
    the results before and after, its place in its run and the runs around
    it (media/made_runs.neighbours); ``flat`` = the view as one continuous
    stream, newest first (made_runs.flat_neighbours). ``index`` null = the
    view does not show it."""
    from okuro.media import made_runs
    from okuro.media.made_scope import here_only

    try:
        with here_only(own):
            if flat:
                return made_runs.flat_neighbours(id, filter_id=filter, q=q, folder=folder,
                                                 tries=tries)
            return made_runs.neighbours(id, run=run, filter_id=filter, q=q, folder=folder,
                                        tries=tries)
    except (KeyError, ValueError) as exc:
        raise _view_error(exc)


@router_made.get("/groups/{run_id}")
def made_group(run_id: str) -> dict:
    """A Prompt Set run's Made group: its summary and its results in row
    order (linked through the run's rows, never through meta.run.set)."""
    from okuro.media import made

    out = made.set_group(run_id)
    if out is None:
        raise HTTPException(status_code=404, detail="there is no such group")
    return out


@router_made.get("/compare/{group}")
def made_compare(group: str) -> dict:
    """Model chips: one make of several models as Made shows it — the mirror
    of GET /groups/{run_id}: ``{"group": {group, total, module, seed,
    made_at}, "items"}``, items in their compare index order, each with its
    ``pick``. 404 when no result carries the group."""
    from okuro.media import made

    out = made.compare_group(group)
    if out is None:
        raise HTTPException(status_code=404, detail="there is no such compare")
    return out


# --- Made folders (media/made_folders): the user's own folders + the Tries ----------
# Registered BEFORE GET /{asset_id}, which would take "folders" / "tries" as an id.

def _folder_error(exc) -> HTTPException:
    return plain_error(404 if "no folder" in str(exc) else 422, "Couldn't change this folder",
                       exc, with_reason=True)


@router_made.get("/folders")
def made_folders_tree(own: bool = False) -> dict:
    """``{folders: [{id, name, parent_id, sort, count, total, latest, models}], runs: [{key, kind,
    name, count, latest}], all: n, none: n}`` — the tree beside Made's grid. Runs, not
    Tries (owner 2026-11-17): every run of several results by its neutral name
    (media/made_runs.named), newest first — no model's name in the list."""
    from okuro.media import made, made_folders, made_runs
    from okuro.media.made_scope import here_only

    made.sync_sources()
    with here_only(own):
        return {"folders": made_folders.tree(), "runs": made_runs.named(),
                "all": made.count("all"), "none": made.count("all", folder=made_folders.NONE)}


class FolderBody(BaseModel):
    name: Optional[str] = None
    parent_id: Optional[str] = None


@router_made.post("/folders")
def made_folder_create(body: FolderBody) -> dict:
    from okuro.media import made_folders

    try:
        return made_folders.create(body.name or "", body.parent_id)
    except made_folders.FolderError as exc:
        raise _folder_error(exc)


@router_made.patch("/folders/{folder_id}")
def made_folder_update(folder_id: str, body: FolderBody) -> dict:
    """Rename (``name``) and/or move (``parent_id``; null = top level — only
    when sent)."""
    from okuro.media import made_folders

    try:
        if body.name is not None:
            made_folders.rename(folder_id, body.name)
        if "parent_id" in body.model_fields_set:
            made_folders.move(folder_id, body.parent_id)
    except made_folders.FolderError as exc:
        raise _folder_error(exc)
    return {"ok": True}


@router_made.delete("/folders/{folder_id}")
def made_folder_delete(folder_id: str, with_subfolders: bool = False) -> dict:
    """Delete a folder; its results (and child folders, unless
    ``with_subfolders``) go to its parent — never lost."""
    from okuro.media import made_folders

    try:
        return made_folders.delete(folder_id, with_subfolders=with_subfolders)
    except made_folders.FolderError as exc:
        raise _folder_error(exc)


class PutBody(BaseModel):
    ids: list[str]
    folder_id: Optional[str] = None


@router_made.post("/folders/put")
def made_folder_put(body: PutBody) -> dict:
    """File results into a folder (null = out of every folder)."""
    from okuro.media import made_folders

    try:
        return {"filed": made_folders.put(body.ids, body.folder_id)}
    except made_folders.FolderError as exc:
        raise _folder_error(exc)


@router_made.get("/folders/{folder_id}/ids")
def made_folder_ids(folder_id: str, with_subfolders: bool = True, own: bool = False) -> dict:
    """The results in a folder and below it — what a drop of the folder moves."""
    from okuro.media import made_folders
    from okuro.media.made_scope import here_only

    try:
        with here_only(own):
            ids = made_folders.item_ids(folder_id, with_subfolders=with_subfolders)
    except made_folders.FolderError as exc:
        raise _folder_error(exc)
    return {"ids": ids, "models": made_folders.models_of(ids)}


@router_made.get("/tries/{engine:path}/ids")
def made_try_ids(engine: str, own: bool = False) -> dict:
    """One model's test results — what a drop of its Tries entry moves."""
    from okuro.media import made_folders
    from okuro.media.made_scope import here_only

    with here_only(own):
        ids = made_folders.try_ids(engine)
    return {"ids": ids, "models": made_folders.models_of(ids)}


# --- Made playlists (media/made_playlists): lists of clips Made plays full screen ----
# Registered BEFORE GET /{asset_id}, which would take "playlists" as an id. The
# scope is the request's own (a PRODUCE path): an isolated request reads and
# writes the isolation's lists and clips only.

def _playlist_error(exc) -> HTTPException:
    return plain_error(404 if "no playlist" in str(exc) else 422, "Couldn't change this playlist",
                       exc, with_reason=True)


class PlaylistBody(BaseModel):
    name: Optional[str] = None
    ids: Optional[list[str]] = None


@router_made.get("/playlists")
def made_playlists_list() -> dict:
    """``{playlists: [{id, name, count, updated_at}]}`` — newest change first."""
    from okuro.media import made_playlists

    return {"playlists": made_playlists.list_all()}


@router_made.post("/playlists")
def made_playlist_create(body: PlaylistBody) -> dict:
    """A new playlist of clips (``ids``, in play order). Answers the playlist
    as GET /api/made/playlists/{id} does."""
    from okuro.media import made_playlists

    try:
        return made_playlists.create(body.name or "", body.ids)
    except made_playlists.PlaylistError as exc:
        raise _playlist_error(exc)


@router_made.get("/playlists/{playlist_id}")
def made_playlist(playlist_id: str) -> dict:
    """``{id, name, updated_at, ids, items}`` — the clips it plays now, in order."""
    from okuro.media import made_playlists

    try:
        return made_playlists.get(playlist_id)
    except made_playlists.PlaylistError as exc:
        raise _playlist_error(exc)


@router_made.patch("/playlists/{playlist_id}")
def made_playlist_update(playlist_id: str, body: PlaylistBody) -> dict:
    """Rename (``name``) and/or save a new order / add / remove (``ids``)."""
    from okuro.media import made_playlists

    try:
        return made_playlists.update(playlist_id, name=body.name, ids=body.ids)
    except made_playlists.PlaylistError as exc:
        raise _playlist_error(exc)


class PlaylistItemsBody(BaseModel):
    ids: list[str]


@router_made.post("/playlists/{playlist_id}/items")
def made_playlist_add(playlist_id: str, body: PlaylistItemsBody) -> dict:
    """Add the clips among ``ids`` to the end (a selection from Made: results
    that are not clips, or already in the list, are skipped — ``skipped`` says
    how many). ``{playlist, added, skipped}``."""
    from okuro.media import made_playlists

    try:
        return made_playlists.append(playlist_id, body.ids)
    except made_playlists.PlaylistError as exc:
        raise _playlist_error(exc)


@router_made.delete("/playlists/{playlist_id}")
def made_playlist_delete(playlist_id: str) -> dict:
    """Delete the playlist (its clips stay in Made)."""
    from okuro.media import made_playlists

    try:
        return made_playlists.delete(playlist_id)
    except made_playlists.PlaylistError as exc:
        raise _playlist_error(exc)


class DeleteMadeBody(BaseModel):
    ids: list[str]


@router_made.post("/delete")
def made_delete(body: DeleteMadeBody) -> dict:
    """Delete selected results from Made; preserve files already used elsewhere."""
    from okuro.media import made

    return {"deleted": made.delete_made(body.ids)}


@router_made.get("/{asset_id}/derived")
def made_item_derived(asset_id: str) -> dict:
    """What okuro derived from this item for its own use (D10 = B: a reading's
    transcript, a clip's frame) — never in Made itself; its source shows it."""
    from okuro.media import made

    return {"derived": made.derived_of(asset_id)}


@router_made.get("/{asset_id}")
def made_item(asset_id: str) -> dict:
    from okuro.media import made

    it = made.get_made(asset_id)
    if it is None:
        raise HTTPException(status_code=404, detail="unknown item")
    return it


class RatingBody(BaseModel):
    value: int


@router_made.post("/{asset_id}/rating")
def made_rating(asset_id: str, body: RatingBody) -> dict:
    """Thumbs up (1) / down (-1) / clear (0) on one result — a bounded signal
    for Auto (``ai_models.better.thumbs_factor``)."""
    from okuro.ai_models.better import rate

    try:
        return rate(asset_id, body.value)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown item")
    except ValueError as exc:
        raise plain_error(422, "Rating not saved", exc, with_reason=True)


class CommentBody(BaseModel):
    text: Optional[str] = None


@router_made.post("/{asset_id}/comment")
def made_comment(asset_id: str, body: CommentBody) -> dict:
    """A free-text verdict on one result (R5) — beside the thumbs; empty
    clears it. A Recipe's verdicts read it (GET /api/recipes/{id}/verdicts)."""
    from okuro.ai_models.better import comment

    try:
        return comment(asset_id, body.text)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown item")
    except ValueError as exc:
        raise plain_error(422, "Note not saved", exc, with_reason=True)


class TweakBody(BaseModel):
    #: {lever_id: value} for the re-run (earlier tweaks of the item are kept)
    lever_values: dict
    #: the owner's words for the change (kept on the result as tweak_words)
    words: Optional[str] = None


@router_made.post("/{asset_id}/tweak-run", status_code=202)
def made_tweak_run(asset_id: str, body: TweakBody) -> dict:
    """Re-run one Made result with new lever values: the SAME Recipe version,
    words, inputs and seed. The result links back (``meta.run.tweak_of`` /
    ``tweak_group``); GET /api/made/{id}/tweaks lists the group."""
    from okuro.assets import store
    from okuro.media import make

    row = store.get_asset(asset_id)
    if not row:
        raise HTTPException(status_code=404, detail="unknown item")
    try:
        req = make.tweak_from_asset(row, body.lever_values, words=body.words)
        job = make.QUEUE.submit(**req)
    except make.NotReady as exc:
        raise _not_ready(exc)
    except ValueError as exc:
        raise plain_error(409, "Couldn't re-run this item", exc, with_reason=True)
    return job.to_dict(ahead=make.QUEUE.ahead_of(job.id))


@router_made.get("/{asset_id}/tweaks")
def made_tweaks(asset_id: str) -> dict:
    """The item's tweak group: the original + every same-seed tweak of it,
    oldest first, each with its lever values (the Before · After data)."""
    from okuro.media import made

    out = made.tweak_group(asset_id)
    if out is None:
        raise HTTPException(status_code=404, detail="unknown item")
    return out
