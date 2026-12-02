# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro-flow <-> linked-artifact SYNC POINT — what a flow and its
#   report looked like when they last agreed, whether either has moved past it
#   (with a what-changed summary), recording a new one, and telling open
#   canvases on the flow change feed when a linked artifact changes.
# index: flow_snapshot | artifact_snapshot | newest_version | broken_anchors
#   | AnchorsBroken | record | status | mark_synced | on_flow_saved
#   | notify_artifact_changed | diff_flow | diff_report
# AGENT_HEADER_END -->
"""Sync points between a flow and the artifacts it links.

THE CONTRACT (table ``flow_artifact_sync``, migration 264)::

    (flow_id, artifact_id) -> flow_rev, flow_fp, flow_snapshot,
                              artifact_version, artifact_hash, artifact_snapshot,
                              synced_at, synced_by

* Recorded when a link is made (``on_flow_saved``), the first time a pair
  linked before this existed is looked at (``first-seen``), and after a
  reconcile (``mark_synced`` — the ``flow_designer_sync`` tool, action
  ``mark``).
* A side has CHANGED when its semantic fingerprint differs from the sync
  point: the flow's node titles/subs/tags/bodies/section anchors and edges (a
  move or a re-measure is not a change); the report's newest version (an
  artifact is immutable — editing one writes a successor) and its body hash.
* ``status`` answers per linked artifact ``in-sync | flow-changed |
  report-changed | both | anchors-broken`` plus the summary (nodes
  added/removed/edited, sections added/removed/edited) and ``anchors_broken``:
  the nodes whose section is not a heading of the report's NEWEST version —
  the version a reconcile points them at. A pair that otherwise agrees but has
  such a node is ``anchors-broken``, never ``in-sync``.
* ``mark`` REFUSES (``AnchorsBroken``) while any node it would carry along
  points at a heading the newest version no longer has: re-pointing the id
  alone made a dangling anchor and called the pair in step (2026-11-12, a
  renamed "## 6." section).
* An artifact change reaches an open /flow on the SAME live channel as flow
  saves: a ``kind='artifact'`` row in ``flow_designer_events`` for every flow
  that links the old version (``notify_artifact_changed``).

Decoration only: nothing here edits a flow or a report on its own except
``mark_synced`` re-pointing a link at the newest version of its artifact,
which is what a reconcile asked for.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from okuro.flow_designer.links import anchor_fragment, parse_blocks, parse_headings, split_anchor

logger = logging.getLogger("okuro.flow_designer.sync")

_NODE_FIELDS = ("title", "sub", "tag", "body", "cat")


def _fp(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ---------------------------------------------------------------------------
# snapshots
# ---------------------------------------------------------------------------
def _walk_nodes(nodes: list) -> list[dict]:
    out = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        out.append(n)
        members = (n.get("data") or {}).get("members")
        if isinstance(members, list):
            out.extend(_walk_nodes(members))
    return out


def flow_snapshot(graph: dict | None) -> dict:
    """The flow's meaning: per node its words and its section, plus the edges.
    Positions, sizes, colours, icons and screenshots are not meaning here."""
    graph = graph or {}
    nodes: dict[str, dict] = {}
    for n in _walk_nodes(graph.get("nodes") or []):
        d = n.get("data") or {}
        row = {k: str(d[k]) for k in _NODE_FIELDS if d.get(k) not in (None, "")}
        frag = anchor_fragment(d.get("anchor"))
        if frag:
            row["section"] = frag  # slug[/block]: a relink to a newer version is not an edit
        nodes[str(n.get("id"))] = row
    edges = sorted(
        f"{e.get('source')}>{e.get('target')}:{((e.get('data') or {}).get('label') or '')}"
        for e in graph.get("edges") or [] if isinstance(e, dict)
    )
    return {"nodes": nodes, "edges": edges}


def artifact_snapshot(body: str | None) -> dict:
    """``{slug: {text, level, hash}}`` — each heading and the hash of the text
    under it (to the next heading); ``_intro`` for text before the first."""
    lines = (body or "").splitlines()
    heads = parse_headings(body, with_lines=True)
    out: dict[str, dict] = {}
    starts = [h["line"] for h in heads]
    intro = "\n".join(lines[: starts[0] if starts else len(lines)]).strip()
    if intro:
        out["_intro"] = {"text": "(before the first heading)", "level": 0, "hash": _fp(intro)}
    for i, h in enumerate(heads):
        end = starts[i + 1] if i + 1 < len(starts) else len(lines)
        text = "\n".join(lines[h["line"] + 1:end]).strip()
        out[h["slug"]] = {"text": h["text"], "level": h["level"], "hash": _fp(text)}
    return out


def newest_version(artifact_id: str) -> str:
    """The newest artifact in the supersede chain (itself when none)."""
    from okuro.sense.artifacts import artifact_successor

    return artifact_successor(artifact_id) or artifact_id


_SECTION_NO = re.compile(r"^(\d+[a-z]?)-")


def _doc(version: str, cache: dict) -> tuple[list[dict], list[dict]]:
    if version not in cache:
        from okuro.sense.artifacts import artifact_get

        body = (artifact_get(version) or {}).get("body")
        cache[version] = (parse_headings(body), parse_blocks(body))
    return cache[version]


def broken_anchors(graph: dict | None, artifact_id: str | None = None) -> list[dict]:
    """Nodes whose anchor names a section — or a block (row / item / paragraph)
    — the NEWEST version of its artifact does not have (``artifact_id``: only
    that artifact's chain). Each: ``{node_id, title, anchor, slug, block,
    artifact_id, suggest}``. ``suggest``, never a guess between two:

    * a gone heading: the one heading with the same section number
      ("6-open-decisions…" -> "6-decisions-…");
    * a gone block: the same key elsewhere in the document (the row moved),
      else the block's own section (anchor the node to the section).
    """
    cache: dict = {}
    newest: dict[str, str] = {}
    want = newest_version(artifact_id) if artifact_id else None
    out = []
    for n in _walk_nodes((graph or {}).get("nodes") or []):
        d = n.get("data") or {}
        parts = split_anchor(d.get("anchor"))
        if not parts:
            continue
        pinned, slug, block = parts
        if pinned not in newest:
            newest[pinned] = newest_version(pinned)
        version = newest[pinned]
        if want and version != want:
            continue
        heads, blocks = _doc(version, cache)
        head = next((h for h in heads if h["slug"] == slug), None)
        if head and (not block or any(b["ref"] == f"{slug}/{block}" for b in blocks)):
            continue
        suggest = None
        if not head:
            m = _SECTION_NO.match(slug)
            same = [h for h in heads if m and h["slug"].startswith(m.group(1) + "-")]
            if len(same) == 1:
                suggest = {"slug": same[0]["slug"], "text": same[0]["text"]}
                if block:  # the block may have moved along with its renamed heading
                    moved = [b for b in blocks if b["slug"] == same[0]["slug"] and b["ref"].endswith("/" + block)]
                    if len(moved) == 1:
                        suggest = {"slug": moved[0]["ref"], "text": f"{same[0]['text']} › {moved[0]['text']}"}
        else:
            kind_key = block
            moved = [b for b in blocks if b["ref"].split("/", 1)[1] == kind_key]
            suggest = ({"slug": moved[0]["ref"], "text": f"{moved[0]['text']}"} if len(moved) == 1
                       else {"slug": slug, "text": head["text"]})
        out.append({
            "node_id": str(n.get("id")), "title": str(d.get("title") or ""), "anchor": d["anchor"],
            "slug": slug + (f"/{block}" if block else ""), "block": block, "artifact_id": version,
            "suggest": suggest,
        })
    return out


class AnchorsBroken(ValueError):
    """``mark`` refused: nodes would point at sections that are gone."""

    def __init__(self, flow_id: str, broken: list[dict]):
        self.broken = broken
        names = ", ".join(f"{b['node_id']} (#{b['slug']})" for b in broken[:6])
        super().__init__(
            f"not marked: {len(broken)} node(s) of flow {flow_id!r} point at a section the newest "
            f"report version no longer has: {names}. Re-anchor them first — flow_designer_save "
            f"id={flow_id} with artifacts=[<newest version>] and each listed node's anchor set to a "
            "heading of that version (or empty) — then mark again.")


def _artifact_state(artifact_id: str) -> tuple[str, str, dict] | None:
    from okuro.sense.artifacts import artifact_get

    version = newest_version(artifact_id)
    art = artifact_get(version)
    if not art:
        return None
    body = art.get("body") or ""
    return version, hashlib.sha256(body.encode()).hexdigest(), artifact_snapshot(body)


# ---------------------------------------------------------------------------
# diffs
# ---------------------------------------------------------------------------
def diff_flow(old: dict, new: dict) -> dict:
    o, n = old.get("nodes") or {}, new.get("nodes") or {}
    added = [{"id": k, "title": n[k].get("title", "")} for k in n if k not in o]
    removed = [{"id": k, "title": o[k].get("title", "")} for k in o if k not in n]
    edited = []
    for k in n:
        if k in o and o[k] != n[k]:
            fields = sorted(f for f in set(o[k]) | set(n[k]) if o[k].get(f) != n[k].get(f))
            edited.append({"id": k, "title": n[k].get("title", ""), "fields": fields,
                           "was": {f: o[k].get(f) for f in fields}, "now": {f: n[k].get(f) for f in fields}})
    oe, ne = set(old.get("edges") or []), set(new.get("edges") or [])
    return {"added": added, "removed": removed, "edited": edited,
            "edges_added": len(ne - oe), "edges_removed": len(oe - ne)}


def diff_report(old: dict, new: dict) -> dict:
    added = [{"slug": k, "text": new[k]["text"]} for k in new if k not in old]
    removed = [{"slug": k, "text": old[k]["text"]} for k in old if k not in new]
    edited = [{"slug": k, "text": new[k]["text"]} for k in new
              if k in old and old[k].get("hash") != new[k].get("hash")]
    return {"added": added, "removed": removed, "edited": edited}


# ---------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------
def _row(flow_id: str, artifact_id: str) -> dict | None:
    from okuro.db import get_db

    r = get_db().fetchone(
        "SELECT * FROM flow_artifact_sync WHERE flow_id = ? AND artifact_id = ?",
        (flow_id, artifact_id))
    return dict(r) if r else None


def record(flow_id: str, artifact_id: str, *, by: str) -> dict | None:
    """Store the pair's current state as its sync point. None when the flow or
    the artifact is gone."""
    from okuro.db import get_db
    from okuro.flow_designer import storage

    flow = storage.get_flow(flow_id)
    art = _artifact_state(artifact_id)
    if not flow or not art:
        return None
    snap = flow_snapshot(flow.graph)
    version, ahash, asnap = art
    db = get_db()
    with db.write():
        db.execute(
            "INSERT INTO flow_artifact_sync (flow_id, artifact_id, flow_rev, flow_fp, flow_snapshot, "
            "artifact_version, artifact_hash, artifact_snapshot, synced_at, synced_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), ?) "
            "ON CONFLICT(flow_id, artifact_id) DO UPDATE SET flow_rev=excluded.flow_rev, "
            "flow_fp=excluded.flow_fp, flow_snapshot=excluded.flow_snapshot, "
            "artifact_version=excluded.artifact_version, artifact_hash=excluded.artifact_hash, "
            "artifact_snapshot=excluded.artifact_snapshot, synced_at=excluded.synced_at, "
            "synced_by=excluded.synced_by",
            (flow_id, artifact_id, flow.rev, _fp(snap), json.dumps(snap), version, ahash,
             json.dumps(asnap), by),
        )
    return _row(flow_id, artifact_id)


def status(flow_id: str) -> dict | None:
    """Per linked artifact: where the pair stands against its sync point."""
    from okuro.flow_designer import storage

    flow = storage.get_flow(flow_id)
    if not flow:
        return None
    snap = flow_snapshot(flow.graph)
    fp = _fp(snap)
    pairs = []
    for aid in (flow.graph or {}).get("artifacts") or []:
        row = _row(flow_id, aid) or record(flow_id, aid, by="first-seen")
        art = _artifact_state(aid)
        if not row or not art:
            pairs.append({"artifact_id": aid, "state": "missing"})
            continue
        version, ahash, asnap = art
        flow_moved = fp != row["flow_fp"]
        report_moved = ahash != row["artifact_hash"] or version != row["artifact_version"]
        fdiff = diff_flow(json.loads(row["flow_snapshot"] or "{}"), snap) if flow_moved else None
        rdiff = diff_report(json.loads(row["artifact_snapshot"] or "{}"), asnap) if report_moved else None
        # a fingerprint that moved without a describable difference (an edge
        # label the summary does not name, say) still counts — say so plainly
        broken = broken_anchors(flow.graph, aid)
        state = ("both" if flow_moved and report_moved else "flow-changed" if flow_moved
                 else "report-changed" if report_moved
                 else "anchors-broken" if broken else "in-sync")
        pairs.append({
            "artifact_id": aid,
            "state": state,
            "synced_at": row["synced_at"],
            "synced_by": row["synced_by"],
            "flow_rev_at_sync": row["flow_rev"],
            "flow_rev": flow.rev,
            "artifact_version_at_sync": row["artifact_version"],
            "artifact_version": version,
            "flow": fdiff,
            "report": rdiff,
            "anchors_broken": broken,
        })
    return {"flow_id": flow_id, "rev": flow.rev, "pairs": pairs}


def mark_synced(flow_id: str, artifact_id: str | None = None, *, by: str = "reconcile",
                origin: str = "reconcile") -> dict | None:
    """The pair(s) agree again: re-point a link whose artifact has a newer
    version at that version (anchors follow), then record the sync point."""
    from okuro.flow_designer import storage

    flow = storage.get_flow(flow_id)
    if not flow:
        return None
    graph = dict(flow.graph or {})
    links = list(graph.get("artifacts") or [])
    targets = [artifact_id] if artifact_id else list(links)
    moved = {}
    for aid in targets:
        if aid not in links:
            raise ValueError(f"flow {flow_id!r} does not link artifact {aid!r}")
    broken = [b for aid in targets for b in broken_anchors(graph, aid)]
    if broken:
        raise AnchorsBroken(flow_id, broken)
    for aid in targets:
        newest = newest_version(aid)
        if newest != aid:
            moved[aid] = newest
    if moved:
        graph["artifacts"] = [moved.get(a, a) for a in links]

        def repoint(nodes: list) -> list:
            out = []
            for n in nodes or []:
                if isinstance(n, dict) and isinstance(n.get("data"), dict):
                    d = dict(n["data"])
                    a = d.get("anchor")
                    if isinstance(a, str) and "#" in a and a.split("#", 1)[0] in moved:
                        d["anchor"] = f"{moved[a.split('#', 1)[0]]}#{a.split('#', 1)[1]}"
                    if isinstance(d.get("members"), list):
                        d["members"] = repoint(d["members"])
                    n = {**n, "data": d}
                out.append(n)
            return out

        graph["nodes"] = repoint(graph.get("nodes") or [])
        storage.save_flow(id=flow_id, name=flow.name, description=flow.description,
                          graph=graph, origin=origin)
        _drop_rows(flow_id, moved.keys())
    for aid in [moved.get(a, a) for a in targets]:
        record(flow_id, aid, by=by)
    return status(flow_id)


def _drop_rows(flow_id: str, artifact_ids) -> None:
    from okuro.db import get_db

    ids = list(artifact_ids)
    if not ids:
        return
    db = get_db()
    with db.write():
        db.execute(
            f"DELETE FROM flow_artifact_sync WHERE flow_id = ? AND artifact_id IN ({','.join('?' * len(ids))})",
            (flow_id, *ids))


def on_flow_saved(flow) -> None:
    """After any save: a newly linked artifact gets its sync point now; an
    unlinked one loses its row. Never raises (a save must not fail on this)."""
    try:
        from okuro.db import get_db

        links = list((flow.graph or {}).get("artifacts") or [])
        rows = get_db().fetchall("SELECT artifact_id FROM flow_artifact_sync WHERE flow_id = ?", (flow.id,))
        have = {r["artifact_id"] for r in rows}
        for aid in links:
            if aid not in have:
                record(flow.id, aid, by="link")
        _drop_rows(flow.id, have - set(links))
    except Exception:  # noqa: BLE001
        logger.warning("sync point bookkeeping failed for flow %s", getattr(flow, "id", "?"), exc_info=True)


def notify_artifact_changed(old_id: str, new_id: str | None = None, *, origin: str = "") -> int:
    """A version of an artifact was written (or a link superseded): every flow
    that links ``old_id`` gets a ``kind='artifact'`` change-feed row, so an open
    canvas re-checks its pair. Returns how many flows. Never raises."""
    try:
        from okuro.db import get_db

        db = get_db()
        rows = db.fetchall(
            "SELECT id FROM flow_designer WHERE json_valid(graph) AND EXISTS ("
            "SELECT 1 FROM json_each(json_extract(graph, '$.artifacts')) WHERE value = ?)",
            (old_id,))
        if not rows:
            return 0
        with db.write():
            for r in rows:
                db.execute(
                    "INSERT INTO flow_designer_events (flow_id, kind, origin) VALUES (?, 'artifact', ?)",
                    (r["id"], origin or f"artifact:{new_id or old_id}"))
        return len(rows)
    except Exception:  # noqa: BLE001
        logger.warning("artifact change notice failed for %s", old_id, exc_info=True)
        return 0


__all__ = ["AnchorsBroken", "artifact_snapshot", "broken_anchors", "diff_flow", "diff_report", "flow_snapshot", "mark_synced",
           "newest_version", "notify_artifact_changed", "on_flow_saved", "record", "status"]
