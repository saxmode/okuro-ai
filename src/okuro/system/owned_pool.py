# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: A forkserver process pool whose workers die with the process that
#   made it — the flow-draw and chat pools, so no pool outlives its owner.
# index:
#   def owned_pool        (build one: forkserver, spawn fallback, owner watch)
#   def _watch_owner      (worker initializer: exit when the owner is gone)
# AGENT_HEADER_END -->
"""A process pool that cannot outlive the process that made it.

WHY. ``concurrent.futures`` shuts a pool down at a NORMAL interpreter exit. An
abrupt one — SIGKILL, a SIGTERM nobody handles, ``os._exit`` — skips that, and
the pool's worker never notices: it holds the write end of its own call queue,
so the queue never reaches EOF, and the forkserver's "alive" pipe, so the
forkserver never exits either; the forkserver in turn holds the resource
tracker. Measured 2026-11-18: one SIGKILL (or an unhandled SIGTERM) of a
process that had imported ``okuro.web.app`` left exactly that triple —
``resource_tracker``, the forkserver main, and one worker with the forkserver's
command line — reparented to systemd and holding the dead process's
stdout/stderr. In the full-suite gate the dead process was xdist worker gw1,
and the gate waited 3.5 h for EOF on the pipe those three held.

THE FIX. Each worker watches its owner. A daemon thread blocks on a pidfd of
the owning process and ends the worker the moment the owner is gone. With the
worker gone the alive pipe closes, the forkserver exits, and the tracker after
it — whatever killed the owner.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor


def _watch_owner(owner: int) -> None:
    """Pool-worker initializer: exit this worker once ``owner`` has exited.

    Never raises — an initializer that raises breaks the pool for every caller.
    A pidfd (Linux >= 5.3) wakes the thread when the owner exits, at no cost
    while it lives; elsewhere a one-second ``pid_exists(owner)`` poll stands in
    — never signal 0, which on Windows terminates the owner it checks.
    """
    try:
        fd = os.pidfd_open(owner)
    except ProcessLookupError:
        os._exit(0)          # the owner died before this worker finished starting
    except (AttributeError, OSError):
        fd = None

    def _wait_pidfd() -> None:
        import select

        select.select([fd], [], [])
        os._exit(0)

    def _poll() -> None:
        from okuro.system.pid import pid_exists

        while True:
            time.sleep(1.0)
            if not pid_exists(owner):   # EPERM counts as alive, under another uid
                os._exit(0)

    try:
        threading.Thread(target=_wait_pidfd if fd is not None else _poll,
                         name="pool-owner-watch", daemon=True).start()
    except Exception:  # noqa: BLE001 — never break the pool over its own guard
        pass


def owned_pool(max_workers: int) -> ProcessPoolExecutor:
    """A ``ProcessPoolExecutor`` on forkserver (spawn where there is none)
    whose workers exit when this process does, however it ends."""
    import multiprocessing as mp

    try:
        ctx = mp.get_context("forkserver")
    except ValueError:   # forkserver unavailable on this platform
        ctx = mp.get_context("spawn")
    return ProcessPoolExecutor(max_workers=max_workers, mp_context=ctx,
                               initializer=_watch_owner, initargs=(os.getpid(),))
