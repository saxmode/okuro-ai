# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: ONE progress interface for every job kind. A kind declares how its
#          progress is read (Kind.progress: job id -> {done, total, unit,
#          label} | None) and whether it is a steady stream (bytes — the
#          watcher throttles its rows) or a count of events (runs — each change
#          is a row). The unit side writes <jobs dir>/<id>.progress.json
#          atomically, at most every WRITE_EVERY_S. The watcher side decides
#          when a moved progress is worth an activity row (row_due).
#          Deep code that runs both inline and inside a job unit (file ingest,
#          corpus sync, discover) reports through the AMBIENT sink: claim /
#          advance are no-ops unless the unit bound one (bind), and the first
#          claim owns the job's progress — a folder's members never overwrite
#          the folder's count with one member's units.
# index: WRITE_EVERY_S / ROW_EVERY_S / ROW_STEP | progress_path | write |
#        ProgressFile | read_file | read | steady | row_due |
#        ambient sink: bind / claim / advance
# AGENT_HEADER_END -->
"""Job progress: written by the unit, read by the job watcher and the feed.

Shape (every kind)::

    {"done": 6657199308, "total": 16847928156, "unit": "bytes",
     "label": "qwen3vl_32b.safetensors"}

``total`` is None when the source publishes no size — then only ``done``
(bytes so far) is known and the feed shows elapsed time, never a bar.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Optional

#: the unit rewrites its progress file at most this often (seconds)
WRITE_EVERY_S = 5.0
#: a steady progress gets a new activity row only after this many seconds ...
ROW_EVERY_S = 30.0
#: ... AND only once it moved this share of the total (whichever comes later)
ROW_STEP = 0.05
#: total unknown: the step is this many bytes (1 GB), or ROW_STEP of what is done
ROW_STEP_UNKNOWN_BYTES = 10 ** 9

SUFFIX = ".progress.json"

#: the unit-side clock (module attribute so a test can drive it)
_clock: Callable[[], float] = time.monotonic


def progress_path(job_id: str) -> Path:
    from okuro.jobs.store import jobs_dir

    return jobs_dir() / f"{job_id}{SUFFIX}"


def write(job_id: str, done: int, total: Optional[int], *, unit: str, label: str = "",
          path: Optional[Path] = None) -> bool:
    """Write the progress file atomically (tmp + rename). Never raises:
    progress is display, a full disk must not fail the download."""
    p = Path(path) if path is not None else progress_path(job_id)
    body = {"done": max(0, int(done)), "total": int(total) if total else None,
            "unit": unit, "label": label}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except OSError:
        return False


class ProgressFile:
    """The unit side: ``update`` as often as the work likes; the file is
    rewritten at most every ``every_s`` (``force`` for the first and last)."""

    def __init__(self, job_id: str, *, unit: str, label: str = "",
                 every_s: float = WRITE_EVERY_S, clock: Optional[Callable[[], float]] = None,
                 path: Optional[Path] = None):
        self.job_id, self.unit, self.label = job_id, unit, label
        self.every_s, self.clock, self.path = every_s, clock, path
        self.writes = 0
        self._last: Optional[float] = None

    def update(self, done: int, total: Optional[int] = None, *, force: bool = False) -> bool:
        now = (self.clock or _clock)()
        if not force and self._last is not None and now - self._last < self.every_s:
            return False
        self._last = now
        ok = write(self.job_id, done, total, unit=self.unit, label=self.label, path=self.path)
        self.writes += int(ok)
        return ok


def read_file(job_id: str) -> Optional[dict]:
    """READ-ONLY: the progress file of ``job_id``, or None (missing, half
    written, wrong shape). Never creates the jobs dir, never raises."""
    if not job_id or job_id == "local":
        return None
    try:
        data = json.loads(progress_path(job_id).read_text(encoding="utf-8"))
        done = int(data["done"])
        total = data.get("total")
        total = int(total) if total else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return {"done": max(0, done), "total": total, "unit": str(data.get("unit") or ""),
            "label": str(data.get("label") or "")}


def _kind(kind: str):
    try:
        from okuro.jobs.kinds import get_kind

        return get_kind(kind)
    except Exception:  # noqa: BLE001 — an unknown kind reports no progress
        return None


def read(kind: str, job_id: str) -> Optional[dict]:
    """How far job ``job_id`` of ``kind`` got — through the kind's own
    reader — or None (the kind records none, or nothing is known yet)."""
    k = _kind(str(kind or ""))
    reader = getattr(k, "progress", None)
    if reader is None or not job_id:
        return None
    try:
        return reader(str(job_id))
    except Exception:  # noqa: BLE001 — display only
        return None


def steady(kind: str) -> bool:
    """True when the kind's progress is a steady stream (rows throttled)."""
    return bool(getattr(_kind(str(kind or "")), "steady_progress", False))


def row_due(last: Optional[dict], cur: dict, now: float, *, job_id: str = "") -> bool:
    """Is a moved steady progress worth a new activity row?

    ``last`` is the row written before (``{job_id, done, at}``) or None.
    The first progress of a job is always due; after that both must hold:
    ROW_EVERY_S passed AND it moved ROW_STEP of the total (total unknown:
    max(1 GiB, ROW_STEP of what was done) — so a long pull stays bounded)."""
    if not last or last.get("job_id") != job_id:
        return True
    if now - float(last.get("at") or 0) < ROW_EVERY_S:
        return False
    done, before = int(cur.get("done") or 0), int(last.get("done") or 0)
    total = cur.get("total")
    step = (int(total) * ROW_STEP if total
            else max(ROW_STEP_UNKNOWN_BYTES, before * ROW_STEP))
    return done - before >= step


# ---- ambient sink ----------------------------------------------------------
#
# The same function (files.store.ingest_bytes, corpus.sync_corpus, discover)
# runs inline in an HTTP request and inside a job unit. Only the unit has a
# progress file, so the reporting calls are free no-ops until the unit binds
# a sink. The FIRST claim owns the job's progress for the rest of the run:
# a folder claims "members", and its members' own "units" claims are refused,
# so one member's units never overwrite the folder's count. ``advance`` only
# moves the owner's count when the unit names match — a reembed of every file
# claims "units" once and each per-project batch advances that same count.

class _Sink:
    def __init__(self, job_id: str, label: str, path: Optional[Path],
                 clock: Optional[Callable[[], float]]):
        self.file = ProgressFile(job_id, unit="", label=label, clock=clock, path=path)
        self.unit: Optional[str] = None
        self.done = 0
        self.total: Optional[int] = None

    def write(self, *, force: bool = False) -> None:
        if self.unit is None:
            return
        self.file.unit = self.unit
        due = force or (self.total is not None and self.done >= self.total)
        self.file.update(self.done, self.total, force=due)


_SINK: ContextVar[Optional[_Sink]] = ContextVar("okuro_job_progress", default=None)


@contextmanager
def bind(job_id: str, *, label: str = "", path: Optional[Path] = None,
         clock: Optional[Callable[[], float]] = None):
    """Inside a job unit: give claim / advance a progress file to write.
    The last state is written on the way out (the throttle may have held it)."""
    if not job_id or job_id == "local":
        yield None
        return
    sink = _Sink(job_id, label, path, clock)
    token = _SINK.set(sink)
    try:
        yield sink
    finally:
        _SINK.reset(token)
        sink.write(force=True)


def claim(unit: str, total: Optional[int] = None) -> bool:
    """Own the bound job's progress, counting ``unit`` (members, units,
    items, queries, steps). True only for the first claim of the run; False
    with no sink bound (inline call) or when someone already owns it."""
    sink = _SINK.get()
    if sink is None or sink.unit is not None:
        return False
    sink.unit, sink.done = unit, 0
    sink.total = int(total) if total is not None else None
    sink.write(force=True)
    return True


def at(unit: str, done: int) -> None:
    """Set the owner's count to ``done`` — only when the owner counts ``unit``."""
    sink = _SINK.get()
    if sink is None or sink.unit != unit:
        return
    sink.done = int(done)
    sink.write()


def advance(unit: str, n: int = 1, *, total: Optional[int] = None) -> None:
    """Move the owner's count by ``n`` — only when the owner counts ``unit``."""
    sink = _SINK.get()
    if sink is None or sink.unit != unit:
        return
    sink.done += int(n)
    if total is not None:
        sink.total = int(total)
    sink.write()


__all__ = ["ProgressFile", "ROW_EVERY_S", "ROW_STEP", "ROW_STEP_UNKNOWN_BYTES", "WRITE_EVERY_S",
           "advance", "at", "bind", "claim", "progress_path", "read", "read_file", "row_due", "steady",
           "write"]
