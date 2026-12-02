# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Compile an okuro-flow graph into an orchestrator plan — the bridge that
#   turns a DRAWN workflow into an executable DAG. Gives okuro a second kind of
#   workflow beside the LLM-decomposed one: manually arranged, with a role, prompt
#   and acceptance criteria per node. No LLM anywhere in this path.
# index: NODE_KIND | FlowCompileError | compile_flow | expand_fanout | to_phases |
#   invariants_of | auto_replan_of (re-plan primitive, graph-level) |
#   replan_review_of (WP A4 per-run phase-review switch, graph-level) |
#   declared_params | BUILTIN_PARAMS (O9 task_id/task_dir) |
#   RUN_POLICY_KEYS | run_policy_of (F5 per-workflow run policy) |
#   project_of (graph.project — the project a run's artifacts are filed under) |
#   fix_rounds_flow (O7 unrolled fix rounds; O9 start_phase/variants/keep_sets_live)
# AGENT_HEADER_END -->
"""okuro-flow graph -> orchestrator plan.

**okuro-flow is NOT the workflow store, and must not become one.** ``/flow``
(``okuro.flow_designer``) is a standalone visualizer for complex information; its
documents stay free-form and must never acquire orchestration semantics. The
workflow designer is a SEPARATE surface inside okuro-orchestrator that reuses the
same ReactFlow *components* (``flow-canvas.tsx``, ``nodes.tsx``, ``graph.ts``) —
shared component, separate store.

This module therefore takes a plain ``{"nodes": [...], "edges": [...]}`` mapping
and imports nothing from ``flow_designer``. It will compile any graph-shaped
input, whatever persists it.

**Two kinds of workflow, one engine.** The decomposer plans on the fly from a
prose task; this compiles a plan that a human (or an agent) arranged by hand.
Both end up as ``list[Phase]`` through the same pure helpers
(``validate_plan`` -> ``plan_to_phases``), so everything downstream — worktrees,
the adversarial reviewer, decision gates, artifacts, the web UI — is identical.

**Node contract** (``node["data"]``, ignored by every other okuro-flow consumer)::

    {
      "kind": "subtask",              # REQUIRED — nodes without it are decoration
      "phase": 1,                     # REQUIRED — explicit, not derived from depth
      "role": "researcher",           # REQUIRED — must exist in the roles table
      "prompt": "…",                  # the subagent brief; {param} placeholders filled
      "acceptance_criteria": ["…"],
      "risk": "LOW|MED|HIGH",         # default MED
      "complexity": "fast|standard|strategic",   # default standard
      "artifact_name": "…", "outputs": ["…"],
      "inputs": ["…"], "target_paths": ["…"], "contract_id": "…",
      "mutates_store": ["roles"],     # S4 — brain tables this subtask may write
      "serialize": true,              # phase-level; any node in the phase sets it
      "quote_verification": true,     # phase-level; arms the S1 citation gate
      "fan_out": {"over": "topics"},  # this node becomes ONE SUBTASK PER ITEM
      "job": {                        # O5 — an ENGINE JOB STEP, not an agent:
        "kind": "shell",              #   a registered okuro.jobs kind
        "args": {"sh": "echo ok"},    #   that kind's args (validated here)
        "wait_s": 3600,               #   optional deadline, then cancel + fail
        "result_path": "/abs/out"     #   optional, rides into the artifact
      },                              #   role: the AGENT's role for a kind that
                                      #   runs one (research → args.role); no
                                      #   effect (dropped, warned) otherwise
      "replan": true,                 # this step may signal a re-plan of the rest
                                      #   of the run (replan.capture); off unless set
      "review": "advisory",           # WP A4 — advisory | off; unset = today's
                                      #   reviewer. advisory: findings reach the
                                      #   agent, never the owner; off: no review
      "no_replan": true,              # WP A4 — this step never changes the plan:
                                      #   a re-plan request it writes, and the
                                      #   phase review's findings on its work,
                                      #   close as advisory (no planner, no owner
                                      #   gate). Cannot be combined with replan
      "wall_budget_h": 6,             # WP A4 — an AGENT step's total working time
                                      #   (hours, across its sessions; a park on
                                      #   a job does not count). Replaces the
                                      #   60-min session clock; when spent the
                                      #   step ends as a failure (never a
                                      #   timeout question). Not on a job step
      "deliverable": "a reviewed report",  # WP A4 — what the step must deliver,
                                      #   in the author's words; the owner's exit
                                      #   card names it ("... without a reviewed
                                      #   report"); unset = the step's label
      "park_cap": 8,                  # WP A4 — how often an AGENT step may park
                                      #   on a job (replaces the default 3); with
                                      #   a wall budget and no park_cap, parks
                                      #   are bounded by the budget alone
      "decision_gate": {              # phase-level; at most one per phase
        "id": "gate-stack",
        "invariant": "consent-download",  # owner invariant this gate enforces
                                          #   (needs a stop option; graph-level
                                          #   `invariants` may add names)
        "prompt": "…",
        "options": [{"id": "a", "label": "…", "pros": "…", "cons": "…",
                     "effect": "stop",          # O7 — continue (default) | stop |
                                                #   skip_rounds_until:<phase|phase_name>
                     "sets_recipe_live": True}],  # O7 — keep the subject Recipe
        "subject_from_phase": 1,      # or a literal subject_artifact_id
        "subject_recipe_id": "{recipe_id}",     # O7 — a Recipe version as subject
        "subject_recipe_version": "latest"      #   ("latest" = pinned at pose)
      }
    }

**Phase-level keys on a node.** ``serialize``, ``quote_verification`` and
``decision_gate`` describe the PHASE, not the node — a node is simply where a
drawn canvas has room to write them. The first two are ORs across the phase
(any node setting it arms it); a gate is not, because two gates on one phase is
an authoring mistake with a silent loser, so it is refused by name.

Edges are dependencies: ``source -> target`` means target waits for source.

**Ordering is visual.** Subtasks are numbered by canvas position (top-to-bottom,
then left-to-right), so the ids a user reads in the DAG match the order they see
on the canvas. Node id is the final tie-break so compilation stays deterministic.

**The dynamic axis.** A ``fan_out`` node expands into N subtasks once N is known —
compile phase 1, run it, then compile the rest with the items it produced. That
is the one thing a static plan cannot know up front, and it is expressed as data
rather than as a special case per workflow.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

# ROCK-SOLID v5 D-A — the default phase NAME is rendered copy.
from okuro.orchestrator.gate_messages import step_label

logger = logging.getLogger(__name__)

NODE_KIND = "subtask"

_RISKS = ("LOW", "MED", "HIGH")
_COMPLEXITIES = ("fast", "standard", "strategic")


class FlowCompileError(ValueError):
    """A drawn workflow that cannot become a valid plan.

    Raised rather than repaired: a hand-arranged workflow is authored
    deliberately, so a missing role or a cycle is a mistake to show the author,
    not fuzz to silently patch the way an LLM plan would be.
    """


def _graph(flow: Any) -> dict[str, Any]:
    if isinstance(flow, dict):
        return flow.get("graph", flow) or {}
    return getattr(flow, "graph", None) or {}


#: F5 — the keys a workflow's ``graph.run_policy`` may declare. A RUN POLICY
#: is how every run of the workflow treats per-step approvals, whoever starts
#: it (the onboarding consumer, POST /run, MCP orchestrator_create, the
#: designer, a recurring def). Drawn decision gates are NOT part of it: they
#: always stop for the owner (O1).
#:   auto_approve_risk  none | medium | high — the step risk at or below which
#:                      a step runs without asking (engine _approval_gate)
RUN_POLICY_KEYS = ("auto_approve_risk",)


def run_policy_of(flow: Any) -> Optional[dict[str, str]]:
    """The run policy a workflow DECLARES, validated — None when it declares none.

    Raises ``FlowCompileError`` for a malformed one, so a typo is refused at
    compile (designer Compile, every start's strict check) instead of quietly
    running with the default. Lives on the graph, beside ``settings``, so it
    travels with every revision the store keeps.
    """
    raw = _graph(flow).get("run_policy")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise FlowCompileError("run_policy must be a mapping, e.g. "
                               "{auto_approve_risk: medium}")
    unknown = sorted(set(map(str, raw)) - set(RUN_POLICY_KEYS))
    if unknown:
        raise FlowCompileError(f"run_policy has unknown key(s) {unknown} — "
                               f"allowed: {list(RUN_POLICY_KEYS)}")
    from okuro.orchestrator.run_options import AUTO_APPROVE_RISKS

    risk = str(raw.get("auto_approve_risk") or "none").strip().lower()
    if risk not in AUTO_APPROVE_RISKS:
        raise FlowCompileError(f"run_policy.auto_approve_risk={risk!r} — use one of "
                               f"{', '.join(AUTO_APPROVE_RISKS)}")
    return {"auto_approve_risk": risk}


def invariants_of(flow: Any) -> dict[str, dict]:
    """The EXTRA owner invariants a workflow declares (``graph.invariants``),
    validated — {} when none. Add-only: the system defaults consent-download
    and make-live are always on and cannot be redefined. Raises
    ``FlowCompileError`` for a malformed block."""
    raw = _graph(flow).get("invariants")
    if raw is None:
        return {}
    from okuro.orchestrator.replan import validate_invariants

    try:
        return validate_invariants(raw)
    except ValueError as exc:
        raise FlowCompileError(f"graph.invariants: {exc}") from None


def auto_replan_of(flow: Any) -> Optional[bool]:
    """The workflow's default for ``task.auto_replan`` (``graph.auto_replan``),
    or None when it declares none. A non-boolean is refused."""
    raw = _graph(flow).get("auto_replan")
    if raw is None:
        return None
    if not isinstance(raw, bool):
        raise FlowCompileError("auto_replan must be true or false")
    return raw


def replan_review_of(flow: Any) -> Optional[bool]:
    """WP A4 — the workflow's default for ``task.replan_review``
    (``graph.replan_review``): False turns the re-plan phase review off for
    every run of it; None when it declares none. A non-boolean is refused."""
    raw = _graph(flow).get("replan_review")
    if raw is None:
        return None
    if not isinstance(raw, bool):
        raise FlowCompileError("replan_review must be true or false")
    return raw


def project_of(flow: Any) -> Optional[str]:
    """The project slug a workflow DECLARES (``graph.project``), or None.

    Every artifact a run of this workflow writes is filed under it (see
    ``okuro.sense.progress.resolve_write_project``). Lives on the graph beside
    ``run_policy`` so it travels with every stored revision. A non-string is
    an authoring mistake and is refused like a malformed run policy.
    """
    raw = _graph(flow).get("project")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise FlowCompileError("project must be a project slug string, e.g. "
                               "project: okuro-produce")
    return raw.strip() or None


def _fmt(text: str, params: dict[str, Any]) -> str:
    """Fill {placeholders} from params, leaving unknown braces untouched.

    A prompt is prose written by a human; an unmatched brace is far more likely
    to be JSON they pasted in than a parameter they meant, so it must not raise.
    """
    out = text or ""
    for k, v in (params or {}).items():
        out = out.replace("{" + str(k) + "}", str(v))
    return out


def _subtask_nodes(graph: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = graph.get("nodes") or []
    return [n for n in nodes if ((n.get("data") or {}).get("kind") == NODE_KIND)]


def _sort_key(node: dict[str, Any]) -> tuple:
    pos = node.get("position") or {}
    return (float(pos.get("y", 0) or 0), float(pos.get("x", 0) or 0), str(node.get("id", "")))


def _validate_gate(nid: str, raw: Any) -> dict[str, Any]:
    """Validate a node's phase-level ``decision_gate`` block.

    EVERY message names the node. A drawn flow's author is looking at a
    canvas, not at a plan dict, and "gate option 2 has no id" is unusable
    when the canvas has forty nodes — the only coordinate they can act on
    is the node they drew.

    Shape checked, not meaning: id, prompt, and at least one option with
    an id and a label. The subject keys are optional and mutually
    exclusive with each other only in the sense that a literal id wins;
    ``subject_from_phase`` is resolved much later, at pose time, and this
    compiler cannot know whether that phase will produce anything.
    """
    if not isinstance(raw, dict):
        raise FlowCompileError(
            f"node {nid!r} has a decision_gate that is not a mapping "
            f"({type(raw).__name__}) — it needs id, prompt and options")
    prompt = str(raw.get("prompt") or "").strip()
    if not prompt:
        raise FlowCompileError(
            f"node {nid!r} has a decision_gate with no prompt — a gate the "
            f"user cannot read is a gate they cannot answer")
    options_raw = raw.get("options")
    if not isinstance(options_raw, (list, tuple)) or not options_raw:
        raise FlowCompileError(
            f"node {nid!r} has a decision_gate with no options — a gate "
            f"with nothing to choose blocks the task forever")
    options: list[dict[str, Any]] = []
    for i, o in enumerate(options_raw, 1):
        if not isinstance(o, dict):
            raise FlowCompileError(
                f"node {nid!r}: decision_gate option {i} is not a mapping "
                f"({type(o).__name__})")
        oid = str(o.get("id") or "").strip()
        label = str(o.get("label") or "").strip()
        if not oid:
            raise FlowCompileError(
                f"node {nid!r}: decision_gate option {i} has no id — the id "
                f"is what a resolver sends back")
        if not label:
            raise FlowCompileError(
                f"node {nid!r}: decision_gate option {oid!r} has no label")
        opt: dict[str, Any] = {"id": oid, "label": label}
        for k in ("description", "pros", "cons", "risk"):
            if o.get(k):
                opt[k] = str(o[k])
        if o.get("recommended"):
            opt["recommended"] = True
        # O7 — what picking this option does to the plan. Shape checked
        # here; a skip target is checked against the phases in compile_flow,
        # the only place that knows them.
        if o.get("effect") not in (None, ""):
            from okuro.orchestrator.gate_effects import validate_effect
            try:
                eff = validate_effect(o["effect"])
            except ValueError as exc:
                raise FlowCompileError(
                    f"node {nid!r}: decision_gate option {oid!r}: {exc}") from None
            if eff:
                opt["effect"] = eff
        if o.get("sets_recipe_live"):
            opt["sets_recipe_live"] = True
        options.append(opt)
    dup = {o["id"] for o in options}
    if len(dup) != len(options):
        raise FlowCompileError(
            f"node {nid!r}: decision_gate has duplicate option ids — a "
            f"resolver could not say which one was picked")

    gate: dict[str, Any] = {
        "id": str(raw.get("id") or "").strip() or f"gate-{nid}",
        "prompt": prompt,
        "options": options,
    }
    for k in ("subject_artifact_id", "subject_sha256", "subject_from_phase",
              "subject_recipe_id", "subject_recipe_version", "subject_runtime",
              "invariant"):
        v = raw.get(k)
        if v not in (None, ""):
            gate[k] = str(v)
    # Re-plan primitive — an invariant gate must offer a way out: a gate that
    # guards a download or a live switch with no `stop` is consent nobody can
    # refuse. The NAME is checked in compile_flow, which knows the graph's
    # declared invariants.
    if gate.get("invariant") and not any(o.get("effect") == "stop" for o in options):
        raise FlowCompileError(
            f"node {nid!r}: decision_gate carries invariant {gate['invariant']!r} "
            f"but offers no option with effect: stop")
    if any(o.get("sets_recipe_live") for o in options) and not gate.get(
            "subject_recipe_id"):
        raise FlowCompileError(
            f"node {nid!r}: a decision_gate option sets_recipe_live but the "
            f"gate has no subject_recipe_id — there is no Recipe to keep")
    # O9 — a Recipe bound from a phase's test result names that phase.
    from okuro.orchestrator.gate_effects import RECIPE_FROM_PHASE
    if gate.get("subject_recipe_id") == RECIPE_FROM_PHASE:
        if not gate.get("subject_from_phase"):
            raise FlowCompileError(
                f"node {nid!r}: subject_recipe_id {RECIPE_FROM_PHASE!r} needs "
                f"subject_from_phase — the phase whose test result names the Recipe")
        if gate.get("subject_recipe_version", RECIPE_FROM_PHASE) != RECIPE_FROM_PHASE:
            raise FlowCompileError(
                f"node {nid!r}: a Recipe bound {RECIPE_FROM_PHASE} takes its "
                f"version from the same test result — leave subject_recipe_version "
                f"unset (or {RECIPE_FROM_PHASE!r})")
    unknown = set(raw) - {
        "id", "prompt", "options", "subject_artifact_id", "subject_sha256",
        "subject_from_phase", "subject_recipe_id", "subject_recipe_version",
        "subject_runtime", "invariant",
    }
    if unknown:
        raise FlowCompileError(
            f"node {nid!r}: decision_gate has unknown key(s) "
            f"{sorted(unknown)} — a misspelled key is silently dropped "
            f"everywhere else, and a dropped gate field is a decision made "
            f"against the wrong basis")
    return gate


def _validate_node(node: dict[str, Any]) -> dict[str, Any]:
    d = node.get("data") or {}
    nid = node.get("id")
    if not nid:
        raise FlowCompileError("a subtask node has no id")
    job = d.get("job")
    if job not in (None, {}, ""):
        # O5 — a job step: the spec is checked NOW (kind registered, args
        # build an argv) so a broken job is an authoring error on the canvas,
        # not a failed unit an hour into a run.
        from okuro.orchestrator.job_step import JOB_ROLE, job_role, validate_job_spec

        try:
            job = validate_job_spec(job)
        except ValueError as exc:
            raise FlowCompileError(f"node {nid!r} has a bad job: {exc}") from None
        # F2 — the drawn role REACHES the job when the kind runs an agent
        # (research: it becomes args.role, the agent's role), and is dropped
        # with a warning where the kind runs none (pull, test_batch, shell,
        # gpu) — before this it was a label nothing read.
        job, role, note = job_role(job, d.get("role"))
        if note:
            logger.warning("flow compile: node %r: %s", nid, note)
        d = {**d, "job": job, "role": role or JOB_ROLE}
    if not d.get("role"):
        raise FlowCompileError(f"node {nid!r} has no role — every subtask needs one")
    if str(d.get("role")).strip().lower() == "job" and not d.get("job"):
        # B2 — the plan contract every source shares: a job step needs its
        # spec. Named here so the author gets the node, not plan_to_phases'
        # generic refusal.
        raise FlowCompileError(f"node {nid!r} has role `job` but no job block — a job "
                               "step needs `job: {kind, args}`")
    phase = d.get("phase")
    if phase is None:
        raise FlowCompileError(f"node {nid!r} has no phase — set data.phase (1, 2, 3, …)")
    try:
        phase = int(phase)
    except (TypeError, ValueError):
        raise FlowCompileError(f"node {nid!r} has a non-numeric phase {phase!r}") from None
    if phase < 1:
        raise FlowCompileError(f"node {nid!r} has phase {phase} — phases start at 1")
    risk = str(d.get("risk") or "MED").upper()
    if risk not in _RISKS:
        raise FlowCompileError(f"node {nid!r} has risk {risk!r}; expected one of {_RISKS}")
    cx = str(d.get("complexity") or "standard").lower()
    if cx not in _COMPLEXITIES:
        raise FlowCompileError(
            f"node {nid!r} has complexity {cx!r}; expected one of {_COMPLEXITIES}")
    out = {**d, "phase": phase, "risk": risk, "complexity": cx}
    # S4 — a table list, never a boolean. A string here is the mistake the
    # author will actually make ("roles" instead of ["roles"]), and Python
    # would iterate it into five one-letter table names that all refuse the
    # dispatch. Caught by name instead.
    ms = d.get("mutates_store")
    if ms not in (None, "", [], ()):
        if isinstance(ms, str) or not isinstance(ms, (list, tuple)):
            raise FlowCompileError(
                f"node {nid!r} has mutates_store {ms!r} — it must be a LIST "
                f"of table names, e.g. ['roles']")
        names = [str(t).strip() for t in ms if str(t).strip()]
        if not names:
            raise FlowCompileError(
                f"node {nid!r} has a mutates_store with no table names in it")
        out["mutates_store"] = names
    if d.get("decision_gate") is not None:
        out["decision_gate"] = _validate_gate(str(nid), d["decision_gate"])
    rp = d.get("replan")
    if rp is not None:
        if not isinstance(rp, bool):
            raise FlowCompileError(f"node {nid!r} has replan {rp!r} — use true or false")
        out["replan_allowed"] = rp
    # WP A4 — workflow-shape options. Each is ADDED ONLY WHEN SET, so a node
    # that sets none compiles to exactly the subtask it always did.
    rv = d.get("review")
    if rv is not None:
        from okuro.orchestrator.reviewer.profiles import REVIEW_MODES

        mode = str(rv).strip().lower() if isinstance(rv, str) else None
        if not mode or mode not in REVIEW_MODES:
            raise FlowCompileError(
                f"node {nid!r} has review {rv!r} — use advisory or off (leave it "
                f"out for the normal quality check)")
        out["review_mode"] = mode
    nr = d.get("no_replan")
    if nr is not None:
        if not isinstance(nr, bool):
            raise FlowCompileError(f"node {nid!r} has no_replan {nr!r} — use true or false")
        if nr and rp:
            raise FlowCompileError(
                f"node {nid!r} sets both replan: true and no_replan: true — a step "
                f"either may change the plan or never does; keep one")
        if nr:
            out["no_replan"] = True
    wb = d.get("wall_budget_h")
    if wb is not None:
        if isinstance(wb, bool) or not isinstance(wb, (int, float)) or not (0 < wb < float("inf")):
            raise FlowCompileError(
                f"node {nid!r} has wall_budget_h {wb!r} — a number of hours above 0, e.g. 6")
        if job:
            raise FlowCompileError(
                f"node {nid!r} is a job step: wall_budget_h is an agent's working "
                f"time — a job step's deadline is its job.wait_s")
        out["wall_budget_s"] = float(wb) * 3600.0
    pc = d.get("park_cap")
    if pc is not None:
        if isinstance(pc, bool) or not isinstance(pc, int) or pc < 1:
            raise FlowCompileError(
                f"node {nid!r} has park_cap {pc!r} — a whole number of parks, 1 or more")
        if job:
            raise FlowCompileError(
                f"node {nid!r} is a job step: park_cap counts an agent's parks on "
                f"jobs — a job step does not park")
        out["park_cap"] = pc
    dv = d.get("deliverable")
    if dv is not None:
        text = dv.strip() if isinstance(dv, str) else ""
        if not text or len(text) > 120:
            raise FlowCompileError(
                f"node {nid!r} has deliverable {dv!r} — a short phrase the owner reads, "
                f"e.g. 'a reviewed report' (1-120 characters)")
        out["deliverable"] = text
    return out


def _detect_cycle(node_ids: list[str], deps: dict[str, list[str]]) -> Optional[list[str]]:
    """3-colour DFS. Returns the cycle path, or None. The orchestrator's own
    validate_plan only WARNS on a cycle; a drawn workflow should not get that far."""
    WHITE, GRAY, BLACK = 0, 1, 2
    colour = {n: WHITE for n in node_ids}
    stack: list[str] = []

    def visit(n: str) -> Optional[list[str]]:
        colour[n] = GRAY
        stack.append(n)
        for m in deps.get(n, []):
            if colour.get(m) == GRAY:
                return stack[stack.index(m):] + [m]
            if colour.get(m, BLACK) == WHITE:
                found = visit(m)
                if found:
                    return found
        stack.pop()
        colour[n] = BLACK
        return None

    for n in node_ids:
        if colour[n] == WHITE:
            found = visit(n)
            if found:
                return found
    return None


def compile_flow(
    flow: Any,
    *,
    params: Optional[dict[str, Any]] = None,
    phases: Optional[Iterable[int]] = None,
    fanout: Optional[dict[str, list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Compile an okuro-flow graph into an orchestrator plan dict.

    ``params``   fills ``{placeholders}`` in prompts, names and outputs.
    ``phases``   restricts compilation to those phase numbers — this is how a
                 workflow with a fan-out runs in two passes (compile phase 1,
                 run it, then compile the rest once N is known).
    ``fanout``   ``{node_id: [item, …]}`` materializes a fan-out node into one
                 subtask per item. A fan-out node with no items supplied is
                 OMITTED, and anything depending on it is dropped with it —
                 loudly, via a warning, never silently.
    """
    params = dict(params or {})
    fanout = fanout or {}
    graph = _graph(flow)
    run_policy_of(flow)  # F5 — a malformed run policy is an authoring mistake
    auto_replan_of(flow)  # re-plan primitive — same rule for these two
    replan_review_of(flow)  # WP A4 — and for the phase-review switch
    from okuro.orchestrator.replan import DEFAULT_INVARIANTS

    known_invariants = set(DEFAULT_INVARIANTS) | set(invariants_of(flow))
    nodes = _subtask_nodes(graph)
    if not nodes:
        raise FlowCompileError(
            "flow has no subtask nodes — set data.kind='subtask' on the nodes that "
            "should run")

    wanted = set(int(p) for p in phases) if phases is not None else None

    # node id -> validated data, in canvas order
    ordered = sorted(nodes, key=_sort_key)
    data_by_id: dict[str, dict[str, Any]] = {}
    for n in ordered:
        data_by_id[str(n["id"])] = _validate_node(n)

    # edges -> dependency map (target depends on sources)
    deps: dict[str, list[str]] = {nid: [] for nid in data_by_id}
    for e in graph.get("edges") or []:
        src, tgt = str(e.get("source") or ""), str(e.get("target") or "")
        if not src or not tgt:
            continue
        if src not in data_by_id or tgt not in data_by_id:
            # An edge to a decoration node is fine on a canvas; it just carries
            # no dependency. An edge to a MISSING node is a broken graph.
            known = set(str(n.get("id")) for n in (graph.get("nodes") or []))
            if src not in known or tgt not in known:
                raise FlowCompileError(
                    f"edge {src!r}->{tgt!r} references a node that is not in the graph")
            continue
        deps[tgt].append(src)

    cycle = _detect_cycle(list(data_by_id), deps)
    if cycle:
        raise FlowCompileError(f"workflow has a dependency cycle: {' -> '.join(cycle)}")

    # Assign subtask ids: <phase>.<n>, numbered in canvas order within the phase.
    # A fan-out node claims one id per item.
    ids_by_node: dict[str, list[str]] = {}
    counters: dict[int, int] = {}
    for n in ordered:
        nid = str(n["id"])
        d = data_by_id[nid]
        ph = d["phase"]
        fan = d.get("fan_out")
        items = fanout.get(nid) if fan else None
        n_ids = len(items) if items is not None else (0 if fan else 1)
        assigned = []
        for _ in range(n_ids):
            counters[ph] = counters.get(ph, 0) + 1
            assigned.append(f"{ph}.{counters[ph]}")
        ids_by_node[nid] = assigned

    unresolved = {nid for nid, got in ids_by_node.items() if not got}
    if unresolved:
        logger.warning("flow compile: %d fan-out node(s) not materialized (%s) — "
                       "they and their dependents are omitted from this pass",
                       len(unresolved), sorted(unresolved))

    # Drop anything that (transitively) depends on an unresolved fan-out.
    dropped = set(unresolved)
    changed = True
    while changed:
        changed = False
        for nid, srcs in deps.items():
            if nid not in dropped and any(s in dropped for s in srcs):
                dropped.add(nid)
                changed = True

    by_phase: dict[int, list[dict[str, Any]]] = {}
    serialize_by_phase: dict[int, bool] = {}
    # S5 gap 4 / gap 2 — phase-level properties a node carries. The two
    # flags OR across the phase; the gate is single-owner and remembers
    # WHICH node declared it so a second one can be refused by name.
    quoteverify_by_phase: dict[int, bool] = {}
    gate_by_phase: dict[int, dict[str, Any]] = {}
    gate_owner: dict[int, str] = {}
    for n in ordered:
        nid = str(n["id"])
        d = data_by_id[nid]
        ph = d["phase"]
        if nid in dropped or (wanted is not None and ph not in wanted):
            continue
        # Dependencies keep their ids even when the source phase is not in THIS
        # pass: a two-pass compile appends to a DAG whose earlier subtasks already
        # ran, and the orchestrator's continuation contract allows referencing
        # completed subtask ids.
        dep_ids = sorted({i for s in deps[nid] for i in ids_by_node.get(s, [])})

        if d.get("serialize"):
            serialize_by_phase[ph] = True
        serialize_by_phase.setdefault(ph, False)

        if d.get("quote_verification"):
            quoteverify_by_phase[ph] = True

        node_gate = d.get("decision_gate")
        if node_gate is not None:
            prior = gate_owner.get(ph)
            if prior is not None and prior != nid:
                raise FlowCompileError(
                    f"phase {ph} has two decision gates — nodes {prior!r} and "
                    f"{nid!r} each declare one, and a phase can only pose "
                    f"one. Keep the gate on a single node.")
            gate_by_phase[ph] = node_gate
            gate_owner[ph] = nid

        items = fanout.get(nid) if d.get("fan_out") else None
        targets = items if items is not None else [None]
        for st_id, item in zip(ids_by_node[nid], targets):
            by_phase.setdefault(ph, []).append(
                _subtask(st_id, d, dep_ids, params, item, node_id=nid))

    # O7 — a skip_rounds_until target names a phase of THIS flow (by number
    # or by its phase_name) that lies ahead of the gate. Resolved to the
    # number here so the plan carries one spelling.
    all_phases = sorted({d["phase"] for d in data_by_id.values()})
    names = {}
    for n in ordered:
        d = data_by_id[str(n["id"])]
        if d.get("phase_name"):
            names.setdefault(_fmt(str(d["phase_name"]), params).strip().lower(),
                             d["phase"])
    for ph, g in gate_by_phase.items():
        g["options"] = [_resolve_skip_target(o, ph, all_phases, names,
                                             gate_owner[ph])
                        for o in g["options"]]
        if g.get("invariant") and g["invariant"] not in known_invariants:
            raise FlowCompileError(
                f"node {gate_owner[ph]!r}: decision_gate names unknown invariant "
                f"{g['invariant']!r} — known: {sorted(known_invariants)} (declare more "
                f"under graph.invariants)")

    if not by_phase:
        raise FlowCompileError(
            "nothing to compile — every subtask node was filtered out by "
            f"phases={sorted(wanted) if wanted else None} or an unmaterialized fan-out")

    out_phases: list[dict[str, Any]] = []
    for ph in sorted(by_phase):
        phase_dict: dict[str, Any] = {
            "id": ph,
            "name": _fmt(str(_phase_name(ordered, data_by_id, ph)), params),
            "serialize": serialize_by_phase.get(ph, False),
            "subtasks": by_phase[ph],
        }
        # ADDED ONLY WHEN SET. A flow that uses neither feature compiles to
        # exactly the dict it compiled to before they existed — the same
        # rule plan.yaml's writer follows, for the same reason.
        if quoteverify_by_phase.get(ph):
            phase_dict["quote_verification"] = True
        if ph in gate_by_phase:
            phase_dict["decision_gate"] = _gate_with_params(
                gate_by_phase[ph], params)
            # A GATE-BEARING PHASE SERIALIZES, and the compiler has to say
            # so itself. ``plan_to_phases`` applies that default only when
            # the plan omits ``serialize`` entirely — and this compiler
            # ALWAYS writes the key, so a drawn gate would silently get
            # parallel dispatch while a hand-written one did not. Setting
            # it here keeps one rule with one meaning on both paths.
            phase_dict["serialize"] = True
        out_phases.append(phase_dict)
    return {"phases": out_phases}


def _resolve_skip_target(opt: dict[str, Any], gate_phase: int, phases: list[int],
                         names: dict[str, int], nid: str) -> dict[str, Any]:
    eff = str(opt.get("effect") or "")
    from okuro.orchestrator.gate_effects import EFFECT_SKIP_PREFIX

    if not eff.startswith(EFFECT_SKIP_PREFIX):
        return opt
    raw = eff[len(EFFECT_SKIP_PREFIX):].strip()
    try:
        target = int(raw)
    except ValueError:
        target = names.get(raw.lower())
        if target is None:
            raise FlowCompileError(
                f"node {nid!r}: option {opt['id']!r} skips until {raw!r}, which "
                f"is neither a phase number nor a phase_name in this flow"
            ) from None
    if target not in phases:
        raise FlowCompileError(
            f"node {nid!r}: option {opt['id']!r} skips until phase {target}, "
            f"which this flow does not have (phases: {phases})")
    if target < gate_phase:
        raise FlowCompileError(
            f"node {nid!r}: option {opt['id']!r} skips until phase {target}, "
            f"behind its own gate on phase {gate_phase} — effects move forward")
    return {**opt, "effect": f"{EFFECT_SKIP_PREFIX}{target}"}


def _gate_with_params(gate: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """A validated gate with ``{placeholder}`` substitution applied.

    The gate's prompt and its option copy are read by a person, so they
    get the same treatment every other human-facing string in a compiled
    flow gets. Ids and the subject keys are NOT formatted: an id is a
    handle, and an artifact id containing a brace is a bug, not a
    template.
    """
    out: dict[str, Any] = dict(gate)
    out["prompt"] = _fmt(str(gate["prompt"]), params)
    # O7 — the Recipe a run judges is a run parameter ({recipe_id}), so the
    # two Recipe subject keys ARE templated, unlike an artifact id.
    for k in ("subject_recipe_id", "subject_recipe_version"):
        if gate.get(k):
            out[k] = _fmt(str(gate[k]), params)
    out["options"] = [
        {
            k: (_fmt(str(v), params)
                if k in ("label", "description", "pros", "cons", "risk")
                else v)
            for k, v in o.items()
        }
        for o in gate["options"]
    ]
    return out


def _phase_name(ordered: list[dict], data_by_id: dict[str, dict], phase: int) -> str:
    for n in ordered:
        d = data_by_id[str(n["id"])]
        if d["phase"] == phase and d.get("phase_name"):
            return str(d["phase_name"])
    return step_label(phase)


def _subtask(st_id: str, d: dict[str, Any], deps: list[str], params: dict[str, Any],
             item: Optional[dict[str, Any]], *, node_id: str) -> dict[str, Any]:
    """One plan subtask. A fan-out item's fields become extra ``{placeholders}``
    prefixed ``item.``, so one drawn node writes N briefs without N prompts."""
    p = dict(params)
    if item is not None:
        for k, v in item.items():
            p[f"item.{k}"] = v
    st: dict[str, Any] = {
        "id": st_id,
        "role": d["role"],
        "description": _fmt(d.get("prompt") or d.get("description") or "", p),
        "risk": d["risk"],
        "complexity": d["complexity"],
    }
    if deps:
        st["dependencies"] = deps
    if d.get("artifact_name"):
        st["artifact_name"] = _fmt(str(d["artifact_name"]), p)
    if d.get("outputs"):
        st["outputs"] = [_fmt(str(o), p) for o in d["outputs"]]
    if d.get("acceptance_criteria"):
        st["acceptance_criteria"] = [_fmt(str(a), p) for a in d["acceptance_criteria"]]
    # Wave-4 G8 typed contract fields + S4. plan_to_phases has always read
    # all four; the compiler's key list was the only thing keeping them
    # away from a drawn flow. Each is omitted when unset, so a flow that
    # names none of them compiles to the dict it always did.
    if d.get("inputs"):
        st["inputs"] = [_fmt(str(x), p) for x in d["inputs"]]
    if d.get("target_paths"):
        st["target_paths"] = [_fmt(str(x), p) for x in d["target_paths"]]
    if d.get("contract_id"):
        st["contract_id"] = _fmt(str(d["contract_id"]), p)
    if d.get("mutates_store"):
        # Table names are store identifiers, never templated copy.
        st["mutates_store"] = list(d["mutates_store"])
    if d.get("replan_allowed"):
        st["replan_allowed"] = True
    if d.get("review_mode"):
        st["review_mode"] = d["review_mode"]
    if d.get("no_replan"):
        st["no_replan"] = True
    if d.get("wall_budget_s"):
        st["wall_budget_s"] = d["wall_budget_s"]
    if d.get("park_cap"):
        st["park_cap"] = d["park_cap"]
    if d.get("deliverable"):
        st["deliverable"] = _fmt(str(d["deliverable"]), p)
    if d.get("job"):
        # O5 — shell / gpu args are argv / shell text, never templated copy.
        # O9 — a WORK kind's args are JSON for a Python entry point, so the
        # run's params ARE filled there (catalog id, request id, task dir).
        from okuro.orchestrator.job_step import template_job

        st["job"] = template_job(dict(d["job"]), lambda t: _fmt(t, p))
    st["_node_id"] = node_id      # provenance: which drawn node produced this
    return st


def _strip_provenance(plan: dict[str, Any]) -> dict[str, Any]:
    """A copy without ``_node_id``, FOR VALIDATION ONLY.

    ``validate_plan`` checks a plan against the shape an LLM planner emits, and
    an unknown key there reads as a malformed subtask. Conversion keeps the
    provenance — see ``to_phases``.
    """
    return {"phases": [
        {**ph, "subtasks": [{k: v for k, v in st.items() if k != "_node_id"}
                            for st in ph["subtasks"]]}
        for ph in plan["phases"]
    ]}


def to_phases(plan: dict[str, Any], *, role_index: Optional[dict] = None,
              strict: bool = True, validate_as: Optional[dict[str, Any]] = None) -> list:
    """Plan dict -> ``list[Phase]`` via the decomposer's PURE helpers. No LLM.

    ``strict`` (default ON, unlike an LLM plan) turns validation warnings into an
    error: a warning on a HAND-ARRANGED workflow is an authoring mistake to show
    its author, not planner fuzz to repair.

    ``validate_as`` validates a DIFFERENT (superset) plan while converting
    ``plan``. A fan-out expansion compiles only the phases it is appending, so a
    dependency on an already-completed subtask looks dangling to ``validate_plan``
    even though it is correct. Passing the full plan validates what is true
    without weakening strictness for the phases actually being added.
    """
    from okuro.orchestrator.decomposer import ADVISORY_PREFIX, plan_to_phases, validate_plan

    # Stripped for the VALIDATOR only. The conversion below keeps `_node_id`, so
    # each Subtask remembers the drawn node it came from.
    to_validate = _strip_provenance(validate_as if validate_as is not None else plan)

    if role_index is None:
        try:
            from okuro.orchestrator.config import load_role_index
            role_index = load_role_index()
        except Exception as exc:  # noqa: BLE001 — validation guards, it does not gate
            logger.warning("flow compile: role index unavailable (%s) — skipping validation", exc)
            role_index = None

    if role_index is not None:
        warnings = validate_plan(to_validate, role_index)
        for w in warnings:
            logger.warning("flow compile: %s", w)
        # P5.7 — advisories are logged but never fatal. A drawn workflow whose
        # writer node declares no `outputs` is worth a line in the log and is
        # not a broken workflow; strict mode exists to catch plans that cannot
        # RUN. Filtering here rather than at the producer keeps the advice
        # visible to the person compiling, which is the only reason to emit it.
        blocking = [w for w in warnings if not w.startswith(ADVISORY_PREFIX)]
        if blocking and strict:
            raise FlowCompileError(
                f"drawn workflow produced {len(blocking)} validation warning(s): {blocking}")
    # The UNSTRIPPED plan: plan_to_phases reads `_node_id` onto Subtask.node_id.
    return plan_to_phases(plan)


#: A ``{name}`` the compiler would fill. Identifier-shaped only, so pasted JSON
#: (``{"a": 1}``) is never read as a parameter, and ``{item.x}`` — filled per
#: fan-out item, not by the caller — never matches.
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

#: Node fields ``compile_flow`` runs through ``_fmt`` — scalar and list ones.
_TEMPLATED_SCALARS = ("artifact_name", "contract_id", "phase_name", "deliverable")
_TEMPLATED_LISTS = ("outputs", "acceptance_criteria", "inputs", "target_paths")
_TEMPLATED_GATE_OPTION = ("label", "description", "pros", "cons", "risk")


def declared_params(flow: Any) -> set[str]:
    """Every ``{placeholder}`` a run of this flow must be given a value for.

    Read from exactly the fields ``compile_flow`` formats (``_subtask``,
    ``_phase_name``, ``_gate_with_params``), on every subtask node — a node
    behind a fan-out included, since its pass-two compile fills the same
    params. ``_fmt`` leaves an unfilled placeholder in the brief verbatim, so
    a start path checks this set BEFORE the run exists: a ``{who}`` reaching
    a subagent unfilled quietly poisons its brief.
    """
    texts: list[str] = []
    for n in _subtask_nodes(_graph(flow)):
        d = n.get("data") or {}
        texts.append(str(d.get("prompt") or d.get("description") or ""))  # as _subtask
        texts += [str(d[k]) for k in _TEMPLATED_SCALARS if d.get(k)]
        for k in _TEMPLATED_LISTS:
            texts += [str(v) for v in (d.get(k) or [])]
        gate = d.get("decision_gate")
        if isinstance(gate, dict):
            texts.append(str(gate.get("prompt") or ""))
            texts += [str(gate[k]) for k in ("subject_recipe_id",
                                             "subject_recipe_version")
                      if gate.get(k)]
            for o in gate.get("options") or []:
                if isinstance(o, dict):
                    texts += [str(o[k]) for k in _TEMPLATED_GATE_OPTION if o.get(k)]
        from okuro.orchestrator.job_step import template_texts

        texts += template_texts(d.get("job"))
    return {m for t in texts for m in _PLACEHOLDER.findall(t)} - set(BUILTIN_PARAMS)


#: O9 — params every drawn run gets from the engine itself (workflow_run
#: adds them at plan time), so a caller never passes them and a start check
#: never asks for them. A caller-given value of the same name wins.
BUILTIN_PARAMS = ("task_id", "task_dir")


def fanout_nodes(flow: Any) -> dict[str, dict[str, Any]]:
    """``{node_id: fan_out spec}`` — what the caller must supply items for."""
    return {str(n["id"]): (n.get("data") or {}).get("fan_out")
            for n in _subtask_nodes(_graph(flow))
            if (n.get("data") or {}).get("fan_out")}


def gate_nodes(flow: Any) -> dict[str, dict[str, Any]]:
    """``{node_id: decision_gate block}`` for every node that DRAWS a gate.

    Read from the graph, not from a compiled plan, on purpose: ``compile_flow``
    withholds a fan-out node and everything downstream of it until its items
    exist, so a gate drawn behind a fan-out is absent from the first-pass plan.
    Asking the plan "is there a gate?" answered no for such a flow, and the
    run was created disarmed. The graph has every node from the start.
    """
    return {str(n["id"]): (n.get("data") or {}).get("decision_gate")
            for n in _subtask_nodes(_graph(flow))
            if (n.get("data") or {}).get("decision_gate")}


def fix_rounds_flow(
    *,
    rounds: int = 3,
    recipe: dict[str, Any],
    test: dict[str, Any],
    keep: dict[str, Any],
    recipe_id: str = "{recipe_id}",
    subject_from_test: bool = True,
    start_phase: int = 1,
    variants: int = 1,
    keep_sets_live: bool = True,
) -> dict[str, Any]:
    """O7 / D6 — the UNROLLED fix-rounds pattern as a drawable graph.

    ``recipe -> test -> gate`` repeated ``rounds`` times, then a ``keep``
    phase. ``recipe`` / ``test`` / ``keep`` are node ``data`` templates
    (role, prompt, job, …; ``kind`` and ``phase`` are set here). Phases, with
    ``s = start_phase``: round r = ``s+2r-2`` (recipe) and ``s+2r-1`` (test);
    keep = ``s+2·rounds``. ``start_phase`` (O9) lets the rounds follow phases
    a flow draws before them (research, consent, pull …).

    The gate judging round r sits on the phase AFTER its test (round r+1's
    recipe, or keep after the last round) — a gate is posed before its phase
    runs. Its subject is the Recipe ``recipe_id`` at the newest version
    (pinned at pose time) and, when ``subject_from_test``, round r's test
    deliverable. Options:

    * ``good`` — "good — keep": makes that version live (R1 ``set_live``,
      decision_ref = the gate) and skips the remaining rounds to keep;
    * ``fix``  — "fix: <words>": the next round runs; the words are the
      gate's rationale and reach round r+1's brief as a Locked Decision;
    * ``stop`` — ends the task as stopped by owner.

    The last round's gate has no ``fix`` (there is no next round); its
    ``good`` simply continues into keep. A gate SKIP keeps its own meaning
    ("proceed without deciding") — "no" is ``stop``, never a skip.

    O9 — ``keep_sets_live=False`` makes the keep a CHOICE, not a live move
    (a later phase confirms it, e.g. a Best test with its own gate): the
    gates carry no Recipe subject, and with ``variants=N > 1`` the ``good``
    option becomes ``keep-1`` … ``keep-N`` ("keep variant K" = the K-th
    tested version of that round, as the test deliverable lists them). A
    gate that moves the live pointer pins ONE version, so ``variants > 1``
    needs ``keep_sets_live=False``.
    """
    n = int(rounds)
    if n < 1:
        raise FlowCompileError("fix_rounds_flow needs at least one round")
    s0 = int(start_phase)
    if s0 < 1:
        raise FlowCompileError("fix_rounds_flow start_phase starts at 1")
    nv = int(variants)
    if nv < 1:
        raise FlowCompileError("fix_rounds_flow needs at least one variant")
    if nv > 1 and keep_sets_live:
        raise FlowCompileError(
            "fix_rounds_flow: variants > 1 needs keep_sets_live=False — a gate "
            "that makes a Recipe live pins exactly one version")
    keep_phase = s0 + 2 * n
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def _good(r: int, last: bool) -> list[dict[str, Any]]:
        effect = "continue" if last else f"skip_rounds_until:{keep_phase}"
        if nv == 1:
            opt = {"id": "good", "label": "good — keep",
                   "description": f"Keep round {r}'s Recipe version"
                                  + (" as the live one." if keep_sets_live else "."),
                   "effect": effect}
            if keep_sets_live:
                opt["sets_recipe_live"] = True
            return [opt]
        return [{"id": f"keep-{k}", "label": f"keep variant {k}",
                 "description": f"Keep variant {k} of round {r} (the {k}. version "
                                f"in the test report).",
                 "effect": effect} for k in range(1, nv + 1)]

    def _gate(r: int) -> dict[str, Any]:
        last = r == n
        opts: list[dict[str, Any]] = _good(r, last)
        if not last:
            opts.append({
                "id": "fix", "label": "fix: <words>",
                "description": "Say what to change in the rationale — the next "
                               "round's brief carries it.",
                "effect": "continue",
            })
        opts.append({"id": "stop", "label": "stop",
                     "description": "End the run here; nothing later runs.",
                     "effect": "stop"})
        g: dict[str, Any] = {
            "id": f"gate-round-{r}",
            "prompt": f"Round {r} of {n}: keep this Recipe, fix it, or stop?",
            "options": opts,
        }
        if keep_sets_live:
            g["subject_recipe_id"] = recipe_id
            g["subject_recipe_version"] = "latest"
        if subject_from_test:
            g["subject_from_phase"] = s0 + 2 * r - 1
        return g

    prev = ""
    y = 0
    for r in range(1, n + 1):
        rid, tid = f"recipe-{r}", f"test-{r}"
        rdata = {**recipe, "kind": NODE_KIND, "phase": s0 + 2 * r - 2,
                 "phase_name": f"Round {r} — recipe"}
        if r > 1:
            rdata["decision_gate"] = _gate(r - 1)
        nodes.append({"id": rid, "position": {"x": 0, "y": y}, "data": rdata})
        y += 100
        nodes.append({"id": tid, "position": {"x": 0, "y": y},
                      "data": {**test, "kind": NODE_KIND, "phase": s0 + 2 * r - 1,
                               "phase_name": f"Round {r} — test"}})
        y += 100
        if prev:
            edges.append({"id": f"e-{prev}-{rid}", "source": prev, "target": rid})
        edges.append({"id": f"e-{rid}-{tid}", "source": rid, "target": tid})
        prev = tid
    nodes.append({"id": "keep", "position": {"x": 0, "y": y},
                  "data": {**keep, "kind": NODE_KIND, "phase": keep_phase,
                           "phase_name": keep.get("phase_name") or "Keep",
                           "decision_gate": _gate(n)}})
    edges.append({"id": f"e-{prev}-keep", "source": prev, "target": "keep"})
    return {"nodes": nodes, "edges": edges}
