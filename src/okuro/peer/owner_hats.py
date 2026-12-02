# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG owner hats — the owner's own roles (sender side), CRUD.
# index:
#   constants
#   def owner_hat_dict
#   def owner_hat_get | def owner_hat_list
#   def owner_hat_add | def owner_hat_update | def owner_hat_retire
# AGENT_HEADER_END -->
"""The owner's own hats: CAIO at one company, contributor to an initiative,
private. The sender side of every channel (plan v2 §1).

A separate table, never a persons row (C0 verdict A: an ``is_self`` person
would enter every ``FROM persons`` query) and never ``user_profile``: the
profile's ``identity.role`` stays the headline and is never written here.

``email`` (migration 294) is the address the owner uses IN this hat — his
work email for a work hat; the self-form's notice names it as the contact
(peer.sender.owner_sender). Owner level, like ``notes``: agent_view.OWNER_ONLY
lists it and agent_owner_hat drops it.

Errors are ``ValueError`` with a message the API turns into a 4xx.
"""

from __future__ import annotations

import uuid
from typing import Any

OWNER_HAT_CONTEXTS = ("work", "private", "civic")
OWNER_HAT_STATUSES = ("active", "past")

# A hat's company may be a board, an initiative or a household — a companies
# row with a kind (migration 231), so a hat needs no NULL company for those.
COMPANY_KINDS = ("company", "board", "initiative", "household")

_FIELDS = ("label", "company_id", "role", "role_class", "context", "is_default",
           "status", "valid_from", "valid_to", "notes", "email")


def _gen_id() -> str:
    return f"oh_{uuid.uuid4().hex[:12]}"


def owner_hat_dict(db, row: dict | None) -> dict[str, Any] | None:
    """The API's OwnerHat shape for one owner_hats row."""
    if not row:
        return None
    company_name = None
    if row.get("company_id"):
        c = db.fetchone("SELECT name FROM companies WHERE id = ?", (row["company_id"],))
        company_name = c["name"] if c else None
    return {
        "id": row["id"],
        "label": row["label"],
        "company_id": row.get("company_id"),
        "company_name": company_name,
        "role": row.get("role"),
        "role_class": row.get("role_class"),
        "context": row["context"],
        "is_default": bool(row["is_default"]),
        "status": row["status"],
        "valid_from": row.get("valid_from"),
        "valid_to": row.get("valid_to"),
        "notes": row.get("notes"),
        "email": row.get("email"),
    }


def owner_hat_get(hat_id: str) -> dict[str, Any] | None:
    from okuro.db import get_db

    db = get_db()
    return owner_hat_dict(db, db.fetchone("SELECT * FROM owner_hats WHERE id = ?", (hat_id,)))


def owner_hat_list() -> list[dict[str, Any]]:
    """Every owner hat, the default first, then active before past."""
    from okuro.db import get_db

    db = get_db()
    rows = db.fetchall(
        "SELECT * FROM owner_hats ORDER BY is_default DESC, status = 'past', label")
    return [owner_hat_dict(db, r) for r in rows]


def _validate(db, fields: dict[str, Any], stored_role_class: str | None = None) -> None:
    """``stored_role_class``: the row's current class on an update (None on
    an add) — the class is checked only when it CHANGES."""
    if "label" in fields and not str(fields["label"] or "").strip():
        raise ValueError("label is required.")
    if fields.get("context") is not None and fields["context"] not in OWNER_HAT_CONTEXTS:
        raise ValueError(f"context must be one of {', '.join(OWNER_HAT_CONTEXTS)}.")
    if fields.get("status") is not None and fields["status"] not in OWNER_HAT_STATUSES:
        raise ValueError(f"status must be one of {', '.join(OWNER_HAT_STATUSES)}.")
    if fields.get("company_id") and not db.fetchone(
            "SELECT id FROM companies WHERE id = ?", (fields["company_id"],)):
        raise ValueError(f"Company not found: {fields['company_id']}")
    if "email" in fields:
        fields["email"] = _email(fields["email"])
    if fields.get("role_class"):
        # THE one catalog, the same as a person's hat (W3b Q5 A). The governance
        # keys a hat cannot carry (board_president, investor, …) reach the
        # sender stance through a channel's relation instead. Only a CHANGE
        # of class is checked: HATS saves the whole form (HatsView bodyOf), so
        # an older row outside the catalog re-sends its unchanged class and
        # must still save (W3b review minor 1). Live rows measured
        # 2026-11-19: 4 owner hats, every role_class NULL.
        from okuro.peer.crm import _role_class_refusal

        new = fields["role_class"].lower()
        if new != (stored_role_class or "").lower():
            refusal = _role_class_refusal(fields["role_class"])
            if refusal:
                raise ValueError(refusal)
        fields["role_class"] = new


def _email(value: Any) -> str | None:
    """A hat's email, trimmed — blank is none; anything else must be an
    address by the self-form's one email rule (selfform.EMAIL_RE). The
    refusal never repeats the value."""
    from okuro.peer.profile_v2.selfform import CONTACT_MAX, EMAIL_RE

    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return None
    if len(text) > CONTACT_MAX or not EMAIL_RE.fullmatch(text) or "{" in text or "}" in text:
        raise ValueError("email is not an email address. Give one like name@example.ch.")
    return text


def owner_hat_add(label: str, company_id: str | None = None, role: str | None = None,
                  role_class: str | None = None, context: str = "work",
                  is_default: bool = False, valid_from: str | None = None,
                  notes: str | None = None, email: str | None = None) -> dict[str, Any]:
    """Add an owner hat. ``is_default`` demotes any other default."""
    from okuro.db import get_db

    db = get_db()
    fields = {"label": label, "company_id": company_id or None, "role": role,
              "role_class": role_class, "context": context or "work",
              "valid_from": valid_from, "notes": notes, "email": email}
    _validate(db, fields)
    hid = _gen_id()
    with db.write():
        if is_default:
            db.conn.execute("UPDATE owner_hats SET is_default = 0 WHERE is_default = 1")
        db.conn.execute(
            """INSERT INTO owner_hats (id, label, company_id, role, role_class, context,
                   is_default, valid_from, notes, email)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (hid, fields["label"].strip(), fields["company_id"], role, fields["role_class"],
             fields["context"], 1 if is_default else 0, valid_from, notes, fields["email"]),
        )
    return owner_hat_get(hid)


def owner_hat_update(hat_id: str, **changes: Any) -> dict[str, Any]:
    """Partial update. Unknown keys are refused; ``None`` clears a nullable field."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT id, role_class FROM owner_hats WHERE id = ?", (hat_id,))
    if not row:
        raise LookupError(f"Owner hat not found: {hat_id}")
    unknown = set(changes) - set(_FIELDS)
    if unknown:
        raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
    if not changes:
        return owner_hat_get(hat_id)
    for required in ("label", "context", "status", "is_default"):
        if required in changes and changes[required] is None:
            raise ValueError(f"{required} cannot be null.")
    if "company_id" in changes:
        changes["company_id"] = changes["company_id"] or None
    _validate(db, changes, stored_role_class=row["role_class"])
    if "is_default" in changes:
        changes["is_default"] = 1 if changes["is_default"] else 0
    if changes.get("status") == "past" and changes.get("is_default"):
        raise ValueError("A retired hat cannot be the default.")
    sets = ", ".join(f"{k} = ?" for k in changes)
    with db.write():
        if changes.get("is_default"):
            db.conn.execute(
                "UPDATE owner_hats SET is_default = 0 WHERE is_default = 1 AND id <> ?", (hat_id,))
        db.conn.execute(
            f"UPDATE owner_hats SET {sets}, updated_at = datetime('now') WHERE id = ?",
            (*changes.values(), hat_id),
        )
        # Retiring by ANY path has the same effect as owner_hat_retire (V1 M3).
        if changes.get("status") == "past":
            _retire_effects(db.conn, hat_id)
    return owner_hat_get(hat_id)


def _retire_effects(conn, hat_id: str) -> None:
    """What retiring means, whichever path set status=past: not the default,
    valid_to set, every active channel archived. Runs on the caller's
    transaction."""
    from okuro.peer.channels import archive_channels_for_owner_hat

    conn.execute(
        "UPDATE owner_hats SET is_default = 0, valid_to = COALESCE(valid_to, date('now')), "
        "updated_at = datetime('now') WHERE id = ?", (hat_id,))
    archive_channels_for_owner_hat(conn, hat_id)


def owner_hat_retire(hat_id: str) -> bool:
    """Retire a hat: status past plus :func:`_retire_effects`. Never a hard
    delete (plan v2.1): its channels stay, archived, still naming the hat
    they were opened from. A channel on a retired hat can be neither
    reactivated nor translated through (peer.channels, peer.translate)."""
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM owner_hats WHERE id = ?", (hat_id,)):
        return False
    with db.write():
        db.conn.execute("UPDATE owner_hats SET status = 'past' WHERE id = ?", (hat_id,))
        _retire_effects(db.conn, hat_id)
    return True
