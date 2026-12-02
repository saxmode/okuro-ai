# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro dashboard — open the app window; with the orchestrator service installed it starts THE SERVICE, never an in-process copy.
# index: imports | def dashboard | def _service_manager | def _open_with_service | def _open_in_process
# AGENT_HEADER_END -->
"""okuro dashboard — open the web dashboard.

Skips the onboarding-state check: this command is the "I want the app" verb.
Use `okuro init` to (re)run the wizard.

SERVICE FIRST, AND THE SERVICE MANAGER DECIDES (2026-11-18). This used to
ask the PORT whether a service existed: nothing answering /api/health on
13333 meant "no daemon", so it served the API in-process on 13333 itself.
During every service restart nothing answers for a few seconds — a deploy
at 01:55 and the owner opening the window at that moment left
okuro-orchestrator unable to bind ([Errno 98], five failures, FAILED until
08:54) while the window served its own copy of the code, frozen at app start
and never updated by a deploy. update.sh's stop/start window did the same.

Now:
  * the orchestrator service is installed (systemd user unit, launchd agent,
    scheduled task — asked of okuro.system.service_manager, never of a port)
    → never an in-process server. Start the service if it is not active, show
    "okuro is starting…" in the window until /api/health answers from the
    service's own process, or the reason and the fix if it will not come up;
  * no service installed (dev checkout, first run) → the in-process server
    stays, on a free port that is never the service's (orchestrator_port()).
"""

from __future__ import annotations

import click

from okuro.system.install_identity import SERVICE_ORCHESTRATOR, UNIT_NAMES

from . import web_launcher
from .output import console, info, ok, warn

#: The service the app window is a client of.
ORCHESTRATOR_UNIT = UNIT_NAMES[SERVICE_ORCHESTRATOR]


@click.command()
@click.option("--port", default=None, type=int,
              help="In-process server port when no okuro-orchestrator service is "
                   "installed (never the service's own port). Ignored with the service.")
@click.option("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1 — loopback only).")
@click.option("--no-browser", is_flag=True, help="Print the URL, don't open the browser.")
def dashboard(port, host, no_browser):
    """Launch the Okuro web dashboard.

    With the okuro-orchestrator service installed (`okuro service install
    okuro-orchestrator`, or completing the wizard) this starts the service when
    it is down and waits for it. Without the service it runs the API in-process
    on a free port for this session.
    """
    from okuro.system.port_registry import orchestrator_port
    from okuro.system.service_port import APP_WINDOW_TITLE

    # `ps` / `top` and the deploy hook recognise the app window by this title.
    try:
        import setproctitle
        setproctitle.setproctitle(APP_WINDOW_TITLE)
    except ImportError:
        pass

    service_port = orchestrator_port()
    mgr = _service_manager()
    if mgr is not None:
        if port is not None and port != service_port:
            info(f"--port {port} ignored — {ORCHESTRATOR_UNIT} is installed and serves on {service_port}")
        _open_with_service(mgr, host, service_port, no_browser)
        return
    _open_in_process(port, host, service_port, no_browser)


def _service_manager():
    """The platform's service manager when it has the orchestrator installed,
    else None. A manager that cannot be asked counts as "no service": the
    fallback it leads to never binds the service's port, so a wrong "no" here
    costs a second server on another port, never a stolen one."""
    try:
        from okuro.system.service_manager import get_service_manager

        mgr = get_service_manager()
        return mgr if mgr.is_installed(ORCHESTRATOR_UNIT) else None
    except Exception as exc:  # noqa: BLE001
        warn(f"could not ask the service manager ({exc}) — running okuro in-process")
        return None


def _open_with_service(mgr, host: str, service_port: int, no_browser: bool) -> None:
    from okuro.system import service_port as sp

    url = f"http://{host}:{service_port}/dashboard"

    def boot(report) -> str | None:
        outcome = sp.bring_up(ORCHESTRATOR_UNIT, mgr=mgr, report=report)
        return None if outcome.ok else outcome.line

    ready = sp.serving(ORCHESTRATOR_UNIT, mgr=mgr) is not None
    if ready:
        info(f"{ORCHESTRATOR_UNIT} is running on {service_port} — reusing")

    if no_browser or not web_launcher.has_display():
        if not ready:
            info("okuro is starting…")
            outcome = sp.bring_up(ORCHESTRATOR_UNIT, mgr=mgr)
            if not outcome.ok:
                warn(outcome.line)
                raise SystemExit(1)
            ok("Ready")
        console.print(f"\n  Open [bold]{url}[/bold] in your browser\n")
        return

    console.print("  [dim]Opening Okuro — close the window to exit (the service keeps running)[/dim]\n")
    web_launcher.open_in_webview(url, title="Okuro Dashboard", boot=None if ready else boot)


def _open_in_process(port, host: str, service_port: int, no_browser: bool) -> None:
    """No orchestrator service on this install: serve this session in-process —
    on a port that is never the service's, so installing the service later (or
    another install's service) can always bind."""
    if web_launcher.is_server_running(service_port):
        # Something already serves the API (a dev server run by hand): use it,
        # bind nothing.
        url = f"http://{host}:{service_port}/dashboard"
        info(f"okuro is already answering on {service_port} — reusing")
        if no_browser or not web_launcher.has_display():
            console.print(f"\n  Open [bold]{url}[/bold] in your browser\n")
        else:
            web_launcher.open_in_webview(url, title="Okuro Dashboard")
        return

    if port == service_port:
        warn(f"port {port} is {ORCHESTRATOR_UNIT}'s — serving this session on a free port instead")
        port = None
    chosen_port = port or web_launcher.pick_free_port(reserved={service_port})
    url = f"http://{host}:{chosen_port}/dashboard"

    info(f"Starting okuro at {url}")
    web_launcher.start_server_thread(host, chosen_port)

    if not web_launcher.wait_for_ready(chosen_port):
        warn("Server did not become ready in 30s")
        raise SystemExit(1)

    ok("Ready")

    if no_browser or not web_launcher.has_display():
        console.print(f"\n  Open [bold]{url}[/bold] in your browser\n")
        console.print(f"  [dim]Press Ctrl-C to stop (install `okuro service install {ORCHESTRATOR_UNIT}` for a persistent daemon)[/dim]\n")
        web_launcher.serve_until_signal()
    else:
        console.print(f"  [dim]Close the window to stop (install `okuro service install {ORCHESTRATOR_UNIT}` for a persistent daemon)[/dim]\n")
        web_launcher.open_in_webview(url, title="Okuro Dashboard")
