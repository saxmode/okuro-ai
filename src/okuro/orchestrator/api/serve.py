# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: process entrypoint for the orchestrator API — imports the app ONCE
# index: def main
# AGENT_HEADER_END -->
"""Launcher for the orchestrator API.

WHY THIS MODULE EXISTS. The service used to run
``python -m okuro.orchestrator.api.main``, which makes runpy execute that
module as ``__main__``. Its entrypoint then called
``uvicorn.run("okuro.orchestrator.api.main:app", ...)`` with an IMPORT STRING,
so uvicorn imported the same 7,549-line file a second time under its real
name — paying the top-level imports and the MCP registry build twice (measured
14.7s of a 83.4s boot before the tracemalloc removal, ~0.7s after) and, worse,
leaving TWO live module objects.

The two-copies part is the real defect and it is silent. ``sys.modules`` ends
up holding the canonical-name copy, which is the one uvicorn serves, while the
``__main__`` copy keeps its own ``event_watcher``, ``ws_manager``,
``_API_TOKEN`` and ``_STATE_CHANGE_EVENTS``. Today the ~20 runtime lazy imports
(``api/bridge.py:43``, ``api/preview.py:217``, ``orchestrator/state.py:117``,
``system/restart_guard.py:131``, …) resolve to the served copy by accident.

Passing the ``app`` OBJECT to ``uvicorn.run`` without this launcher would break
that accident in the worst possible direction: the canonical name would never
be bound at boot, and the FIRST request touching any lazy import would import
the module fresh INSIDE the request — a preview log stream would then broadcast
through a ``ws_manager`` with zero connections and an ``event_watcher`` whose
``start()`` was never called. No error, no log line.

So this module imports the app under its CANONICAL name first, and only then
hands the object to uvicorn. One module object, registered under the name every
absolute import resolves, and the identity is asserted at boot rather than
assumed.
"""

from __future__ import annotations

import logging
import os
import sys

logger = logging.getLogger("okuro.orchestrator.api.serve")


def main() -> None:
    import setproctitle

    setproctitle.setproctitle("okuro-orchestrator-api")

    import uvicorn

    # This import is the whole point: it executes main.py exactly once, under
    # its canonical name, and registers it in sys.modules there.
    from okuro.orchestrator.api.main import HOST, PORT, app

    canonical = sys.modules.get("okuro.orchestrator.api.main")
    if canonical is None:
        raise RuntimeError(
            "okuro.orchestrator.api.main is not in sys.modules after importing "
            "it — every lazy `from okuro.orchestrator.api.main import ...` at "
            "runtime would re-execute the module inside a request"
        )
    if getattr(canonical, "app", None) is not app:
        raise RuntimeError(
            "the app object being served is not the one bound to "
            "sys.modules['okuro.orchestrator.api.main'].app — there are two "
            "copies of the module and their event_watcher / ws_manager / "
            "_API_TOKEN state has diverged"
        )
    logger.info(
        "serving the canonical okuro.orchestrator.api.main app (single import)"
    )

    if os.environ.get("OKURO_DEV") == "1":
        # --reload requires an import string: the reloader re-imports the app
        # in each worker process, so it cannot be handed an object. This path
        # therefore keeps the double import, which is acceptable for a dev
        # loop and is the only way reload works.
        from pathlib import Path

        uvicorn.run(
            "okuro.orchestrator.api.main:app",
            host=HOST,
            port=PORT,
            reload=True,
            reload_dirs=[str(Path(canonical.__file__).parent)],
            proxy_headers=False,
        )
        return

    # uvicorn owns SIGTERM and returns once it has drained; the thread joins
    # at interpreter exit are what nothing else bounds.
    from okuro.system import exit_deadline

    exit_deadline.arm_at_exit("okuro-orchestrator")
    try:
        _run(app, HOST, PORT)
    except OSError as exc:
        # BIND FAILURE — name the holder before exiting. A bare
        # "[Errno 98] address already in use" in the journal cannot tell a
        # stale copy of THIS install from a second install owned by another
        # account, and that ambiguity cost hours on 2026-09-16.
        from okuro.system.install_identity import (
            SERVICE_ORCHESTRATOR,
            bind_failure_line,
        )

        logger.error("%s", bind_failure_line(SERVICE_ORCHESTRATOR, PORT, exc))
        raise
    except SystemExit as exc:
        # The branch above never sees a bind failure: uvicorn catches the
        # bind's OSError itself, logs the bare "[Errno 98] …" and calls
        # sys.exit(1) (uvicorn/server.py startup, todo a5862252). So the
        # journal said "address already in use" and never who held the port.
        if exc.code not in (0, None):
            _say_port_holder(PORT)
        raise


def _say_port_holder(port: int) -> None:
    """After a failed start: name what holds the port, if anything but us."""
    try:
        from okuro.system.service_port import check

        holder = check("okuro-orchestrator", port=port)
    except Exception:  # noqa: BLE001 — a diagnostic never hides the exit
        logger.debug("port holder unreadable", exc_info=True)
        return
    if holder.state not in ("free", "service", "unknown"):
        logger.error("okuro-orchestrator could not start — %s", holder.line())


class QuietReadsFilter(logging.Filter):
    """Drop uvicorn access lines for SUCCESSFUL reads (GET/HEAD, status < 400).

    The web UI polls (live-agents, active-roles, task gates, doctor, health
    alerts …): measured 2026-10-05, ~8,900 of 14,088 user-journal lines in an
    hour were "GET … 200 OK" from this process. They carry no signal and
    crowd job history out of the journal. Writes (POST/PUT/PATCH/DELETE) and
    every 4xx/5xx still log. Record args are uvicorn's
    (client, method, path, http_version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        try:
            status = int(args[4])
        except (TypeError, ValueError):
            return True
        return not (str(args[1]).upper() in ("GET", "HEAD") and status < 400)


def _log_config() -> dict:
    """uvicorn's own logging config with QuietReadsFilter on the access handler."""
    import copy

    from uvicorn.config import LOGGING_CONFIG

    cfg = copy.deepcopy(LOGGING_CONFIG)
    cfg.setdefault("filters", {})["quiet_reads"] = {"()": QuietReadsFilter}
    cfg["handlers"]["access"].setdefault("filters", []).append("quiet_reads")
    return cfg


def _run(app, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_config=_log_config(),
        # Do NOT trust X-Forwarded-For. uvicorn's default (proxy_headers=True,
        # trust loopback) rewrites request.client to the XFF value with port 0,
        # which (a) makes a Caddy-proxied phone appear as its LAN IP → fails the
        # loopback check on /api/auth/token, and (b) hides Caddy's real peer
        # socket UID so the OKURO_PROXY_UID allowlist can't match. With proxy
        # headers off, a proxied request presents as Caddy's real loopback
        # socket (UID = caddy/997), which the allowlist accepts.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
