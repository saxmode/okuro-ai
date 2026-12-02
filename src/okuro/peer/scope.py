# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.scope — the ONE scope(person): professional · private ·
#   synthetic, derived at read; the ONE synthetic predicate; the render
#   hold-out policy over profile v2 origins (N1 = B, lifted for the owner's
#   own information 2026-11-21).
# index: Scope | PRIVATE_TYPES | is_synthetic | scope | scopes |
#   HOLD_OUT_UNNAMED | HOLD_OUT_NARROW | HOLD_OUT_BROAD | RENDER_HOLD_OUT | render_held_out |
#   held_out_for
# AGENT_HEADER_END -->
"""Who a person is to the owner, for the duties that follow from it.

SCOPE (contract r2 §2, r2/r3 L11). ``synthetic`` wins (a dry-run subject is
never a real reader); then ``private`` when ``persons.relation_type`` OR any
of the person's ``connections.connection_type`` is family, friend or partner
— an EXACT match, so ``business-partner`` stays professional; everything
else is ``professional``. Derived at read: a stored override arrives with the
phase-2 migration. Professional scope is the one with the duties (notice
clock, survey trigger, the render hold-out), so it is the default.

SYNTHETIC. One predicate over ``persons.tags`` in every stored shape (JSON
array, comma string, double-encoded array — person360.normalize_tags), so
a dry-run subject is recognised however its tags were written.

RENDER HOLD-OUT. Which origins of a PROFESSIONAL contact's data are stored
but held out of every render path is a set per scope (store.origin_of names
them); changing it is a change to ``RENDER_HOLD_OUT`` and nothing else. The
choke point that applies it is ``profile_v2.select.merged_rows``.

History: owner ruling N1 = B (2026-11-04) held out everything the person did
not author, pending a Swiss data-protection lawyer (NARROW below). Owner
decision 2026-11-21 lifted it for the OWNER'S OWN information — the survey
and interview about the person (``about``) and accepted file/notes imports
(``import``): "whatever I enter is fair", protected by the PII firewall,
which hands a model only registry instruction text, never a name or a raw
value. Only a writer nobody can name (``unknown``) stays held out. The
nFADP notice question (lawyer brief Q3) is open either way.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Literal, Mapping

Scope = Literal["professional", "private", "synthetic"]

PRIVATE_TYPES: frozenset[str] = frozenset({"family", "friend", "partner"})
SYNTHETIC_TAG = "synthetic"

# Candidate sets for professional persons. UNNAMED is the live one (owner
# decision 2026-11-21); NARROW and BROAD are the earlier, stricter candidates.
# NARROW holds out the survey about the person, an accepted file/notes import
# (its own origin, owner decision ed15516e — so the survey and imports are
# lifted independently when the lawyer answers) and any writer nobody can
# name; BROAD holds out everything the person did not author.
HOLD_OUT_NARROW: frozenset[str] = frozenset({"about", "import", "unknown"})
HOLD_OUT_BROAD: frozenset[str] = frozenset(
    {"about", "import", "owner", "agent", "migrated", "unknown"})

HOLD_OUT_UNNAMED: frozenset[str] = frozenset({"unknown"})

RENDER_HOLD_OUT: Mapping[str, frozenset[str]] = {
    "professional": HOLD_OUT_UNNAMED,
    "private": frozenset(),
    "synthetic": frozenset(),
}


def is_synthetic(tags_raw: Any) -> bool:
    """True when the person's tags carry ``synthetic``, in any stored shape."""
    from okuro.peer.person360 import normalize_tags

    return SYNTHETIC_TAG in normalize_tags(tags_raw)


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _derive(relation_type: Any, tags: Any, connection_types: Iterable[Any]) -> Scope:
    if is_synthetic(tags):
        return "synthetic"
    if _norm(relation_type) in PRIVATE_TYPES:
        return "private"
    if any(_norm(t) in PRIVATE_TYPES for t in connection_types):
        return "private"
    return "professional"


def scope(person_id: str, *, db=None) -> Scope:
    """The person's scope. LookupError when there is no such person."""
    from okuro.db import get_db

    db = db or get_db()
    row = db.fetchone("SELECT relation_type, tags FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise LookupError(f"Person not found: {person_id}")
    conns = [r["connection_type"] for r in db.fetchall(
        "SELECT connection_type FROM connections WHERE person_id = ?", (person_id,))]
    return _derive(row["relation_type"], row["tags"], conns)


def scopes(person_ids: Iterable[str] | None = None, *, db=None) -> dict[str, Scope]:
    """``{person_id: scope}`` for the given persons (every person when None),
    in two queries. An id with no row is left out."""
    from okuro.db import get_db

    db = db or get_db()
    wanted = None if person_ids is None else list(dict.fromkeys(person_ids))
    if wanted == []:
        return {}
    if wanted is None:
        rows = db.fetchall("SELECT id, relation_type, tags FROM persons")
        edges = db.fetchall("SELECT person_id, connection_type FROM connections")
    else:
        marks = ", ".join("?" for _ in wanted)
        rows = db.fetchall(
            f"SELECT id, relation_type, tags FROM persons WHERE id IN ({marks})", tuple(wanted))
        edges = db.fetchall(
            f"SELECT person_id, connection_type FROM connections WHERE person_id IN ({marks})",
            tuple(wanted))
    conns: dict[str, list[str]] = {}
    for r in edges:
        conns.setdefault(r["person_id"], []).append(r["connection_type"])
    return {r["id"]: _derive(r["relation_type"], r["tags"], conns.get(r["id"], ()))
            for r in rows}


def render_held_out(person_scope: str, origin: str) -> bool:
    """True when a value of ``origin`` about a person of ``person_scope`` must
    not reach a render. An unknown scope is treated as professional."""
    held = RENDER_HOLD_OUT.get(person_scope)
    if held is None:
        held = RENDER_HOLD_OUT["professional"]
    return origin in held


def held_out_for(person_id: str, *, db=None) -> Callable[[str, str | None], bool]:
    """``(source, writer) -> held out?`` for one person, the scope read once.

    FAIL CLOSED: when the scope cannot be read (no row, a broken DB), the
    person counts as professional — the scope with the hold-out.
    """
    from okuro.peer.profile_v2.store import origin_of

    try:
        person_scope: str = scope(person_id, db=db)
    except Exception:  # noqa: BLE001 — unreadable scope = the strictest one
        person_scope = "professional"
    return lambda source, writer: render_held_out(person_scope, origin_of(source, writer))


__all__ = [
    "HOLD_OUT_BROAD", "HOLD_OUT_NARROW", "HOLD_OUT_UNNAMED", "PRIVATE_TYPES", "RENDER_HOLD_OUT",
    "SYNTHETIC_TAG",
    "Scope", "held_out_for", "is_synthetic", "render_held_out", "scope", "scopes",
]
