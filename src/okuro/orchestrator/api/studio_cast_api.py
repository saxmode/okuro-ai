# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the Studio cast (Film plan A1, media/studio_cast):
#          the people, places and looks kept for re-use across shots. Under
#          /api/make on purpose: a PRODUCE path (extensions/web.py
#          PRODUCE_PATHS), so an isolation's cast lives in its own store. This
#          module only maps the store's errors to HTTP.
# index:
#   router  GET /api/make/cast?role= -> [entry] (live, newest change first)
#           GET /api/make/cast/roles -> [{id, family, label, takes, person}] (what may be kept;
#               person: a same-person check applies, Character I)
#           GET /api/make/cast/propose?asset= -> {reading, proposals[{handle, role, facts}]}
#           POST /api/make/cast {name, role, pictures, facts?, source?} -> 201 entry
#           GET /api/make/cast/{id} -> entry · 404
#           PUT /api/make/cast/{id} {version, name, role, pictures, facts?} -> entry;
#               409 {code: version_conflict, error, current} · {code: other_scope,
#               error, scope} · 404
#           DELETE /api/make/cast/{id} -> {deleted} (soft) · 404 · 409 {code:
#               read_only_normal, error, ids} — inside an isolation, a thing only
#               normal okuro keeps (read through: listed and got with
#               ``from_scope: "normal"``; a PUT makes the scope's own copy, same id)
#           POST /api/make/cast/{id}/same-person {asset} -> verdict (Character I: does that
#               picture or clip still show this kept person? media/studio_identity.check;
#               waits a little, else open: waiting | checking) · GET …/same-person?asset= polls
#               verdict = {id, state, same: yes|no|unsure|null, reasons[], says, error, views[]}
#           422 {message, details} in plain words (okuro.notify.errors.plain_error)
#   entry = {id, name, role, pictures[{asset, view?}], facts[], source?, version,
#            created_at, updated_at}
# AGENT_HEADER_END -->
"""/api/make/cast — the people, places and looks kept for re-use across shots."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from okuro.extensions.isolation import READ_ONLY_NORMAL, READ_ONLY_WORDS
from okuro.media.studio_cast import VERSION_CONFLICT

router = APIRouter(prefix="/api/make/cast", tags=["studio"])

OTHER_SCOPE = "other_scope"
_SAYS = {
    VERSION_CONFLICT: "This changed since it was opened, so the change was not saved.",
    OTHER_SCOPE: "This was kept in another scope, so it is not saved here.",
    READ_ONLY_NORMAL: READ_ONLY_WORDS,
}


class CastCreate(BaseModel):
    name: str
    role: str
    pictures: list[Any]
    facts: Optional[list[Any]] = None
    source: Optional[dict[str, Any]] = None


class CastUpdate(BaseModel):
    version: int
    name: str
    role: str
    pictures: list[Any]
    facts: Optional[list[Any]] = None


def _refused(message: str, exc) -> HTTPException:
    from okuro.notify.errors import plain_error

    return plain_error(422, message, exc, with_reason=True)


def _conflict(code: str, **extra) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "error": _SAYS[code], **extra})


@router.get("")
def studio_cast_list(role: Optional[str] = Query(None)) -> list[dict]:
    from okuro.media import studio_cast

    return studio_cast.list_cast(role)


# Static routes BEFORE /{cast_id}.
@router.get("/roles")
def studio_cast_roles() -> list[dict]:
    """The keepable roles; ``person`` marks the ones a same-person check
    applies to (Character I — derived, studio_identity.person_roles)."""
    from okuro.media import studio_cast, studio_identity

    persons = studio_identity.person_roles()
    return [{**r, "person": r["id"] in persons} for r in studio_cast.keepable_roles()]


@router.get("/propose")
def studio_cast_propose(asset: str = Query(..., min_length=1)) -> dict:
    from okuro.media import studio_cast

    return studio_cast.propose(asset)


@router.post("", status_code=201)
def studio_cast_create(body: CastCreate) -> dict:
    from okuro.media import studio_cast

    try:
        return studio_cast.create(body.name, body.role, body.pictures, body.facts,
                                  source=body.source)
    except studio_cast.CastError as exc:
        raise _refused("Couldn't keep this", exc)


@router.get("/{cast_id}")
def studio_cast_get(cast_id: str) -> dict:
    from okuro.media import studio_cast

    found = studio_cast.get(cast_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such kept thing")
    return found


@router.put("/{cast_id}")
def studio_cast_update(cast_id: str, body: CastUpdate) -> dict:
    from okuro.extensions import isolation
    from okuro.media import studio_cast

    try:
        got = studio_cast.update(cast_id, body.version, body.name, body.role, body.pictures,
                                 body.facts)
    except studio_cast.CastError as exc:
        raise _refused("Couldn't save this", exc)
    except studio_cast.CastConflict as exc:
        raise _conflict(VERSION_CONFLICT, current=exc.current)
    if got is None:
        if isolation.elsewhere("studio_cast", cast_id):
            raise _conflict(OTHER_SCOPE, scope=isolation.scope_name())
        raise HTTPException(status_code=404, detail="there is no such kept thing")
    return got


class SamePersonBody(BaseModel):
    asset: str


def _same_person(cast_id: str, asset: str, wait_s: Optional[float]) -> dict:
    from okuro.extensions.isolation import IsolationDenied
    from okuro.media import studio_cast, studio_identity

    entry = studio_cast.get(cast_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="there is no such kept thing")
    try:
        return studio_identity.check(asset, entry, wait_s=wait_s)
    except studio_identity.IdentityError as exc:
        raise _refused("Couldn't check this", exc)
    except IsolationDenied as exc:
        raise HTTPException(status_code=409, detail={"code": "denied", "error": str(exc)})


@router.post("/{cast_id}/same-person")
def studio_cast_same_person(cast_id: str, body: SamePersonBody) -> dict:
    """CHECK SAME PERSON (Character I): does ``asset`` still show this kept
    person? Waits a little for the verdict, else answers it open (poll GET)."""
    return _same_person(cast_id, body.asset, None)


@router.get("/{cast_id}/same-person")
def studio_cast_same_person_get(cast_id: str, asset: str = Query(..., min_length=1)) -> dict:
    """The same check, polled: answers at once (cached, or still open)."""
    return _same_person(cast_id, asset, 0.0)


@router.delete("/{cast_id}")
def studio_cast_delete(cast_id: str) -> dict:
    from okuro.extensions.isolation import ReadOnlyNormal
    from okuro.media import studio_cast

    try:
        gone = studio_cast.delete(cast_id)
    except ReadOnlyNormal as exc:
        raise _conflict(READ_ONLY_NORMAL, ids=exc.ids)
    if not gone:
        raise HTTPException(status_code=404, detail="there is no such kept thing")
    return {"deleted": cast_id}
