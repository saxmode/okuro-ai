# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Text-serve — the Studio's way to prompt a pulled LLM bundle. It runs
#          the SAME manager as the loopback gateway (LocalModelManager, caller
#          studio-text:<pid>): placement planner, GPU queue, lease in-flight
#          counts, real eviction of idle engines only. Engines stay warm until
#          a waiter needs their GPU or the user unloads them.
# index:
#   def list_text_bundles / running_engines
#   def _manager / _serving    (the Studio's LocalModelManager; request scope)
#   def stop_engine            (Unload button + orphan kill: never mid-request)
#   def ensure_engine          (warm it up; returns endpoint)
#   def generate_text / chat_stream
# AGENT_HEADER_END -->
"""Serve + prompt a local LLM bundle.

One start path for every text engine: the Studio uses
:class:`okuro.inference.gateway.LocalModelManager` — the gateway's manager —
in its own process. A bundle is served at its activated ``serving_ctx`` (or
the one the planner picks for a bundle not activated yet), on the placements
the planner allows (servable GPUs the engine can run on, never a GPU it
failed on), under an INTERACTIVE lease that waits its turn in the GPU queue.
Nothing here kills another engine to make room: the broker evicts an IDLE
evictable engine for a waiter, and never one with a request in flight.

Engines are kept running after first use (the manager's runner heartbeats
the lease for the orchestrator process lifetime) so a second prompt is fast.
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Callable, Iterator, Optional

STUDIO_CALLER_PREFIX = "studio-text"
_MANAGER = None
_START_LOCK = threading.Lock()

# Engines this module knows how to serve as OpenAI-compatible text servers.
_TEXT_ENGINES = ("llama-server", "vllm", "llama-cpp-python")


def _is_text_bundle(b) -> bool:
    return (b.format or "").lower() == "gguf" or (b.engine in _TEXT_ENGINES)


def list_text_bundles() -> list[dict]:
    """Installed LLM bundles, each flagged warm if an engine is already live."""
    from okuro.ai_models.bundle import scan_bundles
    from okuro.inference.engine_registry import EngineRegistry

    from okuro.ai_models import licensing

    reg = EngineRegistry()
    out: list[dict] = []
    for b in scan_bundles():
        if not _is_text_bundle(b):
            continue
        verdict = licensing.commercial_status(getattr(b, "license", None) or {})
        out.append(
            {
                "bundle_id": b.id,
                "display_name": b.display_name or b.id,
                "parameters": b.parameters,
                "engine": b.engine,
                "warm": reg.resolve(b.id) is not None,
                "commercial_status": verdict["status"],
                "commercial_allowed": verdict["allowed"],
                "license_id": verdict["license_id"],
            }
        )
    out.sort(key=lambda m: m["display_name"].lower())
    return out


def running_engines() -> list[dict]:
    """Text engines currently loaded + serving (registry is self-healing, so a
    dead-pid row is dropped on read). Gives the UI a live 'what's on the GPU'
    overview: model, endpoint, GPU, tier, uptime."""
    import time

    from okuro.inference.engine_registry import EngineRegistry

    now = time.time()
    out: list[dict] = []
    for row in EngineRegistry().list_running():
        mid = row.get("model_id", "")
        if mid == "comfyui":  # image runtime, not a text engine
            continue
        started = float(row.get("started_at", 0) or 0)
        out.append(
            {
                "model_id": mid,
                "endpoint": row.get("endpoint"),
                "gpu_index": row.get("gpu_index"),
                "tier": row.get("tier"),
                "uptime_s": round(now - started, 1) if started else None,
            }
        )
    return out


def _manager():
    """The Studio's LocalModelManager (one per process)."""
    global _MANAGER
    with _START_LOCK:
        if _MANAGER is None:
            from okuro.inference.gateway import LocalModelManager

            # Never idle-unloaded here (no housekeeping loop in this process):
            # a Studio engine stays warm until a waiter evicts it or the user
            # unloads it.
            _MANAGER = LocalModelManager(caller_prefix=STUDIO_CALLER_PREFIX,
                                         require_activated=False, idle_s=float("inf"))
        return _MANAGER


@contextlib.contextmanager
def _serving(bundle_id: str, on_status: Optional[Callable[[str], None]] = None
             ) -> Iterator[tuple[str, bool]]:
    """``(endpoint, started_now)`` with one request counted in flight on the
    engine's lease for the duration of the block."""
    mgr = _manager()
    endpoint, started = mgr.acquire_ex(bundle_id, on_status=on_status)
    try:
        yield endpoint, started
    finally:
        mgr.release(bundle_id)


def _kill_pid(pid: int) -> None:
    import signal

    from okuro.inference import proc_signal
    from okuro.inference.broker import proc_start_ticks

    ticks = proc_start_ticks(int(pid))
    # through the one signal seam: that process, pinned by its pidfd
    if not ticks or not proc_signal.signal_process(int(pid), signal.SIGTERM, ticks=ticks):
        return
    for _ in range(30):  # wait up to ~3s for the process (and VRAM) to go
        time.sleep(0.1)
        if proc_start_ticks(int(pid)) != ticks:
            return


def stop_engine(bundle_id: str, *, force: bool = False) -> bool:
    """Unload a text engine for real (process stopped, lease dropped, row gone).

    Works for an engine started by another process (registry-based, through
    :meth:`Broker.evict`). Refused (False) while a request is in flight on
    it, unless ``force`` — the orphan sweep forces, since a dead owner's
    counts can never drop.
    """
    mgr = _MANAGER
    if mgr is not None and mgr.owns(bundle_id):
        return mgr.unload(bundle_id, force=force)

    from okuro.inference.broker import Broker
    from okuro.inference.engine_registry import EngineRegistry

    reg = EngineRegistry()
    row = reg.lookup(bundle_id)
    if row is None:
        return False
    lease_id = row.get("lease_id") or ""
    if lease_id:
        broker = Broker()
        lease = broker.get_lease(lease_id)
        if lease is not None and lease.state == "active":
            return broker.evict(lease_id, force=force)
    # No live lease (its owner died) or a row written without one: stop the pid.
    if row.get("pid"):
        _kill_pid(int(row["pid"]))
    reg.unregister(bundle_id, pid=row.get("pid"))
    return True


def ensure_engine(
    bundle_id: str,
    *,
    on_status: Optional[Callable[[str], None]] = None,
) -> tuple[str, bool]:
    """Warm ``bundle_id`` up (start it through the queue if nothing serves it).

    Returns ``(endpoint, started_now)``; the engine is not held — a prompt
    runs inside :func:`_serving`, which counts it in flight.
    """
    with _serving(bundle_id, on_status) as (endpoint, started):
        return endpoint, started


def generate_text(
    bundle_id: str,
    prompt: str,
    *,
    system_prompt: Optional[str] = None,
    temperature: float = 0.7,
    timeout: int = 120,
    on_status: Optional[Callable[[str], None]] = None,
    sampling: Optional[dict] = None,
) -> dict:
    """Ensure the bundle is served, then run one prompt → text.

    ``sampling`` = the rest of the llama server's sampling (top_p, top_k,
    min_p, repeat_penalty, frequency/presence_penalty, max_tokens, seed) — a
    Recipe's settings for Write (levers W1-runs); passed to the request body.

    Returns ``{success, text, error, latency_s, endpoint, engine, warm_start}``.
    """
    from okuro.bridge.local import invoke_local

    with _serving(bundle_id, on_status) as (endpoint, started):
        if on_status:
            on_status("Generating…")
        t0 = time.time()
        r = invoke_local(
            endpoint,
            bundle_id,
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            timeout=timeout,
            sampling=sampling,
        )
    return {
        "success": bool(r.get("success")),
        "text": r.get("output") or "",
        "error": r.get("error"),
        "latency_s": round(time.time() - t0, 2),
        "endpoint": endpoint,
        "warm_start": not started,
    }


def chat_stream(
    bundle_id: str,
    messages: list,
    *,
    temperature: float = 0.7,
    on_status: Optional[Callable[[str], None]] = None,
    on_token: Optional[Callable[[str], None]] = None,
) -> dict:
    """Ensure the bundle is served, then stream a multi-turn chat completion.

    Calls ``on_status`` while the engine loads and ``on_token`` for each token
    delta as it arrives. Returns ``{success, text, error, latency_s, endpoint,
    warm_start}`` — ``text`` is the full accumulated reply.
    """
    from okuro.bridge.local import stream_chat

    with _serving(bundle_id, on_status) as (endpoint, started):
        if on_status:
            on_status("Generating…")
        t0 = time.time()
        chunks: list[str] = []
        try:
            for delta in stream_chat(endpoint, bundle_id, messages, temperature=temperature):
                chunks.append(delta)
                if on_token:
                    on_token(delta)
            return {
                "success": True,
                "text": "".join(chunks),
                "error": None,
                "latency_s": round(time.time() - t0, 2),
                "endpoint": endpoint,
                "warm_start": not started,
            }
        except Exception as exc:  # noqa: BLE001 — surface a mid-stream failure
            return {
                "success": False,
                "text": "".join(chunks),
                "error": str(exc),
                "latency_s": round(time.time() - t0, 2),
                "endpoint": endpoint,
                "warm_start": not started,
            }


__all__ = [
    "list_text_bundles",
    "running_engines",
    "ensure_engine",
    "generate_text",
    "chat_stream",
    "stop_engine",
]
