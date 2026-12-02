# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG SELF-FORM API (/api/people-ng/…selfform…) — build
#   contract r2 §2: download a per-person or blank self-form, import a
#   returned file (dry-run / apply), and the language list for the picker.
# index: _html | GET /notices | GET /selfform/languages | GET /selfform/sender |
#   POST /persons/{id}/selfform.html | POST /selfform/blank.html |
#   POST /selfform/import
# AGENT_HEADER_END -->
"""Self-form routes, beside the PEOPLE-NG router (same prefix, same rules).

Thin: peer.profile_v2.selfform and .selfform_import hold the logic; the
error convention is PEOPLE-NG's (``people_ng._call``): ValueError → 400 or
its own status, LookupError → 404. Every self-form refusal's detail is
``{message, code}`` (selfform.SelfformRefused): codes refused · consent ·
closed · wrong_person · confirm_required (+ confirm, person_id) ·
identity_taken · plan_required · plan_changed · expired ·
too_large · too_deep · inactive_person · no_sender · contact (400: no or no valid
contact email) · responsible (400: the Responsible line is too long or has braces) ·
unreviewed (the download's 409) · notice_paused (409: the notice
is not approved — peer.notices) · notice_language (409: approved, but not in
this language) · no_controller (409: the notice has no "responsible" line in this
language).

Downloads are POST: issuing a per-person form stores a row (contract r2
m1). Every mutation is localhost-only; the UI sends the bearer header,
never ``?token=``. The contact email travels in the JSON body, never the
query string (a URL sits in access logs and history), and is written into
the file's notice only; so is the Responsible line (``responsible``). The import body is the returned file, verbatim.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from okuro.orchestrator.api.people_ng import _call, _guard
from okuro.orchestrator.api.people_owner import level_gate

router = APIRouter(prefix="/api/people-ng", tags=["people-ng"],
                   dependencies=[Depends(level_gate)])


def _html(built: dict[str, Any], filename: str, headers: dict[str, str] | None = None):
    from okuro.peer.profile_v2.selfform_html import render

    return HTMLResponse(content=render(built["form"]), headers={
        "Content-Disposition": f'attachment; filename="{filename}"', **(headers or {})})


class SelfformIssue(BaseModel):
    """A download's body: what the file needs that must not sit in a URL."""

    contact: Optional[str] = None     # the email the notice names (review d5204cc4 §3)
    # who the "Responsible:" line names — "<name>, <role>, <company>" (None = the sender)
    responsible: Optional[str] = None


def _coded(message: str, code: str) -> dict[str, str]:
    """The refusal shape every self-form error uses (selfform.SelfformRefused)."""
    return {"message": message, "code": code}


def _issue(fn, *args, **kwargs) -> dict[str, Any]:
    from okuro.peer.survey_guard import UnreviewedLanguage

    def guarded() -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except UnreviewedLanguage as exc:   # a ValueError: a 409 before _call's 400
            raise HTTPException(409, _coded(str(exc), "unreviewed")) from None

    return _call(guarded)


@router.get("/notices")
def list_notices() -> dict:
    """Every privacy notice with its status — the banner reads why a form is
    paused (peer.notices). Open: the texts are what a person is shown."""
    from okuro.peer.notices import notices

    return {"notices": notices()}


@router.get("/selfform/languages")
def selfform_languages() -> dict:
    """``{languages: [{code, label, reviewed, note}], max_bytes, expires_days}``
    — so the picker can warn before the download meets a 409, and the UI
    states the file limits from here, never from its own copy."""
    from okuro.peer.profile_v2.selfform import EXPIRES_DAYS, languages
    from okuro.peer.profile_v2.selfform_import import MAX_BYTES

    return {"languages": languages(), "max_bytes": MAX_BYTES, "expires_days": EXPIRES_DAYS}


@router.get("/selfform/sender")
def selfform_sender(person_id: Optional[str] = None) -> dict:
    """What the download dialog pre-fills (owner decision 2026-11-29, "you
    know who i am"): ``{sender, responsible, email, name, role, company, hat,
    via, missing}`` from the owner's own data (peer.sender.owner_sender) —
    his full name, the Responsible line "<name>, <role>, <company>" of the
    hat that speaks to ``person_id`` (none = a blank form) and that hat's
    email. OWNER level: it carries his email. Reads only; the dialog sends
    what it shows."""
    from okuro.orchestrator.api.people_ng import _require_person
    from okuro.peer.sender import owner_sender

    if person_id:
        _require_person(person_id)
    return owner_sender(person_id)


@router.post("/persons/{person_id}/selfform.html")
def download_person_selfform(person_id: str, request: Request, lang: str = "en",
                             allow_unreviewed: bool = False, sender: Optional[str] = None,
                             body: Optional[SelfformIssue] = None):
    """Issue a per-person form (row, 90-day expiry) and download it. The
    file greets generically and carries the row id only; ``body.contact``
    (required) is the email its notice names."""
    _guard(request)
    from okuro.peer.notices import require_sendable
    from okuro.peer.profile_v2.selfform import issue_form

    # The pause (N5): a real person gets only an approved text, in its language.
    _call(require_sendable, "selfform", person_id, lang)
    built = _issue(issue_form, person_id, lang=lang, sender=sender,
                   contact=body.contact if body else None,
                   responsible=body.responsible if body else None,
                   allow_unreviewed=allow_unreviewed)
    return _html(built, f"okuro-profile-{built['row_id']}-{built['lang']}.html",
                 {"X-Selfform-Row": built["row_id"], "X-Selfform-Expires": built["expires_at"]})


@router.post("/selfform/blank.html")
def download_blank_selfform(request: Request, lang: str = "en", allow_unreviewed: bool = False,
                            sender: Optional[str] = None, body: Optional[SelfformIssue] = None):
    """A blank form — one file for many people; no row until import."""
    _guard(request)
    from okuro.peer.notices import require_sendable
    from okuro.peer.profile_v2.selfform import blank_form

    _call(require_sendable, "selfform_blank", None, lang)   # no person: never a dry run
    built = _issue(blank_form, lang, sender=sender, contact=body.contact if body else None,
                   responsible=body.responsible if body else None,
                   allow_unreviewed=allow_unreviewed)
    return _html(built, f"okuro-profile-blank-{built['lang']}.html")


@router.post("/selfform/import")
async def import_selfform_route(request: Request, dry_run: bool = False,
                                confirm_email_match: bool = False,
                                person_id: Optional[str] = None,
                                plan: Optional[str] = None) -> dict:
    """Body = the returned file. ``dry_run`` writes nothing and returns
    ``plan``; an apply passes that ``plan`` back (409 plan_changed when the
    file would now be imported differently). ``person_id`` refuses a file
    for anyone else; ``confirm_email_match`` is required to apply an
    unverified email match."""
    _guard(request)
    from starlette.concurrency import run_in_threadpool

    from okuro.peer.profile_v2.selfform_import import import_selfform, parse_file

    payload = _call(parse_file, await request.body())

    return await run_in_threadpool(
        _call, import_selfform, payload, dry_run=dry_run,
        confirm_email_match=confirm_email_match, person_id=person_id, plan=plan)
