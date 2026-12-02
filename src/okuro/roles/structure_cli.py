# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The one reachable surface of the structural update pipeline — poll,
#   plan, dry-run, implement, verify, each printing one JSON object so a flow
#   subtask can read an artifact id out of stdout.
# index: structure | poll | plan | dry_run | implement | verify
# AGENT_HEADER_END -->
"""``okuro roles structure …`` — how a flow subtask reaches the pipeline.

WHY THIS EXISTS AT ALL. S5 deleted the nine ``roles_actions_*`` MCP verbs
together with the state machine behind them, and left the pipeline as plain
functions in :mod:`okuro.roles.structural_update`. Measured on main
2026-10-01: after that deletion NOTHING reaches those functions. There is no
MCP verb, no CLI command and no API route — ``structural_update`` is named in
exactly two files in the tree, itself and a comment in
``sense/tool_tiers.py`` explaining that the verbs are gone.

The replacement was always going to be "a flow drives it". But the
orchestrator has no deterministic subtask kind: ``kind: command`` is a
property of a whole RECURRING DEFINITION (``orchestrator/recurring.py``), not
of a subtask, and every subtask in every plan is dispatched to an LLM
subagent. So the flow's plan, implement and verify nodes are subagents, and a
subagent reaches Python through its shell. Handing it
``python -c "from okuro.roles.structural_update import implement; …"`` in a
prompt would make the call signature part of the prompt — a contract nothing
can test and every prompt edit can break.

A command is the seam instead. It is testable, it is the same shape the
scheduler already uses for a command definition, and the node prompt names an
argv rather than an import.

ONE JSON OBJECT ON STDOUT, ALWAYS, INCLUDING ON A REFUSAL. The caller is an
agent that has to put an artifact id into the next step's argv, and a refusal
carrying an exit code but no machine-readable reason forces it to parse
English. ``ok`` says which happened; the exit code says the same thing to the
scheduler. A refusal is exit 2, an unexpected error exit 1, so "the pipeline
said no" and "the pipeline broke" are not the same signal.
"""

from __future__ import annotations

import json
import sys
from typing import Optional

import click


def _emit(payload: dict, *, code: int = 0) -> None:
    """One JSON object on stdout, then the exit code that matches it.

    ``click.echo`` rather than ``console.print``: this output is parsed, and
    the rich console wraps, styles and can inject ANSI into a pipe.
    """
    click.echo(json.dumps(payload, default=str))
    if code:
        raise SystemExit(code)


def _run(fn, **kwargs) -> None:
    """Call one pipeline function and print its result or its refusal.

    ``UpdateRefused`` is imported inside so ``--help`` costs no database
    import — the same reason every other okuro command defers its imports.
    """
    from okuro.roles.structural_update import UpdateRefused

    try:
        _emit({"ok": True, **(fn(**kwargs) or {})})
    except UpdateRefused as exc:
        _emit({"ok": False, "refused": str(exc)}, code=2)
    except Exception as exc:  # noqa: BLE001 — the agent needs the class name
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, code=1)


def _db():
    from okuro.db import get_db

    return get_db()


@click.group("structure")
def structure() -> None:
    """The structural role-maintenance pipeline, one step per command."""


@structure.command("poll")
@click.option("--force", is_flag=True,
              help="Spawn regardless of what the poll found.")
@click.option("--never", is_flag=True,
              help="Poll only; report the gate's answer and never spawn.")
@click.option("--task-id", default=None, envvar="OKURO_TASK_ID",
              help="The task whose directory gets the run marker when research "
                   "is due. Defaults to $OKURO_TASK_ID, which the dispatcher "
                   "sets for every subagent.")
def poll(force: bool, never: bool, task_id: Optional[str]) -> None:
    """Poll every enabled source and apply Decision 5's event gate.

    The gate is :func:`okuro.roles.structure_watch.make_event_gate`, called
    rather than restated. Decision 5 — poll cheaply every week, research only
    on an event or on the quarterly floor — did not change when S5 deleted
    the machine under it, so the rule keeps its one home.

    ``spawn`` in the output is the answer, ``reason`` is why, and both go
    into the report whether or not anything is due: "nothing changed" and
    "the poll never ran" look identical in a log that only records work.
    """
    from okuro.roles.source_poll import new_run_id, open_health_actions, poll_all
    from okuro.roles.structure_watch import make_event_gate

    db = _db()
    run_id = new_run_id()
    try:
        summary = poll_all(db, run_id=run_id)
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "run_id": run_id,
               "error": f"{type(exc).__name__}: {exc}"}, code=1)
        return

    try:
        open_health_actions(db, summary.get("results") or [], run_id)
    except Exception as exc:  # noqa: BLE001 — never fatal, as in source_poll
        click.echo(f"health todos skipped: {exc}", err=True)

    spawn, reason = make_event_gate(force=force, never=never)(summary)
    # The run marker, written HERE when research is due — never by a later
    # phase, which a reject at the decision gate stops before it runs (see
    # structure_watch.record_research_run).
    marker = None
    if spawn and task_id and "/" not in task_id and task_id not in (".", ".."):
        from okuro.roles.structure_watch import _tasks_dir, record_research_run

        try:
            marker = str(record_research_run(_tasks_dir() / task_id,
                                             run_id=run_id))
        except Exception as exc:  # noqa: BLE001 — reported, never silent
            click.echo(f"run marker not written: {exc}", err=True)
    _emit({"ok": True, "run_id": run_id, "spawn": spawn, "reason": reason,
           "marker": marker,
           "changed": list(summary.get("changed") or []),
           "alarms": list(summary.get("alarms") or []),
           "summary": summary})


@structure.command("plan")
@click.option("--role", "role_ids", multiple=True, required=True,
              help="A role id to plan for. Repeatable; explicit ids only.")
@click.option("--instructions", required=True,
              help="The operations, as JSON. See repair_plan.OPERATIONS.")
@click.option("--title", required=True, help="What the change is, in a line.")
@click.option("--actor", default="roles-structure-flow", show_default=True)
@click.option("--element", default=None,
              help="The okuro element the finding named.")
@click.option("--evidence-url", default=None,
              help="The source URL the finding quoted.")
def plan(role_ids, instructions, title, actor, element, evidence_url) -> None:
    """Compute the change, take the baseline, write the plan artifact.

    The baseline is taken HERE and nowhere else, before any write, so the
    party asking to be verified never chooses the number it is measured
    against. Prints the plan artifact id every later step is entered with.
    """
    from okuro.roles.structural_update import plan as _plan

    try:
        ops = json.loads(instructions)
    except ValueError as exc:
        _emit({"ok": False, "refused": f"--instructions is not JSON: {exc}"},
              code=2)
        return
    _run(_plan, db=_db(), role_ids=list(role_ids), instructions=ops,
         actor=actor, title=title, element=element, evidence_url=evidence_url)


@structure.command("dry-run")
@click.argument("plan_artifact_id")
@click.option("--samples", default=None, type=int,
              help="How many full before/after bodies to show.")
def dry_run(plan_artifact_id: str, samples) -> None:
    """Write the diff artifact the decision gate is posed against."""
    from okuro.roles.structural_update import DIFF_SAMPLES
    from okuro.roles.structural_update import dry_run as _dry_run

    _run(_dry_run, db=_db(), plan_artifact_id=plan_artifact_id,
         samples=DIFF_SAMPLES if samples is None else samples)


@structure.command("implement")
@click.argument("plan_artifact_id")
@click.option("--actor", default="roles-structure-flow", show_default=True)
@click.option("--diff-artifact-id", default=None,
              help="The diff the gate was posed against, for the receipt.")
@click.option("--snapshot", default=None,
              help="Path of the store snapshot the dispatcher already took.")
def implement(plan_artifact_id: str, actor: str, diff_artifact_id, snapshot) -> None:
    """Write the change and record a receipt.

    NOTHING HERE CHECKS THAT ANYBODY APPROVED, and that is the design rather
    than a hole: the approval is the flow's decision gate, which does not run
    the phase behind it until it resolves. A fence made of control flow
    instead of a column this module would both write and read.

    ``--snapshot`` records a path; it never takes one. The copy is S4's
    ``mutates_store`` sidecar, taken by the dispatcher before this subtask
    was spawned, and passing the path is what lets ``restore`` be pointed
    back at it.
    """
    from okuro.roles.structural_update import implement as _implement

    _run(_implement, db=_db(), plan_artifact_id=plan_artifact_id, actor=actor,
         diff_artifact_id=diff_artifact_id, snapshot=snapshot)


@structure.command("verify")
@click.argument("receipt_artifact_id")
@click.option("--actor", default="roles-structure-flow", show_default=True)
def verify(receipt_artifact_id: str, actor: str) -> None:
    """Re-score the affected roles against the baseline stored at plan time.

    A refusal comes back as a RESULT with ``ok: true`` and a ``refused`` key
    inside it, because that is what the function returns: an implemented
    change that does not verify is a real state the caller should record,
    and raising would make it look like a broken call.
    """
    from okuro.roles.structural_update import verify as _verify

    _run(_verify, db=_db(), receipt_artifact_id=receipt_artifact_id, actor=actor)


def main() -> None:
    """``python -m okuro.roles.structure_cli`` — the same group, standalone."""
    structure(standalone_mode=True)


if __name__ == "__main__":
    sys.exit(main())
