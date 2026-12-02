# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the Studio flow store (okuro-studio v2 S1-a,
#          media/studio_flows). Under /api/make on purpose: it is a PRODUCE path
#          (extensions/web.py PRODUCE_PATHS), so IsolationMiddleware enters an
#          isolation's scope for it and a flow made there lives in that
#          isolation's store — /api/studio is the legacy image surface and is
#          not isolatable. This module only maps the store's errors to HTTP.
# index:
#   router  GET /api/make/flows -> [{id, name, version, updated_at}] (live, newest first)
#           POST /api/make/flows {name?, doc?} -> 201 {id, name, version, updated_at}
#           POST /api/make/flows/import {doc, name?} -> 201 (a B1 browser flow, verbatim)
#           GET /api/make/flows/{id} -> {id, name, version, doc, created_at, updated_at}
#           PUT /api/make/flows/{id} {doc, version, name?, allow_empty?} -> {id, name, version,
#               updated_at}; every 409 is ONE shape {code, error, current | scope}:
#               code version_conflict (+ current) — the flow moved on past ``version``;
#               code empty_over_populated (+ current) — a doc with no nodes over a flow
#               that has nodes, unless ``allow_empty`` is true; code other_scope
#               (+ scope) — another scope keeps it (never 404 — isolation.elsewhere);
#               ``error`` = a plain sentence for a person; 404 when there is no such flow
#           DELETE /api/make/flows/{id} -> {deleted} (soft; its runs and takes go with it, never
#               their Made items) · 409 {code: run_open} (a run is still going) · 404
#           A film's flow (Film plan A2, doc.from_film) is written only by the film planner:
#           a PUT or DELETE here is 409 {code: film_owned, error, from_film: {id, name}} —
#           "change it in Shots"; a POST's doc never carries a film marker (dropped)
#           POST /api/make/flows/{id}/copy {name?} -> 201 {id, name, version, updated_at}:
#               a NEW flow of the running scope with that flow's doc (inside an
#               isolation: normal okuro's flow made its own — "Copy into this mode")
#           Inside an isolation the list and GET also give normal okuro's flows,
#           ``from_scope: "normal"``, ``read_only: true``; a PUT or DELETE naming one
#           is 409 {code: read_only_normal, error, ids} — never written there
#           422 for a doc or name the store will not keep (wrong types, too large):
#               {message, details} in plain words — okuro.notify.errors.plain_error
# AGENT_HEADER_END -->
"""/api/make/flows — the Studio flows, stored per scope, written by version."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from okuro.extensions.isolation import READ_ONLY_NORMAL, READ_ONLY_WORDS
from okuro.media.studio_flows import EMPTY_OVER_POPULATED, FILM_OWNED, RUN_OPEN, VERSION_CONFLICT

router = APIRouter(prefix="/api/make/flows", tags=["studio"])


class FlowCreate(BaseModel):
    name: Optional[str] = None
    doc: Optional[dict[str, Any]] = None


class FlowImport(BaseModel):
    doc: dict[str, Any]
    name: Optional[str] = None


class FlowCopy(BaseModel):
    name: Optional[str] = None


class FlowUpdate(BaseModel):
    doc: dict[str, Any]
    version: int
    name: Optional[str] = None
    #: a doc with no nodes may replace a flow that has nodes only when this is true
    allow_empty: bool = False


#: The 409 codes (``code`` in every 409's detail): the store's FlowConflict
#: reasons, and another scope keeping the flow.
OTHER_SCOPE = "other_scope"
_SAYS = {
    VERSION_CONFLICT: "This flow changed since it was opened, so the change was not saved.",
    EMPTY_OVER_POPULATED: "This would empty a flow that has nodes, so it was not saved.",
    OTHER_SCOPE: "This flow was written in another scope, so it is not saved here.",
    FILM_OWNED: "This flow is made from a film — change it in Shots.",
    RUN_OPEN: "This flow has a run still going — stop it first, then delete the flow.",
    READ_ONLY_NORMAL: READ_ONLY_WORDS,
}


def _refused(message: str, exc) -> HTTPException:
    """422 in plain words: ``{message, details}`` (okuro.notify.errors), the
    store's own reason worked into the sentence."""
    from okuro.notify.errors import plain_error

    return plain_error(422, message, exc, with_reason=True)


def _conflict(code: str, **extra) -> HTTPException:
    """Every 409 here: {code, error, current | scope} — the page branches on
    ``code`` and shows ``error``."""
    return HTTPException(status_code=409, detail={"code": code, "error": _SAYS[code], **extra})


def _refusal(exc) -> HTTPException:
    """A FlowConflict as its 409: a film's flow names its film (the page opens
    Shots on it); the others carry the stored flow."""
    from okuro.media import studio_flows

    if exc.reason == FILM_OWNED:
        return _conflict(FILM_OWNED, from_film=studio_flows.film_of(exc.current["doc"]))
    return _conflict(exc.reason, current=exc.current)


@router.get("")
def studio_flows_list() -> list[dict]:
    from okuro.media import studio_flows

    return studio_flows.list_flows()


@router.post("", status_code=201)
def studio_flows_create(body: FlowCreate) -> dict:
    from okuro.media import studio_flows

    try:
        return studio_flows.create(body.name, body.doc)
    except studio_flows.FlowError as exc:
        raise _refused("Couldn't save this flow", exc)


# Registered BEFORE the /{flow_id} routes (no POST /{flow_id} exists today; this keeps it so).
@router.post("/import", status_code=201)
def studio_flows_import(body: FlowImport) -> dict:
    from okuro.media import studio_flows

    try:
        return studio_flows.import_flow(body.doc, body.name)
    except studio_flows.FlowError as exc:
        raise _refused("Couldn't import this flow", exc)


@router.get("/{flow_id}")
def studio_flows_get(flow_id: str) -> dict:
    from okuro.media import studio_flows

    # inside an isolation normal okuro's flow is opened read-only (copy it to change it)
    found = studio_flows.read(flow_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such flow")
    return found


@router.post("/{flow_id}/copy", status_code=201)
def studio_flows_copy(flow_id: str, body: Optional[FlowCopy] = None) -> dict:
    from okuro.media import studio_flows

    try:
        got = studio_flows.copy(flow_id, body.name if body else None)
    except studio_flows.FlowError as exc:
        raise _refused("Couldn't copy this flow", exc)
    if got is None:
        raise HTTPException(status_code=404, detail="there is no such flow")
    return got


@router.put("/{flow_id}")
def studio_flows_update(flow_id: str, body: FlowUpdate) -> dict:
    from okuro.extensions import isolation
    from okuro.media import studio_flows

    try:
        got = studio_flows.update(flow_id, body.doc, body.version, name=body.name,
                                  allow_empty=body.allow_empty)
    except studio_flows.FlowError as exc:
        raise _refused("Couldn't save this flow", exc)
    except studio_flows.FlowConflict as exc:
        raise _refusal(exc)
    if got is None:
        # normal okuro's flow, read inside an isolation: never written there
        if studio_flows.in_normal(flow_id):
            raise _conflict(READ_ONLY_NORMAL, ids=[flow_id])
        # kept in another scope: refused, never "no such flow" — a page that
        # re-creates a flow it thinks was deleted would carry it across scopes
        if isolation.elsewhere("studio_flows", flow_id):
            raise _conflict(OTHER_SCOPE, scope=isolation.scope_name())
        raise HTTPException(status_code=404, detail="there is no such flow")
    return got


@router.delete("/{flow_id}")
def studio_flows_delete(flow_id: str) -> dict:
    from okuro.media import studio_flows

    try:
        gone = studio_flows.delete(flow_id)
    except studio_flows.FlowConflict as exc:
        raise _refusal(exc)
    if not gone:
        if studio_flows.in_normal(flow_id):
            raise _conflict(READ_ONLY_NORMAL, ids=[flow_id])
        raise HTTPException(status_code=404, detail="there is no such flow")
    return {"deleted": flow_id}
