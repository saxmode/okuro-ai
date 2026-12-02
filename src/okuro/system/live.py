# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One cheap reading of the machine — CPU %, RAM %, per GPU load + VRAM % — for the side panel's live strip.
# index: imports | def cpu_busy_pct | def parse_gpu_query | def live_reading
# AGENT_HEADER_END -->
"""One cheap reading of the machine, for the side panel's live strip.

The side panel's SYSTEM rows run like its agent meter — a column every 150 ms
(owner, 2026-11-08: *"the response time or the painting time isn't similar to
the agentic bar"*). The two endpoints they read before cannot feed that:
``/api/host`` sleeps 0.1 s twice inside psutil and ``/api/gpu`` parses
``nvidia-smi -q -x``, measured at 0.4–2.4 s per request under load. This
reading is what a strip needs and nothing more:

- CPU busy %, from ``cpu_times`` against the previous reading — no sleep. Kept
  in this module rather than ``psutil.cpu_percent(None)``, whose baseline is
  per THREAD and so would mean something different on every worker thread.
- RAM %, as ``used / total`` (the same denominator ``get_host_status`` uses).
- Per GPU: load % and VRAM %, from this process's NVML session
  (okuro.system.nvml), else one light ``nvidia-smi --query-gpu``.
  No NVIDIA card or driver: an empty list, never an error.

Cached for ``MAX_AGE_S``: several tabs polling at once cost one sample.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from typing import Optional

import psutil

from okuro.system import nvml

#: a reading younger than this is served again instead of taken again (s)
MAX_AGE_S = 0.5
GPU_QUERY = ["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"]

_lock = threading.Lock()
_cached: dict = {"at": 0.0, "reading": None}
_last_cpu: dict = {"times": None}
#: the clock the cache reads (a seam: tests replace it here, never time.time itself)
_now = time.time


def cpu_busy_pct(t1, t2) -> Optional[float]:
    """Busy share of the CPU between two ``psutil.cpu_times()`` readings, as
    psutil computes it: guest time is already inside user time on Linux, and
    idle + iowait is not busy. None when no time passed."""
    def split(t):
        total = sum(t)
        total -= getattr(t, "guest", 0.0) + getattr(t, "guest_nice", 0.0)
        idle = getattr(t, "idle", 0.0) + getattr(t, "iowait", 0.0)
        return total, total - idle

    total1, busy1 = split(t1)
    total2, busy2 = split(t2)
    span = total2 - total1
    if span <= 0:
        return None
    return round(max(0.0, min(100.0, (busy2 - busy1) / span * 100)), 1)


def parse_gpu_query(text: str) -> list[dict]:
    """``index, util %, used MiB, total MiB`` lines -> rows; a line that does
    not parse is skipped (``[N/A]`` on a card that cannot report)."""
    rows: list[dict] = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 4:
            continue
        try:
            i, util, used, total = int(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
        except ValueError:
            continue
        rows.append({"id": i, "util_pct": util,
                     "vram_pct": round(used / total * 100, 1) if total > 0 else None})
    return rows


def _gpus() -> list[dict]:
    mem = nvml.readings()
    if mem is not None:
        # the same rows parse_gpu_query builds; a card that cannot report its
        # load is skipped there ("[N/A]"), so it is skipped here
        return [{"id": r.index, "util_pct": float(r.util_pct),
                 "vram_pct": round(r.used_mib / r.total_mib * 100, 1) if r.total_mib > 0 else None}
                for r in mem if r.util_pct is not None]
    if not shutil.which(GPU_QUERY[0]):
        return []
    try:
        proc = subprocess.run(GPU_QUERY, capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_gpu_query(proc.stdout) if proc.returncode == 0 else []


def live_reading() -> dict:
    """``{at, cpu_pct, ram_pct, gpus: [{id, util_pct, vram_pct}]}``. The first
    reading after start has no CPU baseline, so its ``cpu_pct`` is None."""
    now = _now()
    with _lock:
        if _cached["reading"] is not None and now - _cached["at"] < MAX_AGE_S:
            return _cached["reading"]
        times = psutil.cpu_times()
        cpu = cpu_busy_pct(_last_cpu["times"], times) if _last_cpu["times"] is not None else None
        _last_cpu["times"] = times
        vm = psutil.virtual_memory()
        reading = {
            "at": now,
            "cpu_pct": cpu,
            "ram_pct": round(vm.used / vm.total * 100, 1) if vm.total else None,
            "gpus": _gpus(),
        }
        _cached.update(at=now, reading=reading)
        return reading


__all__ = ["GPU_QUERY", "MAX_AGE_S", "cpu_busy_pct", "live_reading", "parse_gpu_query"]
