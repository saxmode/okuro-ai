# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG relations — typed, paired-label edges between two
#   third-party persons (optionally hat to hat) + the relation vocabulary.
# index:
#   RELATION_TYPES | def relation_type | def relation_types
#   def person_ref | def hat_ref | HAT_ORDER | def hat_refs | def current_hat
#   def relation_dict | def relation_get | def relation_list
#   def require_active_person | def orient | def blocks_duplicate
#   def relation_add | def relation_update | def relation_delete
# AGENT_HEADER_END -->
"""Relations between third parties (plan v2 §1, §3).

A relation is a typed edge person_a ↔ person_b. Each side may name the hat
it wears in it (``hat_a``/``hat_b`` → affiliations), or none: a hat
correction must not break the edge (C0 finding 5), so the persons are the
NOT NULL ends and the hats are optional.

THE VOCABULARY IS CODE, NOT A TABLE. ``RELATION_TYPES`` maps a key to its
paired labels — label_a for person_a's end, label_b for person_b's — and a
category. Stored values are keys; labels are rendered (translate the label,
never the datum). An unknown type is refused with suggestions.

DIRECTION. An asymmetric pair (manager/report) also exists under its inverse
key (report_manager), so a caller can always put its own side first — a
channel's owner is side A. A RELATION is stored under the canonical key only:
an inverse key swaps the two ends on write, so "A report_manager B" and
"B manager_report A" cannot both be stored as different rows. A SYMMETRIC
type has no direction, so its ends are stored ordered (person_a < person_b):
"A friend B" and "B friend A" are the same row.

NO DUPLICATE ACTIVE ROW — enforced HERE, not by a unique index (plan v2.1):
an index over the hat columns would collide when ``ON DELETE SET NULL``
clears a hat, and abort the affiliation delete or the erasure that did it.

``power_a`` says where side A stands relative to side B (up/peer/down);
channel_resolve derives a register from it.
"""

from __future__ import annotations

import difflib
import uuid
from typing import Any

# key: (inverse_key | None, label_a, label_b, category, power_a)
# Symmetric pairs have no inverse. Generic only — no names, no companies.
_BASE_TYPES: dict[str, tuple[str | None, str, str, str, str]] = {
    "manager_report":     ("report_manager", "manager", "report", "work", "up"),
    "colleague":          (None, "colleague", "colleague", "work", "peer"),
    "co_lead":            (None, "co-lead", "co-lead", "work", "peer"),
    "advisor_advisee":    ("advisee_advisor", "advisor", "advisee", "work", "peer"),
    "mentor_mentee":      ("mentee_mentor", "mentor", "mentee", "work", "up"),
    "board_chair_member": ("board_member_chair", "board chair", "board member", "governance", "up"),
    "board_peer":         (None, "board member", "board member", "governance", "peer"),
    "ceo_board":          ("board_ceo", "CEO", "board", "governance", "down"),
    "company_investor":   ("investor_company", "company", "investor", "governance", "down"),
    "co_shareholder":     (None, "co-shareholder", "co-shareholder", "governance", "peer"),
    "supplier_customer":  ("customer_supplier", "supplier", "customer", "business", "down"),
    "partner":            (None, "partner", "partner", "business", "peer"),
    "co_founder":         (None, "co-founder", "co-founder", "business", "peer"),
    "parent_child":       ("child_parent", "parent", "child", "family", "peer"),
    "sibling":            (None, "sibling", "sibling", "family", "peer"),
    "spouse":             (None, "spouse", "spouse", "family", "peer"),
    "life_partner":       (None, "life partner", "life partner", "family", "peer"),
    "relative":           (None, "relative", "relative", "family", "peer"),
    "friend":             (None, "friend", "friend", "personal", "peer"),
    "acquaintance":       (None, "acquaintance", "acquaintance", "personal", "peer"),
}

_FLIP = {"up": "down", "down": "up", "peer": "peer"}


def _build() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key, (inverse, la, lb, cat, power) in _BASE_TYPES.items():
        out[key] = {"key": key, "label_a": la, "label_b": lb, "category": cat,
                    "symmetric": inverse is None, "power_a": power,
                    "canonical": key, "inverse": inverse}
        if inverse:
            out[inverse] = {"key": inverse, "label_a": lb, "label_b": la, "category": cat,
                            "symmetric": False, "power_a": _FLIP[power],
                            "canonical": key, "inverse": key}
    return out


# Every directed key (canonical + inverses). The public table.
RELATION_TYPES: dict[str, dict[str, Any]] = _build()

RELATION_STATUSES = ("active", "past")
_FIELDS = ("hat_a", "hat_b", "type", "status", "valid_from", "valid_to", "notes")


def relation_type(key: str | None) -> dict[str, Any] | None:
    """The vocabulary entry for ``key``, or None."""
    return RELATION_TYPES.get(key) if key else None


def relation_types() -> list[dict[str, Any]]:
    """The API's RelationType list: {key, label_a, label_b, category,
    symmetric, inverse} — ``inverse`` is the key with the sides swapped
    (null for a symmetric type), so a caller on side B can pick it."""
    return [{k: t[k] for k in ("key", "label_a", "label_b", "category", "symmetric", "inverse")}
            for t in RELATION_TYPES.values()]


def require_relation_type(key: str) -> dict[str, Any]:
    """The entry for ``key``; ValueError with close matches when unknown."""
    t = relation_type(key)
    if t:
        return t
    near = difflib.get_close_matches(str(key or ""), list(RELATION_TYPES), n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(near)}?" if near else ""
    raise ValueError(f"Unknown relation type `{key}`.{hint} "
                     f"Known: {', '.join(sorted(RELATION_TYPES))}.")


# ── refs shared by relations, channels and the 360 view ────────────────────


def person_ref(db, person_id: str) -> dict[str, Any]:
    row = db.fetchone("SELECT id, display_name FROM persons WHERE id = ?", (person_id,))
    return {"id": person_id, "display_name": row["display_name"] if row else None}


def _hat_dict(r: dict) -> dict[str, Any]:
    return {"id": r["id"], "company_id": r["company_id"], "company_name": r["company_name"],
            "role": r["role"], "role_class": r["role_class"], "status": r["status"],
            "is_primary": bool(r["is_primary"])}


_HAT_SELECT = ("SELECT a.id, a.company_id, c.name AS company_name, a.role, a.role_class, "
               "a.status, a.is_primary FROM affiliations a "
               "LEFT JOIN companies c ON c.id = a.company_id")


def hat_ref(db, affiliation_id: str | None) -> dict[str, Any] | None:
    """The API's HatRef for one affiliation, or None."""
    if not affiliation_id:
        return None
    r = db.fetchone(f"{_HAT_SELECT} WHERE a.id = ?", (affiliation_id,))
    return _hat_dict(r) if r else None


# THE order of a person's hats (review m-3: "current hat" had five
# definitions): active before past, the primary first, then the newest by
# start date (else when it was recorded). The CURRENT hat is the first active
# one — primary active, else the newest active.
HAT_ORDER = ("a.status = 'past', a.is_primary DESC, "
             "COALESCE(a.started_at, a.created_at) DESC, a.created_at DESC, a.id")


def hat_refs(db, person_id: str) -> list[dict[str, Any]]:
    """Every hat a person holds, in HAT_ORDER."""
    rows = db.fetchall(f"{_HAT_SELECT} WHERE a.person_id = ? ORDER BY {HAT_ORDER}",
                       (person_id,))
    return [_hat_dict(r) for r in rows]


def current_hat(db, person_id: str) -> dict[str, Any] | None:
    """THE current hat (HatRef): the primary active hat, else the newest
    active one; None without an active hat. Every surface that names one hat
    — the agent level, Owner360, the deck reader, PersonExists, the prism
    recipient — reads it here."""
    r = db.fetchone(f"{_HAT_SELECT} WHERE a.person_id = ? AND a.status = 'active' "
                    f"ORDER BY {HAT_ORDER} LIMIT 1", (person_id,))
    return _hat_dict(r) if r else None


# ── relations ───────────────────────────────────────────────────────────────


def relation_dict(db, row: dict | None) -> dict[str, Any] | None:
    """The API's Relation shape for one person_relations row."""
    if not row:
        return None
    t = relation_type(row["type"]) or {}
    return {
        "id": row["id"],
        "person_a": person_ref(db, row["person_a"]),
        "hat_a": hat_ref(db, row.get("hat_a")),
        "person_b": person_ref(db, row["person_b"]),
        "hat_b": hat_ref(db, row.get("hat_b")),
        "type": row["type"],
        "label_a": t.get("label_a", row["type"]),
        "label_b": t.get("label_b", row["type"]),
        "status": row["status"],
        "valid_from": row.get("valid_from"),
        "valid_to": row.get("valid_to"),
        "notes": row.get("notes"),
        "source": row["source"],
    }


def relation_get(relation_id: str) -> dict[str, Any] | None:
    from okuro.db import get_db

    db = get_db()
    return relation_dict(db, db.fetchone(
        "SELECT * FROM person_relations WHERE id = ?", (relation_id,)))


def relation_list(person_id: str | None = None) -> list[dict[str, Any]]:
    """Relations, optionally those naming ``person_id`` on either end."""
    from okuro.db import get_db

    db = get_db()
    if person_id:
        rows = db.fetchall(
            "SELECT * FROM person_relations WHERE person_a = ? OR person_b = ? "
            "ORDER BY status, created_at", (person_id, person_id))
    else:
        rows = db.fetchall("SELECT * FROM person_relations ORDER BY status, created_at")
    return [relation_dict(db, r) for r in rows]


def _check_hat(db, hat_id: str | None, person_id: str, side: str) -> None:
    if not hat_id:
        return
    row = db.fetchone("SELECT person_id FROM affiliations WHERE id = ?", (hat_id,))
    if not row:
        raise ValueError(f"Hat not found: {hat_id}")
    if row["person_id"] != person_id:
        raise ValueError(f"hat_{side} `{hat_id}` is not a hat of person_{side}.")


def require_active_person(db, person_id: str | None, what: str = "person") -> None:
    """ValueError unless ``person_id`` names an ACTIVE person.

    Every PEOPLE-NG writer calls this: a deactivated person (a merged
    duplicate, a soft delete) takes no new relations, channels or needs.
    """
    row = db.fetchone("SELECT active FROM persons WHERE id = ?", (person_id,)) if person_id else None
    if not row:
        raise ValueError(f"{what} not found: {person_id}")
    if not row["active"]:
        raise ValueError(f"{what} `{person_id}` is inactive (merged or deleted); "
                         "write to the active record instead.")


def _check_person(db, person_id: str, side: str) -> None:
    require_active_person(db, person_id, f"person_{side}")


def orient(type_key: str, a: str, b: str, ha: str | None,
           hb: str | None) -> tuple[str, str, str, str | None, str | None]:
    """(canonical type, a, b, hat_a, hat_b) as the relation is STORED: the
    canonical key, and person_a < person_b for a symmetric type. The writer
    and person_merge both use this, so both agree on what a row is."""
    t = RELATION_TYPES[type_key]
    if t["key"] != t["canonical"] or (t["symmetric"] and a > b):
        a, b, ha, hb = b, a, hb, ha
    return t["canonical"], a, b, ha or None, hb or None


def blocks_duplicate(status: str) -> bool:
    """THE duplicate rule, shared by the writer and person_merge: only two
    ACTIVE rows with the same identity clash. A past row is history; it
    never blocks, and is never dropped for, an active one."""
    return status == "active"


def _duplicate(db, a: str, b: str, type_key: str, ha: str | None, hb: str | None,
               exclude: str | None = None) -> str | None:
    """The id of an ACTIVE relation with the same ends, type and hats."""
    row = db.fetchone(
        "SELECT id FROM person_relations WHERE person_a = ? AND person_b = ? AND type = ? "
        "AND hat_a IS ? AND hat_b IS ? AND status = 'active' AND id IS NOT ?",
        (a, b, type_key, ha, hb, exclude))
    return row["id"] if row else None


def relation_add(person_a: str, person_b: str, type: str, hat_a: str | None = None,
                 hat_b: str | None = None, valid_from: str | None = None,
                 notes: str | None = None, source: str = "manual") -> dict[str, Any]:
    """Add a typed relation, stored canonical (see the module docstring).
    ValueError naming the existing id when the same active relation exists.
    The duplicate check and the insert run in one write transaction."""
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_owner_fields

    # The notes are the owner's (G1): an agent-origin writer is refused.
    refuse_agent_owner_fields(source, ["person_relations.notes"] if notes else [])
    db = get_db()
    t = require_relation_type(type)
    _check_person(db, person_a, "a")
    _check_person(db, person_b, "b")
    if person_a == person_b:
        raise ValueError("A relation needs two different persons.")
    _check_hat(db, hat_a, person_a, "a")
    _check_hat(db, hat_b, person_b, "b")
    type_key, a, b, ha, hb = orient(t["key"], person_a, person_b, hat_a, hat_b)
    rid = f"rel_{uuid.uuid4().hex[:12]}"
    with db.write():
        existing = _duplicate(db, a, b, type_key, ha, hb)
        if existing:
            raise ValueError(f"This relation already exists: {existing}")
        db.conn.execute(
            """INSERT INTO person_relations (id, person_a, hat_a, person_b, hat_b, type,
                   valid_from, notes, source)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (rid, a, ha, b, hb, type_key, valid_from, notes, source or "manual"),
        )
    return relation_get(rid)


def relation_update(relation_id: str, **changes: Any) -> dict[str, Any]:
    """Partial update of hats, type, status, dates or notes.

    The ends stay; a type change may re-order them (a symmetric type keeps
    person_a < person_b). Refused when the result duplicates another
    active relation, or when either end is an inactive person.
    """
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM person_relations WHERE id = ?", (relation_id,))
    if not row:
        raise LookupError(f"Relation not found: {relation_id}")
    unknown = set(changes) - set(_FIELDS)
    if unknown:
        raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
    if not changes:
        return relation_dict(db, row)
    _check_person(db, row["person_a"], "a")
    _check_person(db, row["person_b"], "b")
    if changes.get("status") is not None and changes["status"] not in RELATION_STATUSES:
        raise ValueError(f"status must be one of {', '.join(RELATION_STATUSES)}.")
    for required in ("type", "status"):
        if required in changes and changes[required] is None:
            raise ValueError(f"{required} cannot be null.")
    if "type" in changes:
        t = require_relation_type(changes["type"])
        if t["key"] != t["canonical"]:
            raise ValueError(f"Use the canonical key `{t['canonical']}` to change a stored "
                             "relation's type (an inverse key would swap its ends).")
    for side in ("a", "b"):
        if f"hat_{side}" in changes:
            changes[f"hat_{side}"] = changes[f"hat_{side}"] or None
            _check_hat(db, changes[f"hat_{side}"], row[f"person_{side}"], side)
    new = {**row, **changes}
    _, a, b, ha, hb = orient(new["type"], new["person_a"], new["person_b"],
                             new["hat_a"], new["hat_b"])
    changes.update({"person_a": a, "person_b": b, "hat_a": ha, "hat_b": hb})
    sets = ", ".join(f"{k} = ?" for k in changes)
    with db.write():
        if blocks_duplicate(new["status"]):
            existing = _duplicate(db, a, b, new["type"], ha, hb, exclude=relation_id)
            if existing:
                raise ValueError(f"This relation already exists: {existing}")
        db.conn.execute(
            f"UPDATE person_relations SET {sets}, updated_at = datetime('now') WHERE id = ?",
            (*changes.values(), relation_id))
    return relation_get(relation_id)


def relation_delete(relation_id: str) -> bool:
    from okuro.db import get_db

    db = get_db()
    return db.execute("DELETE FROM person_relations WHERE id = ?", (relation_id,)).rowcount > 0
