# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Canonical hardware capability probe — GPU/CPU/RAM + display GPU + tier.
# index:
#   imports
#   def probe_scope / def _probed   (one nvidia-smi answer per question within a page read)
#   def _detect_gpus_nvml
#   def _drm_card_bdf
#   def _has_connected_connector
#   def _nvidia_pci_bdf_to_index
#   def _display_gpu_indices_linux
#   def _detect_display_gpu_index_linux
#   def _detect_display_gpu_index_macos
#   def is_display_gpu
#   def display_gpu_servable
#   def capabilities
#   def is_servable
#   def recommended_tier
#   def recommended_device
# AGENT_HEADER_END -->
"""Canonical hardware capability probe — GPU/CPU/RAM + display GPU + tier.

Promoted from ``okuro.embed.detect`` (P0 of the local-inference plan) so the
single hardware/capability authority is shared, not embed-specific. Consumed
by embeddings today; the inference broker, model-catalog ranking, and tier
resolution are the next consumers — all read one probe, no per-subsystem
nvidia-smi calls.

``capabilities()`` returns a JSON-friendly host summary. Two separate things
are recorded per GPU, and they must not be confused:

* ``is_display`` — a FACT: this GPU drives a monitor.
* ``servable`` — a POLICY: okuro may place model serving on it. A non-display
  GPU is always servable. A display GPU is servable when it is a workstation
  workhorse (``_DISPLAY_SERVABLE_MIN_GB`` or more — a 48 GB card that happens to
  drive the desktop must not be locked out) or when the ``inference.display_gpu``
  convention says ``allow``; ``deny`` locks every display GPU out. A servable
  display GPU carries ``reserve_gb`` that fit decisions keep free for the desktop.

Always-on services are stricter: ``recommended_device`` (embeddings) still
**never auto-selects the display GPU**. Auto-selecting it for embeddings is what
caused months of Chrome GPU-process freezes on the reference host through
2026-05-10. The onboarding picker may override it (with a warning); auto
resolution may not.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import functools
import logging
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from okuro.system import nvml

logger = logging.getLogger("okuro.capability")

#: The answers the GPU driver gave inside the current :func:`probe_scope`.
_PROBES: "contextvars.ContextVar[Optional[dict]]" = contextvars.ContextVar(
    "okuro_gpu_probes", default=None)


@contextlib.contextmanager
def probe_scope() -> Iterator[None]:
    """Within the block, each GPU question is put to the driver ONCE.

    A page that answers "what can run here" (the ability map) asks the same
    questions through several layers — the capability probe, the broker's
    room check, the holders list: 12 ``nvidia-smi`` processes for one read, in
    series, each one slow when a GPU is busy loading a model. Inside a scope the
    first answer to a question stands for the rest of that read.

    The scope belongs to the calling context (one request's worker thread) and
    ends with the block: nothing is remembered between reads, so no later read
    — and no admission decision of the broker, which never runs inside a scope
    — can see an old answer. Nested scopes share the outer one."""
    if _PROBES.get() is not None:
        yield
        return
    token = _PROBES.set({})
    try:
        yield
    finally:
        _PROBES.reset(token)


def probed(key: Any, ask: Callable[[], Any]) -> Any:
    """``ask()``, or the answer :func:`probe_scope` already holds for ``key``.
    The answer is copied out, so a caller may change what it gets."""
    memo = _PROBES.get()
    if memo is None:
        return ask()
    if key not in memo:
        memo[key] = ask()
    return copy.deepcopy(memo[key])


def _probed(fn: Callable[[], Any]) -> Callable[[], Any]:
    """:func:`probed` for a probe that takes no arguments."""
    @functools.wraps(fn)
    def wrapper():
        return probed(fn.__qualname__, fn)

    return wrapper


@_probed
def _detect_gpus_nvml() -> list[dict[str, Any]]:
    """Detect NVIDIA GPUs: this process's NVML session (okuro.system.nvml),
    else ``nvidia-smi --query-gpu`` (CSV). Returns ``[]`` when neither can
    answer (no NVIDIA driver: LOW-tier laptops, macOS).
    """
    devs = nvml.devices()
    if devs is not None:
        return [{"index": d.index, "name": d.name, "vram_gb": round(d.total_mib / 1024, 1),
                 "is_display": False} for d in devs]
    if shutil.which("nvidia-smi") is None:
        return []
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("nvidia-smi failed: %s", exc)
        return []

    gpus: list[dict[str, Any]] = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            idx = int(parts[0])
            mib = int(parts[2])
        except ValueError:
            continue
        gpus.append({
            "index": idx,
            "name": parts[1],
            "vram_gb": round(mib / 1024, 1),
            "is_display": False,  # filled in by caller
        })
    return gpus


@_probed
def gpu_memory_free() -> dict[int, float]:
    """Live free VRAM per CUDA index in GB (``{}`` if no driver answers).

    The broker's single-authority admission reads this — not just okuro's own
    lease ledger — so VRAM claimed by non-okuro users (ComfyUI, raw
    tm-inference, Ollama) is respected and never double-booked. Always a fresh
    reading: one NVML call per GPU on this process's session (0.04 ms measured)
    instead of one ``nvidia-smi`` process per call (42 ms, up to 0.5 s, and the
    driver held for the desktop meanwhile) — the broker asks this up to several
    times a second while jobs queue.
    """
    mem = nvml.memory()
    if mem is not None:
        return {i: round(free / 1024, 2) for i, (_total, _used, free) in mem.items()}
    if shutil.which("nvidia-smi") is None:
        return {}
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("nvidia-smi memory.free failed: %s", exc)
        return {}

    free: dict[int, float] = {}
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            free[int(parts[0])] = round(int(parts[1]) / 1024, 2)
        except ValueError:
            continue
    return free


# Known VRAM tenants → cmdline/name substrings. Ordered: first match wins.
# A DISPLAY NAME only — it says what a process probably is, never whose it is.
# Ownership (leased / governed / okuro / desktop / user_program) is decided by
# identity and lease membership in okuro.inference.gpu_truth: a command-line
# guess once labelled a foreign llama-server and okuro-embed as okuro's own
# engine and hid both from `okuro gpu status` (2026-10-01).
# Personal GPU services register theirs via the ``gpu.tenant_patterns``
# convention (list of [name, [substrings...]]); those match FIRST.
def _tenant_patterns() -> list[tuple[str, tuple[str, ...]]]:
    from okuro.yu.conventions import get_convention

    user = [
        (str(name), tuple(str(s) for s in subs))
        for name, subs in (get_convention("gpu.tenant_patterns", []) or [])
    ]
    return user + [
        ("comfyui", ("comfyui", "comfy")),
        ("ollama", ("ollama",)),
    ]


_TENANT_PATTERNS = _tenant_patterns()


def _classify_tenant(cmdline: str, name: str = "") -> str:
    """Map a process cmdline/name to a known tenant label (or the raw name)."""
    hay = f"{cmdline} {name}".lower()
    for tenant, needles in _TENANT_PATTERNS:
        if any(n in hay for n in needles):
            return tenant
    return name or "unknown"


def _read_cmdline(pid: int) -> str:
    """Full command line for a pid (/proc), '' if unreadable."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _parse_compute_apps(uuid_index: dict[str, int], compute_csv: str,
                        cmdline_fn=_read_cmdline) -> dict[int, list[dict]]:
    """Pure parse of nvidia-smi compute-apps CSV → per-index tenant list.

    A use printed as ``[N/A]`` keeps its row — dropping it made the process
    vanish — with ``used_known: False`` (``nvml.fill_unknown``, slotline E2)."""
    result: dict[int, list[dict]] = {}
    for line in compute_csv.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        gpu_uuid, pid_s, name, used_s = parts[0], parts[1], parts[2], parts[3]
        idx = uuid_index.get(gpu_uuid)
        if idx is None:
            continue
        try:
            pid = int(pid_s)
        except ValueError:
            continue
        try:
            used_mb: Optional[int] = int(used_s)
        except ValueError:
            used_mb = None
        result.setdefault(idx, []).append({
            "pid": pid, "name": name, "used_mb": used_mb,
            "tenant": _classify_tenant(cmdline_fn(pid), name),
        })
    for rows in result.values():
        nvml.fill_unknown(rows)
    return result


def gpu_processes() -> dict[int, list[dict]]:
    """Per-CUDA-index compute processes holding VRAM, each tenant-classified.

    ``{index: [{pid, name, tenant, used_mb}, ...]}``. Names non-okuro tenants
    (user-registered services / comfyui / ollama) so the broker can report WHAT
    holds a GPU, not only the aggregate free VRAM. ``{}`` if no driver answers.
    """
    procs = nvml.processes()
    if procs is not None:
        return {g: [{"pid": p["pid"], "name": p["name"], "used_mb": p["used_mb"],
                     "used_known": p.get("used_known", True),
                     "tenant": _classify_tenant(_read_cmdline(p["pid"]), p["name"])}
                    for p in rows if "C" in p["type"]]
                for g, rows in procs.items() if any("C" in p["type"] for p in rows)}
    if shutil.which("nvidia-smi") is None:
        return {}
    try:
        idx_out = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
        apps_out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,process_name,used_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("nvidia-smi compute-apps failed: %s", exc)
        return {}

    uuid_index: dict[str, int] = {}
    for line in idx_out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            try:
                uuid_index[parts[1]] = int(parts[0])
            except ValueError:
                continue
    return _parse_compute_apps(uuid_index, apps_out)


_BDF_RE = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]")


def _drm_card_bdf(card_dir: Path) -> Optional[str]:
    """Return the *device's own* PCI BDF, not its parent bridge.

    /sys/class/drm/cardN/device resolves through any number of PCIe
    bridges, e.g.
    ``/sys/devices/pci0000:00/0000:00:02.1/0000:03:00.0/0000:04:00.0/0000:05:00.0``.
    The card's own BDF is the LAST element in that chain. Earlier
    iterations of this code took the first match and silently mapped
    every NVIDIA GPU on the reference host to the same upstream bridge — which
    no nvidia-smi BDF would ever match.
    """
    device_link = card_dir / "device"
    if not device_link.is_symlink():
        return None
    try:
        real = os.path.realpath(str(device_link))
    except OSError:
        return None
    matches = _BDF_RE.findall(real)
    return matches[-1].lower() if matches else None


def _has_connected_connector(card_dir: Path) -> bool:
    """True iff any of the card's DP/HDMI/eDP subnodes reports ``connected``.

    /sys/class/drm exposes connector siblings as ``cardN-<TYPE>-<id>``
    (e.g. ``card1-DP-4``). A monitor plugged in registers as
    ``status=connected``; the other connectors stay ``disconnected``.
    This is the single reliable signal for "is this GPU driving a
    display right now" on a headless-capable Linux box.
    """
    parent = card_dir.parent
    name = card_dir.name
    for connector in parent.glob(f"{name}-*"):
        status_file = connector / "status"
        if not status_file.exists():
            continue
        try:
            if status_file.read_text().strip() == "connected":
                return True
        except OSError:
            continue
    return False


@_probed
def _nvidia_pci_bdf_to_index() -> dict[str, int]:
    """Map normalised PCI BDF (``0000:01:00.0``) → CUDA index."""
    devs = nvml.devices()
    if devs is not None:
        return {d.bus_id: d.index for d in devs}
    if shutil.which("nvidia-smi") is None:
        return {}
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,pci.bus_id",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("nvidia-smi pci query failed: %s", exc)
        return {}

    mapping: dict[str, int] = {}
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            idx = int(parts[0])
        except ValueError:
            continue
        bdf = parts[1].lower()
        # nvidia-smi reports BDFs as "00000000:01:00.0"; trim the
        # leading domain pad to match /sys's "0000:01:00.0".
        if bdf.startswith("00000000:"):
            bdf = "0000:" + bdf.split(":", 1)[1]
        mapping[bdf] = idx
    return mapping


def _display_gpu_indices_linux() -> set[int]:
    """CUDA indices currently driving an actively-connected monitor."""
    drm_root = Path("/sys/class/drm")
    if not drm_root.exists():
        return set()
    bdf_to_idx = _nvidia_pci_bdf_to_index()
    if not bdf_to_idx:
        return set()
    display_indices: set[int] = set()
    for card in drm_root.glob("card[0-9]*"):
        # Skip the connector subnodes (cardN-DP-...); only consider top-level cards.
        if "-" in card.name:
            continue
        bdf = _drm_card_bdf(card)
        if bdf is None or bdf not in bdf_to_idx:
            continue
        if _has_connected_connector(card):
            display_indices.add(bdf_to_idx[bdf])
    return display_indices


def _detect_display_gpu_index_linux() -> Optional[int]:
    """Lowest CUDA index that's currently driving a display (or None)."""
    indices = _display_gpu_indices_linux()
    return min(indices) if indices else None


def _detect_display_gpu_index_macos() -> Optional[int]:
    """On macOS, the Apple-Silicon iGPU is always the display.

    okuro doesn't run on Intel Macs in any meaningful way (no CUDA path),
    so the simple rule "if there's a GPU, GPU 0 is display" holds.
    """
    return 0


def is_display_gpu(idx: int, *, system: Optional[str] = None) -> bool:
    """True if CUDA index ``idx`` currently drives the user's display."""
    sys_ = system or platform.system()
    if sys_ == "Darwin":
        display = _detect_display_gpu_index_macos()
    else:
        display = _detect_display_gpu_index_linux()
    return display is not None and display == idx


# A display GPU this large is a workstation card that drives the desktop as a
# side job, not a laptop GPU the desktop depends on. Laptop GPUs top out at
# 24 GB; 32 GB and up are desktop/workstation cards.
_DISPLAY_SERVABLE_MIN_GB = 32.0
# VRAM kept free for the desktop on a servable display GPU (measured idle
# desktop use on the reference host's 48 GB display card: ~2 GB).
_DISPLAY_RESERVE_GB = 3.0


def _display_convention(key: str, default: Any) -> Any:
    try:
        from okuro.yu.conventions import get_convention

        return get_convention(key, default)
    except Exception:  # noqa: BLE001 — detection must never fail on config
        return default


def display_gpu_servable(gpu: dict[str, Any]) -> bool:
    """May okuro place model serving on this display GPU?

    Convention ``inference.display_gpu``: ``auto`` (default — servable iff the
    card has ``_DISPLAY_SERVABLE_MIN_GB`` or more), ``allow`` or ``deny``.
    """
    policy = str(_display_convention("inference.display_gpu", "auto")).strip().lower()
    if policy == "allow":
        return True
    if policy == "deny":
        return False
    return float(gpu.get("vram_gb", 0) or 0) >= _DISPLAY_SERVABLE_MIN_GB


def is_servable(gpu: dict[str, Any]) -> bool:
    """Policy flag of a capabilities() GPU row.

    Rows built before the ``servable`` field existed (fixtures, cached
    detections) fall back to the old rule: non-display only.
    """
    if "servable" in gpu:
        return bool(gpu["servable"])
    return not gpu.get("is_display")


def _cpu_cores() -> int:
    return os.cpu_count() or 1


def _ram_gb() -> float:
    try:
        import psutil
        return round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        # /proc/meminfo fallback (Linux); return 0 if unavailable.
        try:
            with open("/proc/meminfo") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        kib = int(line.split()[1])
                        return round(kib / (1024 ** 2), 1)
        except OSError:
            pass
        return 0.0


def capabilities() -> dict[str, Any]:
    """Inspect the host and return a JSON-friendly summary.

    Shape (mirrors plan v2 schema):

        {
          "system": "Linux" | "Darwin" | "Windows",
          "display_gpu_index": int | None,
          "gpus": [
              {"index": int, "name": str, "vram_gb": float, "is_display": bool,
               "servable": bool, "reserve_gb": float},
              ...
          ],
          "cpu_cores": int,
          "ram_gb": float,
        }
    """
    sys_ = platform.system()
    gpus = _detect_gpus_nvml()
    display_indices: set[int]
    if sys_ == "Darwin":
        macos_idx = _detect_display_gpu_index_macos()
        display_indices = {macos_idx} if (macos_idx is not None and gpus) else set()
    else:
        display_indices = _display_gpu_indices_linux() if gpus else set()
    reserve = float(_display_convention("inference.display_reserve_gb", _DISPLAY_RESERVE_GB))
    for g in gpus:
        g["is_display"] = g["index"] in display_indices
        g["servable"] = (not g["is_display"]) or display_gpu_servable(g)
        g["reserve_gb"] = reserve if g["is_display"] else 0.0
    display_idx = min(display_indices) if display_indices else None
    return {
        "system": sys_,
        "display_gpu_index": display_idx,
        "display_gpu_indices": sorted(display_indices),
        "gpus": gpus,
        "cpu_cores": _cpu_cores(),
        "ram_gb": _ram_gb(),
    }


# The VRAM an always-on model's GPU must have (recommended_device). It is a
# device-fit rule, not a tier: tiers come from the edition (ai_models.model_for).
_HIGH_TIER_VRAM_THRESHOLD_GB = 8.0


def recommended_tier(detection: dict[str, Any]) -> str:
    """The embedding tier (``low`` | ``high``) this host's edition gives.

    Not a ladder of its own: it asks ``ai_models.model_for`` — the one rule for
    every local capability — so ``high`` needs the advanced/pro edition AND a
    device from :func:`recommended_device`.
    """
    from okuro.ai_models.model_for import EMBEDDINGS, model_for

    return model_for(EMBEDDINGS, detection).level


def _visible_cuda_ordinal(global_index: int) -> Optional[int]:
    """Map a global NVML index → this process's local CUDA ordinal.

    nvidia-smi (the detection source) reports GLOBAL indices and ignores
    ``CUDA_VISIBLE_DEVICES``. But CUDA runtimes (torch, CTranslate2) index
    devices RELATIVE to that env var: with ``CUDA_VISIBLE_DEVICES=1`` the sole
    visible GPU is local ordinal ``0``, not ``1``. Returning the global index
    unchanged makes ``cuda:1`` raise "invalid device ordinal" inside a pinned
    process. Translate here so the two namespaces reconcile.

    Returns ``None`` when the chosen GPU is not exposed to this process (or the
    var lists UUIDs we can't resolve) — callers should then keep scanning / fall
    back to CPU rather than emit an ordinal the runtime will reject.
    """
    cvd = os.environ.get("CUDA_VISIBLE_DEVICES")
    if cvd is None or cvd.strip() == "":
        return global_index  # unset/empty-unset → global == local
    entries = [e.strip() for e in cvd.split(",") if e.strip() != ""]
    try:
        return entries.index(str(global_index))
    except ValueError:
        # global_index not in the visible set, or entries are UUIDs, not ints.
        return None


def recommended_device(detection: dict[str, Any]) -> str:
    """First non-display GPU with >=8 GB VRAM; else ``cpu``.

    The display GPU is NEVER auto-selected. This is a hard rule: the
    onboarding picker is allowed to override it (with a warning), but
    auto-resolution may not.

    The emitted ordinal is process-LOCAL — it honours ``CUDA_VISIBLE_DEVICES``
    so a service pinned to one GPU (e.g. the orchestrator's ``=1``) gets the
    ordinal its CUDA runtime actually sees, not the global NVML index.
    """
    for g in detection.get("gpus", []):
        if g.get("is_display"):
            continue
        if float(g.get("vram_gb", 0)) >= _HIGH_TIER_VRAM_THRESHOLD_GB:
            local = _visible_cuda_ordinal(int(g["index"]))
            if local is not None:
                return f"cuda:{local}"
    if platform.system() == "Darwin":
        return "mps"
    return "cpu"
