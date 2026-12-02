# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: People API — list/get/add/update/delete/match/lens/translate + graph layout + role-preset catalog.
# index:
#   imports
#   router
#   models
#   def _require_localhost_pe
#   def _row_to_dict
#   def _fetch_person
#   SSE_FIELDS | def sse_frame | def people_events
#   def list_people
#   def get_person
#   def create_person
#   def update_person
#   def delete_person
#   def match_people
#   def person_lens_endpoint
#   def translate_for_person
#   def list_role_presets
#   def _layout_saved_at
#   def get_people_graph_layout
#   def put_people_graph_layout
# AGENT_HEADER_END -->
"""People API — thin HTTP wrapper over okuro.peer.persons + translate + the MAP layout.

Gives the web UI a surface that mirrors the MCP person tools:

- GET  /api/people                list of {id, display_name, ...}
- GET  /api/people/{id}           full record (JSON dict)
- POST /api/people                create (body = partial record, requires display_name)
- PUT  /api/people/{id}           update whole record (localhost-only)
- DELETE /api/people/{id}         soft-delete = set active=0 (localhost-only)
- POST /api/people/match          body {query, limit?} → [{id, display_name, ...}]
- POST /api/people/{id}/lens      body {context?}      → {markdown: str}
- POST /api/people/{id}/translate body {source, context?, provider?} → translation result + log_id
- GET  /api/people/presets        list of role-based starter presets from the roles table
- GET  /api/people/layout         {positions, groups, settings, saved_at} — stored arrangement
- PUT  /api/people/layout         replace the whole arrangement (localhost-only)

The on-disk schema uses JSON-text columns for ``communication``, ``cognitive``,
``contact`` and ``tags``. This router parses those on read and serialises them
on write, so the frontend never has to stringify them itself.

Mutating endpoints (POST/PUT/DELETE/translate) are localhost-only, matching the
pattern used by ``/api/keyring``, ``/api/cortex`` and ``/api/services``.

LEVELS (PEOPLE-NG G1). Every route declares one in
``people_owner.ROUTE_LEVELS`` and the router-wide ``level_gate`` enforces it:
reads are AGENT level (peer.agent_view) or OWNER level (403 without the owner
session); every write needs the owner session (N3).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from okuro.orchestrator.api.people_owner import level_gate, require_owner

logger = logging.getLogger("okuro.orchestrator.api.people")

router = APIRouter(prefix="/api/people", tags=["people"], dependencies=[Depends(level_gate)])


# ── Helpers ──────────────────────────────────────────────────────────


def _require_localhost_pe(request: Request) -> None:
    """Reuse main's loopback guard — same pattern as keyring/cortex/services."""
    from okuro.orchestrator.api.main import _require_loopback

    _require_loopback(request)


_JSON_COLS = ("communication", "cognitive", "contact", "tags")


def _row_to_dict(row: Any) -> dict:
    """Parse a persons row (sqlite Row / dict) to a plain JSON-ready dict."""
    person = dict(row)
    for col in _JSON_COLS:
        val = person.get(col)
        if isinstance(val, str):
            try:
                person[col] = json.loads(val)
            except (json.JSONDecodeError, TypeError):
                # Leave the raw string rather than crashing — frontend will show it.
                pass
    # Normalise booleanish active column to 0/1 int (SQLite already does this).
    if "active" in person and person["active"] is not None:
        person["active"] = int(person["active"])
    return person


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _fetch_person(person_id: str) -> dict:
    """Look up a person by id (exact). Returns parsed dict or raises 404."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise HTTPException(404, f"Person not found: {person_id}")
    return _row_to_dict(row)


# ── Models ───────────────────────────────────────────────────────────


class PersonIn(BaseModel):
    """Create / update payload. All fields optional except display_name on create."""

    display_name: Optional[str] = None
    organization: Optional[str] = None
    role: Optional[str] = None
    relation_to_user: Optional[str] = None
    relation_type: Optional[str] = None  # colleague|friend|family|professional|acquaintance|other
    communication: Optional[dict] = None
    cognitive: Optional[dict] = None
    contact: Optional[dict] = None
    notes: Optional[str] = None
    tags: Optional[list[str]] = None
    active: Optional[bool] = None


class MatchRequest(BaseModel):
    query: str
    limit: int = Field(default=5, ge=1, le=25)


class LensRequest(BaseModel):
    context: Optional[str] = None


class LensResponse(BaseModel):
    person_id: str
    markdown: str


class TranslateRequest(BaseModel):
    source: str = Field(..., description="Raw text the user wants translated.")
    context: Optional[str] = None
    provider: Optional[str] = None


class RemoveSourceRequest(BaseModel):
    source_type: str = Field(..., min_length=1)
    source_ref: Optional[str] = None


class QuestionnaireMintRequest(BaseModel):
    role_hint: Optional[str] = None
    expires_hours: int = Field(default=72, ge=1, le=720)
    # Structured (default) = the redesigned slider/swipe survey scored
    # deterministically. False = legacy free-text questions parsed by the LLM.
    structured: bool = True
    # The language the RECIPIENT will read. Chosen by the sender at mint
    # time and stored with the token: asking the recipient to pick would
    # defeat the point of profiling how they prefer to be communicated with.
    lang: str = "en"
    # Send in a translation nobody has reviewed, knowingly. Explicit and
    # per-call so it appears in the request next to the person it affects.
    allow_unreviewed: bool = False
    # Who the privacy notice names as asking and responsible for the
    # answers. Per survey; None means the owner (profile identity.name).
    sender: Optional[str] = None


class SlidersIn(BaseModel):
    """Mode-B input payload. Every axis is a 1–5 int.

    All fields optional so a partial save (single-slider drag) only
    overwrites the dragged axis. Missing axes preserve the stored value
    on the server side.
    """

    information_depth: Optional[int] = Field(default=None, ge=1, le=5)
    format: Optional[int] = Field(default=None, ge=1, le=5)
    decision_framing: Optional[int] = Field(default=None, ge=1, le=5)
    time_horizon: Optional[int] = Field(default=None, ge=1, le=5)
    risk_framing: Optional[int] = Field(default=None, ge=1, le=5)
    jargon: Optional[int] = Field(default=None, ge=1, le=5)
    lead_with: Optional[int] = Field(default=None, ge=1, le=5)
    pace: Optional[int] = Field(default=None, ge=1, le=5)


# ── Graph layout models ──────────────────────────────────────────────
#
# These mirror the client type `PeopleLayout` in
# web/frontend/src/lib/people-ng-owner-api.ts (MAP's People view, PEOPLE-PORT
# W4; the v1 graph-storage.ts it was written for is retired) FIELD FOR FIELD,
# camelCase included. The client PUTs exactly the object it holds and reads
# back exactly what it stores, so no mapping layer can drift. Position keys are
# BARE person ids — the v1 page's keys — so an arrangement stored by v1 returns.


class GraphPoint(BaseModel):
    x: float
    y: float


class GraphGroupIn(BaseModel):
    """Mirrors the client `Group` type.

    center/radius/geomVersion are optional because groups stored before
    geometry existed are migrated client-side on first read; the server
    must round-trip the absence rather than inventing values, or that
    backfill can never stamp them as done.
    """

    id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., max_length=200)
    memberIds: list[str] = Field(default_factory=list)
    center: Optional[GraphPoint] = None
    radius: Optional[float] = None
    geomVersion: Optional[int] = None


class GraphSettingsIn(BaseModel):
    """Graph-view preferences. Closed enum, mirroring CONNECTION_STYLES."""

    connectionStyle: Optional[
        Literal["straight", "bezier", "simple-bezier", "step", "arc"]
    ] = None


class GraphLayoutIn(BaseModel):
    """Whole-arrangement replacement payload.

    Every field is a COMPLETE collection, never a delta: the client only
    ever holds and writes the whole arrangement (MAP's People view sends it
    after a drag-stop or a circle change), so a partial merge would have no
    well-defined meaning.
    """

    positions: dict[str, GraphPoint] = Field(default_factory=dict)
    groups: list[GraphGroupIn] = Field(default_factory=list)
    settings: GraphSettingsIn = Field(default_factory=GraphSettingsIn)
    # The `revision` of the stored arrangement this document was edited from
    # (GET returns it). When the store moved since — an erase, a merge, an
    # agent's member add, another tab — the PUT is refused with 409
    # stale_layout instead of overwriting the newer state (W4 review B1/M2).
    # REQUIRED once a layout was saved (428 revision_required, W4 delta R1):
    # an optional precondition is a guard any old tab or script can skip.
    # Only a first-ever save, with nothing to be stale against, may omit it.
    baseRevision: Optional[str] = Field(default=None, max_length=64)


# ── Endpoints ────────────────────────────────────────────────────────
#
# NOTE on declaration order: FastAPI matches in file order. Static paths
# (`/layout`, `/presets`, `/match`) MUST appear before the `/{person_id}`
# parameterised routes so the static words don't get captured as an id.


@router.get("")
def list_people(include_inactive: bool = False) -> dict:
    """Every person at the AGENT level (G1): {level, people: AgentPerson[]}.

    The bearer is not an owner proof, so this read carries no owner-level
    field; the owner's list is GET /api/people-ng/owner/persons.
    """
    from okuro.peer.agent_view import agent_people

    return {"level": "agent", "people": agent_people(include_inactive=include_inactive)}


#: What one change-feed frame carries — the agent level (the route is
#: "agent" in ROUTE_LEVELS). Pinned by test_people_http_levels.py.
SSE_FIELDS: tuple[str, ...] = ("seq", "person_id", "kind", "origin", "ts")


def sse_frame(row: Any) -> str:
    """One persons_events row as an SSE frame, projected to SSE_FIELDS. The
    stored origin is a writer label (``claude-code:<session>``); the frame
    carries its CLASS (store.origin_of: owner · agent · self · … · unknown),
    never a session id (review n-6)."""
    from okuro.peer.profile_v2.store import origin_of

    data = {k: row[k] for k in SSE_FIELDS}
    data["origin"] = origin_of(None, row["origin"])
    return f"event: {row['kind']}\ndata: {json.dumps(data)}\n\n"


@router.get("/events")
async def people_events(request: Request, since: int | None = None):
    """SSE change-feed. Streams `added`/`updated`/`deleted` events as persons
    mutate — including writes from the separate stdio MCP process (agents).

    `since` replays from that seq; omit to receive only future events. Declared
    BEFORE the /{person_id} route so it is not shadowed as an id of "events".
    Unauthed, matching the other people read endpoints.
    """
    from okuro.peer.persons import persons_events_since, persons_latest_seq

    start = since if since is not None else await asyncio.to_thread(persons_latest_seq)

    async def gen():
        cursor = start
        yield ": connected\n\n"
        ticks = 0
        while True:
            if await request.is_disconnected():
                break
            rows = await asyncio.to_thread(persons_events_since, cursor)
            for r in rows:
                cursor = r["seq"]
                yield sse_frame(r)
            ticks += 1
            if ticks % 20 == 0:  # heartbeat ~ every 15s (20 * 0.75s)
                yield ": ping\n\n"
            await asyncio.sleep(0.75)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── Graph layout ─────────────────────────────────────────────────────
#
# The People-graph arrangement used to live only in browser localStorage,
# so every new browser or machine opened to the default layout. These two
# routes are its server-side home.
#
# GROUPS ARE target_groups (migration 110). A cluster drawn here is the same
# entity the prism generator and the handover recipient picker consume — draw
# a board group on the canvas and it is immediately available as an audience
# lens, with resolve_audience merging its members' cognitive profiles. Only the
# GEOMETRY is graph-private, in people_graph_group_geometry; a target group is
# on the canvas exactly when it has a row there. Contract:
#
#   GET  /api/people/layout  -> {positions, groups, settings, saved_at, revision}
#   PUT  /api/people/layout  <- {positions, groups, settings, baseRevision}
#                               (baseRevision may be omitted only on a first-ever save)
#
# `saved_at` is the hydration discriminator and the reason this is not a
# bare GET-returns-empty-dict. NULL means the server has NEVER been written.
# Non-NULL means the server's arrangement is the arrangement, even if a
# collection inside is empty — otherwise "the owner removed their last
# circle" would read identically to "never written". It is MAX(updated_at)
# over the three tables, and EVERY PUT stamps the `saved_at` settings row
# (SAVED_STAMP_KEY), so the derivation can never be spuriously NULL whatever
# the client sends (PEOPLE-PORT W4: it used to rely on the client always
# sending a connectionStyle, which MAP's People view does not).


#: The settings key every PUT stamps; never echoed back as a setting.
SAVED_STAMP_KEY = "saved_at"

#: The provenance mark of a circle the MAP made: written into
#: target_groups.notes when a PUT creates the audience (and by migration 110 for
#: the v1 graph's groups), never by any other writer. "Remove from the map"
#: deletes an audience only when it carries it (W4 review M1): an audience an
#: agent made, or a standard one, only loses its geometry. A mark edited away
#: errs on the safe side — the audience is kept.
MAP_CREATED_NOTE = "Drawn on the People graph"


def _members_derived(row: Any) -> bool:
    """THE map's rule for whose members it may write: an audience defined by
    a company or a role class takes its members from affiliations, so the map
    never writes them (the PUT skips them; GET flags them `membersDerived`,
    and the page refuses a membership drop on them — W4 review M3)."""
    return bool(row and (row["company_id"] or row["role_class"]))


class _ConnReader:
    """fetchall/fetchone over the raw connection a write transaction yields,
    so the stored document can be read inside the same transaction."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    def fetchall(self, sql: str, params: tuple = ()) -> list:
        return self.conn.execute(sql, params).fetchall()

    def fetchone(self, sql: str, params: tuple = ()) -> Any:
        return self.conn.execute(sql, params).fetchone()


def _layout_saved_at(db: Any) -> str | None:
    """Newest write across the three layout tables, or None if never written."""
    row = db.fetchone(
        "SELECT MAX(ts) AS saved_at FROM ("
        "  SELECT MAX(updated_at) AS ts FROM people_graph_positions"
        "  UNION ALL SELECT MAX(updated_at) FROM people_graph_group_geometry"
        "  UNION ALL SELECT MAX(updated_at) FROM people_graph_settings"
        ")"
    )
    return row["saved_at"] if row else None  # a dict or a sqlite3.Row (_ConnReader)


def _layout_doc(db: Any) -> dict:
    """The stored arrangement: {positions, groups, settings}. ``db`` is the
    database or a _ConnReader inside a write."""
    from okuro.peer.target_groups import _member_ids

    positions = {
        r["node_id"]: {"x": r["x"], "y": r["y"]}
        for r in db.fetchall("SELECT node_id, x, y FROM people_graph_positions")
    }

    # Only groups WITH a geometry row are on the graph. The seeded standard
    # templates (board, engineers, …) and any MCP-created audience are real
    # target_groups but have no place on the canvas, and must not appear here
    # as bubbles the user never drew.
    groups: list[dict] = []
    for r in db.fetchall(
        "SELECT g.id, g.name, g.company_id, g.role_class, "
        "       gm.center_x, gm.center_y, gm.radius, gm.geom_version "
        "FROM people_graph_group_geometry gm "
        "JOIN target_groups g ON g.id = gm.group_id "
        "WHERE g.active = 1 "
        "ORDER BY gm.sort_order, g.id"
    ):
        group: dict[str, Any] = {
            "id": r["id"],
            "name": r["name"],
            # Resolved membership, not the raw override rows: an audience
            # defined by company + role_class stores NO explicit members, so
            # reading target_group_members directly would draw a company
            # audience on the canvas as an empty circle. _member_ids is the
            # same resolution the prism generator and handover picker use —
            # affiliation-derived ∪ explicit — so the bubble shows the
            # audience the rest of okuro means by that name.
            "memberIds": _member_ids(db, r),
        }
        # Emit center/radius/geomVersion only when stored. Sending nulls
        # would make the client's `g.center && g.radius != null` geometry
        # check pass a shape it must actually treat as missing.
        if r["center_x"] is not None and r["center_y"] is not None:
            group["center"] = {"x": r["center_x"], "y": r["center_y"]}
        if r["radius"] is not None:
            group["radius"] = r["radius"]
        if r["geom_version"] is not None:
            group["geomVersion"] = r["geom_version"]
        if _members_derived(r):
            group["membersDerived"] = True
        groups.append(group)

    settings: dict[str, Any] = {}
    for r in db.fetchall("SELECT key, value FROM people_graph_settings"):
        if r["key"] == "connection_style":
            settings["connectionStyle"] = r["value"]
    return {"positions": positions, "groups": groups, "settings": settings}


def _layout_revision(doc: dict) -> str:
    """The identity of a stored arrangement: a hash of its positions and its
    circles (resolved members as a set). Computed from the STORE, so every
    writer moves it — an erase, a merge, an agent's member add — with no
    writer having to remember to bump a stamp (saved_at alone misses an MCP
    member add: no layout table is written)."""
    import hashlib

    canon = {
        "positions": doc["positions"],
        "groups": [{**g, "memberIds": sorted(g["memberIds"])} for g in doc["groups"]],
    }
    return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]


@router.get("/layout")
def get_people_graph_layout() -> dict:
    """Return the stored arrangement of MAP's People view, its ``revision``
    (send it back as ``baseRevision``) and ``saved_at``.

    OWNER level (people_owner.ROUTE_LEVELS): the circles are the owner's own
    grouping of people, so the locked view never reads it.
    """
    from okuro.db import get_db

    db = get_db()
    doc = _layout_doc(db)
    return {**doc, "saved_at": _layout_saved_at(db), "revision": _layout_revision(doc)}


@router.put("/layout")
def put_people_graph_layout(payload: GraphLayoutIn, request: Request) -> dict:
    """Replace the whole stored arrangement.

    Localhost-only, matching every other mutating route in this module.
    Reachable from other machines in practice because the SPA is served
    through the same-host Caddy reverse proxy, which connects to the
    backend over loopback (uvicorn runs with proxy_headers=False, so the
    guard sees the proxy's address, not the browser's). Hitting the
    backend port directly from a LAN address still 403s.

    One transaction. A STALE document never overwrites newer state (W4
    review B1/M2): ``baseRevision`` is required once a layout was saved (428
    revision_required) and refused when the store moved since (409
    stale_layout); the returned revision is read inside the same transaction
    (W4 delta R1/R2). Whatever is sent, a position is kept only for
    an ACTIVE person or a circle in the payload, so an erased or merged
    person's key cannot come back. Positions and settings are otherwise a
    straight whole-collection replace. Groups are NOT, because they are
    target_groups shared with the prism generator and the handover picker:
    the replace is scoped to groups the graph owns (those with a geometry
    row), and removal deletes the audience only when the map made it
    (MAP_CREATED_NOTE); any other leaves the canvas only.
    """
    _require_localhost_pe(request)

    from okuro.db import get_db

    db = get_db()

    # NOTE: use the yielded raw connection, never db.execute/db.executemany.
    # SQLiteDB.executemany opens its own `BEGIN IMMEDIATE` via write(), which
    # inside this block raises "cannot start a transaction within a transaction".
    with db.transaction() as conn:
        reader = _ConnReader(conn)
        current = _layout_revision(_layout_doc(reader))
        if payload.baseRevision is None:
            if _layout_saved_at(reader) is not None:
                raise HTTPException(428, {
                    "code": "revision_required", "revision": current,
                    "message": "Send the revision this map was read at (baseRevision).",
                })
        elif current != payload.baseRevision:
            raise HTTPException(409, {
                "code": "stale_layout", "revision": current,
                "message": "The map changed elsewhere since this page read it.",
            })

        active = {r["id"] for r in conn.execute("SELECT id FROM persons WHERE active = 1").fetchall()}
        circles = {g.id for g in payload.groups}
        kept = {k: p for k, p in payload.positions.items() if k in active or k in circles}
        conn.execute("DELETE FROM people_graph_positions")
        if kept:
            conn.executemany(
                "INSERT INTO people_graph_positions (node_id, x, y) VALUES (?, ?, ?)",
                [(k, p.x, p.y) for k, p in kept.items()],
            )

        # Groups are target_groups now, so "replace the collection" must be
        # scoped: delete ONLY groups the graph owns (those carrying a geometry
        # row). An unscoped DELETE would take the seeded standard templates and
        # every MCP-created audience with it — the client never sends those, so
        # they would read as "removed by the user" on the very first save.
        incoming = {g.id for g in payload.groups}
        graph_owned = {
            r["group_id"]
            for r in conn.execute(
                "SELECT group_id FROM people_graph_group_geometry"
            ).fetchall()
        }
        for gone in graph_owned - incoming:
            # Removing a bubble always takes it off the canvas, but it deletes
            # the AUDIENCE only when the map made it (MAP_CREATED_NOTE) and it
            # is still nothing more than the bubble: kind='custom', no company,
            # no role_class. An agent's audience, a standard template or a
            # company audience survives with its members and merely leaves the
            # graph (W4 review M1).
            conn.execute(
                "DELETE FROM people_graph_group_geometry WHERE group_id = ?", (gone,)
            )
            conn.execute(
                "DELETE FROM target_groups WHERE id = ? AND kind = 'custom' "
                "  AND company_id IS NULL AND role_class IS NULL AND notes = ?",
                (gone, MAP_CREATED_NOTE),
            )

        for i, g in enumerate(payload.groups):
            # A new id is an audience the MAP makes: kind='custom' with
            # company_id/role_class NULL (peer/target_groups.py::_member_ids
            # resolves that as "explicit members only") and the provenance mark.
            # Name is the only field the graph owns on an existing audience, so
            # placing one on the canvas cannot strip its semantics or its mark.
            conn.execute(
                "INSERT INTO target_groups (id, name, kind, notes) "
                "VALUES (?, ?, 'custom', ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "  name = excluded.name, updated_at = datetime('now')",
                (g.id, g.name, MAP_CREATED_NOTE),
            )

            # Membership is a full replace per group — but ONLY for a group the
            # graph fully owns. An audience defined by company_id/role_class
            # derives its members from affiliations, and the client just echoes
            # back the RESOLVED list it was shown; writing that back as explicit
            # override rows would freeze a living membership, so a board member
            # who later leaves would linger forever as a manual override.
            # For those, membership stays server-derived and the canvas owns
            # only the name and the geometry.
            owned = conn.execute(
                "SELECT company_id, role_class FROM target_groups WHERE id = ?",
                (g.id,),
            ).fetchone()

            if not _members_derived(owned):
                # Filtered against persons because target_group_members.person_id
                # is a FK — a stale id from a browser that has not seen a
                # deletion yet must not 500 the whole save.
                conn.execute(
                    "DELETE FROM target_group_members WHERE group_id = ?", (g.id,)
                )
                for pid in dict.fromkeys(g.memberIds):
                    conn.execute(
                        "INSERT OR IGNORE INTO target_group_members "
                        "(id, group_id, person_id) "
                        "SELECT 'tgm_' || lower(hex(randomblob(6))), ?, id "
                        "  FROM persons WHERE id = ?",
                        (g.id, pid),
                    )

            conn.execute(
                "INSERT INTO people_graph_group_geometry "
                "(group_id, center_x, center_y, radius, geom_version, sort_order) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(group_id) DO UPDATE SET "
                "  center_x = excluded.center_x, center_y = excluded.center_y, "
                "  radius = excluded.radius, geom_version = excluded.geom_version, "
                "  sort_order = excluded.sort_order, updated_at = datetime('now')",
                (
                    g.id,
                    g.center.x if g.center else None,
                    g.center.y if g.center else None,
                    g.radius,
                    g.geomVersion,
                    i,
                ),
            )

        # The write's own stamp, on EVERY PUT: saved_at never depends on what
        # the client sends (an emptied arrangement without a style still
        # reads as written).
        conn.execute(
            "INSERT INTO people_graph_settings (key, value) VALUES (?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = datetime('now')",
            (SAVED_STAMP_KEY,),
        )

        # Upsert rather than replace: unknown keys written by a NEWER
        # frontend must survive a save from an OLDER one still running in
        # another tab, which would otherwise silently drop them.
        if payload.settings.connectionStyle is not None:
            conn.execute(
                "INSERT INTO people_graph_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = datetime('now')",
                ("connection_style", payload.settings.connectionStyle),
            )

        # Read back INSIDE the transaction (W4 delta R2): a writer landing
        # after the commit must not be folded into the revision the page then
        # trusts as its base.
        saved_at = _layout_saved_at(reader)
        revision = _layout_revision(_layout_doc(reader))

    return {
        "ok": True,
        "positions": len(kept),
        "groups": len(payload.groups),
        "saved_at": saved_at,
        "revision": revision,
    }


@router.get("/role-defaults")
def get_role_default_sliders(role: Optional[str] = None) -> dict:
    """Return the slider seed for a generic role label.

    Used by the Add Person flow + the SlidersPanel "reset to default"
    button. Role is matched case-insensitively against
    ``ROLE_DEFAULT_SLIDERS`` and common aliases (``CEO`` → ``ceo``,
    ``Software Engineer`` → ``engineer``). Unknown roles fall back to
    the neutral default vector.
    """
    from okuro.peer.cognitive_profile import role_default_sliders

    return {
        "role": role or "default",
        "sliders": role_default_sliders(role),
    }


@router.get("/slider-meta")
def get_slider_meta() -> dict:
    """Return the canonical slider metadata for UI rendering.

    Body shape: {sliders: [{key, left_label, right_label}, ...]} in the
    canonical order. Frontend reads this once and renders the panel
    deterministically — no labels hardcoded in TS.

    Includes the prohibited axes on purpose: the panel is a write path
    (cognitive_profile.PROHIBITED_AXIS_WRITE_PATHS), never a reader.
    """
    from okuro.peer.cognitive_profile import SLIDER_NAMES, SLIDER_LABELS

    return {
        "sliders": [
            {
                "key": k,
                "left_label": SLIDER_LABELS[k][0],
                "right_label": SLIDER_LABELS[k][1],
            }
            for k in SLIDER_NAMES
        ],
    }


@router.put("/{person_id}/sliders")
def update_person_sliders(person_id: str, payload: SlidersIn, request: Request) -> dict:
    """Patch the slider vector on persons.cognitive.sliders.

    Partial: omitted axes preserve their stored value. New axes overwrite.
    Returns the full cognitive dict after the merge so the client can
    refresh its local state without a follow-up GET.
    """
    _require_localhost_pe(request)

    from okuro.db import get_db
    from okuro.peer.persons import person_update_sliders

    # Delegate to the single source of truth so the HTTP path stamps per-axis
    # provenance (source=user, confidence=1.0) — the owner's statement;
    # otherwise UI slider clicks would never confirm a role-seeded prior. The
    # MCP path differs on purpose: an agent's value is stamped at the T0 cap
    # (source=agent) and never replaces a stronger statement.
    incoming = payload.model_dump(exclude_none=True)
    # PA3.3: name the surface, so a People-page click and an agent write are
    # told apart in the ledger.
    # The owner session's writer: only it writes an owner statement (D-B1-1).
    result = person_update_sliders(person_id, writer=require_owner(request).writer, **incoming)
    if isinstance(result, str) and result.startswith("Person not found"):
        raise HTTPException(404, f"Person not found: {person_id}")

    # Return the full cognitive dict (sliders + provenance) so the client can
    # refresh local state without a follow-up GET.
    db = get_db()
    row = db.fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    cog_raw = row["cognitive"] if row else "{}"
    if isinstance(cog_raw, str) and cog_raw:
        try:
            cog = json.loads(cog_raw)
        except json.JSONDecodeError:
            cog = {}
    else:
        cog = cog_raw or {}
    return {"person_id": person_id, "cognitive": cog}


@router.get("/presets")
def list_role_presets() -> dict:
    """Expose role-based starter presets for the Add Person dialog.

    Body shape: {presets: [{role_id, label, domain, description}, ...]}.
    Full preset bodies are fetched via GET /presets/{role_id}.
    """
    from okuro.peer.presets import list_preset_roles

    return {"presets": list_preset_roles()}


@router.get("/presets/{role_id}")
def get_role_preset(role_id: str) -> dict:
    """Full preset body for a role_id (communication + cognitive + hints)."""
    from okuro.peer.presets import resolve_preset

    hit = resolve_preset(role_id)
    if not hit:
        raise HTTPException(404, f"No preset for role: {role_id}")
    return hit


@router.get("/{person_id}")
def get_person(person_id: str) -> dict:
    """One person at the AGENT level (G1); the owner's record is
    GET /api/people-ng/owner/persons/{id}."""
    from okuro.peer.agent_view import agent_person

    person = agent_person(person_id)
    if person is None:
        raise HTTPException(404, f"Person not found: {person_id}")
    return person


@router.post("", status_code=201)
def create_person(payload: PersonIn, request: Request) -> dict:
    """Create a new person. ``display_name`` is required."""
    _require_localhost_pe(request)
    if not payload.display_name or not payload.display_name.strip():
        raise HTTPException(400, "display_name is required")

    from okuro.peer.persons import PersonExists, person_add

    pid = _slugify(payload.display_name)
    # person_add is insert-only: its INSERT refuses a taken id, so there is
    # no read-then-write window here.
    try:
        person_add(
            display_name=payload.display_name,
            organization=payload.organization,
            role=payload.role,
            relation_to_user=payload.relation_to_user,
            relation_type=payload.relation_type or "professional",
            communication=payload.communication or {},
            cognitive=payload.cognitive or {},
            contact=payload.contact or {},
            notes=payload.notes,
            tags=payload.tags or [],
            person_id=pid,
            origin=require_owner(request).writer,
        )
    except PersonExists as exc:
        raise HTTPException(
            409, f"A person with id '{pid}' already exists — use PUT to update."
            if exc.active else
            f"A person with id '{pid}' exists but is inactive (removed or merged)."
        ) from None
    except ValueError as exc:     # a value outside its closed set (review n-5)
        raise HTTPException(400, str(exc)) from None
    return _fetch_person(pid)


@router.put("/{person_id}")
def update_person(person_id: str, payload: PersonIn, request: Request) -> dict:
    """Full update — replaces all provided fields. Omitted fields are preserved."""
    _require_localhost_pe(request)

    from okuro.peer.persons import person_set_fields

    # The data layer writes the row (class fix): one transaction with the
    # owner-field rule, a history row per changed column and the event.
    fields = {k: v for k, v in payload.model_dump().items()
              if k in ("display_name", "organization", "role", "relation_to_user",
                       "relation_type", "notes", "communication", "cognitive", "contact",
                       "tags", "active") and v is not None}
    if "active" in fields:
        fields["active"] = 1 if fields["active"] else 0
    try:
        person_set_fields(person_id, fields, origin=require_owner(request).writer)
    except LookupError:
        raise HTTPException(404, f"Person not found: {person_id}") from None
    except ValueError as exc:
        raise HTTPException(getattr(exc, "status_code", 400),
                            getattr(exc, "detail", None) or str(exc)) from None
    return _fetch_person(person_id)


@router.delete("/{person_id}", status_code=204, response_model=None)
def delete_person(person_id: str, request: Request, hard: bool = False) -> JSONResponse | None:
    """Delete a person. Default is soft-delete (active=0, 204); ``?hard=true``
    erases the person and every row about them (peer.persons.person_erase) and
    answers 200 with the receipt the owner's Erase shows — no name, only
    whether the erased name could be blocked (review fe879606 m5)."""
    _require_localhost_pe(request)

    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise HTTPException(404, f"Person not found: {person_id}")

    if hard:
        # Complete erasure: every row about the person in every table, not
        # just the persons row (see peer.persons.person_erase).
        from okuro.peer.persons import person_erase

        counts = person_erase(person_id)
        return JSONResponse({"erased": True,
                             "name_block_skipped": bool(counts.get("name_block_skipped"))})
    from okuro.peer.persons import person_set_fields

    person_set_fields(person_id, {"active": 0}, origin=require_owner(request).writer, event="deleted")
    return None


@router.post("/match")
def match_people(req: MatchRequest) -> dict:
    """Match by name, active hat role or company — the agent level (G1).
    Same rule as MCP person_match (agent_view.match_people): never over
    notes, persona prose, tags or organization."""
    from okuro.peer.agent_view import match_people as _match

    return {"level": "agent",
            "matches": [{**p, "similarity": score} for p, score in _match(req.query,
                                                                         limit=req.limit)]}


@router.post("/{person_id}/lens", response_model=LensResponse)
def person_lens_endpoint(person_id: str, req: LensRequest) -> LensResponse:
    """Generate communication guidance (markdown) for a person.

    Purely deterministic today — assembles profile fields into a prompt
    fragment. No LLM call, so ``bridge_invoke`` brokenness does not affect us.
    """
    from okuro.peer.persons import person_lens
    from okuro.peer.profile_v2.reader_ops import ReaderRefused

    try:
        markdown = person_lens(person_id, context=req.context)
    except ReaderRefused as exc:  # a name that matches more than one person
        raise HTTPException(409, {"code": "ambiguous_person", "message": str(exc)}) from exc
    if markdown.startswith("Person not found"):
        raise HTTPException(404, markdown)
    return LensResponse(person_id=person_id, markdown=markdown)


# ── Translate ────────────────────────────────────────────────────────


@router.post("/{person_id}/translate")
def translate_for_person(
    person_id: str, req: TranslateRequest, request: Request
) -> dict:
    """Rewrite `source` for the recipient, log the attempt, return the result.

    Localhost-only — translation hits the LLM bridge (cost + outbound CLI).
    Always logs a row to translation_log, even on failure, so edge stats
    on the graph reflect attempts.
    """
    _require_localhost_pe(request)
    if not req.source or not req.source.strip():
        raise HTTPException(400, "source is empty")

    from okuro.peer.translate import person_translate

    result = person_translate(
        person_id=person_id,
        source=req.source,
        context=req.context,
        provider=req.provider,
    )
    if result.get("error") and (result.get("error") or "").startswith("Person not found"):
        raise HTTPException(404, result["error"])
    return result


# ── Profile enrichment — provenance ─────────────────────────────────
# POST /{person_id}/sources (the v1 file drop) is RETIRED (PEOPLE-PORT W2b,
# owner decision 87f6c559): it wrote a cloud model's reading straight into the
# v1 columns under the owner's name, past the render hold-out, with a
# caller-chosen source type (R2 D1-D4). A first-person import is
# POST /api/people-ng/owner/persons/{id}/imports — local model, proposals only.
# GET and DELETE stay: the owner's per-person source list and its remove.


@router.get("/{person_id}/sources")
def list_person_sources(person_id: str, applied_only: bool = True) -> dict:
    """List provenance rows for a person — powers the chip row in the UI."""
    _fetch_person(person_id)
    from okuro.peer.sources import list_sources

    return {"sources": list_sources(person_id, applied_only=applied_only)}


@router.get("/{person_id}/source-groups")
def list_person_source_groups(person_id: str) -> dict:
    """Grouped provenance — one entry per uploaded file / preset / survey.

    Powers the removable source list in the Enrich panel.
    """
    _fetch_person(person_id)
    from okuro.peer.sources import list_source_groups

    return {"groups": list_source_groups(person_id)}


@router.delete("/{person_id}/sources")
def remove_person_source(
    person_id: str, payload: RemoveSourceRequest, request: Request
) -> dict:
    """Remove one source group and revert the fields it set.

    Deletes every row for (source_type, source_ref) and rebuilds each affected
    field from the remaining applied sources (latest wins; orphaned fields are
    cleared). Owner session (the change is recorded under its writer).
    """
    _require_localhost_pe(request)
    _fetch_person(person_id)
    from okuro.peer.sources import ImportPurged, remove_source

    try:
        result = remove_source(person_id, payload.source_type, payload.source_ref,
                               writer=require_owner(request).writer)
    except ImportPurged as exc:
        raise HTTPException(410, exc.detail) from exc
    if (result["removed_rows"] == 0 and not result.get("values_cleared")
            and not result.get("values_restored")):
        raise HTTPException(404, "No matching source to remove")
    return result


@router.post("/{person_id}/sources/{source_id}/apply")
def apply_person_source_proposal(person_id: str, source_id: str, request: Request) -> dict:
    """The owner applies one PROPOSED source row (an agent's person_source_add).

    Localhost-only, like every owner write here. The gates re-run
    (peer.sources.apply_source_proposal); there is no agent path to this.
    """
    _require_localhost_pe(request)
    _fetch_person(person_id)
    from okuro.peer.sources import apply_source_proposal

    try:
        return apply_source_proposal(person_id, source_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(getattr(exc, "status_code", 400), str(exc)) from None


# ── Questionnaires — mint only here; public consume lives in api/questionnaires.py ─


def _legacy_freetext_questions(hints: list[str]) -> list[dict]:
    """Baseline free-text questions + role hints (legacy, LLM-parsed path)."""
    questions: list[dict] = [
        {
            "id": "greeting_preference",
            "prompt": "How should I address you in messages? (e.g. 'Hi Alex' vs 'Dear Ms. Morgan')",
        },
        {
            "id": "preferred_channel",
            "prompt": "When I have something for you, where should it land? (email, Slack, SMS, etc.)",
        },
        {
            "id": "length_tolerance",
            "prompt": "When you open a message, how long are you willing to read before you bail?",
        },
        {
            "id": "worst_habit",
            "prompt": "What communication habit of mine do you find hardest to work with?",
        },
    ]
    for i, hint in enumerate(hints):
        questions.append({"id": f"role_hint_{i}", "prompt": hint})
    return questions


def _require_notice_sendable(person_id: str | None) -> None:
    """The v1 survey's notice waits for the lawyer like the self-form's
    (lead ruling D-B2-2): no link or file for a real person (409)."""
    from okuro.peer.notices import NoticePaused, require_sendable

    try:
        require_sendable("survey_v1", person_id)
    except NoticePaused as exc:
        raise HTTPException(409, exc.detail) from None


@router.post("/{person_id}/questionnaires")
def mint_questionnaire(
    person_id: str, payload: QuestionnaireMintRequest, request: Request
) -> dict:
    """Mint a signed magic-link token + question set for self-report.

    Localhost-only (the mint). The token's consume endpoint is public —
    see api/questionnaires.py. Questions come from the role preset's
    ``questionnaire_hints`` plus a small set of role-agnostic baseline
    questions so the recipient always has something to fill in.
    """
    _require_localhost_pe(request)
    person = _fetch_person(person_id)
    _require_notice_sendable(person_id)

    import secrets
    import uuid
    from datetime import datetime, timedelta
    from okuro.db import get_db
    from okuro.peer.presets import resolve_preset
    # Imported HERE: since ad86afc66 this line sat in get_role_preset, so
    # every mint raised NameError before a link could exist.
    from okuro.peer.survey_guard import UnreviewedLanguage, require_deliverable_language

    role_q = (payload.role_hint or person.get("role") or "").strip()
    hit = resolve_preset(role_q) if role_q else None
    hints: list[str] = []
    preset_key: str | None = None
    if hit:
        preset = hit.get("person_preset") or {}
        hints = list(preset.get("questionnaire_hints") or [])
        preset_key = hit.get("role_id")

    # Structured questionnaires carry NO free-text questions — the recipient
    # form renders survey_form() and the answers are scored deterministically.
    # Empty ``questions`` is the discriminator the consume endpoint reads.
    if payload.structured:
        questions: list[dict] = []
    else:
        questions = _legacy_freetext_questions(hints)

    token = secrets.token_urlsafe(32)
    qid = uuid.uuid4().hex[:12]
    expires_at = (
        datetime.utcnow() + timedelta(hours=int(payload.expires_hours))
    ).strftime("%Y-%m-%d %H:%M:%S")

    # Guard at CREATION, exactly as the offline path does. Once a link is in
    # an inbox it is too late to reconsider the translation.
    try:
        lang = require_deliverable_language(
            payload.lang, allow_unreviewed=payload.allow_unreviewed,
            context="mint_token",
        )
    except UnreviewedLanguage as exc:
        raise HTTPException(409, str(exc)) from None
    # The notice must say who is asking, so a survey without a sender is
    # refused here, before the link exists.
    from okuro.peer.survey_intake import resolve_sender

    try:
        sender = resolve_sender(payload.sender)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    db = get_db()
    db.execute(
        """INSERT INTO person_questionnaires (
               id, person_id, token, preset_key, questions, status,
               expires_at, lang, sender
           ) VALUES (?, ?, ?, ?, ?, 'sent', ?, ?, ?)""",
        (qid, person_id, token, preset_key, json.dumps(questions), expires_at,
         lang, sender),
    )
    db.conn.commit()

    share_url = f"/q/{token}"
    return {
        "id": qid,
        "token": token,
        "share_url": share_url,
        "expires_at": expires_at,
        "question_count": len(questions),
        "preset_key": preset_key,
    }


@router.get("/{person_id}/questionnaires")
def list_questionnaires(person_id: str, request: Request) -> dict:
    """Localhost-only: this person's surveys and how long each one took.

    The reader half of migration 125. P3.1's acceptance is a duration, so
    ``answered_at - started_at`` has to be reachable from the running system
    and not only from a test — otherwise ``started_at`` is a stamp nothing
    consumes. ``completion_seconds`` is None when either end is missing;
    ``sent_at`` is never substituted for a missing ``started_at`` (see
    peer.persons.questionnaire_timings).

    Returns no token and no responses — this is the timing view, not a way
    to read what the recipient said.
    """
    from okuro.peer.persons import questionnaire_timings

    _require_localhost_pe(request)
    _fetch_person(person_id)
    rows = [
        {k: v for k, v in r.items() if k != "token"}
        for r in questionnaire_timings(person_id)
    ]
    # P3.1's numbers are about the v1 survey: a self-form fill is listed
    # (``instrument``) but never counted as the slowest survey.
    measured = [r["completion_seconds"] for r in rows
                if r["completion_seconds"] and r.get("instrument") == "survey"]
    return {
        "person_id": person_id,
        "questionnaires": rows,
        "measured_count": len(measured),
        "slowest_seconds": max(measured) if measured else None,
    }


# ── Offline survey — universal delivery (no cloud, no exposure) ────────


@router.get("/{person_id}/survey.html")
def download_offline_survey(
    person_id: str,
    request: Request,
    lang: str = "en",
    allow_unreviewed: bool = False,
    sender: Optional[str] = None,
):
    """Localhost-only: download a self-contained offline survey HTML.

    The user emails/hands this file to the recipient, who fills it in any
    browser (no network) and gets a {person_id, survey} JSON back to import
    via POST /{person_id}/survey-import. Scored by the same deterministic
    scorer as the online path.
    """
    from fastapi.responses import HTMLResponse
    from okuro.peer.offline_survey import build_offline_survey_html
    from okuro.peer.survey import survey_form

    from okuro.peer.survey_guard import UnreviewedLanguage, require_deliverable_language

    _require_localhost_pe(request)
    person = _fetch_person(person_id)
    _require_notice_sendable(person_id)
    # Refuse at CREATION, never at consumption: a link already in someone's
    # inbox must not break because of a decision the sender made.
    try:
        lang = require_deliverable_language(
            lang, allow_unreviewed=allow_unreviewed, context="offline_html",
        )
    except UnreviewedLanguage as exc:
        raise HTTPException(409, str(exc)) from None
    html = build_offline_survey_html(
        survey_form(lang),
        person={
            "id": person_id,
            "display_name": person.get("display_name") or person_id,
            "role": person.get("role"),
        },
        sender=_survey_sender(sender),
    )
    return HTMLResponse(
        content=html,
        headers={
            "Content-Disposition": f'attachment; filename="okuro-survey-{person_id}-{lang}.html"'
        },
    )


def _survey_sender(sender: Optional[str]) -> str:
    """The notice's sender for a survey being generated, or a 400."""
    from okuro.peer.survey_intake import resolve_sender

    try:
        return resolve_sender(sender)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _survey_consent(raw: Any) -> dict:
    """The file's consent record, or a 400 — no agreement, no import."""
    from okuro.peer.survey_i18n import KNOWN_NOTICE_VERSIONS
    from okuro.peer.survey_intake import ConsentMissing, require_consent

    try:
        return require_consent(raw, known=KNOWN_NOTICE_VERSIONS)
    except ConsentMissing as exc:
        raise HTTPException(400, str(exc)) from None


class SurveyImportRequest(BaseModel):
    survey: dict[str, Any] = Field(default_factory=dict)
    # Agreement to the privacy notice, and the respondent's own start and
    # finish stamps (ISO 8601). See peer.survey_intake.
    consent: Optional[dict[str, Any]] = None
    started_at: Optional[str] = None
    answered_at: Optional[str] = None


@router.post("/{person_id}/survey-import")
def import_offline_survey(
    person_id: str, payload: SurveyImportRequest, request: Request
) -> dict:
    """Localhost-only: apply an offline-filled survey JSON to this person.

    Mirrors the online structured path (POST /api/q/{token}) but for the file
    the recipient sent back. ``person_id`` comes from the URL — the user picks
    who; any person_id embedded in the file is ignored (trust the chooser).
    Refused without the respondent's consent record.
    """
    from okuro.orchestrator.api.questionnaires import _apply_survey, _sanitize_survey
    from okuro.peer.survey_intake import fill_times, record_offline_intake

    _require_localhost_pe(request)
    _fetch_person(person_id)  # 404 if missing
    consent = _survey_consent(payload.consent)
    survey = _sanitize_survey(payload.survey)
    if not survey:
        raise HTTPException(400, "empty survey payload")
    started_at, answered_at = fill_times(payload.started_at, payload.answered_at)
    # The consent record lands before the profile does, never after it.
    record_offline_intake(
        person_id, consent=consent, started_at=started_at,
        answered_at=answered_at, survey=survey,
    )
    applied = _apply_survey(person_id, "offline-import", survey)
    return {
        "ok": True,
        "fields_updated": applied.get("fields_changed") or [],
        "measured_axes": applied.get("measured_axes") or [],
        "over_claim_flags": applied.get("over_claim_flags", 0),
    }


# ── Offline blind check (P3.4 / A2.1) — same transport as the survey ────


class BlindCheckGenerateRequest(BaseModel):
    # Real messages to rewrite, one pair each: n x testable axes are needed.
    messages: list[str] = Field(default_factory=list)
    sender: Optional[str] = None
    lang: str = "en"
    allow_unreviewed: bool = False
    seed: Optional[int] = None
    provider: Optional[str] = None


def _blind_check_protocol():
    """The pinned pre-registration as the owner ratified it, or a 409."""
    from okuro.measure.proofs import _protocol

    try:
        return _protocol()
    except (LookupError, ValueError) as exc:  # ProtocolNotRatified is a ValueError
        raise HTTPException(409, str(exc)) from None


@router.post("/{person_id}/blind-check.html")
def download_blind_check(
    person_id: str, payload: BlindCheckGenerateRequest, request: Request
):
    """Localhost-only: generate a blind-check run and download it as one HTML file.

    Builds the pairs through the bridge (two rewrites per pair), stores the
    run with its answer key, and returns a self-contained page that shows
    the survey's privacy notice and then one unlabelled pair per screen. The
    respondent's returned JSON is imported via POST /blind-check/import.
    Refused for anyone the owner has not approved, unless tagged synthetic.
    """
    from fastapi.responses import HTMLResponse
    from okuro.peer.blind_check_i18n import blind_check_copy, require_blind_check_language
    from okuro.peer.blind_check_offline import (
        BlindCheckRefused,
        GenerationFailed,
        SubjectNotApproved,
        build_blind_check_html,
        generate_run,
    )
    from okuro.peer.cognitive_profile import UnsupportedConstraintError
    from okuro.peer.survey_guard import UnreviewedLanguage

    _require_localhost_pe(request)
    person = _fetch_person(person_id)
    try:
        lang = require_blind_check_language(payload.lang, allow_unreviewed=payload.allow_unreviewed)
    except UnreviewedLanguage as exc:
        raise HTTPException(409, str(exc)) from None
    sender = _survey_sender(payload.sender)
    protocol = _blind_check_protocol()
    try:
        run = generate_run(person_id, payload.messages, protocol, sender=sender, lang=lang,
                           seed=payload.seed, provider=payload.provider)
    except SubjectNotApproved as exc:
        raise HTTPException(403, str(exc)) from None
    except UnsupportedConstraintError as exc:
        raise HTTPException(409, str(exc)) from None
    except BlindCheckRefused as exc:
        raise HTTPException(400, str(exc)) from None
    except GenerationFailed as exc:
        raise HTTPException(502, str(exc)) from None
    html = build_blind_check_html(
        run, blind_check_copy(lang), sender=sender,
        display_name=person.get("display_name") or person_id,
    )
    return HTMLResponse(
        content=html,
        headers={
            "Content-Disposition": f'attachment; filename="okuro-blind-check-{run["id"]}-{lang}.html"',
            "X-Blind-Check-Run": run["id"],
        },
    )


class BlindCheckImportRequest(BaseModel):
    run_id: str = ""
    choices: dict[str, Any] = Field(default_factory=dict)
    consent: Optional[dict[str, Any]] = None
    started_at: Optional[str] = None
    answered_at: Optional[str] = None


@router.post("/blind-check/import")
def import_blind_check(payload: BlindCheckImportRequest, request: Request) -> dict:
    """Localhost-only: import a returned blind-check file — once.

    The person comes from the stored run, never from the file. Refused
    without consent (400), for an unknown run (404), a second import (409),
    choices that do not match the run's pairs one to one or a count other
    than n per axis (400), a profile that moved since generation (409), or
    a subject no longer approved (403).
    """
    from okuro.peer.blind_check import ProtocolNotRatified
    from okuro.peer.blind_check_offline import (
        BlindCheckRefused,
        ChoicesRefused,
        ProfileChanged,
        RunClosed,
        SubjectNotApproved,
        UnknownRun,
        import_run,
    )
    from okuro.peer.survey_intake import ConsentMissing

    _require_localhost_pe(request)
    protocol = _blind_check_protocol()
    try:
        res = import_run(payload.model_dump(), protocol)
    except ConsentMissing as exc:
        raise HTTPException(400, str(exc)) from None
    except UnknownRun as exc:
        raise HTTPException(404, str(exc)) from None
    except SubjectNotApproved as exc:
        raise HTTPException(403, str(exc)) from None
    except ChoicesRefused as exc:
        raise HTTPException(400, str(exc)) from None
    except (RunClosed, ProfileChanged, ProtocolNotRatified, BlindCheckRefused) as exc:
        raise HTTPException(409, str(exc)) from None
    return {
        "ok": True,
        "run_id": res["run_id"],
        "person_id": res["person_id"],
        "subject": res["subject"],
        "outcomes": {
            axis: {"agreed": o["agreed"], "tier": o["tier"], "confidence": o["confidence"],
                   "value": o["value"], "agreements": o["verdict"]["agreements"],
                   "n": o["verdict"]["n"]}
            for axis, o in res["outcomes"].items()
        },
        "untestable": res["untestable"],
    }


# ── Blank self-identify survey (one file -> many recipients -> create on import) ──


@router.get("/survey/languages")
def list_survey_languages(request: Request) -> dict:
    """What a language picker needs, including which translations are checked.

    ``reviewed`` travels so the UI can warn BEFORE the download is attempted
    rather than the user meeting a 409 after choosing.
    """
    from okuro.peer.survey_i18n import language_choices

    _require_localhost_pe(request)
    return {"languages": language_choices()}


@router.get("/offline/blank.html")
def download_blank_offline_survey(
    request: Request, lang: str = "en", allow_unreviewed: bool = False,
    sender: Optional[str] = None,
):
    """Localhost-only: download a BLANK self-identifying offline survey.

    Send the SAME file to many people. Each enters their own name/role/email,
    fills the survey, and returns a {identity, survey} JSON. Importing it
    CREATES the person and applies the profile in one step (POST /offline/import).

    Takes ``lang`` and the review guard like every other survey exit. This is
    the endpoint the People page's download button calls, so it is the one a
    real send is most likely to go through — it was the LAST of the three
    offline exits to get either, and English-only by omission is not a
    decision anybody made.
    """
    from fastapi.responses import HTMLResponse
    from okuro.peer.offline_survey import build_offline_survey_html
    from okuro.peer.survey import survey_form
    from okuro.peer.survey_guard import UnreviewedLanguage, require_deliverable_language

    _require_localhost_pe(request)
    _require_notice_sendable(None)          # a blank file has no dry-run person
    try:
        lang = require_deliverable_language(
            lang, allow_unreviewed=allow_unreviewed, context="offline_blank",
        )
    except UnreviewedLanguage as exc:
        raise HTTPException(409, str(exc)) from None
    html = build_offline_survey_html(
        survey_form(lang), person=None, sender=_survey_sender(sender),
    )
    return HTMLResponse(
        content=html,
        headers={
            "Content-Disposition": f'attachment; filename="okuro-survey-{lang}.html"'
        },
    )


class OfflineImportRequest(BaseModel):
    identity: dict[str, Any] = Field(default_factory=dict)
    survey: dict[str, Any] = Field(default_factory=dict)
    consent: Optional[dict[str, Any]] = None
    started_at: Optional[str] = None
    answered_at: Optional[str] = None


@router.post("/offline/import")
def import_self_identified_survey(
    payload: OfflineImportRequest, request: Request
) -> dict:
    """Localhost-only: create or re-profile a person from a self-identified survey.

    Identity is resolved WITHOUT ever overwriting someone by name:

    * an email that matches an active person's contact email re-profiles
      that person — the only proof of identity a blank form can carry;
    * anything else creates a NEW person. When the name's id is already
      taken (two people with the same name), the new person gets the next free
      suffixed id, the tag ``possible-duplicate`` and a note naming the
      existing id, for review — person_merge if it is the same person.

    The rule is peer.survey_intake.resolve_blank_identity, shared with the
    self-form's blank import. Refused without the respondent's consent record.
    """
    from okuro.db import get_db
    from okuro.orchestrator.api.questionnaires import _apply_survey, _sanitize_survey
    from okuro.peer.survey_intake import (
        BlankIdentityTaken,
        create_blank_person,
        fill_times,
        record_offline_intake,
        resolve_blank_identity,
    )

    _require_localhost_pe(request)
    consent = _survey_consent(payload.consent)
    identity = payload.identity or {}
    name = str(identity.get("display_name") or "").strip()
    if not name:
        raise HTTPException(400, "identity.display_name required")
    survey = _sanitize_survey(payload.survey)
    if not survey:
        raise HTTPException(400, "empty survey payload")
    email = str(identity.get("email") or "").strip()[:200]
    started_at, answered_at = fill_times(payload.started_at, payload.answered_at)

    who = resolve_blank_identity(get_db(), name, email)
    pid = who["person_id"]
    matched_by = "email" if who["match"] == "email" else None
    duplicate_of: str | None = who["duplicate_of"]
    if not matched_by:
        # v2 identity uses profession/function (no separate "role"); contact optional.
        role = (str(identity.get("profession") or "").strip()
                or str(identity.get("function") or "").strip() or None)
        contact: dict[str, str] = {}
        for key in ("email", "linkedin"):
            if str(identity.get(key) or "").strip():
                contact[key] = str(identity[key]).strip()[:200]
        try:
            create_blank_person(who, name, source="a blank survey", role=role, contact=contact)
        except BlankIdentityTaken as exc:
            raise HTTPException(409, str(exc)) from None
    record_offline_intake(
        pid, consent=consent, started_at=started_at,
        answered_at=answered_at, survey=survey,
    )
    applied = _apply_survey(pid, "offline-import", survey)
    return {
        "ok": True,
        "person_id": pid,
        "display_name": name,
        "created": matched_by is None,
        "matched_by": matched_by,
        "possible_duplicate_of": duplicate_of,
        "fields_updated": applied.get("fields_changed") or [],
        "measured_axes": applied.get("measured_axes") or [],
        "over_claim_flags": applied.get("over_claim_flags", 0),
    }
