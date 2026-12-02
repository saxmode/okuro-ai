# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Okuro Orchestrator Configuration
# index:
#   imports
#   class CLIToolConfig
#   class ExecutionConfig
#   class SentinelConfig
#   class OrchestratorConfig
#   class SenseConfig
#   class Config
#   def load_config
#   def _default_cli_from_detected
#   def _render_default_config_yaml
#   def _generate_default_config
#   def validate_cli_binaries
#   def get_cli_tool_config
#   def get_cli_command_parts
#   def apply_cli_preference
#   def resolve_role
#   def load_role_index
# AGENT_HEADER_END -->
"""
Okuro Orchestrator Configuration

Loads config.yaml, resolves paths, reads role index from okuro.db.
"""

import logging
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional
from okuro.orchestrator.yamlfast import yload
from okuro.db.engine import okuro_home

_config_logger = logging.getLogger(__name__)

# Canonical, provider-agnostic tier vocabulary — the SINGLE source of truth.
# A role's tier MUST be one of these; each provider's tier_map maps them to a
# concrete model. `critical` is the top rung (fable on claude); it is canonical
# even where a provider's tier_map has not yet declared it. Anything outside
# this set is a bug — the resolver logs it loudly instead of silently running
# it as standard (the failure mode migration 106 cleaned up).
CANONICAL_TIERS: Tuple[str, ...] = ("fast", "standard", "strategic", "critical")

_TIER_RANK = {t: i for i, t in enumerate(CANONICAL_TIERS)}

# The most role body that may be INLINED into a prompt, in characters.
#
# Derived, not chosen: the host result envelope is 50,000 characters, the
# bootstrap packet's two halves already claim roughly two thirds of it, and a
# role body is injected ALONGSIDE that packet — so a body has about 17,300
# characters before it starts pushing out the context it was meant to
# specialise. Measured 2026-09-17: `system-documenter` carries a 33,655-char
# FULL body that flowed into deliberation positions raw, nearly twice the
# budget for the role alone.
#
# This is a READ-side cap on purpose. The owner ruled (2026-09-17, Q6) that the
# FULL grade is an on-demand references tier rather than a defect to compress:
# it stays as long as its author wrote it, and callers who want all of it ask
# for it explicitly via `roles_get(level="full")`. What must not happen is a
# body of that size arriving UNASKED in a dispatch prompt.
ROLE_BODY_INLINE_CAP: int = 17_300

#: Appended when a body is capped, so the reader knows the brief is partial and
#: where the rest is. A silent truncation reads as a role that simply stops
#: mid-sentence.
ROLE_BODY_TRUNCATION_NOTICE = (
    '[okuro: role body truncated at 17,300 chars — the full grade is '
    'on-demand via roles_get(level="full")]'
)


def resolve_unit_tier(unit, task) -> str:
    """The tier for ONE dispatchable unit — a subtask or a DAG execution node.

    A unit's ``complexity`` IS its tier: the vocabularies are the same words
    (fast|standard|strategic, a subset of CANONICAL_TIERS). The field has always
    been carried through the plan and validated, but until now both dispatch
    paths ignored it and derived the tier from ``task.intelligence`` alone — so a
    planner (or a human drawing a workflow) could mark a subtask strategic and it
    would silently run as standard.

    ``task.intelligence == "max"`` still applies, but only ever UPGRADES: asking
    for maximum intelligence must not quietly make a strategic unit cheaper.

    Measured before making it live: across 200 recent task plans every subtask
    was ``standard``, so honouring the field changes nothing for existing work —
    it only gives drawn workflows the per-node control they declare.
    """
    tier = (getattr(unit, "complexity", "") or "standard").strip().lower()
    if tier not in _TIER_RANK:
        _config_logger.warning(
            "unknown complexity %r on %r — running as standard; expected one of %s",
            tier, getattr(unit, "id", "?"), CANONICAL_TIERS)
        tier = "standard"
    if getattr(task, "intelligence", "") == "max" and _TIER_RANK[tier] < _TIER_RANK["strategic"]:
        tier = "strategic"
    return tier

# Canonical, provider-agnostic effort (thinking-depth) vocabulary — the SINGLE
# source of truth. Claude's GA effort set; each provider's effort_map maps these
# to its own values, capping where the provider tops out (codex/agy -> high).
# Orthogonal to CANONICAL_TIERS: tier picks the model, effort picks how hard it
# thinks. Verified 2026-07-22 against `claude --effort` (all 5 accepted).
CANONICAL_EFFORTS: Tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

# Canonical retry cap — the SINGLE source of truth for "how many retry
# attempts a subtask gets before it escalates". Every fallback that
# previously hard-coded a literal (pipeline, deliberation, engine work
# loops) imports THIS constant, so a library/test caller with no config
# in scope behaves identically to a configured run. MUST equal the
# `execution.max_retries` default rendered in the bundled config.yaml
# (see _render_default_config_yaml) — verified by tests.
DEFAULT_MAX_RETRIES = 2

# Default config search path
_DEFAULT_CONFIG_PATHS = [
    okuro_home() / "orchestrator" / "config.yaml",
    Path("config.yaml"),
]

# Package-bundled prompts (fallback when no prompts_dir configured).
# Resolved via importlib.resources so the lookup works in zipped/wheel
# installs as well as normal pip-editable layouts. as_file() is the
# concrete-path bridge for callers that pass the result to pathlib APIs.
def _resolve_package_prompts_dir() -> Path:
    try:
        from importlib.resources import files
        traversable = files("okuro.orchestrator").joinpath("prompts")
        return Path(str(traversable))
    except Exception:
        # Fallback for older Python or unusual install shapes.
        return Path(__file__).parent / "prompts"


_PACKAGE_PROMPTS_DIR = _resolve_package_prompts_dir()


@dataclass
class CLIToolConfig:
    """Configuration for a CLI tool.

    Two orthogonal routing axes:
    - ``tier_map``   maps a role's tier (fast/standard/strategic/critical) to a
      concrete model name (or "" = let the CLI pick its own default).
    - ``effort_map`` maps a role's effort (low/medium/high/xhigh/max) to this
      provider's own effort value, capping where the provider tops out (codex
      and agy top out at ``high``). ``effort_flag`` is the CLI flag that carries
      it (``--effort`` for claude/agy, ``-c`` for codex). Empty ``effort_flag``
      means the provider exposes no effort knob — effort is silently skipped.
    """
    binary: str
    autonomous_flags: List[str]
    interactive_flags: List[str]
    model_flag: str
    tier_map: Dict[str, str]
    effort_flag: str = ""
    effort_map: Dict[str, str] = field(default_factory=dict)
    # Spawn isolation for the STREAMING path (bridge/streaming). Resolved by
    # resolve_stream_isolation(): claude gets CLAUDE_STREAM_ISOLATION_DEFAULTS
    # merged under whatever config.yaml says; every other tool gets {} (off).
    # Read by orchestrator.spawn_isolation — NOT by autonomous_flags, which
    # the streaming adapter never reads (its argv is built in the adapter).
    stream_isolation: Dict[str, Any] = field(default_factory=dict)


#: Streaming claude subagent spawn isolation — the defaults when config.yaml
#: carries no ``cli.tools.claude.stream_isolation`` block. ON by default: a
#: config file written before this key existed must still get the slim spawn,
#: or the key is as dead as ``autonomous_flags`` is on the streaming path.
#:
#: MEASURED 2026-10-08 (claude 2.1.294, sonnet, one turn): turn-1 44,487 ->
#: 22,164 tokens, wall 34.3 s -> 3.8 s; okuro MCP connected; Stop hooks from
#: the --settings file fired.
#:
#: enabled                 --strict-mcp-config + --setting-sources + --settings
#: setting_sources         value for --setting-sources ("" = no user/project/local)
#: hook_events             okuro gate hooks put back via --settings
#:                         (UserPromptSubmit §COMM injection deliberately absent)
#: always_thinking         alwaysThinkingEnabled in the --settings file. Whether
#:                         claude -p honours it from --settings is UNVERIFIED —
#:                         no thinking/effort signal in result JSON, init event
#:                         or debug log (probed 2026-10-08).
#: effort                  canonical effort -> argv via effort_flag/effort_map
#:                         (--effort is a documented CLI flag) and effortLevel in
#:                         the settings file; "" = neither. "high" = what
#:                         subagents inherited from ~/.claude/settings.json.
#: passthrough_mcp_servers user-scope ~/.claude.json servers re-added to a
#:                         spawn whose ROLE lists the server name in its
#:                         ``tools`` column. playwright: the only non-okuro
#:                         MCP server orchestrator subagents used for task work
#:                         in the 30 days to 2026-10-08 (38 calls, 5 sessions).
#: disallowed_tools        claude built-ins a subagent may not call
#:                         (``--disallowedTools``). Agent: a subagent that
#:                         starts its own subagents multiplies the spend of one
#:                         subtask with no bound okuro can see. Grep/Glob are
#:                         NOT here: the core protocol sanctions them as the
#:                         fallback after cortex. MEASURED 2026-10-09: 0 Agent,
#:                         Grep or Glob calls in 57 subagent sessions over 30
#:                         days, so the block costs no current work. This key
#:                         replaces the ``--disallowedTools Agent,Glob,Grep`` in
#:                         ``autonomous_flags``, which the streaming path never
#:                         read.
CLAUDE_STREAM_ISOLATION_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "setting_sources": "",
    "hook_events": ["PreToolUse", "Stop"],
    "always_thinking": True,
    "effort": "high",
    "passthrough_mcp_servers": ["playwright"],
    "disallowed_tools": ["Agent"],
}


def resolve_stream_isolation(tool_name: str, raw: Any) -> Dict[str, Any]:
    """Merge a tool's ``stream_isolation`` block over its defaults.

    Only claude has defaults (the flags are claude CLI flags). A non-dict
    value is ignored rather than fatal — a malformed block must not stop the
    orchestrator loading; it falls back to the defaults.
    """
    base: Dict[str, Any] = (
        dict(CLAUDE_STREAM_ISOLATION_DEFAULTS) if tool_name == "claude" else {}
    )
    if isinstance(raw, dict):
        base.update(raw)
    elif raw is not None:
        _config_logger.warning(
            "cli.tools.%s.stream_isolation is %s, not a mapping — using defaults",
            tool_name, type(raw).__name__,
        )
    return base


@dataclass
class ExecutionConfig:
    """Execution settings."""
    subtask_timeout: int
    max_retries: int
    risk_enforcement: bool
    max_parallel: int = 3
    # F1 — when True, a phase whose reviewer FAILs after the retry budget is
    # exhausted does NOT park on `blocked_review` waiting for a human; the
    # engine classifies the failure, emits a `review_overridden` event, and
    # advances. Scoped to verdict==FAIL only — a NEEDS_USER verdict is a real
    # decision request and still parks. Default False (preserve blocking).
    continue_on_review_exhausted: bool = False


@dataclass
class SentinelConfig:
    """Sentinel settings."""
    enabled: bool
    check_interval: int
    # Wave-6 G19 — minutes a subtask may run before sentinel emits a
    # CRITICAL `sentinel_intervention_recommended` event to the activity
    # log. 0 disables (default — preserves pre-G19 soft-warning behavior).
    intervene_after_minutes: float = 0.0


@dataclass
class OrchestratorConfig:
    """Orchestrator LLM settings."""
    decompose_model: str
    review_model: str
    sentinel_model: str
    decompose_cli: str
    # Reviewer tier for CONCEPTUAL deliverables (plan/report — architecture,
    # strategy, audits). These carry no executable evidence and demand real
    # judgment; the strategic tier matches the producer's intelligence so the
    # Critic/Scorer don't misread disclosed conditions as defects. Code/evidence
    # deliverables keep ``review_model``.
    review_model_conceptual: str = "opus"
    # S1 — arm the reviewer's citation gate (`quote_verification`). When True,
    # a REPORT-only phase must verify every {source, quote} pair declared in a
    # ```citations fence against a body the task itself fetched and stored
    # (fetch_record / POST /api/tasks/{id}/fetches). Report only, because a
    # report is the deliverable whose claims are quotations; code and plan are
    # unaffected either way.
    # Ships FALSE. A gate whose evidence store is empty fails every honest
    # deliverable in flight, so arming it is a decision with a date, not a
    # side effect of deploying the code. A deliverable that declares no
    # citations fence is unaffected even when this is on.
    review_quote_verification: bool = False
    # Global default for the deliberation-on-continuation toggle. When True,
    # a continuation on a deliberate-mode task runs a fresh council round
    # (panel positions -> discussion -> user proceed -> decompose) instead of
    # single-shot decompose_continuation. Overridable per task
    # (Task.deliberate_continuations) and per continuation
    # (Intervention.deliberate). Ships False to preserve the fast default.
    deliberate_continuations: bool = False
    # After a subtask passes review + finalizes, run the tailor pass
    # (orchestrator/tailor.py) to rewrite its user-facing report/plan artifacts
    # from the M3 reviewer-evidence shape (AC anchors, bash captures, exit
    # codes) into the user's own communication voice. The reviewer body is
    # preserved as a process-audience evidence copy (UI "Internal" tab). Ships
    # True; set False to revert to raw reviewer bodies in the user tab.
    tailor_user_artifacts: bool = True
    # Re-plan primitive — run the phase review (orchestrator/replan.py) at
    # every phase boundary: a small-model check whether the finished phase's
    # findings invalidate the remaining plan, plus the drain of step signals.
    # Ships True; False leaves step signals recorded but never reviewed.
    replan_review: bool = True
    # F2 — autopilot. When True, every gate that would normally park on a human
    # decision (blocked_review, decision_gate, capability_gap, subtask_approval,
    # …) is instead answered from the user's profile: the resolver picks the
    # most-probable allowed option, logs an `autopilot_decision` event, and the
    # engine continues in-process WITHOUT parking. If the resolver abstains or
    # its confidence is below the floor, the gate parks as today (nothing is
    # silently mis-answered). Ships False. NOTE: autopilot answers EVERYTHING,
    # including high-risk approvals and capability-gap — there is no per-kind
    # exemption; the confidence/abstain fallback is the only safeguard.
    autopilot: bool = False
    # Whose profile the resolver answers as. Empty = the primary user. A named
    # profile lets the engine answer gates in a specific persona's voice.
    autopilot_profile: str = ""
    # Global review trigger — the middle layer of task > config > default the
    # dispatcher already resolves (R1). "" = the built-in default.
    review_trigger: str = ""


@dataclass
class SenseConfig:
    """okuro.sense integration settings (all optional, degrade gracefully)."""
    enabled: bool = True
    bootstrap_budget: Dict[str, int] = None
    harvest: bool = True
    telemetry_tags: bool = True

    def __post_init__(self):
        if self.bootstrap_budget is None:
            self.bootstrap_budget = {"fast": 2000, "standard": 5000, "strategic": 5000}


@dataclass
class Config:
    """Main orchestrator configuration."""
    orchestrator_root: Path
    knowledge_dir: Path
    tasks_dir: Path
    prompts_dir: Path
    tools_registry_path: Path
    channels_config_path: Path
    cli_default: str
    cli_allowed: List[str]
    cli_tools: Dict[str, CLIToolConfig]
    execution: ExecutionConfig
    sentinel: SentinelConfig
    orchestrator: OrchestratorConfig
    sense: SenseConfig = None
    recurring_dir: Path = None

    def __post_init__(self):
        if self.sense is None:
            self.sense = SenseConfig()


def load_config(config_path: Optional[Path] = None) -> Config:
    """Load orchestrator configuration from config.yaml.

    Search order:
      1. Explicit config_path argument
      2. ~/.okuro/orchestrator/config.yaml
      3. ./config.yaml (CWD)
    """
    if config_path is not None:
        config_path = Path(config_path).resolve()
    else:
        for candidate in _DEFAULT_CONFIG_PATHS:
            resolved = candidate.resolve()
            if resolved.is_file():
                config_path = resolved
                break
        if config_path is None:
            # Generate default config
            config_path = _DEFAULT_CONFIG_PATHS[0]
            _generate_default_config(config_path)
            _config_logger.info("Generated default config at %s", config_path)

    orchestrator_root = config_path.parent

    with open(config_path, "r") as f:
        data = yload(f)

    # Resolve paths relative to config.yaml location
    knowledge_dir = (orchestrator_root / data.get("knowledge_dir", "./knowledge")).resolve()
    tasks_dir = (orchestrator_root / data.get("tasks_dir", "./tasks")).resolve()
    tools_registry_path = (orchestrator_root / data.get("tools_registry", "./tools/registry.yaml")).resolve()
    channels_config_path = (orchestrator_root / data.get("channels_config", "./channels.yaml")).resolve()
    recurring_dir = (orchestrator_root / data.get("recurring_dir", "./recurring")).resolve()

    # Prompts: config path → package bundled fallback
    prompts_rel = data.get("prompts_dir")
    if prompts_rel:
        prompts_dir = (orchestrator_root / prompts_rel).resolve()
    else:
        prompts_dir = _PACKAGE_PROMPTS_DIR

    # Parse CLI tools — migrate legacy hardcoded model names in-memory so
    # users with stale config.yaml don't have to manually edit. Disk file is
    # left untouched; the migration is per-load.
    cli_tools = {}
    for tool_name, tool_data in data["cli"]["tools"].items():
        cli_tools[tool_name] = CLIToolConfig(
            binary=tool_data["binary"],
            autonomous_flags=tool_data["autonomous_flags"],
            interactive_flags=tool_data["interactive_flags"],
            model_flag=tool_data["model_flag"],
            tier_map=_coerce_legacy_tier_map(
                tool_name, tool_data.get("tier_map", {})
            ),
            effort_flag=tool_data.get("effort_flag", ""),
            effort_map=tool_data.get("effort_map", {}),
            stream_isolation=resolve_stream_isolation(
                tool_name, tool_data.get("stream_isolation")
            ),
        )

    cli_allowed = data["cli"].get("allowed")
    if cli_allowed is None:
        cli_allowed = list(cli_tools.keys())

    invalid_allowed = [name for name in cli_allowed if name not in cli_tools]
    if invalid_allowed:
        raise ValueError(
            "cli.allowed contains unknown CLI tool(s): "
            + ", ".join(sorted(invalid_allowed))
        )

    cli_default = data["cli"].get("default")
    if cli_default is None:
        # Self-heal: config.yaml had cli.default commented out — happens on a
        # fresh install where no CLI was on PATH at generate-time. Re-detect
        # now; claude/codex/antigravity may have been installed since.
        # We DO rewrite the file in this case (unlike legacy tier_map
        # coercion, which silently overrode user-set values). Here we are
        # only filling in a placeholder okuro itself generated, so there is
        # no user choice to preserve.
        detected = _default_cli_from_detected()
        if detected is None:
            raise ValueError(
                "cli.default is not set and no CLI binary "
                "(claude/codex/agy) was detected on PATH. Install one "
                f"and edit {config_path} to set cli.default."
            )
        if detected not in cli_allowed:
            raise ValueError(
                f"Detected CLI '{detected}' is not permitted by "
                f"cli.allowed: {cli_allowed}. Edit {config_path} to set "
                "cli.default."
            )
        cli_default = detected
        _persist_detected_cli_default(config_path, detected)
    elif cli_default not in cli_allowed:
        raise ValueError(
            f"cli.default '{cli_default}' is not permitted by cli.allowed: {cli_allowed}"
        )

    # Parse execution config
    exec_data = data["execution"]
    execution = ExecutionConfig(
        subtask_timeout=exec_data["subtask_timeout"],
        max_retries=exec_data["max_retries"],
        risk_enforcement=exec_data["risk_enforcement"],
        max_parallel=exec_data.get("max_parallel", 3),
        continue_on_review_exhausted=bool(
            exec_data.get("continue_on_review_exhausted", False)
        ),
    )

    # Parse sentinel config
    sentinel = SentinelConfig(
        enabled=data["sentinel"]["enabled"],
        check_interval=data["sentinel"]["check_interval"],
        intervene_after_minutes=float(
            data["sentinel"].get("intervene_after_minutes", 0) or 0
        ),
    )

    # Parse orchestrator LLM config
    orch_data = data["orchestrator"]
    decompose_cli = orch_data.get("decompose_cli", cli_default)
    if decompose_cli not in cli_allowed:
        raise ValueError(
            f"orchestrator.decompose_cli '{decompose_cli}' is not permitted by cli.allowed: "
            f"{cli_allowed}"
        )

    orchestrator = OrchestratorConfig(
        decompose_model=orch_data["decompose_model"],
        review_model=orch_data["review_model"],
        sentinel_model=orch_data["sentinel_model"],
        decompose_cli=decompose_cli,
        review_model_conceptual=orch_data.get("review_model_conceptual", "opus"),
        review_quote_verification=bool(
            orch_data.get("review_quote_verification", False)
        ),
        deliberate_continuations=bool(
            orch_data.get("deliberate_continuations", False)
        ),
        tailor_user_artifacts=bool(
            orch_data.get("tailor_user_artifacts", True)
        ),
        replan_review=bool(orch_data.get("replan_review", True)),
        autopilot=bool(orch_data.get("autopilot", False)),
        autopilot_profile=str(orch_data.get("autopilot_profile", "") or ""),
        review_trigger=_check_review_trigger(orch_data.get("review_trigger")),
    )

    # Parse sense config (optional — defaults if missing)
    sense_data = data.get("sense", data.get("launcher", {}))
    sense = SenseConfig(
        enabled=sense_data.get("enabled", True),
        bootstrap_budget=sense_data.get("bootstrap_budget", None),
        harvest=sense_data.get("harvest", True),
        telemetry_tags=sense_data.get("telemetry_tags", True),
    )

    return Config(
        orchestrator_root=orchestrator_root,
        knowledge_dir=knowledge_dir,
        tasks_dir=tasks_dir,
        prompts_dir=prompts_dir,
        tools_registry_path=tools_registry_path,
        channels_config_path=channels_config_path,
        cli_default=cli_default,
        cli_allowed=cli_allowed,
        cli_tools=cli_tools,
        execution=execution,
        sentinel=sentinel,
        orchestrator=orchestrator,
        sense=sense,
        recurring_dir=recurring_dir,
    )


_DEFAULT_CONFIG_YAML = """\
# Okuro Orchestrator Configuration (auto-generated)
knowledge_dir: ./knowledge
tasks_dir: ./tasks
tools_registry: ./tools/registry.yaml
channels_config: ./channels.yaml
recurring_dir: ./recurring

cli:
  __DEFAULT_CLI_LINE__
  allowed: [claude, antigravity, codex]
  tools:
    claude:
      binary: claude
      autonomous_flags: ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions", "--disallowedTools", "Agent,Glob,Grep"]
      interactive_flags: ["-p"]
      model_flag: "--model"
      tier_map:
        fast: sonnet
        standard: sonnet
        strategic: opus
        critical: fable   # verified 2026-07-22: `claude --model fable` is a valid alias
      # Effort (thinking depth) — orthogonal to tier. `claude -p --effort`
      # accepts all 5 canonical levels (verified 2026-07-22).
      effort_flag: "--effort"
      effort_map:
        low: low
        medium: medium
        high: high
        xhigh: xhigh
        max: max
      # Streaming subagent spawn isolation. autonomous_flags above is NOT read
      # by the streaming adapter; these keys are. Absent block = these defaults.
      stream_isolation:
        enabled: true                 # --strict-mcp-config --setting-sources "" --settings <okuro file>
        setting_sources: ""
        hook_events: [PreToolUse, Stop]
        always_thinking: true
        effort: high
        passthrough_mcp_servers: [playwright]   # only for roles whose tools list names it
        disallowed_tools: [Agent]     # --disallowedTools: a subagent may not start subagents
    antigravity:
      binary: agy
      # Replaced the `gemini` tool on 2026-07-18 — the Gemini CLI stopped
      # serving individual accounts on 2026-06-18 and agy is Google's
      # sanctioned successor, reaching the same models.
      autonomous_flags: ["--dangerously-skip-permissions"]
      interactive_flags: []
      model_flag: "--model"
      # Empty tier_map values mean "use the CLI's own default model" — see
      # _coerce_legacy_tier_map() in this file. Pinning specific model names
      # drifted before: 2026-04-28 Mac install report — every Gemini call
      # returned HTTP 404 because the pinned name had been deprecated.
      # Letting the CLI pick its own default is robust to model name churn
      # and works on every account tier.
      tier_map:
        fast: ""
        standard: ""
        strategic: ""
      # agy --effort tops out at high; xhigh/max cap to high.
      effort_flag: "--effort"
      effort_map:
        low: low
        medium: medium
        high: high
        xhigh: high
        max: high
    codex:
      binary: codex
      autonomous_flags: ["exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"]
      interactive_flags: ["exec", "--skip-git-repo-check"]
      model_flag: "-m"
      # Codex with a ChatGPT-account login REJECTS API-only model names like
      # `o3` / `o4-mini` ("not supported when using Codex with a ChatGPT
      # account" — observed 2026-04-28). Empty values let codex pick the
      # account-appropriate default (`gpt-5-codex` for Plus/Pro accounts,
      # whatever ChatGPT serves for ChatGPT-only). Override at runtime via
      # subtask.model_override or `okuro init --port` CLI flag if needed.
      tier_map:
        fast: ""
        standard: ""
        strategic: ""
      # codex reasoning_effort tops out at high; xhigh/max cap to high.
      # Orthogonal to tier: -m/empty-tier = account default model; -c carries effort.
      effort_flag: "-c"
      effort_map:
        low: "model_reasoning_effort=low"
        medium: "model_reasoning_effort=medium"
        high: "model_reasoning_effort=high"
        xhigh: "model_reasoning_effort=high"
        max: "model_reasoning_effort=high"

execution:
  subtask_timeout: 1200
  max_retries: 2
  risk_enforcement: true
  # F1 — continue past an exhausted review loop instead of parking on
  # blocked_review. The failure is classified + logged (review_overridden),
  # not silently dropped. Only a FAIL verdict is overridden; NEEDS_USER still
  # asks. Leave false to keep the blocking behavior.
  continue_on_review_exhausted: false
  max_parallel: 3

sentinel:
  enabled: true
  check_interval: 300

sense:
  enabled: true
  bootstrap_budget:
    fast: 2000
    standard: 5000
    strategic: 5000
  harvest: true
  telemetry_tags: true

orchestrator:
  decompose_model: sonnet
  review_model: sonnet
  review_model_conceptual: opus
  # S1 — arm the citation gate on report-only phases: every {source, quote}
  # pair in a ```citations fence must verify against a body the task fetched
  # itself (fetch_record). Off until the fetch store has something in it.
  review_quote_verification: false
  sentinel_model: haiku
  # F2 — autopilot: auto-answer EVERY human gate from the profile instead of
  # parking. Resolver picks the most-probable allowed option, logs an
  # `autopilot_decision`, and the engine continues in-process. Abstain / low
  # confidence falls back to parking. Answers high-risk gates too — leave false
  # unless you want fully-unattended runs.
  autopilot: false
  # Whose profile to answer as (empty = the primary user).
  autopilot_profile: ""
  # Default review trigger for tasks that do not set one: per_artifact or
  # closeout. Empty = the built-in default.
  review_trigger: ""
  __DECOMPOSE_CLI_LINE__
"""


# CLI binary preference order for fresh installs. Claude is first because
# the user is most likely to have it (okuro's authoring agent), but the
# generator falls through to codex/antigravity if claude isn't installed — so
# a CI box or a user who only has codex/agy doesn't hit the
# "cli.default 'claude' is not permitted by cli.allowed" boot crash.
_DEFAULT_CLI_PREFERENCE: tuple[str, ...] = ("claude", "codex", "antigravity")


# Hardcoded model names that USED to live in the default config template
# but have since drifted (deprecated by the upstream CLI / not supported by
# common account tiers). When we find one in a user's existing config.yaml,
# silently treat it as empty in-memory so the engine omits the -m flag and
# the CLI picks its own account-appropriate default. Add rows here when a
# new model name goes stale; never remove rows.
_LEGACY_TIER_MODEL_VALUES: dict[str, set[str]] = {
    # Codex with a ChatGPT account: o3 / o4-mini are API-only and rejected
    # at runtime ("not supported when using Codex with a ChatGPT account",
    # observed 2026-04-28).
    "codex": {"o3", "o4-mini"},
    # Gemini CLI: gemini-2.0-flash returns HTTP 404 (deprecated upstream).
    # gemini-2.5-pro still works but pinning is fragile across CLI updates.
    "gemini": {"gemini-2.0-flash"},
}


def _coerce_legacy_tier_map(tool_name: str, tier_map: Dict[str, str]) -> Dict[str, str]:
    """Coerce known-broken pinned model names to empty (== use CLI default).

    Why this exists: the original default config template hardcoded
    Codex/Gemini model names that didn't survive upstream updates and account
    tier differences. Existing users with config.yaml on disk would otherwise
    keep hitting the same 400 / 404 errors until they manually edited the
    file. This in-memory coercion makes upgrade hands-off.

    The user's file is NOT modified — okuro doesn't rewrite config.yaml
    unless the user explicitly initialises it.
    """
    legacy = _LEGACY_TIER_MODEL_VALUES.get(tool_name)
    if not legacy:
        return tier_map
    coerced: Dict[str, str] = {}
    swapped = False
    for tier, model in tier_map.items():
        if model in legacy:
            coerced[tier] = ""
            swapped = True
        else:
            coerced[tier] = model
    if swapped:
        _config_logger.info(
            "%s: tier_map contained deprecated model name(s) %s — using CLI "
            "default instead. Edit ~/.okuro/orchestrator/config.yaml to set "
            "your preferred model permanently.",
            tool_name,
            sorted(set(tier_map.values()) & legacy),
        )
    return coerced


def _default_cli_from_detected(detected: Optional[List[str]] = None) -> Optional[str]:
    """Pick the first installed CLI from _DEFAULT_CLI_PREFERENCE.

    Args:
        detected: Optional pre-computed list of CLI short names that were
            found on PATH. If None, probes PATH directly via shutil.which.

    Returns:
        The first preference name that's installed, or None if none of
        claude/codex/antigravity are on PATH (fresh CI box scenario).
    """
    if detected is None:
        detected = [name for name in _DEFAULT_CLI_PREFERENCE if shutil.which(name)]
    detected_set = set(detected)
    for name in _DEFAULT_CLI_PREFERENCE:
        if name in detected_set:
            return name
    return None


def _check_review_trigger(value) -> str:
    """Validate the global review_trigger with the same schema every create
    surface uses (run_options), so config cannot hold what a task could not."""
    from okuro.orchestrator.run_options import REVIEW_TRIGGERS, check_choice

    return check_choice("orchestrator.review_trigger", str(value or ""),
                        REVIEW_TRIGGERS) or ""


def _render_default_config_yaml(default_cli: Optional[str]) -> str:
    """Render the default config YAML with a detected default CLI.

    If no default is supplied the cli.default and orchestrator.decompose_cli
    keys are emitted as commented placeholders so the user (or a later boot)
    can fill them in once a CLI is installed. The rest of the config — the
    full cli.tools table, allowed list, etc. — stays intact so the user can
    edit one line and have a working config.
    """
    if default_cli:
        default_line = f"default: {default_cli}"
        decompose_line = f"decompose_cli: {default_cli}"
    else:
        default_line = (
            "# default: <set after installing one of claude/codex/agy>"
        )
        decompose_line = (
            "# decompose_cli: <set after installing one of claude/codex/agy>"
        )
    return (
        _DEFAULT_CONFIG_YAML
        .replace("__DEFAULT_CLI_LINE__", default_line)
        .replace("__DECOMPOSE_CLI_LINE__", decompose_line)
    )


def _generate_default_config(config_path: Path) -> None:
    """Generate a default orchestrator config.yaml.

    Picks cli.default by detecting which CLI binary is installed on PATH
    (preference order: claude → codex → antigravity). If none are detected the
    field is emitted as a commented placeholder rather than crashing the
    user on first boot — they can install a CLI and edit one line.
    """
    config_path.parent.mkdir(parents=True, exist_ok=True)
    detected_default = _default_cli_from_detected()
    if detected_default is None:
        _config_logger.warning(
            "No CLI binary detected on PATH (claude/codex/agy). "
            "Generated config has cli.default commented out — install one "
            "and edit %s before running tasks.",
            config_path,
        )
    config_path.write_text(_render_default_config_yaml(detected_default))
    # Also create the required subdirs
    for subdir in ["knowledge", "tasks", "tools", "recurring"]:
        (config_path.parent / subdir).mkdir(parents=True, exist_ok=True)


_COMMENTED_DEFAULT_PREFIX = "# default:"
_COMMENTED_DECOMPOSE_PREFIX = "# decompose_cli:"


def _persist_detected_cli_default(config_path: Path, detected: str) -> None:
    """Replace the commented cli.default / decompose_cli placeholders on disk.

    Writes via tmp + rename so a crash mid-write can't leave a half-file.
    Only touches lines that still match the placeholder shape — if the user
    has edited them in any way we leave the file alone and stay in-memory.
    Failures are logged and swallowed; the in-memory load is authoritative.
    """
    try:
        original = config_path.read_text()
        lines = original.splitlines(keepends=True)
        replaced_default = False
        replaced_decompose = False
        for idx, line in enumerate(lines):
            stripped = line.lstrip()
            indent = line[: len(line) - len(stripped)]
            newline = "\n" if line.endswith("\n") else ""
            if not replaced_default and stripped.startswith(_COMMENTED_DEFAULT_PREFIX):
                lines[idx] = f"{indent}default: {detected}{newline}"
                replaced_default = True
            elif not replaced_decompose and stripped.startswith(
                _COMMENTED_DECOMPOSE_PREFIX
            ):
                lines[idx] = f"{indent}decompose_cli: {detected}{newline}"
                replaced_decompose = True
        if not replaced_default:
            _config_logger.info(
                "cli.default placeholder not found in %s — leaving file as-is "
                "and using detected CLI '%s' for this run only.",
                config_path,
                detected,
            )
            return
        new_text = "".join(lines)
        tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
        tmp_path.write_text(new_text)
        tmp_path.replace(config_path)
        _config_logger.info(
            "cli.default was unset in %s; persisted detected CLI '%s' to disk.",
            config_path,
            detected,
        )
    except OSError as exc:
        _config_logger.warning(
            "Could not persist detected cli.default '%s' to %s (%s); "
            "continuing in-memory only. Edit the file manually to make it "
            "permanent.",
            detected,
            config_path,
            exc,
        )


def validate_cli_binaries(config: Config) -> List[str]:
    """Check that configured CLI binaries exist in PATH.

    Returns list of warnings for missing binaries.
    """
    warnings = []
    for name, tool in config.cli_tools.items():
        if not shutil.which(tool.binary):
            warnings.append(f"CLI binary '{tool.binary}' ({name}) not found in PATH")
    return warnings


def get_cli_tool_config(cli_name: str, config: Config, context: str = "CLI") -> CLIToolConfig:
    """Resolve a CLI tool and enforce the configured allowlist."""
    if cli_name not in config.cli_tools:
        raise ValueError(f"{context} '{cli_name}' is not defined in cli.tools")

    if cli_name not in config.cli_allowed:
        raise ValueError(
            f"{context} '{cli_name}' is blocked by cli.allowed: {config.cli_allowed}"
        )

    # cli.allowed is THIS file's switch; the Antigravity route has a second,
    # install-wide one (Google's terms, okuro.system.agy_terms) that an
    # orchestrator config written before 3.3.0 — `allowed: [claude,
    # antigravity, codex]` — must not override. Same refusal shape as
    # cli.allowed, so every caller already handles it.
    from okuro.system import agy_terms

    if cli_name == agy_terms.PROVIDER or agy_terms.is_agy([config.cli_tools[cli_name].binary]):
        if not agy_terms.enabled():
            raise ValueError(f"{context} '{cli_name}' is off: {agy_terms.off_message()}")

    return config.cli_tools[cli_name]


def get_cli_command_parts(cli_name: str, tier: str, config: Config) -> Tuple[str, List[str], str]:
    """Get command parts for building CLI commands.

    Returns (binary, flags_list, model_string).
    """
    tool = get_cli_tool_config(cli_name, config, "dispatcher CLI")
    if tier not in tool.tier_map:
        _config_logger.warning(
            "Unresolvable tier %r for cli=%s (valid tiers: %s) — falling back "
            "to 'standard'. The tier reaching here is the dispatched UNIT's "
            "complexity, not roles.tier, which no longer reaches model "
            "routing at all: add this tier to the provider's tier_map, or "
            "correct the unit's complexity.",
            tier, cli_name, sorted(tool.tier_map),
        )
    model = tool.tier_map.get(tier, tool.tier_map["standard"])
    return (tool.binary, tool.autonomous_flags, model)


def get_cli_effort_parts(cli_name: str, effort: str, config: Config) -> List[str]:
    """Return the argv fragment that sets reasoning effort for ``cli_name``.

    Provider-agnostic: the role carries a canonical effort (low..max); each
    provider's ``effort_map`` maps it to that provider's own value, capping
    where the provider tops out. Returns ``[]`` when the provider has no effort
    knob (empty ``effort_flag``) or the effort is unknown/unmapped — effort is
    advisory, so an unmapped value degrades to the CLI's own default rather than
    erroring. A ``-c key=value`` flag (codex) is emitted as two argv items; a
    bare flag (``--effort`` for claude/agy) as ``[flag, value]``.
    """
    tool = get_cli_tool_config(cli_name, config, "dispatcher CLI")
    if not tool.effort_flag or not tool.effort_map:
        return []
    if effort not in CANONICAL_EFFORTS:
        _config_logger.warning(
            "Unknown effort %r for cli=%s (valid: %s) — using the CLI default.",
            effort, cli_name, list(CANONICAL_EFFORTS),
        )
        return []
    mapped = tool.effort_map.get(effort)
    if not mapped:
        return []
    # Two argv items in every case: `["-c", "model_reasoning_effort=high"]` for
    # codex, `["--effort", "high"]` for claude/agy. The mapped value already
    # carries the codex `key=value` payload, so no per-provider special-casing.
    return [tool.effort_flag, mapped]


def resolve_tier_model(config: Config, tier: str, cli_name: Optional[str] = None) -> str:
    """Resolve a tier (fast|standard|strategic) to the configured model name for
    the given CLI — provider-agnostic. Defaults to ``config.cli_default``.

    Returns ``""`` when the provider uses its own default model (empty tier
    value) or the CLI/tier is unknown. NEVER returns a hardcoded model literal:
    orchestration is provider-agnostic, so model names come from each provider's
    ``tier_map`` in config, not from claude-specific constants.
    """
    cli = cli_name or getattr(config, "cli_default", "") or ""
    tool = (getattr(config, "cli_tools", {}) or {}).get(cli)
    tm = getattr(tool, "tier_map", None) if tool else None
    if not tm:
        return ""
    # Present-but-empty = the provider uses its own default model → return "".
    # Absent tier → fall back to the standard tier.
    if tier in tm:
        return (tm[tier] or "").strip()
    _config_logger.warning(
        "Unresolvable tier %r for cli=%s (valid tiers: %s) — falling back to "
        "'standard'. Not a role problem: roles.tier no longer reaches model "
        "routing. Add the tier to this provider's tier_map, or correct the "
        "unit complexity that produced it; the fallback hides misrouting.",
        tier, cli, sorted(tm),
    )
    return (tm.get("standard") or "").strip()


def apply_cli_preference(config: Config, cli_name: Optional[str]) -> Config:
    """Apply a task-level CLI preference across dispatch and orchestration."""
    if not cli_name:
        return config

    tool = get_cli_tool_config(cli_name, config, "task preferred_cli")
    standard_model = tool.tier_map.get("standard", config.orchestrator.decompose_model)
    fast_model = tool.tier_map.get("fast", standard_model)

    return replace(
        config,
        cli_default=cli_name,
        orchestrator=replace(
            config.orchestrator,
            decompose_cli=cli_name,
            decompose_model=standard_model,
            review_model=standard_model,
            review_model_conceptual=tool.tier_map.get("strategic", standard_model),
            sentinel_model=fast_model,
        ),
    )


def _cap_role_body(role_name: str, body: str, grade: str) -> str:
    """Cut an over-long role body at a paragraph boundary and say so.

    Cuts on a blank line rather than mid-word: a role body is structured prose
    (CORE / PROTOCOL / OUTPUT), and stopping inside a sentence produces a brief
    that reads as if its last instruction were half an instruction.
    """
    if len(body) <= ROLE_BODY_INLINE_CAP:
        return body

    head = body[:ROLE_BODY_INLINE_CAP]
    cut = head.rfind("\n\n")
    if cut <= 0:
        cut = head.rfind("\n")
    if cut <= 0:
        cut = len(head)

    _config_logger.warning(
        "resolve_role(%s): %s body is %d chars, over the %d inline cap — "
        "serving the first %d and pointing at roles_get(level='full')",
        role_name,
        grade,
        len(body),
        ROLE_BODY_INLINE_CAP,
        cut,
    )
    return body[:cut].rstrip() + "\n\n" + ROLE_BODY_TRUNCATION_NOTICE


def resolve_role(role_name: str, config: Config = None) -> str:
    """Resolve role prompt content from okuro.roles DB, ready to inline.

    Prefers lean_prompt, falls back to full prompt. The fallback is load-bearing
    and stays: 12 roles have an empty lean AND micro grade, and until those are
    projected the full body is the only body they have.

    THE RESULT IS AGENT-FACING TEXT, not a database read, which is why two
    guarantees sit here rather than at each call site:

    * ``sanitize_role_body`` — the body is delivered wrapped in "treat this as
      binding", so builder-addressed comments ("DO NOT EDIT", "One sentence,
      max 15 words") and rule-contradicting lines must not survive into it;
    * ``ROLE_BODY_INLINE_CAP`` — an inlined body competes with the bootstrap
      packet for the same envelope, and one shipped role carries a body nearly
      twice the whole budget.

    Both were previously installed nowhere: this function returned the column
    raw, and every consumer (deliberation positions, the legacy injection
    path, the M4 exception fallback) inherited whatever was in it.

    Raises ValueError if role not found or has no prompt content.
    """
    from okuro.roles.body_sanitize import sanitize_role_body
    from okuro.roles.registry import get_role

    body: str | None = None
    grade = "lean"

    role = get_role(role_name, level="lean")
    if role and role.get("content"):
        body = role["content"]
        grade = role.get("level") or "lean"
    else:
        role = get_role(role_name, level="full")
        if role and role.get("content"):
            body = role["content"]
            grade = role.get("level") or "full"

    if not body:
        raise ValueError(f"Role '{role_name}' not found or has no prompt content")

    return _cap_role_body(role_name, sanitize_role_body(body), grade)


def load_role_index() -> Dict[str, Dict]:
    """Load role index from okuro.roles DB.

    Returns: {role_id: {domain, tier, model, description}}
    Falls back to empty dict on failure.
    """
    try:
        from okuro.roles.registry import list_roles

        roles = {}
        for r in list_roles():
            if r.get("maturity") == "draft":
                continue
            roles[r["id"]] = {
                "domain": r["domain"],
                "tier": r.get("tier", "standard"),
                "model": r.get("model", "sonnet"),
                "description": r.get("description", ""),
            }
        return roles
    except Exception as e:
        _config_logger.warning(f"Failed to load role index: {e}")
        return {}
