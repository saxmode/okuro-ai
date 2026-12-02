# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Placement planner — where (and how) THIS host can serve a bundle:
#          fitting.fit()'s placement space narrowed to servable GPUs the
#          engine binary can run on, ranked fast → usable → slow, sized by
#          the MEASURED VRAM when activation recorded one, and turned into
#          the broker's admission options + the engine flags that realise it.
# index:
#   constants (engine modes, speed order)
#   class EnginePlacement
#   engine capability   gpu_compute_caps / engine_cuda_archs / arch_supports
#                       engine_gpus
#   subject             subject_for (bundle → fitting.Subject)
#   planning            plan / speed_first / single_gpu / choose_serving_ctx / measured_gb
# AGENT_HEADER_END -->
"""Placement planner.

``fitting.fit()`` already evaluates every way a model could run on this box —
one GPU, a tensor split, GPU layers + RAM, MoE expert offload, CPU. It answers
"could it run", from arithmetic. Serving needs two more answers:

- **may okuro put it there** — only GPUs ``capability.is_servable`` allows,
  sized to ``vram − reserve_gb`` (the desktop's share of a display card);
- **can THIS engine binary run there** — a llama.cpp built with
  ``CMAKE_CUDA_ARCHITECTURES=89`` carries sm_89 kernels only and cannot start
  on a GPU of another CUDA major (measured: RTX PRO 4000 Blackwell = 12.0).
  The binary's own kernel list (``cuobjdump --list-elf`` on its
  ``libggml-cuda``) is read once and cached; a placement that includes a GPU
  the binary has no kernels for — a split across both cards included — is
  dropped. Unknown (no cuobjdump, no CUDA lib, another engine) means allowed:
  activation's per-GPU start results still catch a failure after the fact.

A surviving placement becomes the broker admission option ``{gpu: need_gb}``
(:attr:`EnginePlacement.option`) and the flags ``build_command`` adds:
``CUDA_VISIBLE_DEVICES`` for its GPUs, ``--tensor-split`` for a split,
``--n-gpu-layers N`` for partial offload, ``--n-cpu-moe N`` for MoE offload.

Admission size: activation's ``qualification.measured_vram_gb`` when the
placement is the single-GPU one it measured at the same context, else fit's
estimate for that placement.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Optional

from okuro.ai_models import fitting as F

log = logging.getLogger("okuro.inference.placement")

#: The smallest context okuro serves a text model at (unless the model's own
#: context is smaller). 8192, not 4096: activation's own checks send a
#: 2048-token throughput completion and a 4096-token tool round trip on top of
#: the prompt, so a 4096 context cannot even pass okuro's test honestly, and a
#: tool-using chat turn (system prompt + tool schemas) routinely exceeds 4k.
MIN_SERVING_CTX = 8192

#: Placement modes each engine can realise with flags okuro knows it accepts.
_ENGINE_MODES = {
    "llama-server": {F.MODE_SINGLE, F.MODE_SPLIT, F.MODE_OFFLOAD, F.MODE_MOE},
    "llama-cpp-python": {F.MODE_SINGLE},
    "vllm": {F.MODE_SINGLE},
}
#: engine_args keys that pin the layout themselves — such a bundle is served
#: only as its recipe says (single GPU), never re-laid-out by the planner.
_LAYOUT_ARGS = ("n-gpu-layers", "ngl", "tensor-split", "ts", "n-cpu-moe", "cpu-moe",
                "split-mode", "sm", "main-gpu", "mg", "device", "dev")
_SPEED = {F.SPEED_FAST: 0, F.SPEED_USABLE: 1, F.SPEED_SLOW: 2}


@dataclass(frozen=True)
class EnginePlacement:
    """One way to serve a bundle here, as the broker and the engine need it."""

    mode: str
    gpus: tuple[int, ...]
    need_gb: dict = field(default_factory=dict)  # gpu -> admission GB
    speed: str = F.SPEED_FAST
    tensor_split: tuple[float, ...] = ()
    n_gpu_layers: Optional[int] = None
    n_cpu_moe: Optional[int] = None
    measured: bool = False
    offloaded_pct: float = 0.0
    why: str = ""

    @property
    def option(self) -> dict[int, float]:
        return {int(g): round(float(v), 2) for g, v in self.need_gb.items()}

    @property
    def primary_gpu(self) -> int:
        return min(self.gpus)

    def label(self) -> str:
        where = "+".join(f"gpu{g}" for g in self.gpus)
        return f"{self.mode} {where} {sum(self.need_gb.values()):.1f} GB" + (
            " (measured)" if self.measured else "")

    def to_dict(self) -> dict:
        return {"mode": self.mode, "gpus": list(self.gpus), "need_gb": self.option,
                "speed": self.speed, "tensor_split": list(self.tensor_split),
                "n_gpu_layers": self.n_gpu_layers, "n_cpu_moe": self.n_cpu_moe,
                "measured": self.measured}


# ---------------------------------------------------------------------------
# Engine capability
# ---------------------------------------------------------------------------

_CAPS_CACHE: dict = {}
_ARCH_CACHE: dict = {}


def gpu_compute_caps() -> dict[int, str]:
    """CUDA compute capability per GPU index (``{0: "8.9"}``), ``{}`` if unknown."""
    if "caps" in _CAPS_CACHE:
        return dict(_CAPS_CACHE["caps"])
    from okuro.system import nvml

    devs = nvml.devices()
    if devs is not None:
        caps = {d.index: d.compute_cap for d in devs if d.compute_cap}
        _CAPS_CACHE["caps"] = caps
        return dict(caps)
    caps: dict[int, str] = {}
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=index,compute_cap", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=5, check=True).stdout
            for line in out.strip().splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2 and re.fullmatch(r"\d+\.\d+", parts[1]):
                    caps[int(parts[0])] = parts[1]
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            log.debug("compute_cap query failed: %s", exc)
    _CAPS_CACHE["caps"] = caps
    return dict(caps)


def _cuda_lib_for(binary: str) -> Optional[Path]:
    """The llama.cpp CUDA backend library next to (or linked by) ``binary``."""
    real = Path(os.path.realpath(binary))
    for cand in sorted(real.parent.glob("libggml-cuda.so*")):
        return cand
    try:
        out = subprocess.run(["ldd", str(real)], capture_output=True, text=True,
                             timeout=10).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    for line in out.splitlines():
        if "libggml-cuda" in line and "=>" in line:
            path = line.split("=>", 1)[1].strip().split(" ", 1)[0]
            if path and Path(path).exists():
                return Path(path)
    return None


def _cuobjdump() -> Optional[str]:
    found = shutil.which("cuobjdump")
    if found:
        return found
    for base in ("/usr/local/cuda/bin", *sorted(str(p) for p in Path("/usr/local").glob("cuda-*/bin"))):
        cand = Path(base) / "cuobjdump"
        if cand.exists():
            return str(cand)
    return None


def engine_cuda_archs(engine: Optional[str]) -> Optional[frozenset[str]]:
    """SASS architectures (``{"sm_89"}``) the engine can serve, or None when
    that cannot be read (then every servable GPU is allowed).

    For llama-server this is the union over every configured build
    (llama_builds): the default binary plus e.g. a Blackwell build — the
    engine picks, per placement, a build that carries the GPU's kernels."""
    if engine != "llama-server":
        return None
    from okuro.inference import llama_builds

    blds = llama_builds.builds()
    if not blds:
        return None
    if len(blds) > 1:
        return llama_builds.union_archs(blds)
    binary = blds[0].path
    lib = _cuda_lib_for(binary)
    if lib is None:
        return None
    return lib_cuda_archs(lib)


def lib_cuda_archs(lib: Path) -> Optional[frozenset[str]]:
    """SASS archs of one ``libggml-cuda`` (cuobjdump, cached by mtime)."""
    try:
        key = (str(lib), lib.stat().st_mtime)
    except OSError:
        return None
    if key in _ARCH_CACHE:
        return _ARCH_CACHE[key]
    tool = _cuobjdump()
    archs: Optional[frozenset[str]] = None
    if tool:
        try:
            out = subprocess.run([tool, "--list-elf", str(lib)], capture_output=True,
                                 text=True, timeout=120).stdout
            found = set(re.findall(r"\.(sm_\d+[a-z]?)\.", out))
            archs = frozenset(found) if found else None
        except (subprocess.SubprocessError, OSError) as exc:
            log.debug("cuobjdump failed on %s: %s", lib, exc)
    _ARCH_CACHE[key] = archs
    return archs


def arch_supports(archs: Optional[Iterable[str]], compute_cap: Optional[str]) -> bool:
    """Can a binary carrying ``archs`` kernels run on a GPU of ``compute_cap``?

    SASS runs on the same CUDA major with an equal or newer minor (sm_86 code
    runs on 8.9, sm_89 code does not run on 12.0). Unknown on either side is
    allowed.
    """
    if archs is None or not compute_cap:
        return True
    try:
        major, minor = (int(x) for x in compute_cap.split(".", 1))
    except ValueError:
        return True
    for a in archs:
        m = re.fullmatch(r"sm_(\d+?)(\d)([a-z]?)", a)
        if not m:
            continue
        a_major, a_minor = int(m.group(1)), int(m.group(2))
        if a_major == major and a_minor <= minor:
            return True
    return False


def engine_gpus(engine: Optional[str], detection: dict, *, caps: Optional[dict] = None,
                archs: Optional[Iterable[str]] = ..., exclude: Iterable[int] = ()) -> list[dict]:
    """Servable GPU rows of ``detection`` the engine binary can run on."""
    from okuro.capability import is_servable

    if archs is ...:
        archs = engine_cuda_archs(engine)
    caps = gpu_compute_caps() if caps is None else caps
    skip = {int(g) for g in exclude}
    out = []
    for g in (detection or {}).get("gpus", []) or []:
        idx = int(g.get("index", 0))
        if idx in skip or not is_servable(g):
            continue
        if not arch_supports(archs, caps.get(idx)):
            continue
        out.append(g)
    return out


# ---------------------------------------------------------------------------
# Subject
# ---------------------------------------------------------------------------

def _weights_file(bundle) -> Optional[Path]:
    ggufs = [f for f in (bundle.files or []) if f.name.lower().endswith(".gguf")]
    if not ggufs or bundle.path is None:
        return None
    ggufs.sort(key=lambda f: (getattr(f, "role", None) != "weights", f.name))
    return Path(bundle.path) / "files" / ggufs[0].name


def subject_for(bundle, ctx: Optional[int] = None) -> F.Subject:
    """A fitting.Subject for a bundle at ``ctx`` (default: its own context).

    Attention dims come from the GGUF header when readable, else from the
    prompting block's constraints (the same dims ``Bundle.vram_gb`` uses), so
    the KV term is exact either way.
    """
    m = re.match(r"(\d+(?:\.\d+)?)", getattr(bundle, "parameters", None) or "")
    weights = _weights_file(bundle)
    s = F.Subject(
        kind="bundle", subject_id=bundle.id, name=bundle.display_name or bundle.id,
        size_gb=float(getattr(bundle, "size_gb", 0.0) or 0.0), quant=bundle.quant,
        params_total_b=float(m.group(1)) if m else None,
        context=int(ctx or bundle.context_length or F.DEFAULT_CONTEXT),
        gguf_path=str(weights) if weights is not None and weights.exists() else None,
    )
    if s.dims() is None:
        c = ((bundle.prompting or {}).get("constraints") or {})
        dims = {k: c[k] for k in ("n_layers", "n_kv_heads", "head_dim", "kv_layout",
                                  "expert_count", "expert_used_count") if c.get(k)}
        if dims:
            s._dims = dims
    F._refine_from_header(s)
    return s


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def measured_gb(bundle, ctx: Optional[int]) -> Optional[float]:
    """Activation's measured single-GPU VRAM, if it was measured at ``ctx``."""
    q = getattr(bundle, "qualification", None) or {}
    meas = q.get("measured_vram_gb")
    if not meas or q.get("activated") is not True:
        return None
    if ctx is not None and q.get("serving_ctx") and int(q["serving_ctx"]) != int(ctx):
        return None
    if (q.get("placement") or {}).get("mode", F.MODE_SINGLE) != F.MODE_SINGLE:
        return None
    return float(meas)


def admissible_capacity_gb(g: dict) -> float:
    """What the broker will EVER grant on this card: ``vram − reserve − headroom``.

    ONE number for the planner and the broker. The planner used to size
    against ``vram − reserve`` (45.0 GB on GPU0) while the broker admits only
    up to ``capacity − headroom`` (43.0 GB, broker.py ``acquire``): a model
    planned at 43.8 GB was then refused with "can never fit" on every try
    (llama-3.3-70b, qwen3-coder-next, deepseek-r1-32b, 2026-09-26).
    """
    from okuro.inference.broker import _DEFAULT_HEADROOM_GB

    return (float(g.get("vram_gb", 0) or 0) - float(g.get("reserve_gb", 0) or 0)
            - _DEFAULT_HEADROOM_GB)


def resident_gb(broker, *, free: Optional[dict] = None,
                detection: Optional[dict] = None) -> dict[int, float]:
    """VRAM per card held NOW by processes okuro can neither wait for nor free.

    ``used − okuro's own leases − governed tenants (ComfyUI /free) − the
    display reserve``. On this machine that is okuro-embed's 1.4 GiB on GPU1
    (measured 2026-09-26): the planner, sizing against the empty card, put a
    split's GPU1 share at 21.8 GiB, which the broker could never admit next to
    it — an endless wait, the same class as the capacity mismatch. A broker
    without ``tenants_report`` (a test double) yields ``{}``.

    An okuro lease counts with what its holder really USES (``attributed_gb``,
    gpu_truth) when that is known, its booking otherwise: subtracting the
    booking of a runtime booked at 2.22 GB while using 0.22 GB hid okuro-embed's
    1.72 GB from this sum (0.19 GB "resident", measured 2026-11-01).

    A lease that STAYS — a RESIDENT one (gpu_hold: okuro-embed) or a standing
    one — is never room: it counts at ``max(booking, use)``, as admission
    counts it (broker ``_reach``: only those two are never taken as gone).
    Since slotline step 3a okuro-embed holds a resident lease booked 5.0 GB
    (peak 4.0 + 1 GiB) while using ~1.5 GB between bursts; reclaiming its use
    put a Qwen3-Coder-Next split's GPU1 share at 18.0 GB against the 16.9 GB
    admission grants beside it — "can never fit" on every try (2026-11-29).
    """
    if not hasattr(broker, "tenants_report"):
        return {}
    from okuro.inference.broker import RESIDENT, STANDING_PREFIX

    def _stays(ln: dict) -> bool:
        return (ln.get("tier") == RESIDENT
                or str(ln.get("model_id") or "").startswith(STANDING_PREFIX))

    try:
        if detection is None:
            from okuro.capability import capabilities

            detection = capabilities()
        if free is None:
            from okuro.capability import gpu_memory_free

            free = gpu_memory_free()
        tenants = broker.tenants_report()
    except Exception:  # noqa: BLE001 — unreadable = assume nothing resident
        return {}
    out: dict[int, float] = {}
    for g in (detection or {}).get("gpus", []) or []:
        idx = int(g["index"])
        if free.get(idx) is None:
            continue
        used = float(g.get("vram_gb", 0) or 0) - float(free[idx])
        t = tenants.get(idx) or {}
        leases = t.get("okuro_leases") or []
        reclaim = sum(float(ln["attributed_gb"]) if ln.get("attributed_gb") is not None
                      else float(ln.get("vram_gb") or 0) for ln in leases if not _stays(ln))
        reclaim += sum(float(p.get("used_mb") or 0) / 1024 for p in t.get("external") or []
                       if p.get("governed"))
        # a staying lease: its real use (in ``used``) is replaced by what
        # admission counts; its use unknown = nothing taken out (never room)
        stays = sum(max(float(ln.get("vram_gb") or 0), float(ln.get("attributed_gb") or 0))
                    - float(ln.get("attributed_gb") or 0) for ln in leases if _stays(ln))
        out[idx] = round(max(0.0, used - reclaim + stays
                             - float(g.get("reserve_gb", 0) or 0)), 2)
    return out


def _hardware(gpus: list[dict], ram: Optional[tuple] = None,
              resident: Optional[dict] = None) -> F.Hardware:
    total, avail = ram if ram is not None else F._ram_meminfo()
    res = resident or {}
    return F.Hardware(
        gpus=tuple(F.GPU(index=int(g["index"]), name=f"gpu{int(g['index'])}",
                         total_gb=admissible_capacity_gb(g) - float(res.get(int(g["index"]), 0.0)))
                   for g in sorted(gpus, key=lambda g: (-float(g.get("vram_gb", 0) or 0),
                                                        int(g["index"])))),
        ram_total_gb=total, ram_available_gb=avail, cpu_threads=os.cpu_count() or 0,
        now_known=False)


def _idx(name: str) -> int:
    return int(name[3:])


def _realise(p: dict, *, engine: str, n_layers: Optional[int], measured: Optional[float],
             pins_layout: bool) -> Optional[EnginePlacement]:
    mode = p["mode"]
    if mode not in _ENGINE_MODES.get(engine, {F.MODE_SINGLE}):
        return None
    if pins_layout and mode != F.MODE_SINGLE:
        return None
    detail = {_idx(n): float(v) for n, v in (p.get("vram_detail") or {}).items()}
    if not detail:
        return None
    gpus = tuple(sorted(detail))
    split: tuple[float, ...] = ()
    ngl = cpu_moe = None
    is_measured = False
    if mode == F.MODE_SINGLE and measured is not None:
        detail = {gpus[0]: measured}
        is_measured = True
    if len(gpus) > 1:
        tot = sum(detail.values()) or 1.0
        split = tuple(round(detail[g] / tot, 3) for g in gpus)
    if mode == F.MODE_OFFLOAD:
        if not n_layers:
            return None  # cannot say how many layers stay on the GPU
        ngl = max(1, int(n_layers * (1.0 - float(p.get("offloaded_pct", 0)) / 100.0)))
    if mode == F.MODE_MOE:
        if not n_layers:
            return None
        cpu_moe = int(n_layers)  # every expert FFN in RAM; attention stays resident
    return EnginePlacement(mode=mode, gpus=gpus, need_gb=detail, speed=p["speed_class"],
                           tensor_split=split, n_gpu_layers=ngl, n_cpu_moe=cpu_moe,
                           measured=is_measured,
                           offloaded_pct=float(p.get("offloaded_pct", 0.0) or 0.0),
                           why=p.get("why", ""))


def plan(bundle, *, ctx: Optional[int] = None, detection: Optional[dict] = None,
         exclude_gpus: Iterable[int] = (), prefer_gpu: Optional[int] = None,
         caps: Optional[dict] = None, archs=..., subject: Optional[F.Subject] = None,
         ram: Optional[tuple] = None, resident: Optional[dict] = None) -> list[EnginePlacement]:
    """Every placement this host can serve ``bundle`` with at ``ctx``, best first.

    Idle-capacity feasibility (``fits_idle``) only — whether it fits NOW is the
    broker's call, which waits for it. CPU-only is not a GPU admission and is
    not offered.
    """
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    ctx = int(ctx or bundle.context_length or F.DEFAULT_CONTEXT)
    gpus = engine_gpus(bundle.engine, detection, caps=caps, archs=archs, exclude=exclude_gpus)
    if not gpus:
        return []
    s = subject or subject_for(bundle, ctx)
    s.context = ctx
    meas = measured_gb(bundle, ctx)
    dims = s.dims() or {}
    pins = any(k in (bundle.engine_args or {}) for k in _LAYOUT_ARGS)
    out: list[EnginePlacement] = []
    result = F.fit(s, _hardware(gpus, ram, resident))
    for p in result.get("placements", []):
        if not p.get("fits_idle") or p["mode"] == F.MODE_CPU:
            continue
        ep = _realise(p, engine=bundle.engine, n_layers=dims.get("n_layers"), measured=meas,
                      pins_layout=pins)
        if ep is not None:
            out.append(ep)
    if not out and not result.get("placements"):
        # fit could not size it (no file size, no params): the manifest's own
        # estimate, one GPU at a time, rather than nothing at all.
        need = meas if meas is not None else float(bundle.vram_gb or 0)
        if need > 0:
            for g in gpus:
                cap = admissible_capacity_gb(g)
                if need <= cap:
                    out.append(EnginePlacement(mode=F.MODE_SINGLE, gpus=(int(g["index"]),),
                                               need_gb={int(g["index"]): need},
                                               measured=meas is not None,
                                               why="manifest estimate (fit had no size)"))
    # fast → usable → slow; within a class the smaller footprint; the GPU the
    # model was activated on first among equals.
    out.sort(key=lambda e: (_SPEED.get(e.speed, 9), len(e.gpus),
                            0 if prefer_gpu is not None and e.gpus == (int(prefer_gpu),) else 1,
                            round(sum(e.need_gb.values()), 1)))
    return out


def speed_first(placements: list) -> list:
    """Only the fastest speed class that exists, best first (Q4, 2026-09-26).

    The broker grants the FIRST option that fits NOW. Offered a list that
    runs from one card at GPU speed down to an expert/layer offload into
    system RAM, it granted the offload the moment the card was busy —
    measured 2026-09-28: Ornith-35B came up as ``moe-expert-offload gpu1`` at
    5.2 tok/s while its one-card placement (160.5 tok/s) only needed an idle
    engine evicted. So when a GPU-speed placement exists, the slower ones are
    not offered: the request waits its turn (and evicts idle engines) for
    the fast one. Offload stays available when nothing faster exists.
    """
    best = min((_SPEED.get(getattr(p, "speed", F.SPEED_FAST), 9) for p in placements),
               default=None)
    if best is None:
        return list(placements)
    return [p for p in placements if _SPEED.get(getattr(p, "speed", F.SPEED_FAST), 9) == best]


def single_gpu(bundle, gpu_index: int, *, ctx: Optional[int] = None) -> EnginePlacement:
    """The one-GPU placement on an explicitly chosen card (probe ``--gpu``).

    No engine or servable gate — an explicit choice is honoured — but the same
    sizing: measured when present, fit's single-GPU estimate, else the
    manifest estimate.
    """
    ctx = int(ctx or bundle.context_length or F.DEFAULT_CONTEXT)
    meas = measured_gb(bundle, ctx)
    need = meas
    if need is None:
        s = subject_for(bundle, ctx)
        hw = F.Hardware(gpus=(F.GPU(index=gpu_index, name=f"gpu{gpu_index}", total_gb=1e9),))
        single = [p for p in F.fit(s, hw).get("placements", []) if p["mode"] == F.MODE_SINGLE]
        need = float(single[0]["est_vram_gb"]) if single else float(bundle.vram_gb or 0)
    return EnginePlacement(mode=F.MODE_SINGLE, gpus=(int(gpu_index),),
                           need_gb={int(gpu_index): float(need)}, measured=meas is not None)


def _ctx_ladder(full: int, min_ctx: int) -> list[int]:
    out = [full]
    ctx = 1 << (full.bit_length() - 1)
    if ctx == full:
        ctx //= 2
    while ctx >= min_ctx:
        out.append(ctx)
        ctx //= 2
    return out


def context_floor(bundle) -> int:
    """The context ``bundle`` must be served at, 0 when it declares none
    (``Bundle.context_floor``)."""
    return int(getattr(bundle, "context_floor", None) or 0)


def context_cap(bundle) -> int:
    """The most context ``bundle`` is served at, 0 when it declares none
    (``Bundle.context_cap``)."""
    return int(getattr(bundle, "context_cap", None) or 0)


def preferred_gpu(bundle) -> Optional[int]:
    """The GPU ``bundle`` asks for first (``Bundle.prefer_gpu``), else None."""
    g = getattr(bundle, "prefer_gpu", None)
    return None if g is None else int(g)


def choose_serving_ctx(bundle, *, detection: Optional[dict] = None,
                       exclude_gpus: Iterable[int] = (), min_ctx: int = MIN_SERVING_CTX,
                       caps: Optional[dict] = None, archs=..., ram: Optional[tuple] = None,
                       resident: Optional[dict] = None,
                       ) -> tuple[Optional[int], list[EnginePlacement]]:
    """The serving context for ``bundle`` on this host and its placements.

    PLACEMENT ORDER (owner rule, 2026-09-26) — each step walks the context
    ladder from the bundle's own context down to ``min_ctx`` and takes the
    LARGEST context that works:

    1. **one GPU, fast** — a smaller context on one card beats a split;
    2. **split across GPUs, fast** — only when weights + ``min_ctx`` exceed
       every single card;
    3. **offload to system RAM** (usable/slow) — the context whose best
       placement keeps the most of the model on the GPU;
    4. nothing → ``(None, [])``: the caller's "never fits" verdict.

    Sized against the broker's admissible capacity
    (:func:`admissible_capacity_gb`), not against what is free right now —
    the broker queue waits for the room instead of squeezing the context to
    today's leftovers — minus ``resident`` (:func:`resident_gb`): VRAM held
    by processes okuro can neither wait for nor free. Every step's placements
    are returned best first.

    The ladder never goes below the bundle's ``context_floor``
    (:func:`context_floor`): an engine that exists for its context is
    served at it or not at all.
    """
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    full = int(bundle.context_length or 8192)
    if context_cap(bundle):
        full = min(full, context_cap(bundle))   # a helper is never sized for more
    min_ctx = max(int(min_ctx), min(context_floor(bundle), full))
    ladder = _ctx_ladder(full, min_ctx) if full >= min_ctx else [full]
    unmeasured = replace(bundle, qualification=None)
    subject = subject_for(unmeasured, full)
    plans = [(ctx, plan(unmeasured, ctx=ctx, detection=detection, exclude_gpus=exclude_gpus,
                        caps=caps, archs=archs, subject=subject, ram=ram, resident=resident,
                        prefer_gpu=preferred_gpu(bundle)))
             for ctx in ladder]

    def fast(ps, single: bool) -> list:
        return [p for p in ps if p.speed == F.SPEED_FAST and (len(p.gpus) == 1) == single]

    for single in (True, False):
        for ctx, ps in plans:
            chosen = fast(ps, single)
            if chosen:
                return ctx, chosen + [p for p in ps if p not in chosen]
    fallback: tuple[Optional[int], list] = (None, [])
    best = None
    for ctx, ps in plans:
        if ps:
            key = (_SPEED.get(ps[0].speed, 9), round(ps[0].offloaded_pct))
            if best is None or key < best:
                best, fallback = key, (ctx, ps)
    return fallback


def placement_rule(ctx: Optional[int], placements: list, full: Optional[int]) -> Optional[dict]:
    """Why this context and placement — stamped with the qualification so
    Quick/Best (p5) can read the trade-off instead of re-deriving it."""
    if ctx is None or not placements:
        return None
    top = placements[0]
    step = ("one-gpu" if len(top.gpus) == 1 and top.speed == F.SPEED_FAST else
            "split" if top.speed == F.SPEED_FAST else "offload")
    return {"step": step, "chosen_ctx": ctx, "full_ctx": full,
            "reduced": bool(full and ctx < full), "gpus": list(top.gpus),
            "min_ctx": MIN_SERVING_CTX}


__all__ = ["EnginePlacement", "MIN_SERVING_CTX", "admissible_capacity_gb", "arch_supports",
           "choose_serving_ctx", "context_floor", "placement_rule", "resident_gb",
           "engine_cuda_archs", "engine_gpus", "gpu_compute_caps", "lib_cuda_archs", "measured_gb", "plan",
           "single_gpu", "speed_first", "subject_for"]
