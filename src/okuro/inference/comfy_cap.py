# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Slotline step 3b (design rule R10, owner decision OD19') — okuro's
#          side of the ComfyUI hard cap, a pure GUARD. With the switch ON the
#          GPU owner tells each okuro ComfyUI, through the okuro_cap custom
#          node (inference/comfy_node/okuro_cap), the PyTorch byte limit for its
#          LIVE booking — right after a job is admitted and before the door
#          relays its prompt, and in every housekeeping pass (a job ended, a
#          restart). The broker books exactly as without it (hotfix-2):
#          ComfyUI's planner cannot see the cap, so a booking below a job's
#          need would only fail it (review B1). A runaway fails ITSELF at its
#          booking instead of eating a neighbour's room. With the switch OFF
#          (or a runtime that cannot be held) the owner CLEARS any cap a
#          ComfyUI reports, each pass (review B2). A cap OOM is read from
#          ComfyUI's own error, whatever the caller's switch says (review B3).
#          The switch ``gpu.slotline.comfy_cap`` (default OFF) is read once,
#          at the owner's start (OD22).
# AGENT_HEADER_END -->
"""ComfyUI hard cap — okuro side.

Measured on this host (lease a21350099a56, 2026-11-17, torch 2.14.1+cu130):
``torch.cuda.set_per_process_memory_fraction`` is enforced (an allocation
past it raises ``torch.OutOfMemoryError``; the process lives) and resizable
at runtime, also from another thread. Lowering it frees nothing. The native
allocator bounds RESERVED bytes (NVML = cap + context); cudaMallocAsync only
live bytes (its pool kept 3074 MiB under a 1024 MiB cap), so only the native
allocator is a guard. The CUDA context (~0.5 GiB) and non-PyTorch memory sit
outside the cap and inside the booking: limit = booking − that overhead.

ComfyUI's planner never sees the cap (it plans from cudaMemGetInfo): a job
whose plan is larger than its cap fails at the cap instead of offloading. So
the cap only GUARDS the booking okuro would give anyway — never a lower one
(review B1: a booking below a measured need only wastes a run).
``--disable-smart-memory`` keeps other jobs' models from riding along; a job
that still grows past its booking fails with PyTorch's cap error, which the
Make side reads as ``cap_exceeded`` (comfy._await_owned, :func:`is_cap_oom`);
its next admission books the card's reach (Broker._cap_retry).
"""

from __future__ import annotations

import json
import logging
import shutil
import statistics
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.comfy_cap")

#: the owner's switch (config ``gpu.slotline.comfy_cap``), default OFF
FLAG_KEY = "gpu.slotline.comfy_cap"
#: the node's directory under a ComfyUI home's custom_nodes
NODE_DIR = "okuro_cap"
#: the node contract this okuro speaks (okuro_cap.VERSION)
NODE_VERSION = 1
ROUTE = "/okuro/cap"
GIB = float(1024 ** 3)
#: a ComfyUI process's bytes outside PyTorch's allocator (CUDA context,
#: kernels) until measured on it; measured floor of a bare context
#: (0.48–0.53 GiB, 2026-11-17) and a sane ceiling for a measurement
DEFAULT_OVERHEAD_GB = 1.0
MIN_OVERHEAD_GB = 0.5
MAX_OVERHEAD_GB = 3.0
#: how many idle overhead measurements are kept (their median is used)
OVERHEAD_SAMPLES = 5
#: ComfyUI's legacy planner loads weights up to cudaMemGetInfo free − what it
#: holds back for the run's own activations (max(0.8 GiB, its estimate) +
#: --reserve-vram: model_management.py:890, :943-948, sampler_helpers.py:
#: 198-200), and sampling then USES that held-back part — so a run peaks at
#: about free − reserve (review, B1's class at the reach; I, from the code).
#: A job booked AT the card's reach has the broker's headroom unbooked
#: beside it, free ≈ booking + headroom, and its cap is booking − context:
#: it fits only with reserve ≥ headroom + a margin (the context, a little
#: booked-but-unused slack). Probe: booked 20.46, cap 19.96, free 22.05 →
#: reserve 2.5 peaks at 19.55; 1.7 at 20.35 (an OOM).
RESERVE_MARGIN_GB = 0.5
#: a node that is missing or does not answer is asked again after this
MISSING_RETRY_S = 300.0
CALL_TIMEOUT_S = 2.0
#: the prompt / job outcome of a run that ended on a ComfyUI OOM
CAP_EXCEEDED = "cap_exceeded"

#: the live config's switch, read once per process (OD22: a flag takes effect
#: at that service's next restart, never mid-run)
_FLAG_AT_START: dict[str, bool] = {}


def enabled(conv: Optional[dict] = None) -> bool:
    """``gpu.slotline.comfy_cap`` (default OFF). From the live config
    (``conv`` None) it is read once per process — the GPU owner reads it at
    its start (GpuService.enable_runtimes); no other process needs it (the
    Make side reads a cap OOM from ComfyUI's own error). An explicit
    ``conv`` is read as given."""
    from okuro.inference.gpu_governor import _conv

    if conv is not None:
        return bool(_conv(FLAG_KEY, False, conv))
    if "on" not in _FLAG_AT_START:
        try:
            _FLAG_AT_START["on"] = bool(_conv(FLAG_KEY, False, None))
        except Exception:  # noqa: BLE001 — an unreadable config: the switch stays off
            log.debug("comfy cap switch unreadable: off", exc_info=True)
            _FLAG_AT_START["on"] = False
    return _FLAG_AT_START["on"]


# ---- the node --------------------------------------------------------------------

def node_source() -> Path:
    """The node's source directory in this okuro package."""
    return Path(__file__).resolve().parent / "comfy_node" / NODE_DIR


def install_node(home, *, remove: bool = False) -> dict:
    """Copy the okuro_cap node into ``home``/custom_nodes (idempotent: an
    identical copy is left alone, a different one replaced); ``remove``
    deletes okuro's copy. Writes only ``custom_nodes/okuro_cap`` — the owner
    runs it (``okuro comfy cap-node``); a running ComfyUI loads it at its
    next start."""
    home = Path(home).expanduser()
    nodes = home / "custom_nodes"
    if not nodes.is_dir():
        raise FileNotFoundError(f"{home} has no custom_nodes directory: not a ComfyUI home")
    dst = nodes / NODE_DIR
    if remove:
        existed = dst.exists()
        if existed:
            shutil.rmtree(dst)
        return {"home": str(home), "node": str(dst), "action": "removed" if existed else "absent"}
    src = node_source()
    files = sorted(p.relative_to(src) for p in src.rglob("*.py"))
    same = dst.is_dir() and all((dst / f).is_file() and (dst / f).read_bytes() == (src / f).read_bytes()
                                for f in files) and \
        sorted(p.relative_to(dst) for p in dst.rglob("*.py")) == files
    if same:
        return {"home": str(home), "node": str(dst), "action": "unchanged", "version": NODE_VERSION}
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for f in files:
        (dst / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / f, dst / f)
    return {"home": str(home), "node": str(dst), "action": "installed", "version": NODE_VERSION}


def required_reserve_gb(headroom_gb: float) -> float:
    """The ``--reserve-vram`` (GiB) a capped ComfyUI needs so a run booked at
    the card's reach peaks within its cap: the broker's headroom +
    :data:`RESERVE_MARGIN_GB` (2.5 at headroom 2.0)."""
    return round(max(0.0, float(headroom_gb)) + RESERVE_MARGIN_GB, 2)


def capable(facts: Optional[dict], *, reserve_gb: Optional[float] = None) -> tuple[bool, str]:
    """Can this ComfyUI be held to a booking? ``(True, "")`` or ``(False, why)``.
    The native allocator (cudaMallocAsync bounds live bytes only), dynamic
    VRAM off (its weights bypass the allocator), smart memory off (other
    jobs' models would ride along past the cap), the node's contract, and —
    ``reserve_gb`` given — a planning reserve of at least that much (OD19′'s
    planning reserve, :func:`required_reserve_gb`): else a job booked at the
    card's reach plans past its cap and fails where it runs today."""
    if not isinstance(facts, dict):
        return False, "no answer from the okuro_cap node"
    if int(facts.get("version") or 0) != NODE_VERSION:
        return False, f"okuro_cap node version {facts.get('version')!r}, okuro speaks {NODE_VERSION}"
    if facts.get("error") or not facts.get("total_bytes"):
        return False, f"no CUDA device in the runtime: {facts.get('error')}"
    if facts.get("allocator") != "native":
        return False, (f"allocator {facts.get('allocator')!r}: only the native allocator bounds "
                       "reserved memory (--disable-cuda-malloc)")
    if facts.get("dynamic_vram") is not False:
        return False, "dynamic VRAM is on or unknown (--disable-dynamic-vram)"
    if facts.get("smart_memory") is not False:
        return False, "smart memory is on or unknown (--disable-smart-memory)"
    if reserve_gb is not None:
        have = facts.get("reserve_vram_gb")
        if have is None or float(have) + 1e-6 < float(reserve_gb):
            return False, (f"planning reserve {have} GiB < {reserve_gb} GiB needed "
                           f"(--reserve-vram {reserve_gb}): a run booked at the card's reach "
                           "would peak past its cap")
    return True, ""


def limit_bytes(booking_gb: float, overhead_gb: float) -> int:
    """PyTorch's byte limit for a booking: the booking less the process's
    non-PyTorch overhead (never below 0)."""
    return max(0, int((float(booking_gb) - float(overhead_gb)) * GIB))


# ---- one runtime's cap -------------------------------------------------------------

@dataclass(frozen=True)
class Ack:
    """The cap a node confirmed: for ``booking_gb``, ``limit`` bytes, in the
    process ``token``, last confirmed at ``at`` (okuro's clock)."""
    token: str
    booking_gb: float
    limit: int
    at: float


class CapState:
    """What okuro knows about one runtime's cap (``ack`` is replaced, never
    mutated: a status read takes no lock)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.facts: Optional[dict] = None
        self.ack: Optional[Ack] = None
        self.why = "never asked"
        self.retry_at = 0.0
        self._oh_token: Optional[str] = None
        self._oh: list[float] = []

    def overhead_gb(self, token: Optional[str]) -> float:
        """The process's non-PyTorch GB: the median of its idle measurements,
        else :data:`DEFAULT_OVERHEAD_GB`."""
        if token != self._oh_token or not self._oh:
            return DEFAULT_OVERHEAD_GB
        return min(MAX_OVERHEAD_GB, max(MIN_OVERHEAD_GB, statistics.median(self._oh)))

    def learn_overhead(self, facts: dict, measured_gb: Optional[float], *, idle: bool) -> None:
        """One measurement while the runtime runs no job: its card use (NVML,
        the last holder read) less PyTorch's reserved bytes. A new process
        (token) starts over."""
        token = facts.get("token")
        if token != self._oh_token:
            self._oh_token, self._oh = token, []
        if not idle or measured_gb is None or facts.get("reserved_bytes") is None:
            return
        oh = float(measured_gb) - float(facts["reserved_bytes"]) / GIB
        if MIN_OVERHEAD_GB * 0.5 <= oh <= MAX_OVERHEAD_GB * 2:
            self._oh = (self._oh + [oh])[-OVERHEAD_SAMPLES:]

    def status(self) -> dict:
        ack = self.ack
        return {"acknowledged": None if ack is None else
                {"booking_gb": round(ack.booking_gb, 3), "limit_gb": round(ack.limit / GIB, 3),
                 "at": ack.at}, "why": self.why,
                "allocator": (self.facts or {}).get("allocator"),
                "dynamic_vram": (self.facts or {}).get("dynamic_vram"),
                "smart_memory": (self.facts or {}).get("smart_memory")}


def http_call(method: str, url: str, body: Optional[dict] = None,
              timeout: float = CALL_TIMEOUT_S) -> tuple[int, Optional[dict]]:
    """``(status, JSON body)`` of one call on the runtime's own port; status 0
    when it did not answer."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310 — loopback
            return int(resp.status), json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), json.loads(exc.read() or b"null")
        except Exception:  # noqa: BLE001
            return int(exc.code), None
    except Exception:  # noqa: BLE001 — not answering
        return 0, None


def _clear_stale(rt, st: CapState, url: str, facts: dict, call, why: str) -> Optional[dict]:
    """A cap is in force where none should be (switch off, a setup that cannot
    be held): clear it — the whole card again."""
    if facts.get("limit_bytes") is None:
        return facts
    code, out = call("POST", url, {"limit_bytes": None, "gen": "okuro: cleared"})
    if code == 200 and isinstance(out, dict) and out.get("limit_bytes") is None:
        log.warning("runtime %s: cleared a PyTorch cap of %.2f GiB (%s)", rt.spec.name,
                    float(facts["limit_bytes"]) / GIB, why)
        return out
    log.warning("runtime %s: a stale PyTorch cap could not be cleared (HTTP %s)", rt.spec.name, code)
    return out


def clear(rt, *, call: Optional[Callable[..., tuple[int, Optional[dict]]]] = None
          ) -> Optional[dict]:
    """Switch OFF (review B2): a ComfyUI that still reports a cap — set while
    the switch was on; ComfyUI outlives an okuro-gpu restart — is uncapped.
    Called at every owner pass; a node that is absent is nothing to clear."""
    st: CapState = rt.cap
    call = call or getattr(rt, "cap_http", None) or http_call
    with st.lock:
        st.ack, st.why = None, "switched off"
        url = rt.upstream.rstrip("/") + ROUTE
        code, facts = call("GET", url, None)
        if code != 200 or not isinstance(facts, dict):
            return None
        st.facts = facts
        return _clear_stale(rt, st, url, facts, call, "the switch is off")


def sync(rt, *, push: bool, why: str = "",
         call: Optional[Callable[..., tuple[int, Optional[dict]]]] = None) -> Optional[dict]:
    """Switch ON: hold runtime ``rt`` to its LIVE booking. Read the node's
    facts; a runtime that cannot be held (no node, async allocator, dynamic
    VRAM, smart memory) is left uncapped — a cap it still reports is cleared;
    else POST the limit for its booking when ``push`` (an admission) or when
    it changed (a job ended, a restart), and only confirm it otherwise.
    ``push`` asks even while a missing / incapable node waits out
    :data:`MISSING_RETRY_S`. Returns the node's last answer, None when
    nothing was asked."""
    st: CapState = rt.cap
    call = call or getattr(rt, "cap_http", None) or http_call
    with st.lock:
        now = rt._clock()
        if not push and st.retry_at > now:
            return None
        lease = rt.broker.get_lease(rt.lease_id) if rt.lease_id else None
        if lease is None or getattr(lease, "state", "active") != "active":
            st.ack = None
            return None
        booked = float(lease.vram_gb)
        url = rt.upstream.rstrip("/") + ROUTE
        code, facts = call("GET", url, None)
        if code != 200 or not isinstance(facts, dict):
            if st.ack is not None or st.why != f"node: HTTP {code}":
                log.warning("runtime %s: no okuro_cap node answer (HTTP %s) — uncapped",
                            rt.spec.name, code)
            st.ack, st.why, st.retry_at = None, f"node: HTTP {code}", now + MISSING_RETRY_S
            return None
        st.facts = facts
        ok, reason = capable(facts, reserve_gb=required_reserve_gb(rt.broker.headroom_gb))
        if not ok:
            if st.ack is not None or st.why != reason:
                log.warning("runtime %s: not held to its booking — %s", rt.spec.name, reason)
            st.ack, st.why, st.retry_at = None, reason, now + MISSING_RETRY_S
            return _clear_stale(rt, st, url, facts, call, reason)
        st.retry_at = 0.0
        token = str(facts.get("token") or "")
        try:
            idle = not rt.broker.open_works(rt.lease_id)
        except Exception:  # noqa: BLE001 — unknown: not idle
            idle = False
        st.learn_overhead(facts, getattr(rt, "measured_gb", None), idle=idle)
        limit = limit_bytes(booked, st.overhead_gb(token))
        ack = st.ack
        if not push and ack is not None and ack.token == token and ack.limit == limit \
                and facts.get("limit_bytes") == limit:
            st.ack = replace(ack, at=now)          # still in force: confirmed
            return facts
        code, out = call("POST", url, {"limit_bytes": limit, "booking_bytes": int(booked * GIB),
                                       "gen": f"{rt.lease_id}:{booked:.3f}"})
        if code == 200 and isinstance(out, dict) and out.get("applied") \
                and out.get("limit_bytes") == limit and str(out.get("token") or "") == token:
            st.ack, st.why = Ack(token, booked, limit, now), ""
            log.info("runtime %s: held to %.2f GB (PyTorch cap %.2f GiB; %s)", rt.spec.name,
                     booked, limit / GIB, why or "sync")
            return out
        st.ack = None
        st.why = f"cap not applied (HTTP {code}): {(out or {}).get('why') or 'no answer'}"
        log.warning("runtime %s: %s", rt.spec.name, st.why)
        return out


# ---- a run that hit its cap ----------------------------------------------------------

def _past_cap(text: str) -> bool:
    """PyTorch's OWN words for an allocation its per-process fraction refused,
    under the NATIVE allocator — the only one okuro caps (:func:`capable`).
    CUDACachingAllocator adds "<limit> allowed; " to its OOM text only while a
    fraction < 1.0 is set (a clear to 1.0 drops it), and its pre-emptive
    check names "per_process_memory_fraction" (torch 2.14.1 source, review
    B4; the string is in this torch's libc10_cuda.so). cudaMallocAsync's
    "would exceed allowed memory" is NOT a signal: it is the same text for a
    card that is really full (its limit is then UINT64_MAX); nor is "more free
    than asked" (small requests take a 20 MiB segment)."""
    return " allowed; " in text or "per_process_memory_fraction" in text


def is_cap_oom(status: Optional[dict]) -> bool:
    """A ComfyUI history ``status`` whose execution ended on an allocation
    PyTorch refused because of a per-process cap — read from ComfyUI's own
    ``execution_error``, never from a switch: only okuro's GPU owner sets a
    cap, so this is a run that grew past its booking (review B3). A plain
    card-full OOM is not one."""
    for msg in ((status or {}).get("messages") or []):
        if not (isinstance(msg, (list, tuple)) and len(msg) == 2 and msg[0] == "execution_error"):
            continue
        body = msg[1] if isinstance(msg[1], dict) else {}
        kind = str(body.get("exception_type") or "")
        text = str(body.get("exception_message") or "")
        if (kind.endswith("OutOfMemoryError") or "out of memory" in text.lower()) \
                and _past_cap(text):
            return True
    return False


__all__ = ["Ack", "CAP_EXCEEDED", "CapState", "FLAG_KEY", "GIB", "NODE_DIR", "NODE_VERSION",
           "RESERVE_MARGIN_GB", "ROUTE", "capable", "clear", "enabled",
           "http_call", "install_node", "is_cap_oom", "limit_bytes", "node_source",
           "required_reserve_gb", "sync"]
