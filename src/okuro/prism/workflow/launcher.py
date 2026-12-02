# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Start the "prism-deck" orchestrator workflow for one artifact and its
#   readers — the ONE build path (ruling R4). Re-seeds a stale stored graph with
#   a recorded reason, refuses a graph a run would trip on, starts the engine
#   with --workflow prism-deck, returns the task id + link. Behind the seal and
#   NOT wired to any product door yet (P1.6 = B).
# index: TASK_LINK | graph_defects | ensure_current_graph | workflow_params |
#   launch (engine start: orchestrator.workflow_start)
# AGENT_HEADER_END -->
"""Launch the prism-deck workflow.

Until this existed nothing could start a drawn workflow from code: only the
engine CLI (``--workflow``) and recurring definitions set a task's workflow id,
and ``POST /api/tasks`` / ``orchestrator_create`` do not forward one. Measured
2026-09-22, the stored graph had also gone stale: rev 34 from 2026-07-26, every
prompt still pointing at the deleted ``~/.okuro/TOOL-PROTOCOL.md``, and an
assemble step bound to no save tool — because ``seed_prism_workflow`` never
overwrites, so no code fix to the graph since July had reached the store.

**Behind the seal, not wired in.** The owner ruled seal-first (P1.6 = B): the five
product doors of the retired compiler refuse under ``prism.strict``, and none of
them calls this yet. The switch lands after P1.1-P1.3 plus one proven end-to-end
workflow deck.

**It runs the reviewed graph.** A stored graph that differs from
``prism_workflow_graph()`` is overwritten before every launch — a designer edit
included — with a revision bump and the reason recorded as the save's origin.
The replaced revision stays restorable from the workflow history. A launch that
ran whatever happened to be stored is how a July run executed a graph no code
review had seen.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Optional

from okuro.orchestrator.workflow_start import TASK_LINK, start_workflow
from okuro.prism.workflow.orchestration import (
    OPEN_CALL,
    PARAMS,
    PRISM_WORKFLOW_ID,
    prism_workflow_graph,
    seed_prism_workflow,
)

logger = logging.getLogger(__name__)

_RISKS = ("none", "medium", "high")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _nodes(graph: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(n.get("id")): (n.get("data") or {}) for n in graph.get("nodes") or []}


def graph_defects(graph: dict[str, Any]) -> list[str]:
    """What would make a run of this graph go wrong — each one a defect a real
    run hit, or the reason one would. Empty means safe to launch."""
    out: list[str] = []
    nodes = _nodes(graph)
    for nid, data in nodes.items():
        blob = json.dumps(data)
        prompt = str(data.get("prompt") or "")
        if "TOOL-PROTOCOL" in blob:
            out.append(f"{nid}: points at the deleted ~/.okuro/TOOL-PROTOCOL.md")
        if "prism_deck_open" in prompt and OPEN_CALL not in prompt:
            out.append(f"{nid}: opens the run without the bound call, so it can "
                       "open a different, empty run")
        unknown = sorted(set(_PLACEHOLDER.findall(blob)) - set(PARAMS))
        if unknown:
            out.append(f"{nid}: placeholders no launch fills: {unknown}")
    assemble = nodes.get("assemble")
    if assemble is None:
        out.append("assemble: missing — nothing saves the deck")
    else:
        # task-20260727-005417: an assemble brief bound to no save tool made the
        # agent improvise with legacy tools, and content-only criteria passed it.
        if "prism_deck_assemble" not in str(assemble.get("prompt") or ""):
            out.append("assemble: not bound to prism_deck_assemble")
        if not any("store='deck2'" in str(c) for c in assemble.get("acceptance_criteria") or []):
            out.append("assemble: no destination assertion (store='deck2' + path)")
    return out


def ensure_current_graph():
    """The stored prism-deck workflow, re-seeded first if it is missing or is
    not the reviewed definition. Returns ``(doc, reseeded)`` where ``reseeded``
    is ``None`` or ``{from_rev, to_rev, reason}``."""
    from okuro.orchestrator.workflow_store import get_workflow

    code = prism_workflow_graph()
    stored = get_workflow(PRISM_WORKFLOW_ID)
    if stored is not None and stored.graph == code:
        return stored, None
    if stored is None:
        reason = "launch: seeded a missing graph"
    else:
        old, new = _nodes(stored.graph), _nodes(code)
        changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
        reason = (f"launch: stored rev {stored.rev} was not the reviewed graph "
                  f"(changed nodes: {', '.join(changed) or 'edges/layout'})")
        defects = graph_defects(stored.graph)
        if defects:
            reason += f"; defects: {'; '.join(defects)}"
    doc = seed_prism_workflow(overwrite=True, reason=reason)
    logger.info("prism workflow re-seeded to rev %d — %s", doc.rev, reason)
    return doc, {"from_rev": stored.rev if stored else None, "to_rev": doc.rev,
                 "reason": reason}


def workflow_params(artifact_id: str, recipients: list[str], *, brand: str = "",
                    kit: str = "") -> dict[str, str]:
    """The run's ``--workflow-param`` values, one per :data:`PARAMS` name."""
    return {
        "artifact": artifact_id,
        "who": ", ".join(recipients),
        "recipients": json.dumps(recipients, ensure_ascii=False),
        "brand": brand,
        "kit": kit,
    }


def launch(artifact_id: str, recipients: list[str], *, brand: str = "", kit: str = "",
           auto_approve_risk: str = "none",
           spawn: Optional[Callable[[list[str], str], Any]] = None) -> dict[str, Any]:
    """Start the prism-deck workflow for ``artifact_id`` and its ``recipients``.

    ``brand`` styles the run (it is part of the run id every node opens);
    ``kit`` paints the saved deck (empty = okuro-ds). Returns
    ``{task_id, url, workflow_id, workflow_rev, reseeded}``; ``url`` is the
    task's page, where the run's gates are approved and its deck link appears.
    ``spawn(cmd, task_id)`` defaults to the orchestrator's supervised spawn.
    """
    artifact_id = str(artifact_id or "").strip()
    if not artifact_id:
        raise ValueError("artifact_id required — the deck's source artifact")
    readers = [str(r).strip() for r in (recipients or []) if str(r).strip()]
    if not readers:
        raise ValueError("at least one recipient required")
    if auto_approve_risk not in _RISKS:
        raise ValueError(f"auto_approve_risk must be one of {_RISKS}")

    doc, reseeded = ensure_current_graph()
    defects = graph_defects(doc.graph)
    if defects:
        raise RuntimeError(f"prism-deck rev {doc.rev} is not safe to run: {'; '.join(defects)}")

    params = workflow_params(artifact_id, readers, brand=(brand or "").strip(),
                             kit=(kit or "").strip())
    # O3 — the one generic start path (orchestrator.workflow_start). It runs the
    # same strict compile the engine will, then the engine's new-task branch
    # with --workflow. NO --yes: autonomy is the workflow's run_policy (F5),
    # applied by state.create_task like every other start; the headless
    # engine auto-approves the compiled plan without it.
    out = start_workflow(PRISM_WORKFLOW_ID, params,
                         title=f"Prism deck: artifact {params['artifact']} for {params['who']}",
                         auto_approve_risk=auto_approve_risk, spawn=spawn,
                         source="prism")
    logger.info("prism-deck rev %d launched as %s for artifact %s", doc.rev,
                out["task_id"], artifact_id)
    return {"task_id": out["task_id"], "url": out["url"],
            "workflow_id": PRISM_WORKFLOW_ID, "workflow_rev": doc.rev,
            "reseeded": reseeded}
