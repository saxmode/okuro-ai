# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One schema for the run options every create surface accepts.
# index: allowed values | SOURCES / check_source | gates_for |
#   RunOptions (B9: the one schema — engine_argv / from_engine_args /
#   create_kwargs / from_task_data) |
#   DEFAULT_RUN_POLICY | workflow_run_policy | effective_auto_approve_risk (F5)
#   | workflow_project (graph.project, stored then shipped)
#   | workflow_replan_defaults (graph.invariants + graph.auto_replan
#   + graph.replan_review, WP A4)
# AGENT_HEADER_END -->
"""One schema for task run options (system map 2026-09-27, R11).

Each surface validated a knob on its own: REST accepted any ``review_trigger``
and answered 202 while the engine's argparse rejected it and exited, so the
task never existed; nobody validated ``preferred_cli`` before the engine had
already written task.yaml. The engine parser, the REST model and MCP now read
their allowed values from HERE, so whatever an edge accepts the engine runs,
with the same meaning.

B9 (system map 2026-10-07, R7) — the allowed VALUES were shared, the option
SET was not: every creator copied the engine argv by hand and each forwarded a
different subset (none forwarded workflow_id / auto_replan / invariants /
enable_gates), and the recurring scheduler wrote task.yaml itself. ``RunOptions``
is the one option set: a creator builds one, ``engine_argv`` carries it to the
engine, ``from_engine_args`` reads it back, and ``create_kwargs`` hands it to
``state.create_task`` — the one writer of a new task.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, fields
from typing import Any, Optional

INTELLIGENCE_LEVELS: tuple[str, ...] = ("", "low", "balanced", "high", "max")
REVIEW_TRIGGERS: tuple[str, ...] = ("", "per_artifact", "closeout")
MODES: tuple[str, ...] = ("auto-execute", "deliberate")
AUTO_APPROVE_RISKS: tuple[str, ...] = ("none", "medium", "high")


def check_choice(name: str, value: Optional[str], allowed: tuple[str, ...]) -> Optional[str]:
    """Return ``value`` when allowed (``None`` passes through), else raise."""
    if value is None or value in allowed:
        return value
    shown = ", ".join(repr(a) for a in allowed if a) or "''"
    raise ValueError(f"{name}={value!r} is not supported — use one of {shown}")


def check_preferred_cli(value: Optional[str]) -> Optional[str]:
    """Validate a CLI preference exactly as the engine will apply it."""
    if not value:
        return value
    from okuro.orchestrator.config import apply_cli_preference, load_config

    apply_cli_preference(load_config(), value)   # raises ValueError if unknown
    return value


def gates_for(intelligence: Optional[str], *, auto_execute: bool = False,
              enable_gates: bool = False, workflow_id: Optional[str] = None) -> bool:
    """Whether decision gates pause the task — the ONE derivation (R1).

    intelligence=max arms gates unless explicitly opted out; ``enable_gates``
    forces them. Create, the intelligence toggle and a continuation that
    changes the level all derive through here, so the same value means the
    same gates whenever it is set.

    ``workflow_id`` (O1): a task bound to a drawn workflow that carries a
    decision gate is ALWAYS armed — ``auto_execute`` and a lowered
    intelligence do not disarm it, because a drawn gate is the author saying
    this step needs an answer (``workflow_run.workflow_draws_gate``). Before
    this only the recurring scheduler knew that; the engine CLI, the prism
    launcher, the intelligence toggle and a continuation all derived gates
    without it, so the same drawn approval was asked or silently skipped
    depending on who started the run.
    """
    if workflow_id:
        from okuro.orchestrator.workflow_run import workflow_draws_gate

        if workflow_draws_gate(workflow_id):
            return True
    return bool(enable_gates or ((intelligence or "") == "max" and not auto_execute))


# --- B9: who started a task, and the one option set --------------------------

#: Who started a task, recorded as task.yaml ``source`` (``kind`` or
#: ``kind:ref``). Nothing branches on it — it is how a reader (and the system
#: map's C02 row) tells a recurring run from an MCP start from a todo solve.
SOURCES: tuple[str, ...] = (
    "api",          # POST /api/tasks (web UI, any HTTP caller)
    "mcp",          # orchestrator_create
    "designer",     # the workflow designer's Run
    "workflow",     # POST /api/workflows/{id}/run, no caller named
    "prism",        # prism deck launcher
    "onboarding",   # the onboarding request consumer (a Try's planned run)
    "recurring",    # the recurring scheduler
    "todo",         # todo solve
    "suggestion",   # a continuation suggestion spawned as a new task
    "roles",        # role refresh / structure spawns
    "handover",     # handover registry -> orchestrator target
    "proposal",     # proposals API (ref = signal id)
    "cli",          # `okuro run`, the engine CLI by hand
)
_SOURCE_REF = re.compile(r"^[A-Za-z0-9_.:/@-]{1,200}$")


def check_source(value: Optional[str]) -> str:
    """``kind`` or ``kind:ref`` with ``kind`` in ``SOURCES``; "" passes."""
    value = (value or "").strip()
    if not value:
        return ""
    kind, _, ref = value.partition(":")
    if kind not in SOURCES:
        raise ValueError(f"source={value!r} is not supported — use one of "
                         f"{', '.join(SOURCES)} (optionally kind:ref)")
    if ref and not _SOURCE_REF.match(ref):
        raise ValueError(f"source ref {ref!r} must be a plain id")
    return value


def _tri(value: Optional[bool]) -> Optional[str]:
    return None if value is None else ("true" if value else "false")


@dataclass
class RunOptions:
    """Every option a task is created with — THE one set (B9).

    Defaults are what a task gets when nobody chose; every creator builds this
    and nothing else, so an option one surface forwards cannot be one another
    surface drops. ``yes`` is the engine's ``--yes`` (skip the plan prompt;
    the engine persists it as ``auto_approve_yes``); the rest are task fields.
    """

    mode: str = "auto-execute"
    intelligence: str = ""
    review_trigger: str = ""
    preferred_cli: str = ""
    required_roles: list[str] = field(default_factory=list)
    auto_approve_risk: str = "none"
    yes: bool = False
    # Gate inputs. Gates are DERIVED (``gates()``), never passed as a result.
    auto_execute: bool = False
    enable_gates: bool = False
    plan_gate: bool = False
    fast_track: bool = False
    verify_command: str = ""
    audience: str = ""
    delivery_channel: str = ""
    delivery_brand_id: str = ""
    deliberate_continuations: Optional[bool] = None
    autopilot: Optional[bool] = None
    # Re-plan safety keys. None / {} = the workflow's declaration (else on).
    auto_replan: Optional[bool] = None
    invariants: dict = field(default_factory=dict)
    # WP A4 — the re-plan phase review for this task. None = the workflow's
    # graph.replan_review (else on); False = off for this task.
    replan_review: Optional[bool] = None
    workflow_id: str = ""
    workflow_params: dict = field(default_factory=dict)
    source_todo_id: str = ""
    source_thought_id: str = ""
    source: str = ""
    # The owner's advance download permission from "Try" (P1 = A; built by
    # authority.validate_pre_consent). {} = none: the run asks (D1c).
    pre_consent: dict = field(default_factory=dict)
    # Onboarding v2 P4 — the onboarding request a planned onboarding run
    # serves (onboarding_binding). "" = not an onboarding run.
    onboarding_request_id: str = ""

    def validated(self) -> "RunOptions":
        """Raise ``ValueError`` naming the first option outside the schema."""
        from okuro.orchestrator.replan import validate_invariants

        check_choice("mode", self.mode, MODES)
        check_choice("intelligence", self.intelligence or "", INTELLIGENCE_LEVELS)
        check_choice("review_trigger", self.review_trigger or "", REVIEW_TRIGGERS)
        check_choice("auto_approve_risk", self.auto_approve_risk, AUTO_APPROVE_RISKS)
        check_preferred_cli(self.preferred_cli)
        check_source(self.source)
        validate_invariants(self.invariants or {})
        if not isinstance(self.workflow_params, dict):
            raise ValueError("workflow_params must be a mapping {placeholder: value}")
        for k in self.workflow_params:
            if not str(k).strip() or "=" in str(k):
                raise ValueError(f"workflow param name {k!r} is not a plain name")
        if self.pre_consent:
            from okuro.orchestrator.authority import check_pre_consent_record

            check_pre_consent_record(self.pre_consent)
        rid = str(self.onboarding_request_id or "")
        if rid and (rid != rid.strip() or not _SOURCE_REF.match(rid)):
            raise ValueError(f"onboarding_request_id {rid!r} must be a plain id")
        return self

    def gates(self) -> bool:
        """``gates_for`` asked with every gate input this run carries."""
        return gates_for(self.intelligence, auto_execute=self.auto_execute,
                         enable_gates=self.enable_gates, workflow_id=self.workflow_id)

    def create_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``state.create_task`` — what the task stores."""
        return {
            "mode": self.mode,
            "intelligence": self.intelligence or None,
            "review_trigger": self.review_trigger or None,
            "preferred_cli": self.preferred_cli or None,
            "required_roles": list(self.required_roles) or None,
            "auto_approve_risk": self.auto_approve_risk,
            "gates_enabled": self.gates(),
            "plan_gate": self.plan_gate,
            "fast_track": self.fast_track,
            "verify_command": self.verify_command or None,
            "audience": self.audience or None,
            "delivery_channel": self.delivery_channel or None,
            "delivery_brand_id": self.delivery_brand_id or None,
            "deliberate_continuations": self.deliberate_continuations,
            "autopilot": self.autopilot,
            "auto_replan": self.auto_replan,
            "replan_review": self.replan_review,
            "invariants": dict(self.invariants or {}),
            "workflow_id": self.workflow_id or None,
            "workflow_params": {str(k): "" if v is None else str(v)
                                for k, v in (self.workflow_params or {}).items()},
            "source_todo_id": self.source_todo_id or None,
            "source_thought_id": self.source_thought_id or None,
            "source": self.source or None,
            "pre_consent": dict(self.pre_consent) or None,
            "onboarding_request_id": self.onboarding_request_id or None,
        }

    def engine_argv(self, task_id: str, description: str, *,
                    dry_run: bool = False, python: Optional[str] = None) -> list[str]:
        """The engine's new-task invocation carrying every option — the ONE
        place an engine argv is built (``from_engine_args`` reads it back).
        Only non-defaults are written, so a plain task's argv stays short."""
        import sys

        cmd = [python or sys.executable, "-m", "okuro.orchestrator.engine",
               "--task-id", task_id]
        if self.mode != "auto-execute":
            cmd += ["--mode", self.mode]
        if self.yes:
            cmd.append("--yes")
        if dry_run:
            cmd.append("--dry-run")
        for flag, value in (
            ("--preferred-cli", self.preferred_cli),
            ("--intelligence", self.intelligence),
            ("--review-trigger", self.review_trigger),
            ("--required-roles", ",".join(self.required_roles)),
            ("--source-todo-id", self.source_todo_id),
            ("--source-thought-id", self.source_thought_id),
            ("--verify-command", self.verify_command),
            ("--workflow", self.workflow_id),
            ("--source", self.source),
            ("--onboarding-request", self.onboarding_request_id),
        ):
            if value:
                cmd += [flag, value]
        for key, value in (self.workflow_params or {}).items():
            cmd += ["--workflow-param", f"{key}={'' if value is None else value}"]
        if self.auto_approve_risk != "none":
            cmd += ["--auto-approve-risk", self.auto_approve_risk]
        for flag, on in (("--auto-execute", self.auto_execute),
                         ("--enable-gates", self.enable_gates),
                         ("--plan-gate", self.plan_gate),
                         ("--fast-track", self.fast_track)):
            if on:
                cmd.append(flag)
        # A channel or brand configures nothing without a recipient (P5.4).
        if self.audience:
            cmd += ["--audience", self.audience]
            if self.delivery_channel:
                cmd += ["--delivery-channel", self.delivery_channel]
            if self.delivery_brand_id:
                cmd += ["--delivery-brand", self.delivery_brand_id]
        for flag, value in (("--deliberate-continuations", self.deliberate_continuations),
                            ("--autopilot", self.autopilot),
                            ("--auto-replan", self.auto_replan),
                            ("--replan-review", self.replan_review)):
            if value is not None:
                cmd += [flag, _tri(value)]
        if self.invariants:
            cmd += ["--invariants", json.dumps(self.invariants, sort_keys=True)]
        if self.pre_consent:
            cmd += ["--pre-consent", json.dumps(self.pre_consent, sort_keys=True)]
        cmd.append(description)
        return cmd

    @classmethod
    def from_engine_args(cls, args) -> "RunOptions":
        """The options an engine invocation carries (argparse namespace)."""
        g = lambda name, default=None: getattr(args, name, default)  # noqa: E731
        roles = g("required_roles") or ""
        raw_inv = g("invariants") or ""
        try:
            invariants = json.loads(raw_inv) if raw_inv else {}
        except ValueError as exc:
            raise ValueError(f"--invariants is not JSON: {exc}") from exc
        params: dict[str, str] = {}
        for raw in g("workflow_param") or []:
            key, sep, value = raw.partition("=")
            if not sep or not key.strip():
                raise ValueError(f"--workflow-param expects KEY=VALUE, got {raw!r}")
            params[key.strip()] = value
        raw_pc = g("pre_consent") or ""
        try:
            pre_consent = json.loads(raw_pc) if raw_pc else {}
        except ValueError as exc:
            raise ValueError(f"--pre-consent is not JSON: {exc}") from exc
        tri = lambda v: None if v is None else v == "true"  # noqa: E731
        return cls(
            mode=g("mode") or "auto-execute",
            intelligence=g("intelligence") or "",
            review_trigger=g("review_trigger") or "",
            preferred_cli=g("preferred_cli") or "",
            required_roles=[r.strip() for r in roles.split(",") if r.strip()],
            auto_approve_risk=g("auto_approve_risk") or "none",
            yes=bool(g("yes", False)),
            auto_execute=bool(g("auto_execute", False)),
            enable_gates=bool(g("enable_gates", False)),
            plan_gate=bool(g("plan_gate", False)),
            fast_track=bool(g("fast_track", False)),
            verify_command=g("verify_command") or "",
            audience=g("audience") or "",
            delivery_channel=g("delivery_channel") or "",
            delivery_brand_id=g("delivery_brand") or "",
            deliberate_continuations=tri(g("deliberate_continuations")),
            autopilot=tri(g("autopilot")),
            auto_replan=tri(g("auto_replan")),
            replan_review=tri(g("replan_review")),
            invariants=invariants,
            workflow_id=g("workflow") or "",
            workflow_params=params,
            source_todo_id=g("source_todo_id") or "",
            source_thought_id=g("source_thought_id") or "",
            source=g("source") or "",
            pre_consent=pre_consent,
            onboarding_request_id=g("onboarding_request") or "",
        )

    @classmethod
    def from_task_data(cls, data: dict, **overrides) -> "RunOptions":
        """A NEW task that runs like an existing one (a suggestion spawned
        from its parent): the parent's operator profile and its safety keys —
        the same gates (as stored, not re-derived), the same invariants and
        auto_replan. Not the workflow (the new task is planned, not drawn),
        not the delivery recipient, not autopilot / fast_track (each lowers
        oversight and was chosen for the parent alone), not the pre-consent
        (the owner gave it for the parent's named download)."""
        risk = str(data.get("auto_approve_risk") or "none").lower()
        if risk not in AUTO_APPROVE_RISKS:
            risk = "none"
        gated = bool(data.get("gates_enabled"))
        opts = cls(
            intelligence=str(data.get("intelligence") or ""),
            review_trigger=str(data.get("review_trigger") or ""),
            preferred_cli=str(data.get("preferred_cli") or ""),
            required_roles=[str(r) for r in data.get("required_roles") or []],
            auto_approve_risk=risk,
            # Same gates as the parent: forced on when it had them, the
            # intelligence=max derivation opted out when it did not.
            enable_gates=gated,
            auto_execute=not gated,
            auto_replan=(False if data.get("auto_replan") is False else None),
            invariants=dict(data.get("invariants") or {}),
        )
        for name, value in overrides.items():
            setattr(opts, name, value)
        return opts


#: Field names of the schema — for tests and surfaces that enumerate it.
RUN_OPTION_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(RunOptions))


# --- F5: the per-workflow run policy -------------------------------------------

#: What a run gets when its workflow declares no policy and ships none — and
#: what every fresh (workflow-less) task keeps: ask before MED/HIGH steps.
DEFAULT_RUN_POLICY: dict[str, str] = {"auto_approve_risk": "none"}

_RISK_ORDER = {r: i for i, r in enumerate(AUTO_APPROVE_RISKS)}


def _shipped_run_policy(workflow_id: str) -> Optional[dict[str, str]]:
    """The policy the BUNDLED definition of ``workflow_id`` declares, if any."""
    from okuro.fsutil import data_entries
    from okuro.orchestrator.flow_compiler import run_policy_of
    from okuro.orchestrator.workflow_store import bundled_workflows_dir
    from okuro.orchestrator.yamlfast import yload

    src = bundled_workflows_dir()
    if not src.is_dir():
        return None
    for path in data_entries(src, suffixes=(".yaml",)):
        try:
            data = yload(path.read_text()) or {}
        except Exception:  # noqa: BLE001 — install_bundled_workflows reports it
            continue
        if isinstance(data, dict) and str(data.get("id") or path.stem) == workflow_id:
            return run_policy_of(data)
    return None


def workflow_run_policy(workflow_id: Optional[str]) -> dict[str, str]:
    """THE run policy of a workflow — read at task creation for every caller.

    Every start of a drawn workflow ends in ``state.create_task`` (the engine's
    new-task branch: onboarding consumer, POST /api/workflows/{id}/run, MCP
    ``orchestrator_create(workflow_id)``, the designer's Run, the prism
    launcher, the engine CLI) or ``recurring.create_recurring_run``; both ask
    here, so the same workflow runs with the same autonomy whoever started it.

    Resolution, first hit wins, plus ``source`` naming which one answered:

    1. ``declared`` — the stored workflow's ``graph.run_policy``
    2. ``shipped``  — the bundled definition of the same id. The store never
       overwrites an owner-edited row (``install_bundled_workflows``), so an
       edit made before the policy existed must not silently drop it.
    3. ``default``  — ``DEFAULT_RUN_POLICY``

    A malformed declared policy raises ``FlowCompileError`` — the start's
    strict compile refuses the same workflow first.
    """
    wf_id = (workflow_id or "").strip()
    if not wf_id:
        return {**DEFAULT_RUN_POLICY, "source": "default"}
    from okuro.orchestrator.flow_compiler import run_policy_of
    from okuro.orchestrator.workflow_store import get_workflow

    doc = get_workflow(wf_id)
    declared = run_policy_of(doc) if doc is not None else None
    if declared is not None:
        return {**DEFAULT_RUN_POLICY, **declared, "source": "declared"}
    shipped = _shipped_run_policy(wf_id)
    if shipped is not None:
        return {**DEFAULT_RUN_POLICY, **shipped, "source": "shipped"}
    return {**DEFAULT_RUN_POLICY, "source": "default"}


def workflow_replan_defaults(workflow_id: Optional[str]) -> dict:
    """A workflow's re-plan defaults: ``{"invariants": {...}, "auto_replan":
    True|False|None, "replan_review": True|False|None}`` from
    ``graph.invariants`` / ``graph.auto_replan`` / ``graph.replan_review`` of
    the stored row, else of the bundled definition (an owner-edited row made
    before these keys existed must not lose them). Read by
    ``state.create_task`` for every start. A malformed declaration raises
    (FlowCompileError) — the start's strict compile refuses it first anyway.
    """
    wf_id = (workflow_id or "").strip()
    out: dict = {"invariants": {}, "auto_replan": None, "replan_review": None}
    if not wf_id:
        return out
    from okuro.fsutil import data_entries
    from okuro.orchestrator.flow_compiler import (
        _graph, auto_replan_of, invariants_of, replan_review_of,
    )
    from okuro.orchestrator.workflow_store import bundled_workflows_dir, get_workflow
    from okuro.orchestrator.yamlfast import yload

    docs = []
    doc = get_workflow(wf_id)
    if doc is not None:
        docs.append(doc)
    src = bundled_workflows_dir()
    for path in data_entries(src, suffixes=(".yaml",)):
        try:
            data = yload(path.read_text()) or {}
        except Exception:  # noqa: BLE001 — install_bundled_workflows reports it
            continue
        if isinstance(data, dict) and str(data.get("id") or path.stem) == wf_id:
            docs.append(data)
            break
    for d in docs:
        g = _graph(d)
        if "invariants" in g and not out["invariants"]:
            out["invariants"] = invariants_of(d)
        if "auto_replan" in g and out["auto_replan"] is None:
            out["auto_replan"] = auto_replan_of(d)
        if "replan_review" in g and out["replan_review"] is None:
            out["replan_review"] = replan_review_of(d)
    return out


def workflow_project(workflow_id: Optional[str]) -> Optional[str]:
    """The project a workflow's runs are filed under — ``graph.project`` of
    the stored row, else of the bundled definition (the store never
    overwrites an owner-edited row, so a key added in a later release must
    still apply). None when neither declares one. Never raises: callers
    complete an artifact's attribution and must not fail the write."""
    wf_id = (workflow_id or "").strip()
    if not wf_id:
        return None
    from okuro.orchestrator.flow_compiler import project_of

    try:
        from okuro.orchestrator.workflow_store import get_workflow

        doc = get_workflow(wf_id)
        declared = project_of(doc) if doc is not None else None
        if declared:
            return declared
    except Exception:  # noqa: BLE001 — fall through to the shipped definition
        pass
    from okuro.fsutil import data_entries
    from okuro.orchestrator.workflow_store import bundled_workflows_dir
    from okuro.orchestrator.yamlfast import yload

    try:
        src = bundled_workflows_dir()
        for path in data_entries(src, suffixes=(".yaml",)):
            data = yload(path.read_text()) or {}
            if isinstance(data, dict) and str(data.get("id") or path.stem) == wf_id:
                return project_of(data)
    except Exception:  # noqa: BLE001
        return None
    return None


def effective_auto_approve_risk(workflow_id: Optional[str], requested: Optional[str]) -> str:
    """The ``auto_approve_risk`` a new task runs with.

    No workflow: the caller's value (a fresh task keeps today's behaviour).
    A workflow: its run policy is the FLOOR — a caller may ask for more
    autonomy explicitly, never get less than the workflow declares, so a
    caller that passes nothing (the common case) behaves like every other.
    """
    req = (requested or "none").strip().lower()
    if req not in _RISK_ORDER:
        req = "none"
    if not (workflow_id or "").strip():
        return req
    policy = workflow_run_policy(workflow_id)["auto_approve_risk"]
    return max(req, policy, key=_RISK_ORDER.__getitem__)
