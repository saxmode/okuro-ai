# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: R1 for okuro's own in-process GPU loads (slotline step 3a) — a model
#          that okuro code puts onto a GPU INSIDE its own process (the embed
#          service, the embed client's in-process fallback, cortex rerank) asks
#          the GPU owner for room BEFORE the load: a RESIDENT lease held by this
#          process (it lives as long as the process, R8; it stays in the cap,
#          review C1), sized by the model's measured
#          profile (R3). No grant within the caller's wait = the load runs on the
#          CPU. Nothing is booked after the fact any more (StandingLeases removed).
# index:
#   def visible_gpu   (this process's CUDA ordinal -> the global card index)
#   def hold          (acquire before the load; one lease per subject per process)
#   def ready / release
#   def device_for    (("cuda", lease) or ("cpu", None) — the one call a loader makes)
# AGENT_HEADER_END -->
"""Every GPU load in an okuro process asks first.

Measured 2026-11-17 09:30 (step 2a open item 1): okuro-daemon
(``CUDA_VISIBLE_DEVICES=1``) put 3.8 GB on gpu1 with no lease — the embed
client's in-process fallback builds its model with no device, so
sentence-transformers picks CUDA — and the GPU owner's StandingLeases adopted
it a minute later. Two deciders again, one of them after the fact.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Optional

log = logging.getLogger("okuro.inference.gpu_hold")

#: A loader that is not told otherwise waits this long for a grant, then
#: runs on the CPU (its caller's own deadline — the broker refuses nobody).
DEFAULT_WAIT_S = 30.0

_held: dict[str, str] = {}
_lock = threading.Lock()


def visible_gpu(local: int = 0) -> Optional[int]:
    """The global card index (nvidia-smi / NVML) of this process's CUDA
    ordinal ``local``: the ``local``-th entry of ``CUDA_VISIBLE_DEVICES``
    when it lists indexes, ``local`` itself when it is unset, None when it
    is empty, too short or lists UUIDs (unknown — no GPU load)."""
    cvd = os.environ.get("CUDA_VISIBLE_DEVICES")
    if cvd is None:
        return int(local)
    entries = [e.strip() for e in cvd.split(",") if e.strip()]
    if int(local) >= len(entries):
        return None
    try:
        return int(entries[int(local)])
    except ValueError:
        return None


def _broker():
    from okuro.inference.broker import Broker

    return Broker()


def hold(subject: str, *, estimate_gb: float, caller: str, wait_s: float = DEFAULT_WAIT_S,
         local: int = 0, legacy: tuple = ()) -> Optional[str]:
    """Ask the GPU owner for room for ``subject`` on this process's card
    BEFORE it is loaded: booked at its measured profile there (R3), else
    ``estimate_gb`` (or a larger earlier sample). The lease belongs to this
    process (``holder_pid``) and lives as long as it does. Returns the lease
    id, or None — no card known, no grant within ``wait_s``, no answer."""
    with _lock:
        known = _held.get(subject)
    if known:
        try:
            ln = _broker().get_lease(known)
        except Exception:  # noqa: BLE001 — unreadable: ask again
            ln = None
        if ln is not None and ln.state == "active":
            return known
        with _lock:
            _held.pop(subject, None)          # it ended (evicted, released): ask again
    gpu = visible_gpu(local)
    if gpu is None:
        return None
    from okuro.inference.broker import INTERACTIVE, RESIDENT, BrokerRejection

    try:
        b = _broker()
        opts = [{gpu: float(estimate_gb)}]
        if hasattr(b, "size_options"):
            opts = b.size_options(subject, opts, legacy=legacy, estimate_basis="estimated")[0]
        # RESIDENT (review C1): held for this process's lifetime, released on
        # no one's request — never evicted, and it stays in every cap (_reach)
        lease = b.acquire(subject, opts, caller=caller, priority=INTERACTIVE, loading=True,
                          holder_pid=os.getpid(), timeout_s=float(wait_s), profile=subject,
                          tier=RESIDENT, evictable=False)
    except BrokerRejection as exc:
        log.warning("%s: no GPU room on gpu%s within %.0f s — loads on the CPU (%s)", subject, gpu,
                    float(wait_s), exc)
        return None
    except Exception as exc:  # noqa: BLE001 — no owner answer: never a GPU load unasked
        log.warning("%s: the GPU owner could not be asked (%s) — loads on the CPU", subject, exc)
        return None
    with _lock:
        _held[subject] = lease.lease_id
    log.info("%s: lease %s on gpu%s (%.1f GB) granted before the load", subject, lease.lease_id,
             gpu, float(lease.vram_gb))
    return lease.lease_id


def ready(lease_id: Optional[str]) -> None:
    """The model is loaded: the lease leaves its loading phase."""
    if not lease_id:
        return
    try:
        _broker().mark_ready(lease_id)
    except Exception:  # noqa: BLE001 — a lease already ready stays ready
        log.debug("lease %s not marked ready", lease_id, exc_info=True)


def release(subject: str) -> None:
    """The model left the card (unloaded, or its load failed)."""
    with _lock:
        lease_id = _held.pop(subject, None)
    if lease_id:
        try:
            _broker().release(lease_id)
        except Exception:  # noqa: BLE001 — the holder reaper ends it with the process
            log.debug("lease %s not released", lease_id, exc_info=True)


def device_for(subject: str, *, estimate_gb: float, caller: str,
               wait_s: float = DEFAULT_WAIT_S, cuda: Optional[bool] = None,
               legacy: tuple = ()) -> tuple[str, Optional[str]]:
    """The device a loader of ``subject`` may use NOW: ``("cuda", lease)``
    when CUDA is there and the GPU owner granted room before the load,
    ``("cpu", None)`` otherwise. ``cuda`` — whether CUDA is available
    (default: torch says)."""
    if cuda is None:
        try:
            import torch

            cuda = bool(torch.cuda.is_available())
        except Exception:  # noqa: BLE001 — no torch / no driver: the CPU
            cuda = False
    if not cuda:
        return "cpu", None
    lease = hold(subject, estimate_gb=estimate_gb, caller=caller, wait_s=wait_s, legacy=legacy)
    return ("cuda", lease) if lease else ("cpu", None)


__all__ = ["DEFAULT_WAIT_S", "device_for", "hold", "ready", "release", "visible_gpu"]
