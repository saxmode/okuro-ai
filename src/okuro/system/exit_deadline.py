# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bound how long a service may take to exit once asked to stop — log what held it, then hard-exit.
# index: imports | def deadline_seconds | def thread_report | def arm | def arm_at_exit
# AGENT_HEADER_END -->
"""Bound how long a service may take to exit once it has been asked to stop.

The class this closes: a service logs that it stopped while something it
started still keeps the process alive. CPython joins every non-daemon thread
before the interpreter exits — and every ``concurrent.futures`` worker, via
``threading._register_atexit`` — with no timeout; ``asyncio.run`` waits up to
300 s for its default executor. ``ThreadPoolExecutor.shutdown(wait=False)``
does not stop a running worker. Under systemd that wait becomes
TimeoutStopSec (90 s) and a SIGKILL, and nothing in the log says what held
the process. Measured 2026-10-05: every okuro-daemon restart cost 90 s because
an in-flight cortex scan on a scheduler worker outlived "okuro daemon stopped".

:func:`arm` starts a *daemon* watchdog thread when the stop begins. A process
that exits in time never hears from it. One still alive at the deadline gets
every live thread's stack written to the log — the evidence — and is ended
with ``os._exit``. Abandoning that work is what the SIGKILL did anyway, only
90 s later and without the stacks.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import traceback

log = logging.getLogger(__name__)

ENV_SECONDS = "OKURO_EXIT_DEADLINE_S"
# Well inside systemd's default TimeoutStopSec (90 s), long enough for an
# orderly drain (uvicorn sessions, ingress adapters) to finish on its own.
DEFAULT_SECONDS = 15.0

_armed_lock = threading.Lock()
_armed = False


def deadline_seconds() -> float:
    """The exit deadline: ``OKURO_EXIT_DEADLINE_S`` if valid and > 0, else the default."""
    raw = os.environ.get(ENV_SECONDS, "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_SECONDS
    return value if value > 0 else DEFAULT_SECONDS


def thread_report() -> str:
    """Every live thread except the caller: name, daemon flag, current stack."""
    frames = sys._current_frames()
    me = threading.get_ident()
    parts: list[str] = []
    for t in threading.enumerate():
        if t.ident == me:
            continue
        kind = "daemon" if t.daemon else "NON-DAEMON"
        parts.append(f"--- thread {t.name!r} ({kind}, ident={t.ident})")
        frame = frames.get(t.ident)
        if frame is not None:
            parts.append("".join(traceback.format_stack(frame)).rstrip())
    return "\n".join(parts)


def arm(service: str, seconds: float | None = None, code: int = 0) -> bool:
    """Start the exit watchdog for ``service``. Idempotent; returns True on first arm.

    Call it where the stop BEGINS (the SIGTERM handler) — not at the end of
    a cleanup path that may itself be what hangs. A process whose signals
    are owned by someone else (``uvicorn.run``) uses :func:`arm_at_exit`.
    """
    global _armed
    with _armed_lock:
        if _armed:
            return False
        _armed = True
    limit = deadline_seconds() if seconds is None else seconds

    def _watch() -> None:
        # A daemon thread: it never holds the process open itself, and if the
        # process exits first this sleep simply dies with it.
        threading.Event().wait(limit)
        log.warning(
            "%s: still alive %.0fs after stop began — exiting hard. "
            "What held the process:\n%s",
            service, limit, thread_report(),
        )
        for handler in logging.getLogger().handlers:
            try:
                handler.flush()
            except Exception:
                pass
        sys.stderr.flush()
        os._exit(code)

    threading.Thread(target=_watch, name=f"{service}-exit-deadline", daemon=True).start()
    return True


def arm_at_exit(service: str, seconds: float | None = None, code: int = 1) -> None:
    """Arm the watchdog when the interpreter starts to exit, not before.

    For entry points that hand SIGTERM to ``uvicorn.run``: register at startup
    and the deadline starts the moment interpreter shutdown begins — before it
    joins the executor workers and non-daemon threads it would otherwise wait
    on forever. Never fires while the process is serving, nor in a test that
    calls the entry point in-process and returns. ``code`` defaults to 1: at
    that point the exit status the program asked for is no longer known, so a
    forced exit must not report success.
    """
    register = getattr(threading, "_register_atexit", None)
    if register is None:  # CPython < 3.9 or another runtime: nothing to hook
        log.warning("%s: threading._register_atexit unavailable — exit unbounded", service)
        return
    # These callbacks run in reverse registration order inside
    # threading._shutdown, so one registered after concurrent.futures was
    # imported runs before that module's join of its workers.
    import concurrent.futures.thread  # noqa: F401  (registers its join first)

    register(arm, service, seconds, code)
