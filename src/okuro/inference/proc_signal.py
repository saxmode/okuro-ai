# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Signals by process IDENTITY, never by a bare pid (target design R8,
#          okuro-slotline step 1). A pid is reused within a day on this host
#          (p0 S1-18: 4.19 M of 4.19 M), so every automated stop names the
#          process by pid + start time and is sent through a pidfd: the fd
#          pins the process, the identity is checked AFTER it is open, and the
#          signal can only reach that process. Off Linux: no automated signal.
# index:
#   THE one seam that sends a signal to a process okuro did not spawn as a
#   Popen child (lint: tests/inference/test_signal_seam.py): no other module
#   reaches kill / pidfd / libc through ctypes; test guards block the senders
#   def pidfd_open / _send_via_pidfd / _send_via_kill (the only senders)
#   def proc_stat        (/proc/<pid>/stat → state, start ticks)
#   def same_process     (pid + start ticks, or pid + "started before" epoch)
#   def signal_process   (one signal, identity checked at the moment of action)
#   def stop_process     (SIGTERM, grace, SIGKILL — all to the same process)
# AGENT_HEADER_END -->
"""Identity-checked signals.

``os.pidfd_open`` / ``signal.pidfd_send_signal`` are missing from okuro's
uv-built CPython 3.12 (measured 2026-11-17), so the two syscalls are made
through ctypes on Linux (``pidfd_open`` = 434, ``pidfd_send_signal`` = 424 on
every architecture since the unified syscall table, Linux 5.3+). Without a
pidfd (old kernel) the identity is re-checked right before ``os.kill``; the
remaining window is the time between that read and the kill.

Identity is one of:

- ``ticks`` — the start time in clock ticks since boot (``/proc/<pid>/stat``
  field 22), recorded when okuro learned the process (``lease_holder``);
- ``started_at`` — an epoch at which the process was already running (the
  engine registry writes its row after the engine is healthy): the pid's
  process must have started no later than that (+ slack).

An unknown identity is never signalled.
"""

from __future__ import annotations

import logging
import os
import select
import signal
import sys
import time
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.proc_signal")

_SYS_PIDFD_OPEN = 434
_SYS_PIDFD_SEND_SIGNAL = 424
#: engine_registry writes its row after the engine is healthy; this slack only
#: absorbs clock granularity (engine_registry._PID_REUSE_SLACK_S)
STARTED_SLACK_S = 5.0
LINUX = sys.platform.startswith("linux")


def _libc():
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def pidfd_open(pid: int) -> Optional[int]:
    """A pidfd for ``pid``, or None (gone, not Linux, kernel without pidfd)."""
    if not LINUX or int(pid) <= 0:
        return None
    opener = getattr(os, "pidfd_open", None)
    if opener is not None:
        try:
            return int(opener(int(pid)))
        except OSError:
            return None
    try:
        import ctypes

        fd = _libc().syscall(_SYS_PIDFD_OPEN, ctypes.c_int(int(pid)), ctypes.c_uint(0))
    except (OSError, AttributeError):
        return None
    return int(fd) if fd >= 0 else None


def _send_via_pidfd(fd: int, sig: int) -> None:
    """The one sender with a pidfd. Raises ProcessLookupError when the pinned
    process has exited."""
    sender = getattr(signal, "pidfd_send_signal", None)
    if sender is not None:
        sender(fd, int(sig))
        return
    import ctypes

    libc = _libc()
    rc = libc.syscall(_SYS_PIDFD_SEND_SIGNAL, ctypes.c_int(int(fd)), ctypes.c_int(int(sig)),
                      None, ctypes.c_uint(0))
    if rc != 0:
        err = ctypes.get_errno()
        if err == 3:                                  # ESRCH: the process exited
            raise ProcessLookupError(err, os.strerror(err))
        raise OSError(err, os.strerror(err))


def _send_via_kill(pid: int, sig: int) -> None:
    """The one sender without a pidfd (identity re-checked just before)."""
    os.kill(int(pid), int(sig))


def proc_stat(pid: int) -> Optional[tuple[str, int]]:
    """``(state, start ticks)`` of ``pid`` from ``/proc/<pid>/stat``, or None."""
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
        rest = raw[raw.rindex(")") + 2:].split()
        return rest[0], int(rest[19])
    except (OSError, ValueError, IndexError):
        return None


def _default_ticks(pid: int) -> Optional[int]:
    """okuro's ONE start-time reader (broker.proc_start_ticks, read at call
    time), so every identity check reads the same edge."""
    from okuro.inference import broker

    return broker.proc_start_ticks(int(pid))


def _default_started(pid: int) -> Optional[float]:
    from okuro.inference import engine_registry

    return engine_registry._proc_started_at(int(pid))


def same_process(pid: int, *, ticks: Optional[int] = None, started_at: Optional[float] = None,
                 ticks_of: Optional[Callable[[int], Optional[int]]] = None,
                 started_of: Optional[Callable[[int], Optional[float]]] = None) -> bool:
    """True only when ``pid`` provably runs the process okuro recorded: the
    same start ticks, or a start no later than ``started_at`` (+ slack). An
    identity that cannot be read is False — never "probably the same"."""
    if int(pid) <= 0:
        return False
    if ticks:
        now = (ticks_of or _default_ticks)(int(pid))
        return now is not None and int(now) == int(ticks)
    if started_at:
        began = (started_of or _default_started)(int(pid))
        return began is not None and float(began) <= float(started_at) + STARTED_SLACK_S
    return False


def signal_process(pid: int, sig: int, *, ticks: Optional[int] = None,
                   started_at: Optional[float] = None,
                   ticks_of: Optional[Callable] = None, started_of: Optional[Callable] = None) -> bool:
    """Send ``sig`` to the process identified by ``pid`` + identity — checked
    after its pidfd is open, so the signal reaches that process or none.
    False: not Linux, unknown identity, another process now, or gone."""
    if not LINUX or int(pid) <= 0 or int(pid) == os.getpid():
        return False
    if not ticks and not started_at:
        return False
    fd = pidfd_open(pid)
    try:
        if not same_process(pid, ticks=ticks, started_at=started_at, ticks_of=ticks_of,
                            started_of=started_of):
            return False
        if fd is not None:
            _send_via_pidfd(fd, sig)
        else:
            _send_via_kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError as exc:
        log.warning("signal %s to pid %s refused: %s", sig, pid, exc)
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _exited(fd: Optional[int], pid: int, ticks, started_at, wait_s: float, sleep) -> bool:
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        if fd is not None:
            p = select.poll()
            p.register(fd, select.POLLIN)
            if p.poll(100):
                return True                     # a pidfd is readable once its process exited
        elif not same_process(pid, ticks=ticks, started_at=started_at):
            return True
        if time.monotonic() >= deadline:
            return False
        if fd is None:
            sleep(0.1)


def stop_process(pid: int, *, ticks: Optional[int] = None, started_at: Optional[float] = None,
                 grace_s: float = 15.0, kill_wait_s: float = 5.0,
                 sleep: Callable[[float], None] = time.sleep) -> bool:
    """SIGTERM, ``grace_s``, SIGKILL, ``kill_wait_s`` — every signal to the
    SAME process (one pidfd for all of them). True once that process is gone
    (also when it was already gone: the pid runs another program now). False
    when it would not stop, or its identity is unknown (never signalled)."""
    if not LINUX or int(pid) <= 0 or int(pid) == os.getpid():
        return False
    if not ticks and not started_at:
        return False
    fd = pidfd_open(pid)
    try:
        if not same_process(pid, ticks=ticks, started_at=started_at):
            return True                         # not ours any more: ours is gone
        for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, kill_wait_s)):
            try:
                if fd is not None:
                    _send_via_pidfd(fd, sig)
                elif same_process(pid, ticks=ticks, started_at=started_at):
                    _send_via_kill(pid, sig)
                else:
                    return True
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            if _exited(fd, pid, ticks, started_at, wait, sleep):
                return True
        return False
    finally:
        if fd is not None:
            os.close(fd)


__all__ = ["LINUX", "STARTED_SLACK_S", "pidfd_open", "proc_stat", "same_process", "signal_process",
           "stop_process"]
