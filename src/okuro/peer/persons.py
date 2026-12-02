# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Person profiles — communication partner management for adapted agent output.
# index:
#   def _slugify
#   def _embed_person
#   def person_add
#   def person_get (agent level, peer.agent_view)
#   def person_list
#   def person_update | CRM_HISTORY_FIELDS | def record_crm_history
#   def person_update_sliders
#   def person_lens
#   def person_match
#   def person_merge | def _merge_people_ng_rows | MERGE_FIELD | def merged_ids |
#   def person_ids
#   def person_erase | def _erase_rows
#   def find_person_by_email
#   def _update_json_list | def _json_list_after
#   def _update_json_field | def _json_field_after
# AGENT_HEADER_END -->
"""Person profiles — communication partner management for adapted agent output.

Ported from tm-launcher brain/persons.py.
All Postgres-specific syntax (JSONB, arrays, ILIKE) replaced with SQLite equivalents.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Callable, Mapping


def _slugify(name: str) -> str:
    """Convert display name to slug: 'Marco Brenner' -> 'marco-brenner'."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _embed_person(person_id: str, display_name: str, organization: str = None,
                  role: str = None, notes: str = None, tags: list = None):
    """Generate and store embedding vector for a person (best-effort).

    The text is ``agent_view.person_embed_text`` — name + active hats, the
    agent level (G1). The other arguments are kept for the callers' sake and
    are not embedded: role prose, notes, tags and organization are owner
    level, and an index over them made person_match an oracle for them."""
    from okuro.db import get_db
    from okuro.peer.agent_view import person_embed_text

    text = person_embed_text(get_db(), person_id) or display_name

    try:
        from okuro.embed.client import embed_one, to_bytes

        vec = embed_one(text)
        vec_bytes = to_bytes(vec)

        from okuro.db import get_db
        db = get_db()
        # Upsert into vec_persons
        db.execute("DELETE FROM vec_persons WHERE id = ?", (person_id,))
        db.execute(
            "INSERT INTO vec_persons (id, embedding) VALUES (?, ?)",
            (person_id, vec_bytes),
        )
        db.conn.commit()
    except Exception:
        pass  # Embedding failure shouldn't block CRUD


# keep the change-feed bounded — only the tail matters for live sync
_EVENTS_KEEP = 500


def emit_person_event(db, person_id: str, kind: str, origin: str = "") -> None:
    """Append a person change to ``persons_events`` (migration 066).

    The cross-process realtime channel for the People page: every write path
    (person_add/person_update here, plus the web update/delete endpoints that
    write directly) calls this so an open canvas live-updates on ANY mutation,
    including agent writes from the separate stdio MCP process. ``origin`` is
    'agent' (MCP) or 'web' so the client can label the update. Does NOT commit —
    the caller's existing commit flushes it in the same transaction.
    """
    db.execute(
        "INSERT INTO persons_events (person_id, kind, origin) VALUES (?, ?, ?)",
        (person_id, kind, origin or ""),
    )
    # prune the change-feed to its tail
    db.execute(
        "DELETE FROM persons_events WHERE seq <= "
        "(SELECT MAX(seq) FROM persons_events) - ?",
        (_EVENTS_KEEP,),
    )


def persons_events_since(seq: int) -> list[dict]:
    """Change-feed rows with ``seq`` greater than the cursor (oldest first)."""
    from okuro.db import get_db

    db = get_db()
    return db.fetchall(
        "SELECT seq, person_id, kind, origin, ts FROM persons_events "
        "WHERE seq > ? ORDER BY seq ASC",
        (int(seq),),
    )


def persons_latest_seq() -> int:
    """Max event seq — the replay cursor for a freshly-opened SSE stream."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT MAX(seq) AS s FROM persons_events")
    return int(row["s"]) if row and row.get("s") is not None else 0


class PersonExists(ValueError):
    """person_add was given an id that is already taken (→ 409).

    Nothing was written. The message names the way forward, so the MCP tool
    and the web route can show it as is.
    """

    status_code = 409

    def __init__(self, person_id: str, display_name: str, label: str, active: bool):
        self.person_id, self.display_name, self.active = person_id, display_name, active
        if not active:
            # Never "restore it": re-activating a MERGED duplicate re-creates the
            # duplicate with stale data, and the row cannot tell merged from removed.
            super().__init__(
                f"Refused: `{person_id}` exists but is inactive — removed, or merged "
                f"into another record ({label}). Nothing was changed. Find the current "
                f"record with person_match. Different person with the same name: "
                f"person_add(..., person_id='{person_id}-2')."
            )
            return
        super().__init__(
            f"Refused: `{person_id}` already exists ({label}) — nothing was changed. "
            f"Same person: person_update(person_id, field, value) per field. "
            f"Different person with the same name: person_add(..., "
            f"person_id='{person_id}-2'). Duplicate record: person_merge(keep_id, merge_id)."
        )


def person_add(display_name: str, organization: str = None, role: str = None,
               relation_to_user: str = None, relation_type: str = "professional",
               communication: dict = None, cognitive: dict = None,
               notes: str = None, contact: dict = None, tags: list = None,
               person_id: str = None, origin: str = "agent") -> str:
    """Create a person profile. Never touches an existing one.

    The INSERT itself is the guard (ON CONFLICT DO NOTHING in one write
    transaction), so a person created between any caller's check and this
    write is still refused — :class:`PersonExists`, nothing written, no
    event. It used to upsert, and the conflict branch replaced contact,
    tags, communication, cognitive and relation_type with the call's
    (mostly empty) arguments. Change a person with person_update.

    It opens its own write transaction, so it cannot run inside a caller's
    ``db.write()`` (sqlite3.OperationalError) — no caller does today.

    Args:
        display_name: Full name.
        organization: Company/org.
        role: Their role/title.
        relation_to_user: Relationship description.
        relation_type: colleague, friend, family, professional, acquaintance, other.
        communication: Communication preferences dict.
        cognitive: Cognitive/accessibility preferences dict.
        notes: Freeform notes.
        contact: Contact info dict.
        tags: List of tags.
        person_id: Custom slug (auto-generated from name if omitted).
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_owner_fields

    # One rule for every writer (D-B1-4 + D-B2-7): an agent-origin add carries
    # no owner-level column — a role is a hat (affiliation_add), notes and
    # tags are the owner's. Nothing is written on a refusal.
    refuse_agent_owner_fields(origin, [f"persons.{col}" for col, val in (
        ("organization", organization), ("role", role), ("relation_to_user", relation_to_user),
        ("notes", notes), ("contact", contact), ("tags", tags)) if val])
    _check_relation_type(relation_type)
    db = get_db()
    # A caller's id is normalised like a derived one: 'Probe-Keep' must hit the
    # same row (and the same guard) as 'probe-keep'.
    pid = _slugify(person_id) if person_id else _slugify(display_name)
    comm = json.dumps(communication or {})
    cog = json.dumps(cognitive or {})
    cont = json.dumps(contact or {})
    tag_json = json.dumps(tags or [])

    with db.write() as conn:
        cur = conn.execute(
            """INSERT INTO persons (id, display_name, organization, role, relation_to_user,
                                    relation_type, communication, cognitive, notes, contact, tags)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (id) DO NOTHING""",
            (pid, display_name, organization, role, relation_to_user,
             relation_type, comm, cog, notes, cont, tag_json),
        )
        created = cur.rowcount == 1
        if created:
            emit_person_event(db, pid, "added", origin)
        else:  # read in the same transaction: the row that refused us
            row = conn.execute("SELECT display_name, active FROM persons WHERE id = ?",
                               (pid,)).fetchone()
            # The label is agent level (an agent reads this refusal): the
            # current hat, never persons.role / organization prose.
            from okuro.peer.relations import current_hat

            hat_row = current_hat(db, pid)
    if not created:
        hat = " @ ".join(x for x in ((hat_row["role"], hat_row["company_name"]) if hat_row
                                     else ()) if x)
        label = row["display_name"] + (f", {hat}" if hat else "")
        raise PersonExists(pid, row["display_name"], label, bool(row["active"]))

    _embed_person(pid, display_name, organization, role, notes, tags)
    # After the commit, never inside it (critique m3): the survey todo.
    from okuro.peer.people_triggers import on_person_added

    on_person_added(pid, origin)
    # A name okuro saw in memory that is now this person is no longer new.
    from okuro.peer.name_candidates import on_person_added as forget_known_names

    forget_known_names()
    return f"Person added: **{display_name}** (`{pid}`)"


def person_get(person_id: str, format: str = "markdown") -> str:
    """A person at the AGENT level (contract r2 §2 G1), by id or fuzzy name.

    Name, active hats, relation type, connection types, scope, relations and
    channels — never notes, persona prose, relation prose, contact, tags or
    profile values. The owner level is served only on the owner routes."""
    from okuro.db import get_db
    from okuro.peer.agent_view import agent_person, agent_person_markdown

    db = get_db()

    # Exact match first
    row = db.fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,))
    if not row:
        # Fuzzy match on display_name
        row = db.fetchone(
            "SELECT id FROM persons WHERE LOWER(display_name) LIKE ? AND active = 1",
            (f"%{person_id.lower()}%",),
        )
    if not row:
        return f"Person not found: {person_id}"

    if format == "json":
        return json.dumps(agent_person(row["id"], db=db), indent=2, default=str)
    return agent_person_markdown(row["id"], db=db)


def person_list(tag: str = None, organization: str = None,
                active_only: bool = True) -> str:
    """List persons at the agent level, optionally by a hat's company.

    ``organization`` matches the company names of ACTIVE hats. ``tag`` is
    refused: tags are the owner's labels (owner level, D-B1-3), and a filter
    over them answers "who carries this label" without printing it."""
    from okuro.peer.agent_view import agent_people, hat_phrase

    if tag:
        return ("Refused: tags are owner level, so person_list does not filter by them. "
                "Filter by organization (a hat's company), or use person_match.")
    rows = agent_people(include_inactive=not active_only)
    if organization:
        org = organization.lower()
        rows = [r for r in rows
                if any(org in (h.get("company_name") or "").lower() for h in r["hats"])]
    if not rows:
        return "No persons found."

    lines = [
        "| ID | Name | Hat | Relation |",
        "|---|---|---|---|",
    ]
    for r in rows:
        lines.append(f"| {r['id']} | {r['display_name']} | {hat_phrase(r['hats']) or '-'} "
                     f"| {r['relation_type'] or '-'} |")
    return "\n".join(lines)


def _reject_unvalidated_slider_write(
    col: str, subpath: str, action: str, value: Any
) -> str | None:
    """Refuse a slider write that bypasses person_update_sliders' guards.

    ``person_update`` accepts arbitrary dotted paths and writes them raw,
    so ``person_update(pid, "cognitive.sliders.jargon", 99)`` landed a 99
    on a 1..5 axis with no name check, no range check, no provenance and
    no event — an untyped bypass around a typed surface. The typed path is
    ``person_update_sliders``; this makes the bypass say so.

    Returns a refusal message, or None when the write may proceed.
    """
    if col != "cognitive":
        return None
    segments = subpath.split(".")
    if segments[0] in ("lenses", "slider_provenance"):
        # Slider data by another name: a lens holds a context's slider set,
        # slider_provenance their confidence.
        return (
            f"Refused: `cognitive.{subpath}` is slider data — write it through "
            "person_update_sliders (lens_key= for a lens). The dotted path skips "
            "validation, provenance and the change event."
        )
    if segments[0] != "sliders":
        return None

    from okuro.peer.cognitive_profile import SLIDER_NAMES

    # cognitive.sliders.<axis> — one axis, must be a known name in 1..5.
    if len(segments) == 2:
        axis = segments[1]
        if axis not in SLIDER_NAMES:
            return (
                f"Refused: `{axis}` is not a slider axis. "
                f"Known axes: {', '.join(SLIDER_NAMES)}."
            )
        if action != "set":
            return f"Refused: sliders support action='set' only, got {action!r}."
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
            return (
                f"Refused: slider `{axis}` must be an int in 1..5, got {value!r}. "
                "Use person_update_sliders — it validates, records provenance "
                "and emits a change event."
            )
        return (
            f"Refused: write sliders through person_update_sliders("
            f"person_id, {axis}={value}). The dotted path skips provenance "
            "and the change event, leaving the profile unauditable."
        )

    # cognitive.sliders — wholesale vector replace.
    if len(segments) == 1:
        return (
            "Refused: write sliders through person_update_sliders(person_id, "
            "**axes). Replacing the vector wholesale skips validation, "
            "provenance and the change event."
        )

    return (
        f"Refused: `cognitive.{subpath}` is deeper than the slider model "
        "allows. Use person_update_sliders."
    )


def agent_writer(provider: str | None, session_id: str | None) -> str | None:
    """``"<provider>:<session_id>"`` for an agent write, or None when either is unknown.

    The caller derives both from its own session state — never from the tool
    arguments, which the agent writes and could fill with anyone's name. A
    provider okuro never minted (work_identity.known_agent_provider) is no
    agent: "self:<session>" would read as the person (review M-2).
    """
    from okuro.sense.work_identity import known_agent_provider

    p, s = (provider or "").strip(), (session_id or "").strip()
    if not p or not s or "unknown" in (p, s) or not known_agent_provider(p):
        return None
    return f"{p}:{s}"


def refuse_unattributed_write(person_id: str, writer: str | None) -> str | None:
    """PA3.3 — an agent's write to a real person names its writer, or it does not land.

    A manual slider row is source_type ``manual`` at confidence 1.0: it reads
    as the owner's own statement. Measured 2026-10-25, one such row on a real
    record had no session and no agent, so nobody could say who set it. A
    synthetic person (tagged ``synthetic`` — the dry-run subjects) is exempt:
    nothing about a real reader rides on it.

    Returns a refusal message, or None when the write may proceed. A missing
    person passes, so the writer reports "Person not found" as it always did.
    """
    if writer:
        return None
    from okuro.db import get_db
    from okuro.measure.proofs import synthetic_persons

    if not get_db().fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        return None
    if person_id in synthetic_persons():
        return None
    return (
        f"Refused: `{person_id}` is a real person and this write has no "
        "attributable writer (provider + session). Bootstrap the session first; "
        "an unattributed agent write would read as the owner's own statement."
    )


def person_update(person_id: str, field: str, value, action: str = "set",
                  origin: str = "agent") -> str:
    """Update a specific field on a person profile.

    Args:
        person_id: Person slug.
        field: Top-level (display_name, organization, role, notes, etc.)
               or dotted path (communication.style, cognitive.accessibility).
        action: set, append, remove.
        value: The value.
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import OwnerFieldRefused, refuse_agent_owner_fields

    db = get_db()

    row = db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,))
    if not row:
        return f"Person not found: {person_id}"
    # D-B1-4 + D-B2-7: an agent-origin writer never writes an owner-level
    # column (notes, role prose, relation_to_user, organization, tags,
    # contact). Nothing is written; the refusal names the right tool.
    try:
        refuse_agent_owner_fields(origin, [f"persons.{field.split('.', 1)[0]}"])
    except OwnerFieldRefused as exc:
        return str(exc)

    simple_fields = {
        "display_name", "organization", "role", "relation_to_user",
        "relation_type", "notes",
    }
    ledgered: str | None = None

    if field in simple_fields or field in ("active", "tags") or field.startswith("contact."):
        # A CRM column: through THE write path (person_set_fields), so the
        # change is an old -> new history row in the same transaction.
        def fields_from(row: Mapping[str, Any]) -> dict[str, Any]:
            if field in simple_fields:
                return {field: value}
            if field == "active":
                return {"active": int(value)}
            if field == "tags":
                return {"tags": _json_list_after(_loads(row["tags"], []), action, value)}
            return {"contact": _json_field_after(_loads(row["contact"], {}),
                                                 field.split(".", 1)[1], action, value)}

        try:
            person_set_fields(person_id, fields_from, origin=origin)
        except OwnerFieldRefused as exc:   # a scope move (review M-1)
            return str(exc)
        except ValueError as exc:          # a value outside its closed set (review n-5)
            return str(exc)
        return f"Updated `{person_id}`.{field} ({action})"
    elif "." in field:
        parts = field.split(".", 1)
        col = parts[0]
        subpath = parts[1]
        if col not in ("communication", "cognitive", "contact"):
            return f"Unknown JSON column: {col}. Use communication, cognitive, or contact."
        refusal = _reject_unvalidated_slider_write(col, subpath, action, value)
        if refusal:
            return refusal
        if col in ("communication", "cognitive"):
            # A profile field is a claim about how the person thinks or wants
            # to be written to. person_update's one caller is the agent tool,
            # so the write is LEDGERED as an assumption (review d0b98d51 M1):
            # auditable, removable with remove_source, rendered as assumed.
            ledgered = _ledgered_profile_update(db, person_id, col, subpath, action,
                                                value, origin)
            # db.write() committed the update and its ledger row together.
            if ledgered.startswith("kept"):
                return f"Not updated `{person_id}`.{field} — {ledgered}"
    else:
        return f"Unknown field: {field}. Use a top-level field or dotted path."

    emit_person_event(db, person_id, "updated", origin)
    db.conn.commit()

    # Re-embed after update
    r = db.fetchone(
        "SELECT display_name, organization, role, notes, tags FROM persons WHERE id = ?",
        (person_id,),
    )
    if r:
        _embed_person(person_id, r["display_name"], r["organization"],
                      r["role"], r["notes"], json.loads(r.get("tags", "[]")))

    return f"Updated `{person_id}`.{field} ({action})" + (
        f" — recorded as an agent assumption ({ledgered}); remove_source reverts it."
        if ledgered else "")


# The CRM columns a person row changes in place. Each change is one
# person_profile_history row (field_path = the column), so "what did the
# record say before" has an answer (r3 §3.2, K-P1).
CRM_HISTORY_FIELDS: tuple[str, ...] = (
    "display_name", "organization", "role", "relation_to_user", "relation_type", "notes",
    "tags", "contact", "active",
)


def _crm_value(col: str, raw: Any) -> Any:
    if col == "active":
        return None if raw is None else int(raw)
    if col == "tags":
        from okuro.peer.person360 import normalize_tags

        return normalize_tags(raw) or None
    if col == "contact":
        try:
            val = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            val = None
        return val if isinstance(val, dict) and val else None
    return raw if raw not in ("", None) else None


def record_crm_history(c, person_id: str, before: Any, after: Any, *, source: str) -> int:
    """One history row per CRM column that differs between two persons rows
    (empty and unset are the same). Returns the number written; never
    raises (record_history swallows its own errors)."""
    from okuro.peer.sources import record_history

    before, after = dict(before or {}), dict(after or {})
    n = 0
    for col in CRM_HISTORY_FIELDS:
        if col not in before and col not in after:
            continue
        old, new = _crm_value(col, before.get(col)), _crm_value(col, after.get(col))
        if record_history(c, person_id, col, old_value=old, new_value=new, source=source):
            n += 1
    return n


# persons.relation_type's closed set — the CHECK of 001_core.sql, which a
# test pins against the live schema. A value outside it is a refusal that
# names the set, never a raw IntegrityError (review n-5).
RELATION_TYPES: tuple[str, ...] = (
    "colleague", "friend", "family", "professional", "acquaintance", "other")


def _check_relation_type(value: Any) -> None:
    if value is not None and value not in RELATION_TYPES:
        raise ValueError(f"Refused: relation_type {value!r} is not one of "
                         f"{', '.join(RELATION_TYPES)}. Nothing was written.")


# Whole columns a caller may set in one call (person_set_fields).
_SETTABLE: dict[str, str] = {
    "display_name": "text", "organization": "text", "role": "text",
    "relation_to_user": "text", "relation_type": "text", "notes": "text",
    "tags": "json_list", "contact": "json_obj", "communication": "json_obj",
    "cognitive": "json_obj", "active": "int",
}


def person_set_fields(person_id: str,
                      fields: Mapping[str, Any] | Callable[[Mapping[str, Any]], Mapping[str, Any]],
                      *, origin: str, event: str = "updated") -> dict[str, Any]:
    """Set whole columns of one persons row — THE write path for routers
    (PUT /api/people/{id}, the soft delete, PUT …/contact): one transaction
    with the owner-field rule, a history row per changed CRM column and the
    change event; re-embedded after. Returns the stored row.

    ``fields`` may be a function of the current row (a tags append, a
    contact sub-key), evaluated inside the transaction, so the
    read-modify-write cannot interleave with another writer.

    LookupError for a missing person; ValueError for an unknown column;
    OwnerFieldRefused for an agent-origin write to an owner-level column.
    The v1 profile columns (communication, cognitive) are replaced whole and
    only by an owner-side writer — an agent's profile claim goes through
    person_update (ledgered) or person_update_sliders.
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import (
        is_owner_origin,
        refuse_agent_owner_fields,
        refuse_agent_scope_move,
    )

    def check(cols: Mapping[str, Any]) -> list[Any]:
        unknown = sorted(set(cols) - set(_SETTABLE))
        if unknown:
            raise ValueError(f"Unknown person columns: {', '.join(unknown)}.")
        refuse_agent_owner_fields(origin, [f"persons.{k}" for k in cols])
        if "relation_type" in cols:   # review M-1: an agent never moves the scope
            _check_relation_type(cols["relation_type"])
            refuse_agent_scope_move(origin, person_id, relation_type=cols["relation_type"])
        if not is_owner_origin(origin) and {"communication", "cognitive"} & set(cols):
            raise ValueError(
                "Refused: communication/cognitive are replaced whole only by the owner; an agent "
                "uses person_update (recorded as an assumption) or person_update_sliders.")
        out: list[Any] = []
        for col, val in cols.items():
            kind = _SETTABLE[col]
            if kind == "json_list":
                out.append(json.dumps(list(val or [])))
            elif kind == "json_obj":
                out.append(json.dumps(dict(val or {})))
            elif kind == "int":
                out.append(int(val))
            else:
                out.append(val)
        return out

    if not callable(fields):
        check(fields)                     # refuse before taking the writer lock
    db = get_db()
    with db.write():
        before = db.conn.execute("SELECT * FROM persons WHERE id = ?", (person_id,)).fetchone()
        if before is None:
            raise LookupError(f"Person not found: {person_id}")
        if callable(fields):
            fields = dict(fields(dict(before)))
        values = check(fields)
        if fields:
            sets = ", ".join(f"{col} = ?" for col in fields)
            db.conn.execute(f"UPDATE persons SET {sets}, updated_at = datetime('now') WHERE id = ?",
                            (*values, person_id))
        after = db.conn.execute("SELECT * FROM persons WHERE id = ?", (person_id,)).fetchone()
        record_crm_history(db.conn, person_id, before, after, source=f"crm@{origin}")
        emit_person_event(db, person_id, event, origin)
    row = dict(after)
    try:
        _embed_person(person_id, row["display_name"], row["organization"], row["role"],
                      row["notes"], json.loads(row.get("tags") or "[]"))
    except Exception:  # noqa: BLE001 — re-embedding is best effort, as on person_add
        pass
    return row


def _ledgered_profile_update(db, person_id: str, col: str, subpath: str, action: str,
                             value: Any, origin: str) -> str:
    """Apply a dotted communication/cognitive update AND ledger it, atomically.

    The ledger row is the WHOLE post-update value of the top key
    (``cognitive.expertise_level``, never ``…expertise_level.python``): the
    rebuild replays ``bucket.key`` wholesale (record_applied_value's
    contract). Source ``manual`` at the T0 cap — an agent's typed value is an
    assumption (``inferred`` is proposal-only in the tier table). Returns the
    reply fragment naming the tier.

    A weaker write never replaces a stronger statement (final review R1, the
    profile-field twin of N1): when the stored value is worth more than the
    T0 cap — its latest applied ledger row, else 1.0 for a stored value with
    none (the owner's People-page edit writes no ledger row; so did every
    pre-ledger write) — nothing is written and the fragment starts "kept".
    """
    from okuro.peer.sources import SOURCE_TIERS, record_applied_value, record_history

    top = subpath.split(".", 1)[0]
    field_path = f"{col}.{top}"
    spec = SOURCE_TIERS["manual"]
    source_ref = f"person_update@{origin}"

    def _top_value():
        r = db.fetchone(f"SELECT {col} FROM persons WHERE id = ?", (person_id,))
        try:
            return (json.loads(r[col]) if r and r[col] else {}).get(top)
        except (TypeError, json.JSONDecodeError):
            return None

    with db.write():
        old = _top_value()
        worth = _field_confidence(db, person_id, field_path, old)
        if worth is not None and worth > spec.max_confidence:
            return (f"kept the stronger statement (owner or survey) for: {field_path} "
                    f"(confidence {worth}). Nothing was written; an agent's value is "
                    "an assumption (T0). Propose a sourced fact with person_source_add.")
        _update_json_field(db, person_id, col, subpath, action, value)
        new = _top_value()
        record_applied_value(db, person_id, field_path, new, source_type="manual",
                             source_ref=source_ref, confidence=spec.max_confidence)
        record_history(db, person_id, field_path, old_value=old, new_value=new,
                       source=source_ref)
    return f"manual, confidence {spec.max_confidence}, {spec.tier} cap"


def person_update_sliders(person_id: str, lens_key: str | None = None, *,
                          writer: str | None = None, confidence: float = 1.0,
                          provenance_source: str = "user", **sliders) -> str:
    """Patch the 17-axis cognitive slider vector on a person.

    Mirrors the HTTP endpoint ``PUT /api/people/{person_id}/sliders``
    (see ``src/okuro/orchestrator/api/people.py::update_person_sliders``)
    so agents can adjust recipient sliders via MCP without going through
    the web UI.

    Partial-update semantics: only the axes you pass are written; the
    rest preserve their stored value. Each axis must be an int in 1..5.
    Unknown axes raise ``ValueError`` (typo guard — silent drops would
    create the impression of a successful update).

    Args:
        person_id: Person slug (must exist in ``persons``).
        writer: Who made the change — ``"<provider>:<session_id>"`` for an
            agent (see :func:`agent_writer`), ``"web:people-page"`` for the
            People page. Appended to the ledger row's source_ref and the
            history source as ``@<writer>``, so a manual row says who set it.
            The CALLER resolves it; agents never pass it themselves.
        confidence / provenance_source: what the write is worth — 1.0 /
            "user" for the owner (People page, HTTP PUT). The MCP handler
            passes the T0 cap and "agent": an agent's value is an assumption,
            so it is stored, and rendered, as a prior.
        **sliders: Subset of the 17 canonical axes — the full set is
            ``cognitive_profile.SLIDER_NAMES``, which is the single source
            of truth. Each value an int in 1..5.

    Returns:
        Confirmation string ``"Sliders updated for `<id>`: <keys>"``,
        or ``"Person not found: <id>"`` when no row matches (does not
        raise — keeps the agent path forgiving for stale ids).

    Raises:
        ValueError: any axis name is not in ``SLIDER_NAMES`` or any
            value is not an int in 1..5.
    """
    from okuro.db import get_db
    from okuro.peer.cognitive_profile import SLIDER_NAMES

    if not sliders:
        return f"Sliders updated for `{person_id}`: (no changes)"

    allowed = set(SLIDER_NAMES)
    unknown = sorted(k for k in sliders if k not in allowed)
    if unknown:
        raise ValueError(
            f"Unknown slider axis: {', '.join(unknown)}. "
            f"Allowed: {', '.join(SLIDER_NAMES)}."
        )

    cleaned: dict[str, int] = {}
    for axis, value in sliders.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"Slider {axis} must be an int in 1..5, got {value!r}."
            )
        if value < 1 or value > 5:
            raise ValueError(
                f"Slider {axis} out of range: {value}. Must be in 1..5."
            )
        cleaned[axis] = value

    if not cleaned:
        return f"Sliders updated for `{person_id}`: (no changes)"

    db = get_db()

    row = db.fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    if not row:
        return f"Person not found: {person_id}"

    cog_raw = row["cognitive"]
    if isinstance(cog_raw, str) and cog_raw:
        try:
            cog = json.loads(cog_raw)
        except json.JSONDecodeError:
            cog = {}
    else:
        cog = cog_raw or {}
    if not isinstance(cog, dict):
        cog = {}

    # A lens_key writes a CONTEXT-SCOPED set instead of the base vector:
    # the same person wants depth from engineering and altitude on a board
    # seat, and flattening those into one vector loses both.
    if lens_key:
        lenses = cog.get("lenses")
        if not isinstance(lenses, dict):
            lenses = {}
        scoped = lenses.get(lens_key)
        if not isinstance(scoped, dict):
            scoped = {}
        current = scoped
    else:
        current = cog.get("sliders") or {}
        if not isinstance(current, dict):
            current = {}
    # Snapshot BEFORE the merge — this is the only moment the old values
    # still exist. A slider edit was a destructive in-place overwrite with
    # no event and no version, so "what was this axis three months ago" had
    # no answer anywhere in the system.
    previous = dict(current)
    # A weaker write never replaces a stronger statement (reviewer N1): an
    # agent's 0.3 assumption over the owner's 1.0 jargon=4 used to win, and
    # read as the owner's own. Base vector only — a lens has no per-axis
    # confidence map, and only the owner writes one.
    kept: list[str] = []
    if not lens_key:
        for axis in sorted(cleaned):
            stronger = _axis_confidence(db, person_id, axis, cog, current)
            if stronger is not None and stronger > confidence:
                kept.append(axis)
                del cleaned[axis]
        if not cleaned:
            return (f"Sliders unchanged for `{person_id}` — kept the stronger statement "
                    f"(owner or survey) for: {', '.join(kept)}")
    current.update(cleaned)
    if lens_key:
        lenses[lens_key] = current
        cog["lenses"] = lenses
    else:
        cog["sliders"] = current

    # Per-axis provenance (additive, non-breaking). Stored PARALLEL to
    # ``sliders`` so every existing reader (lens, firewall, SlidersPanel) keeps
    # working untouched; new consumers can weight an axis by confidence/source.
    # The owner's path → source=user, confidence=1.0; an agent's → the T0 cap.
    # Base vector only. slider_provenance is a flat axis->entry map with no
    # room for a context, so writing a lens value into it would make a
    # board-scoped override look like a change to the person's baseline.
    # A lens write is traced by the ledger and the history instead, both of
    # which carry the field_path that distinguishes them.
    if not lens_key:
        prov = cog.get("slider_provenance")
        if not isinstance(prov, dict):
            prov = {}
        stamp_at = datetime.now(timezone.utc).isoformat()
        for axis in cleaned:
            prov[axis] = {"value": cleaned[axis], "confidence": confidence,
                          "source": provenance_source, "updated_at": stamp_at}
        cog["slider_provenance"] = prov

    db.execute(
        "UPDATE persons SET cognitive = ?, updated_at = datetime('now') WHERE id = ?",
        (json.dumps(cog), person_id),
    )

    # The ledger must cover the primary write path. It never did: this
    # function wrote slider_provenance inline and skipped person_sources
    # entirely, so okuro ran two parallel provenance systems and the audit
    # trail was blind to the writes it exists to audit.
    #
    # ONE ROW PER CHANGED AXIS (migration 123). Before the axis column
    # existed this had to write the whole merged vector on every patch,
    # because a partial row was replayed wholesale on any later
    # remove_source and would delete every unlisted axis. A per-axis row
    # says "this one axis became this value", which is what a partial
    # update actually is — so the ledger now records the change, not a
    # snapshot of everything around it.
    from okuro.peer.sources import record_applied_value, record_history

    # A LENS WRITE NOW ENTERS person_sources (migration 127).
    #
    # cognitive.lenses is nested one level deeper than any other tracked
    # field — {lens_key: {axis: value}} — so until the ledger had a lens_key
    # column, replaying a lens row would have set
    # cognitive["lenses"] = {axis: value}, flattening away every lens_key.
    # The column supplies the missing coordinate and _rebuild_person_columns
    # groups by it, so a lens edit is now revertible by remove_source like
    # every other write. Fable's v1 asked for ONE ledger covering every write
    # path; this was the last one outside it.
    field_path = "cognitive.lenses" if lens_key else "cognitive.sliders"
    source_ref = (f"person_update_sliders:{lens_key}" if lens_key
                  else "person_update_sliders")
    # PA3.3: the writer rides on the ref, so remove_source can also revert
    # exactly one session's writes. No column — a ref is what the ledger
    # already groups by.
    if writer:
        source_ref = f"{source_ref}@{writer}"

    # D-B1-1 = A: the owner's statement is its own source type (cap 1.0); an
    # agent's value stays `manual`, a T0 assumption at 0.3. The ledger clamps
    # every row to its tier, so this is what keeps R1 true.
    # Only the owner SESSION writes an owner statement (lead condition on
    # D-B1-1): an ungated or agent caller writes `manual`, clamped to 0.3.
    from okuro.peer.profile_v2.store import OWNER_WRITER

    source_type = "owner" if writer == OWNER_WRITER else "manual"
    for axis, value in sorted(cleaned.items()):
        record_applied_value(
            db,
            person_id,
            field_path,
            value,
            source_type=source_type,
            source_ref=source_ref,
            confidence=confidence,
            axis=axis,
            lens_key=lens_key,
        )
        # The archive. person_sources says what a SOURCE claimed; this says
        # what the stored profile actually transitioned between, which is a
        # different question and the one an audit asks.
        record_history(
            db,
            person_id,
            field_path,
            old_value=previous.get(axis),
            new_value=value,
            axis=axis,
            source=source_ref,
        )

    # The People page live-updates off persons_events. person_add and
    # person_update emit; this path never did, so a slider change was
    # invisible until a manual reload.
    emit_person_event(db, person_id, "updated", "person_update_sliders")

    db.conn.commit()

    return (f"Sliders updated for `{person_id}`: {', '.join(sorted(cleaned))}"
            + (f"; kept the stronger statement (owner or survey) for: {', '.join(kept)}"
               if kept else ""))


def _ledger_says(row: Any, stored: Any) -> bool:
    """The ledger row still describes the stored value — sources.ledger_says,
    the one definition."""
    from okuro.peer.sources import ledger_says

    return ledger_says(row, stored)


def _field_confidence(db, person_id: str, field_path: str, stored: Any) -> float | None:
    """What the stored value of a ``bucket.key`` profile field is worth, or
    None when nothing is stored — sources.stored_fact, the ONE attribution of
    a stored v1 value (review 5e3d9bdc F2): the latest applied row's
    confidence when that row still holds the stored value; else 1.0 — a
    stored value no row explains is the owner's edit or a pre-ledger write."""
    from okuro.peer.sources import stored_fact

    sf = stored_fact(db, person_id, field_path, stored)
    return None if sf is None else sf["confidence"]


def _axis_confidence(db, person_id: str, axis: str, cog: dict, current: dict) -> float | None:
    """What the stored base-vector value of ``axis`` is worth, or None when
    nothing is stored. Latest applied per-axis ledger row, else the inline
    slider_provenance — each only while it still holds the stored value —
    else 1.0: the legacy carve-out (a real user-set value from before the
    ledger existed) and the owner's unledgered PUT (R1b)."""
    if axis not in current:
        return None
    row = db.fetchone(
        "SELECT confidence, extracted_value FROM person_sources WHERE person_id = ? "
        "AND applied = 1 AND field_path = 'cognitive.sliders' AND axis = ? "
        "AND lens_key IS NULL ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (person_id, axis))
    if row and row["confidence"] is not None:
        # A row that no longer holds the stored value was overtaken by an
        # unledgered write (the owner's PUT, R1b): that value is a statement.
        return float(row["confidence"]) if _ledger_says(row, current[axis]) else 1.0
    prov = (cog.get("slider_provenance") or {}).get(axis)
    if isinstance(prov, dict) and isinstance(prov.get("confidence"), (int, float)):
        return float(prov["confidence"]) if prov.get("value") == current[axis] else 1.0
    return 1.0


def questionnaire_timings(person_id: str | None = None) -> list[dict]:
    """How long each survey actually took — the reader for migration 125.

    P3.1's acceptance is stated as a duration ("each completion under four
    minutes"), so the duration has to be obtainable. Without this,
    ``started_at`` would be a fourth timestamp on a table nothing reads —
    the declared-but-unread shape this module already shipped twelve of.

    ``completion_seconds`` is ``answered_at - started_at``, and is **None**
    whenever either end is missing rather than a fabricated zero. A row
    written before migration 125 has ``started_at IS NULL``: that means "not
    measured", never "started when it was sent". Substituting ``sent_at``
    would silently report a 3-minute form as a 3-day one.

    N is 2-3 by design, so this returns every row rather than an aggregate —
    a median over three points would be theatre.
    """
    from okuro.db import get_db
    from okuro.peer.survey_intake import token_instrument

    db = get_db()
    # The table holds more than surveys, told apart by token prefix
    # (survey_intake.OFFLINE_ONLY_TOKEN_PREFIXES). Blind-check runs are not
    # fills at all and are skipped. Self-form rows are fills of ANOTHER
    # instrument: listed with ``instrument: "selfform"``, and never judged
    # against P3.1's "v1 under four minutes" (``under_four_minutes`` None).
    sql = (
        "SELECT person_id, token, status, sent_at, started_at, answered_at, "
        "applied_at FROM person_questionnaires"
    )
    params: tuple = ()
    if person_id:
        sql += " WHERE person_id = ?"
        params = (person_id,)
    sql += " ORDER BY sent_at DESC"

    out: list[dict] = []
    for row in db.fetchall(sql, params):
        r = dict(row)
        r["instrument"] = token_instrument(r.get("token"))
        if r["instrument"] == "blind_check":
            continue
        secs: int | None = None
        start, end = r.get("started_at"), r.get("answered_at")
        if start and end:
            try:
                fmt = "%Y-%m-%d %H:%M:%S"
                delta = datetime.strptime(str(end)[:19], fmt) - datetime.strptime(
                    str(start)[:19], fmt
                )
                secs = int(delta.total_seconds())
            except (ValueError, TypeError):
                secs = None
        r["completion_seconds"] = secs
        # Tri-state on purpose: None is "not measurable", not "failed".
        r["under_four_minutes"] = (None if secs is None or r["instrument"] != "survey"
                                   else secs < 240)
        out.append(r)
    return out


def person_lens(person_id: str, context: str = None) -> str:
    """Generate a communication lens — a prompt fragment for adapting output to this person.

    The agent level (review B-1, R1-D8 = A): v2 registry instruction text
    from the deck seam, through ``agent_view.agent_lens`` — no name,
    organization, contact, value, slider vector, confidence or v1 profile
    text. A reader with a constraint no lens can honour gets a refusal.

    Args:
        person_id: Person id, or a display name / name fragment. Resolved
            server-side by THE deck-seam resolver (reader_ops.resolve_person):
            an exact id first, then an exact name, then a literal fragment.
            Not rendered into the lens output.
        context: Optional context (e.g. "email about Q2 numbers"). Free
            text — caller is responsible for keeping it PII-free.

    Raises:
        ReaderRefused: the name or fragment matches more than one person —
            guessing would hand out another person's lens. HTTP maps it to
            409, the MCP tool to a refusal text.
    """
    from okuro.peer.agent_view import LENS_REFUSED, agent_lens
    from okuro.peer.profile_v2.reader_ops import resolve_person

    # The old `id = ? OR name LIKE ?` with no ORDER BY let an exact id resolve
    # to an earlier person whose name contains it (PEOPLE-PORT R1, measured).
    # The resolved id is NOT echoed back — it's just used to read the lens.
    pid = resolve_person(person_id, surface="person_lens")
    if not pid:
        return f"Person not found: {person_id}"

    lens = agent_lens(pid, surface="person_lens")
    if lens == [LENS_REFUSED]:
        return LENS_REFUSED
    lines = ["## Communication Lens (anonymous recipient)", "",
             "**Adapt your output as follows:**", *lens]
    if context:
        lines += ["", f"*Applying to:* {context}"]
    return "\n".join(lines)


def person_match(query: str, limit: int = 3) -> str:
    """Find persons by name, active hat role or company (the agent level).

    Never over notes, persona prose, tags or organization: contract r2 §2,
    "person_match matches on name/company only" (agent_view.match_people)."""
    from okuro.peer.agent_view import hat_phrase, match_people

    hits = match_people(query, limit=limit)
    if not hits:
        return "No matching persons found."
    lines = [
        "| Match | Name | Hat | Similarity |",
        "|---|---|---|---|",
    ]
    for i, (p, score) in enumerate(hits, 1):
        lines.append(f"| {i} | {p['display_name']} (`{p['id']}`) "
                     f"| {hat_phrase(p['hats']) or '-'} | {score:.2f} |")
    return "\n".join(lines)


def person_merge(keep_id: str, merge_id: str, origin: str = "agent") -> str:
    """Merge ``merge_id`` into ``keep_id`` — for duplicate rows (e.g. the same
    person entered twice under name variants like Robin / Robyn).

    Re-points all relations (affiliations, connections, engagements, and the
    PEOPLE-NG relations/channels/communication needs — _merge_people_ng_rows)
    to ``keep_id``, unions tags, appends the merged person's notes, fills empty
    cognitive/communication from the merged row, then deactivates ``merge_id``
    (active=0 — soft, recoverable; never a hard delete). Re-embeds ``keep_id``.

    Collision handling:
      - affiliations: merged rows are demoted to is_primary=0 before re-point
        so the partial-unique primary index can't reject the move.
      - engagements: a merged engagement for a project ``keep_id`` already
        covers is dropped (keep wins); the rest re-point.

    ``origin`` is fail-closed ``"agent"``: an agent merge that would move
    ``keep_id``'s scope — a private edge or the test tag arriving from
    ``merge_id`` — raises OwnerFieldRefused, nothing written (review N-1).
    """
    from okuro.db import get_db
    from okuro.peer.agent_view import refuse_agent_scope_move

    db = get_db()
    if keep_id == merge_id:
        return "keep_id and merge_id are the same — nothing to merge."
    keep = db.fetchone("SELECT * FROM persons WHERE id = ?", (keep_id,))
    merge = db.fetchone("SELECT * FROM persons WHERE id = ?", (merge_id,))
    if not keep:
        return f"Person not found (keep): {keep_id}"
    if not merge:
        return f"Person not found (merge): {merge_id}"

    moved = {"affiliations": 0, "connections": 0, "engagements": 0, "dropped_engagements": 0}
    with db.write():
        # tags — union. With M's edges they are K's scope after the merge.
        keep_tags = json.loads(keep["tags"] or "[]")
        merge_tags = json.loads(merge["tags"] or "[]")
        union_tags = keep_tags + [t for t in merge_tags if t not in keep_tags]
        refuse_agent_scope_move(origin, keep_id, tags=union_tags, add_connection_types=[
            r["connection_type"] for r in db.fetchall(
                "SELECT connection_type FROM connections WHERE person_id = ?", (merge_id,))])

        # affiliations — demote merged primaries, then re-point.
        db.conn.execute(
            "UPDATE affiliations SET is_primary = 0 WHERE person_id = ?", (merge_id,)
        )
        cur = db.conn.execute(
            "UPDATE affiliations SET person_id = ? WHERE person_id = ?",
            (keep_id, merge_id),
        )
        moved["affiliations"] = cur.rowcount

        # connections — straight re-point.
        cur = db.conn.execute(
            "UPDATE connections SET person_id = ? WHERE person_id = ?",
            (keep_id, merge_id),
        )
        moved["connections"] = cur.rowcount

        # engagements — drop merged rows whose project keep_id already covers.
        cur = db.conn.execute(
            """DELETE FROM engagements WHERE person_id = ? AND project_slug IN
               (SELECT project_slug FROM engagements WHERE person_id = ?)""",
            (merge_id, keep_id),
        )
        moved["dropped_engagements"] = cur.rowcount
        cur = db.conn.execute(
            "UPDATE engagements SET person_id = ? WHERE person_id = ?",
            (keep_id, merge_id),
        )
        moved["engagements"] = cur.rowcount

        moved.update(_merge_people_ng_rows(db, keep_id, merge_id))

        # MAP's saved position (_MERGE_REPOINTED_KEYS): M's moves to K only
        # when K has none; K's own wins.
        db.conn.execute(
            "DELETE FROM people_graph_positions WHERE node_id = ? AND EXISTS "
            "(SELECT 1 FROM people_graph_positions WHERE node_id = ?)",
            (merge_id, keep_id),
        )
        db.conn.execute(
            "UPDATE people_graph_positions SET node_id = ?, updated_at = datetime('now') "
            "WHERE node_id = ?",
            (keep_id, merge_id),
        )

        # pending source proposals — move to K. Left on M they would be
        # applied to a record nothing reads (review d0b98d51 M2); M's APPLIED
        # rows stay behind (_MERGE_LEFT).
        cur = db.conn.execute(
            "UPDATE person_sources SET person_id = ? "
            "WHERE person_id = ? AND applied = 0 AND superseded_by IS NULL",
            (keep_id, merge_id),
        )
        moved["source_proposals"] = cur.rowcount

        # notes — append merged notes under a marker.
        notes = keep["notes"] or ""
        if merge["notes"]:
            sep = "\n\n" if notes else ""
            notes = f"{notes}{sep}[merged from {merge['display_name']}] {merge['notes']}"

        # fill empty identity/profile fields from the merged row.
        org = keep["organization"] or merge["organization"]
        role = keep["role"] or merge["role"]
        rel = keep["relation_to_user"] or merge["relation_to_user"]

        def _pick_json(a, b):
            try:
                av = json.loads(a or "{}")
            except (json.JSONDecodeError, TypeError):
                av = {}
            return a if av else (b or "{}")

        cognitive = _pick_json(keep["cognitive"], merge["cognitive"])
        communication = _pick_json(keep["communication"], merge["communication"])
        contact = _pick_json(keep["contact"], merge["contact"])

        db.conn.execute(
            """UPDATE persons SET organization = ?, role = ?, relation_to_user = ?,
                   cognitive = ?, communication = ?, contact = ?, notes = ?,
                   tags = ?, updated_at = datetime('now') WHERE id = ?""",
            (org, role, rel, cognitive, communication, contact, notes,
             json.dumps(union_tags), keep_id),
        )
        db.conn.execute(
            "UPDATE persons SET active = 0, updated_at = datetime('now') WHERE id = ?",
            (merge_id,),
        )
        # M's open survey-about sessions end; their answers stay with M's values.
        from okuro.peer.survey_about import revoke_open

        revoke_open(db, merge_id)
        # K's history says what it took from M, and that M was merged in: the
        # history and timeline readers union M's own rows through this row
        # (lead ruling D-B2-6), and erasing K erases M too (D-B2-4).
        after = db.conn.execute("SELECT * FROM persons WHERE id = ?", (keep_id,)).fetchone()
        record_crm_history(db.conn, keep_id, keep, after, source=f"merge@{merge_id}")
        from okuro.peer.sources import record_history

        record_history(db.conn, keep_id, MERGE_FIELD, old_value=None,
                       new_value={"merged_from": merge_id,
                                  "display_name": merge["display_name"]},
                       source=f"merge@{merge_id}")

    # Re-embed keep with merged text.
    r = db.fetchone(
        "SELECT display_name, organization, role, notes, tags FROM persons WHERE id = ?",
        (keep_id,),
    )
    if r:
        _embed_person(keep_id, r["display_name"], r["organization"],
                      r["role"], r["notes"], json.loads(r.get("tags", "[]")))
    # M is no record any more: its survey todo is closed (r3 §3.3).
    from okuro.peer.people_triggers import close_survey_todo

    close_survey_todo(merge_id, reason=f"merged into {keep_id}")

    return (
        f"Merged `{merge_id}` → `{keep_id}` (deactivated source). "
        f"Re-pointed: {moved['affiliations']} affiliations, "
        f"{moved['connections']} connections, {moved['engagements']} engagements"
        + (f" ({moved['dropped_engagements']} dropped as duplicates)"
           if moved['dropped_engagements'] else "")
        + f", {moved['relations']} relations"
        + (f" ({moved['dropped_relations']} dropped: self or duplicate)"
           if moved['dropped_relations'] else "")
        + f", {moved['channels']} channels"
        + (f" ({moved['archived_channels']} archived as duplicates)"
           if moved['archived_channels'] else "")
        + (f", {moved['source_proposals']} pending source proposals"
           if moved['source_proposals'] else "")
        + "."
    )


# What person_merge copies of an M person_profile_values row: every column but
# person_id (K's id goes there). confirmed_at (migration 274) included, so an
# interview's "still true" date survives a merge (plan c5cd5218 K2/K3).
PROFILE_VALUE_COPY_COLUMNS: tuple[str, ...] = (
    "lens", "key", "value", "source", "confidence", "writer", "updated_at", "confirmed_at")


def _merge_people_ng_rows(db, keep_id: str, merge_id: str) -> dict[str, int]:
    """Re-point the PEOPLE-NG tables from ``merge_id`` (M) to ``keep_id`` (K).

    Runs inside person_merge's write transaction. One rule per table (plan
    v2 §2, v2.1); the KEEP side wins every clash:

      person_relations  FIRST drop the rows that would become K↔K and the
                        ACTIVE rows that would duplicate an ACTIVE relation K
                        already holds (relations.orient + blocks_duplicate —
                        the writer's own rule), THEN re-point the rest. Past
                        rows are history and always move.
      person_channels   an ACTIVE row duplicating one of K's active channels
                        stays on M (deactivated) and is archived; every other
                        row is re-pointed.
      person_modality   M's row moves only for a modality K has no row for.
      person_comm_needs K's row stays; M's moves only when K has none.
      person_profile_values  K's row wins per (lens, key); M's fills the gaps.
      person_imports    every row moves (W2b), with its pending proposals.

    There is no unique index to lean on (v2.1: none may cover a column an FK
    sets to NULL), so collisions are computed here, before any row moves.
    """
    from okuro.peer.relations import blocks_duplicate, orient

    out: dict[str, int] = {"relations": 0, "dropped_relations": 0,
                           "channels": 0, "archived_channels": 0}
    c = db.conn

    # ── relations: decide every row first, then delete, then re-point ──
    # "Duplicate" is the WRITER's rule (relations.blocks_duplicate): two
    # ACTIVE rows with the same identity. A past row is history — it never
    # makes an active row go, and is never dropped for one; K may end up
    # with a past and an active row of the same relation (V1 M1).
    active_k = {(r["person_a"], r["person_b"], r["type"], r["hat_a"], r["hat_b"])
                for r in c.execute(
                    "SELECT person_a, person_b, type, hat_a, hat_b, status FROM person_relations "
                    "WHERE (person_a = ? OR person_b = ?) AND person_a <> ? AND person_b <> ?",
                    (keep_id, keep_id, merge_id, merge_id)).fetchall()
                if blocks_duplicate(r["status"])}
    drop: list[str] = []
    move: list[tuple] = []
    for r in c.execute("SELECT * FROM person_relations WHERE person_a = ? OR person_b = ? "
                       "ORDER BY created_at, id", (merge_id, merge_id)).fetchall():
        a = keep_id if r["person_a"] == merge_id else r["person_a"]
        b = keep_id if r["person_b"] == merge_id else r["person_b"]
        if a == b:
            drop.append(r["id"])
            continue
        type_key, a, b, ha, hb = orient(r["type"], a, b, r["hat_a"], r["hat_b"])
        k = (a, b, type_key, ha, hb)
        if blocks_duplicate(r["status"]):
            if k in active_k:
                drop.append(r["id"])
                continue
            active_k.add(k)
        move.append((a, b, ha, hb, r["id"]))
    for rid in drop:
        c.execute("DELETE FROM person_relations WHERE id = ?", (rid,))
    for a, b, ha, hb, rid in move:
        c.execute("UPDATE person_relations SET person_a = ?, person_b = ?, hat_a = ?, hat_b = ?, "
                  "updated_at = datetime('now') WHERE id = ?", (a, b, ha, hb, rid))
    out["relations"], out["dropped_relations"] = len(move), len(drop)

    # ── channels: archive the active duplicates on M, re-point the rest ──
    # The archived duplicate stays on the deactivated M, so it can never be
    # reactivated (every NG writer refuses an inactive person — V1 m1).
    def ckey(r: dict) -> tuple:
        return (r["owner_hat_id"], r["hat_id"], r["project_slug"], r["purpose_kind"])

    active_ck = {ckey(r) for r in c.execute(
        "SELECT owner_hat_id, hat_id, project_slug, purpose_kind FROM person_channels "
        "WHERE person_id = ? AND status = 'active'", (keep_id,)).fetchall()}
    for r in c.execute("SELECT * FROM person_channels WHERE person_id = ? ORDER BY created_at, id",
                       (merge_id,)).fetchall():
        if r["status"] == "active" and ckey(r) in active_ck:
            c.execute("UPDATE person_channels SET status = 'archived', "
                      "updated_at = datetime('now') WHERE id = ?", (r["id"],))
            out["archived_channels"] += 1
            continue
        if r["status"] == "active":
            active_ck.add(ckey(r))
        c.execute("UPDATE person_channels SET person_id = ?, updated_at = datetime('now') "
                  "WHERE id = ?", (keep_id, r["id"]))
        out["channels"] += 1

    c.execute(
        """INSERT OR IGNORE INTO person_modality
               (person_id, modality, usage, rank, basis, source, updated_at)
           SELECT ?, modality, usage, rank, basis, source, updated_at
             FROM person_modality WHERE person_id = ?""",
        (keep_id, merge_id),
    )
    c.execute("DELETE FROM person_modality WHERE person_id = ?", (merge_id,))
    c.execute("UPDATE OR IGNORE person_comm_needs SET person_id = ? WHERE person_id = ?",
              (keep_id, merge_id))
    c.execute("DELETE FROM person_comm_needs WHERE person_id = ?", (merge_id,))

    # Profile v2 values: K's row wins per (lens, key); M's fills the gaps.
    # A hat lens stays valid because the hat moved to K with its id. Every
    # column but person_id is copied (PROFILE_VALUE_COPY_COLUMNS; a guard test
    # holds it equal to PRAGMA table_info, so a new column is never dropped).
    cols = ", ".join(PROFILE_VALUE_COPY_COLUMNS)
    c.execute(
        f"""INSERT OR IGNORE INTO person_profile_values (person_id, {cols})
            SELECT ?, {cols} FROM person_profile_values WHERE person_id = ?""",
        (keep_id, merge_id),
    )
    c.execute("DELETE FROM person_profile_values WHERE person_id = ?", (merge_id,))
    # Migration markers follow the values they describe (K's wins).
    c.execute(
        """INSERT OR IGNORE INTO profile_v2_migrated
               (person_id, lens, key, outcome, migrated_at)
           SELECT ?, lens, key, outcome, migrated_at
             FROM profile_v2_migrated WHERE person_id = ?""",
        (keep_id, merge_id),
    )
    c.execute("DELETE FROM profile_v2_migrated WHERE person_id = ?", (merge_id,))
    # The owner's activity log is about the person, not the record: it moves.
    c.execute("UPDATE person_activity SET person_id = ?, updated_at = datetime('now') "
              "WHERE person_id = ?", (keep_id, merge_id))
    # The owner's memory-link choices (B1, U-P2a): K's win per (kind, ref).
    c.execute("UPDATE OR IGNORE person_memory_prefs SET person_id = ? WHERE person_id = ?",
              (keep_id, merge_id))
    c.execute("DELETE FROM person_memory_prefs WHERE person_id = ?", (merge_id,))
    # The owner's imports (W2b) are about the person and move, as their
    # pending proposals do (person_merge moves applied=0 rows to K).
    c.execute("UPDATE person_imports SET person_id = ? WHERE person_id = ?", (keep_id, merge_id))
    # K's value won a key M's withdrawn import held: nothing left to undo, so
    # the row goes (delta review 2 DD2, the reaper).
    from okuro.peer.person_imports import reap_withdrawn

    reap_withdrawn(db, person_id=keep_id)
    return out


# The history row person_merge writes on K: field_path "merge", new_value
# {merged_from: M, display_name}. merged_ids() follows these rows.
MERGE_FIELD = "merge"


def merged_ids(db, person_id: str) -> list[str]:
    """Every person merged into ``person_id``, directly or through a chain,
    oldest first. Read from the merge history rows (D-B2-6)."""
    out: list[str] = []
    todo = [person_id]
    seen = {person_id}
    while todo:
        cur = todo.pop(0)
        for r in db.fetchall(
                "SELECT new_value FROM person_profile_history WHERE person_id = ? "
                "AND field_path = ? ORDER BY created_at, rowid", (cur, MERGE_FIELD)):
            try:
                mid = json.loads(r["new_value"] or "{}").get("merged_from")
            except (TypeError, ValueError, AttributeError):
                mid = None
            if isinstance(mid, str) and mid and mid not in seen:
                seen.add(mid)
                out.append(mid)
                todo.append(mid)
    return out


def person_ids(db, person_id: str) -> list[str]:
    """THE PERSON = the record + every duplicate merged into it that still
    exists (review m-6): what erasure deletes, what the history and the
    timeline show and what an export hands out — one rule, read here."""
    return [person_id, *[m for m in merged_ids(db, person_id)
                         if db.fetchone("SELECT 1 FROM persons WHERE id = ?", (m,))]]


# --- Merge registry ---
#
# Every column that names a person, and what person_merge does with it.
# tests/peer/test_people_ng_merge.py discovers every column with a foreign key
# to persons (plus any person_id) and to affiliations from the live schema and
# fails on one that is in none of these — the twin of the erasure guard, so a
# new table cannot be silently left behind on the deactivated duplicate.
_MERGE_REPOINTED: frozenset[tuple[str, str]] = frozenset({
    ("affiliations", "person_id"),
    ("connections", "person_id"),
    ("engagements", "person_id"),
    ("person_relations", "person_a"),
    ("person_relations", "person_b"),
    ("person_channels", "person_id"),
    # LEGACY since O2 (2026-10-29): no writer; profile v2 holds these facts.
    # Still merged and erased until the tables are dropped.
    ("person_modality", "person_id"),
    ("person_comm_needs", "person_id"),
    ("person_profile_values", "person_id"),
    ("profile_v2_migrated", "person_id"),
    ("person_activity", "person_id"),
    ("person_memory_prefs", "person_id"),
    ("person_imports", "person_id"),
})
# Left on the deactivated duplicate M, each with its reason. "Not decided"
# marks behaviour that predates PEOPLE-NG and was flagged (V1 review class
# gap); listing it here makes it visible, it does not endorse it.
_MERGE_LEFT: dict[str, str] = {
    "person_sources": "M's own provenance ledger (applied rows); K's columns take M's "
                      "values, not its ledger. Pending proposals (applied=0) move to K",
    "person_profile_history": "M's audit trail, as it happened",
    "person_questionnaires": "M's survey tokens and consent records",
    "translation_log": "texts written for M, as they happened",
    "deliveries": "not decided — predates PEOPLE-NG; deliveries stay addressed to M",
    "target_group_members": "not decided — predates PEOPLE-NG; memberships stay on M",
    "persons_events": "the change feed records what happened to M",
    "resonance_sessions": "not decided — predates PEOPLE-NG; the user's sessions keep M",
    "sparring_sessions": "not decided — predates PEOPLE-NG; the user's sessions keep M",
}
# Rows that name a person by a KEY rather than a foreign key, so the schema
# guards cannot discover them: re-pointed explicitly, the keep side winning a
# clash (PEOPLE-PORT W4 M3). MAP's People view keys a saved position by the
# bare person id (people_graph_positions.node_id; "me" and circle ids share it).
_MERGE_REPOINTED_KEYS: frozenset[tuple[str, str]] = frozenset({
    ("people_graph_positions", "node_id"),
})
# The new-names finder (peer.name_candidates, migration 277) holds NAMES, not
# persons: no column there names a person, so a merge has nothing to move.
# Listed so the twin of the erase guard sees them (tests/peer/test_people_ng_merge.py).
_MERGE_BY_NAME: dict[str, str] = {
    "person_name_candidates": "nothing to move: a name that is already a person is never "
                              "kept (dropped at the scan and at every read)",
    "person_name_scan_rules": "nothing to move: fingerprints of names and the project "
                              "allowlist, no person",
}
# Hat references follow the hat: affiliations move to K with their ids, so a
# column pointing at a hat stays valid without a change.
_MERGE_FOLLOWS_HAT: frozenset[tuple[str, str]] = frozenset({
    ("engagements", "affiliation_id"),
    ("person_relations", "hat_a"),
    ("person_relations", "hat_b"),
    ("person_channels", "hat_id"),
})


# --- Erasure ---

# Rows ABOUT a person, keyed by person_id. Deleted explicitly rather than
# left to ON DELETE CASCADE: a cascade only fires on a connection with
# PRAGMA foreign_keys=ON, deliveries is ON DELETE SET NULL (the rendered text
# would survive, unlinked), and persons_events has no foreign key at all.
# tests/peer/test_person_erase.py fails for any table with a person_id
# column that is in none of these tuples, so a new one cannot be missed.
_ERASE_DELETE: tuple[str, ...] = (
    "person_sources",
    "person_profile_history",
    "person_questionnaires",
    "translation_log",
    "deliveries",
    "target_group_members",
    "affiliations",
    "connections",
    "engagements",
    "persons_events",
    "person_channels",
    "person_modality",
    "person_comm_needs",
    "person_profile_values",
    "profile_v2_migrated",
    "person_activity",
    "person_memory_prefs",
    "person_imports",
)
# Todos okuro files ABOUT a person carry no person_id column (012_todos), so
# they are found by their source_event_id: people:<kind>:<person_id>[:<n>]
# (the survey trigger, follow-ups). Open and closed alike — the title names
# the person.
_ERASE_TODO_EVENT_PREFIX = "people:"
# Rows ABOUT a person that name them in a column other than person_id, or in
# more than one: a row goes when ANY listed column names the person. The
# guard discovers every column with a foreign key to persons(id), so a
# two-person table cannot hide behind the person_id convention.
_ERASE_DELETE_BY: dict[str, tuple[str, ...]] = {
    "person_relations": ("person_a", "person_b"),
}
# Columns that reach a person through one of their hats (FK to
# affiliations). Nulled before the hats go, so a row that survives (it is
# about someone else) keeps no pointer to the erased person's hat — with or
# without PRAGMA foreign_keys.
_ERASE_HAT_REFS: dict[str, tuple[str, ...]] = {
    "engagements": ("affiliation_id",),
    "person_relations": ("hat_a", "hat_b"),
    "person_channels": ("hat_id",),
}
# The user's own work that merely names the person as its audience. The
# pointer goes; the work stays.
_ERASE_UNLINK: tuple[str, ...] = ("resonance_sessions", "sparring_sessions")
# Generic link tables whose target can be a person.
_ERASE_TARGETED: tuple[str, ...] = ("note_links", "reviews")
# Rows that name a person by a KEY column, with no foreign key for the schema
# guard to discover (PEOPLE-PORT W4 M3): MAP's saved position, keyed by the
# bare person id.
_ERASE_KEYED: dict[str, str] = {"people_graph_positions": "node_id"}
# Rows that match a person by their NAME (the new-names finder, migration
# 277): no person id, no foreign key. What erasure does with each
# (name_candidates.erase_names, in the same transaction).
_ERASE_BY_NAME: dict[str, str] = {
    "person_name_candidates": "deleted: every name okuro saw in memory that the erased "
                              "name matches",
    "person_name_scan_rules": "KEPT on purpose: the erased name's fingerprint (an HMAC, not "
                              "the name) blocks it, so the person is never proposed again "
                              "(owner decision D4) — a pseudonym, not an erasure",
}


def _todo_names_person(source_event_id: str | None, person_id: str) -> bool:
    """True for ``people:<kind>:<person_id>[:<n>]`` — the person is the third
    segment, compared exactly (a LIKE would let ``%`` span a colon)."""
    parts = str(source_event_id or "").split(":")
    return len(parts) >= 3 and parts[0] + ":" == _ERASE_TODO_EVENT_PREFIX \
        and parts[2] == person_id


def person_erase(person_id: str) -> dict[str, int]:
    """Remove a person and every row about them, in one transaction.

    What "delete my data" has to mean for a respondent: the profile, the
    provenance ledger, the history, their survey answers and consent record,
    every translation written for them, deliveries addressed to them, group
    memberships, relations, the change-feed rows, the owner's activity log,
    the todos okuro filed about them (``people:*:<id>``, open and closed),
    their place on the owner's MAP (``_ERASE_KEYED``), the names of theirs okuro
    saw in memory (``_ERASE_BY_NAME``: deleted, and the name blocked by its
    fingerprint) and the embedding. Every duplicate merged into them goes too (lead
    ruling D-B2-4: one human, one erasure), found through the merge history
    rows before anything is deleted. Returns the number of rows removed or
    unlinked per table, summed over the person and their merged duplicates
    (``merged_persons`` counts the duplicates).

    Target groups the person belonged to are re-embedded afterwards, because
    a group's vector is built from its members' names.

    NOT covered: files a delivery wrote to disk (body_path; delivery_delete
    leaves those too) and the user's own notes, which may mention the name
    in their text.
    """
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise ValueError(f"Person not found: {person_id}")
    ids = person_ids(db, person_id)

    groups: set[str] = set()
    delivery_ids: list[str] = []
    for pid in ids:
        groups |= {r["group_id"] for r in db.fetchall(
            "SELECT group_id FROM target_group_members WHERE person_id = ?", (pid,))}
        groups |= {r["id"] for r in db.fetchall(
            """SELECT g.id FROM target_groups g JOIN affiliations a
                 ON a.company_id = g.company_id AND a.role_class = g.role_class
               WHERE a.person_id = ?""", (pid,))}
        delivery_ids += [r["id"] for r in db.fetchall(
            "SELECT id FROM deliveries WHERE person_id = ?", (pid,))]

    counts: dict[str, int] = {}

    def add(key: str, n: int) -> None:
        counts[key] = counts.get(key, 0) + n

    # _ERASE_BY_NAME: the names, and the fingerprint key read BEFORE the
    # write transaction (the keyring is not read while the writer lock is held).
    from okuro.peer import name_candidates

    names = [r["display_name"] for pid in ids
             for r in [db.fetchone("SELECT display_name FROM persons WHERE id = ?", (pid,))]
             if r and r["display_name"]]
    name_key = name_candidates.key_or_none()

    with db.write():
        for pid in ids:
            _erase_rows(db, pid, add)
        for table, n in name_candidates.erase_names(db.conn, names, name_key).items():
            add(table, n)
        for did in delivery_ids:
            try:
                db.conn.execute("DELETE FROM vec_deliveries WHERE id = ?", (did,))
            except Exception:  # noqa: BLE001 — vec extension absent in some envs
                pass
        counts["merged_persons"] = len(ids) - 1
        # The People page refetches on any event; the id itself is not
        # needed and is not kept.
        emit_person_event(db, "", "deleted", "web")

    # The erased name could not be blocked (keyring unreadable): the owner
    # learns it from one nameless todo (review fe879606 m5).
    if counts.get("name_block_skipped"):
        name_candidates.file_block_skipped_todo()

    # An import's in-memory drafts hold quotes about the person (review n2).
    from okuro.peer.person_imports import drop_drafts

    for pid in ids:
        drop_drafts(pid)

    if groups:
        from okuro.peer.target_groups import reembed_group

        for gid in sorted(groups):
            reembed_group(gid)
    return counts


def _erase_rows(db, person_id: str, add) -> None:
    """Every row about one person, inside person_erase's transaction."""
    for table, cols in _ERASE_HAT_REFS.items():
        for col in cols:
            db.conn.execute(
                f"UPDATE {table} SET {col} = NULL WHERE {col} IN "
                "(SELECT id FROM affiliations WHERE person_id = ?)",
                (person_id,),
            )
    for table, cols in _ERASE_DELETE_BY.items():
        where = " OR ".join(f"{c} = ?" for c in cols)
        cur = db.conn.execute(f"DELETE FROM {table} WHERE {where}", (person_id,) * len(cols))
        add(table, cur.rowcount)
    for table in _ERASE_DELETE:
        cur = db.conn.execute(f"DELETE FROM {table} WHERE person_id = ?", (person_id,))
        add(table, cur.rowcount)
    for table in _ERASE_UNLINK:
        cur = db.conn.execute(
            f"UPDATE {table} SET person_id = NULL WHERE person_id = ?", (person_id,))
        add(table, cur.rowcount)
    for table in _ERASE_TARGETED:
        cur = db.conn.execute(
            f"DELETE FROM {table} WHERE target_type = 'person' AND target_id = ?",
            (person_id,),
        )
        add(table, cur.rowcount)
    for table, col in _ERASE_KEYED.items():
        cur = db.conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (person_id,))
        add(table, cur.rowcount)
    todo_ids = [r["id"] for r in db.conn.execute(
        "SELECT id, source_event_id FROM todos WHERE source_event_id LIKE ?",
        (f"{_ERASE_TODO_EVENT_PREFIX}%",)).fetchall()
        if _todo_names_person(r["source_event_id"], person_id)]
    for tid in todo_ids:
        db.conn.execute("DELETE FROM todos WHERE id = ?", (tid,))
    add("todos", len(todo_ids))
    try:
        cur = db.conn.execute("DELETE FROM vec_persons WHERE id = ?", (person_id,))
        add("vec_persons", cur.rowcount)
    except Exception:  # noqa: BLE001 — vec extension absent in some envs
        add("vec_persons", 0)
    cur = db.conn.execute("DELETE FROM persons WHERE id = ?", (person_id,))
    add("persons", cur.rowcount)


# persons.contact is the ONE source for contact data (PEOPLE-NG plan v2.1).
# Frozen keys; ``email`` stays top-level because find_person_by_email (the
# offline-survey import) matches on it.
CONTACT_FIELDS: tuple[str, ...] = ("email", "phone", "mobile", "linkedin", "website", "address")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def contact_validate(contact: Any) -> dict[str, Any]:
    """The cleaned contact object, or ValueError naming what is wrong.

    Keys: CONTACT_FIELDS (strings; empty or null drops the key) and
    ``other`` = [{label, value}] for anything else.
    """
    if not isinstance(contact, dict):
        raise ValueError("contact must be an object.")
    unknown = set(contact) - set(CONTACT_FIELDS) - {"other"}
    if unknown:
        raise ValueError(f"Unknown contact keys: {', '.join(sorted(unknown))}. Allowed: "
                         f"{', '.join(CONTACT_FIELDS)}, other:[{{label, value}}].")
    out: dict[str, Any] = {}
    for k in CONTACT_FIELDS:
        v = contact.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            raise ValueError(f"contact.{k} must be a string.")
        if v.strip():
            out[k] = v.strip()
    if "email" in out and not _EMAIL_RE.match(out["email"]):
        raise ValueError(f"contact.email is not an email address: {out['email']!r}")
    other = contact.get("other")
    if other is not None:
        if not isinstance(other, list):
            raise ValueError("contact.other must be a list of {label, value}.")
        items = []
        for item in other:
            if not isinstance(item, dict) or set(item) - {"label", "value"} \
                    or not all(isinstance(item.get(f), str) and item[f].strip()
                               for f in ("label", "value")):
                raise ValueError("each contact.other item is {label, value}, both non-empty strings.")
            items.append({"label": item["label"].strip(), "value": item["value"].strip()})
        if items:
            out["other"] = items
    return out


def find_person_by_email(email: str) -> str | None:
    """The active person whose contact email matches, case-insensitively."""
    from okuro.db import get_db

    wanted = (email or "").strip().lower()
    if not wanted:
        return None
    rows = get_db().fetchall(
        "SELECT id, contact FROM persons WHERE active = 1 AND contact LIKE '%\"email\"%'"
    )
    for r in rows:
        try:
            contact = json.loads(r["contact"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(contact, dict) and str(contact.get("email") or "").strip().lower() == wanted:
            return r["id"]
    return None


# --- Helpers ---


def _loads(raw: Any, empty: Any) -> Any:
    try:
        val = json.loads(raw) if raw else empty
    except (TypeError, ValueError):
        return empty
    return val if isinstance(val, type(empty)) else empty


def _json_list_after(current: list, action: str, value) -> list:
    """A JSON array column (tags) after ``action``."""
    current = list(current)
    if action == "set":
        current = value if isinstance(value, list) else [value]
    elif action == "append":
        if value not in current:
            current.append(value)
    elif action == "remove":
        current = [x for x in current if x != value]
    return current


def _update_json_list(db, person_id: str, column: str, action: str, value):
    """Update a JSON array column (tags)."""
    row = db.fetchone(f"SELECT {column} FROM persons WHERE id = ?", (person_id,))
    current = json.loads(row[column]) if row and row[column] else []
    db.execute(
        f"UPDATE persons SET {column} = ?, updated_at = datetime('now') WHERE id = ?",
        (json.dumps(_json_list_after(current, action, value)), person_id),
    )


def _update_json_field(db, person_id: str, column: str, subpath: str,
                       action: str, value):
    """Update a nested field inside a JSON column."""
    row = db.fetchone(f"SELECT {column} FROM persons WHERE id = ?", (person_id,))
    data = json.loads(row[column]) if row and row[column] else {}
    db.execute(
        f"UPDATE persons SET {column} = ?, updated_at = datetime('now') WHERE id = ?",
        (json.dumps(_json_field_after(data, subpath, action, value)), person_id),
    )


def _json_field_after(data: dict, subpath: str, action: str, value) -> dict:
    """A JSON object column after setting/appending/removing at ``subpath``."""
    data = json.loads(json.dumps(data))           # a copy: the caller's dict stays
    keys = subpath.split(".")
    target = data
    for key in keys[:-1]:
        if key not in target:
            target[key] = {}
        target = target[key]

    final_key = keys[-1]

    if action == "set":
        target[final_key] = value
    elif action == "append":
        if final_key not in target or not isinstance(target[final_key], list):
            target[final_key] = []
        if value not in target[final_key]:
            target[final_key].append(value)
    elif action == "remove":
        if final_key in target and isinstance(target[final_key], list):
            target[final_key] = [x for x in target[final_key] if x != value]
    return data
