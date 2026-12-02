# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: GPU metrics collector — this process's NVML session, else nvidia-smi XML.
# index: imports | def get_gpu_status | def _from_nvml | def _parse_gpu_element
# AGENT_HEADER_END -->
"""GPU metrics collector — this process's NVML session, else nvidia-smi XML."""

import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional

from okuro.system import nvml
from okuro.system.proc_error import cli_error

# GPU naming — configurable via ~/.okuro/config.yaml in future
GPU_NAMES: dict[int, str] = {}


def get_gpu_status(
    gpu_id: Optional[int] = None,
    include_processes: bool = False,
    gpu_names: dict[int, str] | None = None,
) -> dict:
    """Get GPU status via nvidia-smi XML output.

    Args:
        gpu_id: Specific GPU index. None for all GPUs.
        include_processes: Include running processes on GPU.
        gpu_names: Optional name mapping {0: "GPU0", 1: "GPU1"}.
    """
    names = gpu_names or GPU_NAMES
    from_nvml = _from_nvml(gpu_id, include_processes, names)
    if from_nvml is not None:
        return from_nvml
    cmd = ["nvidia-smi", "-q", "-x"]
    if gpu_id is not None:
        cmd.extend(["-i", str(gpu_id)])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return {
                "error": cli_error("nvidia-smi", proc),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        root = ET.fromstring(proc.stdout)
        # `-i N` returns ONE <gpu>: it is card N, not card 0 (measured
        # 2026-11-06: gpu_id=1 answered "id": 0, "name": "GPU0" with GPU 1's
        # model, so every reader — and okuro's blob — took it for GPU 0).
        gpus = [
            _parse_gpu_element(gpu_elem, gpu_id if gpu_id is not None else i, include_processes, names)
            for i, gpu_elem in enumerate(root.findall("gpu"))
        ]
        return {"gpus": gpus, "timestamp": datetime.now(timezone.utc).isoformat()}

    except FileNotFoundError:
        return {
            "error": "nvidia-smi not found — NVIDIA drivers may not be installed",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except subprocess.TimeoutExpired:
        return {
            "error": "nvidia-smi timed out after 30s",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        return {
            "error": f"Failed to get GPU status: {e}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


def _from_nvml(gpu_id: Optional[int], include_processes: bool,
               names: dict[int, str]) -> Optional[dict]:
    """The same answer from this process's NVML session — no ``nvidia-smi -q
    -x`` (0.25-2.4 s under load, measured). None when NVML cannot answer, so
    the XML path runs exactly as before."""
    rows = nvml.readings()
    if rows is None:
        return None
    if gpu_id is not None:
        rows = [r for r in rows if r.index == int(gpu_id)]
        if not rows:
            return {"error": f"No GPU with index {gpu_id}",
                    "timestamp": datetime.now(timezone.utc).isoformat()}
    procs = (nvml.processes() or {}) if include_processes else {}
    gpus = []
    for r in rows:
        info = {
            "id": r.index,
            "name": names.get(r.index, f"GPU{r.index}"),
            "model": r.name,
            "vram": {
                "total_mb": r.total_mib,
                "used_mb": r.used_mib,
                "free_mb": r.free_mib,
                "utilization_percent": round(r.used_mib / r.total_mib * 100, 1) if r.total_mib > 0 else 0,
            },
            "temperature_c": r.temperature_c or 0,
            "power": {"draw_w": r.power_w or 0.0, "limit_w": r.power_limit_w or 0.0},
            "utilization_percent": r.util_pct or 0,
        }
        if include_processes:
            info["processes"] = [{"pid": str(p["pid"]), "name": p["name"] or "N/A",
                                  "memory_mb": p["used_mb"],
                                  "used_known": p.get("used_known", True)}
                                 for p in procs.get(r.index, [])]
        gpus.append(info)
    return {"gpus": gpus, "timestamp": datetime.now(timezone.utc).isoformat()}


def _parse_gpu_element(
    gpu_elem: ET.Element,
    index: int,
    include_processes: bool,
    names: dict[int, str],
) -> dict:
    def get_text(path: str, default: str = "N/A") -> str:
        elem = gpu_elem.find(path)
        return elem.text.strip() if elem is not None and elem.text else default

    def parse_val(text: str) -> float:
        try:
            return float(text.split()[0])
        except (ValueError, IndexError):
            return 0.0

    model = get_text("product_name")
    mem_total = parse_val(get_text("fb_memory_usage/total", "0 MiB"))
    mem_used = parse_val(get_text("fb_memory_usage/used", "0 MiB"))
    mem_free = parse_val(get_text("fb_memory_usage/free", "0 MiB"))
    temp = parse_val(get_text("temperature/gpu_temp", "0 C"))
    # Newer drivers renamed `power_draw` to `instant_power_draw` /
    # `average_power_draw` (measured 2026-10-03: the XML has no `power_draw`), and
    # the old path then read 0 W on every card. First reading present wins.
    power_draw = next(
        (parse_val(t) for t in (get_text(f"gpu_power_readings/{tag}")
                                for tag in ("power_draw", "instant_power_draw",
                                            "average_power_draw"))
         if t != "N/A"),
        0.0,
    )
    power_limit = parse_val(get_text("gpu_power_readings/current_power_limit", "0 W"))
    gpu_util = parse_val(get_text("utilization/gpu_util", "0 %"))

    info = {
        "id": index,
        "name": names.get(index, f"GPU{index}"),
        "model": model,
        "vram": {
            "total_mb": int(mem_total),
            "used_mb": int(mem_used),
            "free_mb": int(mem_free),
            "utilization_percent": round(mem_used / mem_total * 100, 1) if mem_total > 0 else 0,
        },
        "temperature_c": int(temp),
        "power": {"draw_w": round(power_draw, 1), "limit_w": round(power_limit, 1)},
        "utilization_percent": int(gpu_util),
    }

    if include_processes:
        def used(p: ET.Element) -> tuple[int, bool]:
            # "N/A": the driver cannot report it — 0, marked unknown (slotline E2)
            text = p.findtext("used_memory", "0 MiB").strip()
            head = text.split()[0] if text.split() else ""
            return int(parse_val(text)), head.replace(".", "", 1).isdigit()

        info["processes"] = [
            {
                "pid": p.findtext("pid", "N/A").strip(),
                "name": p.findtext("process_name", "N/A").strip(),
                "memory_mb": used(p)[0],
                "used_known": used(p)[1],
            }
            for p in gpu_elem.findall(".//process_info")
        ]

    return info
