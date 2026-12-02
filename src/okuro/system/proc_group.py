# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The one process-group stop — os.killpg on POSIX, the leader's process tree on Windows.
# index: def signal_group
# AGENT_HEADER_END -->
"""THE ONE PROCESS-GROUP STOP. ``os.killpg`` on POSIX, the process tree on Windows.

A child started with ``start_new_session=True`` leads its own process group on
POSIX, and ``os.killpg(child.pid, …)`` reaches everything it started. Windows —
a supported platform (``system/service_manager.WindowsServiceManager``) — has
no process groups, no ``os.killpg`` and no ``signal.SIGKILL``, and ignores
``start_new_session``: every ``os.killpg`` line raised AttributeError there,
which the ``except OSError`` around it never caught, so the fallback beside it
never ran and the child lived on (todo 2fe889bf; audit 2026-06-30).

:func:`signal_group` ends the leader's TREE on Windows instead — ``terminate()``
for a stop, ``kill()`` for a kill (both ``TerminateProcess``; Windows has no
gentler signal to send a process it did not give a console). What it cannot
reach there is a descendant that already lost its leader: Windows keeps no
group to find it by. ``daemon/scheduler._kill_group`` is the same rule with a
grace period and a reap, written before this module.
"""

from __future__ import annotations

import contextlib
import errno
import os
import signal


def signal_group(pid: int, *, kill: bool = False) -> None:
    """Stop (SIGTERM) or kill (SIGKILL) the process group ``pid`` leads.

    Raises ``ProcessLookupError`` when there is nothing to signal and
    ``PermissionError`` when it may not be signalled, on every platform, as
    ``os.killpg`` does.
    """
    if hasattr(os, "killpg"):
        os.killpg(pid, signal.SIGKILL if kill else signal.SIGTERM)
        return
    import psutil

    try:
        root = psutil.Process(pid)
        tree = root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        raise ProcessLookupError(errno.ESRCH, f"no process {pid}") from None
    except psutil.AccessDenied:
        raise PermissionError(errno.EPERM, f"process {pid} may not be signalled") from None
    for p in tree:
        with contextlib.suppress(psutil.NoSuchProcess):
            try:
                if kill:
                    p.kill()
                else:
                    p.terminate()
            except psutil.AccessDenied:
                if p is root:
                    raise PermissionError(errno.EPERM, f"process {pid} may not be signalled") from None


__all__ = ["signal_group"]
