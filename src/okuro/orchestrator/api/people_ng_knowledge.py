# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG knowledge capture API (/api/people-ng/owner/…) — the
#   survey about a person, the owner's activity log (frozen shapes v1 §5.4,
#   §5.5) and the first-person file/notes import (PEOPLE-PORT W2b). Owner
#   level only: every route needs the owner session.
# index: router | models | survey about a person | activity | imports
# AGENT_HEADER_END -->
"""Owner-level capture routes, beside the owner router (same prefix).

Thin: peer.survey_about and peer.person_activity hold the logic; the error
convention is PEOPLE-NG's (``people_ng._call``): a ValueError with its own
``status_code``/``detail`` answers with them, LookupError → 404.

OWNER ONLY. ``require_owner`` guards the whole router (403
owner_session_required without a session), and every write is labelled
with the session's writer — an activity entry or a survey answer is never
an agent's. Under the owner prefix, ROUTE_LEVELS classes every route here
as owner without a listing.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from okuro.orchestrator.api.people_ng import _call
from okuro.orchestrator.api.people_owner import OWNER_PREFIX, OwnerSession, require_owner

router = APIRouter(prefix=OWNER_PREFIX.rstrip("/"), tags=["people-ng-owner"],
                   dependencies=[Depends(require_owner)])


# ── models ───────────────────────────────────────────────────────────


class SessionIn(BaseModel):
    # "survey" (every item) or "interview" (gaps + the owner's old answers to
    # re-check, plan c5cd5218); any other value is the engine's 400 invalid_mode.
    mode: str = "survey"
    lang: str = "en"
    # "stated" is refused by the engine (400 stated_not_allowed), not here:
    # the code is the contract, a pydantic 422 is not.
    source_default: str = "your_view"
    include_optional: bool = False


class AnswerIn(BaseModel):
    key: str
    answer: Any
    source: Optional[str] = None
    # The owner's explicit "Replace yours?" after an outranked answer whose
    # code is owner_value_exists (owner decision ed15516e). Lifts that rule only.
    replace: bool = False


class ConfirmIn(BaseModel):
    key: str


class SourceIn(BaseModel):
    # your_view | observed; "stated" is the engine's 400 stated_not_allowed.
    source_default: str


class ImportCommitIn(BaseModel):
    draft_id: str = ""
    item_ids: list[str] = Field(default_factory=list)


class ActivityIn(BaseModel):
    kind: Literal["note", "met", "followup"]
    text: Optional[str] = None
    at: Optional[str] = None
    due_at: Optional[str] = None


# ── survey about a person (§5.4) ─────────────────────────────────────


@router.post("/persons/{person_id}/survey-about", status_code=201)
def create_survey_about(person_id: str, body: SessionIn) -> dict:
    from okuro.peer.survey_about import session_create

    return _call(session_create, person_id, mode=body.mode, lang=body.lang,
                 source_default=body.source_default, include_optional=body.include_optional)


@router.get("/persons/{person_id}/survey-about")
def list_survey_about(person_id: str, status: Optional[str] = None) -> dict:
    from okuro.peer.survey_about import sessions_for

    return {"sessions": _call(sessions_for, person_id, status=status)}


@router.get("/survey-about/{session_id}")
def get_survey_about(session_id: str) -> dict:
    from okuro.peer.survey_about import session_get

    return _call(session_get, session_id)


@router.get("/survey-about/{session_id}/next")
def next_survey_item(session_id: str) -> dict:
    from okuro.peer.survey_about import next_item

    return _call(next_item, session_id)


@router.post("/survey-about/{session_id}/answer")
def answer_survey_item(session_id: str, body: AnswerIn) -> dict:
    from okuro.peer.survey_about import answer

    return _call(answer, session_id, body.key, body.answer, source=body.source,
                 replace=body.replace)


@router.post("/survey-about/{session_id}/confirm")
def confirm_survey_item(session_id: str, body: ConfirmIn) -> dict:
    """Interview "Still true": keeps the value, moves its confirmed_at (409
    value_changed when it is no longer the value shown)."""
    from okuro.peer.survey_about import confirm

    return _call(confirm, session_id, body.key)


@router.post("/survey-about/{session_id}/source")
def set_survey_source(session_id: str, body: SourceIn) -> dict:
    """The interview's start step: how its answers are saved, before the first
    one (409 session_started after it)."""
    from okuro.peer.survey_about import session_set_source

    return _call(session_set_source, session_id, body.source_default)


@router.post("/survey-about/{session_id}/finish")
def finish_survey_about(session_id: str) -> dict:
    from okuro.peer.survey_about import finish

    return _call(finish, session_id)


@router.post("/survey-about/{session_id}/cancel")
def cancel_survey_about(session_id: str) -> dict:
    from okuro.peer.survey_about import cancel

    return _call(cancel, session_id)


# ── activity (§5.5) ──────────────────────────────────────────────────


@router.post("/persons/{person_id}/activity", status_code=201)
def create_activity(person_id: str, body: ActivityIn,
                    owner: OwnerSession = Depends(require_owner)) -> dict:
    from okuro.peer.person_activity import activity_add

    return _call(activity_add, person_id, body.kind, text=body.text, at=body.at,
                 due_at=body.due_at, writer=owner.writer)


@router.get("/persons/{person_id}/activity")
def list_activity(person_id: str, kinds: Optional[str] = None, before: Optional[str] = None,
                  limit: int = 50) -> dict:
    from okuro.peer.person_activity import activity_list

    wanted = [k.strip() for k in (kinds or "").split(",") if k.strip()]
    return _call(activity_list, person_id, kinds=wanted, before=before, limit=limit)


@router.post("/activity/{activity_id}/done")
def activity_mark_done(activity_id: str, owner: OwnerSession = Depends(require_owner)) -> dict:
    from okuro.peer.person_activity import activity_done

    return _call(activity_done, activity_id, writer=owner.writer)


@router.delete("/activity/{activity_id}")
def activity_remove(activity_id: str, owner: OwnerSession = Depends(require_owner)) -> dict:
    from okuro.peer.person_activity import activity_delete

    return _call(activity_delete, activity_id, writer=owner.writer)


# ── imports (PEOPLE-PORT W2b, owner decisions 87f6c559 + ed15516e) ─────
# First-person material only; collected_from is the owner's ATTESTATION
# (person | owner), stored and never verified. Extraction runs on the LOCAL
# model only: 503 local_model_unavailable when it is down, 503
# local_model_busy when it is busy with other work; nothing sent anywhere.
# Every proposal lands in the To-confirm queue (/proposals).

# Body keys that would make an import a web reference: refused, not ignored.
_WEB_KEYS = ("url", "source_url", "href", "link")

#: The multipart form a file import's dry run reads — the ONE list: the route
#: reads its form by hand (JSON notes and a multipart file share the path), so
#: FastAPI declares no form fields. ``_dry_run_args`` reads exactly these, and
#: ``create_import.form_fields`` hands them to the upload contract
#: (tests/orchestrator/api/test_upload_contract.py), which checks the page's
#: FormData (lib/people-ng-capture-api.ts importCheck) against them.
IMPORT_FORM_FIELDS = ("kind", "collected_from", "text", "lens", "file")


async def _dry_run_args(request: Request) -> dict:
    ctype = (request.headers.get("content-type") or "").lower()
    if ctype.startswith("multipart/form-data"):
        raw = await request.form()
        if any(raw.get(k) for k in _WEB_KEYS):
            raise HTTPException(400, {"code": "web_ref_refused",
                                      "message": "An import never takes a web address."})
        form = {k: raw.get(k) for k in IMPORT_FORM_FIELDS}
        upload = form.get("file")
        data = filename = None
        if upload is not None and hasattr(upload, "read"):
            from okuro.peer.person_imports import MAX_BYTES

            # Review n1: refuse by the declared size before reading the body,
            # and never hold more than the cap + 1 byte (dry_run then 413s).
            if (getattr(upload, "size", None) or 0) > MAX_BYTES:
                raise HTTPException(413, {"code": "file_too_large",
                                          "message": "The file is larger than 10 MB."})
            data, filename = await upload.read(MAX_BYTES + 1), upload.filename
        return {"kind": str(form.get("kind") or ("file" if upload is not None else "notes")),
                "collected_from": str(form.get("collected_from") or ""),
                "text": form.get("text") if isinstance(form.get("text"), str) else None,
                "filename": filename, "data": data,
                "lens": str(form.get("lens") or "") or None}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — an unreadable body is the caller's error
        raise HTTPException(400, {"code": "invalid_body",
                                  "message": "Send JSON {kind, text, collected_from} or a "
                                             "multipart file."}) from None
    if not isinstance(body, dict):
        raise HTTPException(400, {"code": "invalid_body", "message": "The body is an object."})
    if any(body.get(k) for k in _WEB_KEYS):
        raise HTTPException(400, {"code": "web_ref_refused",
                                  "message": "An import never takes a web address."})
    if body.get("kind") == "file":
        raise HTTPException(400, {"code": "file_required",
                                  "message": "A file import is a multipart upload."})
    return {"kind": str(body.get("kind") or "notes"),
            "collected_from": str(body.get("collected_from") or ""),
            "text": body.get("text") if isinstance(body.get("text"), str) else None,
            "filename": None, "data": None, "lens": body.get("lens") or None}


def _import_call(fn, *args, **kwargs):
    from okuro.peer.extract import LocalModelError

    try:
        return _call(fn, *args, **kwargs)
    except LocalModelError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.post("/persons/{person_id}/imports")
async def create_import(person_id: str, request: Request, dry_run: bool = False,
                        owner: OwnerSession = Depends(require_owner)):
    """``?dry_run=1``: read the material (JSON notes or a multipart file) on the
    local model and return a draft — nothing is written. Without dry_run:
    ``{draft_id, item_ids}`` writes the import and its proposals (201)."""
    from okuro.peer import person_imports as PI

    if dry_run:
        args = await _dry_run_args(request)
        return await run_in_threadpool(_import_call, PI.dry_run, person_id, **args)
    try:
        body = ImportCommitIn(**(await request.json() or {}))
    except Exception:  # noqa: BLE001 — a malformed commit body is a 400, not a 500
        raise HTTPException(400, {"code": "invalid_body",
                                  "message": "Send {draft_id, item_ids}."}) from None
    out = await run_in_threadpool(_import_call, PI.propose, person_id, body.draft_id,
                                  body.item_ids, writer=owner.writer)
    return JSONResponse(out, status_code=201)


create_import.form_fields = IMPORT_FORM_FIELDS  # read by the upload contract test


@router.get("/persons/{person_id}/imports")
def list_person_imports(person_id: str) -> dict:
    from okuro.peer.person_imports import list_imports

    return {"imports": _call(list_imports, person_id)}


async def _purge_intent(request: Request, purge: bool) -> bool:
    """``?purge=1`` or a JSON body of exactly ``{"purge": true}`` — an explicit
    intent. Any other body (unknown keys, ``{}``, ``{"purge": false}``, a
    non-object) is 400 invalid_body, never read as "no purge", which would
    withdraw an active import (m-d1; delta review 3 m1)."""
    raw = await request.body()
    if not raw.strip():
        return purge
    import json

    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if body != {"purge": True} or not isinstance(body.get("purge"), bool):
        raise HTTPException(400, {"code": "invalid_body",
                                  "message": 'Send no body, or exactly {"purge": true}.'})
    return True


@router.delete("/imports/{import_id}")
async def remove_import(import_id: str, request: Request, purge: bool = False,
                        owner: OwnerSession = Depends(require_owner)) -> dict:
    """Withdraw an import (pending items go, what was accepted stays). Only an
    explicit purge (``?purge=1`` / ``{"purge": true}``) deletes a record that
    still has something to undo; a plain call on a withdrawn import is 409
    already_withdrawn (frontend delta review m-d1)."""
    from okuro.peer.person_imports import delete_import

    intent = await _purge_intent(request, purge)
    return await run_in_threadpool(_call, delete_import, import_id, writer=owner.writer,
                                   purge=intent)
