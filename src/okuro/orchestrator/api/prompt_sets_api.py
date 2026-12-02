# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of Prompt Sets P1 (okuro-produce, plan 98062cf7): the
#          stateless expand (Prompt → the exact prompts that will run, the
#          per-set factors, the notes, the cross/pair comparison) and CRUD of
#          stored Prompts. Nothing here names a Module, a model or a list.
# index:
#   router  POST /api/prompt-sets/expand  {prompt, lists?} → rows + count (stores nothing;
#           422 naming the set when a set's list was deleted — in neither the
#           body's lists nor the library)
#           GET /api/prompt-sets/expand?prompt=<id> → the same answer for a STORED Prompt
#           (its drafts as the lists): what a page reads for a Prompt it RESTORED and the
#           person has not changed — a read is a GET (class A11); 404 no such Prompt
#           GET /api/prompt-sets[?recent=N] · POST /api/prompt-sets (201)
#           GET · PUT · DELETE /api/prompt-sets/{prompt_id} (PUT of a Prompt
#           another isolation scope keeps: 409, never 404 — isolation-carryover)
#           (Prompt persistence: POST / PUT take the Prompt + its `drafts`, the
#           draft lists kept WITH it and never written to the library)
# AGENT_HEADER_END -->
"""/api/prompt-sets — the rules engine and the stored Prompts."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from okuro.notify.errors import plain_error
from okuro.media.prompt_sets.model import Prompt, PromptList, PromptWithDrafts

router = APIRouter(prefix="/api/prompt-sets", tags=["prompt-sets"])


class ExpandBody(BaseModel):
    """A Prompt and the lists it reads. A list the body does not carry is read
    from the list library; a set whose list is in neither was deleted (stored
    Prompts never block a delete) — refused with that sentence, naming the
    set, until it gets another list. A missing list never means "all"."""

    prompt: Prompt
    lists: list[PromptList] = Field(default_factory=list)


@router.get("/expand")
def prompt_sets_expand_stored(prompt: str = Query(..., min_length=1)) -> dict:
    """The expand of a STORED Prompt, by its id — read only, like the POST (class
    A11: opening a page never writes, and a read is a GET). The Prompt's own
    drafts are the lists the body would carry; the library answers the rest.
    The Make box asks this for the Prompt it restored while the person has not
    changed it; after an edit the box POSTs what it shows."""
    from okuro.media.prompt_sets import store

    found = store.get(prompt)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such Prompt")
    stored = PromptWithDrafts.model_validate(
        {k: v for k, v in found.items() if k in PromptWithDrafts.model_fields})
    return prompt_sets_expand(ExpandBody(
        prompt=Prompt.model_validate(stored.model_dump(exclude={"drafts"})), lists=stored.drafts))


@router.post("/expand")
def prompt_sets_expand(body: ExpandBody) -> dict:
    """Every prompt the Prompt writes, in order, with count == len(rows)."""
    from okuro.media.prompt_sets import library, store
    from okuro.media.prompt_sets.expand import TooManyPrompts, expand

    try:  # a set whose list was deleted: said, naming the set — never an empty count
        library.require_lists(body.prompt, {L.id for L in body.lists})
    except library.ListDeleted as exc:
        raise HTTPException(status_code=422, detail=exc.detail())
    try:  # an AI list nobody checked writes nothing, even when the body carries its items
        library.require_checked(library.get_many({s.list for s in body.prompt.sets}))
    except library.UncheckedList as exc:
        raise plain_error(422, "Couldn't use these lists", exc, with_reason=True)
    lists = {L.id: L.items for L in body.lists}
    wanted = {s.list for s in body.prompt.sets} - set(lists)
    if wanted:
        lists.update(store.list_items(wanted))
    try:
        return expand(body.prompt, lists).to_dict()
    except TooManyPrompts as exc:
        raise HTTPException(status_code=422, detail=exc.detail())


@router.get("")
def prompt_sets_list(recent: int | None = Query(default=None, ge=1, le=100)) -> dict:
    """The stored Prompts, the most recently changed first; ``recent=N`` =
    only the first N ("Recent prompts" in the Make box)."""
    from okuro.media.prompt_sets import store

    return {"prompts": store.all_prompts(limit=recent)}


@router.post("", status_code=201)
def prompt_sets_create(prompt: PromptWithDrafts) -> dict:
    from okuro.media.prompt_sets import store

    try:
        return store.create(prompt, drafts=prompt.drafts)
    except store.PromptRefused as exc:
        raise plain_error(422, "Couldn't save this Prompt", exc, with_reason=True)


@router.get("/{prompt_id}")
def prompt_sets_get(prompt_id: str) -> dict:
    from okuro.media.prompt_sets import store

    found = store.get(prompt_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such Prompt")
    return found


@router.put("/{prompt_id}")
def prompt_sets_replace(prompt_id: str, prompt: PromptWithDrafts) -> dict:
    from okuro.media.prompt_sets import store

    from okuro.extensions import isolation

    try:
        found = store.replace(prompt_id, prompt, drafts=prompt.drafts)
    except store.PromptRefused as exc:
        raise plain_error(422, "Couldn't save this Prompt", exc, with_reason=True)
    if found is None:
        # kept in another scope: refused — a 404 here made the Make box re-create
        # the Prompt in THIS scope (isolated words in okuro.db, 2026-11-01)
        if isolation.elsewhere("prompt_sets", prompt_id):
            raise HTTPException(status_code=409, detail={
                "error": "This Prompt was written in another scope, so it is not saved here.",
                "scope": isolation.scope_name()})
        raise HTTPException(status_code=404, detail="there is no such Prompt")
    return found


@router.delete("/{prompt_id}")
def prompt_sets_delete(prompt_id: str) -> dict:
    from okuro.media.prompt_sets import store

    if not store.delete(prompt_id):
        raise HTTPException(status_code=404, detail="there is no such Prompt")
    return {"deleted": prompt_id}


# ── P2 · the list library and AI lists (plan 98062cf7 P2) ─────────────────────────
# GET · POST /lists · GET · PUT · DELETE /lists/{list_id} · POST /lists/ai (the AI
# writer; returns the unchecked list) · POST /lists/{list_id}/check ("Looks right")
# · POST /lists/from-group (ticked results → a list, owner Q2) · GET
# /lists/{list_id}/uses (P6: where a list is used) · POST /lists/{list_id}/archive
# · /unarchive · DELETE always (owner 2026-11-04: runs keep their frozen copy;
# a stored Prompt's set says its list was deleted) · POST /lists/{list_id}/recreate
# (an AI list asked again — its items replaced, the old ones kept as one step) ·
# POST /lists/{list_id}/undo-recreate. Logic in okuro.media.prompt_sets.library
# and .ai_list; this block only maps errors to HTTP.


class ListBody(BaseModel):
    """A list the person writes (origin yours)."""

    name: str
    items: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class ListChange(BaseModel):
    """What to change on a list; a field left out stays as it is."""

    model_config = {"extra": "forbid"}

    name: str | None = None
    items: list[str] | None = None
    tags: list[str] | None = None


class AiListBody(BaseModel):
    """"Make a list with AI": the person's words and how many items they ask for."""

    words: str
    asked: int
    name: str = ""
    tags: list[str] = Field(default_factory=list)


class RecreateBody(BaseModel):
    """"Recreate": the words and the count to ask again with — the list's
    stored request and count unless the person changed them."""

    words: str
    asked: int


class FromGroupBody(BaseModel):
    """"Save their <set> as a list": a run, one of its sets, the ticked results."""

    run_id: str
    set: str
    asset_ids: list[str]
    name: str = ""
    tags: list[str] = Field(default_factory=list)


def _refused(exc: Exception) -> HTTPException:
    return plain_error(422, "Couldn't change this list", exc, with_reason=True)


@router.get("/lists")
def prompt_sets_lists(tag: str | None = None, archived: bool = False) -> dict:
    """The library (lists in use), or with ``archived=true`` the archived ones.
    Each list carries ``used`` {prompts, runs}."""
    from okuro.media.prompt_sets import library

    return {"lists": library.all_lists(tag=tag, archived=archived)}


@router.post("/lists", status_code=201)
def prompt_sets_list_create(body: ListBody) -> dict:
    from okuro.media.prompt_sets import library

    try:
        return library.create(body.name, body.items, tags=body.tags)
    except library.ListRefused as exc:
        raise _refused(exc)


@router.post("/lists/ai", status_code=201)
def prompt_sets_list_ai(body: AiListBody) -> dict:
    """The AI writer. The list comes back unchecked: no run uses it before
    POST /lists/{list_id}/check."""
    from okuro.media.prompt_sets import ai_list, library

    try:
        return ai_list.make_list(body.words, body.asked, name=body.name, tags=body.tags)
    except library.ListRefused as exc:
        raise _refused(exc)
    except ai_list.AiListFailed as exc:
        raise plain_error(502, "Couldn't make this list with AI", exc, with_reason=True)


@router.post("/lists/from-group", status_code=201)
def prompt_sets_list_from_group(body: FromGroupBody) -> dict:
    from okuro.media.prompt_sets import library

    try:
        return library.from_group(body.run_id, body.set, body.asset_ids, name=body.name,
                                  tags=body.tags)
    except library.NotFound as exc:
        raise plain_error(404, "Couldn't make a list from these results", exc, with_reason=True)
    except library.ListRefused as exc:
        raise _refused(exc)


@router.get("/lists/{list_id}")
def prompt_sets_list_get(list_id: str) -> dict:
    from okuro.media.prompt_sets import library

    found = library.get(list_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


@router.put("/lists/{list_id}")
def prompt_sets_list_change(list_id: str, body: ListChange) -> dict:
    from okuro.media.prompt_sets import library

    try:
        found = library.update(list_id, name=body.name, items=body.items, tags=body.tags)
    except library.ListRefused as exc:
        raise _refused(exc)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


@router.delete("/lists/{list_id}")
def prompt_sets_list_delete(list_id: str) -> dict:
    from okuro.media.prompt_sets import library

    try:
        gone = library.delete(list_id)
    except library.ListRefused as exc:   # inside an isolation: a list normal okuro keeps
        raise _refused(exc)
    if not gone:
        raise HTTPException(status_code=404, detail="there is no such list")
    return {"deleted": list_id}


@router.post("/lists/{list_id}/check")
def prompt_sets_list_check(list_id: str) -> dict:
    """"Looks right" — from now on a run may use this AI list."""
    from okuro.media.prompt_sets import library

    try:
        found = library.check(list_id)
    except library.ListRefused as exc:
        raise _refused(exc)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


@router.post("/lists/{list_id}/recreate")
def prompt_sets_list_recreate(list_id: str, body: RecreateBody) -> dict:
    """Ask the AI again for an AI list: the new items replace its items, it is
    unchecked again, and the list as it was can come back (undo-recreate).
    A failed answer changes nothing (502)."""
    from okuro.media.prompt_sets import ai_list, library

    try:
        return ai_list.recreate(list_id, body.words, body.asked)
    except library.NotFound as exc:
        raise plain_error(404, "Couldn't ask for this list again", exc, with_reason=True)
    except library.ListRefused as exc:
        raise _refused(exc)
    except ai_list.AiListFailed as exc:
        raise plain_error(502, "Couldn't ask for this list again", exc, with_reason=True)


@router.post("/lists/{list_id}/undo-recreate")
def prompt_sets_list_undo_recreate(list_id: str) -> dict:
    """The list as it was before its last recreate; the step is used up."""
    from okuro.media.prompt_sets import library

    try:
        return library.undo_recreate(list_id)
    except library.NotFound as exc:
        raise plain_error(404, "Couldn't undo this", exc, with_reason=True)
    except library.ListRefused as exc:
        raise _refused(exc)


@router.get("/lists/{list_id}/uses")
def prompt_sets_list_uses(list_id: str) -> dict:
    """Where a list is used (P6): the stored Prompts and the runs said yes to
    whose sets name it, each counted on its own. Only the runs block a delete;
    the Lists page tells how many saved Prompts would lose a set."""
    from okuro.media.prompt_sets import library

    found = library.uses(list_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


@router.post("/lists/{list_id}/archive")
def prompt_sets_list_archive(list_id: str) -> dict:
    """Archive: out of the library listing and the drawer; old Prompts and
    frozen runs still read it."""
    from okuro.media.prompt_sets import library

    found = library.archive(list_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


@router.post("/lists/{list_id}/unarchive")
def prompt_sets_list_unarchive(list_id: str) -> dict:
    from okuro.media.prompt_sets import library

    found = library.unarchive(list_id)
    if found is None:
        raise HTTPException(status_code=404, detail="there is no such list")
    return found


def _one_segment_params_last(r: APIRouter) -> None:
    """Starlette tries routes in order, and a path that is ONE parameter
    segment (``/{prompt_id}``) matches any single segment — it would answer
    GET /lists with "there is no such Prompt". Those routes go last; every
    other route keeps its order (a stable sort). Keep this call BELOW every
    route of this router."""
    depth = r.prefix.count("/") + 1

    def lone(route) -> bool:
        path = getattr(route, "path", "")
        tail = path[len(r.prefix):]
        return (path.startswith(r.prefix) and path.count("/") == depth
                and tail.startswith("/{") and tail.endswith("}"))

    r.routes.sort(key=lone)


_one_segment_params_last(router)
