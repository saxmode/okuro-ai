# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The one process-liveness probe — psutil, never os.kill(pid, 0).
# index: def pid_exists
# AGENT_HEADER_END -->
"""THE ONE PROCESS-LIVENESS PROBE. ``psutil.pid_exists``, never ``os.kill(pid, 0)``.

On POSIX signal 0 is the classic existence probe. On Windows — a supported
platform (``system/service_manager.WindowsServiceManager``) — ``os.kill`` with
any signal but ``CTRL_C_EVENT`` / ``CTRL_BREAK_EVENT`` calls
``TerminateProcess`` (Python docs, ``os.kill``): the probe ends the process it
was asked about. ``psutil.pid_exists`` is that same signal-0 probe on POSIX
(``EPERM`` = exists, another user's process) and ``OpenProcess`` on Windows.

Every liveness check in ``src/okuro`` goes through here;
``tests/system/test_pid_probe.py`` fails on a new ``os.kill(<pid>, 0)``.
"""

from __future__ import annotations

import psutil


def pid_exists(pid: object) -> bool:
    """True while a process with ``pid`` exists on this host, on every platform.

    ``None``, a non-number and any pid ``<= 0`` are never alive: on POSIX
    ``psutil.pid_exists(0)`` is True (pid 0 addresses the caller's process
    group), which no caller here means. A zombie still exists, as with signal 0.
    """
    try:
        pid = int(pid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    return bool(psutil.pid_exists(pid))
