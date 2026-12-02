# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Role shelf HTTP surface — the ingested files a role reads from.
#   GET/POST /api/roles/{role_id}/shelf, DELETE /api/roles/{role_id}/shelf/{file_id},
#   GET /api/roles/{role_id}/shelf/search, GET+POST /api/roles/{role_id}/shelf/{file_id}/learn
#   (estimate / run), GET /api/files/{file_id}/shelves. Thin over okuro.roles.shelf.
# index: imports | router | class ShelfAdd | def list_shelf | def add_to_shelf |
#        def remove_from_shelf | def search_shelf | def learn_estimate |
#        async def learn | def file_shelves
# AGENT_HEADER_END -->
"""Role shelves over HTTP. Bearer-gated like every /api/* route.

Not loopback-gated, by the same rule as ``/api/files/*`` (web/app.py): the web
UI reaches the daemon through the LAN proxy, and a shelf entry is a reference
to a file the owner already uploaded — it changes no role body and deletes
nothing (remove keeps the file).

Lives in its own module, registered in main.py BEFORE ``roles_router``, so no
path here is ever weighed against that router's ``GET /{role_id}`` wildcard.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(tags=["roles"])


class ShelfAdd(BaseModel):
    file_id: str
    note: Optional[str] = None


def _guard(fn, *a, **kw):
    """Map shelf errors onto HTTP: unknown id → 404, refusal → 400."""
    from okuro.roles.shelf import ShelfError

    try:
        return fn(*a, **kw)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0] if exc.args else exc))
    except ShelfError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/roles/{role_id}/shelf")
def list_shelf(role_id: str):
    from okuro.roles.shelf import shelf_list

    return {"role_id": role_id, "files": _guard(shelf_list, role_id)}


@router.post("/api/roles/{role_id}/shelf", status_code=201)
def add_to_shelf(role_id: str, body: ShelfAdd):
    from okuro.roles.shelf import shelf_add

    return _guard(shelf_add, role_id, body.file_id, body.note, added_by="web")


# /search is declared BEFORE /{file_id} so the literal is not captured as a file id.
@router.get("/api/roles/{role_id}/shelf/search")
def search_shelf(role_id: str, q: str, limit: int = 6):
    from okuro.roles.shelf import shelf_search

    return {"hits": shelf_search(role_id, q, limit=max(1, min(int(limit), 50)))}


@router.delete("/api/roles/{role_id}/shelf/{file_id}")
def remove_from_shelf(role_id: str, file_id: str):
    from okuro.roles.shelf import shelf_remove

    if not shelf_remove(role_id, file_id):
        raise HTTPException(404, f"file {file_id} is not on the shelf of {role_id}")
    return {"removed": True, "role_id": role_id, "file_id": file_id}


@router.get("/api/roles/{role_id}/shelf/{file_id}/learn")
def learn_estimate(role_id: str, file_id: str):
    """What learning this file costs — read before POSTing."""
    from okuro.roles.shelf import shelf_learn_estimate

    return _guard(shelf_learn_estimate, role_id, file_id)


@router.post("/api/roles/{role_id}/shelf/{file_id}/learn")
async def learn(role_id: str, file_id: str):
    """Extract claims from one shelf file (one LLM call, in a worker thread)."""
    from okuro.roles.shelf import shelf_learn

    return await asyncio.to_thread(_guard, shelf_learn, role_id, file_id)


@router.get("/api/files/{file_id}/shelves")
def file_shelves(file_id: str):
    from okuro.roles.shelf import shelves_for_file

    return {"file_id": file_id, "roles": shelves_for_file(file_id)}
