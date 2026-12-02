# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Relational person CRM — companies, affiliations (hats), connections
#   (user edges), engagements (project x hat x company) + engagement_resolve.
# index:
#   def _gen_id
#   def company_add
#   def company_get
#   def company_list
#   def company_set_brand
#   def role_class_catalog | def _role_class_refusal
#   def affiliation_add
#   def affiliation_list
#   def affiliation_set_primary
#   def affiliation_set_role_class | def role_class_effects (+ _role_class_state)
#   def suggestion_origin
#   def affiliation_remove
#   def connection_add
#   def connection_list
#   def connection_remove
#   def engagement_add
#   def engagement_list
#   def engagement_target | def engagement_resolve
# AGENT_HEADER_END -->
"""Relational person CRM (peer 仲, phase 2/3).

Sits on top of migration 056. The flat ``persons`` row stays as identity +
global cognitive baseline; this module adds the relations that make a contact
real:

- **companies**   — entity that owns a design identity (``brand_id``).
- **affiliations**— person→company *hats* (CEO, board member, stakeholder…).
- **connections** — person→user edges (co-shareholder, customer, vendor…).
- **engagements** — project × hat × company; the join ``engagement_resolve``
  reads to deliver, for one project: information architecture from the PERSON's
  cognitive profile + visual design from the COMPANY's brand.

Enum-like columns (``affiliation.role_class``, ``connection.connection_type``)
are validated here at the writer, mirroring the schema's "document the set in
code" choice. ``role_class`` is checked against ROLE_DEFAULT_SLIDERS so a hat
can seed slider priors.
"""

import json
import re
import uuid

from okuro.peer.cognitive_profile import ROLE_DEFAULT_SLIDERS

# connection_type is open-ended but we validate against a known set to catch
# typos; unknown values are accepted with a hint rather than rejected, so the
# vocabulary can grow without a code change blocking the user.
# Every private-scope type (peer.scope.PRIVATE_TYPES) is listed, so the agent
# level shows the edge that makes a person private as itself, never "other"
# (review n-4); a test pins the cover.
KNOWN_CONNECTION_TYPES = (
    "co-shareholder", "business-partner", "customer", "client", "vendor",
    "supplier", "board-peer", "investor", "advisor", "colleague",
    "friend", "family", "partner", "acquaintance", "other",
)


def _gen_id(prefix: str) -> str:
    """Short surrogate id, e.g. ``aff_3f9a1c2b4d5e``."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


# ── companies ──────────────────────────────────────────────────────────────


def company_add(name: str, brand_id: str = None, domain: str = None,
                 notes: str = None, company_id: str = None, kind: str = None,
                 origin: str = "agent") -> str:
    """Add or upsert a company. ``brand_id`` (design profile) may be NULL until
    brands mature — the visual-design slot degrades gracefully. ``kind``
    (company | board | initiative | household, migration 231) lets a board,
    an initiative or a household carry hats; omitted, an upsert keeps it.

    ``notes`` are the owner's (G1): an agent-origin caller is refused
    (agent_view.refuse_agent_owner_fields) before anything is written."""
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_owner_fields
    from okuro.peer.owner_hats import COMPANY_KINDS

    refuse_agent_owner_fields(origin, ["companies.notes"] if notes else [])

    db = get_db()
    cid = company_id or _slugify(name)

    if brand_id:
        from okuro.stack.registry import find_brand_id
        stored_brand = find_brand_id(brand_id)
        if not stored_brand:
            return f"Brand not found: `{brand_id}`. Create it first or omit brand_id."
        brand_id = stored_brand  # the brand's own id, whatever case was asked (A19)
    if kind and kind not in COMPANY_KINDS:
        return f"Unknown kind `{kind}`. Allowed: {', '.join(COMPANY_KINDS)}."

    db.execute(
        """INSERT INTO companies (id, name, brand_id, domain, notes, kind)
           VALUES (?, ?, ?, ?, ?, COALESCE(?, 'company'))
           ON CONFLICT (id) DO UPDATE SET
               name = excluded.name,
               brand_id = COALESCE(excluded.brand_id, companies.brand_id),
               domain = COALESCE(excluded.domain, companies.domain),
               notes = COALESCE(excluded.notes, companies.notes),
               kind = COALESCE(?, companies.kind),
               updated_at = datetime('now')""",
        (cid, name, brand_id, domain, notes, kind, kind),
    )
    db.conn.commit()
    return (f"Company added: **{name}** (`{cid}`)" + (f" [{kind}]" if kind else "")
            + (f" → brand `{brand_id}`" if brand_id else " (no brand yet)"))


def company_get(company_id: str) -> str:
    """Company profile + its people (affiliations)."""
    from okuro.db import get_db

    db = get_db()
    c = db.fetchone("SELECT * FROM companies WHERE id = ?", (company_id,))
    if not c:
        return f"Company not found: {company_id}"

    lines = [f"# {c['name']}  (`{c['id']}`)"]
    lines.append(f"- **Brand:** {c['brand_id'] or '— (none yet)'}")
    if c.get("domain"):
        lines.append(f"- **Domain:** {c['domain']}")
    # companies.notes is owner level (G1): not on this agent read.

    members = db.fetchall(
        """SELECT a.id, a.role, a.role_class, a.is_primary, p.display_name
           FROM affiliations a JOIN persons p ON p.id = a.person_id
           WHERE a.company_id = ? AND a.status = 'active'
           ORDER BY a.is_primary DESC, p.display_name""",
        (company_id,),
    )
    if members:
        lines.append("\n## People")
        lines.append("| Person | Role | Primary |")
        lines.append("|---|---|---|")
        for m in members:
            star = "★" if m["is_primary"] else ""
            lines.append(f"| {m['display_name']} | {m['role'] or '-'} | {star} |")
    return "\n".join(lines)


def company_list() -> str:
    """All companies with member counts."""
    from okuro.db import get_db

    db = get_db()
    rows = db.fetchall(
        """SELECT c.id, c.name, c.brand_id, c.domain,
                  (SELECT COUNT(*) FROM affiliations a
                   WHERE a.company_id = c.id AND a.status = 'active') AS members
           FROM companies c WHERE c.active = 1 ORDER BY c.name"""
    )
    if not rows:
        return "No companies yet."
    lines = ["| ID | Name | Brand | Domain | People |", "|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['name']} | {r['brand_id'] or '-'} "
            f"| {r['domain'] or '-'} | {r['members']} |"
        )
    return "\n".join(lines)


def company_set_brand(company_id: str, brand_id: str) -> str:
    """Bind a company to a design profile (brand). Pass empty string to clear."""
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM companies WHERE id = ?", (company_id,)):
        return f"Company not found: {company_id}"
    bid = brand_id or None
    if bid:
        from okuro.stack.registry import find_brand_id
        stored_brand = find_brand_id(bid)
        if not stored_brand:
            return f"Brand not found: `{bid}`."
        bid = stored_brand  # the brand's own id, whatever case was asked (A19)
    db.execute(
        "UPDATE companies SET brand_id = ?, updated_at = datetime('now') WHERE id = ?",
        (bid, company_id),
    )
    db.conn.commit()
    return f"`{company_id}` → brand {('`' + bid + '`') if bid else 'cleared'}."


# ── affiliations (person → company hats) ────────────────────────────────────


def role_class_catalog() -> list[str]:
    """The role classes a hat can be given — THE one catalog,
    ROLE_DEFAULT_SLIDERS, without "default" (it names no role)."""
    return sorted(k for k in ROLE_DEFAULT_SLIDERS if k != "default")


def _role_class_refusal(role_class: str | None) -> str | None:
    """The friendly refusal for a role class outside the catalog, else None.
    The catalog IS the allowed set — "default" included in the refusal
    (review m2: a validator wider than its catalog is a second definition)."""
    catalog = role_class_catalog()
    if role_class and role_class.lower() not in catalog:
        return f"Unknown role_class `{role_class}`. Allowed: {', '.join(catalog)}."
    return None


def affiliation_add(person_id: str, company_id: str, role: str = None,
                    role_class: str = None, is_primary: bool = False,
                    status: str = "active", started_at: str = None,
                    ended_at: str = None) -> str:
    """Add a hat: this person holds ``role`` at ``company``.

    ``role_class`` (optional) maps to ROLE_DEFAULT_SLIDERS so the hat can seed
    slider priors; unknown classes are rejected to catch typos. ``is_primary``
    makes this the headline hat — any existing primary for the person is
    demoted (the schema's partial unique index would otherwise reject it).
    """
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        return f"Person not found: {person_id}"
    if not db.fetchone("SELECT id FROM companies WHERE id = ?", (company_id,)):
        return f"Company not found: {company_id}. Add it first with company_add."
    if status not in ("active", "past"):
        return "status must be 'active' or 'past'."
    refusal = _role_class_refusal(role_class)
    if refusal:
        return refusal

    aid = _gen_id("aff")
    with db.write():
        if is_primary:
            db.conn.execute(
                "UPDATE affiliations SET is_primary = 0 WHERE person_id = ?",
                (person_id,),
            )
        db.conn.execute(
            """INSERT INTO affiliations
               (id, person_id, company_id, role, role_class, status,
                is_primary, started_at, ended_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (aid, person_id, company_id, role,
             role_class.lower() if role_class else None,
             status, 1 if is_primary else 0, started_at, ended_at),
        )
    star = " ★primary" if is_primary else ""
    return f"Hat added (`{aid}`): {person_id} → {role or '?'} @ {company_id}{star}"


def affiliation_list(person_id: str = None, company_id: str = None) -> str:
    """List hats, filtered by person and/or company."""
    from okuro.db import get_db

    db = get_db()
    q = ("""SELECT a.id, a.role, a.role_class, a.status, a.is_primary,
                   p.display_name AS person, c.name AS company
            FROM affiliations a
            JOIN persons p ON p.id = a.person_id
            JOIN companies c ON c.id = a.company_id WHERE 1=1""")
    params = []
    if person_id:
        q += " AND a.person_id = ?"
        params.append(person_id)
    if company_id:
        q += " AND a.company_id = ?"
        params.append(company_id)
    q += " ORDER BY a.is_primary DESC, p.display_name"
    rows = db.fetchall(q, tuple(params))
    if not rows:
        return "No affiliations found."
    lines = ["| ID | Person | Role | Company | Class | Status | Primary |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        star = "★" if r["is_primary"] else ""
        lines.append(
            f"| {r['id']} | {r['person']} | {r['role'] or '-'} | {r['company']} "
            f"| {r['role_class'] or '-'} | {r['status']} | {star} |"
        )
    return "\n".join(lines)


def affiliation_set_primary(affiliation_id: str) -> str:
    """Make this hat the person's headline hat; demote any other primary."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT person_id FROM affiliations WHERE id = ?", (affiliation_id,))
    if not row:
        return f"Affiliation not found: {affiliation_id}"
    with db.write():
        db.conn.execute(
            "UPDATE affiliations SET is_primary = 0 WHERE person_id = ?",
            (row["person_id"],),
        )
        db.conn.execute(
            "UPDATE affiliations SET is_primary = 1, updated_at = datetime('now') WHERE id = ?",
            (affiliation_id,),
        )
    return f"`{affiliation_id}` is now the primary hat."


def affiliation_set_role_class(person_id: str, affiliation_id: str, role_class: str | None,
                               *, writer: str) -> str:
    """Give this person's hat another role class (None clears it).

    Writes NO profile value: role suggestions are computed at read
    (profile_v2.store.suggestions), so the next read shows the new role's
    chips. The class also decides audience membership (target_groups) and
    the channel role-requirement lines (channels); role_class_effects
    previews all three. The change is one history row under ``writer``.

    Refusals are friendly strings (unknown class, a hat not this person's),
    except an inactive person: ValueError, like every PEOPLE-NG writer
    (relations.require_active_person)."""
    from okuro.db import get_db
    from okuro.peer.relations import require_active_person
    from okuro.peer.sources import record_history

    refusal = _role_class_refusal(role_class)
    if refusal:
        return refusal
    db = get_db()
    row = db.fetchone("SELECT role_class FROM affiliations WHERE id = ? AND person_id = ?",
                      (affiliation_id, person_id))
    if not row:
        return f"Affiliation not found for this person: {affiliation_id}"
    require_active_person(db, person_id)
    new = role_class.lower() if role_class else None
    old = row["role_class"]
    if old == new:
        return f"`{affiliation_id}` already has role class {new or 'none'}."
    with db.write() as c:
        c.execute("UPDATE affiliations SET role_class = ?, updated_at = datetime('now') "
                  "WHERE id = ?", (new, affiliation_id))
        record_history(c, person_id, "hat.role_class", axis=affiliation_id,
                       old_value=old, new_value=new, source=f"hat@{writer}")
    return f"`{affiliation_id}` role class: {old or 'none'} → {new or 'none'}."


class _Preview(Exception):
    """Unwinds the preview transaction; db.write() rolls it back."""


def _role_class_state(db, person_id: str, affiliation_id: str) -> dict:
    """What the three consumers of a hat's role class say right now, each
    asked through its own reader: the role suggestions (this hat's lens and
    the all-hats lens), the audiences the person is in, and the role lines
    of every live channel through this hat."""
    from okuro.peer.channels import channel_resolve
    from okuro.peer.profile_v2.store import ALL_LENS, suggestions
    from okuro.peer.target_groups import list_groups

    lines = {}
    for ch in db.fetchall("SELECT id FROM person_channels WHERE person_id = ? AND hat_id = ? "
                          "AND status = 'active' ORDER BY created_at", (person_id, affiliation_id)):
        res = channel_resolve(ch["id"])
        req = res["role_requirements"]
        lines[ch["id"]] = (req["role_class"] if req else None, res["channel"]["label"])
    return {
        "suggestions": {lens: suggestions(person_id, lens, db=db)
                        for lens in (affiliation_id, ALL_LENS)},
        "audiences": {g["id"]: g["name"] for g in list_groups()
                      if person_id in g["member_ids"]},
        "channels": lines,
    }


def role_class_effects(person_id: str, affiliation_id: str, role_class: str | None) -> dict:
    """What giving this hat ``role_class`` would change — nothing is written.

    Computed by the consumers themselves: once as stored, once inside a write
    transaction that is then rolled back. So the preview cannot drift from
    what the change does (critique H3: suggestions, audiences, channel lines).
    Both states are read in the one transaction, so a concurrent write
    cannot show up as an effect (review n1). LookupError for a hat that is
    not this person's; ValueError for a class outside the catalog or an
    inactive person.
    """
    from okuro.db import get_db
    from okuro.peer.relations import require_active_person

    refusal = _role_class_refusal(role_class)
    if refusal:
        raise ValueError(refusal)
    db = get_db()
    row = db.fetchone("SELECT role_class FROM affiliations WHERE id = ? AND person_id = ?",
                      (affiliation_id, person_id))
    if not row:
        raise LookupError(f"Affiliation not found for this person: {affiliation_id}")
    require_active_person(db, person_id)
    new = role_class.lower() if role_class else None
    before: dict = {}
    after: dict = {}
    try:
        with db.write() as c:
            before = _role_class_state(db, person_id, affiliation_id)
            c.execute("UPDATE affiliations SET role_class = ? WHERE id = ?", (new, affiliation_id))
            after = _role_class_state(db, person_id, affiliation_id)
            raise _Preview
    except _Preview:
        pass

    suggestions = []
    for lens, was in before["suggestions"].items():
        will = after["suggestions"][lens]
        for key in sorted(set(was) | set(will)):
            a, b = (was[key][0] if key in was else None), (will[key][0] if key in will else None)
            if a != b:
                suggestions.append({"lens": lens, "key": key, "from": a, "to": b})
    joined = sorted(set(after["audiences"]) - set(before["audiences"]))
    left = sorted(set(before["audiences"]) - set(after["audiences"]))
    channels = [{"channel_id": cid, "label": label, "from": was, "to": after["channels"][cid][0]}
                for cid, (was, label) in before["channels"].items()
                if after["channels"][cid][0] != was]
    return {
        "person_id": person_id,
        "affiliation_id": affiliation_id,
        "role_class": {"from": row["role_class"], "to": new},
        "suggestions": suggestions,
        "audiences": {"join": [{"id": g, "name": after["audiences"][g]} for g in joined],
                      "leave": [{"id": g, "name": before["audiences"][g]} for g in left]},
        "channels": channels,
    }


def suggestion_origin(person_id: str, lens: str = "all", *, db=None) -> dict:
    """Where the role suggestions of (person, lens) come from:
    ``{role, via, hat_id}``.

    ``role`` is the chips' own ``role:<key>`` (store.suggestions), else None.
    ``hat_id`` is the hat whose role class decides the lens: the hat lens
    itself, or for all hats the primary hat (None without one). ``via`` says
    where the role really came from: ``class`` or ``title`` of that hat, or
    ``person`` (persons.role, when that hat names no role). Every answer is
    read from the suggestions, never re-derived (review m4).
    """
    from okuro.db import get_db
    from okuro.peer.profile_v2.store import ALL_LENS, suggestions

    db = db or get_db()

    def role_of(lens_key: str) -> str | None:
        src = next(iter(suggestions(person_id, lens_key, db=db).values()), (None, None))[1]
        return src.split(":", 1)[1] if src else None

    if lens == ALL_LENS:
        hat = db.fetchone("SELECT id, role_class FROM affiliations "
                          "WHERE person_id = ? AND is_primary = 1", (person_id,))
    else:
        hat = db.fetchone("SELECT id, role_class FROM affiliations WHERE id = ? AND person_id = ?",
                          (lens, person_id))
    hat_id = hat["id"] if hat else None
    role = role_of(lens)
    if not role:
        via = None
    elif hat and (lens != ALL_LENS or role_of(hat["id"]) == role):
        via = "class" if hat["role_class"] == role else "title"
    else:
        via = "person"
    return {"role": role, "via": via, "hat_id": hat_id}


def affiliation_remove(affiliation_id: str) -> str:
    """Delete a hat. PEOPLE-NG channels through it are archived first (their
    hat_id then goes NULL by ON DELETE SET NULL and channel_resolve reports
    the hat as missing); relations keep their two persons and lose the hat."""
    from okuro.db import get_db
    from okuro.peer.channels import archive_channels_for_hat

    db = get_db()
    if not db.fetchone("SELECT id FROM affiliations WHERE id = ?", (affiliation_id,)):
        return f"Affiliation not found: {affiliation_id}"
    with db.write():
        archived = archive_channels_for_hat(db.conn, affiliation_id)
        db.conn.execute("DELETE FROM affiliations WHERE id = ?", (affiliation_id,))
    return f"Removed affiliation `{affiliation_id}`." + (
        f" Archived {archived} channel{'s' if archived != 1 else ''} that used it." if archived else "")


# ── connections (person → user) ─────────────────────────────────────────────


def connection_add(person_id: str, connection_type: str, context: str = None,
                   company_id: str = None, notes: str = None, origin: str = "agent") -> str:
    """Record YOUR relationship to a person (e.g. co-shareholder @ the joint venture).

    ``context`` and ``notes`` are the owner's words (G1): an agent-origin
    caller is refused before anything is written; the type stays open,
    except that an agent never adds a type that moves the person's scope
    (review M-1)."""
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_owner_fields, refuse_agent_scope_move

    refuse_agent_owner_fields(origin, [f for f, v in (("connections.context", context),
                                                      ("connections.notes", notes)) if v])
    refuse_agent_scope_move(origin, person_id, add_connection_type=connection_type)

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        return f"Person not found: {person_id}"
    if company_id and not db.fetchone("SELECT id FROM companies WHERE id = ?", (company_id,)):
        return f"Company not found: {company_id}."

    hint = ""
    if connection_type not in KNOWN_CONNECTION_TYPES:
        hint = f" (note: `{connection_type}` is not in the known set — accepted anyway)"

    cid = _gen_id("con")
    db.execute(
        """INSERT INTO connections
           (id, person_id, connection_type, context, company_id, notes)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, person_id, connection_type, context, company_id, notes),
    )
    db.conn.commit()
    ctx = f" ({context})" if context else ""
    return f"Connection added (`{cid}`): you ↔ {person_id} — {connection_type}{ctx}{hint}"


def connection_list(person_id: str = None) -> str:
    """List your connection edges, optionally for one person — agent level:
    the type as a known enum value (free text → "other"), never the context
    or notes (owner level, G1)."""
    from okuro.db import get_db
    from okuro.peer.agent_view import connection_type_enum

    db = get_db()
    q = ("""SELECT cn.id, cn.connection_type, cn.company_id,
                   p.display_name AS person
            FROM connections cn JOIN persons p ON p.id = cn.person_id WHERE 1=1""")
    params = []
    if person_id:
        q += " AND cn.person_id = ?"
        params.append(person_id)
    q += " ORDER BY p.display_name"
    rows = db.fetchall(q, tuple(params))
    if not rows:
        return "No connections found."
    lines = ["| ID | Person | Type | Company |",
             "|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['person']} | {connection_type_enum(r['connection_type'])} "
            f"| {r['company_id'] or '-'} |"
        )
    return "\n".join(lines)


def connection_remove(connection_id: str, origin: str = "agent") -> str:
    """Delete a connection edge. An agent-origin caller never removes the edge
    that makes a person private (review M-1: it would move the scope)."""
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_scope_move

    db = get_db()
    row = db.fetchone("SELECT id, person_id FROM connections WHERE id = ?", (connection_id,))
    if not row:
        return f"Connection not found: {connection_id}"
    refuse_agent_scope_move(origin, row["person_id"], remove_connection_id=connection_id)
    db.execute("DELETE FROM connections WHERE id = ?", (connection_id,))
    db.conn.commit()
    return f"Removed connection `{connection_id}`."


# ── engagements (project × hat × company) ───────────────────────────────────


def engagement_add(project_slug: str, person_id: str, affiliation_id: str = None,
                   company_id: str = None, notes: str = None, origin: str = "agent",
                   clear_hat: bool = False) -> str:
    """Bind a person (wearing a hat) to a project under a company's design.

    If ``company_id`` is omitted it's inferred from the affiliation. One
    engagement per (project, person). Re-adding follows keep-on-omit (owner
    decision 2026-11-20): a hat or company given changes it, one OMITTED
    keeps the stored one — an agent adding notes never drops the hat.
    ``clear_hat`` is the explicit "No hat": the hat goes, and the company
    with it unless one is given. ``notes`` are the owner's (G1): an
    agent-origin caller is refused.
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_owner_fields

    refuse_agent_owner_fields(origin, ["engagements.notes"] if notes else [])
    if clear_hat and affiliation_id:
        return "Pass a hat or clear it, not both."

    db = get_db()
    if not db.fetchone("SELECT id FROM projects WHERE id = ?", (project_slug,)):
        return f"Project not found: {project_slug}"
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        return f"Person not found: {person_id}"

    if affiliation_id:
        aff = db.fetchone(
            "SELECT id, person_id, company_id FROM affiliations WHERE id = ?",
            (affiliation_id,),
        )
        if not aff:
            return f"Affiliation not found: {affiliation_id}"
        if aff["person_id"] != person_id:
            return f"Affiliation `{affiliation_id}` does not belong to {person_id}."
        company_id = company_id or aff["company_id"]
    if company_id and not db.fetchone("SELECT id FROM companies WHERE id = ?", (company_id,)):
        return f"Company not found: {company_id}."

    eid = _gen_id("eng")
    db.execute(
        """INSERT INTO engagements
           (id, project_slug, person_id, affiliation_id, company_id, notes)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (project_slug, person_id) DO UPDATE SET
               affiliation_id = CASE WHEN ? THEN NULL
                   ELSE COALESCE(excluded.affiliation_id, engagements.affiliation_id) END,
               company_id = CASE WHEN ? THEN excluded.company_id
                   ELSE COALESCE(excluded.company_id, engagements.company_id) END,
               notes = COALESCE(excluded.notes, engagements.notes),
               updated_at = datetime('now')""",
        (eid, project_slug, person_id, affiliation_id, company_id, notes,
         bool(clear_hat), bool(clear_hat)),
    )
    db.conn.commit()
    return f"Engagement set: {person_id} on `{project_slug}`" + (
        f" as hat `{affiliation_id}`" if affiliation_id else "")


def engagement_list(project_slug: str = None, person_id: str = None) -> str:
    """List engagements, filtered by project and/or person."""
    from okuro.db import get_db

    db = get_db()
    q = ("""SELECT e.id, e.project_slug, p.display_name AS person,
                   a.role AS hat, c.name AS company
            FROM engagements e
            JOIN persons p ON p.id = e.person_id
            LEFT JOIN affiliations a ON a.id = e.affiliation_id
            LEFT JOIN companies c ON c.id = e.company_id WHERE 1=1""")
    params = []
    if project_slug:
        q += " AND e.project_slug = ?"
        params.append(project_slug)
    if person_id:
        q += " AND e.person_id = ?"
        params.append(person_id)
    q += " ORDER BY e.project_slug, person"
    rows = db.fetchall(q, tuple(params))
    if not rows:
        return "No engagements found."
    lines = ["| ID | Project | Person | Hat | Company |",
             "|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['project_slug']} | {r['person']} "
            f"| {r['hat'] or '-'} | {r['company'] or '-'} |"
        )
    return "\n".join(lines)


def engagement_target(db, project_slug: str, person_id: str) -> dict:
    """Which hat and company the legacy engagement path resolves.

    {engagement: bool, affiliation_id, company_id, source}. The engagement's
    own hat and company first; only when it names NO hat (or does not exist)
    the person's primary hat fills the hat, and the company only if the
    engagement left it empty. The one implementation: engagement_resolve and
    channels._legacy_conflict both call it, so they cannot drift (V1 M2).
    """
    eng = db.fetchone(
        "SELECT affiliation_id, company_id FROM engagements "
        "WHERE project_slug = ? AND person_id = ?",
        (project_slug, person_id),
    )
    affiliation_id = eng["affiliation_id"] if eng else None
    company_id = eng["company_id"] if eng else None
    source = "engagement"

    # Fallback: no engagement → use the person's primary hat.
    if not affiliation_id:
        prim = db.fetchone(
            "SELECT id, company_id FROM affiliations "
            "WHERE person_id = ? AND is_primary = 1",
            (person_id,),
        )
        if prim:
            affiliation_id = prim["id"]
            company_id = company_id or prim["company_id"]
            source = "primary-hat fallback (no engagement for this project)"
    return {"engagement": eng is not None, "affiliation_id": affiliation_id,
            "company_id": company_id, "source": source}


def engagement_resolve(project_slug: str, person_id: str) -> str:
    """THE payoff: for a project + person, return the delivery context —

    - **IA**   : the agent lens (``agent_view.agent_lens``: v2 registry
      instruction text, the hat's values on top) — drives structure and
      wording. Never a value, slider vector or v1 profile text (review B-1).
    - **design**: the company's brand composition — drives visual language.
    - **hat**  : which role is in play (disambiguates a multi-hat person).

    Resolution is tolerant: a missing engagement falls back to the person's
    primary hat; a company with no brand returns design=None with a note.
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import agent_lens

    db = get_db()
    person = db.fetchone(
        "SELECT id, display_name FROM persons WHERE id = ? AND active = 1",
        (person_id,),
    )
    if not person:
        return f"Person not found: {person_id}"

    target = engagement_target(db, project_slug, person_id)
    affiliation_id = target["affiliation_id"]
    company_id = target["company_id"]
    source = target["source"]

    hat_role = None
    if affiliation_id:
        hat = db.fetchone("SELECT role FROM affiliations WHERE id = ?", (affiliation_id,))
        hat_role = hat["role"] if hat else None

    company = None
    if company_id:
        company = db.fetchone("SELECT id, name, brand_id FROM companies WHERE id = ?", (company_id,))

    # IA — the agent lens on the hat in play: its values over the person's
    # 'all' values (the v2 form of the old per-company overlay).
    ia = agent_lens(person_id, hat_id=affiliation_id, surface="engagement_resolve")

    # design — resolve the company's brand composition.
    design = None
    design_note = None
    if company and company["brand_id"]:
        try:
            from okuro.stack.registry import resolve_brand
            design = resolve_brand(company["brand_id"])
        except Exception as exc:  # noqa: BLE001
            design_note = f"brand resolve failed: {exc}"
    elif company:
        design_note = f"company `{company['id']}` has no brand yet — visual layer not bound"
    else:
        design_note = "no company resolved — cannot bind a design profile"

    # ── render ──
    lines = [f"# Engagement resolve — {person['display_name']} on `{project_slug}`",
             f"*resolution source: {source}*", ""]
    lines.append(f"- **Hat:** {hat_role or '— (no hat)'}"
                 + (f"  ·  company: {company['name']}" if company else ""))
    lines.append("")
    lines.append("## Information architecture (from PERSON)")
    lines.extend(ia)
    lines.append("")
    lines.append("## Visual design (from COMPANY)")
    if design:
        brand_id = company["brand_id"]
        slots = design.get("slots") or design.get("resolved_slots") or {}
        lines.append(f"- **Brand:** `{brand_id}` ({company['name']})")
        if isinstance(slots, dict) and slots:
            lines.append(f"- **Slots:** {', '.join(slots.keys())}")
        lines.append("- *(full composition via `stack_brand_get`)*")
    else:
        lines.append(f"- *{design_note}*")

    return "\n".join(lines)
