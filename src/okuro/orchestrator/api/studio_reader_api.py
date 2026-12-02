# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the Studio reader (okuro-studio v2 S2-a,
#          media/studio_reader). Under /api/make on purpose: a PRODUCE path
#          (extensions/web.py PRODUCE_PATHS), so IsolationMiddleware enters an
#          isolation's scope and a reading or lens made there lives in its
#          store. This module only maps the reader's answers and errors to HTTP.
# index:
#   router  POST /api/make/read {asset? | text?, lens?, focus?{text}, wait?}
#               -> 200 {state: done|failed|refused, ...} · 202 {state: waiting|reading, ...}
#               (the reading: id, state, thing, asset, cached, handles[{id, name, family,
#               peek}], description, reader, reader_version, ms, lens, focus, says, error)
#               404 no such item / lens · 422 a read it will not do · 503 the reader
#               cannot be named now (the gateway does not answer, no model for the tier,
#               no model here that can read this kind: "Couldn't read this: no model…");
#               every error body is {detail: {message, details}} in plain words
#               (okuro.notify.errors.plain_error), the 409 of a lens name excepted
#           POST /api/make/read/warm {kinds?} -> 200 {state: ready | loading | waiting_room |
#               cold | refused | unreachable, engines: [{kinds, engine, state, says, gpu}],
#               retry_s} at once — the reader(s) kept ready, free room only · 422 a kind
#               not read
#           GET /api/make/read?asset=|text=&lens=|property=&focus= -> the reading okuro ALREADY
#               has (200, done) or {state: unread} — read only: nothing is started (class A11)
#           GET /api/make/read/{id}?asset= -> the reading (200 / 202 as above), naming the
#               item asked about (``asset``: the poll's own item; 422 when its content is
#               not what this reading read) · 404
#           GET /api/make/lenses -> [{id, name, question, created_at}]
#           POST /api/make/lenses {name, question?} -> 201 lens · 409 {error, current} · 422
#           DELETE /api/make/lenses/{id} -> {deleted} · 404
#           GET /api/make/handles -> the fixed vocabulary per Thing kind
# AGENT_HEADER_END -->
"""/api/make/read · /api/make/lenses · /api/make/handles — the Studio reader."""

from __future__ import annotations

from typing import Any, Optional, Union

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/make", tags=["studio"])

#: The longest a POST /api/make/read waits for its reading before 202.
MAX_WAIT_S = 20.0


class ReadBody(BaseModel):
    asset: Optional[str] = None
    text: Optional[str] = None
    lens: Optional[Union[str, dict[str, Any]]] = None
    focus: Optional[dict[str, Any]] = None
    #: seconds to wait for the reading before answering 202 (default: the reader's)
    wait: Optional[float] = Field(default=None, ge=0, le=MAX_WAIT_S)


class WarmBody(BaseModel):
    #: the Thing kinds to keep a reader ready for (default: every kind read)
    kinds: Optional[list[str]] = None


class LensBody(BaseModel):
    name: str
    question: Optional[str] = None


def _plain(status: int, message: str, exc) -> HTTPException:
    """An error in plain words: ``{message, details}`` (okuro.notify.errors),
    the reader's own reason worked into the sentence."""
    from okuro.notify.errors import plain_error

    return plain_error(status, message, exc, with_reason=True)


def _reply(reading: dict) -> JSONResponse:
    from okuro.media import studio_reader as R

    return JSONResponse(reading, status_code=202 if reading["state"] in R.OPEN_STATES else 200)


@router.post("/read")
def studio_read(body: ReadBody):
    from okuro.media import studio_reader as R

    try:
        return _reply(R.read(body.asset, body.text, lens=body.lens, focus=body.focus,
                             wait_s=body.wait))
    except R.NotFound as exc:
        raise _plain(404, "Couldn't read this", exc)
    except R.ReaderError as exc:
        raise _plain(422, "Couldn't read this", exc)
    except R.NoReader as exc:                # nothing here can read this kind
        raise _plain(503, "Couldn't read this", exc)
    except (R.EngineDown, R.EngineFailed) as exc:
        raise _plain(503, "The reader can't start right now", exc)


@router.get("/read")
def studio_read_stored(asset: Optional[str] = None, text: Optional[str] = None,
                       lens: Optional[str] = None, property: Optional[str] = None,
                       focus: Optional[str] = None) -> dict:
    """The reading okuro already has of a Thing — never starts one (class A11:
    opening a page never writes). ``property`` = one property read on demand (as
    the POST's ``lens: {name}``), ``lens`` = a saved question by name. A page
    shows this on open; the POST starts a reading when the person asks for it."""
    from okuro.media import studio_reader as R

    try:
        return R.stored(asset, text, lens={"name": property} if property else lens,
                        focus={"text": focus} if focus else None)
    except R.NotFound as exc:
        raise _plain(404, "Couldn't read this", exc)
    except R.ReaderError as exc:
        raise _plain(422, "Couldn't read this", exc)


@router.post("/read/warm")
def studio_read_warm(body: Optional[WarmBody] = None) -> dict:
    """Keep the reader(s) ready while Studio is shown: loads into FREE room
    only (nothing is evicted or queued), touches a reader that is up. Answers
    at once: {state, engines: [{kinds, engine, state, says, gpu}], retry_s}."""
    from okuro.media import studio_reader as R

    try:
        return R.warm((body.kinds if body is not None else None))
    except R.ReaderError as exc:
        raise _plain(422, "Couldn't keep the reader ready", exc)


@router.get("/read/{reading_id}")
def studio_reading(reading_id: str, asset: Optional[str] = None):
    from okuro.media import studio_reader as R

    try:
        return _reply(R.get(reading_id, asset=asset))
    except R.NotFound as exc:
        raise _plain(404, "Couldn't find this reading", exc)
    except R.ReaderError as exc:
        raise _plain(422, "Couldn't answer for this item", exc)


@router.get("/lenses")
def studio_lenses() -> list[dict]:
    from okuro.media import studio_reader as R

    return R.list_lenses()


@router.post("/lenses", status_code=201)
def studio_lens_add(body: LensBody) -> dict:
    from okuro.media import studio_reader as R

    try:
        return R.add_lens(body.name, body.question)
    except R.LensTaken as exc:
        raise HTTPException(status_code=409, detail={"error": str(exc), "current": exc.current})
    except R.ReaderError as exc:
        raise _plain(422, "Couldn't save this question", exc)


@router.delete("/lenses/{lens_id}")
def studio_lens_delete(lens_id: str) -> dict:
    from okuro.media import studio_reader as R

    if not R.delete_lens(lens_id):
        raise HTTPException(status_code=404, detail="there is no such question here")
    return {"deleted": lens_id}


@router.get("/handles")
def studio_handles() -> dict:
    from okuro.media import studio_reader as R

    return R.vocabulary()
