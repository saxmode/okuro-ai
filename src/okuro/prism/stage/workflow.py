# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The "prism-motion" orchestrator workflow — ONE node, one agent loop that
#   takes an opened run and follows the method end to end with the prism_stage tools —
#   and its launcher (open the run, start through the orchestrator's generic path).
# index: WORKFLOW_ID | ROLE | PARAMS | BEATS_ID | motion_workflow_graph | beats_workflow_graph | GRAPHS |
#   seed_motion_workflow | launch
# AGENT_HEADER_END -->
"""The prism-motion workflow.

One node on purpose. The owner's ruling (2026-07-26, twice) is an agent loop with
tools, never stations that hand each other serialized state: the mind that read the
reader must still hold the reader when it chooses the pictures. Verification is the
one other mind, and it is a tool call to another model family, not a node.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

WORKFLOW_ID = "prism-motion"
WORKFLOW_NAME = "Prism motion deck"
ROLE = "prism-motion-author"
PARAMS = ("run",)

PROMPT = (
    "Build a prism motion deck for each reader of run {run}.\n\n"
    "1. Call prism_stage_open(run_id='{run}'). It returns the run folder, the reader folders and THE METHOD.\n"
    "2. Follow the method yourself, end to end, as one continuous line of thought: the research when the run has "
    "only a brief, the decisions, facts, each reader's ledger and beat sheet, the scenes, prism_stage_build and "
    "prism_stage_check until every gate passes, prism_stage_factcheck and a ruling on every flag with "
    "prism_stage_rule, at most two fact-check rounds.\n"
    "3. Finish with prism_stage_page and report the page path.\n\n"
    "Nobody is asked anything: the owner gave what and to whom, every other decision is yours, written down with "
    "its evidence. Never delete a file. Never put anything about a reader as a person on screen or in speech."
)


BEATS_ID = "prism-motion-beats"
BEATS_NAME = "Prism motion deck · beat sheet only"
BEATS_PROMPT = (
    "Write the beat sheet for each reader of run {run} — a measured experiment rebuilds only up to here.\n\n"
    "1. Call prism_stage_open(run_id='{run}'). It returns the run folder, the reader folders and THE METHOD, which "
    "ends with the beat sheet for this run.\n"
    "2. Follow it yourself as one continuous line of thought: the decisions, each reader's ledger (prism_stage_reader "
    "first), the beat sheet and the editorial pass. facts.txt is given: never renumber or change it.\n"
    "3. Stop there: no scenes, no build, no checks. Report what the method's last step asks.\n\n"
    "Nobody is asked anything. Never delete a file. Never put anything about a reader as a person on screen or "
    "in speech."
)


def _node(prompt: str, *, phase_name: str, deliverable: str, hours: float, criteria: list[str],
          outputs: list[str], artifact: str) -> dict[str, Any]:
    return {
        "id": "deck", "position": {"x": 0, "y": 0},
        "data": {
            "kind": "subtask", "phase": 1, "role": ROLE,
            # Motion design is the job: the strategic tier, and a working budget, not the 60-minute session clock.
            # Our own gates (render check, cross-family fact check) are the review; the engine's stays advisory.
            "complexity": "strategic", "wall_budget_h": hours, "review": "advisory", "no_replan": True,
            "deliverable": deliverable, "phase_name": phase_name,
            "prompt": prompt, "artifact_name": artifact, "outputs": outputs, "acceptance_criteria": criteria,
        },
    }


def motion_workflow_graph() -> dict[str, Any]:
    node = _node(PROMPT, phase_name="One agent builds a motion deck for every reader",
                 deliverable="a checked motion deck for every reader", hours=8, artifact="motion-deck-results",
                 outputs=["results page"], criteria=[
                     "prism_stage_check passed (all gates 0, beat sheet unchanged) for every reader's deck",
                     "prism_stage_factcheck ran at least once per reader and every flag has a ruling",
                     "No ruling is left 'open' without a stated reason",
                     "prism_stage_page wrote the results page and the final message names its path",
                 ])
    return {"run_policy": {"auto_approve_risk": "medium"}, "nodes": [node], "edges": []}


def beats_workflow_graph() -> dict[str, Any]:
    node = _node(BEATS_PROMPT, phase_name="One agent writes a beat sheet for every reader",
                 deliverable="a beat sheet for every reader", hours=1.5, artifact="beat-sheets",
                 outputs=["beat sheets"], criteria=[
                     "Every reader folder holds ledger.txt, show.js and meta.json",
                     "facts.txt is unchanged",
                     "The ledger names every operation from prism_stage_reader and how the beat sheet carries it",
                 ])
    return {"run_policy": {"auto_approve_risk": "medium"}, "nodes": [node], "edges": []}


GRAPHS = {WORKFLOW_ID: (WORKFLOW_NAME, motion_workflow_graph,
                        "One agent turns a source and its readers into presenter-paced motion decks on okuro.stage: "
                        "reader model, beat sheet, authored scenes, render gates, a fact check by another model "
                        "family, a results page."),
          BEATS_ID: (BEATS_NAME, beats_workflow_graph,
                     "The same agent and method, ending with the beat sheet: what a measured experiment rebuilds "
                     "for its noise floor and its arms.")}


def seed_motion_workflow(*, overwrite: bool = False, reason: str = "", workflow_id: str = WORKFLOW_ID):
    """Ensure the workflow exists in the store (an existing human edit is left alone unless ``overwrite``)."""
    from okuro.orchestrator.workflow_store import get_workflow, save_workflow

    existing = get_workflow(workflow_id)
    if existing is not None and not overwrite:
        return existing
    name, graph, description = GRAPHS[workflow_id]
    return save_workflow(
        id=workflow_id, name=name, description=description, graph=graph(),
        origin=f"prism-motion-seed: {reason}" if reason else "prism-motion-seed", allow_empty=False)


def launch(*, run_id: str = "", artifact_id: str = "", source_path: str = "", brief: str = "",
           readers: list | None = None, recipients: list | None = None, kit: str = "", purpose: str = "",
           facts_path: str = "", scope: str = "deck", replica: int = 0, label: str = "",
           spawn: Optional[Callable[[list[str], str], Any]] = None) -> dict[str, Any]:
    """Open the run (or take an open one), seed its workflow (the deck, or the beat sheet only) when the stored
    graph differs from this definition, start it, and record the task on the run."""
    from okuro.orchestrator.workflow_start import start_workflow
    from okuro.prism.stage import runs

    run = runs.load_run(run_id) if run_id else runs.open_run(
        artifact_id=artifact_id, source_path=source_path, brief=brief, readers=readers, recipients=recipients,
        kit=kit, purpose=purpose, facts_path=facts_path, scope=scope, replica=replica, label=label)
    wid = BEATS_ID if run.scope == "beats" else WORKFLOW_ID
    doc = seed_motion_workflow(workflow_id=wid)
    if doc.graph != GRAPHS[wid][1]():
        doc = seed_motion_workflow(overwrite=True, reason="stored graph differs from the reviewed definition",
                                   workflow_id=wid)
    names = json.loads((run.dir / "run.json").read_text())["readers"]
    what = "beat sheet" if wid == BEATS_ID else "motion deck"
    out = start_workflow(wid, {"run": run.run_id}, title=f"Prism {what} for {', '.join(names.values())}",
                         spawn=spawn, source="prism")
    runs.set_task(run, out["task_id"], out["url"])
    return {"run_id": run.run_id, "task_id": out["task_id"], "url": out["url"], "workflow_id": wid,
            "workflow_rev": doc.rev}
