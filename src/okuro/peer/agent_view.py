# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The AGENT level of a person record (contract r2 §2 G1) — the one
#   definition of what an agent-reachable read may carry, and of which columns
#   are owner level. Bootstrap, MCP, HTTP and prism read people through here.
# index: OWNER_ONLY | _USE | SCOPE_MOVES | OwnerFieldRefused | is_owner_origin |
#   refuse_agent_owner_fields | refuse_agent_scope_move | AGENT_PERSON_FIELDS | agent_person | agent_people |
#   agent_owner_hat | agent_relation | agent_channel | agent_360 | agent_map |
#   connection_type_enum | agent_why | agent_resolve | agent_company | agent_connections |
#   agent_engagements | known_company | hat_phrase | agent_person_markdown | agent_lens |
#   person_embed_text | match_people
# AGENT_HEADER_END -->
"""The agent level of a person record — ONE definition (contract r2 §2 G1).

Two levels exist. The **agent level** is the default for every read an agent
can reach: display name, the active hats (role title + company name), the
``relation_type`` / ``connection_type`` enum values, the derived scope, and
registry instruction text through the firewall. It never carries raw values,
sources, writers, confidences or free text.

The **owner level** is everything else, served only to an owner session
(``orchestrator.api.people_owner``). ``OWNER_ONLY`` names its columns, each
with the reason it is the owner's.

The same registry decides the write side (D-B1-4 + D-B2-7, frozen shapes v1
§1): an agent-origin writer never writes an owner-level column, because the
owner's page would show the agent's text as the owner's own. The data-layer
writers call :func:`refuse_agent_owner_fields`; the refusal names the field
and the tool that is right for it.
"""

from __future__ import annotations

import logging
from types import MappingProxyType
from typing import Iterable, Mapping, Optional

from okuro.resolve import coerce

# column ("table.column") -> why it is owner level
OWNER_ONLY: Mapping[str, str] = MappingProxyType({
    "persons.role": "persona and trait prose about the person (R1-D8)",
    "persons.notes": "the owner's notes about the person",
    "persons.relation_to_user": "how the owner knows them, in his words (R1-D8)",
    "persons.organization": "free text; holds prose beside the company name (D-B1-3)",
    "persons.tags": "the owner's labels, judgments included (D-B1-3)",
    "persons.contact": "personal contact data",
    "connections.context": "the owner's description of the connection",
    "connections.notes": "the owner's notes on the connection",
    "engagements.notes": "the owner's notes on the engagement",
    "companies.notes": "the owner's notes on the company",
    "person_relations.notes": "the owner's notes on a relation between two people",
    "person_channels.purpose": "the owner's free-text purpose of a channel",
    "owner_hats.notes": "the owner's notes on his own hat",
    "owner_hats.email": "the owner's own email in a hat (the self-form's contact)",
})

# column -> the tool an agent uses instead
_USE: Mapping[str, str] = MappingProxyType({
    "persons.role": "affiliation_add (the role is a hat: role title at a company)",
    "persons.organization": "company_add + affiliation_add",
    "persons.notes": "person_source_add for a sourced fact (a proposal); notes are the owner's",
    "persons.relation_to_user": "relation_type (an enum) on person_add / person_update",
    "persons.tags": "nothing — tags are the owner's labels",
    "persons.contact": "person_source_add (a proposal the owner applies)",
    "connections.context": "connection_add with connection_type only",
    "connections.notes": "connection_add with connection_type only",
    "engagements.notes": "engagement_add without notes",
    "companies.notes": "company_add without notes",
    "person_relations.notes": "relation_add without notes",
    "person_channels.purpose": "purpose_kind (an enum)",
    "owner_hats.notes": "nothing — owner hats are the owner's",
    "owner_hats.email": "nothing — owner hats are the owner's",
    "persons.relation_type": "a relation_type of the same scope, or ask the owner",
    "connections.connection_type": "a connection_type of the same scope, or ask the owner",
})

# column -> why a VALUE of it is owner level (review M-1): scope() is derived
# from these, so an agent value that moves the person between private and
# professional would move the render hold-out (N1 = B) and the survey rules.
# The column stays agent-writable within the person's scope.
SCOPE_MOVES: Mapping[str, str] = MappingProxyType({
    "persons.relation_type": "this value moves the person's scope (private ↔ professional), "
                             "and the render hold-out and survey rules with it",
    "connections.connection_type": "this value moves the person's scope (private ↔ "
                                   "professional), and the render hold-out and survey rules "
                                   "with it",
})


class OwnerFieldRefused(ValueError):
    """An agent-origin write to an owner-level column (→ 403 owner_field_refused).

    Nothing was written. ``detail`` is the frozen error body; ``str()`` is a
    sentence an MCP tool can return as is.
    """

    status_code = 403

    def __init__(self, fields: list[str]):
        head = fields[0]
        why = OWNER_ONLY.get(head) or SCOPE_MOVES[head]
        self.detail = {
            "code": "owner_field_refused",
            "field": head,
            "fields": fields,
            "use": _USE[head],
            "message": (
                f"Refused: {', '.join(fields)} {'is' if len(fields) == 1 else 'are'} owner "
                f"level ({why}) — an agent does not write "
                f"{'it' if len(fields) == 1 else 'them'}. Nothing was written. "
                f"Use {_USE[head]}."
            ),
        }
        super().__init__(self.detail["message"])


def is_owner_origin(origin: Optional[str]) -> bool:
    """True for a writer on the owner side; fail-closed for anything else.
    The ONE classifier is profile_v2.store.owner_side (on top of origin_of);
    this name stays for the writers that call it."""
    from okuro.peer.profile_v2.store import owner_side

    return owner_side(origin)


def refuse_agent_owner_fields(origin: Optional[str], fields: Iterable[str]) -> None:
    """Raise :class:`OwnerFieldRefused` when an agent-origin writer touches an
    owner-level column. ``fields`` are ``"table.column"`` names; a bare name is
    a caller bug (ValueError), never a silent pass."""
    names = list(fields)
    bare = [f for f in names if "." not in f]
    if bare:
        raise ValueError(f"refuse_agent_owner_fields takes table.column names, got {bare}")
    if is_owner_origin(origin):
        return
    hit = sorted({f for f in names if f in OWNER_ONLY})
    if hit:
        raise OwnerFieldRefused(hit)


_KEEP = object()


def refuse_agent_scope_move(origin: Optional[str], person_id: str, *,
                            relation_type=_KEEP, add_connection_type: Optional[str] = None,
                            add_connection_types: Iterable[str] = (), tags=_KEEP,
                            remove_connection_id: Optional[str] = None, db=None) -> None:
    """Raise :class:`OwnerFieldRefused` when an agent-origin write would move
    ``scope(person_id)`` (review M-1): a ``relation_type`` into or out of the
    private types, a connection of a private type added, or the edge that
    makes a person private removed. A merge (review N-1) adds the merged
    record's edges (``add_connection_types``) and sets the tag union
    (``tags``). Scope is computed before and after by the one derivation
    (peer.scope); a write that keeps the scope passes, and an owner-side
    writer is never refused. A missing person passes — the writer reports it."""
    if is_owner_origin(origin):
        return
    from okuro.peer.scope import _derive

    db = _db(db)
    row = db.fetchone("SELECT relation_type, tags FROM persons WHERE id = ?", (person_id,))
    if row is None:
        return
    edges = db.fetchall("SELECT id, connection_type FROM connections WHERE person_id = ?",
                        (person_id,))
    types = [e["connection_type"] for e in edges]
    after_rt = row["relation_type"] if relation_type is _KEEP else relation_type
    after_tags = row["tags"] if tags is _KEEP else tags
    after_types = [e["connection_type"] for e in edges if e["id"] != remove_connection_id]
    if add_connection_type is not None:
        after_types.append(add_connection_type)
    after_types.extend(add_connection_types)
    before = _derive(row["relation_type"], row["tags"], types)
    if _derive(after_rt, after_tags, after_types) != before:
        raise OwnerFieldRefused(["persons.relation_type" if relation_type is not _KEEP
                                 else "persons.tags" if _derive(row["relation_type"], after_tags,
                                                                types) != before
                                 else "connections.connection_type"])


# ── the agent level (frozen shapes v1 §5.1) ─────────────────────────

AGENT_PERSON_FIELDS = ("level", "id", "display_name", "hats", "relation_type",
                       "connection_types", "scope")
AGENT_FOOTER = ("*Owner-level fields are not served to agents. How to write to them: "
                "person_lens('{id}').*")


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def connection_type_enum(value) -> str:
    """A connection type as the agent level shows it: a known type, else "other"."""
    from okuro.peer.crm import KNOWN_CONNECTION_TYPES

    v = str(value or "").strip().lower()
    # Free text from the CRM is bucketed as "other" by design (DEBUG).
    return coerce(v, KNOWN_CONNECTION_TYPES, "other", what="peer.connection_type",
                  severity=logging.DEBUG)


def _connection_types(db, person_id: str) -> list[str]:
    rows = db.fetchall("SELECT connection_type FROM connections WHERE person_id = ? "
                       "ORDER BY created_at, rowid", (person_id,))
    return list(dict.fromkeys(connection_type_enum(r["connection_type"]) for r in rows))


def _active_hats(db, person_id: str) -> list[dict]:
    from okuro.peer.relations import hat_refs

    return [h for h in hat_refs(db, person_id) if h["status"] == "active"]


def _scope(db, person_id: str) -> str:
    from okuro.peer.scope import scope

    try:
        return scope(person_id, db=db)
    except LookupError:
        return "professional"


def _agent_row(db, row, person_scope: str | None = None) -> dict:
    pid = row["id"]
    return {
        "level": "agent",
        "id": pid,
        "display_name": row["display_name"],
        "hats": _active_hats(db, pid),
        "relation_type": row["relation_type"],
        "connection_types": _connection_types(db, pid),
        "scope": person_scope or _scope(db, pid),
    }


def agent_person(person_id: str, *, db=None) -> dict | None:
    """AgentPerson for one ACTIVE person, or None."""
    db = _db(db)
    row = db.fetchone("SELECT id, display_name, relation_type FROM persons "
                      "WHERE id = ? AND active = 1", (person_id,))
    return _agent_row(db, row) if row else None


def agent_people(*, include_inactive: bool = False, db=None) -> list[dict]:
    """AgentPerson for every person (active only unless asked), by name."""
    from okuro.peer.scope import scopes

    db = _db(db)
    rows = db.fetchall(
        "SELECT id, display_name, relation_type FROM persons"
        + ("" if include_inactive else " WHERE active = 1")
        + " ORDER BY display_name COLLATE NOCASE")
    sc = scopes([r["id"] for r in rows], db=db)
    return [_agent_row(db, r, sc.get(r["id"])) for r in rows]


# Every owner_hats column OWNER_ONLY names (notes, email) — ONE list, so a new
# owner-level hat column is dropped here the day it is registered.
_OWNER_HAT_HELD = frozenset(c.split(".", 1)[1] for c in OWNER_ONLY if c.startswith("owner_hats."))


def agent_owner_hat(hat: dict | None) -> dict | None:
    return None if hat is None else {k: v for k, v in hat.items() if k not in _OWNER_HAT_HELD}


def agent_relation(rel: dict) -> dict:
    return {k: v for k, v in rel.items() if k not in ("notes", "source")}


def agent_channel(ch: dict) -> dict:
    out = {k: v for k, v in ch.items() if k != "purpose"}
    if "owner_hat" in out:
        out["owner_hat"] = agent_owner_hat(out["owner_hat"])
    return out


def agent_360(person_id: str, *, db=None) -> dict | None:
    """Agent360 = {level, person, relations, channels} (L1 = A: no profile words)."""
    from okuro.peer.channels import channel_list
    from okuro.peer.relations import relation_list

    db = _db(db)
    person = agent_person(person_id, db=db)
    if person is None:
        return None
    return {
        "level": "agent",
        "person": person,
        "relations": [agent_relation(r) for r in relation_list(person_id)],
        "channels": [agent_channel(c) for c in channel_list(person_id=person_id)],
    }


def agent_map(act_as: str | None = None, *, db=None) -> dict:
    """AgentMap: the RoleMap with AgentMapRow persons and AgentOwnerHat hats."""
    from okuro.peer.person360 import role_map

    db = _db(db)
    m = role_map(act_as=act_as)
    rows = {p["id"]: p for p in agent_people(db=db)}
    m["hats"] = [agent_owner_hat(h) for h in m["hats"]]
    m["persons"] = [
        {k: rows[p["id"]][k] for k in ("id", "display_name", "hats", "relation_type", "scope")}
        for p in m["persons"] if p["id"] in rows
    ]
    m["level"] = "agent"
    return m


def agent_why(why: list[str] | None) -> list[str]:
    """THE agent rule for a channel's why trace: the container line keeps the
    container and loses its reasons (built from profile values — "preference:
    audio (rank 1)"). agent_resolve and every translate envelope use it."""
    return [w.split(" — ", 1)[0] if w.startswith("container:") else w for w in why or []]


def agent_resolve(resolution: dict) -> dict:
    """AgentResolve: channel_resolve without the channel's purpose, the owner
    hat's notes, the modality reasons (built from profile values) or the
    profile counts (counts of values by origin are owner level)."""
    out = {k: v for k, v in resolution.items() if k != "profile"}
    out["channel"] = agent_channel(resolution["channel"])
    out["modality"] = {"container": (resolution.get("modality") or {}).get("container")}
    out["why"] = agent_why(resolution.get("why"))
    return out


def agent_company(company_id: str, *, db=None) -> dict | None:
    """AgentCompany = {company: the row without notes, members: active hats}."""
    db = _db(db)
    c = db.fetchone("SELECT * FROM companies WHERE id = ?", (company_id,))
    if not c:
        return None
    members = db.fetchall(
        """SELECT a.id, a.role, a.role_class, a.is_primary, a.person_id, p.display_name
           FROM affiliations a JOIN persons p ON p.id = a.person_id
           WHERE a.company_id = ? AND a.status = 'active' AND p.active = 1
           ORDER BY a.is_primary DESC, p.display_name""", (company_id,))
    return {"company": {k: v for k, v in dict(c).items() if k != "notes"},
            "members": [dict(m) for m in members]}


def agent_connections(person_id: str, *, db=None) -> list[dict]:
    db = _db(db)
    rows = db.fetchall(
        """SELECT cn.id, cn.connection_type, cn.company_id, c.name AS company_name
           FROM connections cn LEFT JOIN companies c ON c.id = cn.company_id
           WHERE cn.person_id = ? ORDER BY cn.created_at, cn.rowid""", (person_id,))
    return [{"id": r["id"], "connection_type": connection_type_enum(r["connection_type"]),
             "company_id": r["company_id"], "company_name": r["company_name"]} for r in rows]


def agent_engagements(person_id: str, *, db=None) -> list[dict]:
    db = _db(db)
    return [dict(r) for r in db.fetchall(
        """SELECT e.id, e.project_slug, e.affiliation_id, e.company_id,
                  a.role AS hat_role, c.name AS company_name, c.brand_id
           FROM engagements e
           LEFT JOIN affiliations a ON a.id = e.affiliation_id
           LEFT JOIN companies c ON c.id = e.company_id
           WHERE e.person_id = ? ORDER BY e.project_slug""", (person_id,))]


def known_company(name: str | None, *, db=None) -> dict | None:
    """The companies row this text names exactly (case-insensitive), or None.

    persons.organization is owner-level free text (D-B1-3): it stands in for
    a hat's company only when it IS a known company's name, never as prose."""
    text = (name or "").strip()
    if not text:
        return None
    row = _db(db).fetchone("SELECT id, name FROM companies WHERE LOWER(name) = LOWER(?) "
                           "AND active = 1", (text,))
    return dict(row) if row else None


def hat_phrase(hats: list[dict]) -> str:
    """"Role @ Company (+N hats)" for the primary/first active hat, or ""."""
    if not hats:
        return ""
    h = hats[0]
    head = " @ ".join(x for x in (h.get("role"), h.get("company_name")) if x)
    more = len(hats) - 1
    return head + (f" (+{more} hat{'s' if more != 1 else ''})" if more else "")


def agent_person_markdown(person_id: str, *, db=None) -> str | None:
    """person_get's markdown at the agent level, or None for no such person."""
    from okuro.peer.channels import channel_list
    from okuro.peer.relations import relation_list

    db = _db(db)
    p = agent_person(person_id, db=db)
    if p is None:
        return None
    lines = [f"# {p['display_name']}"]
    hats = p["hats"]
    if hats:
        h = hats[0]
        head = " — ".join(x for x in (h.get("role"), h.get("company_name")) if x)
        more = len(hats) - 1
        lines.append(f"**{head}**" + (f" (+{more} more hat{'s' if more != 1 else ''})"
                                      if more else ""))
    meta = [f"*Relation:* {p['relation_type'] or 'not set'}"]
    if p["connection_types"]:
        meta.append(f"connections: {', '.join(p['connection_types'])}")
    meta.append(f"scope: {p['scope']}")
    lines.append(" · ".join(meta))
    if hats:
        lines += ["", "## Hats (active)"]
        for h in hats:
            lines.append(f"- {h['role'] or '?'} @ {h['company_name'] or h['company_id']}"
                         + (f" ({h['role_class']})" if h["role_class"] else "")
                         + (" ★primary" if h["is_primary"] else "") + f" `{h['id']}`")
    rels = relation_list(person_id)
    if rels:
        lines += ["", "## Relations"]
        for r in rels:
            mine, other, other_label = (
                (r["label_a"], r["person_b"], r["label_b"]) if r["person_a"]["id"] == person_id
                else (r["label_b"], r["person_a"], r["label_a"]))
            lines.append(f"- {mine} ↔ {other['display_name']} ({other_label})"
                         + (" — past" if r["status"] == "past" else "") + f" `{r['id']}`")
    chans = channel_list(person_id=person_id)
    if chans:
        lines += ["", "## Channels"]
        for c in chans:
            lines.append(f"- {c['label']} — owner hat {c['owner_hat']['label']}, "
                         f"{c['purpose_kind']}"
                         + (" — archived" if c["status"] == "archived" else "") + f" `{c['id']}`")
    lines += ["", AGENT_FOOTER.format(id=p["id"])]
    return "\n".join(lines)


LENS_EMPTY = "- *No profile instructions yet — write with the universal defaults.*"
LENS_SPLIT = ("- *The members cannot share one text — no audience instructions; "
              "write per person.*")
LENS_REFUSED = ("Refused: this reader has a safety constraint no agent lens can honour — "
                "ask the owner before writing for them.")


def agent_lens(person_id: str | None = None, *, group_id: str | None = None,
               hat_id: str | None = None, surface: str = "agent lens") -> list[str]:
    """THE agent-level lens (review B-1): markdown bullet lines of v2 registry
    instruction text from the deck seam (profile_v2.reader_ops) for a person —
    on ``hat_id``'s lens when given — or a target group.

    Never a value, slider vector, confidence, source, writer or v1 projection
    text (R1-D8 = A, L1 = A); cognitive_profile_for_llm stays model-bound.
    Fails closed: an unhonourable constraint or an unreadable record gives
    one ``Refused:`` line, naming no constraint kind. A group that cannot share
    one text says so without the reason (the reason names values)."""
    from okuro.peer.profile_v2.reader_ops import REFUSALS, reader_ops

    try:
        ops = reader_ops(person_id, group_id=group_id, lens=hat_id or "all", surface=surface)
    except REFUSALS:
        return [LENS_REFUSED]
    lines = [o["instruction"] for o in ops["ops"]] + [f["instruction"] for f in ops["fixed"]]
    # Presentation: how to SHOW this reader things (sense, fidelity, decisions
    # as samples of the outcome). An agent can build visuals, so it gets them.
    lines += [p["instruction"] for p in ops.get("presentation") or []]
    if lines:
        return [f"- {line}" for line in lines]
    return [LENS_SPLIT if ops.get("escalate") else LENS_EMPTY]


def person_embed_text(db, person_id: str) -> str:
    """THE text a person is embedded as: display name + active hats. One
    definition — persons._embed_person and embed.repair both call it."""
    row = db.fetchone("SELECT display_name FROM persons WHERE id = ?", (person_id,))
    parts = [(row["display_name"] if row else "") or ""]
    for h in _active_hats(db, person_id):
        hat = " @ ".join(x for x in (h.get("role"), h.get("company_name")) if x)
        if hat:
            parts.append(hat)
    return " | ".join(p for p in parts if p)


def _tokens(text: str) -> list[str]:
    import re

    return [t for t in re.split(r"[^\w]+", (text or "").lower()) if t]


def match_people(query: str, limit: int = 3, *, db=None) -> list[tuple[dict, float]]:
    """Agent-level person match: display name, active hat roles and company
    names only — never notes, role prose, tags or organization (contract r2
    §2: "person_match matches on name/company only").

    Deterministic, not vector search: vec_persons rows written before this
    change embed notes, so ranking by them would stay a notes oracle until
    every person is re-embedded. Score = the share of query tokens found, an
    exact full-name hit first.
    """
    db = _db(db)
    q = (query or "").strip().lower()
    qt = _tokens(q)
    if not qt:
        return []
    scored: list[tuple[float, str, dict]] = []
    for p in agent_people(db=db):
        name = (p["display_name"] or "").lower()
        hay = set(_tokens(name))
        for h in p["hats"]:
            hay.update(_tokens(h.get("role") or ""))
            hay.update(_tokens(h.get("company_name") or ""))
            hay.update(_tokens(h.get("role_class") or ""))
        found = sum(1 for t in qt if t in hay)
        if not found:
            continue
        score = 1.0 if q == name else found / len(qt) * 0.99
        scored.append((score, name, p))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [(p, round(s, 2)) for s, _, p in scored[:max(1, int(limit))]]
