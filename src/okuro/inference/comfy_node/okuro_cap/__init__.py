# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro_cap — a ComfyUI custom node (slotline step 3b, design rule R10,
#          owner decision OD19'). It holds THIS ComfyUI process to the VRAM
#          okuro booked for it: okuro (the GPU owner) POSTs the PyTorch byte
#          limit for the live booking (booking − the process's measured
#          non-PyTorch overhead), the node sets PyTorch's allocator cap
#          (torch.cuda.set_per_process_memory_fraction) and answers what holds.
#          A job that grows past it fails ITSELF (torch.OutOfMemoryError) —
#          never its neighbour. Public ComfyUI API only: routes on
#          PromptServer.instance.routes; nothing in ComfyUI is patched.
# index:
#   ROUTE / VERSION / TOKEN
#   def facts        (allocator, dynamic VRAM, smart memory, planning reserve, torch counters, the cap)
#   def apply        (set / clear the cap; refused under dynamic VRAM)
#   routes           GET /okuro/cap (facts) · POST /okuro/cap {limit_bytes, booking_bytes, gen}
# AGENT_HEADER_END -->
"""okuro_cap — okuro's hard VRAM cap for this ComfyUI.

Installed by okuro (``okuro comfy cap-node --home HOME``) into a ComfyUI
home's ``custom_nodes/okuro_cap``. It never imports okuro: it runs in the
ComfyUI venv. Measured on this host (torch 2.14.1+cu130, 2026-11-17): the cap
is enforced and resizable at runtime, also when set from another thread
(this route's); lowering it frees nothing — later allocations fail until live
use is below it. Under cudaMallocAsync it bounds LIVE bytes only (the pool
keeps freed memory past it), so okuro trusts a cap only under the native
allocator (``--disable-cuda-malloc``). Under dynamic VRAM (comfy-aimdo) the
weights live outside PyTorch's allocator: the node refuses to cap there.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid

NODE_CLASS_MAPPINGS: dict = {}
NODE_DISPLAY_NAME_MAPPINGS: dict = {}

ROUTE = "/okuro/cap"
#: the contract okuro speaks to (comfy_cap.NODE_VERSION)
VERSION = 1
#: one per ComfyUI process: a new token = the process restarted, its cap is gone
TOKEN = uuid.uuid4().hex

log = logging.getLogger("okuro_cap")
_lock = threading.Lock()
_cap: dict = {"limit_bytes": None, "booking_bytes": None, "gen": None, "set_at": None}


def _torch():
    import torch

    return torch


def _comfy_flags() -> dict:
    """What this ComfyUI runs with — read, never changed: dynamic VRAM as it
    took effect (``comfy.memory_management.aimdo_enabled``; else the CLI rule),
    smart memory (``--disable-smart-memory``), and the VRAM its planner keeps
    free (``--reserve-vram`` as it took effect: model_management's
    extra_reserved_memory, GiB)."""
    out: dict = {"dynamic_vram": None, "smart_memory": None, "reserve_vram_gb": None}
    try:
        import comfy.model_management as mmg

        fn = getattr(mmg, "extra_reserved_memory", None)
        if callable(fn):
            out["reserve_vram_gb"] = round(float(fn()) / 2 ** 30, 3)
    except Exception:  # noqa: BLE001 — unknown stays None (never "enough")
        pass
    try:
        import comfy.memory_management as mm

        if hasattr(mm, "aimdo_enabled"):
            out["dynamic_vram"] = bool(mm.aimdo_enabled)
    except Exception:  # noqa: BLE001 — an older ComfyUI: the CLI says it
        pass
    try:
        from comfy import cli_args

        args = cli_args.args
        if out["dynamic_vram"] is None:
            rule = getattr(cli_args, "enables_dynamic_vram", None)
            out["dynamic_vram"] = bool(rule()) if callable(rule) else \
                not bool(getattr(args, "disable_dynamic_vram", False))
        out["smart_memory"] = not bool(getattr(args, "disable_smart_memory", False))
    except Exception:  # noqa: BLE001 — unknown stays None (never "off")
        pass
    return out


def facts(torch=None, flags=None) -> dict:
    """This process's cap and what it runs with. Unknown values are None."""
    torch = torch or _torch()
    out: dict = {"version": VERSION, "token": TOKEN, "pid": os.getpid()}
    out.update(flags if flags is not None else _comfy_flags())
    try:
        dev = torch.cuda.current_device()
        out["device"] = int(dev)
        out["total_bytes"] = int(torch.cuda.get_device_properties(dev).total_memory)
        out["allocator"] = str(torch.cuda.get_allocator_backend())
        out["allocated_bytes"] = int(torch.cuda.memory_allocated(dev))
        out["reserved_bytes"] = int(torch.cuda.memory_reserved(dev))
    except Exception as exc:  # noqa: BLE001 — no CUDA here: nothing can be capped
        out["error"] = f"{type(exc).__name__}: {exc}"
    with _lock:
        out.update(_cap)
    return out


def apply(limit_bytes, *, booking_bytes=None, gen=None, torch=None, flags=None) -> dict:
    """Set PyTorch's cap to ``limit_bytes`` (None: clear it — the whole card).
    ``{**facts, applied, why}``. Refused (``applied`` False) under dynamic
    VRAM — its weights bypass the cap — or without CUDA."""
    torch = torch or _torch()
    flags = flags if flags is not None else _comfy_flags()
    now = facts(torch, flags)
    if "total_bytes" not in now:
        return {**now, "applied": False, "why": "no CUDA device: " + str(now.get("error"))}
    if flags.get("dynamic_vram") is not False:
        return {**now, "applied": False,
                "why": "dynamic VRAM is on (or unknown): its weights bypass PyTorch's allocator"}
    total = int(now["total_bytes"])
    limit = None if limit_bytes is None else max(0, int(limit_bytes))
    fraction = 1.0 if limit is None else min(1.0, limit / float(total))
    with _lock:
        torch.cuda.set_per_process_memory_fraction(fraction, int(now["device"]))
        _cap.update(limit_bytes=limit, gen=gen, set_at=time.time(),
                    booking_bytes=None if booking_bytes is None else int(booking_bytes))
    log.info("okuro_cap: PyTorch cap %s (booking %s, gen %s)",
             "cleared" if limit is None else f"{limit / 2**30:.2f} GiB",
             "-" if booking_bytes is None else f"{int(booking_bytes) / 2**30:.2f} GiB", gen)
    return {**facts(torch, flags), "applied": True, "why": ""}


def _register() -> bool:
    """The two routes, on ComfyUI's own server (custom-node API)."""
    try:
        from aiohttp import web
        from server import PromptServer
    except Exception:  # noqa: BLE001 — imported outside ComfyUI (okuro's tests)
        return False
    routes = PromptServer.instance.routes

    @routes.get(ROUTE)
    async def okuro_cap_get(request):
        return web.json_response(facts())

    @routes.post(ROUTE)
    async def okuro_cap_post(request):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"applied": False, "why": "body is not JSON"}, status=400)
        if not isinstance(body, dict) or "limit_bytes" not in body:
            return web.json_response({"applied": False, "why": "limit_bytes missing"}, status=400)
        out = apply(body.get("limit_bytes"), booking_bytes=body.get("booking_bytes"),
                    gen=body.get("gen"))
        return web.json_response(out, status=200 if out.get("applied") else 409)

    return True


_REGISTERED = _register()
