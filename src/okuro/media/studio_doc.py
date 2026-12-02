# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE STUDIO FLOW DOC v2 (okuro Studio rebuild, slice S1 §1) — the one
#          shape the page writes and the server reads, the twin of the page's
#          lib/studio-contract.ts:
#            {v: 2, quality?, nodes: Node[], wires: Wire[]}
#            Node = {id, kind, x, y, model?, item?: {asset, media, name, cast?},
#                    text?, said?: {out: words}, own?: [word], quality?, settings?, camera?}
#            Wire = {id, from: {node, out}, to: {node, in}}
#          QUALITY (owner 2026-11-25, "flow wide default, node override"): the
#          doc's `quality` is the FLOW's (quick | best, Quick when it says none)
#          and every maker runs at it; a node's own `quality` overrides it — but
#          only in a doc that carries the flow's quality: before the flow had
#          one, the page wrote "quick" on every new maker on its own, never his
#          choice, so in such a doc every node follows the flow (quality_of).
#          ONE wire shape: an output key of a node into an input key of the
#          target's MODEL (media/studio_kinds). A v1 doc (the page's old
#          {v: 1, nodes, edges}) is NOT migrated (owner: no flow is in use): it
#          is kept as stored, said "Made with the old Studio", and never run. A
#          doc with no `v` is the engine's own internal shape (what
#          media/studio_request translates a v2 doc into; the film planner's
#          flows and the engine's tests write it) and runs as before.
#          Types only, like studio_flows.check_doc: what a wire may carry is the
#          request builder's question, asked at run start, never at save.
# index: V1 / V2 · OLD_STUDIO · version / is_v2 / is_old · NODE_KEYS · QUALITIES /
#        FLOW_QUALITY · flow_quality / own_quality / quality_of · check
# AGENT_HEADER_END -->
"""The Studio flow doc v2: one node shape, one wire shape."""

from __future__ import annotations

from typing import Any, Optional

from okuro.resolve import coerce

V1, V2 = 1, 2
#: What a v1 doc says when it is opened or run (owner: not migrated).
OLD_STUDIO = "Made with the old Studio"
#: Every key a v2 node may hold (any other key is refused: one shape).
NODE_KEYS = frozenset({"id", "kind", "x", "y", "model", "item", "text", "said", "own", "quality",
                       "settings", "camera"})
QUALITIES = ("quick", "best")
#: The flow's quality when its doc names none: what every Studio run made before it had one.
FLOW_QUALITY = "quick"


def version(doc: Any) -> Optional[int]:
    """The doc's ``v`` (1 or 2), or None: the engine's own internal shape."""
    v = doc.get("v") if isinstance(doc, dict) else None
    return v if v in (V1, V2) and not isinstance(v, bool) else None


def is_v2(doc: Any) -> bool:
    return version(doc) == V2


def is_old(doc: Any) -> bool:
    """A doc the old Studio page wrote: kept, never run (:data:`OLD_STUDIO`)."""
    return version(doc) == V1


def flow_quality(doc: Any) -> str:
    """The FLOW's quality — what every maker runs at unless it was set its own.

    A doc written before flows had a quality carries none: it runs at the
    default, by design (no log). A quality that is not one of QUALITIES (a
    renamed or mistyped id) is a degradation: it still runs at the default, and
    okuro.resolve says so once (tests/test_silent_coercion.py)."""
    q = doc.get("quality") if isinstance(doc, dict) else None
    requested = q if q is None or isinstance(q, str) else repr(q)
    return coerce(requested, QUALITIES, FLOW_QUALITY, what="studio.flow_quality")


def own_quality(doc: Any, node: Any) -> Optional[str]:
    """The quality a node was SET to (its override), or None: it follows the
    flow. A node's quality counts only in a doc that carries the flow's quality
    — before the flow had one (S1 … 2026-11-25) the page stored "quick" on every
    new maker by itself, never his choice."""
    if not isinstance(doc, dict) or doc.get("quality") not in QUALITIES:
        return None
    q = node.get("quality") if isinstance(node, dict) else None
    return q if q in QUALITIES else None


def quality_of(doc: Any, node: Any) -> str:
    """What a node runs at: its own quality, else the flow's."""
    return own_quality(doc, node) or flow_quality(doc)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def check(doc: Any) -> None:
    """``ValueError`` in plain words when a v2 doc is not the one shape —
    types only (node kinds are the kinds table's ids)."""
    from okuro.media.studio_kinds import KIND_IDS

    if not isinstance(doc, dict) or not is_v2(doc):
        raise ValueError("a Studio flow is {v: 2, nodes: [...], wires: [...]}")
    nodes, wires = doc.get("nodes"), doc.get("wires")
    if not isinstance(nodes, list) or not isinstance(wires, list):
        raise ValueError("a flow needs a list of nodes and a list of wires")
    if "edges" in doc:
        raise ValueError("a v2 flow has wires, not edges")
    if doc.get("quality") is not None and doc["quality"] not in QUALITIES:
        raise ValueError("a flow's quality is quick or best")
    seen: set = set()
    for i, n in enumerate(nodes):
        if not isinstance(n, dict) or not _text(n.get("id")):
            raise ValueError(f"node {i} needs a text id")
        if n["id"] in seen:
            raise ValueError(f"two nodes have the id {n['id']!r}")
        seen.add(n["id"])
        if n.get("kind") not in KIND_IDS:
            raise ValueError(f"node {n['id']} has no kind okuro knows "
                             f"(one of {', '.join(KIND_IDS)})")
        extra = set(n) - NODE_KEYS
        if extra:
            raise ValueError(f"node {n['id']} holds keys a v2 node has not: {', '.join(sorted(extra))}")
        if not (_number(n.get("x")) and _number(n.get("y"))):
            raise ValueError(f"node {n['id']} needs a place (x, y)")
        if n.get("model") is not None and not _text(n.get("model")):
            raise ValueError(f"node {n['id']}: its model is a model id")
        item = n.get("item")
        if item is not None:
            if not isinstance(item, dict) or not _text(item.get("asset")) \
                    or not _text(item.get("media")):
                raise ValueError(f"node {n['id']}: its item is {{asset, media, name, cast?}}")
            if item.get("cast") is not None and not _text(item.get("cast")):
                raise ValueError(f"node {n['id']}: a kept Character or Place is named by its id")
        if n.get("text") is not None and not isinstance(n.get("text"), str):
            raise ValueError(f"node {n['id']}: its text is words")
        said = n.get("said")
        if said is not None and (not isinstance(said, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in said.items())):
            raise ValueError(f"node {n['id']}: said is {{output: words}}")
        own = n.get("own")
        if own is not None and (not isinstance(own, list) or not all(_text(w) for w in own)):
            raise ValueError(f"node {n['id']}: own is a list of words")
        if n.get("quality") is not None and n["quality"] not in QUALITIES:
            raise ValueError(f"node {n['id']}: quality is quick or best")
        for key in ("settings", "camera"):
            if n.get(key) is not None and not isinstance(n[key], dict):
                raise ValueError(f"node {n['id']}: {key} is an object")
    ids: set = set()
    for i, w in enumerate(wires):
        if not isinstance(w, dict) or not _text(w.get("id")):
            raise ValueError(f"wire {i} needs a text id")
        if w["id"] in ids:
            raise ValueError(f"two wires have the id {w['id']!r}")
        ids.add(w["id"])
        f, t = w.get("from"), w.get("to")
        if not (isinstance(f, dict) and _text(f.get("node")) and _text(f.get("out"))
                and isinstance(t, dict) and _text(t.get("node")) and _text(t.get("in"))):
            raise ValueError(f"wire {w['id']} is {{id, from: {{node, out}}, to: {{node, in}}}}")


__all__ = ["FLOW_QUALITY", "NODE_KEYS", "OLD_STUDIO", "QUALITIES", "V1", "V2", "check", "flow_quality",
           "is_old", "is_v2", "own_quality", "quality_of", "version"]
