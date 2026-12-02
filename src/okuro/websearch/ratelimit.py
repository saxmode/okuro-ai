# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Cross-process minimum-interval gate per search provider, plus the
#   bounded retry-after backoff used on HTTP 429.
# index:
#   imports
#   class RateGate
#   def default_gate
#   def backoff_delay
# AGENT_HEADER_END -->
"""Rate limits are per KEY, and one key is shared by every okuro process.

Measured 2026-09-22: two parallel Brave calls with the same key answered
"Rate limit exceeded" — the plan allows about one request per second. okuro
runs one MCP server per agent session plus the daemon's HTTP MCP, so an
in-process lock would let N sessions fire N requests in the same second.

:class:`RateGate` therefore keeps the last-call timestamp in a small file
under ``~/.okuro/websearch/rate/`` and holds an exclusive ``flock`` while it
waits, which serialises callers across processes. Platforms without
``fcntl`` fall back to a process-local lock (still correct for one process).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

try:  # POSIX only
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

#: Longest a single 429 may make a search wait before the chain moves on.
MAX_BACKOFF_SECONDS = 5.0

_local_locks: dict[str, threading.Lock] = {}
_local_guard = threading.Lock()


def _local_lock(key: str) -> threading.Lock:
    with _local_guard:
        return _local_locks.setdefault(key, threading.Lock())


class RateGate:
    """At most one call per ``min_interval`` seconds, across processes."""

    def __init__(
        self,
        path: Path,
        min_interval: float,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.path = Path(path)
        self.min_interval = max(0.0, float(min_interval))
        self._clock = clock
        self._sleep = sleep

    def _wait_locked(self, fh) -> float:
        fh.seek(0)
        raw = fh.read().strip()
        try:
            last = float(raw) if raw else 0.0
        except ValueError:
            last = 0.0
        delay = last + self.min_interval - self._clock()
        if delay > 0:
            self._sleep(delay)
        fh.seek(0)
        fh.truncate()
        fh.write(repr(self._clock()))
        fh.flush()
        return max(0.0, delay)

    def wait(self) -> float:
        """Block until this call may go out; returns the seconds waited."""
        if self.min_interval <= 0:
            return 0.0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _local_lock(str(self.path)):
            with open(self.path, "a+", encoding="utf-8") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    return self._wait_locked(fh)
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def penalise(self, seconds: float) -> None:
        """Push the next allowed call ``seconds`` into the future (after a 429)."""
        if seconds <= 0:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _local_lock(str(self.path)):
            with open(self.path, "a+", encoding="utf-8") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    fh.seek(0)
                    fh.truncate()
                    # stored as "last call" — so next = now + seconds
                    fh.write(repr(self._clock() + seconds - self.min_interval))
                    fh.flush()
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def rate_dir() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "websearch" / "rate"


def default_gate(provider: str, min_interval: float) -> RateGate:
    return RateGate(rate_dir() / f"{provider}.stamp", min_interval)


def backoff_delay(attempt: int, retry_after: Optional[str]) -> float:
    """Seconds to wait before retry ``attempt`` (1-based) after a 429.

    Honours a numeric ``Retry-After`` header; otherwise 1 s, 2 s, 4 s … —
    always capped at :data:`MAX_BACKOFF_SECONDS`, because a search that stalls
    for a minute is worse for the agent than falling through to the next
    provider.
    """
    delay: Optional[float] = None
    if retry_after:
        try:
            delay = float(retry_after.strip())
        except ValueError:
            delay = None
    if delay is None or delay < 0:
        delay = float(2 ** max(0, attempt - 1))
    return min(delay, MAX_BACKOFF_SECONDS)
