# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Generative-workflow registry — persists ComfyUI workflow graphs
#          keyed by (model_key, task), so the UI can answer "is there a workflow
#          for this model?" and the orchestrator can register researched, node-
#          validated workflows it authored (okuro ships no hand-coded family
#          graph — Onboarding v2 P5). A stored workflow is a graph + an INPUT MAP (which node.field the
#          prompt/negative/seed/size/ckpt fill), so any authored graph plugs into
#          the runtime without a code change.
# index:
#   _SCHEMA / GenerativeWorkflowRegistry (SQLite, mirrors engine_registry)
#   def required_node_classes            (graph -> node class_types it uses)
#   def missing_nodes                    (required vs a live /object_info)
#   MARKER / class MarkerError / def markers_of / def resolve_markers
#                                        (okuro-produce P2: a slot bound by a marker
#                                         in a node's title -> [node, field], 0 or
#                                         several nodes a loud error naming the slot)
#   BYPASS / DROP / def is_switch / def switch_off
#                                        (switch targets of a slot: a LoRA off, an
#                                         empty optional port's input dropped, CHAR-R;
#                                         the nodes left feeding nothing pruned)
#   def apply_plan                       (fill a stored graph from an optimizer plan
#                                         + a Recipe's run values; LoRA bypass; off slots)
# AGENT_HEADER_END -->
"""Generative-workflow registry (okuro-generative-workflows).

The store the ComfyUI generation flow revolves around:

- **Readiness check** — ``exists(model_key, task)`` answers the UI's "there is no
  workflow for SD3.5-large yet" prompt.
- **Authoring target** — the workflow-designer orchestration task registers a
  researched graph here (validated against a live ComfyUI's ``/object_info``).
- **Runtime source** — ``inference.comfy`` resolves a registered workflow, fills
  its declared input slots from the model-conditioned prompt plan, and submits.

Persistence mirrors :class:`~okuro.inference.engine_registry.EngineRegistry`:
the same ``OKURO_INFERENCE_DB`` SQLite file, injectable clock, self-contained
schema. A workflow is stored as ``graph_json`` (a ComfyUI API-format graph) plus
``input_map`` — ``{slot: [node_id, field]}`` — that says where the runtime writes
the prompt/negative/seed/width/height/ckpt. This decouples authored graphs from
hand-coded builders: the orchestrator emits any graph and declares its slots.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional
from okuro.db.engine import okuro_home
from okuro.inference.ledger_con import ClosingConnection

DRAFT = "draft"
VALIDATED = "validated"
PUBLISHED = "published"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS generative_workflows (
    workflow_id    TEXT PRIMARY KEY,
    model_key      TEXT NOT NULL,
    task           TEXT NOT NULL,
    name           TEXT NOT NULL DEFAULT '',
    graph_json     TEXT NOT NULL,
    input_map      TEXT NOT NULL DEFAULT '{}',
    required_nodes TEXT NOT NULL DEFAULT '[]',
    provenance     TEXT NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL DEFAULT 'draft',
    validated_at   REAL,
    created_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_genwf_key ON generative_workflows (model_key, task);
"""


def _default_db_path() -> Path:
    return Path(os.environ.get("OKURO_INFERENCE_DB", str(okuro_home() / "inference.db")))


def required_node_classes(graph: dict) -> list[str]:
    """Distinct ComfyUI node class_types a graph uses (for a node-availability check)."""
    return sorted({n.get("class_type") for n in graph.values() if n.get("class_type")})


def missing_nodes(required: list[str], available: list[str]) -> list[str]:
    """Node classes in ``required`` not present in a live ComfyUI's /object_info keys.

    Drives the orchestration task's "these custom nodes are missing — install
    them?" consent step.
    """
    have = set(available or [])
    return [c for c in required if c not in have]


#: Inputs a bypassed node passes through, by output slot (a LoRA off = the
#: model it would have patched goes straight on).
_BYPASS_PASS = {"LoraLoaderModelOnly": {0: "model"},
                "LoraLoader": {0: "model", 1: "clip"}}
#: SWITCH targets of an input-map slot — never a node input a value is written
#: to: ``[node, "@bypass"]`` removes the node when the slot is OFF (a LoRA off,
#: :data:`_BYPASS_PASS`); ``[node, "@drop:<input>"]`` removes that one input
#: of the node when the slot is OFF (CHAR-R: an optional reference picture the
#: request leaves empty — the input must be optional in the node's schema;
#: the dry check says so). Every node that then feeds nothing is removed with
#: it (its loader, its scaler, its encoder): the graph a run submits holds no
#: file the person did not bring.
BYPASS = "@bypass"
DROP = "@drop:"


def is_switch(field) -> bool:
    """Is ``field`` a switch target (:data:`BYPASS` / :data:`DROP`), not a
    node input?"""
    return isinstance(field, str) and (field == BYPASS or field.startswith(DROP))


def _targets(target) -> list:
    """``[node, field]`` or ``[[node, field], …]`` -> a list of pairs."""
    if (isinstance(target, (list, tuple)) and target
            and isinstance(target[0], (list, tuple))):
        return [t for t in target if isinstance(t, (list, tuple)) and len(t) == 2]
    if isinstance(target, (list, tuple)) and len(target) == 2:
        return [target]
    return []


#: okuro-produce P2: a slot bound by MARKER instead of a node id. A target
#: ``{"marker": <name>, "field": <input>}`` (``marker`` defaults to the slot's
#: own name) names the ONE node whose ComfyUI title (``_meta.title``) carries
#: the token ``in:<name>``. A title may carry several tokens (``in:seed
#: in:steps``) and other words. The id a re-export or a subgraph gives the node
#: (``12:5``) never matters.
MARKER = "in:"
_MARKER_TOKEN = re.compile(r"(?<![A-Za-z0-9_:])in:([A-Za-z0-9_]+(?:[.\-][A-Za-z0-9_]+)*)")
_MARKER_NAME = re.compile(r"[A-Za-z0-9_]+(?:[.\-][A-Za-z0-9_]+)*")
_MARKER_KEYS = ("marker", "field")


class MarkerError(ValueError):
    """An input-map marker that names no node, or several — or a marker
    target that is not ``{marker?, field}``. Names the slot."""


def markers_of(node) -> set[str]:
    """The marker names a node's title carries (``in:<name>`` tokens)."""
    title = ((node or {}).get("_meta") or {}).get("title") if isinstance(node, dict) else None
    return set(_MARKER_TOKEN.findall(title)) if isinstance(title, str) else set()


def _is_marker(target) -> bool:
    return isinstance(target, dict)


def _resolve_one(graph: dict, slot: str, target: dict) -> list:
    unknown = sorted(set(target) - set(_MARKER_KEYS))
    field = target.get("field")
    if unknown or not isinstance(field, str) or not field:
        raise MarkerError(f"input_map slot {slot!r}: a marker target is "
                          f"{{marker?, field}} (field = the node input it fills), not "
                          f"{json.dumps(target)}")
    name = target.get("marker", slot)
    name = name[len(MARKER):] if isinstance(name, str) and name.startswith(MARKER) else name
    if not isinstance(name, str) or not _MARKER_NAME.fullmatch(name):
        raise MarkerError(f"input_map slot {slot!r}: marker {name!r} is not a name "
                          f"(letters, digits, _ . -)")
    hits = [nid for nid, node in graph.items() if name in markers_of(node)]
    if len(hits) != 1:
        found = (f"{len(hits)} nodes: {', '.join(repr(str(h)) for h in hits)}" if hits
                 else "no node")
        raise MarkerError(f"input_map slot {slot!r}: marker {MARKER}{name} names {found} — "
                          f"exactly one node's title (_meta.title) must carry it")
    return [str(hits[0]), field]


def resolve_markers(graph: dict, input_map: Optional[dict]) -> dict:
    """``input_map`` with every MARKER target replaced by ``[node, field]`` of
    the one node of ``graph`` that carries it (:data:`MARKER`); node-id
    targets pass unchanged and are not checked here. Raises
    :class:`MarkerError` naming the slot for a marker 0 or several nodes
    carry. Pure; a map without markers comes back equal."""
    out: dict = {}
    for slot, target in (input_map or {}).items():
        if _is_marker(target):
            out[slot] = _resolve_one(graph or {}, slot, target)
        elif isinstance(target, list) and any(_is_marker(t) for t in target):
            out[slot] = [_resolve_one(graph or {}, slot, t) if _is_marker(t) else t
                         for t in target]
        else:
            out[slot] = target
    return out


def _bypass(g: dict, node_id: str) -> None:
    """Remove ``node_id``, rewiring every consumer of its outputs to the
    input that output passes through (fails loud for an unknown node)."""
    node = g.get(node_id)
    if node is None:
        return
    passes = _BYPASS_PASS.get(str(node.get("class_type")))
    if passes is None:
        raise ValueError(f"cannot bypass {node.get('class_type')!r} (node {node_id})")
    for other in g.values():
        for k, v in list((other.get("inputs") or {}).items()):
            if isinstance(v, list) and len(v) == 2 and v[0] == node_id:
                other["inputs"][k] = node["inputs"].get(passes.get(int(v[1]), ""))
    del g[node_id]


def _link(v) -> Optional[str]:
    """The node an input value links to (``[node, slot]``), else None."""
    return str(v[0]) if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int) else None


def _drop(g: dict, node_id: str, inp: str) -> set[str]:
    """Remove input ``inp`` of ``node_id``; the node it linked to (if any) is
    returned as a candidate orphan."""
    inputs = (g.get(node_id) or {}).get("inputs")
    if not isinstance(inputs, dict) or inp not in inputs:
        return set()
    src = _link(inputs.pop(inp))
    return {src} if src else set()


def _prune(g: dict, candidates: set[str]) -> None:
    """Remove every candidate node nothing links to any more, then the nodes
    only it fed, and so on. A node that never fed another (an output node)
    is never a candidate, so it is never removed here."""
    todo = set(candidates)
    while todo:
        nid = todo.pop()
        if nid not in g:
            continue
        if any(_link(v) == nid for other in g.values()
               for v in (other.get("inputs") or {}).values()):
            continue
        todo |= {s for v in (g[nid].get("inputs") or {}).values() if (s := _link(v))}
        del g[nid]


def switch_off(g: dict, input_map: dict, slots) -> None:
    """Turn the input-map ``slots`` OFF in graph ``g`` (in place): each
    :data:`DROP` target removes that input of its node, each :data:`BYPASS`
    target removes its node (passing its input through); nodes left feeding
    nothing go with them (:func:`_prune`). A slot with no switch target is
    left as it is."""
    orphans: set[str] = set()
    for slot in slots or ():
        for node_id, field in _targets(input_map.get(slot) or []):
            node_id = str(node_id)
            if node_id not in g or not is_switch(field):
                continue
            if field == BYPASS:
                node = g[node_id]
                orphans |= {s for k, v in (node.get("inputs") or {}).items()
                            if (s := _link(v)) and k not in (_BYPASS_PASS.get(
                                str(node.get("class_type"))) or {}).values()}
                _bypass(g, node_id)
            else:
                orphans |= _drop(g, node_id, field[len(DROP):])
    _prune(g, orphans)


#: A1111 sampler label (what an optimizer plan carries) -> (ComfyUI
#: sampler_name, scheduler). ComfyUI wants its own ids.
_SAMPLER_MAP: dict[str, tuple[str, str]] = {
    "euler": ("euler", "normal"),
    "euler a": ("euler_ancestral", "normal"),
    "euler ancestral": ("euler_ancestral", "normal"),
    "heun": ("heun", "normal"),
    "dpm++ 2m": ("dpmpp_2m", "karras"),
    "dpm++ 2m karras": ("dpmpp_2m", "karras"),
    "dpm++ 2m sde": ("dpmpp_2m_sde", "karras"),
    "dpm++ sde": ("dpmpp_sde", "karras"),
    "dpm++ 3m sde": ("dpmpp_3m_sde", "karras"),
    "unipc": ("uni_pc", "normal"),
    "ddim": ("ddim", "normal"),
    "lms": ("lms", "normal"),
}
_DEFAULT_SAMPLER = ("euler", "normal")


def _map_sampler(name: Optional[str]) -> tuple[str, str]:
    return _SAMPLER_MAP.get(str(name or "").strip().lower(), _DEFAULT_SAMPLER)


def _resolution(params: dict, width: Optional[int], height: Optional[int]) -> tuple[int, int]:
    """WxH: explicit args win, else the plan's first resolution bucket, else 1024²."""
    if width and height:
        return int(width), int(height)
    buckets = params.get("resolution_buckets") or []
    if buckets:
        try:
            w, h = str(buckets[0]).lower().split("x")
            return int(w), int(h)
        except (ValueError, IndexError):
            pass
    return 1024, 1024


def apply_plan(
    graph: dict,
    input_map: dict,
    *,
    plan: dict,
    ckpt_name: str,
    seed: int,
    width: Optional[int] = None,
    height: Optional[int] = None,
    batch_size: int = 1,
    extra: Optional[dict] = None,
    off: Optional[set] = None,
) -> dict:
    """Fill a stored graph's declared input slots from an optimizer ``plan``.

    ``input_map`` is ``{slot: [node_id, field]}`` or ``{slot: [[node_id,
    field], …]}`` (one slot, several fields — e.g. both stages of a two-expert
    Wan graph). Recognised slots: positive, negative, ckpt, seed, steps, cfg,
    guidance, sampler, scheduler, width, height, batch_size — and, from
    ``extra`` (a Recipe's values for one run, okuro-produce R4): frames, fps,
    shift, start_image, end_image, steps_high/steps_low, cfg_high/cfg_low,
    split_step, lora (``False`` bypasses every node mapped with field
    ``@bypass``), lora_strength, filename_prefix. ``extra`` wins over the
    plan; a ``sampler`` given in ``extra`` is a ComfyUI sampler id and is used
    as is. A graph that declares no ``batch_size`` slot gets the count on its
    empty-latent node(s) (``Empty*Latent*`` — the one place a picture batch is
    sized). The plan's ``sampler`` is mapped from the family's friendly name
    to a ComfyUI ``sampler_name`` (and a paired ``scheduler`` if that slot is
    declared); width/height fall back to the plan's resolution bucket. A
    target may be a MARKER (``{marker?, field}``, :func:`resolve_markers`):
    it is bound to its node in ``graph`` first, loud when it names none or
    several. ``off`` = slots the run turns OFF (an optional port the request
    leaves empty, CHAR-R): their switch targets apply (:func:`switch_off`).
    Pure — returns a filled deep copy, mutates nothing.
    """
    input_map = resolve_markers(graph, input_map)
    g = copy.deepcopy(graph)
    params = plan.get("params") or {}
    recipe_run = extra is not None
    extra = dict(extra or {})
    w, h = _resolution(params, extra.get("width") or width, extra.get("height") or height)
    sampler_name, scheduler = _map_sampler(params.get("sampler"))
    values = {
        "positive": plan.get("prompt", ""),
        "negative": plan.get("negative", ""),
        "ckpt": ckpt_name,
        "seed": seed,
        "steps": params.get("steps"),
        "cfg": params.get("cfg"),
        "guidance": params.get("guidance"),
        "sampler": sampler_name,
        # A Recipe that names its sampler keeps the graph's scheduler unless
        # it names one too (the plan's friendly-name pairing is not its own).
        "scheduler": None if extra.get("sampler") else scheduler,
        "width": w,
        "height": h,
        "batch_size": max(1, int(batch_size or 1)),
    }
    if recipe_run:
        # A Recipe owns its model settings: the family plan's steps/CFG/
        # sampler never reach its graph (critique L4) — only its own values.
        # Size too: the graph's own size stands unless the run names one
        # (a size rule or the user's shape), never the 1024² image fallback.
        for k in ("steps", "cfg", "guidance", "sampler", "scheduler"):
            values[k] = None
        if not (width and height):
            values["width"] = values["height"] = None
    for k, v in extra.items():
        if v is not None:
            values[k] = v
    if "batch_size" in extra:
        values["batch_size"] = max(1, int(extra["batch_size"] or 1))
    lora_on = values.pop("lora", True)
    for slot, target in input_map.items():
        for node_id, field in _targets(target):
            if is_switch(field) or node_id not in g:
                continue
            if slot in values and values[slot] is not None:
                g[node_id].setdefault("inputs", {})[field] = values[slot]
    if lora_on is False:
        for node_id, field in _targets(input_map.get("lora") or []):
            if field == "@bypass":
                _bypass(g, node_id)
    if "batch_size" not in input_map and values["batch_size"] > 1:
        for node in g.values():
            ct = str((node or {}).get("class_type") or "")
            inputs = (node or {}).get("inputs")
            if (ct.startswith("Empty") and "Latent" in ct and isinstance(inputs, dict)
                    and "batch_size" in inputs):
                inputs["batch_size"] = values["batch_size"]
    if off:
        switch_off(g, input_map, sorted(off))
    return g


class GenerativeWorkflowRegistry:
    """Durable store of ComfyUI workflows keyed by (model_key, task)."""

    def __init__(
        self,
        db_path: str | os.PathLike | None = None,
        *,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.time
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        return con

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        for k in ("graph_json", "input_map", "required_nodes", "provenance"):
            d[k] = json.loads(d[k]) if d.get(k) else ({} if k != "required_nodes" else [])
        d["graph"] = d.pop("graph_json")
        return d

    def register(
        self,
        model_key: str,
        task: str,
        graph: dict,
        *,
        input_map: Optional[dict] = None,
        name: str = "",
        required_nodes: Optional[list[str]] = None,
        provenance: Optional[dict] = None,
        status: str = DRAFT,
        validated_at: Optional[float] = None,
        workflow_id: Optional[str] = None,
    ) -> str:
        """Store (or replace) a workflow. Returns its workflow_id.

        ``required_nodes`` is auto-derived from the graph when omitted. Default
        id is ``<model_key>:<task>`` (one canonical workflow per model+task);
        pass an explicit id to keep variants.
        """
        wid = workflow_id or f"{model_key}:{task}"
        nodes = required_nodes if required_nodes is not None else required_node_classes(graph)
        with self._connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO generative_workflows "
                "(workflow_id, model_key, task, name, graph_json, input_map, "
                " required_nodes, provenance, status, validated_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (wid, model_key, task, name, json.dumps(graph),
                 json.dumps(input_map or {}), json.dumps(nodes),
                 json.dumps(provenance or {}), status, validated_at, self._clock()),
            )
        return wid

    def get(self, model_key: str, task: str = "text-to-image") -> Optional[dict]:
        """The canonical workflow for a model+task (newest if several), or None."""
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM generative_workflows WHERE model_key=? AND task=? "
                "ORDER BY (status='published') DESC, (status='validated') DESC, created_at DESC "
                "LIMIT 1",
                (model_key, task),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def get_by_id(self, workflow_id: str) -> Optional[dict]:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM generative_workflows WHERE workflow_id=?", (workflow_id,)
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def exists(self, model_key: str, task: str = "text-to-image") -> bool:
        """The UI readiness check: is a workflow registered for this model+task?"""
        with self._connect() as con:
            return con.execute(
                "SELECT 1 FROM generative_workflows WHERE model_key=? AND task=? LIMIT 1",
                (model_key, task),
            ).fetchone() is not None

    def list(self, *, model_key: Optional[str] = None, task: Optional[str] = None) -> list[dict]:
        clauses, args = [], []
        if model_key:
            clauses.append("model_key=?"); args.append(model_key)
        if task:
            clauses.append("task=?"); args.append(task)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as con:
            return [self._row_to_dict(r) for r in con.execute(
                f"SELECT * FROM generative_workflows{where} ORDER BY created_at DESC", args
            ).fetchall()]

    def mark_validated(self, workflow_id: str, *, status: str = VALIDATED) -> bool:
        with self._connect() as con:
            cur = con.execute(
                "UPDATE generative_workflows SET status=?, validated_at=? WHERE workflow_id=?",
                (status, self._clock(), workflow_id),
            )
            return cur.rowcount > 0

    def delete(self, workflow_id: str) -> bool:
        with self._connect() as con:
            cur = con.execute(
                "DELETE FROM generative_workflows WHERE workflow_id=?", (workflow_id,))
            return cur.rowcount > 0
