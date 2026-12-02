# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Engine runner — launch/stop an OpenAI-compatible server for a bundle
#          under a broker lease (vLLM + llama-server): acquire (waits in the
#          GPU queue) → load (the GPU's one load slot) → heartbeat → release.
# index:
#   imports
#   constants / default_tier
#   class EngineCommand
#   class EngineStartError (cause, retry_after_s) / EnginePortTaken (transient: two
#   starts shared a port) / EngineStartRefused (BEFORE any lease, start_guard):
#   EngineBackingOff (breaker open) / EngineWeightsMissing (preflight) /
#   EngineOnColdMedia (the weights are on the RAID)
#   def _weights_target / start_files / _args_to_flags / _placement_flags / build_command
#   def _log_tail / _lost_port_race / _scope_refused / _default_spawn
#   class RunningEngine
#   class EngineRunner
#     start / breaker / _preflight_or_raise / _unblocked (breaker per placement) /
#     _remember_failure / _scoped (okuro-runtimes.slice scope) /
#     _options_for / _learned_options (K4 learned peaks) / _reap_stale / _await_health
#     (ready = 2xx + /v1/models lists the bundle + process alive) / _heartbeat_loop / _forget_dead
#     stop / stop_all / get / list_running
# AGENT_HEADER_END -->
"""Engine runner — start/stop an OpenAI-compatible HTTP server for a bundle,
holding a VRAM broker lease for the whole lifetime.

One runner turns a downloaded :class:`~okuro.ai_models.bundle.Bundle` into a
live endpoint the bridge ``local`` provider can call:

- **vLLM** — pro-tier LLM/VLM (safetensors, AWQ). ``--model`` is the bundle's
  ``files/`` dir (HF snapshot layout).
- **llama-server** (llama.cpp) — embeddings + portable/Metal/ROCm GGUF.
  ``--model`` is the single ``.gguf`` weight file; ``--embeddings`` is added
  for the embed capability.

The runner is the *single* thing that binds VRAM, so it is also the single
thing that talks to the broker, and every start is one lease cycle:

1. **acquire** — :meth:`Broker.acquire` with the placement options (planned by
   :mod:`okuro.inference.placement`, or one explicit GPU). It WAITS in the
   GPU's queue up to ``wait_s`` (0 = one attempt) and grants the first option
   that fits, as one lease group across its GPUs.
2. **load** — the grant is in the ``loading`` phase: spawn, wait until
   healthy, then :meth:`Broker.mark_ready` frees the GPU's load slot.
3. **heartbeat** — while the server lives.
4. **release** — on stop, and on every failure path.

Tier follows the bundle's capability (LLM=pinned, embeddings=warm,
media=burst) unless overridden; ``evictable=True`` lets a waiter stop this
engine while no request is in flight on it (the caller counts requests on the
lease with ``begin_use`` / ``end_use``).

All side-effecting collaborators (process spawn, health probe, sleep, clock)
are injectable — same pattern as :class:`okuro.inference.broker.Broker` — so
the lifecycle is unit-testable without launching a real server.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from okuro.ai_models.bundle import Bundle
from okuro.bridge.local import check_http_ok, check_serves
from okuro.inference.broker import (BURST, INTERACTIVE, PINNED, WARM, Broker, BrokerNeverFits,
                                    BrokerRejection,
                                    Lease)
from okuro.inference.writing_guard import FIT_PREFIX
from okuro.inference import start_guard as G
from okuro.inference.engine_registry import EngineRegistry
from okuro.db.engine import okuro_home

logger = logging.getLogger("okuro.inference.engine")

VLLM = "vllm"
LLAMA_SERVER = "llama-server"
LLAMA_CPP_PYTHON = "llama-cpp-python"  # in-venv OpenAI server, zero external install
_KNOWN_ENGINES = (VLLM, LLAMA_SERVER, LLAMA_CPP_PYTHON)
# GGUF-file engines serve a single .gguf; vLLM serves the files/ dir.
_GGUF_ENGINES = (LLAMA_SERVER, LLAMA_CPP_PYTHON)

_DEFAULT_HOST = "127.0.0.1"
# okuro-reserved fallback port — deliberately OUTSIDE tm-inference's 1320x
# cluster so a registry-miss fails with connection-refused instead of silently
# cross-talking to tm-inference's server (which owns 0.0.0.0:13207). In normal
# operation each engine binds a free port via _free_port() and publishes it to
# the registry; this constant is only the degenerate single-server default.
_DEFAULT_PORT = 13337
_DEFAULT_HEALTH_TIMEOUT_S = 180.0  # weight load for a 20-32B model can be slow
# Readiness poll. Was 2.0: every measured cold start landed on a 2 s step
# (28 llama-server stamps, 2.01–32.08 s, read 2026-11-05) — up to 2 s of each
# load was spent waiting for the next poll, not loading.
_DEFAULT_HEALTH_POLL_S = 0.25
# The lease is renewed at most this often while the weights load — the old
# cadence, kept when the poll got faster so a load does not write the broker
# db eight times a second.
_LOAD_HEARTBEAT_S = 2.0
_DEFAULT_HEARTBEAT_INTERVAL_S = 60.0
_TERMINATE_GRACE_S = 10.0

# Capability → default broker tier. LLM/VLM cold-start is 5-15s so it is pinned
# (never evicted); embeddings are warm (TTL); all media bursts (evict-first).
_DEFAULT_TIERS = {"llm": PINNED, "vlm": PINNED, "embed": WARM}


def default_tier(capability: str) -> str:
    """Broker tier a bundle of this capability should hold by default."""
    return _DEFAULT_TIERS.get(capability, BURST)


def _logs_root() -> Path:
    return Path(os.environ.get("OKURO_ENGINE_LOG_DIR", str(okuro_home() / "logs")))


def _free_port(host: str = _DEFAULT_HOST) -> int:
    """A free TCP port in okuro's reserved local-inference band (133xx).

    Each engine binds its own port so concurrent tenants (embeddings warm +
    LLM pinned + media burst) never collide with each other — nor with
    tm-inference on :13207. Falls back to an OS ephemeral port if the band is
    exhausted, so a launch is never blocked purely by a full band.
    """
    from okuro.system.port_registry import pick_free_port
    return pick_free_port(host=host)


@dataclass
class EngineCommand:
    """The resolved launch recipe for one bundle on one GPU/port."""

    argv: list[str]
    env: dict[str, str]
    endpoint: str
    engine: str
    health_path: str = "/health"  # llama-cpp-python has no /health → /v1/models


class EngineStartError(RuntimeError):
    """The server process failed to spawn or never became healthy in time.

    ``placement`` names where it was granted and failed (None before a grant).
    ``cause`` is its start-guard cause class and ``retry_after_s`` how long
    the start guard now holds the next attempt off (None: not recorded — a
    port race, a refusal that is not about this workload)."""

    placement = None
    cause: Optional[str] = None
    retry_after_s: Optional[float] = None


class EnginePortTaken(EngineStartError):
    """The engine's port was answered by another model or process: two starts
    shared the port. Transient — the GPU is fine, a new start gets a fresh
    port; callers retry and never count it against the GPU."""


class EngineStartRefused(EngineStartError):
    """Refused BEFORE any lease by the start guard (inference/start_guard):
    a precondition does not hold, or earlier starts failed and the breaker is
    open. ``retry_after_s`` = when it may be tried again; ``failures`` = how
    many starts failed in a row."""

    def __init__(self, message: str, *, cause: Optional[str] = None,
                 retry_after_s: Optional[float] = None, failures: int = 0):
        super().__init__(message)
        self.cause = cause
        self.retry_after_s = retry_after_s
        self.failures = int(failures or 0)


class EngineBackingOff(EngineStartRefused):
    """Every placement's breaker is open: its last starts there failed, and
    the backoff is not spent. No lease, no spawn."""


class EngineWeightsMissing(EngineStartRefused):
    """Preflight: a file the start opens does not exist or is unreadable (a
    dangling link, an unmounted model store, a unit parked on the RAID —
    ``parked``; its need is marked unless the start is opportunistic:
    ``noted``). No lease, no spawn."""

    def __init__(self, message: str, *, parked: bool = False, noted: bool = True, **kw):
        super().__init__(message, **kw)
        self.parked = parked
        self.noted = noted


class EngineOnColdMedia(EngineStartRefused):
    """Refused before any lease: the weights' bytes are on cold media (the
    RAID) — okuro never runs a model from there. ``parked`` names the parked
    ledger unit when they are a parked unit's archive copy. An opportunistic
    start (a pre-load nobody asked for) records no need: ``noted`` False."""

    def __init__(self, message: str, *, parked: bool = False, noted: bool = True, **kw):
        super().__init__(message, **kw)
        self.parked = parked
        self.noted = noted


def _weights_target(bundle: Bundle) -> Path:
    """Path passed to the engine's ``--model`` flag.

    - llama-server: the single ``.gguf`` file (prefers a ``weights``-role file).
    - vLLM: the bundle's ``files/`` dir (HF snapshot layout of safetensors).
    """
    files_dir = bundle.path / "files"
    if bundle.engine in _GGUF_ENGINES:
        gguf = [f for f in bundle.files if f.name.lower().endswith(".gguf")]
        if not gguf:
            raise ValueError(f"bundle {bundle.id}: {bundle.engine} needs a .gguf file, none found")
        gguf.sort(key=lambda f: (f.role != "weights", f.name))  # weights role first
        return files_dir / gguf[0].name
    return files_dir


def _projector_target(bundle: Bundle) -> Optional[Path]:
    """The vision projector a VLM bundle is served with, or None.

    Only a ``vlm`` bundle loads one: the projector costs VRAM (~1 GB) and a
    text-only bundle that happens to carry one does not need it. A hand-set
    ``engine_args['mmproj']`` wins (``_args_to_flags`` passes it through), and
    a bundle with more than one projector-role file gets none rather than a
    guess — adopt pairs exactly one, by its embedding dimension.
    """
    if bundle.capability != "vlm" or "mmproj" in (bundle.engine_args or {}):
        return None
    projectors = sorted(f.name for f in bundle.files if f.role == "projector")
    if len(projectors) != 1:
        return None
    return bundle.path / "files" / projectors[0]


_WEIGHT_SUFFIXES = (".safetensors", ".bin", ".pt", ".pth", ".gguf")


def start_files(bundle: Bundle) -> list[Path]:
    """Every file the engine opens at start — what the preflight checks
    (inference/start_guard.missing_files) before any lease: the GGUF weights
    and the vision projector (a hand-set ``mmproj`` too) for a GGUF engine;
    the ``files/`` dir, its ``config.json`` and every weight file the
    manifest names for vLLM. Raises ValueError like :func:`_weights_target`."""
    files_dir = bundle.path / "files"
    if bundle.engine in _GGUF_ENGINES:
        out = [_weights_target(bundle), _projector_target(bundle)]
        mm = (bundle.engine_args or {}).get("mmproj")
        if isinstance(mm, str) and mm:
            out.append(Path(mm) if os.path.isabs(mm) else files_dir / mm)
        return [p for p in out if p is not None]
    out = [files_dir]
    names = {f.name for f in bundle.files or []}
    if "config.json" in names:
        out.append(files_dir / "config.json")
    out += [files_dir / f.name for f in bundle.files or []
            if f.role == "weights" or f.name.lower().endswith(_WEIGHT_SUFFIXES)]
    return out


def _args_to_flags(engine_args: dict) -> list[str]:
    """Translate a bundle's ``engine_args`` dict into CLI flags.

    ``True`` → bare ``--flag``; ``False``/``None`` → omitted; list/tuple →
    repeated ``--flag value``; scalar → ``--flag value``.
    """
    flags: list[str] = []
    for key, value in engine_args.items():
        flag = f"--{key}"
        if value is True:
            flags.append(flag)
        elif value is False or value is None:
            continue
        elif isinstance(value, (list, tuple)):
            for item in value:
                flags += [flag, str(item)]
        else:
            flags += [flag, str(value)]
    return flags


#: a bundle's own engine args that decide loading or offload themselves
_LOAD_OWN_ARGS = frozenset({"load-mode", "lm", "mmap", "no-mmap", "mlock", "n-gpu-layers", "ngl",
                            "gpu-layers", "n-cpu-moe", "cpu-moe", "override-tensor", "ot"})


def _all_on_gpu(placement, engine_args: dict) -> bool:
    """Every layer and expert of this llama-server lives on the GPU: no
    partial offload, no MoE experts in host RAM, nothing the bundle decides
    itself — the model file is read once, at the load."""
    if _LOAD_OWN_ARGS & set(engine_args or {}):
        return False
    if placement is None:
        return True
    return (getattr(placement, "n_gpu_layers", None) is None
            and getattr(placement, "n_cpu_moe", None) is None)


def _placement_flags(engine: str, placement, engine_args: dict) -> list[str]:
    """Flags that realise a multi-GPU / offload placement (llama-server)."""
    if placement is None or engine != LLAMA_SERVER:
        return []
    flags: list[str] = []
    if len(placement.gpus) > 1 and placement.tensor_split:
        flags += ["--tensor-split", ",".join(f"{v:g}" for v in placement.tensor_split)]
    if placement.n_cpu_moe is not None:
        flags += ["--n-cpu-moe", str(int(placement.n_cpu_moe))]
    return flags


#: llama-server's prompt cache in host RAM (MiB), set explicitly (R9) —
#: convention ``inference.llama_cache_ram_mib``; llama.cpp's own default is 8192.
CACHE_RAM_MIB = 4096


def cache_ram_mib(conv: Optional[dict] = None) -> int:
    """The ``--cache-ram`` every okuro llama-server starts with (MiB)."""
    try:
        from okuro.inference.gpu_governor import _conv

        v = _conv("inference.llama_cache_ram_mib", None, conv)
        return int(v) if v is not None and int(v) >= 0 else CACHE_RAM_MIB
    except Exception:  # noqa: BLE001 — no conventions: the default
        return CACHE_RAM_MIB


#: llama.cpp's fit dry run (tools/fit-params), installed beside llama-server.
FIT_BINARY = "llama-fit-params"
FIT_TIMEOUT_S = 60.0
#: The dry run loads nothing, but it initialises CUDA on its card(s): a context
#: of a few hundred MB for a few seconds — a GPU touch, so it runs only under a
#: lease of this size per card (R1), taken only if the room is free NOW.
FIT_CONTEXT_GB = 1.0
#: Off until it was run once on a leased idle card and its numbers checked
#: against a measured load (convention ``gpu.profiles.fit_dry_run: true``).
#: Measured 2026-11-17 (step 3a build): a test bundle with a GGUF-magic stub
#: reached the real binary through this path and it aborted repeatedly.
FIT_DRY_RUN = False


def fit_dry_run_enabled(conv: Optional[dict] = None) -> bool:
    if FIT_DRY_RUN:
        return True
    try:
        from okuro.inference.gpu_governor import _conv

        return bool(_conv("gpu.profiles.fit_dry_run", False, conv))
    except Exception:  # noqa: BLE001 — no conventions: off
        return False
#: The engine flags that change what a model needs (copied into the dry run;
#: server-only flags are not accepted by fit-params).
_FIT_FLAGS = frozenset({
    "--ctx-size", "-c", "--n-gpu-layers", "-ngl", "--gpu-layers", "--tensor-split", "-ts",
    "--split-mode", "-sm", "--main-gpu", "-mg", "--n-cpu-moe", "-ncmoe", "--cpu-moe", "-cmoe",
    "--override-tensor", "-ot", "--flash-attn", "-fa", "--cache-type-k", "-ctk",
    "--cache-type-v", "-ctv", "--batch-size", "-b", "--ubatch-size", "-ub", "--parallel", "-np",
    "--kv-unified", "-kvu", "--swa-full", "--no-mmap", "--no-kv-offload", "-nkvo"})


def _fit_binary(argv0: str) -> Optional[str]:
    import shutil

    found = shutil.which(argv0) if os.sep not in argv0 else argv0
    if not found:
        return None
    fit = Path(found).resolve().parent / FIT_BINARY
    return str(fit) if fit.is_file() and os.access(fit, os.X_OK) else None


def _is_gguf(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"GGUF"
    except OSError:
        return False


def fit_estimate(bundle: Bundle, placement, *, run: Optional[Callable] = None,
                 timeout_s: float = FIT_TIMEOUT_S) -> Optional[dict]:
    """R3 — llama.cpp's FIT DRY RUN as the first estimate of a model never
    measured: ``llama-fit-params --fit-print on`` with the engine's own
    model, context and offload flags loads nothing (``no_alloc``) and prints
    model + context + compute MiB per device and for the host
    (common/fit.cpp ``common_fit_print``). Returns ``{"gpu<N>": GB, "host":
    GB incl. --cache-ram}`` — or None: not llama-server, no fit binary beside
    it, the model is not a GGUF, the run failed or timed out. The CUDA
    context of the dry run itself (~0.3-0.6 GB, seconds) is not in it."""
    import subprocess

    if bundle.engine != LLAMA_SERVER or placement is None:
        return None
    try:
        cmd = build_command(bundle, placement=placement, port=_DEFAULT_PORT)
    except (ValueError, OSError):
        return None
    argv = list(cmd.argv)
    model = argv[argv.index("--model") + 1] if "--model" in argv else ""
    fit = _fit_binary(argv[0])
    if not model or fit is None or not _is_gguf(model):
        return None
    flags: list[str] = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in _FIT_FLAGS:
            flags.append(a)
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                flags.append(argv[i + 1])
                i += 1
        i += 1
    env = dict(os.environ)
    env.update(cmd.env)
    try:
        proc = (run or subprocess.run)([fit, "--fit-print", "on", "--model", model, *flags],
                                       capture_output=True, text=True, timeout=float(timeout_s),
                                       env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("%s: fit dry run failed: %s", bundle.id, exc)
        return None
    if getattr(proc, "returncode", 1) != 0:
        logger.info("%s: fit dry run exited %s", bundle.id, getattr(proc, "returncode", "?"))
        return None
    gpus = list(placement.gpus)
    out: dict = {}
    for line in str(proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        name, *mib = parts
        try:
            gb = sum(int(x) for x in mib) / 1024.0
        except ValueError:
            continue
        if name == "Host":
            out["host"] = round(gb + cache_ram_mib() / 1024.0, 2)
        elif name.startswith("CUDA") and name[4:].isdigit() and int(name[4:]) < len(gpus):
            out[f"gpu{int(gpus[int(name[4:])])}"] = round(gb, 2)
    return out or None


def profile_placement(place) -> str:
    """The profile placement of an engine placement (profiles.placement_of:
    its cards, MoE experts or layers left in host RAM)."""
    from okuro.inference.profiles import placement_of

    return placement_of(getattr(place, "gpus", ()) or (),
                        n_cpu_moe=getattr(place, "n_cpu_moe", None),
                        n_gpu_layers=getattr(place, "n_gpu_layers", None))


def build_command(
    bundle: Bundle,
    *,
    gpu_index: Optional[int] = None,
    port: int = _DEFAULT_PORT,
    host: str = _DEFAULT_HOST,
    placement=None,
) -> EngineCommand:
    """Resolve the argv/env/endpoint to serve ``bundle`` on ``gpu_index``, or
    on a planned ``placement`` (an :class:`~okuro.inference.placement.EnginePlacement`).

    Pure — computes the recipe without launching anything. The GPU(s) are
    pinned via ``CUDA_VISIBLE_DEVICES`` (the process then sees them as cuda:0..;
    the broker still tracks the real indices). A split adds ``--tensor-split``,
    partial offload ``--n-gpu-layers N``, MoE offload ``--n-cpu-moe N``. The
    served model name is the bundle id so the bridge ``local`` provider can
    address it by id.
    """
    engine = bundle.engine
    if engine not in _KNOWN_ENGINES:
        raise ValueError(
            f"bundle {bundle.id}: unsupported engine {engine!r} "
            f"(known: {', '.join(_KNOWN_ENGINES)})"
        )
    if placement is None and gpu_index is None:
        raise ValueError("build_command needs a gpu_index or a placement")
    gpus = tuple(placement.gpus) if placement is not None else (int(gpu_index),)
    model = str(_weights_target(bundle))
    extra = _args_to_flags(bundle.engine_args)
    health_path = "/health"

    if engine == VLLM:
        argv = [
            "python", "-m", "vllm.entrypoints.openai.api_server",
            "--model", model,
            "--served-model-name", bundle.id,
            "--host", host,
            "--port", str(port),
        ]
        if bundle.context_length:
            argv += ["--max-model-len", str(bundle.context_length)]
        if bundle.quant:
            argv += ["--quantization", bundle.quant.lower()]
        argv += extra
    elif engine == LLAMA_SERVER:
        argv = [
            "llama-server",
            "--model", model,
            "--alias", bundle.id,
            "--host", host,
            "--port", str(port),
        ]
        if bundle.capability == "embed":
            argv.append("--embeddings")
        projector = _projector_target(bundle)
        if projector is not None:
            argv += ["--mmproj", str(projector)]
        if bundle.context_length:
            argv += ["--ctx-size", str(bundle.context_length)]
        if getattr(bundle, "context_cap", None) and not ({"parallel", "np"} & set(bundle.engine_args)):
            # a helper (writer, judge) serves ONE slot at its whole context: a
            # second call waits in the server's queue. With the default 4
            # slots sharing one context, 4 x 9k-token prompts in a 24k
            # context crashed the engine (measured 2026-11-04: HTTP 500,
            # engine down, every call in the 12 s restart failed)
            argv += ["--parallel", "1"]
        # Native CUDA build serves on the GPU(s) pinned via CUDA_VISIBLE_DEVICES:
        # every layer unless the placement offloads some, or the bundle
        # overrides ``n-gpu-layers``/``ngl`` itself.
        if "n-gpu-layers" not in bundle.engine_args and "ngl" not in bundle.engine_args:
            ngl = getattr(placement, "n_gpu_layers", None)
            argv += ["--n-gpu-layers", str(int(ngl)) if ngl is not None else "999"]
        if not ({"cache-ram", "cram"} & set(bundle.engine_args)):
            # R9: the prompt cache in host RAM is set EXPLICITLY (llama.cpp's
            # default 8192 MiB grows per request and fit assumes host RAM is
            # unlimited); its size is part of the engine's host-RAM estimate
            argv += ["--cache-ram", str(cache_ram_mib())]
        argv += _placement_flags(engine, placement, bundle.engine_args)
        argv += extra
    else:  # llama-cpp-python — in-venv OpenAI server (python -m llama_cpp.server)
        argv = [
            sys.executable, "-m", "llama_cpp.server",
            "--model", model,
            "--model_alias", bundle.id,
            "--host", host,
            "--port", str(port),
        ]
        if bundle.capability == "embed":
            argv += ["--embedding", "True"]
        if bundle.context_length:
            argv += ["--n_ctx", str(bundle.context_length)]
        argv += extra
        health_path = "/v1/models"  # no /health route

    env = {"CUDA_VISIBLE_DEVICES": ",".join(str(g) for g in gpus)}
    if engine == LLAMA_SERVER:
        # More than one llama.cpp build: serve these GPUs with the first build
        # that carries their kernels (a Blackwell card needs sm_120).
        from okuro.inference import llama_builds

        blds = llama_builds.builds()
        if len(blds) > 1 or (blds and not blds[0].default):
            chosen = llama_builds.choose(gpus, blds=blds)
            if chosen is None:
                raise ValueError(f"no llama-server build carries kernels for GPU(s) {list(gpus)}")
            argv[0] = chosen.argv0
            env.update(chosen.env)
        if _all_on_gpu(placement, bundle.engine_args) and \
                "dio" in llama_builds.load_modes(argv[0], env):
            # Owner M3 (2026-11-23, measured on the 16.8 GB writer, cold, all
            # layers on gpu0): mmap loaded in 80-163 s and left the whole file
            # in the page cache (its second run drove the session to 56 %
            # memory pressure and systemd-oomd killed okuro-daemon); direct I/O
            # loaded in 4.2 s twice and left 0.01 GB. Only when every layer is
            # on the GPU (nothing is read from the file later) and the build
            # knows the mode; a bundle's own load option wins.
            argv += ["--load-mode", "dio"]
    endpoint = f"http://{host}:{port}"
    return EngineCommand(
        argv=argv, env=env, endpoint=endpoint, engine=engine, health_path=health_path
    )


def _default_detection() -> dict:
    """Real hardware detection for the edition gate (lazy — avoids importing the
    capability probe unless an engine is actually started)."""
    from okuro.capability import capabilities

    return capabilities()


def _log_tail(log_path: Optional[Path], lines: int = 6, max_bytes: int = 8192) -> str:
    """The last few non-empty lines of an engine log, joined — or ''.

    "exited early (rc=1)" says THAT the engine died; the log says why (a CUDA
    arch it has no kernel for, an OOM, a bad flag), and placement decides on
    the why — retry another GPU, or give up.
    """
    if log_path is None:
        return ""
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()][-lines:]
    return " | ".join(tail)


#: What a server prints when its port is already bound: llama-server
#: ("couldn't bind HTTP server socket"), uvicorn / vLLM (EADDRINUSE).
_BIND_FAILED = ("couldn't bind", "address already in use", "error while attempting to bind")


def _log_size(log_path: Path) -> int:
    try:
        return log_path.stat().st_size
    except OSError:
        return 0


def _lost_port_race(log_path: Path, offset: int, max_bytes: int = 65536) -> bool:
    """Did THIS start's own output say its port was already bound? Only the
    log from ``offset`` (its size at spawn) on is read: the file is shared by
    every lifetime of the bundle, so an older run's line must not count.

    A start that loses the port race while the port's holder is still
    loading dies after 0.05-0.13 s, before any healthy answer, and is seen
    only as "exited early" (measured 2026-11-05, review S1b)."""
    try:
        with open(log_path, "rb") as fh:
            fh.seek(offset)
            text = fh.read(max_bytes).decode("utf-8", "replace").lower()
    except OSError:
        return False
    return any(marker in text for marker in _BIND_FAILED)


def _scope_refused(log_path: Path, offset: int, max_bytes: int = 16384) -> bool:
    """Did systemd-run refuse the scope in THIS start's output (it exits
    before the engine runs: rc 1, its own message in the log)?"""
    from okuro.inference.runtime_slice import scope_failed

    try:
        with open(log_path, "rb") as fh:
            fh.seek(offset)
            return scope_failed(fh.read(max_bytes).decode("utf-8", "replace"))
    except OSError:
        return False


def _default_spawn(argv: list[str], env: dict[str, str], log_path: Path) -> subprocess.Popen:
    """Launch the server, appending stdout+stderr to ``log_path``.

    ``start_new_session`` isolates the child in its own process group so a
    signal to okuro doesn't cascade into the model server. The log fd is dup'd
    into the child, so the parent closes its copy immediately.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    full_env = {**os.environ, **env}
    fh = open(log_path, "ab")
    try:
        return subprocess.Popen(
            argv,
            env=full_env,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        fh.close()


class AdoptedProcess:
    """The Popen surface (poll / terminate / kill / wait / pid / returncode)
    for an engine this process did not spawn — re-attached after an owner
    restart (:meth:`EngineRunner.adopt`). Its identity is pid + start ticks:
    a pid the kernel reused for another program reads as exited."""

    def __init__(self, pid: int, start_ticks: Optional[int] = None):
        from okuro.inference.broker import proc_start_ticks

        self.pid = int(pid)
        self._ticks = start_ticks if start_ticks else proc_start_ticks(self.pid)
        self.returncode: Optional[int] = None

    def poll(self) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        from okuro.inference.broker import proc_start_ticks

        try:
            now = proc_start_ticks(self.pid)
        except Exception:  # noqa: BLE001
            now = None
        if now is None or (self._ticks and int(now) != int(self._ticks)):
            self.returncode = -1        # gone (not our child: no exit status)
        return self.returncode

    def _signal(self, sig) -> None:
        """By identity (pid + the start ticks it was adopted with), through
        the one signal seam: a pid the kernel gave to another program is
        never signalled."""
        from okuro.inference import proc_signal

        if self.poll() is None and not proc_signal.signal_process(self.pid, sig, ticks=self._ticks):
            if self.poll() is None and not self._ticks:
                logger.warning("adopted engine pid %s: identity unknown — not signalled", self.pid)
            else:
                self.returncode = -1

    def terminate(self) -> None:
        import signal

        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        import signal

        self._signal(signal.SIGKILL)

    def wait(self, timeout: Optional[float] = None) -> int:
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while self.poll() is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(f"pid {self.pid}", timeout)
            time.sleep(0.1)
        return int(self.returncode)


#: The flags a model server is given its served name with (build_command).
_ALIAS_FLAGS = ("--alias", "--served-model-name", "--model_alias")


def engine_identity(pid: int, *, bundle_id: str, endpoint: str, lease_id: str,
                    proc_root: str = "/proc") -> tuple[bool, str]:
    """Is ``pid`` the engine okuro started for ``bundle_id`` on ``endpoint``
    under ``lease_id``? Read from the process itself: its command line names
    the bundle (alias flag) and the endpoint's port (``--port``), and its
    cgroup is that lease's scope (``okuro-lease-<lease>.scope``) — or no
    lease scope at all (started outside the RAM budget). ``(ok, why)``."""
    try:
        argv = Path(f"{proc_root}/{int(pid)}/cmdline").read_bytes().split(b"\0")
        cgroup = Path(f"{proc_root}/{int(pid)}/cgroup").read_text()
    except (OSError, ValueError):
        return False, "process unreadable"
    args = [a.decode(errors="replace") for a in argv if a]
    port = endpoint.rsplit(":", 1)[-1].strip("/")
    named = any(a in _ALIAS_FLAGS and i + 1 < len(args) and args[i + 1] == bundle_id
                for i, a in enumerate(args))
    if not named:
        return False, f"its command line does not serve {bundle_id}"
    if not any(a == "--port" and i + 1 < len(args) and args[i + 1] == port
               for i, a in enumerate(args)):
        return False, f"its command line does not listen on port {port}"
    scopes = [seg for seg in cgroup.replace("\n", "/").split("/")
              if seg.startswith("okuro-lease-") and seg.endswith(".scope")]
    if scopes and f"okuro-lease-{lease_id}.scope" not in scopes:
        return False, f"it runs in another lease's scope ({scopes[0]})"
    return True, "scope" if scopes else "no lease scope"


@dataclass
class RunningEngine:
    """A live model server + its broker lease."""

    bundle_id: str
    endpoint: str
    gpu_index: int
    tier: str
    lease: Lease
    process: object  # Popen-like: poll/terminate/kill/wait/returncode
    log_path: Optional[Path] = None
    gpus: tuple = ()
    placement: object = None
    # How the start split (``EngineRunner._await_health``): http_up_s /
    # http_to_ready_s / ready_s — empty for an engine that was not started here.
    start_phases: dict = field(default_factory=dict)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _hb: Optional[threading.Thread] = field(default=None, repr=False)

    @property
    def lease_id(self) -> str:
        """The broker lease this engine holds (``eng.lease.lease_id``)."""
        return self.lease.lease_id


# Spawn/health/sleep/clock are typed loosely so tests can inject fakes.
_Spawn = Callable[[list, dict, Path], object]
_Health = Callable[[str], dict]
_Identity = Callable[[str, str], dict]  # (endpoint, model_id) → {"serves": bool|None, "served"}


class EngineRunner:
    """Starts and stops bundle-backed model servers under broker leases."""

    def __init__(
        self,
        broker: Broker,
        *,
        registry: Optional[EngineRegistry] = None,
        spawn: Optional[_Spawn] = None,
        health: Optional[_Health] = None,
        identity: Optional[_Identity] = None,
        sleep: Optional[Callable[[float], None]] = None,
        clock: Optional[Callable[[], float]] = None,
        health_timeout_s: float = _DEFAULT_HEALTH_TIMEOUT_S,
        health_poll_s: float = _DEFAULT_HEALTH_POLL_S,
        heartbeat_interval_s: float = _DEFAULT_HEARTBEAT_INTERVAL_S,
        detection: Optional[Callable[[], dict]] = None,
        breaker=None,
        preflight: Optional[Callable] = None,
        scope: Optional[Callable] = None,
    ):
        self._broker = broker
        # The start guard (inference/start_guard): the shared, persisted
        # start-failure memory every start path consults before a lease, and
        # the preflight that checks the start's files exist. Injectable.
        self._breaker = breaker
        self._preflight = preflight
        # Puts a spawned engine into the shared GPU-runtime RAM budget
        # (runtime_slice.scope_argv); injectable for tests.
        self._scope = scope
        # Hardware detection for the edition gate — injectable so tests (and a
        # no-GPU CI) don't depend on the host's real GPUs.
        self._detection = detection or _default_detection
        # Registry lives in the broker's db so both halves share one file.
        self._registry = registry or EngineRegistry(getattr(broker, "db_path", None))
        self._spawn = spawn or _default_spawn
        self._health = health or check_http_ok
        # Which model answered the port — a healthy port alone is not this engine.
        self._identity = identity or check_serves
        self._sleep = sleep or time.sleep
        self._clock = clock or time.time
        self.health_timeout_s = health_timeout_s
        self.health_poll_s = health_poll_s
        self.heartbeat_interval_s = heartbeat_interval_s
        self._running: dict[str, RunningEngine] = {}

    def start(
        self,
        bundle: Bundle,
        *,
        gpu_index: Optional[int] = None,
        placements: Optional[list] = None,
        tier: Optional[str] = None,
        port: Optional[int] = None,
        host: str = _DEFAULT_HOST,
        caller: str = "",
        priority: str = INTERACTIVE,
        wait_s: float = 0.0,
        evictable: bool = False,
        hold_use: bool = False,
        on_granted: Optional[Callable[[Lease, object], None]] = None,
        on_wait: Optional[Callable[[dict], None]] = None,
        opportunistic: bool = False,
        should_continue: Optional[Callable[[], bool]] = None,
        engine_holds_lease: bool = False,
    ) -> RunningEngine:
        """One lease cycle: acquire (queue) → load → heartbeat. Returns once healthy.

        ``engine_holds_lease`` — once healthy, the ENGINE process becomes the
        lease's holder (:meth:`Broker.set_holder` ``engine=True``) instead of
        this process: the lease and the engine outlive this process, and a
        successor re-attaches with :meth:`adopt` (okuro-gpu across its own
        restarts). Without it the lease dies with this process and so does
        the engine (restart-clean), as before.

        Placement: ``placements`` (planned, best first) — the broker grants
        the first that fits; else one explicit ``gpu_index``; else the planner
        picks (servable GPUs this engine binary can run on). ``wait_s`` is how
        long to wait in the GPU queue (0 = one attempt). ``hold_use`` counts
        one request in flight on the new lease before it becomes evictable —
        the caller then owes :meth:`Broker.end_use`. ``on_granted(lease,
        placement)`` runs after the grant, before the spawn (a probe reads
        its VRAM baseline there). ``opportunistic`` — load only into room that
        is free NOW (:meth:`Broker.acquire`: never evicts, never waits, no
        policy, no refusal record, no "blocked" signal); ``wait_s`` is ignored.
        ``should_continue`` is polled between GPU-queue rounds: False (every
        client waiting on this start hung up) gives the queue place back at
        once (:class:`~okuro.inference.broker.BrokerTimeout`, ``abandoned``);
        a load already granted runs to its end.

        Raises :class:`~okuro.inference.broker.BrokerRejection` (or its
        ``BrokerTimeout``) if no placement is granted, or
        :class:`EngineStartError` if the process dies or never reports
        healthy. The lease is always released on any failure path.

        THE START GUARD runs before any lease (inference/start_guard): the
        preflight (every file the engine opens exists — else
        :class:`EngineWeightsMissing`) and the breaker (a placement whose last
        starts failed waits out its backoff — none left:
        :class:`EngineBackingOff`). Each failed start is remembered per
        (bundle, GPU key, cause) in the file every okuro process shares; a
        healthy start forgets it. Both refusals carry ``retry_after_s``.
        """
        # Edition gate — never stand up a local engine on okuro-air (no local
        # GPU). Belt-and-suspenders: the broker would also reject, but this
        # fails fast with an edition-aware message. Uses real hardware
        # detection (an empty dict would falsely read as air).
        from okuro.ai_models.edition import detect_edition, local_inference_enabled

        detection = self._detection()
        if not local_inference_enabled(detection):
            raise EngineStartError(
                f"local inference is off on okuro-{detect_edition(detection)} "
                f"(no local GPU); cannot start an engine for bundle {bundle.id}"
            )

        self._reap_stale(bundle.id)
        if bundle.id in self._running:
            raise EngineStartError(f"engine already running for bundle {bundle.id}")
        # Owner rule: nothing runs from the RAID. Judged by the disk the weight
        # bytes are on (links followed), not by the store the bundle sits in —
        # the bundle store itself lives on the RAID while its links point at
        # the NVMe. A parked unit is marked needed, so the owner gets Bring back
        # — unless the start is OPPORTUNISTIC (a pre-load nobody asked for, every
        # Studio heartbeat): then it is refused quietly, no need, no count.
        from okuro.ai_models.cold_reads import refusal as cold_refusal

        try:
            weights = [_weights_target(bundle), _projector_target(bundle)]
        except (ValueError, AttributeError, OSError):
            # FAIL-OPEN here, closed below: a bundle whose weights cannot be
            # named cannot start at all — build_command (run for every option
            # BEFORE any lease) raises on the same _weights_target with the
            # precise reason. Refusing here would name the RAID for a bundle
            # that is merely malformed, and could mark a parked need wrongly.
            weights = []
        cold = cold_refusal(weights, by=caller or f"engine:{bundle.id}",
                            note_need=not opportunistic)
        guard = self.breaker
        if cold:
            v = guard.failed(bundle.id, G.ANY_GPU, G.ON_COLD_MEDIA, str(cold),
                             cap_s=G.PRECONDITION_CAP_S)
            raise EngineOnColdMedia(f"{bundle.id}: {cold}",
                                    parked=bool(getattr(cold, "parked", None)),
                                    noted=not opportunistic, cause=G.ON_COLD_MEDIA,
                                    retry_after_s=v.retry_after_s, failures=v.failures)
        # PREFLIGHT — before any lease: every file the engine opens exists and
        # is readable (links followed). Measured 2026-11-12..14: a GGUF behind
        # a link into an unmounted disk was started 105,405 times, a lease each.
        self._preflight_or_raise(bundle, caller=caller, opportunistic=opportunistic)
        tier = tier or default_tier(bundle.capability)
        options = self._options_for(bundle, gpu_index=gpu_index, placements=placements,
                                    detection=detection)
        options = self._learned_options(bundle.id, options, bundle=bundle)
        options = self._fit_now_first(options)
        if not options:
            raise BrokerNeverFits(
                f"{bundle.id}: no placement — no servable GPU this engine can run on holds it")
        # BREAKER — the placements whose last starts failed wait out their
        # backoff (no lease); a spent backoff lets ONE starter probe (claimed).
        options, claimed = self._unblocked(bundle.id, options)
        # Each engine binds its own free port (published to the registry below),
        # so tenants never collide with each other or with tm-inference.
        if port is None:
            port = _free_port(host)
        try:
            for place in options:  # an unrealisable recipe fails before any lease
                build_command(bundle, placement=place, port=port, host=host)
        except BaseException:
            self._release_claims(bundle.id, claimed)
            raise

        # Lease first — never bind VRAM the broker hasn't admitted. On rejection,
        # surface WHO holds the GPU + the reclaim options as a proactive signal
        # (deduped, non-fatal) before propagating, so the user can act.
        try:
            lease = self._broker.acquire(
                bundle.id,
                [p.option for p in options],
                tier=tier,
                priority=priority,
                caller=caller or f"engine:{bundle.id}",
                ttl_s=max(self.heartbeat_interval_s * 4, self.health_timeout_s + 60.0, 60.0),
                timeout_s=0.0 if opportunistic else wait_s,
                evictable=evictable,
                loading=True,
                on_wait=on_wait,
                opportunistic=opportunistic,
                **({"should_continue": should_continue} if should_continue is not None else {}),
                # lease = real use: once healthy and idle, booked at what the
                # engine process really holds (Broker.settle)
                settle=True,
                # restart-clean: the lease belongs to THIS process; when it
                # exits or restarts, the lease is released at once and an
                # engine it started that is still running is stopped
                holder_pid=os.getpid(),
                # host RAM (class D / R9): the engine process books its measured
                # host profile (the largest of its placements' — one ram_gb per
                # request) in the GPU runtimes' shared RAM budget
                **self._ram_and_profile(bundle, options),
            )
        except BaseException as exc:
            self._release_claims(bundle.id, claimed)   # never tried: the GPU was busy
            if not isinstance(exc, BrokerRejection):
                raise
            if opportunistic:
                raise   # no free room now: not a block worth telling anyone about
            try:
                from okuro.inference.reclaim import file_blocked_signal, plan_reclaim

                first = options[0]
                file_blocked_signal(plan_reclaim(first.primary_gpu, sum(first.need_gb.values()),
                                                 broker=self._broker))
            except Exception:  # pragma: no cover - signal filing must not mask the reject
                pass
            raise

        place = options[getattr(lease, "option", 0) or 0]
        key = G.gpu_key(place.gpus)
        self._release_claims(bundle.id, {k for k in claimed if k != key})  # options not used
        cmd = build_command(bundle, placement=place, port=port, host=host)
        log_path = _logs_root() / f"engine-{bundle.id}.log"
        log_from = _log_size(log_path)  # where THIS start's output begins
        try:
            if on_granted is not None:
                on_granted(lease, place)
            # the shared GPU-runtime RAM budget: systemd-run --scope in the
            # slice execs the engine in its own pid (kill/poll/wait unchanged)
            argv, env, outside = self._scoped(cmd, lease.lease_id, bundle.id)
            proc = self._spawn(argv, env, log_path)
        except Exception as exc:
            self._broker.release(lease.lease_id)
            err = EngineStartError(f"spawn failed for bundle {bundle.id}: {exc}")
            err.placement = place
            self._remember_failure(bundle.id, key, err, G.SPAWN)
            raise err from exc
        except BaseException:
            self._broker.release(lease.lease_id)
            self._release_claims(bundle.id, {key} & claimed)
            raise

        try:
            phases = self._await_health(cmd.endpoint + cmd.health_path, proc,
                                        lease_id=lease.lease_id, endpoint=cmd.endpoint,
                                        model_id=bundle.id)
        except EngineStartError as exc:
            self._terminate(proc)
            self._broker.release(lease.lease_id)
            tail = _log_tail(log_path)
            # the same class with the log appended: a caller tells a port
            # collision (EnginePortTaken) from a GPU failure by it — also
            # when the engine died of it before any answer (S1b)
            cls = EnginePortTaken if _lost_port_race(log_path, log_from) else type(exc)
            why = "" if cls is type(exc) else " — its port was already bound by another engine"
            err = cls(f"{exc}{why}; log: {tail}") if (tail or why) else exc
            err.placement = place  # which GPUs it failed on — the caller decides what next
            if cls is EnginePortTaken:
                # two starts shared a port: transient, never this workload's fault
                self._release_claims(bundle.id, {key} & claimed)
            elif outside is None and _scope_refused(log_path, log_from):
                # systemd-run could not register the scope (exited before the
                # engine ran): the wrapper failed, not the workload
                from okuro.inference.runtime_slice import forget_scope

                forget_scope(f"systemd-run refused the scope for {bundle.id}: {tail[:160]}")
                self._release_claims(bundle.id, {key} & claimed)
            else:
                self._remember_failure(bundle.id, key, err)
            if err is exc:
                raise
            raise err from exc
        except BaseException:
            self._terminate(proc)
            self._broker.release(lease.lease_id)
            self._release_claims(bundle.id, {key} & claimed)
            raise

        eng = RunningEngine(
            bundle_id=bundle.id,
            endpoint=cmd.endpoint,
            gpu_index=place.primary_gpu,
            tier=tier,
            lease=lease,
            process=proc,
            log_path=log_path,
            gpus=tuple(place.gpus),
            placement=place,
            start_phases=phases or {},
        )
        if hold_use and hasattr(self._broker, "begin_use"):
            self._broker.begin_use(lease.lease_id)  # counted before it can be evicted
        if engine_holds_lease and getattr(proc, "pid", 0) and hasattr(self._broker, "set_holder"):
            # the engine holds its own lease from here: this process exiting
            # (an okuro-gpu restart) no longer releases it or stops the engine
            self._broker.set_holder(lease.lease_id, int(proc.pid), engine=True)
        # Publish to the durable registry so other processes (bridge, MCP, CLI)
        # can resolve this model's live endpoint — and a waiter's eviction can
        # find the process to stop.
        self._registry.register(
            bundle.id, cmd.endpoint, place.primary_gpu, getattr(proc, "pid", 0),
            lease_id=lease.lease_id, tier=tier,
        )
        if hasattr(self._broker, "mark_ready"):
            self._broker.mark_ready(lease.lease_id)  # the GPU's load slot is free again
        eng._hb = threading.Thread(
            target=self._heartbeat_loop, args=(eng,), name=f"engine-hb-{bundle.id}", daemon=True
        )
        eng._hb.start()
        self._running[bundle.id] = eng
        guard.succeeded(bundle.id, key)   # the breaker for this placement closes
        logger.info("engine up: %s on %s %s (%s%s)", bundle.id, place.label(), cmd.endpoint, tier,
                    "" if outside is None else f"; outside the RAM budget: {outside}")
        return eng

    # ---- the start guard ---------------------------------------------------
    @property
    def breaker(self):
        """The start-failure memory (inference/start_guard) — the shared one
        unless injected."""
        if getattr(self, "_breaker", None) is None:   # also a runner built without __init__
            self._breaker = G.breaker()
        return self._breaker

    def _preflight_or_raise(self, bundle: Bundle, *, caller: str, opportunistic: bool) -> None:
        """Every file the start opens exists and is readable — or
        :class:`EngineWeightsMissing`, remembered as a precondition failure
        (no lease was taken). Passing again forgets the precondition causes."""
        try:
            files = start_files(bundle)
        except (ValueError, AttributeError, OSError):
            return  # malformed: build_command names it, before any lease
        check = getattr(self, "_preflight", None) or G.missing_files
        missing = check(files)
        guard = self.breaker
        if missing is None:
            guard.recovered(bundle.id)
            return
        noted = not opportunistic
        if missing.parked and noted:
            try:
                from okuro.ai_models.parked import mark_needed

                mark_needed(missing.parked, by=caller or f"engine:{bundle.id}", line=missing.reason)
            except Exception as exc:  # noqa: BLE001 — the refusal stands either way
                logger.debug("need mark for %s failed: %s", missing.parked, exc)
        v = guard.failed(bundle.id, G.ANY_GPU, G.MISSING_FILES, missing.reason,
                         cap_s=G.PRECONDITION_CAP_S)
        raise EngineWeightsMissing(f"{bundle.id}: {missing.reason}", parked=bool(missing.parked),
                                   noted=noted, cause=G.MISSING_FILES,
                                   retry_after_s=v.retry_after_s, failures=v.failures)

    def _unblocked(self, bundle_id: str, options: list) -> tuple[list, set]:
        """``(options the breaker allows, GPU keys whose probe this start
        claimed)`` — or :class:`EngineBackingOff` when none is allowed."""
        guard = self.breaker
        allowed, claimed, refused = [], set(), []
        for place in options:
            key = G.gpu_key(getattr(place, "gpus", None))
            v = guard.claim(bundle_id, key)
            if v.allowed:
                allowed.append(place)
                if v.claimed:
                    claimed.add(key)
            else:
                refused.append(v)
        if allowed:
            return allowed, claimed
        soonest = min(refused, key=lambda v: v.retry_after_s)
        raise EngineBackingOff(f"{bundle_id}: not started — {soonest.words()}",
                               cause=soonest.cause, retry_after_s=soonest.retry_after_s,
                               failures=soonest.failures)

    def _release_claims(self, bundle_id: str, keys) -> None:
        for k in keys or ():
            self.breaker.release(bundle_id, k)

    def _remember_failure(self, bundle_id: str, key: str, err: EngineStartError,
                          cause: Optional[str] = None) -> None:
        """Record a failed start on ``key``; the error then carries the cause
        and how long the next attempt there is held off."""
        cause = cause or G.classify(str(err))
        v = self.breaker.failed(bundle_id, key, cause, str(err))
        err.cause = cause
        err.retry_after_s = v.retry_after_s

    def _scoped(self, cmd: "EngineCommand", lease_id: str, bundle_id: str
                ) -> tuple[list, dict, Optional[str]]:
        """``(argv, env, outside)`` — the engine wrapped into the shared
        GPU-runtime RAM budget (``outside`` None), or unchanged with the reason
        it stays outside (off switch, no systemd-run / user bus)."""
        scope = getattr(self, "_scope", None)
        if scope is not None:
            return scope(cmd.argv, cmd.env, lease_id=lease_id, bundle_id=bundle_id)
        try:
            from okuro.inference.lease_client import lease_unit_name
            from okuro.inference.runtime_slice import scope_argv

            return scope_argv(cmd.argv, cmd.env, unit=lease_unit_name(lease_id),
                              description=f"okuro engine {bundle_id} (lease {lease_id})")
        except Exception as exc:  # noqa: BLE001 — the budget never blocks a start
            logger.warning("engine %s: not placed in the RAM budget: %s", bundle_id, exc)
            return list(cmd.argv), dict(cmd.env), str(exc)

    def _options_for(self, bundle: Bundle, *, gpu_index, placements, detection) -> list:
        """The placement options to acquire, best first."""
        from okuro.inference import placement as P

        # Speed first (Q4): never offer an offload the broker could grant
        # while a GPU-speed placement only needs a wait or an idle eviction.
        if placements:
            return P.speed_first(list(placements))
        if gpu_index is not None:
            return [P.single_gpu(bundle, int(gpu_index), ctx=bundle.context_length)]
        return P.speed_first(P.plan(bundle, ctx=bundle.context_length, detection=detection,
                                    resident=P.resident_gb(self._broker, detection=detection)))

    def _fit_now_first(self, options: list) -> list:
        """Among options of one speed class (speed_first), the ones that fit
        NOW come first, each group in its preference order (class fix,
        2026-11-01). The broker grants the first option that fits and evicts
        idle tenants for the first one that does not: an isolated Make's age judge,
        writer and vision model all preferred gpu0, evicted each other there
        and blocked the render, while gpu1 sat idle and would have held them
        without evicting anything. ONE CARD BEFORE A SPLIT (owner D2,
        2026-11-22): every one-card option comes before any split, each group
        fit-now first — a split that fits now never jumps a one-card option
        (the broker decides whether that one card needs an unload first)."""
        if len(options) < 2:
            return options
        report = getattr(self._broker, "free_report", None)
        if report is None:
            return options
        free: dict[int, float] = {}

        def fits(place) -> bool:
            for gpu, need in (getattr(place, "need_gb", None) or {}).items():
                if gpu not in free:
                    try:
                        free[gpu] = float(report(int(gpu)).get("admissible_gb") or 0.0)
                    except Exception:  # noqa: BLE001 — unknown room: keep the order
                        return False
                if float(need) > free[gpu]:
                    return False
            return bool(getattr(place, "need_gb", None))

        def split(place) -> bool:
            return len(getattr(place, "need_gb", None) or {}) > 1

        out: list = []
        for group in ([p for p in options if not split(p)], [p for p in options if split(p)]):
            now = [p for p in group if fits(p)]
            out += now + [p for p in group if p not in now]
        return out

    def _learned_options(self, bundle_id: str, options: list, *,
                         bundle: Optional[Bundle] = None) -> list:
        """R3 — every card of every placement books ``bundle_id``'s MEASURED
        profile there (that placement: one card, a split, an offload) + 1 GiB;
        a card never measured books the largest estimate — the llama.cpp fit
        dry run of exactly this placement (:func:`fit_estimate`, run once and
        kept as the estimate), samples learned before profiles, the planner's
        own GB (Broker.size_options, the one sizing rule). Splits are sized
        per card too (they kept their plan before)."""
        import dataclasses

        sizer = getattr(self._broker, "size_options", None)
        if not options or sizer is None:
            return options
        try:
            from okuro.inference.profiles import MEASURED, placement_of

            store = self._broker.profiles()
            out = []
            for p in options:
                need = getattr(p, "need_gb", None) or {}
                if not dataclasses.is_dataclass(p) or not need:
                    out.append(p)
                    continue
                place = profile_placement(p)
                if bundle is not None and store is not None and not all(
                        (store.row(bundle_id, place, f"gpu{int(g)}") or {}).get("source")
                        == MEASURED for g in need):
                    self._seed_dry_run(bundle, p, place, store)
                (sized,), (why,) = sizer(bundle_id, [need], placements=[place],
                                         estimate_basis="planned")
                cap = {int(g): self._broker._gpu_capacity(int(g)) - self._broker.headroom_gb
                       for g in sized}
                # a profile above the card books the card (K7: it runs, offloading
                # nothing more); a PLAN above it stays as planned (never fits)
                sized = {g: round(min(float(v), max(cap[g], float(need.get(g, need.get(str(g), 0))
                                                                    or 0.0)))
                                  if cap[g] > 0 else float(v), 2)
                         for g, v in sized.items()}
                if sized != {int(g): round(float(v), 2) for g, v in need.items()}:
                    logger.info("%s: booking %s on %s (%s; plan %s)", bundle_id, sized, place, why,
                                {int(g): round(float(v), 2) for g, v in need.items()})
                    p = dataclasses.replace(p, need_gb=sized)
                out.append(p)
            return out
        except Exception:  # noqa: BLE001 — no profile store: the plan as it was
            logger.debug("profile of %s unavailable", bundle_id, exc_info=True)
            return options

    def _ram_and_profile(self, bundle: Bundle, options: list) -> dict:
        """``ram_gb`` (the most any placement option needs: its measured host
        profile, else the dry run's host bytes + --cache-ram, else the 16 GB
        engine default — all flagged estimates) and the profile keys R3
        learns the lease under (``profile`` = the bundle, ``placement`` per
        option)."""
        out: dict = {}
        if hasattr(self._broker, "ram_need"):
            places = [profile_placement(p) for p in options] or [None]
            try:
                out["ram_gb"] = max(self._broker.ram_need(bundle.id, "engine", placement=pl)
                                    for pl in places)
            except TypeError:                     # a broker without placements
                out["ram_gb"] = self._broker.ram_need(bundle.id, "engine")
        if hasattr(self._broker, "profile_of"):
            out["profile"] = bundle.id
            out["placement"] = [profile_placement(p) for p in options]
        return out

    def _seed_dry_run(self, bundle: Bundle, place_obj, place: str, store) -> None:
        """Run the fit dry run of a placement once and keep it as the
        estimate of every device it names (profiles.DRYRUN); a later measured
        run replaces it."""
        from okuro.inference.broker import BrokerRejection
        from okuro.inference.profiles import DRYRUN, HOST

        if not fit_dry_run_enabled() or bundle.engine != LLAMA_SERVER:
            return
        have = [r for r in store.rows(bundle.id) if r["placement"] == place]
        if any(r["source"] == DRYRUN for r in have):
            return
        gpus = [int(g) for g in getattr(place_obj, "gpus", ()) or ()]
        if not gpus:
            return
        # R1: the dry run's CUDA context is a GPU touch — under a lease, only
        # into room that is free now (no wait, no eviction); else no dry run
        try:
            lease = self._broker.acquire(f"{FIT_PREFIX}{bundle.id}",
                                         [{g: FIT_CONTEXT_GB for g in gpus}],
                                         caller=f"fit dry run of {bundle.id}", loading=False,
                                         opportunistic=True, holder_pid=os.getpid())
        except BrokerRejection:
            logger.info("%s: no free room for its fit dry run now — the other estimates",
                        bundle.id)
            return
        try:
            est = fit_estimate(bundle, place_obj)
        except Exception:  # noqa: BLE001 — no dry run: the other estimates
            logger.debug("%s: fit dry run unavailable", bundle.id, exc_info=True)
            est = None
        finally:
            try:
                self._broker.release(lease.lease_id)
            except Exception:  # noqa: BLE001 — the holder reaper ends it
                logger.debug("fit lease of %s not released", bundle.id, exc_info=True)
        for dev, gb in (est or {}).items():
            store.seed(bundle.id, place, dev if dev == HOST else str(dev), float(gb))
        if est:
            logger.info("%s on %s: fit dry run %s (the estimate until measured)", bundle.id,
                        place, est)

    def _reap_stale(self, bundle_id: str) -> None:
        """Forget a tracked engine whose process died or whose lease was taken
        (evicted by a waiter, expired): it cannot be serving any more."""
        eng = self._running.get(bundle_id)
        if eng is None:
            return
        dead = eng.process.poll() is not None
        gone = False
        evicted = False
        if not dead and hasattr(self._broker, "get_lease"):
            try:
                lease = self._broker.get_lease(eng.lease.lease_id)
                evicted = lease is not None and (lease.state == "evicted"
                                                 or getattr(lease, "phase", "") == "evicting")
                gone = lease is not None and (lease.state != "active" or evicted)
            except Exception:  # noqa: BLE001
                gone = False
        if gone and not evicted:
            # The lease ended WITHOUT the broker deciding to stop this engine
            # (an old-release reap expired it, a release elsewhere): its
            # process still runs. One with a request in flight is never
            # stopped (slotline step 1, p0 S1-19) — the broker's in-flight
            # count read now, at the action. It stays tracked; a later start
            # finds it idle.
            used = 0
            try:
                used = int(getattr(self._broker, "in_flight", lambda _l: 0)(eng.lease.lease_id) or 0)
            except Exception:  # noqa: BLE001 — unreadable: in use (never a guess of idle)
                used = 1
            if used > 0:
                logger.warning("engine %s: its lease %s ended while %d request(s) run on it — "
                               "not stopped", bundle_id, eng.lease.lease_id, used)
                return
        if dead or gone:
            logger.info("engine %s is gone (%s) — forgetting it", bundle_id,
                        "process exited" if dead else "lease revoked")
            self._running.pop(bundle_id, None)
            eng._stop.set()
            if not dead:
                self._terminate(eng.process)
            self._broker.release(eng.lease.lease_id)

    def _await_health(self, health_url: str, proc, *, lease_id: str = "",
                      endpoint: str, model_id: str) -> dict:
        """Poll the readiness URL until THIS engine answers, the process dies,
        or timeout. The lease is renewed while the weights load.

        Ready means three things, in this order: the port answers 2xx; its
        ``/v1/models`` lists ``model_id`` (each runtime serves the bundle id as
        its alias, :func:`build_command`); and the spawned process is still
        alive after that. A healthy port alone is not this engine: when two
        starts got the same port, the second cannot bind and dies within
        ~0.13 s, and its first poll was answered 200 by the OTHER model, so
        it was logged "engine up" and routed there (measured 2026-11-05,
        :13300). A port that lists other models, or a process that died while
        its port answered, raises ``EngineStartError("port answered by another
        model…")``. A model list that could not be read is asked again.

        Returns the start's two phases, on this runner's clock, at poll
        resolution: ``http_up_s`` — spawn until the server answered HTTP at all
        (any status); ``http_to_ready_s`` — from then until healthy (for
        llama-server: the 503 "Loading model" stretch). ``http_up_s`` is None
        when the first answer was already healthy."""
        t0 = self._clock()
        deadline = t0 + self.health_timeout_s
        answered: Optional[float] = None
        last_hb = t0
        unverified = ""
        while self._clock() < deadline:
            rc = proc.poll()
            if rc is not None:
                raise EngineStartError(f"engine process exited early (rc={rc})")
            res = self._health(health_url) or {}
            now = self._clock()
            if res.get("healthy"):
                who = self._identity(endpoint, model_id) or {}
                if who.get("serves") is False:
                    raise EnginePortTaken(
                        f"port answered by another model: {endpoint} serves "
                        f"{who.get('served') or 'no model list'}, not {model_id}")
                if who.get("serves") is True:
                    rc = proc.poll()
                    if rc is not None:
                        raise EnginePortTaken(
                            f"port answered by another model: the engine process exited "
                            f"(rc={rc}) while {endpoint} answered for {model_id}")
                    if answered is None:
                        return {"http_up_s": None, "http_to_ready_s": None,
                                "ready_s": round(now - t0, 2)}
                    return {"http_up_s": round(answered - t0, 2),
                            "http_to_ready_s": round(now - answered, 2),
                            "ready_s": round(now - t0, 2)}
                unverified = str(who.get("error") or "no answer")
            if answered is None and res.get("status") is not None:
                answered = now
            if lease_id and now - last_hb >= _LOAD_HEARTBEAT_S:
                self._broker.heartbeat(lease_id)
                last_hb = now
            self._sleep(self.health_poll_s)
        if unverified:
            raise EngineStartError(
                f"engine health check timed out after {self.health_timeout_s:.0f}s: the port "
                f"answered healthy but its model list could not be read ({unverified})")
        raise EngineStartError(f"engine health check timed out after {self.health_timeout_s:.0f}s")

    def _heartbeat_loop(self, eng: RunningEngine) -> None:
        """Renew the broker lease until stop is signalled or the process dies.
        A death releases the lease and the registry row here
        (:meth:`_forget_dead`), not at the next request or the lease TTL."""
        while not eng._stop.wait(self.heartbeat_interval_s):
            rc = eng.process.poll()
            if rc is not None:
                logger.warning("engine %s died (rc=%s); heartbeat loop exiting", eng.bundle_id, rc)
                self._forget_dead(eng)
                return
            if not self._broker.heartbeat(eng.lease.lease_id):
                logger.warning("engine %s lease %s gone; heartbeat loop exiting",
                               eng.bundle_id, eng.lease.lease_id)
                return

    def _forget_dead(self, eng: RunningEngine) -> None:
        """A dead engine leaves nothing behind for others: its lease is
        released (no phantom booking — measured 2026-11-05: "warm, 18.7GB,
        ready" for a dead engine until the next request or the 240 s TTL) and
        its registry row is dropped (no route to a port it no longer serves).

        It stays in ``_running`` on purpose: the gateway stops an owned engine
        through :meth:`stop` only while :meth:`get` still finds it, and falls
        back to a stop by bundle id — whichever engine serves that id then,
        possibly another process's. The next :meth:`start` of the bundle
        forgets it (:meth:`_reap_stale`). Both steps here are idempotent, so a
        concurrent :meth:`stop` does no harm."""
        eng._stop.set()
        try:
            self._broker.release(eng.lease.lease_id)
        except Exception:  # noqa: BLE001 — the TTL still ends it
            logger.exception("releasing the lease of dead engine %s failed", eng.bundle_id)
        try:
            self._registry.unregister(eng.bundle_id, pid=getattr(eng.process, "pid", None))
        except Exception:  # noqa: BLE001 — every registry read drops a dead row anyway
            logger.exception("unregistering dead engine %s failed", eng.bundle_id)

    def _terminate(self, proc) -> None:
        """SIGTERM the server, escalating to SIGKILL after a grace period."""
        try:
            proc.terminate()
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("terminate() raised: %s", exc)
            return
        try:
            proc.wait(timeout=_TERMINATE_GRACE_S)
        except Exception:
            try:
                proc.kill()
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("kill() raised: %s", exc)

    def stop(self, bundle_id: str) -> bool:
        """Stop a running engine and release its lease. False if not running."""
        eng = self._running.pop(bundle_id, None)
        if eng is None:
            return False
        eng._stop.set()
        if eng._hb is not None:
            eng._hb.join(timeout=_TERMINATE_GRACE_S)
        self._terminate(eng.process)
        self._broker.release(eng.lease.lease_id)
        self._registry.unregister(bundle_id, pid=getattr(eng.process, "pid", None))
        logger.info("engine down: %s", bundle_id)
        return True

    def stop_all(self) -> int:
        """Stop every running engine. Returns the count stopped."""
        count = 0
        for bundle_id in list(self._running.keys()):
            if self.stop(bundle_id):
                count += 1
        return count

    def adopt(self, bundle_id: str, *, endpoint: str, pid: int, lease_id: str,
              gpu_index: int, tier: str = "", start_ticks: Optional[int] = None) -> RunningEngine:
        """Re-attach to an engine a previous owner process started (and which
        holds its own lease, ``engine_holds_lease``): heartbeats resume here,
        :meth:`stop` and death cleanup work as for one started here. The
        caller has verified it (identity, health, lease) and adopted the
        lease (:meth:`Broker.take_over`)."""
        if bundle_id in self._running:
            raise EngineStartError(f"engine already running for bundle {bundle_id}")
        lease = self._broker.get_lease(lease_id)
        if lease is None:
            raise EngineStartError(f"{bundle_id}: lease {lease_id} unknown — not adoptable")
        eng = RunningEngine(
            bundle_id=bundle_id, endpoint=endpoint, gpu_index=int(gpu_index), tier=tier,
            lease=lease, process=AdoptedProcess(int(pid), start_ticks),
            log_path=_logs_root() / f"engine-{bundle_id}.log",
            gpus=tuple(getattr(lease, "gpus", ()) or (int(gpu_index),)))
        eng._hb = threading.Thread(
            target=self._heartbeat_loop, args=(eng,), name=f"engine-hb-{bundle_id}", daemon=True
        )
        eng._hb.start()
        self._running[bundle_id] = eng
        logger.info("engine adopted: %s pid %s %s (lease %s)", bundle_id, pid, endpoint, lease_id)
        return eng

    def get(self, bundle_id: str) -> Optional[RunningEngine]:
        return self._running.get(bundle_id)

    def list_running(self) -> list[RunningEngine]:
        return list(self._running.values())
