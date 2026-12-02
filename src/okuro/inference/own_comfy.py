# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro's OWN ComfyUI (~/.okuro/comfyui, launched on demand by the
#          ComfyAdapter) as a governed, leased GPU tenant — the same rules as
#          the governed Docker ComfyUI: named in `okuro gpu status`, freed with
#          its own POST /free after N minutes idle (default 30), and ALWAYS
#          booked by a broker lease while it holds VRAM, even after the process
#          that launched it has exited.
# index:
#   OWN_MODEL_ID / TENANT_NAME / idle_unload_min
#   def own_instance          (the live registry row: endpoint, pid, gpu)
#   def own_tenant            (that instance as a governor tenant)
#   def own_leases / release_leases
#   def ensure_lease          (a run on the running instance takes a lease;
#                              its JOB opens — job ETA + fair boundary)
#   def boundary_yielder      (give the room back at a job boundary: /free)
#   def reconcile             (GPU owner: adopt / heartbeat / resize / release;
#                              a job ends when ComfyUI's queue is empty)
# AGENT_HEADER_END -->
"""okuro's own ComfyUI, governed and leased.

**Why this exists (measured 2026-09-27/28).** The adapter launches its own
ComfyUI in a new session (``start_new_session=True``) under a BURST lease that
only the LAUNCHING process heartbeats. When that process ends (an orchestrator
restart after a deploy, a test run), the heartbeat stops, the lease expires
after its TTL, and ComfyUI keeps its models: after the p3/p5 tests it held
11.7 GB on GPU0 with no lease, shown as "not governed". A later run on the
still-running instance (``launched=False``) took no lease at all.

**The rule now.** The lease belongs to the GPU owner, not to whoever launched
the process:

* a run on the running instance takes a lease if none is active
  (:func:`ensure_lease`) — admission as for a launch;
* the GPU owner (``okuro-gpu``) reconciles every housekeeping tick
  (:func:`reconcile`): holds VRAM and no lease → adopt one for what it holds;
  lease active → heartbeat it and book it at what it really holds (grow
  now, and settle LOWER while idle — broker.settle, "lease = real use"); process
  gone → release; nothing loaded and nothing queued for a while → release;
* the governor unloads it after ``idle_unload_min`` idle with ``POST /free``,
  exactly like the governed Docker instance, then releases the lease.

Idle minutes: ``OKURO_COMFY_IDLE_UNLOAD_MIN`` (env, for a short proof) →
``conventions.comfyui.own.idle_unload_min`` → 30.

**Jobs, as a runtime's.** A run declares its JOB (``comfyui#<job>``, the
caller's ``comfy:<model>``): the broker's ``job_holds`` learn how long such a
job holds the card, so a waiter behind this ComfyUI gets an ETA from the job
(not from the lease, which lives for hours), and the job boundary is fair — a
request queued before this run that would fit if ComfyUI gave its room back
is served first (:func:`boundary_yielder`: queue empty → ``POST /free`` →
booked at what it still holds). The run's growth then waits patiently (the
broker's deadline). The job ends at the next job, a shrink / release, or when
the GPU owner sees ComfyUI's queue empty (:func:`reconcile`).
"""

from __future__ import annotations

import logging
import os
import time
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.own_comfy")

OWN_MODEL_ID = "comfyui"          # engine-registry key and lease model id (comfy.py)
TENANT_NAME = "comfyui-own"
DEFAULT_IDLE_MIN = 30.0
ENV_IDLE = "OKURO_COMFY_IDLE_UNLOAD_MIN"
#: A lease whose ComfyUI holds no model (≤ the free bar) and has nothing queued
#: is released once it is this old — a load just granted is not released
#: before the model arrives.
_EMPTY_LEASE_GRACE_S = 180.0
_TTL_S = 300.0
_COMFY_FREE_BODY = {"unload_models": True, "free_memory": True}
#: The least a run on the running instance waits in the queue for the VRAM its
#: model needs beyond what the (settled) lease books now — PATIENT beyond it:
#: the broker's deadline follows the blocker's ETA (None).
GROW_WAIT_S: Optional[float] = None
#: How long a job-boundary yield waits for ComfyUI's /free to show on the card.
_YIELD_FREE_WAIT_S = 30.0


def job_key_of(job: Optional[str]) -> str:
    """``comfyui#<job>`` — the job model id a run is learned under (the
    caller's ``comfy:<model>`` loses its prefix), "" without a job."""
    key = str(job or "").strip()
    if key.startswith("comfy:"):
        key = key[len("comfy:"):]
    return f"{OWN_MODEL_ID}#{key}" if key and key not in ("run", "launch") else ""


def idle_unload_min(conv: Optional[dict] = None) -> float:
    env = os.environ.get(ENV_IDLE, "").strip()
    if env:
        try:
            return float(env)
        except ValueError:
            log.warning("%s=%r is not a number — using the default", ENV_IDLE, env)
    try:
        from okuro.inference.gpu_governor import _conv

        v = _conv("comfyui.own.idle_unload_min", None, conv)
        if v is not None:
            return float(v)
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_IDLE_MIN


def own_instance(registry=None) -> Optional[dict]:
    """okuro's own running ComfyUI: ``{endpoint, pid, gpu_index, lease_id}``
    from the engine registry (the adapter registers every launch), or None."""
    if registry is None:
        try:
            from okuro.inference.engine_registry import EngineRegistry

            registry = EngineRegistry()
        except Exception:  # noqa: BLE001
            return None
    try:
        row = registry.lookup(OWN_MODEL_ID)
    except Exception:  # noqa: BLE001
        return None
    if not row or not row.get("pid"):
        return None
    return {"endpoint": str(row["endpoint"]).rstrip("/"), "pid": int(row["pid"]),
            "gpu_index": int(row.get("gpu_index") or 0), "lease_id": row.get("lease_id") or ""}


def own_tenant(inst: Optional[dict], conv: Optional[dict] = None) -> Optional[dict]:
    """The instance as a governor tenant (matched by pid), or None."""
    if not inst:
        return None
    ep = inst["endpoint"]
    return {
        "name": TENANT_NAME,
        "match": {"pid": inst["pid"]},
        "gpu": inst["gpu_index"],
        "endpoint": ep,
        "free": {"method": "POST", "url": f"{ep}/free", "body": dict(_COMFY_FREE_BODY)},
        "idle_unload_min": idle_unload_min(conv),
        "activity": "comfyui",
        "own": True,
        # okuro starts this process itself; it is never restarted by the
        # governor (a stuck /free waits, like a governed Docker one without
        # restart_on_stuck_free).
        "restart_on_stuck_free": False,
        "restart": None,
    }


def own_leases(broker) -> list:
    return [ln for ln in broker.active_leases() if ln.model_id == OWN_MODEL_ID]


def release_leases(broker, why: str) -> list[str]:
    out = []
    for ln in own_leases(broker):
        if broker.release(ln.lease_id):
            out.append(ln.lease_id)
    if out:
        log.info("own ComfyUI: released lease(s) %s — %s", ",".join(out), why)
    return out


def boundary_yielder(endpoint: str, *, http: Optional[Callable] = None,
                     clock: Callable[[], float] = time.monotonic,
                     sleep: Callable[[float], None] = time.sleep) -> Callable:
    """The broker's boundary yielder for okuro's own ComfyUI at
    ``endpoint`` (it grows in its launcher's process, where the GPU owner's
    runtime yielder does not run): its queue empty — else no boundary — it
    frees its models (``POST /free``), waits up to :data:`_YIELD_FREE_WAIT_S`
    for the card to show it, and is booked at what it still holds
    (broker.settled_gb). True when the room was given back."""
    http = http or _http

    def yield_room(lease, waiters: list) -> bool:
        from okuro.inference.broker import settled_gb

        broker = yield_room.broker
        if _queue_empty(endpoint, http) is not True:
            return False                     # its last job still runs: not a boundary
        status, _ = http("POST", f"{endpoint}/free", dict(_COMFY_FREE_BODY))
        if status != 200:
            return False
        held = None
        end = clock() + _YIELD_FREE_WAIT_S
        pid = int(getattr(lease, "holder_pid", 0) or 0)
        while True:
            procs = broker._processes().get(int(lease.gpu_index), {})
            held = sum(gb for p, gb in procs.items() if not pid or p == pid) if procs else None
            if held is not None and settled_gb(held) < float(lease.vram_gb) - 1e-6:
                break
            if clock() >= end:
                return False
            sleep(0.5)
        names = ", ".join(str(w.get("model_id")) for w in waiters)
        return bool(broker.book(lease.lease_id, settled_gb(held),
                                why=f"job boundary: {names} queued first").get("booked"))

    yield_room.broker = None
    return yield_room


def _http(method: str, url: str, body: Optional[dict] = None):
    import json as _json
    import urllib.request

    req = urllib.request.Request(url, method=method,
                                 data=_json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            try:
                return r.status, _json.loads(raw or b"null")
            except ValueError:
                return r.status, None
    except Exception:  # noqa: BLE001 — unreachable: no boundary
        return 0, None


def ensure_lease(broker, *, pid: int, gpu_index: int, vram_gb: float,
                 caller: str, endpoint: Optional[str] = None,
                 should_continue: Optional[Callable[[], bool]] = None
                 ) -> tuple[Optional[object], bool]:
    """Before a run on the ALREADY running instance: ``(lease, created)``.

    An active own lease is reused (heartbeated). Otherwise one is requested
    with normal admission (it may evict idle engines or be refused, exactly as
    a launch would) and tied to the ComfyUI process. The run's JOB
    (:func:`job_key_of` of ``caller``) opens on the lease — a job boundary
    the broker sees: job ETAs for waiters, and a waiter queued first is
    served first (:func:`boundary_yielder` at ``endpoint``).
    """
    from okuro.inference.broker import BURST

    key = job_key_of(caller)
    for ln in own_leases(broker):
        broker.heartbeat(ln.lease_id)
        # Lease = real use: while idle the lease is booked at what ComfyUI
        # really holds (broker.settle). This run may load a bigger model, so
        # the difference goes through the queue first — never into VRAM the
        # broker has meanwhile given to someone else.
        grows = vram_gb and float(ln.vram_gb) < float(vram_gb)
        if (grows or key) and hasattr(broker, "grow"):
            kw = {}
            if key:
                kw["job_key"] = key
                if endpoint:
                    y = boundary_yielder(endpoint)
                    y.broker = broker
                    kw["yielder"] = y
            if should_continue is not None:
                kw["should_continue"] = should_continue
            broker.grow(ln.lease_id, float(max(float(vram_gb or 0.0), float(ln.vram_gb))),
                        caller=caller or "comfy:run", timeout_s=GROW_WAIT_S,
                        job=f"{key.split('#', 1)[-1]} on okuro's ComfyUI" if key else "", **kw)
        return ln, False
    # R6: waited for (patient), never a 0 s refusal (slotline step 2a)
    lease = broker.acquire(OWN_MODEL_ID, [{gpu_index: vram_gb}], tier=BURST, loading=False,
                           caller=caller or "comfy:run", ttl_s=_TTL_S, holder_pid=pid,
                           **({"should_continue": should_continue} if should_continue else {}))
    if key and lease is not None and hasattr(broker, "start_job"):
        broker.start_job(lease.lease_id, key)
    return lease, True


def _end_idle_job(broker, leases: list, endpoint: str, http: Callable) -> int:
    """A job open on the own lease ends when ComfyUI's queue is empty."""
    if not hasattr(broker, "open_job"):
        return 0
    open_ = [ln for ln in leases if broker.open_job(ln.lease_id)]
    if not open_ or _queue_empty(endpoint, http) is not True:
        return 0
    return sum(broker.end_job(ln.lease_id) for ln in open_)


def _queue_empty(endpoint: str, http: Callable) -> Optional[bool]:
    status, q = http("GET", f"{endpoint}/queue")
    if status != 200 or not isinstance(q, dict):
        return None
    return not (q.get("queue_running") or q.get("queue_pending"))


def reconcile(broker, *, inst: Optional[dict], used_gb: float, bar_gb: float,
              http: Callable, clock: Callable[[], float] = time.time) -> dict:
    """One GPU-owner pass: make the lease ledger say what this ComfyUI holds."""
    leases = own_leases(broker)
    if inst is None:
        rel = release_leases(broker, "process gone") if leases else []
        return {"action": "released" if rel else "none", "leases": rel}
    if used_gb > bar_gb:
        if not leases:
            ln = broker.adopt(OWN_MODEL_ID, inst["gpu_index"], round(used_gb, 2),
                              caller="comfy:own (adopted by the GPU owner)",
                              holder_pid=inst["pid"], ttl_s=_TTL_S, settle=True)
            return {"action": "adopted", "lease": ln.lease_id if ln else None,
                    "vram_gb": round(used_gb, 2)}
        grown = []
        for ln in leases:
            broker.heartbeat(ln.lease_id)
        _end_idle_job(broker, leases, inst["endpoint"], http)
        total = sum(float(ln.vram_gb) for ln in leases)
        if used_gb > total + 0.5:
            first = leases[0]
            broker.resize(first.lease_id, round(float(first.vram_gb) + used_gb - total, 2))
            grown.append(first.lease_id)
        return {"action": "resized" if grown else "heartbeat",
                "leases": [ln.lease_id for ln in leases], "vram_gb": round(used_gb, 2)}
    # Nothing loaded. A fresh lease may be waiting for its model to arrive.
    if not leases:
        return {"action": "none"}
    _end_idle_job(broker, leases, inst["endpoint"], http)
    now = clock()
    old = [ln for ln in leases if now - float(ln.created_at) > _EMPTY_LEASE_GRACE_S]
    if old and _queue_empty(inst["endpoint"], http) is True:
        rel = release_leases(broker, "no model loaded, nothing queued")
        return {"action": "released", "leases": rel}
    for ln in leases:
        broker.heartbeat(ln.lease_id)
    return {"action": "heartbeat", "leases": [ln.lease_id for ln in leases]}


__all__ = ["DEFAULT_IDLE_MIN", "ENV_IDLE", "OWN_MODEL_ID", "TENANT_NAME", "boundary_yielder",
           "ensure_lease", "job_key_of",
           "idle_unload_min", "own_instance", "own_leases", "own_tenant", "reconcile",
           "release_leases"]
