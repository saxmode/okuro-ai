# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG owner surface (/api/people-ng/owner/*) — the owner
#   session (keyring proof → HttpOnly SameSite=Strict cookie, 15-min sliding
#   TTL), require_owner for every owner-level and write route, and
#   ROUTE_LEVELS: the declared level of every people-family route.
# index: constants | session store | require_owner | models | unlock/lock/status |
#   owner reads | ROUTE_LEVELS | level_of | level_gate
# AGENT_HEADER_END -->
"""PEOPLE-NG owner surface — frozen shapes v1 §5.2 (contract r2 §2).

The bearer is not an owner proof: any same-UID process can fetch it from
/api/auth/token over loopback, and agents do. An **owner session** is. It is
opened by the same proof the keyring accepts —
``KeyringStorage.verify_unlock_secret``: the master password or the unlock
code — and carried by an HttpOnly, SameSite=Strict cookie the SPA never reads.

The session store is this module's own, not the keyring's (D-B1-5): it maps a
random token to an expiry and holds no decrypting ``KeyringStorage``, so an
owner cookie never works as an ``X-Keyring-Session``. Same TTL constant, same
sliding rule (every owner request moves the expiry), cleared on restart and
deploy. ``status`` never slides it: a polling page must not keep a session
alive by itself.

Honest claim, printed by the UI verbatim: "people-record owner fields are not
served to agent paths" — not "owner views never reach models". The three
residuals are in RESIDUALS.

Nothing here touches BearerAuthMiddleware: every route below still needs the
bearer; the owner check is a dependency on top of it.
"""

from __future__ import annotations

import logging
import secrets as _secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Literal, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from okuro.peer.profile_v2.store import OWNER_WRITER  # the one definition (B2)

logger = logging.getLogger("okuro.orchestrator.api.people_owner")

OWNER_PREFIX = "/api/people-ng/owner/"


def _gate(request: Request) -> None:
    level_gate(request)  # defined below; resolved per request


router = APIRouter(prefix=OWNER_PREFIX.rstrip("/"), tags=["people-ng-owner"],
                   dependencies=[Depends(_gate)])

OWNER_COOKIE = "okuro_owner"
CLAIM = "people-record owner fields are not served to agent paths"
RESIDUALS = (
    "Any process running as you on this machine is root-equivalent here and can read "
    "the store directly.",
    "An agent driving your real Chrome may inherit this unlocked session.",
    "Owner views also live in okuro memories, artifacts and notes, which this lock "
    "does not cover.",
)

UNLOCK_LIMIT = 5          # refused unlocks …
UNLOCK_WINDOW_S = 60.0    # … per this window, then 429


def _now() -> float:
    return time.time()


def _ttl() -> int:
    from okuro.orchestrator.api.keyring import _SESSION_TTL

    return _SESSION_TTL


def _iso(epoch: Optional[float]) -> Optional[str]:
    """An epoch as the one response format (peer.stamps.iso_z)."""
    if epoch is None:
        return None
    from okuro.peer.stamps import DB_FMT, iso_z

    return iso_z(datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(DB_FMT))


# ── session store ────────────────────────────────────────────────────
# In-memory only. {token: expires_at_epoch}. Never persisted.

_owner_sessions: dict[str, float] = {}
_owner_lock = threading.Lock()
_unlock_failures: list[float] = []


def _purge(now: float) -> None:
    for tok in [t for t, exp in _owner_sessions.items() if exp <= now]:
        _owner_sessions.pop(tok, None)


@dataclass(frozen=True)
class OwnerSession:
    """A live owner session, as ``require_owner`` hands it to a route."""

    expires_at: str
    writer: str = OWNER_WRITER


def _session_state(request: Request) -> tuple[str, Optional[float]]:
    """("valid", expiry) · ("missing", None) · ("expired", None). Never slides."""
    tok = request.cookies.get(OWNER_COOKIE)
    if not tok:
        return "missing", None
    now = _now()
    with _owner_lock:
        _purge(now)
        exp = _owner_sessions.get(tok)
    return ("valid", exp) if exp is not None else ("expired", None)


def require_owner(request: Request) -> OwnerSession:
    """The owner gate for every owner-level and write route (403 otherwise).

    Usable as ``Depends(require_owner)`` or called directly, like the loopback
    guards. A hit slides the TTL. Owner-session writes are labelled
    ``OWNER_WRITER``.
    """
    tok = request.cookies.get(OWNER_COOKIE)
    now = _now()
    with _owner_lock:
        _purge(now)
        live = bool(tok) and tok in _owner_sessions
        if live:
            exp = now + _ttl()
            _owner_sessions[tok] = exp
    if not live:
        reason = "expired" if tok else "missing"
        raise HTTPException(403, {
            "code": "owner_session_required",
            "reason": reason,
            "message": ("The owner view locked itself after 15 minutes without use. "
                        "Unlock it again." if reason == "expired"
                        else "Unlock the owner view first."),
        })
    return OwnerSession(expires_at=_iso(exp))


# ── models ───────────────────────────────────────────────────────────


class UnlockIn(BaseModel):
    # No min_length: an absent or empty proof is a refused unlock (403), not a
    # request-shape failure (422). The gate decides, not pydantic.
    secret: str = Field(default="")


def _session_body(unlocked: bool, expires_at: Optional[float]) -> dict:
    return {"unlocked": unlocked, "expires_at": _iso(expires_at), "ttl_seconds": _ttl(),
            "claim": CLAIM, "residuals": list(RESIDUALS)}


def _set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(OWNER_COOKIE, token, httponly=True, samesite="strict", path="/api",
                        secure=request.url.scheme == "https")


# ── routes ───────────────────────────────────────────────────────────


@router.post("/unlock")
def unlock(body: UnlockIn, request: Request, response: Response) -> dict:
    """Open an owner session against the keyring proof (master password or
    unlock code). Loopback only; 5 refusals per minute, then 429."""
    from okuro.orchestrator.api.people import _require_localhost_pe

    _require_localhost_pe(request)
    now = _now()
    with _owner_lock:
        _unlock_failures[:] = [t for t in _unlock_failures if t > now - UNLOCK_WINDOW_S]
        if len(_unlock_failures) >= UNLOCK_LIMIT:
            retry = max(1, int(_unlock_failures[0] + UNLOCK_WINDOW_S - now + 0.999))
            raise HTTPException(429, {
                "code": "owner_unlock_rate_limited", "retry_after_s": retry,
                "message": f"Too many refused unlocks. Try again in {retry} s."})

    from okuro.keyring import KeyringStorage
    from okuro.orchestrator.api.keyring import _unlock_help

    probe = KeyringStorage()
    if not probe.is_initialized:
        raise HTTPException(400, {"code": "keyring_not_initialized",
                                  "message": "The keyring is not set up yet — finish "
                                             "onboarding first."})
    try:
        proof = probe.verify_unlock_secret(body.secret)
        mode = probe.vault_mode
    except Exception as exc:  # noqa: BLE001 — never echo the attempt
        logger.exception("owner unlock verification failed")
        raise HTTPException(500, f"Unlock failed: {type(exc).__name__}") from None
    if proof is None:
        logger.warning("owner unlock refused (vault_mode=%s)", mode)
        with _owner_lock:
            _unlock_failures.append(now)
        # 403, never 401: the SPA retries every 401 with a token refresh.
        raise HTTPException(403, {"code": "owner_unlock_refused",
                                  "message": _unlock_help(mode)})

    token = _secrets.token_urlsafe(32)
    expires = now + _ttl()
    with _owner_lock:
        _purge(now)
        _owner_sessions[token] = expires
    _set_cookie(response, request, token)
    return _session_body(True, expires)


@router.post("/lock")
def lock(request: Request, response: Response) -> dict:
    """End this browser's owner session. Idempotent."""
    tok = request.cookies.get(OWNER_COOKIE)
    if tok:
        with _owner_lock:
            _owner_sessions.pop(tok, None)
    response.delete_cookie(OWNER_COOKIE, path="/api", httponly=True, samesite="strict",
                           secure=request.url.scheme == "https")
    return _session_body(False, None)


@router.get("/status")
def status(request: Request) -> dict:
    """Is this browser's owner view unlocked? Never slides the TTL."""
    state, exp = _session_state(request)
    return _session_body(state == "valid", exp)


# ── owner reads (frozen shapes v1 §5.3; B2 builds the models) ────────
# Every route here is owner level: the router's level_gate requires the
# session before the handler runs.


def _found(value, what: str):
    if value is None:
        raise HTTPException(404, f"{what} not found")
    return value


def _person_or_404(person_id: str) -> None:
    from okuro.db import get_db

    if not get_db().fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise HTTPException(404, f"Person not found: {person_id}")


@router.get("/persons")
def owner_persons(q: Optional[str] = None) -> dict:
    """The owner's Directory: AgentMapRow & the owner columns, newest model
    from person360 (B2). ``q`` searches name, hats, organization, role and
    notes on the server; notes themselves are never in the list."""
    from okuro.db import get_db
    from okuro.peer.agent_view import agent_people
    from okuro.peer.person360 import normalize_tags, person_360
    from okuro.peer.stamps import iso_z

    db = get_db()
    rows = {r["id"]: r for r in db.fetchall(
        "SELECT id, organization, role, relation_to_user, tags, notes, updated_at "
        "FROM persons WHERE active = 1")}
    needle = (q or "").strip().lower()
    out = []
    for p in agent_people(db=db):
        r = rows.get(p["id"])
        if r is None:
            continue
        if needle:
            hay = " ".join(str(x or "") for x in (
                p["display_name"], r["organization"], r["role"], r["notes"],
                *[f"{h.get('role') or ''} {h.get('company_name') or ''}" for h in p["hats"]],
            )).lower()
            if needle not in hay:
                continue
        view = person_360(p["id"]) or {}
        out.append({
            "id": p["id"], "display_name": p["display_name"], "hats": p["hats"],
            "relation_type": p["relation_type"], "scope": p["scope"],
            "relation_to_user": r["relation_to_user"], "organization": r["organization"],
            "role": r["role"], "tags": normalize_tags(r["tags"]),
            "last_touch": view.get("last_touch"), "profile": view.get("profile"),
            "updated_at": iso_z(r["updated_at"]),
        })
    return {"level": "owner", "people": out}


@router.get("/persons/{person_id}/360")
def owner_person_360(person_id: str) -> dict:
    from okuro.peer.person360 import person_360

    return {"level": "owner", **_found(person_360(person_id), f"Person {person_id}")}


@router.get("/persons/{person_id}/profile")
def owner_profile(person_id: str, lens: str = "all") -> dict:
    """OwnerProfile: the Profile plus what a render may add beyond its lines
    (topic_candidates) and whether renders refuse (render_refusal) — the
    Read tab's "Profile lines sent to the AI" (PEOPLE-PORT W1). Owner level
    only: both name v1 knowledge labels and constraint kinds. Plus where the
    role suggestions come from (suggestion_from, PEOPLE-PORT W2a)."""
    from okuro.orchestrator.api.people_ng import _call
    from okuro.peer.crm import suggestion_origin
    from okuro.peer.profile_v2.store import profile_view
    from okuro.peer.reader_view import render_disclosure

    view = _call(profile_view, person_id, lens)
    return {**view, **render_disclosure(person_id),
            "suggestion_from": suggestion_origin(person_id, view["lens"])}


@router.get("/persons/{person_id}/comm-needs")
def owner_comm_needs(person_id: str) -> dict:
    from okuro.peer.comm_needs import comm_needs_get

    _person_or_404(person_id)
    return comm_needs_get(person_id)


@router.get("/persons/{person_id}/export")
def owner_export(person_id: str) -> dict:
    from okuro.peer.person360 import person_export

    return _found(person_export(person_id), f"Person {person_id}")


@router.get("/persons/{person_id}/sources")
def owner_sources(person_id: str, applied_only: bool = True) -> dict:
    from okuro.peer.sources import list_sources

    _person_or_404(person_id)
    return {"sources": list_sources(person_id, applied_only=applied_only)}


@router.get("/legacy-sources/counts")
def owner_legacy_source_counts() -> dict:
    """COUNTS ONLY (owner decision ed15516e (2)): the applied v1 ledger rows
    by source_type and scope — no names, ids, values or refs. The per-person
    list is GET /persons/{id}/sources; remove is DELETE /api/people/{id}/sources."""
    from okuro.peer.sources import legacy_source_counts

    return legacy_source_counts()


@router.get("/relations")
def owner_relations(person_id: Optional[str] = None) -> dict:
    from okuro.peer.relations import relation_list

    return {"relations": relation_list(person_id)}


@router.get("/channels")
def owner_channels(person_id: Optional[str] = None, owner_hat_id: Optional[str] = None,
                   status: Optional[str] = None) -> dict:
    from okuro.peer.channels import channel_list

    return {"channels": channel_list(person_id=person_id, owner_hat_id=owner_hat_id,
                                     status=status)}


@router.get("/channels/{channel_id}/resolve")
def owner_resolve(channel_id: str) -> dict:
    from okuro.orchestrator.api.people_ng import _call
    from okuro.peer.channels import channel_resolve

    return _call(channel_resolve, channel_id)


@router.get("/owner-hats")
def owner_hats() -> dict:
    from okuro.peer.owner_hats import owner_hat_list

    return {"hats": owner_hat_list()}


@router.get("/map")
def owner_map(act_as: Optional[str] = None) -> dict:
    """The RoleMap plus, OWNER LEVEL ONLY, ``activity``: per map person the
    texts adapted for them (PEOPLE-PORT W4) — {person_id: {count, last_at}},
    a person with none absent. Counted by THE one definition
    (translate.translation_stats), over the record and every duplicate merged
    into it, as the 360 timeline counts. The agent map (agent_view.agent_map)
    never carries it: a leak test pins that."""
    from okuro.db import get_db
    from okuro.orchestrator.api.people_ng import _call
    from okuro.peer.person360 import role_map
    from okuro.peer.persons import person_ids
    from okuro.peer.stamps import iso_z
    from okuro.peer.translate import adapted_total, translation_stats

    m = _call(role_map, act_as=act_as)
    db = get_db()
    ids = {p["id"]: person_ids(db, p["id"]) for p in m["persons"]}
    stats = translation_stats(person_ids=[i for group in ids.values() for i in group])
    activity = {}
    for pid, group in ids.items():
        total = adapted_total(stats, group)
        if total:
            activity[pid] = {"count": total["count"], "last_at": iso_z(total["last_at"])}
    return {"level": "owner", **m, "activity": activity}


# ── proposals (RQ, frozen shapes v1 §5.6) ────────────────────────────


class RejectIn(BaseModel):
    reason: Optional[str] = None


class ApplyIn(BaseModel):
    # The owner's explicit "Replace yours?" after a 409 owner_value_exists
    # (an import over a value the owner set, owner decision ed15516e).
    replace: bool = False


def _ledger(fn, *args, **kwargs):
    """LookupError → 404; a ValueError carrying status_code/detail → that."""
    try:
        return fn(*args, **kwargs)
    except KeyError:
        raise
    except LookupError as exc:
        raise HTTPException(404, str(exc).strip("'\"")) from exc
    except ValueError as exc:
        raise HTTPException(getattr(exc, "status_code", 400),
                            getattr(exc, "detail", None) or str(exc)) from exc


def _proposal_person(source_id: str) -> str:
    from okuro.db import get_db

    row = get_db().fetchone("SELECT person_id FROM person_sources WHERE id = ?", (source_id,))
    if not row:
        raise HTTPException(404, f"No source `{source_id}`")
    return row["person_id"]


@router.get("/proposals")
def owner_proposals(person_id: Optional[str] = None, status: str = "pending") -> dict:
    from okuro.peer.sources import list_proposals

    out = _ledger(list_proposals, person_id=person_id, status=status)
    return {"proposals": out, "total": len(out)}


@router.post("/proposals/{source_id}/apply")
def owner_apply_proposal(source_id: str, body: Optional[ApplyIn] = None) -> dict:
    """Accept a proposal cluster. An import's trait goes to the v2 store as
    your_view, origin import; over a value the owner set it is 409
    owner_value_exists until the body says ``{"replace": true}``."""
    from okuro.peer.sources import apply_proposal_cluster

    return _ledger(apply_proposal_cluster, _proposal_person(source_id), source_id,
                   replace=bool(body and body.replace))


@router.post("/proposals/{source_id}/reject")
def owner_reject_proposal(source_id: str, body: Optional[RejectIn] = None) -> dict:
    """Reject the whole cluster. ``reason`` is accepted and not stored: it
    would be owner free text in a ledger the proposing agent can list."""
    from okuro.peer.sources import reject_proposal_cluster

    return _ledger(reject_proposal_cluster, _proposal_person(source_id), source_id)


# ── memory links + prefs (U-P2a, frozen shapes v1 §5.7) ──────────────


class PinIn(BaseModel):
    ref: str
    quote: str
    reveal_ack: bool = False


class DismissIn(BaseModel):
    ref: str


class MemoryPrefsIn(BaseModel):
    allow_projects: list[str] = Field(default_factory=list)
    deny_projects: list[str] = Field(default_factory=list)


class MemoryAllowIn(BaseModel):
    allow_project: str


@router.get("/persons/{person_id}/memory-links")
def owner_memory_links(person_id: str, reveal: bool = False) -> dict:
    from okuro.peer.memory_links import memory_links

    return _ledger(memory_links, person_id, reveal=reveal)


@router.get("/persons/{person_id}/memory-links/{ref}/snippet")
def owner_memory_snippet(person_id: str, ref: str, reveal: bool = False) -> dict:
    from okuro.peer.memory_links import snippet

    return _ledger(snippet, person_id, ref, reveal=reveal)


@router.post("/persons/{person_id}/memory-links/pin", status_code=201)
def owner_memory_pin(person_id: str, body: PinIn, request: Request) -> dict:
    from okuro.peer.memory_links import pin

    s = require_owner(request)
    return _ledger(pin, person_id, body.ref, body.quote, writer=s.writer,
                   reveal_ack=body.reveal_ack)


@router.post("/persons/{person_id}/memory-links/dismiss")
def owner_memory_dismiss(person_id: str, body: DismissIn, request: Request) -> dict:
    from okuro.peer.memory_links import dismiss

    s = require_owner(request)
    return {"prefs": _ledger(dismiss, person_id, body.ref, writer=s.writer)}


@router.get("/persons/{person_id}/memory-prefs")
def owner_memory_prefs(person_id: str) -> dict:
    from okuro.peer.memory_links import prefs_get

    _person_or_404(person_id)
    return prefs_get(person_id)


@router.put("/persons/{person_id}/memory-prefs")
def owner_memory_prefs_put(person_id: str, body: MemoryPrefsIn, request: Request) -> dict:
    from okuro.peer.memory_links import prefs_put

    s = require_owner(request)
    return _ledger(prefs_put, person_id, body.allow_projects, body.deny_projects,
                   writer=s.writer)


@router.patch("/persons/{person_id}/memory-prefs")
def owner_memory_prefs_allow(person_id: str, body: MemoryAllowIn, request: Request) -> dict:
    """Allow ONE project for this person, server side — the deny list and the
    dismissals are untouched (memory_links.prefs_allow)."""
    from okuro.peer.memory_links import prefs_allow

    s = require_owner(request)
    return _ledger(prefs_allow, person_id, body.allow_project, writer=s.writer)


@router.delete("/persons/{person_id}/memory-prefs/dismissed/{ref}")
def owner_memory_undismiss(person_id: str, ref: str) -> dict:
    from okuro.peer.memory_links import undismiss

    return _ledger(undismiss, person_id, ref)


# ── new names in okuro memory (peer.name_candidates, plan 42004a51 §9) ──
# Owner level only (everything under OWNER_PREFIX): no agent route, no MCP
# tool, no export. The names are read here and nowhere else.


class AddNameIn(BaseModel):
    # work → professional (survey todo); friend / family → private scope
    relation: Literal["work", "friend", "family"]


class DismissNameIn(BaseModel):
    reason: Literal["not_person", "never_ask"]


class NameProjectsIn(BaseModel):
    read: list[str] = Field(default_factory=list)


@router.get("/name-candidates")
def owner_name_candidates() -> dict:
    from okuro.peer.name_candidates import owner_list

    return owner_list()


@router.post("/name-candidates/{candidate_id}/add")
def owner_name_add(candidate_id: str, body: AddNameIn, request: Request) -> dict:
    """person_add with the owner's choice; 409 when the person exists."""
    from okuro.peer.name_candidates import owner_add

    s = require_owner(request)
    return _ledger(owner_add, candidate_id, body.relation, writer=s.writer)


@router.post("/name-candidates/{candidate_id}/dismiss")
def owner_name_dismiss(candidate_id: str, body: DismissNameIn, request: Request) -> dict:
    """Not a person / Never ask: the name goes, its fingerprint stays."""
    from okuro.peer.name_candidates import owner_dismiss

    s = require_owner(request)
    return _ledger(owner_dismiss, candidate_id, body.reason, writer=s.writer)


@router.delete("/name-candidates")
def owner_name_forget_all() -> dict:
    from okuro.peer.name_candidates import owner_forget_all

    return owner_forget_all()


@router.get("/name-scan/projects")
def owner_name_projects() -> dict:
    from okuro.peer.name_candidates import owner_projects

    return owner_projects()


@router.put("/name-scan/projects")
def owner_name_projects_put(body: NameProjectsIn, request: Request) -> dict:
    """The owner's ticks: the ONLY projects okuro reads for names."""
    from okuro.peer.name_candidates import owner_projects_put

    s = require_owner(request)
    return _ledger(owner_projects_put, body.read, writer=s.writer)


# ── ROUTE_LEVELS ─────────────────────────────────────────────────────
# The declared level of every people-family route (frozen shapes v1 §5):
#   agent  the agent projection (peer.agent_view)
#   owner  owner level; 403 owner_session_required without a session
#   open   no person data, or firewall output only
#   write  a mutation of an owner record; needs the owner session (N3)
# tests/orchestrator/api/test_people_route_levels.py is generated from the app:
# an unlisted route fails it. Everything under OWNER_PREFIX is owner, except the
# three session routes; an unlisted route anywhere defaults to owner.

Level = Literal["agent", "owner", "open", "write"]
SWEPT_PREFIXES = ("/api/people", "/api/crm", "/api/target-groups")
OPEN_SESSION_ROUTES = frozenset({
    ("POST", OWNER_PREFIX + "unlock"), ("POST", OWNER_PREFIX + "lock"),
    ("GET", OWNER_PREFIX + "status"),
})

_P, _NG, _CRM = "/api/people", "/api/people-ng", "/api/crm"

ROUTE_LEVELS: Mapping[tuple[str, str], Level] = MappingProxyType({
    # ── people.py ──
    ("GET", _P): "agent",
    ("GET", f"{_P}/events"): "agent",                 # ids, kind, origin only
    ("GET", f"{_P}/layout"): "owner",
    ("PUT", f"{_P}/layout"): "write",
    ("GET", f"{_P}/role-defaults"): "open",
    ("GET", f"{_P}/slider-meta"): "open",
    ("PUT", f"{_P}/{{person_id}}/sliders"): "write",
    ("GET", f"{_P}/presets"): "open",
    ("GET", f"{_P}/presets/{{role_id}}"): "open",
    ("GET", f"{_P}/{{person_id}}"): "agent",
    ("POST", _P): "write",
    ("PUT", f"{_P}/{{person_id}}"): "write",
    ("DELETE", f"{_P}/{{person_id}}"): "write",
    ("POST", f"{_P}/match"): "agent",                 # a read over POST
    ("POST", f"{_P}/{{person_id}}/lens"): "open",     # firewall output
    ("POST", f"{_P}/{{person_id}}/translate"): "open",  # model call through the firewall
    ("GET", f"{_P}/{{person_id}}/sources"): "owner",
    ("GET", f"{_P}/{{person_id}}/source-groups"): "owner",
    ("DELETE", f"{_P}/{{person_id}}/sources"): "write",
    ("POST", f"{_P}/{{person_id}}/sources/{{source_id}}/apply"): "write",
    ("POST", f"{_P}/{{person_id}}/questionnaires"): "write",
    ("GET", f"{_P}/{{person_id}}/questionnaires"): "owner",
    ("GET", f"{_P}/{{person_id}}/survey.html"): "owner",
    ("POST", f"{_P}/{{person_id}}/survey-import"): "write",
    ("POST", f"{_P}/{{person_id}}/blind-check.html"): "write",
    ("POST", f"{_P}/blind-check/import"): "write",
    ("GET", f"{_P}/survey/languages"): "open",
    ("GET", f"{_P}/offline/blank.html"): "open",
    ("POST", f"{_P}/offline/import"): "write",
    # ── people_ng.py ──
    ("GET", f"{_NG}/owner-hats"): "agent",
    ("POST", f"{_NG}/owner-hats"): "write",
    ("PUT", f"{_NG}/owner-hats/{{hat_id}}"): "write",
    ("DELETE", f"{_NG}/owner-hats/{{hat_id}}"): "write",
    ("GET", f"{_NG}/relation-types"): "open",
    ("GET", f"{_NG}/role-requirements"): "open",
    ("GET", f"{_NG}/relations"): "agent",
    ("POST", f"{_NG}/relations"): "write",
    ("PUT", f"{_NG}/relations/{{relation_id}}"): "write",
    ("DELETE", f"{_NG}/relations/{{relation_id}}"): "write",
    ("GET", f"{_NG}/channels"): "agent",
    ("POST", f"{_NG}/channels"): "write",
    ("PUT", f"{_NG}/channels/{{channel_id}}"): "write",
    ("DELETE", f"{_NG}/channels/{{channel_id}}"): "write",
    ("GET", f"{_NG}/channels/{{channel_id}}/resolve"): "agent",
    ("POST", f"{_NG}/channels/{{channel_id}}/translate"): "open",
    ("GET", f"{_NG}/persons/{{person_id}}/comm-needs"): "owner",
    ("PUT", f"{_NG}/persons/{{person_id}}/comm-needs"): "write",
    ("PUT", f"{_NG}/persons/{{person_id}}/contact"): "write",
    ("GET", f"{_NG}/persons/{{person_id}}/360"): "agent",
    ("GET", f"{_NG}/persons/{{person_id}}/export"): "owner",
    ("GET", f"{_NG}/profile/meta"): "open",
    ("GET", f"{_NG}/profile/allowlist"): "open",
    ("GET", f"{_NG}/persons/{{person_id}}/profile"): "owner",
    ("PUT", f"{_NG}/persons/{{person_id}}/profile"): "write",
    ("GET", f"{_NG}/map"): "agent",
    # ── people_ng_compose.py (owner-supplied text; renders are firewall output) ──
    ("POST", f"{_NG}/compose/ledger"): "open",
    ("POST", f"{_NG}/compose"): "open",
    # ── people_ng_selfform.py (issue routes are paused by B2, D-B2-2) ──
    ("GET", f"{_NG}/selfform/languages"): "open",
    ("GET", f"{_NG}/notices"): "open",                # notice registry, no person data (B2 G3)
    ("GET", f"{_NG}/selfform/sender"): "owner",       # the owner's name, hat and email
    ("POST", f"{_NG}/persons/{{person_id}}/selfform.html"): "write",
    ("POST", f"{_NG}/selfform/blank.html"): "write",
    ("POST", f"{_NG}/selfform/import"): "write",
    # ── crm.py ──
    ("GET", f"{_CRM}/companies"): "agent",
    ("POST", f"{_CRM}/companies"): "write",
    ("GET", f"{_CRM}/companies/{{company_id}}"): "agent",
    ("PUT", f"{_CRM}/companies/{{company_id}}/brand"): "write",
    ("GET", f"{_CRM}/brands"): "open",
    ("GET", f"{_CRM}/projects"): "open",
    ("GET", f"{_CRM}/people/{{person_id}}/affiliations"): "agent",
    ("POST", f"{_CRM}/people/{{person_id}}/affiliations"): "write",
    ("PUT", f"{_CRM}/people/{{person_id}}/affiliations/{{affiliation_id}}/primary"): "write",
    # role class: the write and its ?dry_run=1 preview (owner-level effects)
    ("PUT", f"{_CRM}/people/{{person_id}}/affiliations/{{affiliation_id}}"): "write",
    ("GET", f"{_CRM}/role-classes"): "open",          # the catalog, no person data
    ("DELETE", f"{_CRM}/people/{{person_id}}/affiliations/{{affiliation_id}}"): "write",
    ("GET", f"{_CRM}/people/{{person_id}}/connections"): "agent",
    ("POST", f"{_CRM}/people/{{person_id}}/connections"): "write",
    ("DELETE", f"{_CRM}/people/{{person_id}}/connections/{{connection_id}}"): "write",
    ("GET", f"{_CRM}/people/{{person_id}}/engagements"): "agent",
    ("POST", f"{_CRM}/people/{{person_id}}/engagements"): "write",
    ("DELETE", f"{_CRM}/people/{{person_id}}/engagements/{{engagement_id}}"): "write",
    ("GET", f"{_CRM}/people/{{person_id}}/resolve"): "agent",
    # ── target_groups.py ──
    ("GET", "/api/target-groups"): "agent",
})


def level_of(method: str, path: str) -> Level:
    """The declared level of a route template; unlisted → owner."""
    key = (method.upper(), path)
    if key in OPEN_SESSION_ROUTES:
        return "open"
    if path.startswith(OWNER_PREFIX):
        return "owner"
    return ROUTE_LEVELS.get(key, "owner")


def level_gate(request: Request) -> None:
    """Router dependency of every people-family router: the declared level IS
    the enforcement. owner and write routes need the owner session (N3,
    B3-R-C3); agent and open routes pass. Reads the matched route's template,
    so the table and the behaviour cannot drift apart."""
    route = request.scope.get("route")
    path = getattr(route, "path", None) or request.url.path
    if level_of(request.method, path) in ("owner", "write"):
        require_owner(request)
