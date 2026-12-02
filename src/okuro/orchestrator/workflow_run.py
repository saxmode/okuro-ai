# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bind a DRAWN workflow to a task run — compile its plan instead of
#   calling the LLM decomposer, and expand its fan-out node once the runtime
#   list exists. The engine's only knowledge of drawn workflows lives here.
# index: workflow_draws_gate | B5 pin: pin_workflow | pinned_rev | pinned_workflow |
#   snapshot_revision | phases_for_task | pending_fanouts (by node id) |
#   fanout_phases | expand_fanout | auto_expand | workflow_fix_phases |
#   describe_workflow
# AGENT_HEADER_END -->
"""Running a manually arranged workflow.

okuro plans a task one of two ways:

============  ================================================================
on the fly    ``decompose_task`` asks an LLM to plan from the prose description.
              The historical behaviour, and still the default.
drawn         ``task.workflow_id`` names a workflow someone arranged by hand.
              Its graph compiles to the plan — no LLM, deterministic, reviewable
              like code.
============  ================================================================

Everything after planning is identical: the same ``list[Phase]``, so worktrees,
the adversarial reviewer, decision gates, artifacts and the web UI do not know or
care which kind produced them.

**The fan-out is the one thing a drawn plan cannot know up front.** A node marked
``fan_out`` becomes one subtask per item, and the item count only exists once an
earlier phase has run (prism: how many topics a reader needs). So a workflow with
a fan-out runs in two passes — the initial compile withholds the fan-out node and
everything downstream of it, then ``expand_fanout`` appends the rest once the
items are known. ``state.append_phases`` extends the DAG graph too, so the engine
does not declare the task complete just because pass one finished.

**B5 — a run keeps the revision it started with.** ``state.create_task`` pins
the workflow revision (``pin_workflow``: the graph is snapshotted in the task
dir as ``workflow/v<rev>.json``); the plan, every fan-out and every re-base
compile from that snapshot (``pinned_workflow``), never from the live row an
owner may be editing. A newer revision reaches a running task only as a
plan-change question (``plan_queue.offer_workflow_fix``). A fan-out is done
when a subtask of its NODE is in the plan — phase numbers collide with a
re-plan's — and its phases are appended above the plan's last one.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("okuro.orchestrator.workflow_run")


def _workflow_id(task: Any) -> str:
    return (getattr(task, "workflow_id", "") or "").strip()


def _params(task: Any, tasks_dir: Optional[Path] = None) -> dict[str, Any]:
    """The run's params plus the engine's BUILTIN ones (O9): ``{task_id}`` and
    ``{task_dir}`` — where a step leaves a file the next step reads (a job's
    ``args_file``). The caller's own value of the same name wins."""
    out: dict[str, Any] = {}
    tid = str(getattr(task, "id", "") or "")
    if tid:
        out["task_id"] = tid
        tasks_dir = _tasks_dir_of(task, tasks_dir)
        if tasks_dir is None:
            logger.warning("task %s: tasks dir unknown — {task_dir} is not filled", tid)
        if tasks_dir is not None:
            out["task_dir"] = str(Path(tasks_dir) / tid)
    out.update(getattr(task, "workflow_params", None) or {})
    return out


def workflow_draws_gate(workflow_id: str) -> bool:
    """True when the drawn workflow carries a decision gate on ANY node.

    THE ARMING RULE FOR DRAWN GATES, in one place. An LLM planner emits a gate
    speculatively; a human drawing one on a canvas is stating that this step
    needs an answer. With gates off, ``settle_gates_by_policy`` decides a plain
    gate by its recommendation and SKIPS one that has none — which lets the
    phase behind it dispatch. So a task bound to a workflow that draws a gate
    must be armed, whoever starts it: the recurring scheduler, the engine CLI
    ``--workflow``, the prism launcher, or an API start. ``run_options.gates_for``
    is the one derivation of ``gates_enabled`` and asks this; every create and
    re-derive path goes through it.

    Read from the GRAPH (``flow_compiler.gate_nodes``), so a gate drawn behind
    a fan-out — withheld from the first-pass compile — still arms the task.

    Best-effort: a missing workflow or an unreadable store answers False and
    logs. The same workflow is compiled again at plan time, where a failure
    is reported as the run's failure instead of hidden in a flag.
    """
    wf_id = (workflow_id or "").strip()
    if not wf_id:
        return False
    try:
        from okuro.orchestrator.flow_compiler import gate_nodes
        from okuro.orchestrator.workflow_store import get_workflow

        doc = get_workflow(wf_id)
        if doc is None:
            logger.warning("workflow %r not found — cannot tell whether it draws "
                           "a decision gate; gates stay as derived", wf_id)
            return False
        return bool(gate_nodes(doc))
    except Exception as exc:  # noqa: BLE001 — one flag, not the run
        logger.warning("could not read workflow %r to look for a drawn decision "
                       "gate (%s) — gates stay as derived", wf_id, exc)
        return False


#: The pinned revisions of a task's workflow live in ``<task dir>/workflow/``.
PIN_DIR = "workflow"


def _tasks_dir_of(task: Any, tasks_dir: Optional[Path]) -> Optional[Path]:
    if tasks_dir is not None:
        return Path(tasks_dir)
    known = getattr(task, "_tasks_dir", None)
    if known is not None:
        return Path(known)
    try:
        from okuro.orchestrator.config import load_config

        return load_config().tasks_dir
    except Exception:  # noqa: BLE001
        return None


def _pin_path(tasks_dir: Path, task_id: str, rev: int) -> Path:
    return Path(tasks_dir) / task_id / PIN_DIR / f"v{int(rev)}.json"


def snapshot_revision(task: Any, tasks_dir: Optional[Path], doc: Any) -> Optional[Path]:
    """Write revision ``doc.rev`` of the task's workflow into its directory
    (once; a revision never changes). Returns the file; None when the task
    has no directory yet (a Task built in memory — written on first read)."""
    import json

    base = _tasks_dir_of(task, tasks_dir)
    if base is None or not (Path(base) / getattr(task, "id", "")).is_dir():
        return None
    path = _pin_path(base, getattr(task, "id", ""), int(getattr(doc, "rev", 0) or 0))
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        from okuro.orchestrator.state import _atomic_write

        _atomic_write(path, json.dumps({
            "id": doc.id, "name": doc.name, "description": getattr(doc, "description", ""),
            "rev": int(doc.rev or 0), "graph": doc.graph or {}}))
    return path


def pin_workflow(task: Any, tasks_dir: Optional[Path] = None, doc: Any = None) -> Any:
    """Pin ``task`` to its workflow's CURRENT revision (or ``doc``): snapshot
    the graph and set ``task.workflow_rev`` / ``workflow_name`` in memory (the
    caller saves). Returns the doc, None when the workflow does not exist."""
    wf_id = _workflow_id(task)
    if not wf_id:
        return None
    if doc is None:
        from okuro.orchestrator.workflow_store import get_workflow

        doc = get_workflow(wf_id)
    if doc is None:
        return None
    snapshot_revision(task, tasks_dir, doc)
    task.workflow_rev = int(doc.rev or 0)
    task.workflow_name = str(doc.name or "")
    return doc


def pinned_rev(task: Any) -> int:
    """The revision this run runs: the start pin, or a newer one the owner
    accepted (an applied ``workflow_fix`` signal — the record survives a crash
    between the plan swap and the pin write)."""
    rev = int(getattr(task, "workflow_rev", 0) or 0)
    for i in getattr(task, "interventions", None) or []:
        rp = getattr(i, "replan", None) or {}
        if (i.kind == "replan" and rp.get("status") == "applied"
                and (rp.get("request") or {}).get("kind") == "workflow_fix"):
            rev = max(rev, int(rp.get("workflow_rev") or 0))
    return rev


def load_revision(task: Any, rev: int, tasks_dir: Optional[Path] = None) -> Any:
    """Revision ``rev`` of the task's workflow from its snapshot, or None."""
    import json

    from okuro.orchestrator.workflow_store import WorkflowDoc

    base = _tasks_dir_of(task, tasks_dir)
    if base is None or not rev:
        return None
    path = _pin_path(base, getattr(task, "id", ""), rev)
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    graph = data.get("graph") or {}
    return WorkflowDoc(id=str(data.get("id") or _workflow_id(task)),
                       name=str(data.get("name") or ""),
                       description=str(data.get("description") or ""), graph=graph,
                       node_count=len(graph.get("nodes") or []),
                       edge_count=len(graph.get("edges") or []), rev=int(data.get("rev") or rev))


def pinned_workflow(task: Any, tasks_dir: Optional[Path] = None) -> Any:
    """The workflow revision this run compiles from (a ``WorkflowDoc``).

    A task from before B5 has no pin: it is pinned NOW to the live revision
    and the pin is saved, so the run stops following later edits from here
    on. A pin whose snapshot is gone (deleted task files) falls back to the
    live row, logged."""
    wf_id = _workflow_id(task)
    if not wf_id:
        return None
    rev = pinned_rev(task)
    doc = load_revision(task, rev, tasks_dir) if rev else None
    if doc is not None:
        return doc
    from okuro.orchestrator.workflow_store import get_workflow

    live = get_workflow(wf_id)
    if live is None:
        return None
    if rev:
        if int(live.rev or 0) == rev:
            snapshot_revision(task, tasks_dir, live)   # pinned before its dir existed
        else:
            logger.warning("task %s: snapshot of workflow %r v%d is missing — using the "
                           "live row v%d", getattr(task, "id", "?"), wf_id, rev, live.rev)
        return live
    # A run from before B5: pin it to the revision its plan was COMPILED from
    # (the workflow's history says which), so it is offered every later fix.
    # Not provable → the live revision, recorded as such and never shown.
    doc = revision_at(wf_id, _compiled_at(task, tasks_dir), live)
    basis = "history" if doc is not None else "unknown"
    doc = doc or live
    pin_workflow(task, tasks_dir, doc)
    task.workflow_pin_basis = basis
    base = _tasks_dir_of(task, tasks_dir)
    if base is not None and (Path(base) / getattr(task, "id", "") / "task.yaml").exists():
        from okuro.orchestrator.state import append_log, load_task, save_task_meta

        fresh = load_task(task.id, base)
        fresh.workflow_rev, fresh.workflow_name = task.workflow_rev, task.workflow_name
        fresh.workflow_pin_basis = basis
        save_task_meta(fresh, base)
        append_log(task.id, {"type": "workflow_pinned", "workflow_id": wf_id,
                             "rev": task.workflow_rev, "late": True, "basis": basis,
                             "live_rev": int(live.rev or 0)}, base)
    return doc


def _parse_utc(raw: Any) -> Optional["datetime"]:
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        from datetime import timezone

        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _compiled_at(task: Any, tasks_dir: Optional[Path]) -> Optional["datetime"]:
    """When the run's plan was compiled (UTC): the first ``plan_created`` row
    of its log — the moment the engine read the workflow — else ``created_at``
    (the engine compiles right after creating). None when neither parses."""
    import json

    base = _tasks_dir_of(task, tasks_dir)
    log = Path(base) / getattr(task, "id", "") / "log.jsonl" if base is not None else None
    if log is not None and log.exists():
        with open(log) as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") == "plan_created":
                    when = _parse_utc(row.get("ts"))
                    if when is not None:
                        return when
                    break
    return _parse_utc(getattr(task, "created_at", ""))


def revision_at(wf_id: str, when: Optional["datetime"], live: Any) -> Any:
    """The revision of workflow ``wf_id`` that was live at ``when`` (UTC), as a
    ``WorkflowDoc`` — or None when the history cannot PROVE it.

    History semantics (migration 115 + ``GraphDocStore.save_doc``, measured
    on the live store 2026-10-11): every overwrite inserts one row holding the
    PRIOR graph and the PRIOR rev, stamped with the overwrite time (UTC,
    seconds); revs are consecutive; only the oldest rows are pruned
    (HISTORY_KEEP). So the version live at ``when`` is the first row stamped
    after it — provable when an older row survives (nothing between was
    pruned) or that row is rev 1 (nothing pruned at all) — or the live row
    when no overwrite came after ``when``. A row stamped in the same second
    as ``when`` is ambiguous: None."""
    from datetime import datetime

    from okuro.orchestrator.workflow_store import WorkflowDoc, history_graph, list_history

    if when is None or live is None:
        return None
    sec = when.replace(microsecond=0)
    born = _parse_utc(str(getattr(live, "created_at", "") or "").replace(" ", "T"))
    if born is None or born > sec:
        return None          # a workflow (re)created after the run: not the one it read
    rows = []
    for r in list_history(wf_id, limit=100000):
        ts = _parse_utc(str(r.get("ts") or "").replace(" ", "T"))
        if ts is None:
            return None
        rows.append((int(r["seq"]), int(r.get("rev") or 0), ts))
    rows.sort()
    if any(ts == sec for _, _, ts in rows):
        return None
    after = [r for r in rows if r[2] > sec]
    if not after:
        # No overwrite since the compile; the live row is the one it read —
        # provable when the history reaches back to it (or it never changed).
        if int(live.rev or 0) <= 1 or (rows and rows[-1][1] == int(live.rev) - 1):
            return live
        return None
    seq, rev, _ = after[0]
    if not (rows[0][2] <= sec or rows[0][1] == 1):
        return None
    graph = history_graph(wf_id, seq)
    if graph is None:
        return None
    return WorkflowDoc(id=live.id, name=live.name, description=live.description, graph=graph,
                       node_count=len(graph.get("nodes") or []),
                       edge_count=len(graph.get("edges") or []), rev=rev)


def phases_for_task(task: Any, *, strict: bool = True,
                    tasks_dir: Optional[Path] = None) -> Optional[list]:
    """The initial phases for a drawn workflow, or ``None`` if this task has none.

    ``None`` — not an empty list — is the signal to fall through to the LLM
    decomposer, so a task without a workflow behaves exactly as it always has.

    A fan-out node and its dependents are absent from this first pass by
    construction: ``compile_flow`` withholds any node whose items are not yet
    supplied. Call ``expand_fanout`` once an earlier phase has produced them.
    """
    wf_id = _workflow_id(task)
    if not wf_id:
        return None

    from okuro.orchestrator.flow_compiler import compile_flow, to_phases

    doc = pinned_workflow(task, tasks_dir)
    if doc is None:
        raise ValueError(f"workflow '{wf_id}' not found")
    plan = compile_flow(doc, params=_params(task, tasks_dir))
    phases = to_phases(plan, strict=strict)
    logger.info("task %s: planned from drawn workflow %r — %d phase(s), %d subtask(s)",
                getattr(task, "id", "?"), wf_id, len(phases),
                sum(len(p.subtasks) for p in phases))
    return phases


def pending_fanouts(task: Any, tasks_dir: Optional[Path] = None) -> dict[str, dict]:
    """Fan-out nodes of this task's (pinned) workflow not materialized yet.

    Empty when the task has no workflow, the workflow has no fan-out, or every
    fan-out has already been expanded into the plan.

    B5 (matrix P05) — keyed by NODE: a fan-out is done once a subtask of its
    node is in the plan, in any status (a re-plan that superseded those parts
    decided about them). Phase membership was the old signal and a re-plan's
    phase numbers collide with the drawn ones, which silently dropped the
    fan-out. A plan written before subtasks carried ``node_id`` keeps the old
    rule, so an expanded legacy run is never expanded twice.
    """
    if not _workflow_id(task):
        return {}

    from okuro.orchestrator.flow_compiler import fanout_nodes

    doc = pinned_workflow(task, tasks_dir)
    if doc is None:
        return {}
    specs = fanout_nodes(doc)
    if not specs:
        return {}
    phases = getattr(task, "phases", None) or []
    present = {st.node_id for p in phases for st in p.subtasks if getattr(st, "node_id", "")}
    if present:
        return {nid: spec for nid, spec in specs.items() if nid not in present}
    graph = doc.graph or {}
    by_node_phase = {
        str(n["id"]): (n.get("data") or {}).get("phase")
        for n in (graph.get("nodes") or [])
    }
    existing = {p.id for p in phases}
    return {nid: spec for nid, spec in specs.items()
            if by_node_phase.get(nid) not in existing}


def _applied_fanout_items(task: Any) -> dict[str, list[dict]]:
    """Items of the fan-outs already expanded through the queue — compiled
    again with every later expansion so ids and dependents stay consistent."""
    out: dict[str, list[dict]] = {}
    for i in getattr(task, "interventions", None) or []:
        ch = getattr(i, "change", None) or {}
        if i.kind == "fanout" and ch.get("status") == "applied":
            out.update(ch.get("nodes") or {})
    return out


_SENTINEL = "@node:"


def _plan_ids_by_node(task: Any) -> dict[str, list[str]]:
    """Plan subtask ids per drawn node — live ones first, else all."""
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES  # noqa: F401

    live: dict[str, list[str]] = {}
    every: dict[str, list[str]] = {}
    for p in getattr(task, "phases", None) or []:
        for st in p.subtasks:
            nid = getattr(st, "node_id", "")
            if not nid:
                continue
            every.setdefault(nid, []).append(st.id)
            if st.status != "superseded":
                live.setdefault(nid, []).append(st.id)
    return {nid: live.get(nid) or ids for nid, ids in every.items()}


def _rebase(task: Any, full_plan: dict, dicts: list[dict], *, always: bool,
            strict: bool) -> list:
    """Phase dicts of a drawn compile, made to fit the CURRENT plan: numbered
    above its last phase when an id would collide (or ``always``), and every
    dependency on a step outside the batch pointed at that node's subtask in
    the plan. Returns ``list[Phase]`` (validated against ``full_plan``)."""
    import copy

    from okuro.orchestrator.flow_compiler import to_phases
    from okuro.orchestrator.replan import renumber_proposal

    dicts = copy.deepcopy(dicts)
    id_to_node = {str(st["id"]): st.get("_node_id", "")
                  for ph in full_plan.get("phases") or [] for st in ph.get("subtasks") or []}
    inside = {str(st["id"]) for ph in dicts for st in ph.get("subtasks") or []}
    for ph in dicts:
        for st in ph.get("subtasks") or []:
            st["dependencies"] = [
                str(d) if str(d) in inside or str(d).startswith(_SENTINEL)
                else f"{_SENTINEL}{id_to_node.get(str(d)) or ''}|{d}"
                for d in st.get("dependencies") or []]
    existing = {p.id for p in getattr(task, "phases", None) or []}
    top = max(existing, default=0)
    if always or any(ph["id"] in existing or ph["id"] <= top for ph in dicts):
        dicts = renumber_proposal(dicts, top + 1)
    by_node = _plan_ids_by_node(task)
    for ph in dicts:
        for st in ph.get("subtasks") or []:
            deps: list[str] = []
            for d in st.get("dependencies") or []:
                if d.startswith(_SENTINEL):
                    nid, _, raw = d[len(_SENTINEL):].partition("|")
                    for x in (by_node.get(nid) if nid else None) or [raw]:
                        if x not in deps:
                            deps.append(x)
                elif d not in deps:
                    deps.append(d)
            st["dependencies"] = deps
    return to_phases({"phases": dicts}, strict=strict, validate_as=full_plan)


def fanout_phases(task: Any, tasks_dir: Optional[Path], items_by_node: dict[str, list[dict]],
                  *, strict: bool = True) -> list:
    """The phases a fan-out adds to the plan NOW — computed, not written.

    Compiled from the PINNED revision with these items (plus the items of
    fan-outs expanded before). Every compiled subtask whose node is already in
    the plan is left out; the rest is re-based onto the current plan
    (``_rebase``: numbered above a re-plan's phases, dependencies on the plan's
    own subtasks). Empty when nothing is new."""
    wf_id = _workflow_id(task)
    if not wf_id:
        raise ValueError("task has no workflow_id — nothing to expand")
    if not items_by_node:
        raise ValueError("expand_fanout requires items for at least one node")

    from okuro.orchestrator.flow_compiler import compile_flow

    doc = pinned_workflow(task, tasks_dir)
    if doc is None:
        raise ValueError(f"workflow '{wf_id}' not found")
    fanout = {**_applied_fanout_items(task), **items_by_node}
    plan = compile_flow(doc, params=_params(task, tasks_dir), fanout=fanout)
    present = {st.node_id for p in (getattr(task, "phases", None) or [])
               for st in p.subtasks if getattr(st, "node_id", "")}
    if not present:
        # A legacy plan without node provenance: the old phase rule.
        existing = {p.id for p in (getattr(task, "phases", None) or [])}
        remaining = [p for p in plan["phases"] if p["id"] not in existing]
        if not remaining:
            return []
        from okuro.orchestrator.flow_compiler import to_phases

        return to_phases({"phases": remaining}, strict=strict, validate_as=plan)
    remaining = []
    for ph in plan["phases"]:
        subs = [st for st in ph.get("subtasks") or [] if st.get("_node_id") not in present]
        if not subs:
            continue
        out = {**ph, "subtasks": subs}
        if len(subs) != len(ph.get("subtasks") or []):
            out.pop("decision_gate", None)       # that question is already in the plan
        remaining.append(out)
    if not remaining:
        return []
    return _rebase(task, plan, remaining, always=False, strict=strict)


def expand_fanout(task: Any, tasks_dir: Path, items_by_node: dict[str, list[dict]],
                  *, strict: bool = True) -> list:
    """Append the phases that were withheld pending a fan-out's item list.

    ``items_by_node`` maps a fan-out node id to the items it should become — one
    subtask per item, no cap. Returns the appended phases (empty if there was
    nothing left to add).

    Phases already in the task are skipped rather than duplicated, so calling
    this twice with the same items is a no-op instead of a second copy of the
    work.

    B5 — through the plan-change queue: the expansion is recorded as a
    ``fanout`` entry (with its base_rev and items) and applied by
    ``plan_queue.apply_fanout``, the same writer the engine's drain uses.
    """
    from okuro.orchestrator import plan_queue

    if not fanout_phases(task, tasks_dir, items_by_node, strict=strict):
        logger.info("task %s: fan-out expansion had nothing new to append",
                    getattr(task, "id", "?"))
        return []
    entry = plan_queue.enqueue_fanout(task, tasks_dir, items_by_node)
    phases = plan_queue.apply_fanout(task, entry, tasks_dir, strict=strict)
    logger.info("task %s: fan-out expanded — appended %d phase(s), %d subtask(s)",
                getattr(task, "id", "?"), len(phases),
                sum(len(p.subtasks) for p in phases))
    return phases


def collect_fanout_items(task: Any, tasks_dir: Path) -> dict[str, list[dict]]:
    """Items for every pending fan-out whose source artifact is on disk.

    A fan-out node declares WHERE its list comes from, so expansion needs no
    per-workflow code::

        "fan_out": {"over": "topics",
                    "items_from": "topic-map.json",   # in the task's artifacts/
                    "items_key": "topics"}            # optional key inside it

    The file must hold a JSON array, or an object containing one under
    ``items_key``. Each item must be an object — its fields become ``{item.*}``
    placeholders in the node's brief, so a bare list of strings has nothing to
    substitute and is skipped with a warning rather than silently producing
    subtasks whose prompts still contain braces.

    A fan-out with no ``items_from``, or whose file is missing or unparseable, is
    simply absent from the result: expansion waits. That is deliberate — the
    upstream subtask may not have finished writing it yet, and guessing would
    fan out over the wrong list.
    """
    import json

    pending = pending_fanouts(task, tasks_dir)
    if not pending:
        return {}

    artifacts = Path(tasks_dir) / getattr(task, "id", "") / "artifacts"
    out: dict[str, list[dict]] = {}
    for node_id, spec in pending.items():
        src = (spec or {}).get("items_from")
        if not src:
            logger.debug("fan-out %r declares no items_from — expansion stays manual", node_id)
            continue
        path = artifacts / str(src)
        if not path.exists():
            logger.debug("fan-out %r waiting for %s", node_id, path)
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            logger.warning("fan-out %r: %s is not readable JSON (%s) — waiting",
                           node_id, path, exc)
            continue
        key = (spec or {}).get("items_key")
        items = data.get(key) if (key and isinstance(data, dict)) else data
        if not isinstance(items, list) or not items:
            logger.warning("fan-out %r: %s holds no usable list%s — waiting",
                           node_id, path, f" under {key!r}" if key else "")
            continue
        if not all(isinstance(i, dict) for i in items):
            logger.warning("fan-out %r: %s must be a list of OBJECTS — their fields "
                           "become {item.*} placeholders — waiting", node_id, path)
            continue
        out[node_id] = items
    return out


def auto_expand(task: Any, tasks_dir: Path, *, strict: bool = True) -> list:
    """Expand any fan-out whose items have appeared, right now.

    Returns the appended phases, or ``[]`` when there is nothing to do — which is
    the overwhelmingly common case, so this stays cheap: it does no work at all
    for a task with no workflow or no pending fan-out.

    B5 — the ENGINE does not call this: its work loop enqueues fan-outs and
    applies them in queue order (``plan_queue.drain``). This is the direct
    form for callers outside a run.
    """
    if not _workflow_id(task):
        return []
    items = collect_fanout_items(task, tasks_dir)
    if not items:
        return []
    return expand_fanout(task, tasks_dir, items, strict=strict)


def _not_started(st) -> bool:
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    return st.status in SUPERSEDEABLE_STATUSES


def _follow_up_dicts(task: Any) -> list[dict]:
    """The owner's follow-up steps not started yet, as phase dicts — carried
    into a newer workflow revision (a plan change keeps the follow-up, P03).
    Ids are moved out of the way; ``_rebase`` numbers them."""
    from okuro.orchestrator.plan_queue import follow_up_phase_ids
    from okuro.orchestrator.state import _subtask_to_dict

    keep = follow_up_phase_ids(task)
    out: list[dict] = []
    tmp = 900000
    for p in getattr(task, "phases", None) or []:
        if p.id not in keep:
            continue
        subs = [st for st in p.subtasks if _not_started(st)]
        if not subs:
            continue
        tmp += 1
        ids = {st.id: f"{tmp}.{n}" for n, st in enumerate(subs, 1)}
        dicts = []
        for st in subs:
            d = _subtask_to_dict(st)
            d.update(id=ids[st.id], status="pending", phase=tmp,
                     dependencies=[ids.get(x, f"{_SENTINEL}|{x}")
                                   for x in st.dependencies or []])
            dicts.append(d)
        out.append({"id": tmp, "name": p.name, "subtasks": dicts,
                    **({"serialize": True} if p.serialize else {})})
    return out


def workflow_fix_phases(task: Any, tasks_dir: Optional[Path], rev: int, *,
                        strict: bool = True) -> list:
    """The plan for the steps not started yet, from revision ``rev`` of the
    task's workflow — computed, not written.

    Compiled from that revision's snapshot (items of fan-outs already
    expanded included). A node that already ran (any status other than not
    started / superseded) is history and is left out; the owner's follow-up
    steps not started yet are carried behind it. Numbered above the plan's
    last phase. Empty when the revision leaves nothing to run."""
    from okuro.orchestrator.flow_compiler import compile_flow
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    doc = load_revision(task, rev, tasks_dir)
    if doc is None:
        raise ValueError(f"workflow revision v{rev} of task {getattr(task, 'id', '?')} "
                         "has no snapshot")
    plan = compile_flow(doc, params=_params(task, tasks_dir),
                        fanout=_applied_fanout_items(task))
    ran = {st.node_id for p in (getattr(task, "phases", None) or []) for st in p.subtasks
           if getattr(st, "node_id", "") and st.status not in SUPERSEDEABLE_STATUSES
           and st.status != "superseded"}
    remaining = []
    for ph in plan["phases"]:
        subs = [st for st in ph.get("subtasks") or [] if st.get("_node_id") not in ran]
        if not subs:
            continue
        out = {**ph, "subtasks": subs}
        if len(subs) != len(ph.get("subtasks") or []):
            out.pop("decision_gate", None)
        remaining.append(out)
    carried = _follow_up_dicts(task)
    if not remaining and not carried:
        return []
    return _rebase(task, plan, remaining + carried,
                   always=True, strict=strict)


def same_remaining(task: Any, phases: list) -> bool:
    """True when ``phases`` would run exactly the drawn steps not started yet
    (same node, role, brief, criteria, job) — a newer revision that changes
    nothing still to run is not worth a question."""
    def key(st):
        return (st.node_id, st.role, st.description, tuple(st.acceptance_criteria or []),
                repr(st.job or {}), tuple(st.outputs or []))

    now = sorted(key(st) for p in (getattr(task, "phases", None) or [])
                 for st in p.subtasks if _not_started(st))
    new = sorted(key(st) for p in phases for st in p.subtasks)
    return now == new


def unrun_nodes_changed(task: Any, tasks_dir: Optional[Path], rev: int) -> bool:
    """True when revision ``rev`` changes a drawn node this run has not
    planned yet (a fan-out still waiting for its list, its dependents), or
    adds / removes one — ``same_remaining`` only sees the planned steps."""
    new = load_revision(task, rev, tasks_dir)
    old = pinned_workflow(task, tasks_dir)
    if new is None or old is None:
        return True
    planned = {st.node_id for p in (getattr(task, "phases", None) or [])
               for st in p.subtasks if getattr(st, "node_id", "")}

    def nodes(doc):
        return {str(n.get("id")): n.get("data") or {}
                for n in ((doc.graph or {}).get("nodes") or []) if str(n.get("id")) not in planned}

    def edges(doc):
        return sorted((str(e.get("source")), str(e.get("target")))
                      for e in ((doc.graph or {}).get("edges") or []))

    return nodes(new) != nodes(old) or edges(new) != edges(old)


def describe_workflow(task: Any) -> str:
    """One line for logs and the planning banner. Empty when not workflow-driven."""
    wf_id = _workflow_id(task)
    if not wf_id:
        return ""

    doc = pinned_workflow(task)
    if doc is None:
        return f"workflow '{wf_id}' (MISSING)"
    return f"workflow '{doc.name}' ({doc.node_count} nodes)"
