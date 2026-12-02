# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The one exclusive file lock — fcntl.flock on POSIX, msvcrt.locking on Windows.
# index:
#   def lock      (take an exclusive lock on an open file; BlockingIOError when non-blocking and held)
#   def unlock    (release it)
#   def locked    (context manager: create the lock file, hold the lock for the block)
# AGENT_HEADER_END -->
"""THE ONE EXCLUSIVE FILE LOCK. ``fcntl.flock`` on POSIX, ``msvcrt.locking`` on Windows.

Windows is a supported platform (``system/service_manager.WindowsServiceManager``)
and has no ``fcntl``: every ``import fcntl`` around a read-modify-write of a
JSON state file raised ImportError there the first time it ran — the notice
log, the held-notices queue, the push key, the main-watch store, the test
governor, the parked-models ledger (todo 2fe889bf). Those locks guard a SIDECAR
file that nobody reads or writes, so one byte of it is enough to lock on
Windows.

The two locks differ, and callers here rely only on what they share:

* exclusive between processes, and between two descriptors of one process;
* released by :func:`unlock`, and by the system when the descriptor closes
  (Windows releases a closed handle's locks "when resources allow" —
  :func:`locked` unlocks before it closes);
* non-blocking and held elsewhere: ``BlockingIOError`` on both.

NOT for a lock that must outlive the process holding it, or one shared with a
``flock(1)`` shell: ``flock(2)`` lives on the open file description (a child
that inherits the descriptor keeps it), a ``msvcrt`` lock on the process's
handle. The deploy queue's turn lock and the macOS Keychain lock are such
locks; they stay ``fcntl`` and say so.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import time
from pathlib import Path
from typing import IO, Iterator, Union

#: How often a blocking lock on Windows asks again — ``msvcrt.LK_LOCK`` gives
#: up after 10 tries a second apart, so waiting as long as it takes is a loop.
POLL_S = 0.05

#: ``msvcrt.locking`` raises these when another handle holds the byte.
_HELD = {errno.EACCES, errno.EDEADLK}

FileLike = Union[int, IO]


def _fd(f: FileLike) -> int:
    return f if isinstance(f, int) else f.fileno()


def _lock_windows(fd: int, blocking: bool) -> None:
    import msvcrt

    while True:
        os.lseek(fd, 0, os.SEEK_SET)        # msvcrt locks bytes from the file position
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno not in _HELD:
                raise
            if not blocking:
                raise BlockingIOError(exc.errno, "the lock is held by another process") from exc
        time.sleep(POLL_S)


def lock(f: FileLike, *, blocking: bool = True) -> None:
    """Take an exclusive lock on the open file ``f`` (a file object or a
    descriptor). ``blocking=False`` raises ``BlockingIOError`` when another
    holder has it, on every platform."""
    fd = _fd(f)
    if sys.platform == "win32":
        _lock_windows(fd, blocking)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


def unlock(f: FileLike) -> None:
    """Release the lock :func:`lock` took on ``f``."""
    fd = _fd(f)
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(path: Union[str, Path], *, blocking: bool = True, mode: int = 0o666) -> Iterator[int]:
    """Hold an exclusive lock on ``path`` for the block; the file (and its
    parent directories) are created when missing. Yields the descriptor."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, mode)
    try:
        lock(fd, blocking=blocking)
        try:
            yield fd
        finally:
            unlock(fd)
    finally:
        os.close(fd)


__all__ = ["POLL_S", "lock", "locked", "unlock"]
