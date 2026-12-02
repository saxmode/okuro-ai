# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE way to start a drawn/bundled workflow on demand (O3). Checks
#   the workflow exists, every declared {placeholder} has a value and the plan
#   compiles strictly — then hands the engine `--task-id … --workflow …`, which
#   creates the task (gates armed by O1's single decision) and compiles the
#   plan. HTTP POST /api/workflows/{id}/run, MCP orchestrator_create(workflow_id=)
#   and the prism launcher all call `start_workflow`.
# index: TASK_LINK | WorkflowStartError | WorkflowNotFound | MissingWorkflowParams |
#   InvalidRunOption | StartedInsideIsolation (no start from inside an isolated scope)
#   | WorkflowCompileRefused | check_startable | engine_command | start_workflow
#   | start_planned (a PLANNED task from code — the onboarding consumer, P4)
#   | start_drawn (a drawn workflow with the WHOLE option set — the onboarding consumer, A1)
# AGENT_HEADER_END -->
"""Start a drawn workflow.

Before O3 three surfaces could start one, each its own way: the engine CLI
``--workflow``, the recurring scheduler, and the prism launcher (which built
the engine argv itself). An HTTP or MCP caller could not start one at all —
``POST /api/tasks`` and ``orchestrator_create`` had no workflow id to forward.

**The engine stays the only task creator.** ``start_workflow`` does not write
``task.yaml``: it runs the engine's new-task branch with ``--workflow``, the
path O1 proved parks at a drawn gate (``state.create_task`` arms it, then
``workflow_run.phases_for_task`` compiles the plan). Writing the task here as
well would give a second creator whose fields drift from the engine's.

**What this adds is the refusal BEFORE a run exists.** The engine compiles at
plan time, so a bad start used to surface as a failed task minutes later
(task-rec-20261001-020000-structure-watch: "Decomposition failed"). Here the
same strict compile runs first, and a caller gets a typed error it can map to
404 / 400 / 422 instead of a task id that is already dead.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Callable, Optional

from okuro.clock import local_now

logger = logging.getLogger("okuro.orchestrator.workflow_start")

#: The task's page in the web shell (``/work/tasks/{id}``, shell/routes.ts).
TASK_LINK = "/work/tasks/{task_id}"


class WorkflowStartError(ValueError):
    """A start refused before any task exists. ``status`` is its HTTP code."""

    status = 400


class WorkflowNotFound(WorkflowStartError):
    status = 404

    def __init__(self, workflow_id: str):
        self.workflow_id = workflow_id
        super().__init__(f"workflow '{workflow_id}' not found")


class MissingWorkflowParams(WorkflowStartError):
    status = 400

    def __init__(self, workflow_id: str, missing: list[str]):
        self.workflow_id = workflow_id
        self.missing = missing
        super().__init__(
            f"workflow '{workflow_id}' needs a value for "
            f"{', '.join('{' + m + '}' for m in missing)} — pass it in params")


class InvalidRunOption(WorkflowStartError):
    """A run option outside ``run_options``' schema (R11)."""

    status = 422


class StartedInsideIsolation(WorkflowStartError):
    """A task runs outside every isolation (okuro.extensions.isolation) — its
    agents may use the cloud — so it never starts from inside one."""

    status = 403


def _outside_every_isolation() -> None:
    from okuro.extensions.isolation import IsolationDenied, refuse_inside

    try:
        refuse_inside("An orchestrator task")
    except IsolationDenied as exc:
        raise StartedInsideIsolation(str(exc)) from exc


class WorkflowCompileRefused(WorkflowStartError):
    status = 422

    def __init__(self, workflow_id: str, reasons: list[str]):
        self.workflow_id = workflow_id
        self.reasons = reasons
        super().__init__(f"workflow '{workflow_id}' does not compile: "
                         + "; ".join(reasons))


def _clean_params(params: Optional[dict]) -> dict[str, str]:
    """Params as the engine argv will carry them: string keys and values."""
    out: dict[str, str] = {}
    for k, v in (params or {}).items():
        key = str(k).strip()
        if not key:
            raise WorkflowStartError("a workflow param has an empty name")
        if "=" in key:
            raise WorkflowStartError(f"workflow param name {key!r} contains '='")
        out[key] = "" if v is None else str(v)
    return out


def check_startable(workflow_id: str, params: Optional[dict] = None):
    """Refuse a start that cannot run; return the stored workflow doc.

    Three checks, each a distinct caller mistake:

    * unknown workflow                         -> ``WorkflowNotFound``
    * a declared ``{placeholder}`` with no key -> ``MissingWorkflowParams``
      (an empty value IS a value — prism's ``brand=""`` means "no brand")
    * the strict compile the engine will run   -> ``WorkflowCompileRefused``
      (``compile_flow`` + ``to_phases(strict=True)`` — the same two calls as
      ``workflow_run.phases_for_task``, so start check = plan-time check)
    """
    from okuro.orchestrator.flow_compiler import (
        FlowCompileError,
        compile_flow,
        declared_params,
        to_phases,
    )
    from okuro.orchestrator.workflow_store import get_workflow

    wf_id = (workflow_id or "").strip()
    doc = get_workflow(wf_id) if wf_id else None
    if doc is None:
        raise WorkflowNotFound(wf_id)
    given = _clean_params(params)
    missing = sorted(declared_params(doc) - set(given))
    if missing:
        raise MissingWorkflowParams(wf_id, missing)
    try:
        to_phases(compile_flow(doc, params=given), strict=True)
    except FlowCompileError as exc:
        raise WorkflowCompileRefused(wf_id, [str(exc)]) from exc
    return doc


def engine_command(task_id: str, workflow_id: str, params: dict[str, str], *,
                   description: str, auto_approve_risk: str = "none",
                   yes: bool = False, intelligence: str = "",
                   preferred_cli: str = "", fast_track: bool = False,
                   source: str = "workflow",
                   pre_consent: Optional[dict] = None) -> list[str]:
    """The engine's new-task invocation for a drawn workflow.

    ``yes`` skips the plan prompt AND persists ``auto_approve_yes`` (MED
    subtasks auto-approved, engine Q4). Opt-in, and no start path passes it:
    a workflow's autonomy is its ``run_policy`` (F5), applied by
    ``state.create_task`` — the prism launcher's former ``yes=True`` is now
    prism-deck's declared ``auto_approve_risk: medium``. Without it a headless engine still auto-approves the
    compiled plan; subtask approval follows ``auto_approve_risk``. Drawn
    decision gates are untouched by either: they are armed by create_task.
    """
    from okuro.orchestrator.run_options import RunOptions

    if pre_consent:
        from okuro.orchestrator.authority import check_pre_consent_record

        check_pre_consent_record(pre_consent)   # refused before anything spawns
    # B9 — the one argv builder; ``source`` names who started it.
    return RunOptions(
        workflow_id=workflow_id, workflow_params=dict(params), yes=yes,
        auto_approve_risk=auto_approve_risk, intelligence=intelligence,
        preferred_cli=preferred_cli, fast_track=fast_track, source=source,
        pre_consent=dict(pre_consent or {}),
    ).engine_argv(task_id, description, python=sys.executable)


def _default_spawn(cmd: list[str], task_id: str) -> Any:
    """The orchestrator's supervised spawn (own systemd scope or setsid, with
    the respawn loop) — the same one every task created from the API gets.
    Looked up at call time so a test can stand in for it on the module."""
    from okuro.orchestrator.api.main import spawn_orchestrator

    return spawn_orchestrator(cmd, task_id)


def new_task_id() -> str:
    return f"task-{local_now().strftime('%Y%m%d-%H%M%S')}"


def start_workflow(workflow_id: str, params: Optional[dict] = None, *,
                   title: Optional[str] = None, task_id: Optional[str] = None,
                   auto_approve_risk: str = "none", yes: bool = False,
                   intelligence: Optional[str] = None,
                   preferred_cli: Optional[str] = None, fast_track: bool = False,
                   spawn: Optional[Callable[[list[str], str], Any]] = None,
                   source: str = "workflow",
                   pre_consent: Optional[dict] = None,
                   ) -> dict[str, Any]:
    """Start ``workflow_id`` with ``params``; return the new task's id and link.

    Raises a ``WorkflowStartError`` subclass (nothing spawned) when the start
    cannot run or a run option is invalid, and ``RuntimeError`` when the
    engine did not start. ``title`` becomes the task's description line;
    omitted, it names the workflow. ``spawn(cmd, task_id)`` defaults to the
    orchestrator's supervised spawn.

    Returns ``{task_id, url, workflow_id, workflow_rev, gates_armed,
    auto_approve_risk, pid}``. ``auto_approve_risk`` is the workflow's run
    policy applied to this start (``run_options.effective_auto_approve_risk``).
    ``gates_armed`` is ``run_options.gates_for`` — the decision create_task
    applies, reported here so a caller knows the run may park for an answer.

    ``pre_consent``: the owner's advance download permission, given on Try
    (P1 = A) and handed over by the onboarding consumer only — the workflow
    run route never takes one. Stored as ``Task.pre_consent``.
    """
    from okuro.orchestrator.run_options import (
        AUTO_APPROVE_RISKS,
        INTELLIGENCE_LEVELS,
        check_choice,
        check_preferred_cli,
        gates_for,
    )

    from okuro.orchestrator.run_options import check_source

    _outside_every_isolation()
    try:
        check_choice("auto_approve_risk", auto_approve_risk, AUTO_APPROVE_RISKS)
        check_choice("intelligence", intelligence or "", INTELLIGENCE_LEVELS)
        check_preferred_cli(preferred_cli)
        source = check_source(source) or "workflow"
    except ValueError as exc:
        raise InvalidRunOption(str(exc)) from exc

    doc = check_startable(workflow_id, params)
    clean = _clean_params(params)
    tid = (task_id or "").strip() or new_task_id()
    description = (title or "").strip() or f"Workflow run: {doc.name}"
    try:
        cmd = engine_command(tid, doc.id, clean, description=description,
                             auto_approve_risk=auto_approve_risk, yes=yes,
                             intelligence=intelligence or "",
                             preferred_cli=preferred_cli or "", fast_track=fast_track,
                             source=source, pre_consent=pre_consent)
    except ValueError as exc:
        raise InvalidRunOption(str(exc)) from exc
    pid = (spawn or _default_spawn)(cmd, tid)
    if pid is None:
        raise RuntimeError(f"the orchestrator engine did not start for {tid} — "
                           "read startup.log in that task's directory")
    gates = gates_for(intelligence, workflow_id=doc.id)
    # F5 — reported, not applied: state.create_task applies the same answer
    # inside the engine, for this and every other start path.
    from okuro.orchestrator.run_options import effective_auto_approve_risk

    policy_risk = effective_auto_approve_risk(doc.id, auto_approve_risk)
    logger.info("workflow %r rev %d started as %s (gates %s)", doc.id, doc.rev, tid,
                "armed" if gates else "off")
    return {"task_id": tid, "url": TASK_LINK.format(task_id=tid),
            "workflow_id": doc.id, "workflow_rev": doc.rev,
            "gates_armed": gates, "auto_approve_risk": policy_risk, "pid": pid}


def start_planned(description: str, opts, *, task_id: Optional[str] = None,
                  spawn: Optional[Callable[[list[str], str], Any]] = None) -> dict[str, Any]:
    """Start a PLANNED task — no drawn workflow; the planner plans every step
    from ``description`` (Onboarding v2 D3, memory 21aa2c35).

    ``opts`` is the one option set (``run_options.RunOptions``); it is
    validated here, so a bad option is refused (``InvalidRunOption``) before
    anything spawns, and carried to the engine's new-task branch — the engine
    stays the only task creator. A ``workflow_id`` is refused: a drawn start
    goes through ``start_workflow`` and its checks.

    Returns ``{task_id, url, auto_approve_risk, gates_armed, pid}``; raises
    ``RuntimeError`` when the engine did not start."""
    _outside_every_isolation()
    if getattr(opts, "workflow_id", ""):
        raise InvalidRunOption("start_planned starts a planned task — a drawn "
                               "workflow starts with start_workflow")
    try:
        opts.validated()
    except ValueError as exc:
        raise InvalidRunOption(str(exc)) from exc
    text = (description or "").strip()
    if not text:
        raise InvalidRunOption("a planned task needs its description")
    tid = (task_id or "").strip() or new_task_id()
    cmd = opts.engine_argv(tid, text, python=sys.executable)
    pid = (spawn or _default_spawn)(cmd, tid)
    if pid is None:
        raise RuntimeError(f"the orchestrator engine did not start for {tid} — "
                           "read startup.log in that task's directory")
    logger.info("planned task started as %s (source %s)", tid, opts.source or "-")
    return {"task_id": tid, "url": TASK_LINK.format(task_id=tid),
            "auto_approve_risk": opts.auto_approve_risk, "gates_armed": opts.gates(),
            "pid": pid}


def start_drawn(description: str, opts, *, task_id: Optional[str] = None,
                spawn: Optional[Callable[[list[str], str], Any]] = None) -> dict[str, Any]:
    """Start the drawn workflow ``opts.workflow_id`` with the WHOLE option set
    (``run_options.RunOptions``: e.g. the onboarding request binding, which
    ``start_workflow``'s keywords do not carry). The same refusals run first;
    the engine stays the only task creator. Returns ``{task_id, url,
    workflow_id, workflow_rev, auto_approve_risk, gates_armed, pid}``."""
    from okuro.orchestrator.run_options import effective_auto_approve_risk

    _outside_every_isolation()
    wf_id = str(getattr(opts, "workflow_id", "") or "").strip()
    if not wf_id:
        raise InvalidRunOption("start_drawn starts a drawn workflow — name it in workflow_id")
    try:
        opts.validated()
    except ValueError as exc:
        raise InvalidRunOption(str(exc)) from exc
    doc = check_startable(wf_id, opts.workflow_params)
    text = (description or "").strip() or f"Workflow run: {doc.name}"
    tid = (task_id or "").strip() or new_task_id()
    pid = (spawn or _default_spawn)(opts.engine_argv(tid, text, python=sys.executable), tid)
    if pid is None:
        raise RuntimeError(f"the orchestrator engine did not start for {tid} — "
                           "read startup.log in that task's directory")
    logger.info("workflow %r rev %d started as %s (source %s)", doc.id, doc.rev, tid,
                opts.source or "-")
    return {"task_id": tid, "url": TASK_LINK.format(task_id=tid), "workflow_id": doc.id,
            "workflow_rev": doc.rev, "gates_armed": opts.gates(),
            "auto_approve_risk": effective_auto_approve_risk(doc.id, opts.auto_approve_risk),
            "pid": pid}
