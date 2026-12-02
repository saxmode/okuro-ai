# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro service — install and control okuro background services.
# index:
#   imports
#   def _mgr_or_exit
#   def _spec_or_exit
#   def service
#   def service_list
#   def service_status
#   def _mgr_or_exit
#   def _spec_or_exit
#   def service_install
#   def service_uninstall
#   def service_start
#   def service_stop (--all: STOP_ALL_ORDER / _still_running / _stop_everything)
#   def service_restart
#   def service_enable
#   def service_disable
#   def service_run_now
#   def service_searxng (status / install / start / stop / test)
# AGENT_HEADER_END -->
"""okuro service — install and control okuro background services.

Uses ``okuro.system.service_manager`` under the hood; dispatches to
systemd on Linux and launchd on macOS automatically.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click

from okuro.system.service_manager import (
    DarwinServiceManager,
    ServiceError,
    ServiceSpec,
    get_service_manager,
)

from .output import console, data_table, fail, info, ok, warn


# Service registry moved to okuro.system.install so the onboarding
# completion handler (web API layer) can install services without
# importing Click-tainted cli modules.
from okuro.system.install import (
    get_service_registry as get_okuro_service_registry,
    project_root as _project_root,
)


# --- Click commands ----------------------------------------------------


@click.group()
def service():
    """Install and control okuro background services (systemd/launchd)."""


@service.command("list")
def service_list():
    """List known okuro services and their current state."""
    try:
        mgr = get_service_manager()
    except (NotImplementedError, RuntimeError) as e:
        fail(str(e))
        raise SystemExit(1)

    registry = get_okuro_service_registry()
    rows: list[list[str]] = []
    for name, spec in registry.items():
        try:
            status = mgr.status(name)
        except Exception as e:
            status = {"active": False, "state": f"error: {e}"}
        state = status.get("state", "unknown")
        active = "active" if status.get("active") else "inactive"
        color = "[green]" if status.get("active") else "[dim]"
        rows.append([name, f"{color}{state}[/]", active, spec.description])

    table = data_table(
        columns=["name", "state", "running?", "description"],
        rows=rows,
        title="okuro services",
    )
    console.print(table)
    info(f"backend: {mgr.status(next(iter(registry))).get('backend', 'unknown')}")


@service.command("status")
@click.argument("name")
def service_status(name: str):
    """Show detailed status for a service."""
    try:
        mgr = get_service_manager()
    except (NotImplementedError, RuntimeError) as e:
        fail(str(e))
        raise SystemExit(1)

    status = mgr.status(name)
    for k, v in status.items():
        console.print(f"  [bold]{k:10}[/bold]  {v}")


def _verb_or_exit(verb, *args) -> None:
    """Run a manager verb, or print its sentence and exit 1.

    `ServiceError` already carries the platform tool's own words ("Unit
    okuro-embed.service not found"). What this adds is the exit: a CLI that
    lets the exception escape prints a traceback, which is what a missing
    unit used to look like on this surface.
    """
    try:
        verb(*args)
    except ServiceError as exc:
        fail(str(exc))
        raise SystemExit(1)


def _refuse_if_port_held(mgr, name: str) -> None:
    """Refuse to start a service whose port another process holds — and say who.

    A start cannot succeed then, and it does not fail where anyone looks:
    systemd's `start` returns 0 for a Type=simple unit as soon as the process
    is forked, the bind fails seconds later, and five restarts on the unit
    lands in FAILED. Measured 2026-11-18: the app window's in-process server
    held 13333 and okuro-orchestrator stayed down for seven hours. update.sh
    and `_on_exit` start services through here, so they get the same sentence.
    A diagnostic that cannot answer never blocks the start.
    """
    from okuro.system.service_port import check, unit_port

    try:
        if unit_port(name) is None:
            return
        holder = check(name, mgr=mgr)
    except Exception:  # noqa: BLE001
        return
    if holder.blocks_service:
        fail(holder.line())
        raise SystemExit(1)


def _mgr_or_exit():
    try:
        return get_service_manager()
    except (NotImplementedError, RuntimeError) as e:
        fail(str(e))
        raise SystemExit(1)


def _spec_or_exit(name: str, working_dir: Optional[Path]) -> ServiceSpec:
    registry = get_okuro_service_registry(project_root_override=working_dir)
    if name not in registry:
        fail(f"Unknown service: {name}")
        info(f"known services: {', '.join(sorted(registry.keys()))}")
        raise SystemExit(1)
    return registry[name]


@service.command("install")
@click.argument("name", required=False)
@click.option("--missing", is_flag=True,
              help="Install, enable and start every known service this machine lacks.")
@click.option(
    "--working-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Override the service WorkingDirectory (default: okuro project root).",
)
@click.option("--start/--no-start", default=False, help="Start after install.")
@click.option("--enable/--no-enable", default=False, help="Enable on boot after install.")
def service_install(name: Optional[str], missing: bool, working_dir: Optional[Path],
                    start: bool, enable: bool):
    """Install a known okuro service from the built-in registry."""
    if missing:
        if name:
            fail("give a service NAME or --missing, not both")
            raise SystemExit(1)
        from okuro.system.install import install_missing_services

        results = install_missing_services()
        if not results:
            ok("every okuro service is installed")
            return
        failed = False
        for svc, status in results.items():
            if svc.startswith("_"):
                info(f"{svc.lstrip('_')}: {status}")
            elif status.startswith("error") or "failed" in status:
                warn(f"{svc}: {status}")
                failed = True
            else:
                ok(f"{svc}: {status}")
        if failed or "_manager" in results:
            raise SystemExit(1)
        return
    if not name:
        fail("missing service NAME (or pass --missing)")
        raise SystemExit(1)
    mgr = _mgr_or_exit()
    spec = _spec_or_exit(name, working_dir)

    if name == "okuro-embed":
        # The unit runs offline and loads the tier embed-config.yaml names:
        # fetch that model now, while online, or move to the tier that ships
        # with okuro — never install a unit that can only crash-loop (F4).
        try:
            from okuro.embed.config import load_or_init

            cfg = load_or_init(fetch=True)
            info(f"embed tier: {cfg.tier} ({cfg.model_id})")
        except Exception as exc:  # noqa: BLE001 — the unit still installs
            warn(f"embed config not checked: {exc}")

    if isinstance(mgr, DarwinServiceManager) and not start:
        # A launchd plist carries RunAtLoad: loading it starts the job. Without
        # --start, write it only — as systemd's install does. update.sh's
        # re-install (--no-start, before its own start step) would otherwise
        # start all three on macOS ahead of the Keychain consent and the
        # embed-first order (code-read, report 775e4264 finding L sweep).
        unit_path = mgr.install(spec, load=False)
    else:
        unit_path = mgr.install(spec)
    ok(f"Installed: {unit_path}")

    if enable:
        _verb_or_exit(mgr.enable, name)
        ok(f"Enabled: {name}")
    if start:
        _verb_or_exit(mgr.start, name)
        ok(f"Started: {name}")


@service.command("uninstall")
@click.argument("name")
@click.confirmation_option(prompt="Uninstall this service?")
def service_uninstall(name: str):
    """Stop, disable, and remove the unit file for a service."""
    mgr = _mgr_or_exit()
    mgr.uninstall(name)
    ok(f"Uninstalled: {name}")


@service.command("start")
@click.argument("name")
def service_start(name: str):
    """Start a service."""
    mgr = _mgr_or_exit()
    _refuse_if_port_held(mgr, name)
    _verb_or_exit(mgr.start, name)
    ok(f"Started: {name}")


#: ``service stop --all``: consumers before what they consume. A test holds it
#: equal to the registry, so a service a release adds is stopped too. Not read
#: from the registry here: building it materialises the interpreter copies.
STOP_ALL_ORDER = ("okuro-orchestrator", "okuro-daemon", "okuro-health-watch", "okuro-embed")
#: A service in one of these states is (or may at once be) running: launchd
#: lists the job ("loaded" — KeepAlive may relaunch it), systemd has it up, or
#: the Task Scheduler says "Running".
_RUNNING_STATES = frozenset({"active", "loaded", "activating", "reloading", "deactivating",
                             "running"})


def _still_running(mgr) -> tuple[list[str], list]:
    """(services still up, run roots still alive) — what `stop --all` checks."""
    from okuro.orchestrator import lifecycle

    up = []
    for name in STOP_ALL_ORDER:
        try:
            state = str(mgr.status(name).get("state") or "").lower()
        except Exception:  # noqa: BLE001 — a probe that cannot answer is not "running"
            continue
        if state in _RUNNING_STATES:
            up.append(name)
    return up, lifecycle.find_runs()


def _stop_everything(mgr, watch_s: float) -> int:
    """Stop okuro entirely and prove it: every service (launchd bootout,
    systemd stop), then every task run, daemon job and Keychain helper with
    everything it started (lifecycle.find_runs), then watch
    ``watch_s`` seconds for anything that comes back. 0 = nothing of okuro
    runs; 1 = something still does (named)."""
    import time

    from okuro.orchestrator import lifecycle

    def services() -> None:
        for name in STOP_ALL_ORDER:
            try:
                if mgr.status(name).get("state") == "not-found":
                    continue
                mgr.stop(name)
                ok(f"stopped {name}")
            except Exception as exc:  # noqa: BLE001 — one stubborn unit must not hide the rest
                warn(f"{name}: {exc}")

    def runs() -> None:
        res = lifecycle.stop_runs()
        for task, pids in res["runs"].items():
            ok(f"ended {lifecycle.run_label(task)} "
               f"({len(pids)} process{'es' if len(pids) != 1 else ''})")
        if res["survivors"]:
            warn(f"run processes still alive after SIGKILL: {res['survivors']}")

    services()
    runs()
    deadline = time.monotonic() + max(0.0, watch_s)
    while True:
        up, alive = _still_running(mgr)
        if up or alive:
            names = up + [f"{lifecycle.run_label(t)} (pid {p.pid})" for t, p in alive]
            warn(f"came back or still running: {', '.join(names)} — stopping again")
            if up:
                services()
            if alive:
                runs()
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    up, alive = _still_running(mgr)
    if up or alive:
        names = up + [f"{lifecycle.run_label(t)} (pid {p.pid})" for t, p in alive]
        fail(f"okuro still runs: {', '.join(names)}")
        return 1
    ok(f"nothing of okuro runs (watched {watch_s:g} s)")
    return 0


@service.command("stop")
@click.argument("name", required=False)
@click.option("--all", "all_", is_flag=True,
              help="Stop okuro entirely: every service, every task run and daemon job "
                   "and what it started, then watch that nothing comes back.")
@click.option("--watch", default=3.0, show_default=True, metavar="SECONDS",
              help="With --all: how long to watch for a process that comes back.")
def service_stop(name: Optional[str], all_: bool, watch: float):
    """Stop a service — or, with --all, all of okuro.

    A single service stays down until `okuro service start` (on macOS the job
    is booted out of launchd, so KeepAlive cannot relaunch it). Task runs are
    not services: they outlive an orchestrator restart on purpose, and only
    --all ends them. Exit 1 when something of okuro still runs after --all.
    """
    if all_ == bool(name):
        fail("name one service, or pass --all")
        raise SystemExit(2)
    mgr = _mgr_or_exit()
    if all_:
        raise SystemExit(_stop_everything(mgr, watch))
    _verb_or_exit(mgr.stop, name)
    ok(f"Stopped: {name}")


@service.command("restart")
@click.argument("name")
@click.option("--when-safe", is_flag=True, hidden=True,
              help="Deprecated: the safety check is the default. Kept so existing "
                   "callers don't break.")
@click.option("--wait", default=0, metavar="SECONDS",
              help="Poll up to SECONDS for a safe window instead of refusing "
                   "immediately. Unattended, so it needs dev.agent_may_restart.")
@click.option("--force", is_flag=True,
              help="Skip the safety check and restart now. You are asserting "
                   "nothing is in flight.")
def service_restart(name: str, when_safe: bool, wait: int, force: bool):
    """Restart a service, refusing if it would interrupt live work.

    The check is the DEFAULT, not an opt-in. It was --when-safe, and that made it
    decoration: every restart in practice went around it, because the safe path
    was the one you had to know to ask for by name. A seatbelt you opt into
    protects nobody. Now the refusal is what you get for free and --force is what
    you type deliberately.

    Refusing to break things needs no permission, so the check protects everyone,
    flag or no flag. dev.agent_may_restart gates only --wait: blocking until a
    window opens and then acting is unattended behaviour, which is an agent's
    move, not a human's.

    Services with no probe (see restart_guard.PROBEABLE) refuse by default —
    "we never wrote the busy-check" is not evidence that nothing is busy.
    """
    mgr = _mgr_or_exit()

    if not force:
        from okuro.system.restart_guard import (
            check_restart_safe, dev_restart_enabled, wait_until_safe,
        )

        if wait and not dev_restart_enabled():
            fail("--wait is unattended, so it needs dev.agent_may_restart: true "
                 "in ~/.okuro/config.yaml. Without it, run the plain restart and "
                 "decide yourself, or pass --force.")
            return
        verdict = (
            wait_until_safe(name, timeout=float(wait)) if wait
            else check_restart_safe(name)
        )
        if not verdict.safe:
            fail(f"Refusing to restart {name}: {verdict.reason}")
            info("Pass --force to restart anyway, or --wait SECONDS to hold for "
                 "a safe window.")
            return
        ok(f"Precondition met — {verdict.reason}")

    _refuse_if_port_held(mgr, name)
    _verb_or_exit(mgr.restart, name)
    ok(f"Restarted: {name}")


@service.command("drain")
@click.option("--max-wait", default=600, metavar="SECONDS",
              help="Longest the drain waits for background work (background "
                   "tasks, MCP jobs) before it goes on. A Make job is waited for "
                   "as long as it runs. The MCP call drain after it has its own "
                   "cap, okuro.mcp.relay_budget.DRAIN_MAX_S, shared with the "
                   "relay shim's hold window.")
@click.option("--keep-daemon", is_flag=True,
              help="okuro-daemon is not restarted by this deploy: its work is not "
                   "waited for, its unit not refreshed, its MCP calls not drained.")
@click.option("--keep-orchestrator", is_flag=True,
              help="okuro-orchestrator is not restarted by this deploy: its /mcp/v1 "
                   "calls and chat turns are not drained.")
@click.option("--lift", is_flag=True,
              help="End a drain no restart will end (a deploy BLOCKED by the schema "
                   "check, or superseded after it drained): the services answer again "
                   "at once instead of after relay_budget.HOLD_S. --keep-* apply.")
def service_drain(max_wait: int, keep_daemon: bool, keep_orchestrator: bool, lift: bool):
    """Get okuro-daemon and okuro-orchestrator ready to restart.

    What the deploy hook runs right before it restarts them:

    \b
    1. waits, services still serving, for background work: the
       orchestrator's background tasks (a repo sync) and prism jobs, the
       daemon's MCP jobs — up to --max-wait; Make jobs (okuro's and every
       isolation's) for as long as they run — a deploy never stops one;
    2. brings okuro-daemon's installed systemd unit up to the shipped spec
       (Restart=always), so the restart runs under it;
    3. drains MCP: the daemon answers new calls 503 (the relay shim holds and
       resends them) while calls already running finish — up to the relay
       budget's cap.

    Everything still running at the end is named, one line each, as
    ABANDONED. Always exits 0: a drain never blocks a deploy for good —
    while it waits for a Make job it names its own pid; stopping it lets
    the deploy restart at once.
    """
    from okuro.system import deploy_drain

    if lift:
        deploy_drain.lift_drain(daemon=not keep_daemon, orchestrator=not keep_orchestrator,
                                say=click.echo)
        return
    deploy_drain.run_drain(float(max_wait), say=click.echo, drain_daemon=not keep_daemon,
                           drain_orchestrator=not keep_orchestrator)


@service.command("refresh-unit")
@click.argument("name")
@click.option("--check", is_flag=True,
              help="Show what would change and write nothing.")
def service_refresh_unit(name: str, check: bool):
    """Re-render an installed unit from the shipped spec (never restarts it).

    The deploy drain does this for okuro-daemon before every restart. Only
    this install's own unit is touched; Environment lines the shipped spec
    does not set (PATH, OKURO_HOME) are kept.
    """
    from okuro.system.install import refresh_installed_unit

    result = refresh_installed_unit(name, check=check)
    reason = f" — {result['reason']}" if result.get("reason") else ""
    click.echo(f"{name}: {result['status']}{reason}")
    for line in result.get("diff") or []:
        click.echo(f"  {line}")


@service.command("enable")
@click.argument("name")
def service_enable(name: str):
    """Enable a service at boot."""
    mgr = _mgr_or_exit()
    _verb_or_exit(mgr.enable, name)
    ok(f"Enabled: {name}")


@service.command("disable")
@click.argument("name")
def service_disable(name: str):
    """Disable a service at boot."""
    mgr = _mgr_or_exit()
    _verb_or_exit(mgr.disable, name)
    ok(f"Disabled: {name}")


@service.command("run-now")
@click.argument("name")
def service_run_now(name: str):
    """Fire a oneshot service immediately, bypassing the timer schedule."""
    mgr = _mgr_or_exit()
    registry = get_okuro_service_registry()
    if name not in registry:
        fail(f"Unknown service: {name}")
        info(f"known services: {', '.join(sorted(registry.keys()))}")
        raise SystemExit(1)
    spec = registry[name]
    if spec.service_type != "oneshot":
        warn(f"{name} is not a oneshot service — use 'okuro service start' instead")
        raise SystemExit(1)
    _verb_or_exit(mgr.run_now, name)
    ok(f"Ran: {name}")


# --- Bundled SearXNG (keyless web search) --------------------------------
#
# Its own subgroup, not a registry entry: the unit is meaningless without the
# venv + settings.yml the installer creates, and `install_all_services()`
# (onboarding) must never install it. `okuro service start okuro-searxng`
# still works — the manager verbs are name-based.


@service.group("searxng")
def service_searxng():
    """Bundled SearXNG — okuro's keyless web-search fallback (AGPL-3.0, unmodified)."""


def _print_searxng_status(st: dict) -> None:
    rows = [
        ["state", st["state"]],
        ["url", st["url"] + ("  (loopback only)" if st["installed"] else "")],
        ["service", f"{st['service']['name']} — {st['service']['state']}"
                    + ("" if st["service"]["unit_installed"] else " (no unit)")],
        ["commit", (st["ref"] or "—") + ("  → update available" if st["update_available"] else "")],
        ["pinned", st["pinned_ref"]],
        ["autostart", "on (web_search starts it on demand)" if st["autostart"] else "off"],
        ["home", st["home"]],
        ["licence", f"{st['license']} — source {st['source_ref_url']}"],
    ]
    fp = st.get("footprint")
    if fp:
        disk = f"{fp['disk_bytes'] / 1e6:.0f} MB"
        rss = f"{fp['rss_bytes'] / 1e6:.0f} MB" if fp.get("rss_bytes") else "not running"
        rows.append(["footprint", f"disk {disk} · RAM {rss}"])
    console.print(data_table(columns=["", ""], rows=rows, title="bundled SearXNG"))


@service_searxng.command("status")
@click.option("--json", "as_json", is_flag=True, help="Print the raw status as JSON.")
def searxng_status(as_json: bool):
    """Installed / running / pinned commit / footprint."""
    from okuro.websearch import searxng

    st = searxng.status(detail=True)
    if as_json:
        import json

        click.echo(json.dumps(st, indent=2))
        return
    _print_searxng_status(st)


@service_searxng.command("install")
@click.option("--start/--no-start", default=False, help="Start it after installing.")
@click.option("--ref", default=None, help="Upstream commit to pin (default: okuro's pin).")
def searxng_install(start: bool, ref: Optional[str]):
    """Install SearXNG from upstream into its own venv (idempotent; no Docker)."""
    from okuro.websearch import searxng

    info(f"SearXNG is {searxng.LICENSE}; okuro installs it UNMODIFIED from "
         f"{searxng.SEARXNG_REPO} and runs it as a separate loopback process.")
    try:
        st = searxng.install(ref=ref, start=start, progress=lambda m: info(m))
    except (searxng.SearxngError, ServiceError) as exc:
        fail(str(exc))
        info(f"install log: {searxng.log_path()}")
        raise SystemExit(1)
    ok(f"Installed SearXNG {str(st['ref'])[:12]} at {st['home']}")
    _print_searxng_status(searxng.status(detail=True))


@service_searxng.command("start")
@click.option("--wait", default=20.0, show_default=True, help="Seconds to wait for /healthz.")
def searxng_start(wait: float):
    """Start the bundled SearXNG and wait until it answers."""
    from okuro.websearch import searxng

    url, state, detail = searxng.ensure_running(autostart=True, wait=wait)
    if url is None:
        fail(f"{state}: {detail}")
        raise SystemExit(1)
    ok(f"SearXNG answering at {url}" + (f" ({detail})" if detail else ""))


@service_searxng.command("stop")
def searxng_stop():
    """Stop the bundled SearXNG (it stays installed)."""
    from okuro.websearch import searxng

    # Through searxng.stop(), not mgr.stop(): that is the one stop path, and
    # it also drops the idle stamp. A stop that left the stamp behind would
    # make the next manual start look like an instance that had already been
    # idle for hours.
    mgr = _mgr_or_exit()
    _verb_or_exit(lambda: searxng.stop(manager=mgr))
    ok(f"Stopped: {searxng.SERVICE_NAME}")


@service_searxng.command("test")
@click.argument("query", default="okuro agent-native OS")
def searxng_test(query: str):
    """Run one query through the bundled SearXNG only."""
    from okuro.websearch import web_search

    resp = web_search(query, count=5, provider="searxng")
    if not resp.ok:
        fail(resp.message or "SearXNG did not answer")
        for a in resp.attempts:
            info(f"{a.provider}: {a.status} — {a.detail}")
        raise SystemExit(1)
    a = resp.attempts[-1]
    ok(f"{len(resp.results)} result(s) in {a.elapsed_ms} ms")
    for i, r in enumerate(resp.results, 1):
        console.print(f"  {i}. {r.title}\n     {r.url}  [dim]({r.source})[/dim]")


# ── serving trees (okuro.system.serving) ─────────────────────────────


@service.group("serving")
def service_serving():
    """The immutable per-commit tree okuro's services run (never the checkout)."""


@service_serving.command("show")
def serving_show():
    """Which tree serves, the one before it, and every tree on disk."""
    from okuro.system import serving

    cur = serving.current() or {}
    used = serving.in_use()
    click.echo(f"serving:  {cur.get('sha', 'none — the services run the checkout')}")
    if cur.get("previous"):
        click.echo(f"previous: {Path(cur['previous']).name}")
    base = serving.serving_dir()
    for tree in sorted((t for t in base.glob("*") if (t / serving.MARKER).exists()),
                       key=lambda t: t.stat().st_mtime, reverse=True) if base.is_dir() else []:
        tags = [t for t, on in (("serving", str(tree) == cur.get("path")),
                                ("in use", tree.resolve() in used)) if on]
        click.echo(f"  {tree.name[:12]}  {', '.join(tags)}")


@service_serving.command("prepare")
@click.option("--rev", default="HEAD", show_default=True, help="Commit of the checkout to serve.")
@click.option("--source", type=click.Path(path_type=Path, exists=True, file_okay=False),
              default=None, help="The checkout (default: this install's).")
@click.option("--dist", type=click.Path(path_type=Path, exists=True, file_okay=False),
              default=None, help="A built frontend to put into the tree.")
@click.option("--move-dist", is_flag=True, help="Rename --dist in instead of copying it.")
def serving_prepare(rev: str, source: Optional[Path], dist: Optional[Path], move_dist: bool):
    """Write the tree of REV (if new) and put the frontend in; prints its path."""
    from okuro.system import serving
    from okuro.system.install import project_root

    src = source or project_root()
    tree = serving.prepare(src, rev)
    if dist is None:
        live = src / "src" / "okuro" / "web" / "dist"
        dist = live if (live / "index.html").exists() else None
        move_dist = False
    if dist is not None:
        serving.place_dist(tree, dist, move=move_dist)
    click.echo(str(tree))


@service_serving.command("switch")
@click.argument("tree", type=click.Path(path_type=Path, exists=True, file_okay=False))
@click.option("--force", is_flag=True, help="Switch even to an older commit (a rollback).")
def serving_switch(tree: Path, force: bool):
    """Make TREE serve from each unit's next start. Restarts nothing."""
    import json as _json

    from okuro.system import serving

    click.echo(_json.dumps(serving.switch(tree, force=force)))


@service_serving.command("rollback")
def serving_rollback():
    """Point the units back at the previous tree. Restart them to take effect."""
    from okuro.system import serving

    cur = serving.current()
    if not cur or not cur.get("previous"):
        raise click.ClickException("no previous serving tree to roll back to")
    out = serving.switch(Path(cur["previous"]), force=True)
    click.echo(f"serving {out['sha'][:12]} from the next start — restart: "
               "okuro service restart okuro-daemon && okuro service restart okuro-orchestrator")


@service_serving.command("prune")
def serving_prune():
    """Remove trees nothing serves or runs (keeps current, previous, newest two)."""
    from okuro.system import serving

    removed = serving.prune()
    click.echo(f"removed {len(removed)} tree(s)" + (": " + ", ".join(r[:12] for r in removed)
                                                    if removed else ""))
