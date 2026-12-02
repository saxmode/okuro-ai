# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One NVML session per process — every GPU question is answered on the
#          driver handle this process already holds, never by a new nvidia-smi.
# index:
#   imports · constants
#   class Device / class Reading   (what a GPU is · what it does right now)
#   def set_binding                (test seam: the NVML module, or None = no NVML)
#   def devices                    (static facts, read once per session)
#   def memory                     (VRAM per GPU — the broker's admission read)
#   def readings                   (VRAM + load + temperature + power per GPU)
#   def fill_unknown               (used_known: a use the driver cannot report is marked)
#   def processes                  (every VRAM holder per GPU: compute AND graphics)
#   def utilization                (compute load per process over the last window)
#   def reset                      (close the session; the next question reopens it)
# AGENT_HEADER_END -->
"""One NVML session per process.

Why (measured 2026-11-15 on the reference host): okuro asked the GPU driver by
starting ``nvidia-smi`` once per question — the broker's free-VRAM read alone up
to 7.5 times a second while jobs queued. Every one re-initialises NVML for every
GPU (32-64 ms, up to 512 ms) and holds the driver meanwhile; the desktop
compositor's own driver calls ran over 4 ms 4.3x more often while one was
running. Here the session opens once per process and each question is one call
on a handle that is already open.

Contract:

- ``None`` means "NVML cannot answer in this process" (no binding, no driver, a
  lost GPU). Every caller then takes its ``nvidia-smi`` path, so a host without
  NVML behaves exactly as before.
- A driver error closes the session; the next question after :data:`RETRY_S`
  opens it again (driver reload, GPU reset).
- ``max_age_s`` lets polling readers (side panel, status pages, outside tools)
  share one reading. Admission (the broker) asks with the default ``0``: fresh.
- Indices are NVML's, the same numbering ``nvidia-smi`` prints.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Optional

logger = logging.getLogger("okuro.system.nvml")

#: after a failed open or a driver error, NVML is not asked again for this long (s)
RETRY_S = 30.0
_MIB = 1024 * 1024
_UNSET = object()


@dataclass(frozen=True)
class Device:
    """What a GPU is — fixed for the life of a session."""
    index: int
    uuid: str
    name: str
    bus_id: str                      # "0000:01:00.0", the form /sys uses
    total_mib: int
    compute_cap: Optional[str]       # "8.9"

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Reading:
    """What a GPU does right now."""
    index: int
    name: str
    total_mib: int
    used_mib: int
    free_mib: int
    util_pct: Optional[int]
    temperature_c: Optional[int]
    power_w: Optional[float]
    power_limit_w: Optional[float]

    def as_dict(self) -> dict:
        return asdict(self)


_lock = threading.RLock()
_nv_state: dict[str, Any] = {"nv": _UNSET, "handles": None, "devices": None,
                          "failed_at": None, "cache": {}}
#: the clock the cache and the retry wait read (a seam: tests replace it here)
_clock = time.monotonic


def _forget_in_child() -> None:
    """A forked child must not use the parent's handles: it opens its own."""
    _nv_state.update(handles=None, devices=None, failed_at=None, cache={})


# POSIX only: Windows has no fork and no os.register_at_fork, and an
# unguarded call here kills every importer (the orchestrator and the
# onboarding wizard) at import — measured on Windows 11, 3.3.0 RC.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_child)


def set_binding(nv: Any) -> Any:
    """Use ``nv`` as the NVML module (``None`` = this process has no NVML).

    The test seam: the suite installs ``None`` for every test, so no test
    touches the real driver unless it installs a fake. Returns the previous
    binding, to restore it."""
    with _lock:
        before = _nv_state["nv"]
        _close()
        _nv_state.update(nv=nv, failed_at=None, cache={})
        return before


def reset() -> None:
    """Close the session; the next question opens it again."""
    with _lock:
        _close()
        _nv_state.update(failed_at=None, cache={})


def _binding() -> Any:
    nv = _nv_state["nv"]
    if nv is _UNSET:
        try:
            import pynvml as nv  # nvidia-ml-py: NVIDIA's own ctypes binding
        except ImportError:
            nv = None
        _nv_state["nv"] = nv
    return nv


def _close() -> None:
    nv = _nv_state["nv"]
    if _nv_state["handles"] is not None and nv not in (None, _UNSET):
        try:
            nv.nvmlShutdown()
        except Exception:  # noqa: BLE001 — closing a broken session must not raise
            pass
    _nv_state.update(handles=None, devices=None)


def _fail(exc: BaseException) -> None:
    logger.warning("NVML session closed after a driver error: %s — nvidia-smi answers "
                   "for the next %.0f s", exc, RETRY_S)
    _close()
    _nv_state.update(failed_at=_clock(), cache={})


def _text(value: Any) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _bus_id(raw: Any) -> str:
    """NVML's ``00000000:01:00.0`` → ``0000:01:00.0`` (the /sys form)."""
    bdf = _text(raw).strip().lower()
    if bdf.startswith("00000000:"):
        bdf = "0000:" + bdf.split(":", 1)[1]
    return bdf


def _soft(nv: Any, exc: BaseException) -> bool:
    """An answer this card cannot give (not supported, no data, no
    permission, a function this driver lacks) — the session stays good."""
    codes = {getattr(nv, n, None) for n in (
        "NVML_ERROR_NOT_SUPPORTED", "NVML_ERROR_NO_PERMISSION", "NVML_ERROR_NOT_FOUND",
        "NVML_ERROR_NO_DATA", "NVML_ERROR_FUNCTION_NOT_FOUND",
        "NVML_ERROR_ARGUMENT_VERSION_MISMATCH")}
    codes.discard(None)
    return getattr(exc, "value", None) in codes


def _optional(nv: Any, fn, *args):
    """``fn(*args)``, or None when the card cannot answer it."""
    try:
        return fn(*args)
    except Exception as exc:  # noqa: BLE001 — NVMLError carries .value
        if _soft(nv, exc):
            return None
        raise


def _open() -> Optional[list]:
    """The open handles by index, opening the session when needed; None when
    NVML cannot answer (no binding, no driver, inside the retry wait)."""
    if _nv_state["handles"] is not None:
        return _nv_state["handles"]
    nv = _binding()
    if nv is None:
        return None
    failed = _nv_state["failed_at"]
    if failed is not None and _clock() - failed < RETRY_S:
        return None
    try:
        nv.nvmlInit()
    except Exception as exc:  # noqa: BLE001 — no library / no driver: not this process
        logger.debug("NVML not available: %s", exc)
        _nv_state["failed_at"] = _clock()
        return None
    try:
        handles = [nv.nvmlDeviceGetHandleByIndex(i) for i in range(int(nv.nvmlDeviceGetCount()))]
        devices = [_device(nv, i, h) for i, h in enumerate(handles)]
    except Exception as exc:  # noqa: BLE001
        _nv_state["handles"] = []          # so _close shuts the half-open session
        _fail(exc)
        return None
    _nv_state.update(handles=handles, devices=devices, failed_at=None)
    return handles


def _device(nv: Any, index: int, h: Any) -> Device:
    cc = _optional(nv, nv.nvmlDeviceGetCudaComputeCapability, h)
    return Device(
        index=index,
        uuid=_text(nv.nvmlDeviceGetUUID(h)),
        name=_text(nv.nvmlDeviceGetName(h)),
        bus_id=_bus_id(nv.nvmlDeviceGetPciInfo(h).busId),
        total_mib=_mib(nv.nvmlDeviceGetMemoryInfo(h).total),
        compute_cap=f"{cc[0]}.{cc[1]}" if cc else None,
    )


def _mib(nbytes: int) -> int:
    """Bytes → MiB rounded UP, as nvidia-smi prints them (measured 2026-11-15:
    8998.188 MiB free printed as 8999)."""
    return int(-(-int(nbytes) // _MIB))


def _memory(nv: Any, h: Any) -> tuple[int, int, int]:
    """``(total, used, free)`` MiB as nvidia-smi prints them: v2 keeps the
    driver's reserved memory out of ``used``; v1 (older drivers) cannot."""
    info = None
    if hasattr(nv, "nvmlMemory_v2"):
        info = _optional(nv, nv.nvmlDeviceGetMemoryInfo, h, nv.nvmlMemory_v2)
    if info is None:
        info = nv.nvmlDeviceGetMemoryInfo(h)
    return _mib(info.total), _mib(info.used), _mib(info.free)


def _cached(key: str, max_age_s: float):
    hit = _nv_state["cache"].get(key)
    if max_age_s > 0 and hit is not None and _clock() - hit[0] <= max_age_s:
        return hit[1]
    return None


def _ask(key: str, max_age_s: float, read):
    """One locked question: the cached answer if young enough, else ``read(nv,
    handles)`` — None (and the session closed) on a driver error."""
    with _lock:
        hit = _cached(key, max_age_s)
        if hit is not None:
            return hit
        handles = _open()
        if handles is None:
            return None
        nv = _nv_state["nv"]
        try:
            value = read(nv, handles)
        except Exception as exc:  # noqa: BLE001 — a lost GPU, a reloaded driver
            _fail(exc)
            return None
        _nv_state["cache"][key] = (_clock(), value)
        return value


def devices() -> Optional[list[Device]]:
    """Every GPU's fixed facts — no driver call once the session is open."""
    with _lock:
        return list(_nv_state["devices"]) if _open() is not None else None


def memory(max_age_s: float = 0.0) -> Optional[dict[int, tuple[int, int, int]]]:
    """``{index: (total, used, free)}`` MiB per GPU — one call per GPU."""
    def read(nv, handles):
        return {i: _memory(nv, h) for i, h in enumerate(handles)}
    return _ask("memory", max_age_s, read)


def readings(max_age_s: float = 0.0) -> Optional[list[Reading]]:
    """VRAM, load, temperature and power per GPU. A field the card cannot
    report is None."""
    def read(nv, handles):
        out = []
        for i, h in enumerate(handles):
            total, used, free = _memory(nv, h)
            util = _optional(nv, nv.nvmlDeviceGetUtilizationRates, h)
            temp = _optional(nv, nv.nvmlDeviceGetTemperature, h, nv.NVML_TEMPERATURE_GPU)
            power = _optional(nv, nv.nvmlDeviceGetPowerUsage, h)
            limit = _optional(nv, nv.nvmlDeviceGetEnforcedPowerLimit, h)
            out.append(Reading(
                index=i, name=_nv_state["devices"][i].name,
                total_mib=total, used_mib=used, free_mib=free,
                util_pct=int(util.gpu) if util is not None else None,
                temperature_c=int(temp) if temp is not None else None,
                power_w=round(power / 1000, 1) if power is not None else None,
                power_limit_w=round(limit / 1000, 1) if limit is not None else None,
            ))
        return out
    got = _ask("readings", max_age_s, read)
    return list(got) if got is not None else None


def _process_name(nv: Any, pid: int) -> str:
    try:
        return _text(nv.nvmlSystemGetProcessName(pid))
    except Exception:  # noqa: BLE001 — a process that just ended still holds a row
        return ""


def fill_unknown(rows: list[dict]) -> list[dict]:
    """Give every holder row ``used_known`` (slotline WP E2, p0 S2-20).

    ``used_known`` False: the driver cannot report this process's VRAM (NVML
    ``NVML_VALUE_NOT_AVAILABLE`` — always under Windows WDDM, per NVML's own
    header — or nvidia-smi ``N/A``). ``used_mb`` stays a number — 0 there,
    what it read before E2 — so every ``or 0`` reader behaves as it did; a
    reader that must not take unknown for empty (admission, the guard)
    checks ``used_known``. A row a producer marked ``used_mb`` None is set to
    0 + unknown here. Rows are changed in place; returns them."""
    for r in rows:
        known = r.get("used_mb") is not None and r.get("used_known", True) is not False
        if r.get("used_mb") is None:
            r["used_mb"] = 0
        r["used_known"] = known
    return rows


def processes(max_age_s: float = 0.0) -> Optional[dict[int, list[dict]]]:
    """``{index: [{pid, name, used_mb, used_known, type}]}`` — every process
    holding VRAM, compute (``C``), graphics (``G``: the desktop) or both
    (``C+G``), the rows ``nvidia-smi -q -d PIDS`` lists. A GPU with no holder
    maps to ``[]``. A use NVML cannot report: ``used_known`` False
    (:func:`fill_unknown`). No subprocess here, ever: when NVML cannot
    answer at all this returns None and the caller decides."""
    def read(nv, handles):
        out: dict[int, list[dict]] = {}
        for i, h in enumerate(handles):
            rows: dict[int, dict] = {}
            for kind, fn in (("C", nv.nvmlDeviceGetComputeRunningProcesses),
                             ("G", nv.nvmlDeviceGetGraphicsRunningProcesses)):
                for p in _optional(nv, fn, h) or []:
                    used = getattr(p, "usedGpuMemory", None)
                    mb = _mib(used) if isinstance(used, int) else None
                    row = rows.get(p.pid)
                    if row is None:
                        rows[p.pid] = {"pid": int(p.pid), "name": "", "used_mb": mb, "type": kind}
                    else:
                        # one process, two lists: the use either list can report
                        row["type"] = "C+G"
                        if mb is not None:
                            row["used_mb"] = mb if row["used_mb"] is None else max(row["used_mb"], mb)
            fill_unknown(list(rows.values()))
            for row in rows.values():
                row["name"] = _process_name(nv, row["pid"])
            out[i] = list(rows.values())
        return out
    got = _ask("processes", max_age_s, read)
    return {g: [dict(r) for r in rows] for g, rows in got.items()} if got is not None else None


def utilization(window_s: float = 1.0) -> Optional[dict[int, dict[int, int]]]:
    """``{index: {pid: sm %}}`` over the last ``window_s`` — what ``nvidia-smi
    pmon -c 1 -s u`` printed: every holder is listed, 0 when it ran no compute
    in the window. A GPU whose card cannot sample is left out (unknown, never 0)."""
    holders = processes()
    if holders is None:
        return None

    def read(nv, handles):
        since_us = int((time.time() - window_s) * 1_000_000)
        out: dict[int, dict[int, int]] = {}
        not_found = getattr(nv, "NVML_ERROR_NOT_FOUND", None)
        for i, h in enumerate(handles):
            row = {int(p["pid"]): 0 for p in holders.get(i, [])}
            try:
                samples = nv.nvmlDeviceGetProcessUtilization(h, since_us)
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "value", None) == not_found:
                    samples = []        # no sample in the window: nothing computed
                elif _soft(nv, exc):
                    continue            # this card cannot sample: unknown
                else:
                    raise
            for s in samples or []:
                pid = int(s.pid)
                row[pid] = max(row.get(pid, 0), int(s.smUtil))
            out[i] = row
        return out
    return _ask("utilization", 0.0, read)


__all__ = ["Device", "Reading", "RETRY_S", "devices", "fill_unknown", "memory", "processes",
           "readings", "reset", "set_binding", "utilization"]
