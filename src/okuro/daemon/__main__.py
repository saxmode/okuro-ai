# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Entry point: ``python -m okuro.daemon`` — runs scheduler + HTTP MCP under per-task supervisors.
# index: imports | async def _run | def main
# AGENT_HEADER_END -->
"""Entry point: ``python -m okuro.daemon``.

Runs the unified daemon in the foreground. Each top-level coroutine is
wrapped in a ``supervised_run`` so a transient crash in one task (e.g.
a cron parse error in the scheduler) does **not** tear down the MCP
HTTP surface mid-call. Sibling tasks keep running; the failed task is
restarted with exponential backoff, and after exceeding its retry
budget it stays dead but the daemon survives.

Tasks supervised here:

1. ``DaemonScheduler`` — cron-driven background tasks (refresh,
   reminders, cortex prune, hygiene, …).
2. ``okuro.mcp.http_server.serve`` — Streamable HTTP MCP server for
   Claude/Codex/Cursor/Gemini.
3. ``okuro.inference.gateway.serve`` — loopback local-model gateway, ONLY
   on an install that has not moved it into okuro-gpu
   (:func:`okuro.inference.gateway_host.gateway_host`; option C, 2026-11-15).
   Where it runs here, a stop is graceful (in-flight answers finish) and the
   daemon never stops an engine.
4. ``okuro.cortex.watch.run_watcher`` — inotify over the cortex roots
   (dirty queue + a cortex run within seconds of an edit).

SIGTERM / SIGINT triggers graceful shutdown of every supervised task.
The supervisor honours ``CancelledError`` and exits without restarting.
A GRACEFUL task (the gateway) is not cancelled at once: it stops through
``stop_event`` and gets :data:`GRACEFUL_STOP_S` to finish what is in flight
— cancelling it first is what turned every deploy into an HTTP 500 and an
unloaded engine (gotcha af3d2c2c).
"""

from __future__ import annotations

import asyncio
import logging
import signal

from okuro.system import exit_deadline

from .supervisor import supervised_run

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
log = logging.getLogger("okuro.daemon")

#: How long a graceful task may take to finish its in-flight work after
#: SIGTERM before it is cancelled — inside exit_deadline's default 15 s.
GRACEFUL_STOP_S = 12.0


def _stop_tasks(supervised: list, graceful: set, *, grace_s: float = GRACEFUL_STOP_S) -> None:
    """Cancel every supervised task now except the GRACEFUL ones, which
    stop on ``stop_event`` (already set) and are cancelled only if still
    running after ``grace_s``. Called from the signal handler."""
    for task in supervised:
        if task.done():
            continue
        if task in graceful:
            asyncio.get_running_loop().call_later(
                grace_s, lambda t=task: t.done() or t.cancel())
            continue
        task.cancel()


async def _local_gateway(stop_event: asyncio.Event, **kw) -> None:
    """The gateway as okuro-daemon hosts it (an install that has not moved
    it into okuro-gpu): graceful on stop_event, and it NEVER stops an engine
    — a deploy restart must not be what kills inference. What it leaves is
    the next manager's orphan sweep's (a dead owner pid)."""
    from okuro.inference.gateway import serve as serve_local_gateway

    await serve_local_gateway(stop_event=stop_event, stop_engines=False, **kw)


def _migrate_on_boot() -> list[str]:
    """Apply pending DB migrations once at daemon startup. Returns applied names.

    Distribution keystone: `db.migrate()` is otherwise only reachable via
    `okuro init`/`doctor`/`audit`, so an upgraded install that just restarts
    the daemon would never apply new migrations and would silently run on a
    stale schema. migrate() is idempotent — it only applies migrations not yet
    recorded in `_migrations`. A failure here must NOT crash boot: the daemon
    can still serve on the existing schema, and a real gap surfaces via
    doctor/audit. Always returns a list (empty on no-op or on caught failure).
    """
    try:
        from okuro.db import get_db

        applied = get_db().migrate()
        if applied:
            log.info("migrate-on-boot: applied %d migration(s): %s",
                     len(applied), ", ".join(applied))
        else:
            log.info("migrate-on-boot: schema current (no pending migrations)")
        return applied
    except Exception:
        log.exception("migrate-on-boot failed (continuing on existing schema)")
        return []


async def _run() -> None:
    from okuro.mcp.http_server import serve as serve_mcp

    from ._handlers import uninstall_legacy_mcpd_once
    from .scheduler import DaemonScheduler

    # Apply pending migrations before anything touches the schema.
    _migrate_on_boot()

    # One-time migration: subagent #15 folded okuro-mcpd into okuro-daemon.
    # If the orphan unit is still installed on disk, stop+disable+uninstall
    # it. Gated by a marker file so we only do this once.
    try:
        uninstall_legacy_mcpd_once()
    except Exception:
        log.exception("legacy okuro-mcpd cleanup failed (continuing)")

    scheduler = DaemonScheduler()
    scheduler.load()

    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()

    supervised_tasks: list[asyncio.Task] = []
    graceful_tasks: set[asyncio.Task] = set()

    def _shutdown(sig: signal.Signals) -> None:
        log.info("Received %s — shutting down", sig.name)
        # A scheduler worker mid-handler is not stopped by any of the below
        # and the interpreter joins it without a timeout — bound the exit.
        exit_deadline.arm("okuro-daemon")
        stop_event.set()
        scheduler.stop()
        # Cancel each supervised wrapper so its in-flight coroutine and
        # its restart-loop exit cleanly. Cancellation propagates into
        # supervised_run, which re-raises CancelledError and stops. A
        # graceful task (the gateway) finishes its in-flight answers first.
        _stop_tasks(supervised_tasks, graceful_tasks)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _shutdown, sig)
        except NotImplementedError:
            pass  # Windows / non-unix event loops

    # SIGHUP → live scheduler reload (no restart). Lets the web API apply
    # schedule edits/toggles by writing config.yaml then HUP-ing the daemon.
    def _reload() -> None:
        log.info("Received SIGHUP — reloading scheduler")
        try:
            scheduler.reload()
        except Exception:
            log.exception("scheduler reload failed (keeping previous tasks)")

    try:
        loop.add_signal_handler(signal.SIGHUP, _reload)
    except (NotImplementedError, AttributeError):
        pass  # Windows / non-unix — SIGHUP unavailable

    # Always run the scheduler loop — even with zero enabled tasks it idles
    # cheaply (30s ticks). Running unconditionally lets a SIGHUP reload ADD
    # tasks live (e.g. the user re-enables the last disabled job) without a
    # daemon restart.
    log.info("scheduler ready (%d enabled tasks)", len(scheduler.tasks))

    async def _scheduler_coro() -> None:
        await scheduler.run()

    supervised_tasks.append(
        asyncio.create_task(
            supervised_run(_scheduler_coro, name="scheduler"),
            name="daemon-scheduler",
        )
    )

    # MCP HTTP factory — always supervised.
    async def _mcp_coro() -> None:
        await serve_mcp(stop_event=stop_event)

    supervised_tasks.append(
        asyncio.create_task(
            supervised_run(_mcp_coro, name="mcp-http"),
            name="daemon-mcp-http",
        )
    )

    # Local-model gateway — 127.0.0.1:13337, loopback only. Since option C
    # (2026-11-15) okuro-gpu serves it once okuro-gpu-gateway.socket is
    # installed: okuro-gpu restarts only at idle, this daemon on every
    # deploy. Then the daemon hosts nothing and only makes sure the socket
    # holds the port it no longer serves (the handover after a deploy). An
    # install that has not moved it (an air box, no socket unit) keeps it
    # here — graceful on stop, never stopping an engine.
    from okuro.inference.gateway_host import daemon_hosts_gateway, ensure_socket

    if daemon_hosts_gateway():
        async def _gateway_coro() -> None:
            await _local_gateway(stop_event)

        gw_task = asyncio.create_task(
            supervised_run(_gateway_coro, name="local-gateway"),
            name="daemon-local-gateway",
        )
        supervised_tasks.append(gw_task)
        graceful_tasks.add(gw_task)
    else:
        log.info("local gateway: served by okuro-gpu (okuro-gpu-gateway.socket) — not hosted here")
        try:
            armed = await asyncio.to_thread(ensure_socket)
            if armed:
                log.info("local gateway: %s", armed)
        except Exception:  # noqa: BLE001 — okuro-gpu binds the port itself otherwise
            log.exception("local gateway socket check failed")

    # Ingress supervisor — runs telegram and other channel adapters
    # as supervised sub-tasks. Driven by the integrations table; if no
    # rows are enabled it just polls quietly.
    from okuro.ingress.supervisor import IngressSupervisor, set_active
    ingress_supervisor = IngressSupervisor()
    set_active(ingress_supervisor)

    async def _ingress_coro() -> None:
        await ingress_supervisor.run(stop_event)

    supervised_tasks.append(
        asyncio.create_task(
            supervised_run(_ingress_coro, name="ingress"),
            name="daemon-ingress",
        )
    )

    # Cortex change notification — inotify over every registered root. Edits
    # land in the dirty queue and ask the scheduler for a cortex run within
    # seconds; the 5-minute tick then reads nothing it does not need.
    # OKURO_CORTEX_WATCH=0 (or the legacy change detection) turns it off and
    # the passes walk the stat index instead.
    from okuro.cortex.watch import run_watcher, watcher_enabled

    if watcher_enabled():
        async def _cortex_watch_coro() -> None:
            await run_watcher(stop_event, on_dirty=lambda: scheduler.request_run("cortex"))

        supervised_tasks.append(
            asyncio.create_task(
                supervised_run(_cortex_watch_coro, name="cortex-watch"),
                name="daemon-cortex-watch",
            )
        )

    # Wait for everything. With supervisors in place, a task only
    # "completes" when (a) it returns cleanly, (b) it exhausts its
    # retry budget, or (c) it is cancelled by the shutdown handler.
    # We use return_exceptions=True so one supervisor giving up does
    # not cancel its siblings — that's the whole point of this audit.
    results = await asyncio.gather(*supervised_tasks, return_exceptions=True)

    stop_event.set()
    scheduler.stop()

    # Surface non-cancellation exceptions so systemd sees a real failure.
    for r in results:
        if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
            raise r


def main() -> None:
    # Rename the process so `ps` / `top` show "okuro-daemon" instead of
    # "python -m okuro.daemon". Best-effort: on macOS this only updates
    # the ps/top columns — Activity Monitor still reads the executable
    # path and shows "Python" there.
    try:
        import setproctitle
        setproctitle.setproctitle("okuro-daemon")
    except ImportError:
        pass
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
    finally:
        log.info("okuro daemon stopped")
        # Covers exits that did not start with a signal (a supervisor gave up).
        exit_deadline.arm("okuro-daemon")


if __name__ == "__main__":
    main()
