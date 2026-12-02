# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: CLI-agnostic service registry + install helper for okuro background services.
# index:
#   imports
#   def project_root
#   def get_service_registry
#   def get_optional_service_registry
#   def install_all_services
#   def missing_services / def install_missing_services
#   def refresh_installed_unit (deploy: installed unit -> shipped spec)
# AGENT_HEADER_END -->
"""CLI-agnostic service registry + install helper.

The canonical set of okuro background services (``okuro-orchestrator``,
``okuro-embed``, ``okuro-daemon``) lives here so that both ``okuro init``
(CLI) and ``POST /api/onboarding/complete`` (web wizard) can install
them without the web layer importing Click-tainted modules from
``okuro.cli``. ``okuro-daemon`` now also hosts the Streamable HTTP MCP
server — subagent #15 folded the standalone ``okuro-mcpd`` in so users
run 3 long-lived services, not 4.

Previously the registry was defined in ``okuro.cli.cmd_service`` which
made service install callable only from the CLI process; surfacing it
here keeps the entry points symmetric.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

from okuro.embed.config import EmbedConfig, load_or_init as load_embed_config
from okuro.system.interpreter import ensure_okuro_interpreter
from okuro.system.port_registry import service_ports
from okuro.system.service_manager import (
    DarwinServiceManager,
    ServiceSpec,
    TimerSpec,
    get_service_manager,
)

logger = logging.getLogger("okuro.system.install")


# Services that need GPU pinning + tier env injection. All three okuro
# user-services run on the host with CUDA_VISIBLE_DEVICES set, because
# any of them can end up touching the embed model (orchestrator via
# bridge_invoke fallback, daemon via cortex refresh, embed obviously).
# Restricting the pin to embed alone left two un-pinned processes
# defaulting to GPU 0 (the display GPU) — see the 2026-05-10 incident.
_TIER_AWARE_SERVICES = {"okuro-embed", "okuro-daemon", "okuro-orchestrator"}


def _apply_embed_config_to_specs(
    registry: dict[str, ServiceSpec],
    cfg: EmbedConfig,
) -> None:
    """Mutate each tier-aware spec's environment to reflect ``cfg``.

    - OKURO_EMBED_TIER is always set so the service can resolve its
      tier without re-reading the config file.
    - CUDA_VISIBLE_DEVICES is set when the device is ``cuda:N``;
      explicitly UNSET (popped) otherwise so a previous "high"
      install's pin doesn't leak into a "low" reinstall.
    """
    cuda_devices = cfg.cuda_visible_devices()
    for name, spec in registry.items():
        if name not in _TIER_AWARE_SERVICES:
            continue
        spec.environment["OKURO_EMBED_TIER"] = cfg.tier
        if cuda_devices is not None:
            spec.environment["CUDA_VISIBLE_DEVICES"] = cuda_devices
        else:
            spec.environment.pop("CUDA_VISIBLE_DEVICES", None)


def project_root() -> Path:
    """The install's checkout — where its git tree, venv and base units live.

    A process running a serving tree (okuro.system.serving) still answers the
    checkout it came from: the base unit's WorkingDirectory, the refresh's
    "is this unit ours" check and every git operation key on the checkout,
    never on the tree that happens to serve.
    """
    try:
        import okuro
        from okuro.system.serving import source_checkout

        # src/okuro/__init__.py → src/okuro → src → code root
        return source_checkout(Path(okuro.__file__).resolve().parent.parent.parent)
    except Exception:
        return Path.cwd()


def get_service_registry(
    project_root_override: Optional[Path] = None,
    serving_tree: Optional[Path] = None,
) -> dict[str, ServiceSpec]:
    """Return the built-in registry of okuro services.

    Each service gets its OWN renamed Python interpreter copy whose
    filename matches the service name. On macOS those copies live
    inside ``Okuro.app/Contents/MacOS/`` so Activity Monitor pulls the
    Okuro icon from the bundle association instead of falling back to
    the generic Python rocket. On Linux they live in
    ``<venv>/libexec/``. See ``okuro.system.interpreter`` for rationale.

    Per-service binaries (rather than a shared ``okuro`` interpreter)
    let Activity Monitor / ``ps -o comm`` distinguish the orchestrator
    from the daemon from the embed server at a glance.

    ``serving_tree`` renders the units to RUN that tree (``PYTHONPATH``; the
    working directory stays the checkout) — how launchd and Windows
    definitions select a tree, having no drop-ins. On systemd the base unit
    carries no tree and it arrives as a drop-in
    (okuro.system.serving.point_services_at).
    """
    root = project_root_override or project_root()
    if serving_tree is not None:
        from okuro.system.serving import environment_for

        tree_env = environment_for(Path(serving_tree))
    else:
        tree_env = {}

    # Ports come from THIS INSTALL's declared set (env → config → default),
    # never from a module constant. A constant in a unit template is a
    # host-wide fact written into a per-install file, which is how two
    # installs on one host end up with byte-identical units fighting over
    # 13333/13334/3090. `okuro ports reassign` rewrites the config and then
    # re-runs this function, so the units cannot drift from the config.
    ports = service_ports()
    orchestrator_env = {"OKURO_PORT": str(ports["orchestrator"])}
    embed_env = {"OKURO_EMBED_PORT": str(ports["embed"])}
    daemon_env: dict[str, str] = {}
    if ports.get("daemon"):
        daemon_env["OKURO_MCP_HTTP_PORT"] = str(ports["daemon"])

    return {
        "okuro-orchestrator": ServiceSpec(
            name="okuro-orchestrator",
            description="okuro-orchestrator — merged API + SPA",
            # ``.api.serve``, NOT ``.api.main``: running main as __main__ makes
            # uvicorn's import string execute the whole 7,549-line module a
            # SECOND time under its canonical name, leaving two live copies
            # whose event_watcher / ws_manager / _API_TOKEN state diverges.
            # serve.py imports it once, canonically, and asserts the identity.
            exec_start=[
                str(ensure_okuro_interpreter("okuro-orchestrator")),
                "-m",
                "okuro.orchestrator.api.serve",
            ],
            working_directory=root,
            environment={**orchestrator_env, **tree_env},
            # Spawns claude/codex/agy for decomposition + bridge calls.
            # Those CLIs' auth credentials live in the user's keychain with
            # ACL scoped to the Aqua session — without this binding the
            # subprocesses report "Not logged in" even when the user is
            # actively using them from Terminal. See ServiceSpec
            # .requires_gui_session for the full rationale.
            requires_gui_session=True,
        ),
        "okuro-embed": ServiceSpec(
            name="okuro-embed",
            description="okuro-embed — shared embedding service",
            exec_start=[
                str(ensure_okuro_interpreter("okuro-embed")),
                "-c",
                "from okuro.embed.server import main; main()",
            ],
            working_directory=root,
            environment={
                # Sourced from port_registry — keeps the unit value in
                # lock-step with embed_port() so they can never drift apart.
                **embed_env,
                **tree_env,
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
            },
            # No CLI spawning — embed is a pure local model server. It
            # should keep running across login/logout cycles for any
            # background indexing the daemon kicks off.
        ),
        "okuro-daemon": ServiceSpec(
            name="okuro-daemon",
            description=(
                "okuro-daemon — unified scheduler + HTTP MCP server "
                "(reminders, refresh, cortex, cron tasks, + Streamable "
                "HTTP MCP for Claude/Codex/Cursor/Antigravity)"
            ),
            exec_start=[
                str(ensure_okuro_interpreter("okuro-daemon")),
                "-m",
                "okuro.daemon",
            ],
            working_directory=root,
            environment={**daemon_env, **tree_env},
            # Hosts the HTTP MCP surface that subagents (claude/codex/
            # agy) call back into, and runs the capability harvester
            # which itself spawns claude. Same Aqua-binding requirement
            # as the orchestrator.
            requires_gui_session=True,
        ),
        # The watcher of the watcher: the daemon pushes okuro's health
        # causes, but cannot push its own death. Every 5 min, outside the
        # daemon, this pushes "the daemon is down" / "its health checks
        # stopped" and sends the held morning digest (okuro.system.health_push).
        "okuro-health-watch": ServiceSpec(
            name="okuro-health-watch",
            description="okuro-health-watch — tells the owner when okuro's daemon is down",
            exec_start=[
                str(ensure_okuro_interpreter("okuro-health-watch")),
                "-m",
                "okuro.system.health_push",
                "--watch",
            ],
            working_directory=root,
            environment=dict(tree_env),
            service_type="oneshot",
            # exit 75 = the watch could not do its job (job_status)
            success_exit_status=(75,),
            timer=TimerSpec(interval_seconds=300, on_boot_sec=300),
        ),
    }


def get_optional_service_registry() -> dict[str, ServiceSpec]:
    """Services okuro installs ONLY on an explicit user action.

    Deliberately separate from :func:`get_service_registry`, which
    :func:`install_all_services` installs wholesale during onboarding. A unit
    listed here exists only after its own installer ran (the bundled SearXNG:
    Settings › Keys or ``okuro service searxng install``); the registry is how
    a backend that must look a spec up by name (``ForegroundManager.start``)
    can still start it.
    """
    from okuro.websearch.searxng import SERVICE_NAME, service_spec

    return {SERVICE_NAME: service_spec()}


def install_all_services(
    names: Optional[list[str]] = None,
    start: bool = False,
) -> dict[str, str]:
    """Install + enable (and optionally start) the named services.

    Args:
        names: Subset to install. ``None`` installs every service in the
            registry. Orchestrator is the only one most users need running
            immediately; embed/daemon are opt-in per-user.
        start: If True, ``start`` each service after enabling.

    Returns:
        ``{name: status}`` where status is ``"installed"``, ``"started"``,
        or an error string. Caller decides how loud to be on failures.
    """
    try:
        mgr = get_service_manager()
    except (NotImplementedError, RuntimeError) as exc:
        logger.warning("service manager unavailable: %s", exc)
        return {"_manager": f"unavailable: {exc}"}

    # A unit installed on a machine that already serves a tree must run that
    # tree too. systemd gets it as a drop-in after the install (below), so the
    # base unit stays "which install"; launchd/Windows carry it in the
    # definition itself.
    from okuro.system import serving

    tree = serving.serving_root()
    from okuro.system.service_manager import LinuxServiceManager as _Linux

    render_tree = None if isinstance(mgr, _Linux) else tree
    registry = (get_service_registry(serving_tree=render_tree) if render_tree
                else get_service_registry())
    if names is not None:
        registry = {k: v for k, v in registry.items() if k in names}

    results: dict[str, str] = {}

    # The user's persisted tier + device choice is the single source of
    # truth for unit-file Environment lines. load_or_init() returns the
    # existing config untouched if present (the meta-requirement of v2),
    # or runs hardware detection and writes the recommendation if absent.
    # NEVER overwrites an existing file — except to keep it runnable: this is
    # where a tier gets pinned into the offline embed unit, so its model is
    # fetched now (a person is setting up, online) or the tier that ships with
    # okuro is pinned instead (embed.config.ensure_runnable, F4 3.3.0).
    try:
        embed_cfg = load_embed_config(fetch=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "embed config load_or_init failed (%s) — services install "
            "without tier/device pinning",
            exc,
        )
        embed_cfg = None
    if embed_cfg is not None:
        _apply_embed_config_to_specs(registry, embed_cfg)
        results["_embed_config"] = (
            f"tier={embed_cfg.tier} device={embed_cfg.device}"
        )

    # On Linux, services die when the user logs out unless linger is enabled.
    # Best-effort, non-fatal: installation continues even if we couldn't turn
    # it on, but the caller gets a surface-able status line.
    from okuro.system.service_manager import LinuxServiceManager
    if isinstance(mgr, LinuxServiceManager):
        enabled, msg = mgr.ensure_linger()
        results["_linger"] = "enabled" if enabled else f"manual: {msg}"

    for name, spec in registry.items():
        try:
            if isinstance(mgr, DarwinServiceManager) and not start:
                # launchd plists have RunAtLoad=true; bootstrapping them is
                # equivalent to starting them. For deferred starts, write the
                # LaunchAgent only. launchd will load it on the next login,
                # and explicit starts can bootstrap it later.
                mgr.install(spec, load=False)
                status = "installed (start deferred)"
            else:
                mgr.install(spec)
                mgr.enable(name)
                status = "installed"
            if start:
                try:
                    mgr.start(name)
                    status = "started"
                except Exception as exc:  # noqa: BLE001
                    status = f"installed (start failed: {exc})"
            results[name] = status
        except Exception as exc:  # noqa: BLE001
            logger.warning("service install failed (%s): %s", name, exc)
            results[name] = f"error: {exc}"

    if tree is not None and isinstance(mgr, _Linux):
        try:
            units = serving.point_services_at(tree)
            results["_serving"] = f"{tree.name[:9]} ({len(units)} unit(s))"
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not point the units at %s: %s", tree, exc)
            results["_serving"] = f"error: {exc}"

    return results


def missing_services() -> list[str]:
    """Registry services with no unit on this machine (status ``not-found``)."""
    mgr = get_service_manager()
    return [n for n in get_service_registry() if mgr.status(n).get("state") == "not-found"]


def install_missing_services(start: bool = True) -> dict[str, str]:
    """Install, enable and start every registry service this machine lacks.

    Onboarding installs the registry wholesale; nothing did that again on an
    update, so a service a later release added never reached an existing
    install (okuro-health-watch in 3.2.0: absent on every upgraded box).
    State-based on purpose — a diff of unit files between two commits misses
    every service added in a release the user skipped. ``{}`` when nothing is
    missing; otherwise :func:`install_all_services`' result.
    """
    try:
        names = missing_services()
    except (NotImplementedError, RuntimeError) as exc:
        return {"_manager": f"unavailable: {exc}"}
    if not names:
        return {}
    return install_all_services(names=names, start=start)


# ---------------------------------------------------------------------------
# Refresh an installed unit to the shipped spec (the deploy drain's step)
# ---------------------------------------------------------------------------

#: Environment keys the registry decides even by their ABSENCE: the embed
#: config pops CUDA_VISIBLE_DEVICES when the device is not cuda. Every other
#: key an installed unit carries that the shipped spec does not set — PATH
#: from an older installer, an owner's OKURO_HOME — is kept on refresh.
_DROPPED_BY_CONFIG = frozenset({"CUDA_VISIBLE_DEVICES"})


def _unit_values(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """``([Service] key -> value, Environment name -> value)`` of a unit."""
    import shlex

    service: dict[str, str] = {}
    env: dict[str, str] = {}
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        if section != "[Service]" or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key == "Environment":
            try:
                tokens = shlex.split(value)
            except ValueError:
                tokens = [value]
            for token in tokens:
                var, sep, val = token.partition("=")
                if sep:
                    env[var] = val
        else:
            service[key] = value
    return service, env


def refresh_installed_unit(name: str, *, check: bool = False) -> dict:
    """Re-render an INSTALLED unit from the shipped spec, the way okuro installs.

    Nothing re-rendered a unit after install, so installed units drift from
    the source: measured 2026-10-19, okuro-daemon's (written 2026-05-12) said
    Restart=on-failure while :meth:`ServiceSpec.to_systemd_unit` has said
    Restart=always since July. The deploy drain calls this before its restart
    (:func:`okuro.system.deploy_drain.refresh_deploy_units`).

    The rewrite is :meth:`LinuxServiceManager.install` — the same write and
    ``daemon-reload`` as a fresh install — with the embed config applied as
    :func:`install_all_services` applies it. It never starts, stops or
    restarts anything; the deploy's own restart puts the new unit to work.

    Refuses, touching nothing, when:

    * the unit is not installed — a refresh never installs (``not-installed``);
    * the unit belongs to ANOTHER install — a different checkout
      (``WorkingDirectory``) or okuro home (its ``OKURO_HOME``, default
      ``~/.okuro``) than this process's (``foreign``). Decided before the
      registry is built, so a test or a worktree pointed at a temp home can
      never rewrite the live unit;
    * the renamed interpreter copy is unavailable, so the shipped ExecStart
      would fall back to the bare venv python (``skipped``).

    Environment keys the shipped spec does not set are carried over (see
    :data:`_DROPPED_BY_CONFIG` for the one exception). ``check=True`` reports
    the diff and writes nothing. Returns ``{"status", "path", "diff",
    "reason"}`` with status one of: unsupported, not-installed, foreign,
    unknown-service, skipped, unchanged, would-rewrite, rewritten.
    """
    import difflib

    from okuro.db.engine import okuro_home
    from okuro.system.service_manager import LinuxServiceManager

    result: dict = {"status": "", "path": None, "diff": [], "reason": ""}
    try:
        mgr = get_service_manager()
    except (NotImplementedError, RuntimeError) as exc:
        result.update(status="unsupported", reason=str(exc))
        return result
    if not isinstance(mgr, LinuxServiceManager):
        result.update(status="unsupported",
                      reason="refresh is implemented for systemd user units only")
        return result

    path = mgr._service_path(name)
    result["path"] = str(path)
    if not path.is_file():
        result.update(status="not-installed",
                      reason="no unit installed; a refresh never installs one")
        return result
    installed = path.read_text()
    service, installed_env = _unit_values(installed)

    # IDENTITY FIRST: only this install's own unit is ever rewritten.
    unit_home = Path(installed_env.get("OKURO_HOME") or (Path.home() / ".okuro")).expanduser()
    workdir = service.get("WorkingDirectory")
    if workdir and Path(workdir).expanduser().resolve() != project_root().resolve():
        result.update(status="foreign",
                      reason=f"the unit runs checkout {workdir}, not {project_root()}")
        return result
    if unit_home.resolve() != okuro_home().resolve():
        result.update(status="foreign",
                      reason=f"the unit serves okuro home {unit_home}, not {okuro_home()}")
        return result

    spec = get_service_registry().get(name)
    if spec is None:
        result.update(status="unknown-service", reason="okuro ships no unit by this name")
        return result
    if Path(spec.exec_start[0]).name != name:
        result.update(status="skipped", reason=(
            f"the renamed interpreter copy is unavailable (ExecStart would be "
            f"{spec.exec_start[0]}); the unit is left as installed"))
        return result

    try:
        embed_cfg = load_embed_config()
    except Exception as exc:  # noqa: BLE001 — same tolerance as install_all_services
        logger.warning("embed config unavailable (%s) — refreshing %s without "
                       "tier/device pinning from config", exc, name)
        embed_cfg = None
    if embed_cfg is not None:
        _apply_embed_config_to_specs({name: spec}, embed_cfg)
    for var, value in installed_env.items():
        if var in spec.environment:
            continue
        if embed_cfg is not None and var in _DROPPED_BY_CONFIG:
            continue
        spec.environment[var] = value

    rendered = spec.to_systemd_unit()
    result["diff"] = [
        line for line in difflib.unified_diff(
            installed.splitlines(), rendered.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    if rendered == installed:
        result["status"] = "unchanged"
        return result
    if check:
        result["status"] = "would-rewrite"
        return result
    mgr.install(spec)  # writes the unit (+ timer) and runs daemon-reload
    result["status"] = "rewritten"
    logger.info("refreshed %s to the shipped spec: %s", path, "; ".join(result["diff"]))
    return result
