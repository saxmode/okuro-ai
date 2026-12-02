# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO FLOWS (okuro-studio v2 S1-a) — the node graph beside Make kept
#          on the server (table studio_flows, migration 248), one row per flow,
#          with optimistic concurrency: every write names the version it read
#          and bumps it; a writer holding an older version is refused with the
#          stored flow attached (FlowConflict), never last-writer-wins. Every
#          call reads isolation.scoped_db(), so a flow made inside an isolation
#          lives in that isolation's store and never in okuro.db. The doc is
#          kept as the page wrote it ({nodes, edges, positions?}; B1's
#          {v: 1, nodes, edges} included) — checked for types and size only,
#          node kinds never interpreted; the Studio page's v2 doc ({v: 2, nodes,
#          wires}, Studio S1) is checked against its one shape (media/studio_doc,
#          types only). Delete is soft (deleted_at) and takes
#          what the flow owns with it — its runs and their takes, never the Made
#          items they name — in the same transaction (delete_in / cascade); a
#          flow with a run still going is refused (RUN_OPEN), never deleted under it.
#          A doc with no nodes never replaces a flow that has nodes unless the
#          writer says so (allow_empty) — a page's load/switch race can send an
#          empty canvas with the RIGHT version, which OCC alone lets through
#          (okuro-flow lost graphs to exactly this, 2026-06).
#          A FILM'S FLOW (Film plan A2: doc.from_film = {id, name}, set only by the
#          film planner, media/studio_film_plan) is written and deleted only by
#          that planner (``film=``): any other write is refused (FlowConflict
#          FILM_OWNED, HTTP 409 film_owned) in the same statement — never
#          accepted and then silently overwritten by the next plan. A doc from
#          anyone else never carries the marker (it is dropped), so a copy or
#          an import is a free flow.
# index:
#   MAX_NAME / MAX_DOC_BYTES / UNTITLED / IMPORTED / VERSION_CONFLICT / EMPTY_OVER_POPULATED /
#     FILM_OWNED (FlowConflict.reason = the HTTP 409's `code`) · FILM_KEY / film_of
#   class FlowError (422) / class FlowConflict (409, .current, .reason)
#   def check_doc                 (types + size cap -> the JSON text stored)
#   def list_flows / get / create / update / cascade / delete_in / delete / import_flow
#   def read / in_normal / copy  (inside an isolation normal okuro's flows are
#       listed and opened read-only — ``from_scope: "normal"``, ``read_only`` —
#       never run or written there; copy makes one the scope's own, a new id)
# AGENT_HEADER_END -->
"""Studio flows: the Studio graph, stored per scope, written by version."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

MAX_NAME = 120
#: The most one flow's doc may hold, as UTF-8 JSON. A B1 flow of a few dozen
#: nodes is a few KB; this only stops a runaway page or a pasted blob.
MAX_DOC_BYTES = 1_000_000
UNTITLED = "Untitled flow"
IMPORTED = "Imported flow"
#: The B1 browser doc version an import reads (web/frontend/src/lib/studio-graph.ts StudioDoc.v).
B1_VERSION = 1
#: FlowConflict.reason: the flow moved on past the writer's version.
VERSION_CONFLICT = "version_conflict"
#: FlowConflict.reason: a doc with no nodes over a flow that has nodes, without allow_empty.
EMPTY_OVER_POPULATED = "empty_over_populated"
#: FlowConflict.reason: the flow is a film's (made by its planner): only the planner writes it.
FILM_OWNED = "film_owned"
#: The doc key that marks a film's flow: ``{id, name}`` of the film (Film plan A2).
FILM_KEY = "from_film"
#: FlowConflict.reason: the flow has a run still going — it is stopped first,
#: never deleted under a run whose Make jobs are on the graphics card.
RUN_OPEN = "run_open"
#: A run that is still going (studio_runs.OPEN_RUN — not imported: that module
#: imports this one).
_OPEN_RUN = ("waiting", "running", "parked")


class FlowError(ValueError):
    """A flow the store will not keep (wrong types, too large), in plain words."""


class FlowConflict(Exception):
    """A write the store refused for the flow's sake. ``reason`` =
    :data:`VERSION_CONFLICT` (the flow moved on since the writer read it) or
    :data:`EMPTY_OVER_POPULATED` (an empty canvas over a flow with nodes,
    without ``allow_empty``). ``current`` = the stored flow ``{id, name,
    version, doc, created_at, updated_at}``, so the page can reconcile instead
    of overwriting."""

    def __init__(self, current: dict, reason: str = VERSION_CONFLICT):
        super().__init__(
            f"the flow has {len(current['doc'].get('nodes') or [])} nodes; an empty doc "
            f"replaces them only with allow_empty" if reason == EMPTY_OVER_POPULATED else
            "the flow is made from a film; it is changed in Shots" if reason == FILM_OWNED else
            "the flow has a run still going; stop it first" if reason == RUN_OPEN else
            f"the flow is at version {current['version']} now, "
            f"not the version this change was made on")
        self.current = current
        self.reason = reason


def _db(db: Any = None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name(name: Optional[str], default: str) -> str:
    return " ".join(str(name or "").split())[:MAX_NAME] or default


def check_doc(doc: Any) -> str:
    """The JSON text stored for ``doc``, or :class:`FlowError`. Checks types
    only — an object with a list of ``nodes`` (each an object with a text
    ``id``), a list of ``edges`` (each an object), ``positions`` an object when
    given — and the size cap. Every other key and every node field is kept as
    sent."""
    if not isinstance(doc, dict):
        raise FlowError("a flow is a JSON object with a list of nodes and a list of edges")
    from okuro.media import studio_doc

    if studio_doc.is_v2(doc):
        # the Studio page's ONE shape (Studio S1 §1): nodes and wires, types checked
        try:
            studio_doc.check(doc)
        except ValueError as exc:
            raise FlowError(str(exc)) from None
    else:
        nodes, edges = doc.get("nodes"), doc.get("edges")
        if not isinstance(nodes, list) or not isinstance(edges, list):
            raise FlowError("a flow needs a list of nodes and a list of edges")
        for i, node in enumerate(nodes):
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
                raise FlowError(f"node {i} needs a text id")
        for i, edge in enumerate(edges):
            if not isinstance(edge, dict):
                raise FlowError(f"edge {i} is not an object")
    if doc.get("positions") is not None and not isinstance(doc["positions"], dict):
        raise FlowError("positions must be an object (node id -> position)")
    try:
        text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise FlowError(f"the flow is not plain JSON ({exc})") from None
    size = len(text.encode("utf-8"))
    if size > MAX_DOC_BYTES:
        raise FlowError(f"the flow holds {size} bytes; a flow may hold at most {MAX_DOC_BYTES}")
    return text


def film_of(doc: Any) -> Optional[dict]:
    """The film a flow is made from (``doc.from_film``: ``{id, name}``), or None."""
    f = doc.get(FILM_KEY) if isinstance(doc, dict) else None
    if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not f["id"]:
        return None
    return {"id": f["id"], "name": f.get("name") if isinstance(f.get("name"), str) else None}


def _marked(doc: dict, film: Optional[dict]) -> dict:
    """``doc`` with the film marker of ``film`` (the planner's), else none:
    only the film planner ever writes a film's flow."""
    out = {k: v for k, v in doc.items() if k != FILM_KEY}
    if film is not None:
        out[FILM_KEY] = {"id": str(film["id"]), "name": film.get("name")}
    return out


def _film_id(film: Optional[dict]) -> Optional[str]:
    return str(film["id"]) if film else None


def _flow(row) -> dict:
    out = dict(row)
    out["doc"] = json.loads(out["doc"])
    return out


_LIST = ("SELECT id, name, version, updated_at, created_at, json_extract(doc, '$.from_film.id') AS from_film "
         "FROM studio_flows WHERE deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC, id")


def _from_normal(row: dict) -> dict:
    from okuro.extensions.isolation import FROM_NORMAL

    return {**row, "from_scope": FROM_NORMAL, "read_only": True}


def list_flows(*, db: Any = None) -> list[dict]:
    """The live flows ``[{id, name, version, updated_at, from_film?}]``, the most
    recently changed first (``from_film``: the id of the film a flow is made
    from). Inside an isolation normal okuro's flows come too (read
    through, never written there): each with ``from_scope: "normal"`` and
    ``read_only: true`` — opened read-only, made the scope's own by
    :func:`copy`."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    rows = [dict(r) for r in d.fetchall(_LIST)]
    normal = normal_store(d)
    if normal is not None:
        rows += [_from_normal(dict(r)) for r in normal.fetchall(_LIST)]
        rows.sort(key=lambda r: r["id"])
        rows.sort(key=lambda r: (str(r["updated_at"] or ""), str(r["created_at"] or "")), reverse=True)
    for r in rows:
        r.pop("created_at", None)
        if not r.get(FILM_KEY):
            r.pop(FILM_KEY, None)              # a film's flow says whose: ``from_film`` = its id
    return rows


def get(flow_id: str, *, db: Any = None) -> Optional[dict]:
    """``{id, name, version, doc, created_at, updated_at}``, or None (no such
    flow here, or deleted). The scope's OWN flows only: what runs and is
    written (:func:`read` is the page's read through)."""
    row = _db(db).fetchone(
        "SELECT id, name, version, doc, created_at, updated_at FROM studio_flows "
        "WHERE id = ? AND deleted_at IS NULL", (str(flow_id),))
    return _flow(row) if row else None


def read(flow_id: str, *, db: Any = None) -> Optional[dict]:
    """The flow as the page opens it: the scope's own (:func:`get`), else —
    inside an isolation — normal okuro's, marked ``from_scope: "normal"``,
    ``read_only: true`` (never run or written there: copy it first). None
    when neither holds a live one."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    own = get(flow_id, db=d)
    if own is not None:
        return own
    normal = normal_store(d)
    theirs = get(flow_id, db=normal) if normal is not None else None
    return _from_normal(theirs) if theirs is not None else None


def in_normal(flow_id: str, *, db: Any = None) -> bool:
    """Inside an isolation: does normal okuro keep this live flow (and the
    scope not)? A write naming it is refused (isolation.ReadOnlyNormal)."""
    from okuro.extensions.isolation import normal_store

    d = _db(db)
    normal = normal_store(d)
    return normal is not None and get(flow_id, db=d) is None and get(flow_id, db=normal) is not None


def copy(flow_id: str, name: Optional[str] = None, *, db: Any = None) -> Optional[dict]:
    """A NEW flow of the running scope at version 1 with the doc of
    ``flow_id`` as :func:`read` gives it — inside an isolation, normal okuro's
    flow made the scope's own ("Copy into this mode"); the original is never
    written, and the copy has its own id (never the same row adopted).
    ``{id, name, version, updated_at}``; None when there is no such flow."""
    src = read(flow_id, db=db)
    if src is None:
        return None
    return create(name if name is not None else src["name"], src["doc"], db=db)


def create(name: Optional[str] = None, doc: Any = None, *, db: Any = None,
           default_name: str = UNTITLED, film: Optional[dict] = None) -> dict:
    """A new flow at version 1 (``doc`` None = an empty graph) ->
    ``{id, name, version, updated_at}``. ``film`` ({id, name}: only the film
    planner passes it) makes it that film's flow; any other doc's film marker
    is dropped."""
    doc = {"nodes": [], "edges": []} if doc is None else doc
    check_doc(doc)
    text = check_doc(_marked(doc, film))
    fid, now, clean = str(uuid.uuid4()), _now(), _name(name, default_name)
    _db(db).execute(
        "INSERT INTO studio_flows (id, name, doc, version, created_at, updated_at) "
        "VALUES (?, ?, ?, 1, ?, ?)", (fid, clean, text, now, now))
    return {"id": fid, "name": clean, "version": 1, "updated_at": now}


def update(flow_id: str, doc: Any, version: int, *, name: Optional[str] = None,
           allow_empty: bool = False, db: Any = None, film: Optional[dict] = None
           ) -> Optional[dict]:
    """Replace the flow's doc (and its name, when given) if it is still at
    ``version`` — one compare-and-swap statement, so two writers holding the
    same version cannot both win. A doc with no nodes over a flow that has
    nodes is refused unless ``allow_empty`` — checked in the same statement,
    so no write can slip between the check and the swap.
    ``{id, name, version, updated_at}`` with the bumped version; None when
    there is no such live flow here; :class:`FlowConflict` (``reason``
    :data:`VERSION_CONFLICT` or :data:`EMPTY_OVER_POPULATED`) when refused.
    A film's flow is written only with its ``film`` (the film planner):
    anyone else gets :data:`FILM_OWNED`, checked in the same statement."""
    check_doc(doc)
    text = check_doc(_marked(doc, film))
    if isinstance(version, bool) or not isinstance(version, int):
        raise FlowError("version must be the whole number the flow was read at")
    db = _db(db)
    now = _now()
    new_name = None if name is None else _name(name, UNTITLED)
    empty = not doc["nodes"]
    may_empty = 1 if (allow_empty or not empty) else 0
    cur = db.execute(
        "UPDATE studio_flows SET doc = ?, name = COALESCE(?, name), version = version + 1, "
        "updated_at = ? WHERE id = ? AND version = ? AND deleted_at IS NULL "
        "AND (? = 1 OR COALESCE(json_array_length(doc, '$.nodes'), 0) = 0) "
        "AND json_extract(doc, '$.from_film.id') IS ?",
        (text, new_name, now, str(flow_id), version, may_empty, _film_id(film)))
    if int(getattr(cur, "rowcount", 0) or 0) == 1:
        row = db.fetchone("SELECT name FROM studio_flows WHERE id = ?", (str(flow_id),))
        return {"id": str(flow_id), "name": row["name"] if row else new_name,
                "version": version + 1, "updated_at": now}
    current = get(flow_id, db=db)
    if current is None:
        return None
    if (film_of(current["doc"]) or {}).get("id") != _film_id(film):
        raise FlowConflict(current, FILM_OWNED)
    if current["version"] == version and not may_empty:
        raise FlowConflict(current, EMPTY_OVER_POPULATED)
    raise FlowConflict(current, VERSION_CONFLICT)


def cascade(conn, flow_id: str) -> tuple[int, int]:
    """Delete what a flow OWNS that is not a Made item — its runs and every
    take of them (a step take, a take Replace adopted) — inside the caller's
    transaction (``conn``). The Made items the takes name are never touched.
    ``(runs, takes)`` deleted."""
    takes = conn.execute("DELETE FROM studio_takes WHERE flow_id = ?", (str(flow_id),)).rowcount
    runs = conn.execute("DELETE FROM studio_flow_runs WHERE flow_id = ?", (str(flow_id),)).rowcount
    return int(runs or 0), int(takes or 0)


def delete_in(conn, flow_id: str, film: Optional[dict] = None) -> Optional[str]:
    """THE flow delete, inside the caller's transaction: soft-delete the live
    flow and :func:`cascade` its runs and takes — one transaction, so a flow
    never goes while what it owns stays. None when it went; else why not:
    :data:`RUN_OPEN` (a run is still going), ``"missing"`` (no such live flow,
    or a film's flow asked by someone else — the caller tells which)."""
    live = conn.execute("SELECT 1 FROM studio_flows WHERE id = ? AND deleted_at IS NULL "
                        "AND json_extract(doc, '$.from_film.id') IS ?",
                        (str(flow_id), _film_id(film))).fetchone()
    if not live:
        return "missing"
    marks = ",".join("?" * len(_OPEN_RUN))
    if conn.execute(f"SELECT 1 FROM studio_flow_runs WHERE flow_id = ? AND state IN ({marks}) "
                    "LIMIT 1", (str(flow_id), *_OPEN_RUN)).fetchone():
        return RUN_OPEN
    conn.execute("UPDATE studio_flows SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                 (_now(), str(flow_id)))
    cascade(conn, flow_id)
    return None


def delete(flow_id: str, *, db: Any = None, film: Optional[dict] = None) -> bool:
    """Soft-delete a live flow (``deleted_at`` set; list and get no longer
    show it) and delete its runs and takes with it, in one transaction
    (:func:`delete_in`; never the Made items they name). False when there is
    no such live flow here. A film's flow goes only with its ``film`` (the
    planner): anyone else gets FlowConflict :data:`FILM_OWNED`. A flow with a
    run still going gets FlowConflict :data:`RUN_OPEN`: stop the run first."""
    d = _db(db)
    with d.write() as conn:
        why = delete_in(conn, flow_id, film)
    if why is None:
        return True
    current = get(flow_id, db=d)
    if why == RUN_OPEN and current is not None:
        raise FlowConflict(current, RUN_OPEN)
    if current is not None and (film_of(current["doc"]) or {}).get("id") != _film_id(film):
        raise FlowConflict(current, FILM_OWNED)
    return False


def import_flow(doc: Any, name: Optional[str] = None, *, db: Any = None) -> dict:
    """A B1 browser flow (localStorage ``okuro.studio.v1.<scope>``) as a new
    server flow, kept verbatim -> ``{id, name, version, updated_at}``. A doc
    that names a B1 version other than :data:`B1_VERSION` is refused; a doc
    with no ``v`` is taken as the server shape. Not idempotent: each call
    makes a new flow, so the page clears a scope's key once it is imported."""
    # the version first: an import reads a B1 browser flow only (a v2 doc is the
    # page's own, saved — never imported)
    if isinstance(doc, dict) and "v" in doc and doc["v"] != B1_VERSION:
        raise FlowError(f"this flow was written as version {doc['v']!r}; "
                        f"okuro imports version {B1_VERSION}")
    check_doc(doc)                      # an import always carries a doc
    return create(name, doc, db=db, default_name=IMPORTED)


__all__ = ["B1_VERSION", "EMPTY_OVER_POPULATED", "FILM_KEY", "FILM_OWNED", "RUN_OPEN", "FlowConflict",
           "FlowError", "IMPORTED", "film_of",
           "MAX_DOC_BYTES", "MAX_NAME", "UNTITLED", "VERSION_CONFLICT", "check_doc", "copy", "create",
           "cascade", "delete", "delete_in", "get", "import_flow", "in_normal", "list_flows", "read",
           "update"]
