# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG API (/api/people-ng) — owner hats, relations, channels,
#   channel resolve/translate, comm needs, contact, person 360, export, role map.
# index:
#   router | def _guard | def _call
#   models
#   owner hats | vocabularies | relations | channels | persons | profile v2 | map
# AGENT_HEADER_END -->
"""PEOPLE-NG API — the FROZEN contract of plan v2 §4.

The frontend (feat/people-ng-ui) is built against these shapes in parallel:
a shape change here is a contract change and goes through the team lead.

Thin: every route delegates to ``okuro.peer.{owner_hats, relations,
channels, comm_needs, person360}``, where validation lives. The services
raise ``LookupError`` (→ 404) and ``ValueError`` (→ 400); nothing else is
mapped. Mutations are localhost-only — the people.py guard, reused, the same
split as /api/people and /api/crm. The translate route is a mutation (it
writes translation_log and calls a model).

LEVELS (G1): ``people_owner.ROUTE_LEVELS`` + the router-wide ``level_gate``.
Reads here are the AGENT level (peer.agent_view) or owner-only (403 without
the owner session); the owner variants live under /api/people-ng/owner/*.
Every write needs the owner session (N3).

Nothing a route returns is LLM-bound by the server; ``POST .../translate``
reaches a model only through person_translate's firewall.
"""

from __future__ import annotations

from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from okuro.orchestrator.api.people_owner import level_gate, require_owner

router = APIRouter(prefix="/api/people-ng", tags=["people-ng"],
                   dependencies=[Depends(level_gate)])


def _guard(request: Request) -> None:
    from okuro.orchestrator.api.people import _require_localhost_pe

    _require_localhost_pe(request)


def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except KeyError:
        # KeyError subclasses LookupError, but a missing dict key is a bug,
        # not a missing person: a 500, never a 404 (V2 review m6).
        raise
    except LookupError as exc:
        raise HTTPException(404, str(exc).strip("'\"")) from exc
    except ValueError as exc:
        # A ValueError may carry its own status and body: the profile v2
        # provenance rule refuses with 409 and names what is there now.
        raise HTTPException(getattr(exc, "status_code", 400),
                            getattr(exc, "detail", None) or str(exc)) from exc


def _require_person(person_id: str) -> None:
    from okuro.db import get_db

    if not get_db().fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise HTTPException(404, f"Person not found: {person_id}")


# ── models ───────────────────────────────────────────────────────────


class OwnerHatIn(BaseModel):
    label: str
    company_id: Optional[str] = None
    role: Optional[str] = None
    role_class: Optional[str] = None
    context: Literal["work", "private", "civic"] = "work"
    is_default: bool = False
    valid_from: Optional[str] = None
    notes: Optional[str] = None
    email: Optional[str] = None        # owner level, like notes (migration 294)


class OwnerHatPatch(BaseModel):
    label: Optional[str] = None
    company_id: Optional[str] = None
    role: Optional[str] = None
    role_class: Optional[str] = None
    context: Optional[Literal["work", "private", "civic"]] = None
    is_default: Optional[bool] = None
    status: Optional[Literal["active", "past"]] = None
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    notes: Optional[str] = None
    email: Optional[str] = None


class RelationIn(BaseModel):
    person_a: str
    hat_a: Optional[str] = None
    person_b: str
    hat_b: Optional[str] = None
    type: str
    valid_from: Optional[str] = None
    notes: Optional[str] = None


class RelationPatch(BaseModel):
    hat_a: Optional[str] = None
    hat_b: Optional[str] = None
    type: Optional[str] = None
    status: Optional[Literal["active", "past"]] = None
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    notes: Optional[str] = None


class ChannelIn(BaseModel):
    owner_hat_id: str
    person_id: str
    hat_id: Optional[str] = None
    capacity: Optional[Literal["hat", "private"]] = None
    relation_type: Optional[str] = None
    purpose_kind: Optional[str] = None
    purpose: Optional[str] = None
    project_slug: Optional[str] = None
    brand_company_id: Optional[str] = None
    language: Optional[str] = None
    register: Optional[Literal["formal", "neutral", "informal"]] = None


class ChannelPatch(BaseModel):
    owner_hat_id: Optional[str] = None
    person_id: Optional[str] = None
    hat_id: Optional[str] = None
    capacity: Optional[Literal["hat", "private"]] = None
    relation_type: Optional[str] = None
    purpose_kind: Optional[str] = None
    purpose: Optional[str] = None
    project_slug: Optional[str] = None
    brand_company_id: Optional[str] = None
    language: Optional[str] = None
    register: Optional[Literal["formal", "neutral", "informal"]] = None
    status: Optional[Literal["active", "archived"]] = None


class TranslateIn(BaseModel):
    text: str
    context: Optional[str] = None


class ModalityIn(BaseModel):
    modality: str
    usage: Literal["required", "prohibited", "preferred"]
    rank: Optional[int] = None
    basis: Optional[Literal["self_stated", "owner_observed", "proposal"]] = None
    source: Optional[str] = None


class CommNeedsIn(BaseModel):
    """CommNeeds without tolerance (derived, never written). An extra
    ``tolerance`` key from a round-tripped GET is ignored."""

    modalities: list[ModalityIn] = []
    time_budget_minutes: Optional[int] = None
    canonical_form: Optional[str] = None
    # Profile v2 is the home (O2): replacing a stronger value needs this (409).
    override: bool = False


class ContactIn(BaseModel):
    contact: dict[str, Any]


class ProfileIn(BaseModel):
    """Profile v2 PUT (build contract cc075887 §4.3). Values stay ``Any`` so
    the store's strict validation answers (400 detail), not a Pydantic
    coercion (``"3"`` → 3, ``true`` → 1)."""

    lens: str = "all"
    source: str
    sliders: dict[str, Any] = {}
    practical: dict[str, Any] = {}
    # Replace a value from a stronger source (M9). Without it: 409 naming it.
    override: bool = False


# ── owner hats ───────────────────────────────────────────────────────


@router.get("/owner-hats")
def list_owner_hats() -> dict:
    """Agent level: the owner's hats without his notes."""
    from okuro.peer.agent_view import agent_owner_hat
    from okuro.peer.owner_hats import owner_hat_list

    return {"hats": [agent_owner_hat(h) for h in owner_hat_list()]}


@router.post("/owner-hats")
def create_owner_hat(body: OwnerHatIn, request: Request) -> dict:
    _guard(request)
    from okuro.peer.owner_hats import owner_hat_add

    return _call(owner_hat_add, **body.model_dump())


@router.put("/owner-hats/{hat_id}")
def update_owner_hat(hat_id: str, body: OwnerHatPatch, request: Request) -> dict:
    _guard(request)
    from okuro.peer.owner_hats import owner_hat_update

    return _call(owner_hat_update, hat_id, **body.model_dump(exclude_unset=True))


@router.delete("/owner-hats/{hat_id}")
def delete_owner_hat(hat_id: str, request: Request) -> dict:
    """Retires the hat (status past) and archives its channels — no hard delete."""
    _guard(request)
    from okuro.peer.owner_hats import owner_hat_retire

    if not owner_hat_retire(hat_id):
        raise HTTPException(404, f"Owner hat not found: {hat_id}")
    return {"ok": True}


# ── vocabularies ─────────────────────────────────────────────────────


@router.get("/relation-types")
def list_relation_types() -> dict:
    from okuro.peer.relations import relation_types

    return {"types": relation_types()}


@router.get("/role-requirements")
def list_role_requirements() -> dict:
    from okuro.peer.channels import ROLE_REQUIREMENTS

    return {"requirements": {k: dict(v) for k, v in ROLE_REQUIREMENTS.items()}}


# ── relations ────────────────────────────────────────────────────────


@router.get("/relations")
def list_relations(person_id: Optional[str] = None) -> dict:
    """Agent level: relations without notes and source (L3)."""
    from okuro.peer.agent_view import agent_relation
    from okuro.peer.relations import relation_list

    return {"relations": [agent_relation(r) for r in relation_list(person_id)]}


@router.post("/relations")
def create_relation(body: RelationIn, request: Request) -> dict:
    _guard(request)
    from okuro.peer.relations import relation_add

    # The writer is named, as every people write is (PA3.3): this one is the page.
    return _call(relation_add, **body.model_dump(), source=require_owner(request).writer)


@router.put("/relations/{relation_id}")
def update_relation(relation_id: str, body: RelationPatch, request: Request) -> dict:
    _guard(request)
    from okuro.peer.relations import relation_update

    return _call(relation_update, relation_id, **body.model_dump(exclude_unset=True))


@router.delete("/relations/{relation_id}")
def delete_relation(relation_id: str, request: Request) -> dict:
    _guard(request)
    from okuro.peer.relations import relation_delete

    if not relation_delete(relation_id):
        raise HTTPException(404, f"Relation not found: {relation_id}")
    return {"ok": True}


# ── channels ─────────────────────────────────────────────────────────


@router.get("/channels")
def list_channels(person_id: Optional[str] = None, owner_hat_id: Optional[str] = None,
                  status: Optional[str] = None) -> dict:
    """Agent level: channels without the free-text purpose (L3)."""
    from okuro.peer.agent_view import agent_channel
    from okuro.peer.channels import channel_list

    return {"channels": [agent_channel(c) for c in
                         channel_list(person_id=person_id, owner_hat_id=owner_hat_id,
                                      status=status)]}


@router.post("/channels")
def create_channel(body: ChannelIn, request: Request) -> dict:
    _guard(request)
    from okuro.peer.channels import channel_add

    return _call(channel_add, **body.model_dump())


@router.put("/channels/{channel_id}")
def update_channel(channel_id: str, body: ChannelPatch, request: Request) -> dict:
    _guard(request)
    from okuro.peer.channels import channel_update

    return _call(channel_update, channel_id, **body.model_dump(exclude_unset=True))


@router.delete("/channels/{channel_id}")
def archive_channel(channel_id: str, request: Request) -> dict:
    """Archives (status=archived); a channel's history is never deleted here."""
    _guard(request)
    from okuro.peer.channels import channel_archive

    if not channel_archive(channel_id):
        raise HTTPException(404, f"Channel not found: {channel_id}")
    return {"ok": True}


@router.get("/channels/{channel_id}/resolve")
def resolve_channel(channel_id: str) -> dict:
    """Agent level (AgentResolve); the full one is /owner/channels/{id}/resolve."""
    from okuro.peer.agent_view import agent_resolve
    from okuro.peer.channels import channel_resolve

    return agent_resolve(_call(channel_resolve, channel_id))


@router.post("/channels/{channel_id}/translate")
def translate_on_channel(channel_id: str, body: TranslateIn, request: Request) -> dict:
    """person_translate(channel_id=) for the channel's person.

    The channel-state rules live in person_translate (one rule for every
    caller); its ``refusal`` (channel_archived, owner_hat_retired) is a 400
    here. Any other
    failed or refused translation is a 502 carrying the reason; the attempt
    is logged either way (person_translate's contract).
    """
    _guard(request)
    from okuro.peer import translate
    from okuro.peer.channels import channel_get

    ch = channel_get(channel_id)
    if not ch:
        raise HTTPException(404, f"Channel not found: {channel_id}")
    if not body.text.strip():
        raise HTTPException(400, "text is empty")
    res = translate.person_translate(ch["person"]["id"], body.text, context=body.context,
                                     channel_id=channel_id)
    # Only the channel's own refusals are the caller's to fix. A blocked
    # render also carries a refusal ("blocked"); its error names the reasons.
    if res.get("refusal") in translate.CHANNEL_REFUSALS:
        raise HTTPException(400, res["error"])
    if not res.get("success"):
        raise HTTPException(502, res.get("error") or "translation failed")
    return {"translated_text": res["translated"], "channel_id": channel_id,
            "why": res.get("resolution_why") or [], "log_id": res.get("log_id")}


# ── persons ──────────────────────────────────────────────────────────


@router.get("/persons/{person_id}/comm-needs")
def get_comm_needs(person_id: str) -> dict:
    _require_person(person_id)
    from okuro.peer.comm_needs import comm_needs_get

    return comm_needs_get(person_id)


@router.put("/persons/{person_id}/comm-needs")
def put_comm_needs(person_id: str, body: CommNeedsIn, request: Request) -> dict:
    _guard(request)
    from okuro.peer.comm_needs import comm_needs_set

    return _call(comm_needs_set, person_id,
                 modalities=[m.model_dump() for m in body.modalities],
                 time_budget_minutes=body.time_budget_minutes,
                 canonical_form=body.canonical_form, override=body.override,
                 writer=require_owner(request).writer)


@router.put("/persons/{person_id}/contact")
def put_contact(person_id: str, body: ContactIn, request: Request) -> dict:
    """Replace persons.contact — the one source for contact data. Frozen keys
    (peer.persons.CONTACT_FIELDS + other:[{label, value}]); returns the
    cleaned object as stored."""
    _guard(request)
    _require_person(person_id)
    from okuro.db import get_db
    from okuro.peer.persons import contact_validate, person_set_fields
    from okuro.peer.relations import require_active_person

    db = get_db()
    _call(require_active_person, db, person_id)
    contact = _call(contact_validate, body.contact)
    # The data layer writes the row: history + the owner-field rule + event.
    _call(person_set_fields, person_id, {"contact": contact}, origin=require_owner(request).writer)
    return {"contact": contact}


@router.get("/persons/{person_id}/360")
def get_person_360(person_id: str) -> dict:
    """Agent360; the owner's 360 is /owner/persons/{id}/360."""
    from okuro.peer.agent_view import agent_360

    view = agent_360(person_id)
    if view is None:
        raise HTTPException(404, f"Person not found: {person_id}")
    return view


@router.get("/persons/{person_id}/export")
def export_person(person_id: str) -> dict:
    from okuro.peer.person360 import person_export

    out = person_export(person_id)
    if out is None:
        raise HTTPException(404, f"Person not found: {person_id}")
    return out


# ── profile v2 (build contract cc075887 §4.1–4.3, §4.6) ──────────────
#
# Delegates to okuro.peer.profile_v2. Nothing here reaches a model: the
# LLM-bound read is cognitive_profile.profile_ops_for_llm.


@router.get("/profile/meta")
def get_profile_meta() -> dict:
    from okuro.peer.profile_v2.select import profile_meta

    return profile_meta()


@router.get("/profile/allowlist")
def get_profile_allowlist() -> dict:
    from okuro.peer.profile_v2.select import allowlist_view

    return allowlist_view()


@router.get("/persons/{person_id}/profile")
def get_profile(person_id: str, lens: str = "all") -> dict:
    from okuro.peer.profile_v2.store import profile_view

    return _call(profile_view, person_id, lens)


@router.put("/persons/{person_id}/profile")
def put_profile(person_id: str, body: ProfileIn, request: Request) -> dict:
    """null clears a key; "none" on a hat lens = nothing for that hat;
    access_needs need source 'stated' and consent:true; a lower-rank write
    over a stronger value is 409 unless override:true."""
    _guard(request)
    from okuro.peer.profile_v2.store import profile_view, put_values

    _call(put_values, person_id, lens=body.lens, source=body.source,
          sliders=body.sliders, practical=body.practical, writer=require_owner(request).writer,
          override=body.override)
    return _call(profile_view, person_id, body.lens)


# ── map ──────────────────────────────────────────────────────────────


@router.get("/map")
def get_role_map(act_as: Optional[str] = None) -> dict:
    """AgentMap; the owner's map is /owner/map."""
    from okuro.peer.agent_view import agent_map

    return _call(agent_map, act_as=act_as)
