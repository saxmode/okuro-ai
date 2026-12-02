# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG channels — owner hat × person (× their hat) × purpose:
#   CRUD, the generic role-requirement vocabulary and channel_resolve.
# index:
#   constants | ROLE_REQUIREMENTS
#   def channel_dict | def channel_get | def channel_list
#   def channel_add | def channel_update | def channel_archive
#   def archive_channels_for_hat | def archive_channels_for_owner_hat
#   def channel_resolve (+ _brand, _register, _role_requirements,
#     peer.sender.sender_stance)
# AGENT_HEADER_END -->
"""Channels (plan v2 §1, §3): the unit translation is resolved against.

A channel is one of the owner's hats talking to one person — wearing one of
their hats, or in a private capacity — for a purpose. ``channel_resolve``
turns it into the JSON every consumer shares (the UI card, agents through
MCP, and ``person_translate(channel_id=)``):

    who speaks (owner hat) · who listens (person, hat) · whose brand ·
    which register · which language · which container · what the reader's
    ROLE needs · the SENDER's stance (peer.sender) · how well the PERSON is
    profiled · warnings · why

THE SPLIT (R3 §4): WHAT a reader needs comes from the hat (role
requirements), HOW to shape it from the person (the firewalled profile),
WHETHER and in which brand/register from the channel. Never mixed.

NOTHING HERE IS LLM-BOUND. The resolution names people and companies; the
only path from a channel to a prompt is
``cognitive_profile.channel_ops_for_llm``, which keeps enumerated values
and vocabulary strings and drops everything else.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

CAPACITIES = ("hat", "private")
CHANNEL_STATUSES = ("active", "archived")
REGISTERS = ("formal", "neutral", "informal")
PURPOSE_KINDS = ("general", "project", "deal", "governance", "advice", "support", "private")

# Language tag: a 2–3 letter language plus at most one region/script subtag
# ("de", "de-CH", "zh-Hant"). A key, never a label — it reaches a prompt.
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")

# ── role requirements — WHAT a role needs (R3 §10, OR 715a / 697) ───────────
#
# Generic by construction: role classes, never persons or companies. Every
# string here may reach a prompt through channel_ops_for_llm, so nothing
# identifying can be added without failing tests/peer/test_pii_firewall.py.
# Keys are ROLE_DEFAULT_SLIDERS role classes where one fits (ceo, board,
# top_management, client) plus the governance and project roles R3 names.
_EXECUTIVE = {
    "decides": "resources and direction",
    "information_need": "options with a recommendation, status, risks",
    "cadence": "weekly or ad hoc",
    "format": "executive brief, answer first",
    "rights_note": "no statutory information right; employment or contract terms apply",
}
ROLE_REQUIREMENTS: dict[str, dict[str, str]] = {
    "board_president": {
        "decides": "the board agenda, the information gate, board leadership",
        "information_need": "decisions needed, risks, conflicts of interest, management performance",
        "cadence": "per board meeting, plus ad hoc",
        "format": "short decision papers",
        "rights_note": "Swiss CO art. 715a: authorises out-of-meeting information on individual "
                       "deals and receives requests for books and files",
    },
    "board": {
        "decides": "strategy and oversight",
        "information_need": "decisions needed, risks, conflicts of interest",
        "cadence": "per board meeting",
        "format": "board pack: decisions, risks, asks; depth on request",
        "rights_note": "Swiss CO art. 715a: information on all company affairs; outside meetings, "
                       "individual-deal detail only with the president's authorisation",
    },
    "investor": {
        "decides": "invest or divest; votes at the general meeting",
        "information_need": "KPIs, runway, highlights and lowlights, asks",
        "cadence": "monthly or quarterly",
        "format": "investor update: metrics first, asks placed high, short",
        "rights_note": "Swiss CO art. 697: shareholder information rights plus any contract; "
                       "a friendly relationship does not widen them",
    },
    "ceo": dict(_EXECUTIVE),
    "top_management": dict(_EXECUTIVE),
    "client": {
        "decides": "buy or not",
        "information_need": "outcome, cost, risk, proof",
        "cadence": "per deal stage",
        "format": "proposal or deck",
        "rights_note": "no statutory information right; contract terms apply",
    },
    "evaluator": {
        "decides": "recommends; does not decide",
        "information_need": "specifications, integration, risks",
        "cadence": "per evaluation",
        "format": "technical document",
        "rights_note": "no statutory information right; contract terms apply",
    },
    "co_lead": {
        "decides": "co-decides",
        "information_need": "progress, open decisions, division of work",
        "cadence": "per milestone",
        "format": "working notes",
        "rights_note": "the project agreement",
    },
}
GOVERNANCE_ROLES = frozenset({"board_president", "board", "investor"})

# An archived channel is history: nothing new flows through it (R3 R12).
ARCHIVED_REFUSAL = "channel archived — reactivate it first"
# A retired owner hat speaks for nobody: its channels neither reactivate nor
# translate (V1 M3).
RETIRED_HAT_REFUSAL = "owner hat retired — reactivate the hat first"

# A relation's recipient-side label that names a role requirement. The
# relation is the channel's explicit context, so it outranks the hat's
# role_class (a customer's CEO reads as a buyer, not as the owner's CEO).
_REQUIREMENT_BY_LABEL = {
    "investor": "investor",
    "board": "board",
    "board member": "board",
    "board chair": "board_president",
    "customer": "client",
    "co-lead": "co_lead",
}

_UPDATABLE = ("hat_id", "capacity", "relation_type", "purpose_kind", "purpose",
              "project_slug", "brand_company_id", "language", "register", "status")


# ── shape ───────────────────────────────────────────────────────────────────


def _effective_hat(db, row: dict) -> tuple[dict | None, str]:
    """(HatRef, how it was chosen) for a channel row.

    No fallback to the primary hat (plan v2.1): a capacity='hat' channel is
    written with its hat, so a NULL hat means the hat was removed later
    (ON DELETE SET NULL). That is reported as missing, never guessed.
    """
    from okuro.peer.relations import hat_ref

    if row["capacity"] == "private":
        return None, "private capacity: no hat"
    if row.get("hat_id"):
        return hat_ref(db, row["hat_id"]), "set on the channel"
    return None, "MISSING — the channel's hat was removed"


def _label(owner_hat: dict, hat: dict | None, capacity: str) -> str:
    left = owner_hat.get("role") or owner_hat["label"]
    if capacity == "private":
        right = "private"
    elif hat:
        right = hat.get("role") or hat.get("role_class") or "hat"
    else:
        right = "hat missing"
    return f"{left} ↔ {right}"


def channel_dict(db, row: dict | None) -> dict[str, Any] | None:
    """The API's Channel shape for one person_channels row."""
    if not row:
        return None
    from okuro.peer.owner_hats import owner_hat_dict
    from okuro.peer.relations import hat_ref, person_ref

    owner_hat = owner_hat_dict(db, db.fetchone(
        "SELECT * FROM owner_hats WHERE id = ?", (row["owner_hat_id"],)))
    effective, _ = _effective_hat(db, row)
    return {
        "id": row["id"],
        "owner_hat": owner_hat,
        "person": person_ref(db, row["person_id"]),
        "hat": hat_ref(db, row.get("hat_id")),
        "capacity": row["capacity"],
        "relation_type": row.get("relation_type"),
        "label": _label(owner_hat, effective, row["capacity"]),
        "purpose_kind": row["purpose_kind"],
        "purpose": row.get("purpose"),
        "project_slug": row.get("project_slug"),
        "brand_company_id": row.get("brand_company_id"),
        "language": row.get("language"),
        "register": row.get("register"),
        "status": row["status"],
    }


def channel_get(channel_id: str) -> dict[str, Any] | None:
    from okuro.db import get_db

    db = get_db()
    return channel_dict(db, db.fetchone("SELECT * FROM person_channels WHERE id = ?", (channel_id,)))


def channel_list(person_id: str | None = None, owner_hat_id: str | None = None,
                 status: str | None = None) -> list[dict[str, Any]]:
    from okuro.db import get_db

    db = get_db()
    q, params = "SELECT * FROM person_channels WHERE 1=1", []
    for col, val in (("person_id", person_id), ("owner_hat_id", owner_hat_id), ("status", status)):
        if val:
            q += f" AND {col} = ?"
            params.append(val)
    q += " ORDER BY owner_hat_id, status, created_at"
    return [channel_dict(db, r) for r in db.fetchall(q, tuple(params))]


# ── writes ──────────────────────────────────────────────────────────────────


def _validate(db, f: dict[str, Any], person_id: str) -> None:
    from okuro.peer.relations import require_relation_type

    if f.get("capacity") is not None and f["capacity"] not in CAPACITIES:
        raise ValueError(f"capacity must be one of {', '.join(CAPACITIES)}.")
    if f.get("status") is not None and f["status"] not in CHANNEL_STATUSES:
        raise ValueError(f"status must be one of {', '.join(CHANNEL_STATUSES)}.")
    if f.get("register") is not None and f["register"] not in REGISTERS:
        raise ValueError(f"register must be one of {', '.join(REGISTERS)} or null.")
    if f.get("purpose_kind") is not None and f["purpose_kind"] not in PURPOSE_KINDS:
        raise ValueError(f"purpose_kind must be one of {', '.join(PURPOSE_KINDS)}.")
    if f.get("language") is not None and not LANGUAGE_RE.fullmatch(f["language"]):
        raise ValueError("language must be a language tag such as `de`, `de-CH` or `en`.")
    if f.get("relation_type"):
        require_relation_type(f["relation_type"])
    if f.get("hat_id"):
        r = db.fetchone("SELECT person_id FROM affiliations WHERE id = ?", (f["hat_id"],))
        if not r:
            raise ValueError(f"Hat not found: {f['hat_id']}")
        if r["person_id"] != person_id:
            raise ValueError(f"Hat `{f['hat_id']}` is not a hat of {person_id}.")
    if f.get("project_slug") and not db.fetchone(
            "SELECT id FROM projects WHERE id = ?", (f["project_slug"],)):
        raise ValueError(f"Project not found: {f['project_slug']}")
    if f.get("brand_company_id") and not db.fetchone(
            "SELECT id FROM companies WHERE id = ?", (f["brand_company_id"],)):
        raise ValueError(f"Company not found: {f['brand_company_id']}")


def _check_capacity(capacity: str, hat_id: str | None) -> None:
    """capacity='private' ⇔ no hat; capacity='hat' ⇒ a hat (plan v2.1)."""
    if capacity == "private" and hat_id:
        raise ValueError("A private channel names no hat (capacity=private, hat_id set).")
    if capacity == "hat" and not hat_id:
        raise ValueError("capacity=hat needs hat_id (one of the person's hats); "
                         "use capacity=private for a channel without a hat.")


def _duplicate(db, f: dict[str, Any], exclude: str | None = None) -> str | None:
    """The id of an ACTIVE channel with the same owner hat, person, hat,
    project and purpose kind — enforced here, not by a unique index, so a
    hat's ON DELETE SET NULL can never collide (plan v2.1)."""
    row = db.fetchone(
        "SELECT id FROM person_channels WHERE owner_hat_id = ? AND person_id = ? "
        "AND hat_id IS ? AND project_slug IS ? AND purpose_kind = ? AND status = 'active' "
        "AND id IS NOT ?",
        (f["owner_hat_id"], f["person_id"], f["hat_id"], f["project_slug"],
         f["purpose_kind"], exclude))
    return row["id"] if row else None


def channel_add(owner_hat_id: str, person_id: str, hat_id: str | None = None,
                capacity: str | None = None, relation_type: str | None = None,
                purpose_kind: str | None = None, purpose: str | None = None,
                project_slug: str | None = None, brand_company_id: str | None = None,
                language: str | None = None, register: str | None = None) -> dict[str, Any]:
    """Open a channel. ``capacity`` defaults to ``private`` for an owner hat
    in a private context, else ``hat``; a ``hat`` channel needs ``hat_id``,
    a private one has none. The owner is side A of ``relation_type``."""
    from okuro.db import get_db

    from okuro.peer.relations import require_active_person

    db = get_db()
    oh = db.fetchone("SELECT id, context, status FROM owner_hats WHERE id = ?", (owner_hat_id,))
    if not oh:
        raise ValueError(f"Owner hat not found: {owner_hat_id}")
    if oh["status"] != "active":
        raise ValueError(f"Owner hat `{owner_hat_id}` is retired; channels open from active hats.")
    require_active_person(db, person_id)
    f = {"hat_id": hat_id or None, "capacity": capacity or ("private" if oh["context"] == "private" else "hat"),
         "relation_type": relation_type or None, "purpose_kind": purpose_kind or "general",
         "purpose": purpose, "project_slug": project_slug or None,
         "brand_company_id": brand_company_id or None, "language": language or None,
         "register": register or None}
    _validate(db, f, person_id)
    _check_capacity(f["capacity"], f["hat_id"])
    cid = f"ch_{uuid.uuid4().hex[:12]}"
    # Check and write in ONE transaction: two concurrent submits cannot both
    # pass the duplicate check (V1 m3).
    with db.write():
        existing = _duplicate(db, {**f, "owner_hat_id": owner_hat_id, "person_id": person_id})
        if existing:
            raise ValueError("An active channel for this owner hat, person, hat, project and "
                             f"purpose kind already exists: {existing}")
        db.conn.execute(
            """INSERT INTO person_channels (id, owner_hat_id, person_id, hat_id, capacity,
                   relation_type, purpose_kind, purpose, project_slug, brand_company_id,
                   language, register)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cid, owner_hat_id, person_id, f["hat_id"], f["capacity"], f["relation_type"],
             f["purpose_kind"], purpose, f["project_slug"], f["brand_company_id"],
             f["language"], f["register"]),
        )
    return channel_get(cid)


def channel_update(channel_id: str, **changes: Any) -> dict[str, Any]:
    """Partial update. The owner hat and the person are the channel's identity:
    a change to either is refused (open a new channel instead). A channel of
    an inactive person takes no write; one on a retired owner hat cannot be
    (re)activated."""
    from okuro.db import get_db

    from okuro.peer.relations import require_active_person

    db = get_db()
    row = db.fetchone("SELECT * FROM person_channels WHERE id = ?", (channel_id,))
    if not row:
        raise LookupError(f"Channel not found: {channel_id}")
    for ident in ("owner_hat_id", "person_id"):
        if ident in changes:
            if changes.pop(ident) != row[ident]:
                raise ValueError(f"{ident} identifies the channel and cannot change; "
                                 "open a new channel.")
    unknown = set(changes) - set(_UPDATABLE)
    if unknown:
        raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
    if not changes:
        return channel_dict(db, row)
    require_active_person(db, row["person_id"])
    for required in ("capacity", "purpose_kind", "status"):
        if required in changes and changes[required] is None:
            raise ValueError(f"{required} cannot be null.")
    for nullable in ("hat_id", "relation_type", "project_slug", "brand_company_id",
                     "language", "register"):
        if nullable in changes:
            changes[nullable] = changes[nullable] or None
    _validate(db, changes, row["person_id"])
    new = {**row, **changes}
    # An archived row keeps whatever hat it had (a removed hat leaves NULL);
    # the rule binds every row that is, or becomes, active.
    if new["status"] == "active":
        _check_capacity(new["capacity"], new["hat_id"])
        oh = db.fetchone("SELECT status FROM owner_hats WHERE id = ?", (row["owner_hat_id"],))
        if not oh or oh["status"] != "active":
            raise ValueError(RETIRED_HAT_REFUSAL)
    sets = ", ".join(f"{k} = ?" for k in changes)
    with db.write():
        if new["status"] == "active":
            existing = _duplicate(db, new, exclude=channel_id)
            if existing:
                raise ValueError(f"That would duplicate an active channel: {existing}")
        db.conn.execute(
            f"UPDATE person_channels SET {sets}, updated_at = datetime('now') WHERE id = ?",
            (*changes.values(), channel_id))
    return channel_get(channel_id)


def channel_archive(channel_id: str) -> bool:
    """DELETE in the API archives: history stays, nothing new flows (R3 R12)."""
    from okuro.db import get_db

    db = get_db()
    return db.execute(
        "UPDATE person_channels SET status = 'archived', updated_at = datetime('now') "
        "WHERE id = ?", (channel_id,)).rowcount > 0


def archive_channels_for_hat(db, affiliation_id: str) -> int:
    """Archive every active channel through this hat. Called before the hat
    is deleted, so the channel's history stays and nothing new flows through
    a hat that no longer exists. Runs on the caller's connection."""
    return db.execute(
        "UPDATE person_channels SET status = 'archived', updated_at = datetime('now') "
        "WHERE hat_id = ? AND status = 'active'", (affiliation_id,)).rowcount


def archive_channels_for_owner_hat(db, owner_hat_id: str) -> int:
    """Archive every active channel of a retired owner hat."""
    return db.execute(
        "UPDATE person_channels SET status = 'archived', updated_at = datetime('now') "
        "WHERE owner_hat_id = ? AND status = 'active'", (owner_hat_id,)).rowcount


# ── resolve ─────────────────────────────────────────────────────────────────


def _company(db, company_id: str | None) -> dict | None:
    if not company_id:
        return None
    return db.fetchone("SELECT id, name, brand_id FROM companies WHERE id = ?", (company_id,))


def _brand(db, row: dict, owner_hat: dict, hat: dict | None,
           rel: dict | None) -> tuple[dict[str, Any], str]:
    """Brand rule, first match wins: override → customer side → internal →
    own offer → none. The brand is companies.brand_id, nothing else."""
    def out(company_id: str | None, rule: str, why: str) -> tuple[dict[str, Any], str]:
        c = _company(db, company_id)
        brand_id = c["brand_id"] if c else None
        note = "" if not c or brand_id else " (company has no brand bound)"
        return ({"brand_id": brand_id, "company_id": c["id"] if c else None,
                 "company_name": c["name"] if c else None, "rule": rule}, why + note)

    if row.get("brand_company_id"):
        return out(row["brand_company_id"], "override", "brand: override set on the channel")
    if row["capacity"] == "hat" and not hat:
        return ({"brand_id": None, "company_id": None, "company_name": None, "rule": "none"},
                "brand: none — the channel's hat is missing, so no customer, internal or "
                "own-offer rule can be applied")
    private = row["capacity"] == "private" or owner_hat["context"] == "private"
    if not private and rel and rel["label_b"] == "customer":
        if hat:
            return out(hat["company_id"], "customer_side",
                       "brand: the recipient is the customer, their hat's company")
    if not private and hat and owner_hat.get("company_id") \
            and hat["company_id"] == owner_hat["company_id"]:
        return out(hat["company_id"], "internal", "brand: internal, same company on both hats")
    if not private and owner_hat.get("company_id"):
        return out(owner_hat["company_id"], "own_offer", "brand: own offer, the owner hat's company")
    return ({"brand_id": None, "company_id": None, "company_name": None, "rule": "none"},
            "brand: none (private, or the owner hat has no company)")


def _register(row: dict, owner_hat: dict, rel: dict | None,
              stance: dict | None = None) -> tuple[str, str]:
    """Explicit → derived from the relation pair → the sender stance's
    default (only without a relation: W3b Q3 B) → neutral."""
    if row.get("register"):
        return row["register"], "register: set on the channel"
    if row["capacity"] == "private" or owner_hat["context"] == "private":
        return "informal", "register: informal, private capacity"
    if rel:
        if rel["category"] in ("family", "personal"):
            return "informal", f"register: informal, {rel['category']} relation"
        if rel["power_a"] == "down":
            return "formal", f"register: formal, the recipient ({rel['label_b']}) stands above"
        return "neutral", f"register: neutral, {rel['label_a']} ↔ {rel['label_b']}"
    if stance and stance.get("register") in REGISTERS:
        return stance["register"], (f"register: {stance['register']}, the sender stance's default "
                                    f"({stance['role_class']}), no relation type on the channel")
    return "neutral", "register: neutral (no relation type on the channel)"


def _role_requirements(row: dict, owner_hat: dict, hat: dict | None,
                       rel: dict | None) -> tuple[dict[str, str] | None, str]:
    # R3 R11: a private channel is never role-profiled — by the recipient's
    # capacity OR by the owner hat's private context, whatever hat the
    # recipient wears in it (live: a private hat to a "Stakeholder" hat
    # resolved client requirements).
    if row["capacity"] == "private":
        return None, "role requirements: none, private capacity is never role-profiled"
    if owner_hat.get("context") == "private":
        return None, ("role requirements: none, the owner hat is private and a private "
                      "channel is never role-profiled")
    key, via = None, None
    if rel and rel["label_b"] in _REQUIREMENT_BY_LABEL:
        key, via = _REQUIREMENT_BY_LABEL[rel["label_b"]], f"relation {rel['key']}"
    elif hat and hat.get("role_class") in ROLE_REQUIREMENTS:
        key, via = hat["role_class"], "the recipient hat's role class"
    if not key:
        cls = hat.get("role_class") if hat else None
        return None, ("role requirements: none known for role class " + cls) if cls \
            else "role requirements: none (no role class, no governing relation)"
    return {"role_class": key, **ROLE_REQUIREMENTS[key]}, f"role requirements: {key}, from {via}"


def _dual_hat(db, person_id: str, company_id: str | None) -> list[dict] | None:
    """The recipient's active hats when they span ≥2 companies, one of them ``company_id``."""
    if not company_id:
        return None
    hats = db.fetchall(
        "SELECT a.id, a.company_id, c.name FROM affiliations a "
        "LEFT JOIN companies c ON c.id = a.company_id "
        "WHERE a.person_id = ? AND a.status = 'active'", (person_id,))
    companies = {h["company_id"] for h in hats}
    if len(companies) >= 2 and company_id in companies:
        return hats
    return None


def _legacy_conflict(db, row: dict, brand: dict[str, Any]) -> str | None:
    """The legacy engagement for (person, project) when it resolves another
    company or brand than this channel. The legacy side is computed by
    crm.engagement_target — the code engagement_resolve itself runs — so the
    warning cannot drift from it (V1 M2). engagement_resolve is not changed."""
    if not row.get("project_slug"):
        return None
    from okuro.peer.crm import engagement_target

    target = engagement_target(db, row["project_slug"], row["person_id"])
    if not target["engagement"]:
        return None
    company = _company(db, target["company_id"])
    eng_company = company["id"] if company else None
    eng_brand = company["brand_id"] if company else None
    if (eng_company, eng_brand) == (brand["company_id"], brand["brand_id"]):
        return None
    return (f"The legacy engagement on {row['project_slug']} resolves company "
            f"{eng_company or 'none'} (brand {eng_brand or 'none'}) via {target['source']}; "
            f"this channel resolves {brand['company_id'] or 'none'} "
            f"(brand {brand['brand_id'] or 'none'}). engagement_resolve and channel_resolve "
            "disagree for this project.")


def channel_resolve(channel_id: str) -> dict[str, Any]:
    """The API's Resolution for one channel. LookupError when it does not exist."""
    from okuro.db import get_db
    from okuro.peer.comm_needs import modality_resolve
    from okuro.peer.person360 import profile_counts
    from okuro.peer.relations import person_ref, relation_type
    from okuro.peer.sender import sender_stance

    db = get_db()
    row = db.fetchone("SELECT * FROM person_channels WHERE id = ?", (channel_id,))
    if not row:
        raise LookupError(f"Channel not found: {channel_id}")
    channel = channel_dict(db, row)
    owner_hat = channel["owner_hat"]
    why: list[str] = []

    hat, how = _effective_hat(db, row)
    why.append(f"recipient hat: {how}")
    rel = relation_type(row.get("relation_type"))
    relation_label = f"{rel['label_a']} ↔ {rel['label_b']}" if rel else None

    lens_key = hat["company_id"] if hat else None
    why.append(f"lens: the recipient hat's company ({lens_key})" if lens_key
               else "lens: none, base profile")

    brand, brand_why = _brand(db, row, owner_hat, hat, rel)
    why.append(brand_why)
    # The SENDER side (W3b): the owner hat's role class, or the relation that
    # outranks it. Resolved before the register, whose no-relation gap its
    # default fills; its why line follows the recipient's role requirements.
    stance, stance_why = sender_stance(owner_hat, rel, row["capacity"])
    register, register_why = _register(row, owner_hat, rel, stance)
    why.append(register_why)
    language = row.get("language")
    why.append(f"language: {language}, set on the channel" if language
               else "language: not set, the source language is kept")
    # Profile v2 is the one home of formats / access needs / length, per hat.
    modality = modality_resolve(row["person_id"], (hat or {}).get("id") or "all")
    why.append(f"container: {modality['container'] or 'none'} — {modality['reasons'][-1]}")
    requirements, req_why = _role_requirements(row, owner_hat, hat, rel)
    why.append(req_why)
    why.append(stance_why)
    profile = profile_counts(row["person_id"], db=db)

    warnings: list[dict[str, str]] = []
    if row["status"] == "archived":
        warnings.append({"kind": "archived",
                         "message": "This channel is archived: history only, nothing new should flow."})
    if row["capacity"] == "hat" and not hat:
        warnings.append({"kind": "hat_missing", "message":
                         "The recipient hat this channel was opened for no longer exists. "
                         "No lens and no hat-based brand apply; pick a current hat or archive "
                         "the channel."})
    legacy = _legacy_conflict(db, row, brand)
    if legacy:
        warnings.append({"kind": "legacy_conflict", "message": legacy})
    dual = _dual_hat(db, row["person_id"], owner_hat.get("company_id"))
    if dual:
        names = sorted({h["name"] or h["company_id"] for h in dual})
        warnings.append({"kind": "dual_hat", "message":
                         f"The recipient holds active hats at {len(names)} companies "
                         f"({', '.join(names)}), including this owner hat's company. A matter "
                         "touching more than one may raise their conflict-of-interest duty "
                         "(Swiss CO art. 717a); the duty is theirs, okuro only flags it."})
    if requirements and requirements["role_class"] in GOVERNANCE_ROLES:
        warnings.append({"kind": "governance", "message": requirements["rights_note"]})
    if modality["container"] is None:
        warnings.append({"kind": "no_allowed_container", "message":
                         "Every container is prohibited or filtered out for this person: no "
                         "form is chosen. Review their communication needs."})
    if profile["sliders_set"] == 0 and profile["practical_set"] == 0:
        warnings.append({"kind": "no_profile", "message":
                         "No profile values for this person yet: the translation shapes "
                         "for a role default, not for them."})

    return {
        "channel": channel,
        "sender": {"owner_hat_id": owner_hat["id"], "label": owner_hat["label"],
                   "company_name": owner_hat["company_name"], "role": owner_hat["role"]},
        "recipient": {"person": person_ref(db, row["person_id"]), "hat": hat,
                      "capacity": row["capacity"]},
        "relation_label": relation_label,
        "lens_key": lens_key,
        "brand": brand,
        "role_requirements": requirements,
        # {role_class, line, register, via} or None (peer.sender.sender_stance).
        # Owner-facing; only the line reaches a prompt, via channel_ops_for_llm.
        "sender_stance": stance,
        "register": register,
        "language": language,
        "modality": modality,
        # B2's ProfileCounts (frozen §5.3), never the v1 observed-axes count
        # (r1 §9). Owner level: the agent resolve drops it (agent_view).
        "profile": profile,
        "warnings": warnings,
        "why": why,
    }
