# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of okuro-studio v2 package S3ab, under /api/make (a
#          PRODUCE path: an extension's isolation applies — extensions/web.py
#          PRODUCE_PATHS). The "use as" catalogue (media/use_as), the badge of
#          every role on one Maker (media/use_as_coverage), and the translate
#          preview — the words a Make would send, written by the Make's own
#          code (media/translate_preview).
# index:
#   router_use_as  GET /api/make/use-as (the catalogue) ·
#                  GET /api/make/use-as/coverage?module=&engine= ({use_as: badge}) ·
#                  POST /api/make/translate {ability, engine?, words, quality,
#                  settings?, kind?, research?} -> {sent, translated, notice,
#                  aspect, params, memo, preview (the opaque id of the server's
#                  ticket; POST /api/make takes it back as ``preview``: the same
#                  words, the same research, while the request matches), …}
#                  — it runs the Make's prompt step early (kind guess, term
#                  finder, web search, deepen; rows in the scope's store):
#                  call it on an explicit action, never per keystroke
#                  POST /api/make/compile (S3c role compiler: one plan, a badge
#                  per role, at most one pre-picked question; pure) ·
#                  POST /api/make/compile/answer {aspect, maker_kind, use_as}
#                  (a remembered answer, this scope's store)
# AGENT_HEADER_END -->
"""/api/make/use-as + /api/make/translate + /api/make/compile — Studio v2 (S3ab, S3c)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from okuro.notify.errors import plain_error

router_use_as = APIRouter(prefix="/api/make", tags=["make"])


@router_use_as.get("/use-as")
def use_as_catalogue() -> dict:
    """``{families, how, use_as: [{id, family, label, takes, shapes, words}]}``."""
    from okuro.media.use_as import catalogue

    return catalogue()


@router_use_as.get("/use-as/coverage")
def use_as_coverage(module: str = Query(..., min_length=1),
                    engine: Optional[str] = Query(None)) -> dict:
    """``{use_as: {how, via, evidence, source, recipe}}`` for every catalogue
    role on one Maker: ``engine``'s live Recipe in ``module``, else the best
    of the Module's live Recipes this scope shows. 404 for an unknown Module
    or an engine this scope does not show."""
    from okuro.media import use_as_coverage as C

    try:
        return C.coverage(module, engine or None)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown Module {module!r}")
    except C.HiddenEngine:
        raise HTTPException(status_code=404, detail=f"unknown engine {engine!r}")


class TranslateBody(BaseModel):
    ability: str
    words: str
    quality: str = "quick"
    #: one model (a chip); absent = okuro picks it as a Make would
    engine: Optional[str] = None
    #: the files the Make would bring ({port: Made asset id}) and its knobs —
    #: a start picture makes the run another mode, and the mode is part of
    #: what the translator is asked
    settings: Optional[dict] = None
    #: as POST /api/make: the user's kind, and the research chip's choice —
    #: the Make sends what the preview wrote only when it asks the same way
    kind: Optional[str] = None
    research: Optional[dict] = None


@router_use_as.post("/translate")
def make_translate(body: TranslateBody) -> dict:
    """The words a Make of ``body`` would send its model, written now by the
    Make's own prompt step, and the opaque id of a ticket the server keeps
    (30 min, this scope's store): POST /api/make with the same body and
    ``preview`` = that id sends exactly these words and reuses this research
    (no second search or deepen); a changed request prepares fresh.
    ``{sent, translated, notice, aspect, params, memo, preview}`` + ``words``,
    ``translation``, ``reuse``, ``translator``, ``recipe``, ``mode``,
    ``engine``, ``pick``, ``research``, ``why`` (media/translate_preview).
    Errors as POST /api/make: 409 + the ability's state when it cannot run,
    404 for an unknown ability, 400 for a refusal (an isolation's word check
    included); 409 when the run's Recipe cannot take these settings; 502 when
    the translator fails (nothing was sent to the model)."""
    from okuro.inference.recipe_translator import TranslatorFailed
    from okuro.media import make
    from okuro.media.module_runner import RunRefused
    from okuro.media.translate_preview import preview
    from okuro.orchestrator.api.make_api import _not_ready

    if body.quality not in ("quick", "best"):
        raise HTTPException(status_code=422, detail="quality is quick or best")
    try:
        return preview(ability=body.ability, words=body.words, quality=body.quality,
                       engine=body.engine, settings=body.settings, kind=body.kind,
                       research=body.research)
    except make.NotReady as exc:
        raise _not_ready(exc)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown ability {body.ability!r}")
    except ValueError as exc:
        raise plain_error(400, "Couldn't preview these words", exc, with_reason=True)
    except RunRefused as exc:
        raise plain_error(409, "Couldn't preview these words", exc, with_reason=True)
    except TranslatorFailed as exc:
        raise plain_error(502, "Couldn't translate these words", exc, with_reason=True)


# --- the role compiler (Studio v2 S3c) -----------------------------------------------------

class CompileBody(BaseModel):
    #: the Maker: a Module id
    maker: str
    #: one model; absent = the model Make would pick (Auto)
    engine: Optional[str] = None
    quality: str = "quick"
    words: Optional[str] = None
    #: [{use_as?: <use-as id> | null, from: {asset? | text? | reading?: {id, handle}},
    #:   focus?: {text}}]
    roles: list = []


class AnswerBody(BaseModel):
    #: a reading's handle name, or the kind of a thing given whole
    aspect: str
    #: the Maker's result kind (image | video | audio | text | 3d) or a Module id
    maker_kind: str
    use_as: str


@router_use_as.post("/compile")
def make_compile(body: CompileBody) -> dict:
    """The role compiler (media/use_as_compile): ``{ok, badges: {use_as: {how,
    via, why, role[, remembered | preselected]}}, plan: [{step, module,
    engine?, uses, inputs: [{port, from: {role | asset | step}, focus?, as?}]
    (file ports only), words? (the one string the step sends; the Maker step
    always, composed by use_as_compile's words template), words_from? (the
    Maker step: each line's source), output? (a read step: description |
    handle:<Name>), note}], question?: {role, slot, text, options,
    preselected}, notice?}`` — a step ``module: "read"`` is the reader
    (POST /api/make/read) making the words a by-words role needs. Pure: no
    job, no GPU, no Made item, no model call (inside an isolation its own
    word check reads the typed words). Errors in
    plain words ``{message, details}``: 400 a request it cannot read or words
    an isolation refuses · 404 an unknown Maker, item, reading or hidden model
    · 409 a Maker that cannot run now."""
    from okuro.media import make
    from okuro.media import use_as_compile as K
    from okuro.media.use_as_coverage import HiddenEngine

    try:
        return K.compile_roles(maker=body.maker, roles=body.roles, engine=body.engine,
                               quality=body.quality, words=body.words)
    except K.NotFound as exc:
        raise plain_error(404, "Couldn't plan this", exc, with_reason=True)
    except HiddenEngine:
        raise plain_error(404, "Couldn't plan this", "there is no such model here",
                          with_reason=True)
    except make.NotReady as exc:
        row = exc.ability or {}
        raise plain_error(409, "Couldn't plan this",
                          f"{row.get('name') or body.maker} cannot run here now — "
                          f"{row.get('message') or row.get('state') or 'not ready'}",
                          with_reason=True)
    except ValueError as exc:
        raise plain_error(400, "Couldn't plan this", exc, with_reason=True)


@router_use_as.post("/compile/answer")
def make_compile_answer(body: AnswerBody) -> dict:
    """Remember one "use as" answer for (aspect -> Maker kind), in this scope's
    store: ``{aspect, maker_kind, use_as, count}``. When an answer is the clear
    majority, the compile asks nothing next time."""
    from okuro.media import use_as_compile as K

    try:
        return K.remember(body.aspect, body.maker_kind, body.use_as)
    except K.NotFound as exc:
        raise plain_error(404, "Couldn't keep this answer", exc, with_reason=True)
    except ValueError as exc:
        raise plain_error(400, "Couldn't keep this answer", exc, with_reason=True)
