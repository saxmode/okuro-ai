# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Load-probe qualification — the MEASURED half of "runnable". Actually
#          start a bundle's engine at a target context on a target GPU, confirm
#          it serves, measure peak VRAM, tear down, and stamp the result onto
#          bundle.qualification (okuro.qualification/v1). Estimate proposes; the
#          probe promises.
# index:
#   def read_gpu_used_mb
#   def probe_bundle
# AGENT_HEADER_END -->
"""Load-probe: turn a VRAM *estimate* into a VRAM *measurement*.

llama.cpp preallocates the KV cache for ``--ctx-size`` at load, so measuring
GPU memory right after the engine reports healthy already captures weights +
full KV at the target context — the exact quantity the analytic estimate can
only predict. A model is ``serving_ready`` only once it has actually loaded and
answered here; nothing downstream may call it runnable on an estimate alone.

The engine runner and the VRAM reader are injectable so the control flow is
unit-testable without spawning a real server or touching a GPU.
"""

from __future__ import annotations

import subprocess
import time
from typing import Callable, Optional

QUALIFICATION_SCHEMA = "okuro.qualification/v1"


def read_gpu_used_mb(gpu_index: int) -> float:
    """Used VRAM (MB) on one GPU — this process's NVML session, else
    nvidia-smi. 0.0 if unreadable."""
    from okuro.system import nvml

    mem = nvml.memory()
    if mem is not None:
        return float(mem[int(gpu_index)][1]) if int(gpu_index) in mem else 0.0
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits", "-i", str(gpu_index)],
            text=True, timeout=10,
        )
        return float(out.strip().splitlines()[0])
    except Exception:
        return 0.0


def probe_bundle(
    bundle,
    *,
    gpu_index: int = 0,
    context_length: Optional[int] = None,
    prompt: str = "Reply with the single word: OK.",
    runner=None,
    vram_reader: Optional[Callable[[int], float]] = None,
    caller: str = "probe",
    tier: Optional[str] = None,
    checks: Optional[Callable[[object], dict]] = None,
    placements: Optional[list] = None,
    priority: Optional[str] = None,
    wait_s: Optional[float] = None,
    on_wait: Optional[Callable[[dict], None]] = None,
    should_continue: Optional[Callable[[], bool]] = None,
) -> dict:
    """Start ``bundle`` at ``context_length``, verify it serves, measure VRAM.

    Writes and returns an okuro.qualification/v1 dict:
        serving_ready         did it load + answer without error/OOM
        measured_vram_gb      peak GPU used − baseline (weights + KV at ctx),
                              summed over every GPU of the placement
        max_context_verified  the context the engine was allocated at
        latency_s             first-completion latency
        engine / error
        failed_stage          None | "start" (never served) | "serve"
        error_type            the exception class on a failure, if any
        placement / gpus      where the broker granted it (queued starts)

    The engine starts through the broker's lease cycle: with ``placements``
    (planned, best first) the broker grants the first that fits and the
    baseline is read on the granted GPUs right after the grant; else on
    ``gpu_index``. ``wait_s`` / ``priority`` are its place in the GPU queue:
    with ``placements``, ``wait_s=None`` is PATIENT (the broker's deadline
    follows the blocker's ETA — the gateway's first-use activation); without
    them it is one attempt. ``should_continue`` is polled between queue rounds.

    ``checks(engine)`` runs while the engine is still up, after a successful
    first completion; its dict is merged into the result (activation uses it
    for the throughput and tool round-trip tests). ``tier`` is passed to the
    runner when given. Always tears the engine down (releases the broker
    lease) on every path.
    """
    vram_reader = vram_reader or read_gpu_used_mb
    if runner is None:  # real infra: broker-leased engine runner
        from .broker import Broker
        from .engine import EngineRunner

        runner = EngineRunner(Broker())

    if context_length is not None:
        bundle.context_length = context_length
    target_ctx = bundle.context_length

    result: dict = {
        "schema": QUALIFICATION_SCHEMA,
        "serving_ready": False,
        "measured_vram_gb": None,
        "max_context_verified": target_ctx,
        "latency_s": None,
        "engine": bundle.engine,
        "error": None,
        "failed_stage": None,
    }

    queued = placements is not None or wait_s is not None or priority is not None
    baseline: dict[int, float] = {}
    granted: dict = {"gpus": (gpu_index,)}

    def on_granted(lease, place) -> None:
        granted["gpus"] = tuple(place.gpus)
        granted["placement"] = place
        baseline.clear()
        baseline.update({g: vram_reader(g) for g in place.gpus})

    start_kw: dict = {"tier": tier} if tier else {}
    if queued:
        # placements = a queued start (activation): None stays None = patient;
        # a single-GPU probe asked for a queue place without a wait: one round
        start_kw.update(on_granted=on_granted, on_wait=on_wait,
                        wait_s=wait_s if wait_s is not None or placements is not None else 0.0)
        if should_continue is not None:
            start_kw["should_continue"] = should_continue
        if priority:
            start_kw["priority"] = priority
        if placements is not None:
            start_kw["placements"] = placements
        else:
            start_kw["gpu_index"] = gpu_index
    else:
        start_kw["gpu_index"] = gpu_index
        baseline[gpu_index] = vram_reader(gpu_index)

    eng = None
    try:
        try:
            eng = runner.start(bundle, caller=caller, **start_kw)
        except Exception as exc:
            result["failed_stage"] = "start"
            place = granted.get("placement") or getattr(exc, "placement", None)
            if place is not None:
                result["placement"] = place.to_dict()
                result["gpus"] = list(place.gpus)
            raise
        place = granted.get("placement")
        if place is not None:
            result["placement"] = place.to_dict()
        result["gpus"] = list(granted["gpus"])
        from okuro.bridge.local import invoke_local

        t0 = time.time()
        r = invoke_local(eng.endpoint, bundle.id, prompt, timeout=60)
        result["latency_s"] = round(time.time() - t0, 2)

        used = sum(max(0.0, vram_reader(g) - baseline.get(g, 0.0)) for g in granted["gpus"])
        result["serving_ready"] = bool(r.get("success"))
        result["measured_vram_gb"] = round(used / 1024, 2)
        if not r.get("success"):
            result["error"] = r.get("error")
            result["failed_stage"] = "serve"
        elif checks is not None:
            result.update(checks(eng) or {})
    except Exception as exc:  # OOM, spawn failure, broker rejection/timeout, …
        result["error"] = str(exc)
        result["error_type"] = type(exc).__name__
        result["failed_stage"] = result["failed_stage"] or "serve"
        # the start guard's verdict (inference/start_guard): its cause class,
        # how long the next start is held off, and whether it refused the
        # start before any lease (backing off, files missing, on the RAID)
        for key in ("cause", "retry_after_s"):
            if getattr(exc, key, None) is not None:
                result[key] = getattr(exc, key)
        from .engine import EngineStartRefused

        if isinstance(exc, EngineStartRefused):
            result["start_refused"] = True
        # a GPU-queue refusal says who held the card (P5): kept for the caller
        explain = (getattr(exc, "queue", None) or {}).get("explain")
        if explain:
            result["explain"] = explain
    finally:
        if eng is not None:
            try:
                runner.stop(bundle.id)
            except Exception:
                pass

    bundle.qualification = result
    return result
