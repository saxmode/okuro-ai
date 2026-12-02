# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Storage for MANUALLY ARRANGED orchestrator workflows — the second
#   binding of the shared GraphDocStore, over its OWN tables. Same mechanism as
#   okuro-flow, no shared rows, so a workflow can never surface in /flow.
# index: WorkflowConflict | WorkflowDoc | list_workflows | save_workflow
#   | get_workflow | delete_workflow | history | events | folders
#   | bundled_workflows_dir | install_bundled_workflows | refresh_bundled_workflows
# AGENT_HEADER_END -->
"""Drawn-workflow storage.

okuro has two kinds of workflow: the LLM-decomposed one the orchestrator plans on
the fly, and the manually arranged one a human (or an agent) draws — a node graph
carrying a role, prompt and acceptance criteria per node, compiled to a plan by
``okuro.orchestrator.flow_compiler``.

This module stores the second kind. It is a thin binding of
``okuro.graphdoc.GraphDocStore``, exactly as ``okuro.flow_designer.storage`` is,
so both get history, restore, the clobber guard and the live change feed from ONE
implementation.

**Separate tables, on purpose.** okuro-flow (``/flow``) is a standalone
visualizer of complex information and must not be corrupted by orchestration
semantics. Because workflows live in their own tables rather than behind a
``kind`` filter, a workflow appearing in the ``/flow`` gallery is not a bug that
can happen — the query would have to name the wrong table.

Node semantics live in the graph JSON and are interpreted only by the compiler;
this layer stays as dumb about them as okuro-flow is about its diagrams.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from okuro.fsutil import is_data_entry, rejection_reason
from okuro.graphdoc.store import Folder, GraphConflict, GraphDoc, GraphDocStore, slugify
from okuro.orchestrator.yamlfast import yload

logger = logging.getLogger("okuro.orchestrator.workflow_store")


class WorkflowConflict(GraphConflict):
    """Raised when a save would empty a populated workflow without explicit
    intent. Carries the current doc as ``.current``."""


class WorkflowDoc(GraphDoc):
    """One drawn workflow. ``graph`` is the full ReactFlow payload; subtask
    semantics live in each node's ``data`` (see ``flow_compiler``)."""


_store = GraphDocStore(
    "orchestrator_workflows",
    folders_table="orchestrator_workflow_folders",
    doc_cls=WorkflowDoc,
    conflict_cls=WorkflowConflict,
)


def list_workflows() -> list[WorkflowDoc]:
    return _store.list_docs()


def get_workflow(workflow_id: str) -> WorkflowDoc | None:
    return _store.get_doc(workflow_id)


def save_workflow(
    *,
    id: str | None = None,
    name: str,
    description: str = "",
    graph: dict[str, Any] | None = None,
    origin: str = "",
    base_rev: int | None = None,
    allow_empty: bool = False,
) -> WorkflowDoc:
    """Upsert a drawn workflow. Same guarantees as okuro-flow: last-write-wins,
    every overwrite snapshots the prior graph, and emptying a populated workflow
    requires ``allow_empty`` (raising ``WorkflowConflict`` otherwise)."""
    return _store.save_doc(
        id=id, name=name, description=description, graph=graph,
        origin=origin, base_rev=base_rev, allow_empty=allow_empty,
    )


def delete_workflow(workflow_id: str, *, origin: str = "") -> bool:
    return _store.delete_doc(workflow_id, origin=origin)


def list_history(workflow_id: str, limit: int = 50) -> list[dict]:
    return _store.list_history(workflow_id, limit)


def history_graph(workflow_id: str, seq: int) -> dict | None:
    return _store.history_graph(workflow_id, seq)


def restore_history(workflow_id: str, seq: int, *, origin: str = "") -> WorkflowDoc:
    return _store.restore_history(workflow_id, seq, origin=origin)


def events_since(seq: int) -> list[dict]:
    return _store.events_since(seq)


def latest_seq() -> int:
    return _store.latest_seq()


def list_folders() -> list[Folder]:
    return _store.list_folders()


def create_folder(name: str, parent_id: str | None = None) -> Folder:
    return _store.create_folder(name, parent_id)


def update_folder(folder_id: str, *, name: str | None = None,
                  parent_id: str | None = ...) -> Folder:
    return _store.update_folder(folder_id, name=name, parent_id=parent_id)


def delete_folder(folder_id: str) -> bool:
    return _store.delete_folder(folder_id)


def set_workflow_folder(workflow_id: str, folder_id: str | None, *,
                        origin: str = "") -> WorkflowDoc | None:
    return _store.set_doc_folder(workflow_id, folder_id, origin=origin)


def compile_workflow(workflow_id: str, **kwargs) -> dict:
    """Load a drawn workflow and compile it to an orchestrator plan dict.

    Convenience seam so callers do not have to know that storage and compilation
    are separate concerns. Raises ``ValueError`` if the workflow is missing, and
    ``FlowCompileError`` if the graph is not a valid workflow.
    """
    from okuro.orchestrator.flow_compiler import compile_flow

    doc = get_workflow(workflow_id)
    if doc is None:
        raise ValueError(f"workflow '{workflow_id}' not found")
    return compile_flow(doc, **kwargs)


#: A shipped workflow must say WHO it is and WHAT it runs. Same structural
#: predicate the recurring loader uses on its own directory, for the same
#: reason: `Path.glob` does not implement the shell's hidden-file rule, so a
#: cortex `.okuro-index.yaml` sidecar matches `*.yaml`, and a stem gives it a
#: plausible id. That sidecar became a canon tool in 2026-07-28 and a
#: scheduled recurring job in 2026-09-17. This is the fourth directory to
#: need the rule and it is imported, not restated.
_WORKFLOW_REQUIRED = ("name", "graph")


def bundled_workflows_dir() -> Path:
    """The drawn workflows that SHIP with okuro.

    Resolved through ``importlib.resources``, like
    ``recurring.bundled_defs_dir``, so the lookup works in a wheel as well as
    in an editable checkout.
    """
    try:
        from importlib.resources import files
        return Path(str(files("okuro.orchestrator").joinpath("workflow_defs")))
    except Exception:  # noqa: BLE001 — unusual install shapes
        return Path(__file__).parent / "workflow_defs"


def install_bundled_workflows() -> list[str]:
    """Put the shipped workflows into the store. Never overwrite one.

    **Why an install step and not a read from the package at runtime.** A
    workflow is editable: the designer surface saves revisions, the store
    keeps history, and the clobber guard protects a populated graph. Reading
    the shipped copy at compile time would mean the canvas showed something
    the run did not use.

    **Never overwrite** follows from that, and it is the same rule
    ``install_bundled_defs`` keeps for the same reason: once the row exists it
    belongs to whoever owns the machine. They may have retuned a prompt or
    tightened an acceptance criterion, and an upgrade that silently reinstated
    the shipped graph would undo it with no message. A shipped workflow whose
    graph CHANGED is a migration somebody has to decide on, not a row write.

    So a deploy that needs the newer graph deletes the row first, or saves the
    new one under a new id. Both are deliberate acts, which is the point.

    Returns the ids actually installed, so a caller can say "1 new" rather
    than "done".
    """
    src = bundled_workflows_dir()
    if not src.is_dir():
        return []
    installed: list[str] = []
    for yaml_file in sorted(src.glob("*.yaml")):
        # (1) Is it even a candidate filename. General rule before specific,
        # and free: no read, no parse.
        if not is_data_entry(yaml_file, suffixes=(".yaml", ".yml")):
            logger.info(
                "Skipping %s: a dotfile is never a workflow definition "
                "(cortex writes .okuro-index.yaml into every directory it "
                "indexes, including this one)", yaml_file.name,
            )
            continue
        try:
            data = yload(yaml_file.read_text()) or {}
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("Skipping bundled workflow %s: %s", yaml_file.name, exc)
            continue

        # (2) Is it a workflow at all.
        reason = rejection_reason(data, require_all=_WORKFLOW_REQUIRED)
        if reason:
            logger.warning(
                "Skipping %s in %s: not a workflow — %s",
                yaml_file.name, src, reason,
            )
            continue

        wf_id = str(data.get("id") or yaml_file.stem)

        # (3) Is there anything to do. Asked AFTER the parse rather than
        # before it, which is the opposite of `install_bundled_defs` and is
        # deliberate: this check is a database read, not a `Path.exists`, so
        # the parse is the cheaper of the two and ordering it first keeps the
        # common no-op case off the store.
        if get_workflow(wf_id) is not None:
            continue

        # (4) Would a RUN accept it. INSTALL CHECK = RUN CHECK (O1).
        refusal = _run_refusal(data)
        if refusal:
            logger.error(
                "NOT installing %s: a run would refuse it (%s), so installing "
                "it would create a workflow that fails at dispatch and never "
                "says why", yaml_file.name, refusal,
            )
            continue

        try:
            save_workflow(
                id=wf_id,
                name=str(data.get("name") or wf_id),
                description=str(data.get("description") or ""),
                graph=data.get("graph") or {},
                origin=BUNDLED_ORIGIN,
            )
            installed.append(wf_id)
        except Exception as exc:  # noqa: BLE001 — one workflow, not the install
            logger.warning("Could not install workflow %s: %s", wf_id, exc)
    return installed


#: Store origins written by the installer itself. A row whose history holds
#: only these was never edited by anyone — see ``refresh_bundled_workflows``.
BUNDLED_ORIGIN = "bundled"
BUNDLED_REFRESH_ORIGIN = "bundled-refresh"


def _run_refusal(data: dict) -> str:
    """Why a RUN would refuse this shipped definition ("" = it would not).

    A workflow that cannot become a plan is a schedule that fails at dispatch
    with a FlowCompileError and a task directory nobody asked for. This used
    to call ``compile_flow`` alone, with no role index — weaker than the run,
    which calls ``to_phases(strict=True)`` through
    ``workflow_run.phases_for_task``. The gap was not hypothetical: the
    shipped roles-structure flow installed cleanly and its first scheduled run
    (task-rec-20261001-020000-structure-watch) failed at planning on three
    strict warnings. So the install runs the run's own conversion, strict,
    against the live role index.

    One deliberate difference: an EMPTY roles table (a fresh install, seeded
    later) validates every drawn role as known. A workflow naming a role that
    is seeded afterwards is not a broken workflow, and every OTHER strict
    check still runs.
    """
    from okuro.orchestrator.config import load_role_index
    from okuro.orchestrator.flow_compiler import compile_flow, to_phases

    try:
        plan = compile_flow(data.get("graph") or {})
        role_index = load_role_index() or {
            st.get("role"): {}
            for ph in plan.get("phases") or []
            for st in ph.get("subtasks") or []
        }
        to_phases(plan, role_index=role_index, strict=True)
    except Exception as exc:  # noqa: BLE001 — FlowCompileError and any crash
        return str(exc) or type(exc).__name__
    return ""


def _owner_edited(wf_id: str) -> bool:
    """True when anyone but the installer ever saved this row: every
    overwrite snapshots the prior graph into history tagged with the NEW
    save's origin, so a history row with any other origin (the designer,
    the API, a restore, an empty origin) is an edit by someone."""
    return any(str(h.get("origin") or "") not in (BUNDLED_ORIGIN, BUNDLED_REFRESH_ORIGIN)
               for h in list_history(wf_id, limit=500))


def refresh_bundled_workflows(only: tuple[str, ...] = ()) -> dict[str, list[str]]:
    """Bring stored rows of SHIPPED workflows up to the shipped graph — but
    only rows nobody edited. ``install_bundled_workflows`` never overwrites,
    so a shipped change (an invariant on a gate, a node flag) otherwise never
    reaches a machine that installed the older version.

    For each shipped workflow already in the store whose graph differs:

    * never edited (history holds only installer origins) and a run would
      accept the new graph → saved with origin ``bundled-refresh``. The store
      snapshots the old graph first, so the refresh is reversible from the
      designer's history.
    * edited by the owner → NOT touched; reported (log WARNING + the return
      value) so the owner can decide — their edit wins over any upgrade.

    ``only`` = these workflow ids alone (a caller that needs one current
    graph does not refresh the others as a side effect).

    Returns ``{"refreshed": [...], "owner_edited": [...], "refused": [...]}``.
    Never raises for one workflow.
    """
    out: dict[str, list[str]] = {"refreshed": [], "owner_edited": [], "refused": []}
    src = bundled_workflows_dir()
    if not src.is_dir():
        return out
    for yaml_file in sorted(src.glob("*.yaml")):
        if not is_data_entry(yaml_file, suffixes=(".yaml", ".yml")):
            continue
        try:
            data = yload(yaml_file.read_text()) or {}
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("Skipping bundled workflow %s: %s", yaml_file.name, exc)
            continue
        if rejection_reason(data, require_all=_WORKFLOW_REQUIRED):
            continue
        wf_id = str(data.get("id") or yaml_file.stem)
        if only and wf_id not in only:
            continue
        try:
            doc = get_workflow(wf_id)
            if doc is None or (doc.graph or {}) == (data.get("graph") or {}):
                continue
            if _owner_edited(wf_id):
                # The checkout's copy, not this process's: a deploy runs this
                # from a serving tree that is pruned two deploys later.
                from okuro.system.serving import checkout_path
                logger.warning(
                    "workflow %s differs from the shipped version but was edited "
                    "by its owner — NOT refreshed. Compare it with %s and decide.",
                    wf_id, checkout_path(yaml_file))
                out["owner_edited"].append(wf_id)
                continue
            refusal = _run_refusal(data)
            if refusal:
                logger.error("NOT refreshing %s: a run would refuse the shipped graph (%s)",
                             wf_id, refusal)
                out["refused"].append(wf_id)
                continue
            save_workflow(id=wf_id, name=str(data.get("name") or wf_id),
                          description=str(data.get("description") or ""),
                          graph=data.get("graph") or {}, origin=BUNDLED_REFRESH_ORIGIN)
            out["refreshed"].append(wf_id)
        except Exception as exc:  # noqa: BLE001 — one workflow, not the refresh
            logger.warning("Could not refresh workflow %s: %s", wf_id, exc)
    return out


__all__ = [
    "WorkflowConflict", "WorkflowDoc", "Folder", "slugify",
    "list_workflows", "get_workflow", "save_workflow", "delete_workflow",
    "list_history", "history_graph", "restore_history", "events_since", "latest_seq",
    "list_folders", "create_folder", "update_folder", "delete_folder",
    "set_workflow_folder", "compile_workflow",
    "bundled_workflows_dir", "install_bundled_workflows", "refresh_bundled_workflows",
]
