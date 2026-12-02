# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Provider configuration loader.
# index:
#   imports
#   def _with_local_models
#   def load_config / _load_config_raw
#   def get_provider
#   def get_routing
#   def get_prefer_local / get_fallback_local
#   def validate_binaries
#   def _check_local_provider
#   def resolve_default_provider
#   def seed_inference_defaults
# AGENT_HEADER_END -->
"""Provider configuration loader.

Reads from ~/.okuro/config.yaml under the 'inference' key.
"""

import copy
import logging
import os
import shutil
import urllib.request
from pathlib import Path
from okuro.relay.policy import AGY_COMPACT_AT as _RELAY_AGY_COMPACT_AT
from okuro.relay.policy import AGY_ENV as _RELAY_AGY_ENV

import yaml
from okuro.db.engine import okuro_home

from .local_only import LOCAL_ONLY_CAPABILITIES
from .local_only import urlopen as _urlopen   # no proxy inside a local-only call

CONFIG_PATH = okuro_home() / "config.yaml"

# okuro's loopback local-model gateway (okuro.inference.gateway, hosted by
# okuro-daemon): OpenAI + Anthropic compatible, routes by `model` to the
# engine serving that ACTIVATED bundle and starts it on demand. Deliberately
# OUTSIDE tm-inference's 1320x cluster (tm-inference owns 0.0.0.0:13207), so a
# daemon that is down fails with connection-refused rather than silently
# routing okuro's request into somebody else's server.
LOCAL_FALLBACK_ENDPOINT = "http://127.0.0.1:13337"

# Canonical preference order for default provider selection. Picks the
# first entry whose adapter `detect()` returns True. Order matches the
# routing table convention (claude is the historical default; codex is
# the next-best general-purpose CLI; antigravity follows — it inherited
# gemini's slot when the Gemini CLI was retired for individuals on
# 2026-06-18; local-http is the free-but-restricted fallback when no CLI
# exists).
_PROVIDER_PRIORITY = ("claude", "codex", "antigravity", "local")

# Last-resort literal when no provider is detected — preserves the legacy
# "claude default" behaviour on a fresh box so existing routing tables
# stay byte-identical until at least one provider is installed.
_LAST_RESORT_DEFAULT = "claude"

log = logging.getLogger(__name__)

_config_cache = None
_config_mtime = 0.0
#: config.yaml's stat signature when _config_cache was read (yu.conventions
#: .file_signature) — any write by any process changes it, also a backup
#: restore that puts back an OLDER mtime (shutil.copy2), which `mtime >`
#: never saw
_config_sig = None

# Default provider config (embedded, no external file needed)
_DEFAULT_CONFIG = {
    "providers": {
        "claude": {
            "binary": "claude",
            "type": "cli",
            "autonomous_flags": [
                "-p", "--permission-mode", "bypassPermissions",
                "--no-session-persistence",
            ],
            # Appended only when invoke(isolated=True): use ONLY MCP servers
            # passed via --mcp-config (none here), ignoring the global okuro
            # config — so the spawned CLI has no bootstrap tool and skips the
            # per-turn bootstrap. Used by the fast pulse chat.
            "isolated_flags": ["--strict-mcp-config"],
            # invoke(tool=True) — the "tooling bridge": a stateless tool-function
            # call that needs NO agent context. Strips everything the per-turn
            # bootstrap adds: MCP servers (--strict-mcp-config), CLAUDE.md + user
            # memory auto-discovery (--setting-sources ""), per-machine env/git/
            # memory blocks (--exclude-dynamic-system-prompt-sections), and the
            # Chrome integration probe (--no-chrome). Pair with a minimal
            # --system-prompt. ~15s → ~5s on haiku. Non-claude providers ignore.
            "tool_flags": [
                "--strict-mcp-config",
                "--setting-sources", "",
                "--exclude-dynamic-system-prompt-sections",
                "--no-chrome",
            ],
            # Structured mode (invoke(json_schema=..., allowed_tools=[...])).
            # Always emitted in `--flag=value` form: --tools is VARIADIC and
            # would otherwise swallow the trailing positional prompt
            # (measured 2026-09-27, CLI 2.1.283). With --json-schema the
            # CLI's final text IS the schema-valid JSON, and the result event
            # carries it parsed as `structured_output`.
            "structured_flags": {"tools": "--tools", "json_schema": "--json-schema"},
            # How a NON-streaming call reports token usage (bridge.executor
            # .execute). `--output-format json` prints ONE result envelope:
            # `result` (the text callers used to get as stdout),
            # `structured_output`, `usage` (input / output / cache_read /
            # cache_creation tokens) and `total_cost_usd`. Probed 2026-10-08
            # on CLI 2.1.294, sonnet. A provider without this block records
            # null usage, never zeros.
            "usage_output": {"flags": ["--output-format", "json"], "format": "claude-json"},
            # invoke(read_only_tools=[...]) — an agent that may READ and
            # nothing else (the orchestrator planner, which runs BEFORE the
            # owner's plan gate). Verified on CLI 2.1.292 (2026-10-07):
            # dontAsk denies every tool not in --allowedTools; the empty
            # --setting-sources stops the user's settings allow-rules from
            # pre-approving writers (write_memory, Bash(...)); that also drops
            # user-scoped MCP servers, so okuro is passed back explicitly via
            # --mcp-config (--strict-mcp-config: nothing else).
            "read_only": {
                "replace_flags": {"--permission-mode": "dontAsk"},
                "flags": ["--setting-sources", "", "--strict-mcp-config"],
                "builtin_tools": ["Read", "Grep", "Glob"],
                "allow_flag": "--allowedTools",
                "mcp_tool_prefix": "mcp__okuro__",
            },
            "model_flag": "--model",
            # invoke(thinking_tokens=N): the env var the CLI reads its extended-
            # thinking budget from. Tool mode sets it to 0 unless a budget is given.
            "thinking_env": "MAX_THINKING_TOKENS",
            "env_strip": ["CLAUDECODE"],
            "extra_flags": {
                "system_prompt": "--system-prompt",
                "mcp_config": "--mcp-config",
            },
            "models": {"fast": "haiku", "standard": "sonnet", "quality": "opus"},
            "capabilities": [
                "text-generation", "code-generation", "analysis", "tool-use",
                "vision",
            ],
            "default_timeout": 300,
            # VISION — image INPUT (see okuro.bridge.vision; the mirror of the
            # `media` block, which is image OUTPUT). `claude --help` declares no
            # image flag: --file is for downloading remote file resources, not
            # attaching a local one. The agent's built-in Read tool handles
            # images, so the mechanism is to name absolute paths in the prompt.
            # Measured 2026-09-06: reads a token AND a shape out of a PNG even
            # under invoke(tool=True), because Read is built in, not MCP, so
            # --strict-mcp-config does not remove it.
            # scoped_read: a tool-mode image call may read THOSE files and
            # nothing else. dontAsk denies every tool use not pre-approved, the
            # allow rule names each image (// = an absolute path), and the call
            # runs in an empty cwd, because files under the cwd stay readable in
            # dontAsk. Measured 2026-11-03 on CLI 2.1.317: the named image read,
            # a file elsewhere DENIED; under bypassPermissions both read.
            "vision": {"mechanism": "path-in-prompt", "max_images": 8,
                       "scoped_read": {"replace_flags": {"--permission-mode": "dontAsk"},
                                       "allow_flag": "--allowedTools",
                                       "rule": "Read(/{path})"}},
        },
        # NOTE: the `gemini` provider was retired on 2026-07-18. The Gemini
        # CLI sunset for individuals on 2026-06-18 and Google's sanctioned
        # successor is the Antigravity CLI (`agy`), which reaches the same
        # Google models — so antigravity below inherited its slot outright.
        # Gemini stays readable as a HISTORICAL provider (okuro.trace.gemini
        # ingests past ~/.gemini transcripts; telemetry still recognises the
        # tag on ~300 existing session rows) but is no longer dispatchable.
        "antigravity": {
            "binary": "agy",
            "type": "cli",
            # The sanctioned Gemini CLI successor, and the individual's path to
            # Google models — `agy models` also lists Claude and GPT-OSS, so one
            # binary reaches three vendors on a consumer subscription.
            # --dangerously-skip-permissions auto-approves tool calls in print
            # mode (-p), the same role --yolo played for the gemini CLI. Prompt
            # goes last via prompt_flag; build_command already emits model before
            # -p, verified working against agy 1.1.3 (2026-07-17).
            "autonomous_flags": ["--dangerously-skip-permissions"],
            "prompt_flag": "-p",
            "model_flag": "--model",
            "env_strip": [],
            # Set on every agy spawn unless the caller's environment already
            # has a value (setdefault, never override). Context Relay: agy's
            # compaction point, settable only through this undocumented env
            # var (measured 2026-11-08, unit = tokens). Owner decision D2.
            "env_defaults": {_RELAY_AGY_ENV: str(_RELAY_AGY_COMPACT_AT)},
            "extra_flags": {},
            # Use agy's model IDs (left column of `agy models`), NOT the display
            # strings in its right column. The display names were configured on
            # 2026-07-17 and had rotted by 2026-09-06: `agy models` served
            # 3.8/3.7/3.6 Flash and "Gemini 3.5 Flash (High)" no longer existed,
            # so fast and standard both died with "invalid model selection" —
            # check_model_drift() had been reporting all three tiers missing.
            # IDs are stable, hyphenated and quoting-proof; each one below was
            # invoked successfully on 2026-09-06.
            "models": {
                "fast": "gemini-3.8-flash-low",
                "standard": "gemini-3.8-flash-high",
                "quality": "gemini-3.1-pro-high",
            },
            "capabilities": [
                "text-generation", "code-generation", "analysis", "tool-use",
                "vision",
            ],
            "default_timeout": 300,
            # VISION — image INPUT. `agy --help` declares no image flag, and
            # BEWARE: its `-i` is --prompt-interactive, NOT --image. A shared
            # flag spelling copied from codex would hang the session waiting on
            # a terminal. The agent reads local files, so path-in-prompt it is —
            # measured 2026-09-06 against gemini-3.8-flash-high.
            "vision": {"mechanism": "path-in-prompt", "max_images": 8},
            # MEDIA — modalities this provider serves as FILES, not text (see
            # okuro.bridge.media). agy has no image flag and no image model in
            # `agy models`: the capability lives behind its built-in
            # `generate_image` tool, so the mechanism is to steer the agent
            # rather than to pass a flag. Verified end-to-end against agy 1.1.10
            # on 2026-08-08 — text-to-image, reference-image editing, and
            # AspectRatio all produce real files. No video/audio tool exists.
            "media": {
                "image": {
                    "mechanism": "tool-prompt",
                    "tool": "generate_image",
                    # Flat JSON envelope; --dangerously-skip-permissions is what
                    # lets the tool call proceed unattended in print mode.
                    "flags": ["--output-format", "json",
                              "--dangerously-skip-permissions"],
                    "supports_reference_images": True,
                    # Measured: 42-54s text-to-image, ~21s for an edit. The
                    # ceiling is generous because the agent loads its full
                    # toolset per spawn.
                    "timeout": 420,
                },
            },
        },
        "codex": {
            "binary": "codex",
            "type": "cli",
            "autonomous_flags": [
                "exec", "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
            ],
            # invoke(read_only_tools=[...]) — a review that may READ and
            # nothing else (todo 53c528b6: reviews ran danger-full-access,
            # approval never, in okuro's main tree; "read-only" was only a
            # prompt line). The CLI's own sandbox confines its shell
            # (`--sandbox read-only`, codex-cli 0.172.0). --ignore-user-config
            # drops ~/.codex/config.toml, whose 17 MCP servers include writers
            # (filesystem, git, docker, postgres) and whose hooks fire; okuro
            # comes back as the only server with only the named tools
            # (`enabled_tools`), and the account's model is passed back
            # (okuro_mcp.codex_read_only_overrides).
            "read_only": {
                "drop_flags": ["--dangerously-bypass-approvals-and-sandbox"],
                "flags": ["--sandbox", "read-only", "--ignore-user-config", "--ephemeral"],
                "mcp_style": "codex-config",
            },
            # Codex (ChatGPT subscription) tiers by REASONING EFFORT on the
            # account's model (from ~/.codex/config.toml, auto-updates on
            # upgrade), NOT by model name — those are account-gated and churn.
            # So tier value = `model_reasoning_effort=<level>` passed via -c.
            "model_flag": "-c",
            "env_strip": [],
            "extra_flags": {},
            "models": {
                "fast": "model_reasoning_effort=low",
                "standard": "model_reasoning_effort=medium",
                "quality": "model_reasoning_effort=high",
            },
            "capabilities": [
                "text-generation", "code-generation", "deep-research", "vision",
            ],
            "default_timeout": 600,
            # VISION — the only provider with a REAL image flag:
            # `-i, --image <FILE>...`. It is VARIADIC, so a trailing positional
            # prompt is swallowed as another filename and codex then reports
            # "No prompt provided via stdin" — a silent, misleading failure
            # measured 2026-09-06. `needs_separator` makes build_command emit
            # `--` before the prompt, which fixes it.
            "vision": {
                "mechanism": "flag",
                "flag": "-i",
                "needs_separator": True,
                "max_images": 8,
            },
        },
        "local": {
            "type": "local-http",
            "endpoint": LOCAL_FALLBACK_ENDPOINT,
            # DERIVED, not declared: load_config() fills this from the
            # ACTIVATED bundles (okuro.bridge.local_models.tier_map). The four
            # static tm-inference aliases that sat here matched no bundle and
            # pointed at a port nothing listened on. A tier named here in
            # config.yaml still wins when it names an activated bundle id.
            "models": {},
            "capabilities": ["text-generation", "code-generation", "long-context"],
            "default_timeout": 300,
            # VISION — OpenAI-compatible image_url content parts. NOT in
            # `capabilities` on purpose: routing must never pick local for
            # vision, because the served model is a text model unless someone
            # has deliberately loaded a VLM (Qwen3-VL et al). The block exists
            # so `provider="local"` works once one IS loaded; reaching it is
            # an explicit act, never a routing accident.
            "vision": {"mechanism": "content-parts", "max_images": 8},
        },
    },
    # The local gateway's place in a capability's route — both directions are
    # recorded when they fall back (tracker.log_fallback) and surface as a
    # health cause, never silent; okuro works without local inference
    # (decision 60427203).
    #
    # prefer_local: run on the LOCAL gateway first, by tier, whenever it is
    #   healthy and serves that tier; the `routing` entry is the fallback.
    # fallback_local: run on the `routing` entry first; the local gateway is
    #   the fallback when that provider is not available or its call fails
    #   (quota, auth, timeout). A capability in both lists is fallback_local.
    #
    # fast-draft is background work (cortex purposes, thought triage, model
    # identification). It was prefer_local from 2026-10-05 (862dda30f) until
    # The owner moved it back the same night: on 54 store-sampled files haiku
    # gave ~54 specific purposes vs the local 7B's 41 specific / 11 generic /
    # 2 wrong, and with purpose churn fixed (a4bb1ca0c) the call volume is
    # low enough that haiku's ~11.5 s latency does not matter.
    "prefer_local": [],
    "fallback_local": ["fast-draft"],
    # Capability → provider routing. Model tier within a provider is
    # inferred from the capability name by resolve_provider() — 'fast-*'
    # picks the provider's "fast" model (DP01 money-efficient), 'deep-*'
    # / 'quality' picks "quality", everything else uses "standard".
    "routing": {
        "deep-research": "codex",
        "fast-draft": "claude",
        "quality": "claude",
        "code-generation": "claude",
        "tool-use": "claude",
        # Was "gemini" until 2026-07-17, when the Gemini CLI's individual
        # tier went dead (IneligibleTierError) and every analysis call
        # spawned a doomed process. antigravity now declares the analysis
        # capability too — revisit this once its quality tier has been
        # benchmarked against claude.
        "analysis": "claude",
        "long-context": "local",
        # Image INPUT. A PLACEHOLDER route, not a deliberate one — all three
        # CLIs were measured reading a PNG on 2026-09-06, so the value is
        # "claude" precisely so _build_dynamic_inference_defaults() rewrites
        # it to whatever CLI this box actually has. Never point it at "local":
        # that provider serves a text model unless a VLM was deliberately
        # loaded, and a judge scoring a picture it never saw returns
        # confident noise.
        "vision": "claude",
        "default": "claude",
    },
}


def _detect_provider(name: str) -> bool:
    """Return True if a provider can be invoked from this machine.

    Delegates to ``okuro.system.cli_probe.detect`` — the single source of
    truth across wizard / dashboard / bridge / doctor. ``cli_probe`` asks
    the user's shell where the binary is (no hardcoded install-dir list)
    and asks the CLI itself for its auth state (no file-existence proxy).

    For routing we require both: binary invokable AND auth confirmed. A
    binary on PATH with stale credentials would route here, then fail at
    spawn time with the CLI's "not logged in" message — surfacing the
    truth at routing time prevents that.

    Local-http providers go through ``_check_local_provider`` for the
    HTTP health check. CLIs not registered in cli_probe (anything outside
    the canonical claude/codex/antigravity/cursor set) are unsupported here
    and return False.
    """
    if name == "local":
        local_cfg = _DEFAULT_CONFIG.get("providers", {}).get("local", {})
        return _check_local_provider(local_cfg)
    try:
        from okuro.system.cli_probe import detect as _cli_detect
    except Exception:
        return False
    try:
        return _cli_detect(name).ready
    except ValueError:
        # Unknown CLI in cli_probe registry. Fail closed — the operator
        # needs to register a probe before bridge can route here.
        return False
    except Exception:
        return False


def resolve_default_provider() -> str:
    """Return the first provider in priority order whose detect() succeeds.

    Walks ``_PROVIDER_PRIORITY`` and returns the first id for which the
    adapter reports the provider is installed/reachable. Falls back to
    ``_LAST_RESORT_DEFAULT`` when nothing is detected so behaviour
    matches today on a fresh machine where every CLI is missing.

    This is the building block for both the seed-on-first-run path
    (``seed_inference_defaults``) and the runtime fallback in
    ``providers.resolve_provider`` — both call here so provider
    selection follows one rule.
    """
    for name in _PROVIDER_PRIORITY:
        if _detect_provider(name):
            return name
    return _LAST_RESORT_DEFAULT


def _build_dynamic_inference_defaults() -> dict:
    """Return a deep copy of ``_DEFAULT_CONFIG`` with claude-literal routes
    rewritten to whatever ``resolve_default_provider()`` returns.

    Only routes whose value equals ``_LAST_RESORT_DEFAULT`` ("claude")
    in the static defaults get rewritten — explicit non-claude routes
    (deep-research → codex) stay put. This is what "fresh defaults adapt to
    the detected stack" means: we change the placeholder, not the deliberate
    routing.

    Note the consequence of that rule: "claude" in the table IS the
    placeholder, so a route cannot say "deliberately claude". When analysis
    moved off the retired gemini CLI on 2026-07-17 it therefore became a
    placeholder route and now follows the detected stack — which is what we
    want for it (no surviving provider is a deliberate analysis specialist),
    but is worth knowing before pointing another deliberate route at claude.
    """
    dynamic = copy.deepcopy(_DEFAULT_CONFIG)
    chosen = resolve_default_provider()
    if chosen == _LAST_RESORT_DEFAULT:
        return dynamic
    routing = dynamic.get("routing", {})
    for key, value in list(routing.items()):
        if value == _LAST_RESORT_DEFAULT:
            routing[key] = chosen
    return dynamic


def seed_inference_defaults(*, force: bool = False) -> Path | None:
    """Write a freshly-resolved ``inference`` block into ``CONFIG_PATH``.

    Called from install/onboarding paths so a brand-new okuro install on
    a box without claude doesn't ship with `routing.default = "claude"`
    and immediately fail every ``bridge_invoke``. ``force=True``
    overwrites an existing inference section; default behaviour is to
    leave any pre-existing ``inference`` block untouched (user
    customisations are sacrosanct).

    Returns the config path on write, or None if nothing changed.
    """
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing: dict = {}
    if CONFIG_PATH.exists():
        try:
            existing = yaml.safe_load(CONFIG_PATH.read_text()) or {}
        except yaml.YAMLError:
            existing = {}
    if "inference" in existing and not force:
        return None
    existing["inference"] = _build_dynamic_inference_defaults()
    CONFIG_PATH.write_text(yaml.safe_dump(existing, sort_keys=False))
    # Invalidate cache so next load picks up the freshly-written file.
    global _config_cache, _config_mtime, _config_sig
    _config_cache = None
    _config_mtime = 0.0
    _config_sig = None
    return CONFIG_PATH


def _with_local_models(config: dict) -> dict:
    """``config`` with every bundle-serving local-http provider's ``models``
    derived from the activated bundles, plus the installed-but-not-yet-
    activated ones beside them (see okuro.bridge.local_models).

    A shallow copy — the cached config is never mutated. A local-http
    provider pointed at a foreign server keeps its models verbatim. Any
    failure (no bundle store, unreadable manifest) degrades to an empty
    local model list: okuro works without local inference.
    """
    providers = config.get("providers") or {}
    local = [n for n, p in providers.items()
             if isinstance(p, dict) and p.get("type") == "local-http"]
    if not local:
        return config
    try:
        from .local_models import local_models, serves_bundles, tier_map

        catalog = local_models()
        activated, installed = catalog["activated"], catalog["installed"]
    except Exception as exc:  # noqa: BLE001
        log.debug("local models unavailable: %s", exc)
        return config
    out = dict(config)
    out["providers"] = dict(providers)
    for name in local:
        prov = providers[name]
        if not serves_bundles(prov):
            continue
        derived = dict(prov)
        # Tiers map onto ACTIVATED models only: routing by capability must
        # never land on a model okuro has not proved here. The installed ones
        # are listed beside them so a picker can offer them by name and say
        # that the first use costs an activation.
        derived["models"] = tier_map(activated, prov.get("models") or {})
        derived["activated_models"] = activated
        derived["installed_models"] = installed
        out["providers"][name] = derived
    return out


def load_config() -> dict:
    """Load inference config with the local provider's models derived.

    See :func:`_load_config_raw` for the file/default resolution; the
    ``local`` provider's ``models`` are then filled from the activated
    bundles (:func:`_with_local_models`).
    """
    return _with_local_models(_load_config_raw())


def _load_config_raw() -> dict:
    """Load and cache inference config, reloading if file changed.

    Resolution order:
    1. ``CONFIG_PATH`` exists with an ``inference`` section → its top-level
       keys win WHOLESALE over the dynamic defaults; a key it does not name
       is inherited. So a block holding only ``background_budget`` sets the
       budget and keeps the detected providers and routing (2026-10-13: the
       refusal text says "raise bridge config background_budget", and doing
       exactly that used to wipe the bridge). A full block behaves as before.
    2. ``CONFIG_PATH`` exists without an ``inference`` section → return
       in-memory dynamic defaults (claude-literal routes rewritten to
       whichever provider is detected). Not persisted — call
       ``seed_inference_defaults()`` from an install path to persist.
    3. ``CONFIG_PATH`` missing → in-memory dynamic defaults, same as #2.
    """
    global _config_cache, _config_mtime, _config_sig
    from okuro.yu.conventions import file_signature, settled

    sig = file_signature(CONFIG_PATH)
    if sig is None:
        return _build_dynamic_inference_defaults()
    mtime = sig[3] / 1e9

    if _config_cache is None or sig != _config_sig:
        with open(CONFIG_PATH) as f:
            full_config = yaml.safe_load(f) or {}
        if "inference" in full_config:
            _config_cache = {**_build_dynamic_inference_defaults(),
                             **(full_config["inference"] or {})}
        else:
            # File exists but the user hasn't customised inference yet —
            # synthesise dynamic defaults each load so detection changes
            # (a CLI being installed mid-session) take effect on the
            # next call. Cheap because detect() is shutil.which.
            _config_cache = _build_dynamic_inference_defaults()
        _config_mtime = mtime
        # a file that changed within a timestamp tick is read again next call
        _config_sig = sig if settled(sig) else None

    return _config_cache


def get_provider(name: str) -> dict | None:
    """Get provider config by name."""
    return load_config().get("providers", {}).get(name)


def get_routing() -> dict:
    """Get capability routing table."""
    return load_config().get("routing", {})


def get_prefer_local() -> list[str]:
    """Capabilities that try the local gateway before their routing entry.

    A user config.yaml with an ``inference`` block written before this key
    existed has none; it then inherits the shipped list rather than silently
    keeping every background call on a paid CLI.

    A ``local-only`` capability is never listed: it has no routing entry to
    prefer local over (okuro.bridge.local_only).
    """
    config = load_config()
    if "prefer_local" in config:
        listed = list(config.get("prefer_local") or [])
    else:
        listed = list(_DEFAULT_CONFIG["prefer_local"])
    fallback = set(get_fallback_local())
    return [c for c in listed if c not in fallback and c not in LOCAL_ONLY_CAPABILITIES]


def get_fallback_local() -> list[str]:
    """Capabilities that run on their routing entry and fall back to the local
    gateway when that provider is unavailable or its call fails.

    Inherited from the shipped list when the user config has no such key —
    the same rule as :func:`get_prefer_local`, so a config seeded on
    2026-10-05 with ``prefer_local: [fast-draft]`` follows the decided
    direction instead of pinning the old one.

    A ``local-only`` capability is never listed: nothing runs before local
    for it, so there is nothing local could be the fallback of.
    """
    config = load_config()
    if "fallback_local" in config:
        listed = list(config.get("fallback_local") or [])
    else:
        listed = list(_DEFAULT_CONFIG["fallback_local"])
    return [c for c in listed if c not in LOCAL_ONLY_CAPABILITIES]


def validate_binaries() -> dict[str, bool]:
    """Return ``{provider_id: ready}`` for every configured provider.

    Goes through ``okuro.system.cli_probe`` (single source of truth) for
    CLI providers — ``ready`` means the binary is on the user's shell
    PATH AND auth is verified by the CLI itself. The dashboard's
    ``/api/bridge/providers`` lights now reflect the same state the
    bridge router uses for capability dispatch, so a green badge can
    never coexist with a "Binary not found" error at invoke time.

    Local-http providers retain the HTTP health-check path.
    """
    from okuro.system.cli_probe import detect as _cli_detect

    config = load_config()
    results = {}
    for name, provider in config.get("providers", {}).items():
        ptype = provider.get("type", "cli")
        if ptype == "local-http":
            results[name] = _check_local_provider(provider)
            continue
        try:
            results[name] = _cli_detect(name).ready
        except ValueError:
            # Provider declared in the loaded config but not registered
            # in cli_probe (operator added a custom CLI). Fail closed —
            # add it to cli_probe._KNOWN_CLIS to enable detection.
            results[name] = False
        except Exception:
            results[name] = False
    return results


def _check_local_provider(provider: dict) -> bool:
    """Check if local inference daemon is reachable."""
    endpoint = provider.get("endpoint", LOCAL_FALLBACK_ENDPOINT)
    try:
        req = urllib.request.Request(f"{endpoint}/health", method="GET")
        with _urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False
