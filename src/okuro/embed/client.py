# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Embedding client for okuro.
# index: imports | def _local_fallback | def refresh_service_url | def embed | def embed_one | def embed_query | def to_bytes
# AGENT_HEADER_END -->
"""
Embedding client for okuro.

Calls a shared HTTP embedding service (default http://127.0.0.1:13334).
Falls back to loading a local model in-process if the service is unreachable —
but logs a warning so the fallback is not silent.

sentence-transformers is an optional dependency (one of the embed-* extras).
When it isn't installed, embed() raises ``EmbeddingsUnavailable`` with a clear
install hint instead of a confusing ImportError mid-request. Callers that
don't require embeddings (lexical search paths) should catch this and degrade.
"""

import concurrent.futures
import json
import logging
import os
import struct
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger("okuro.embed.client")

from okuro.embed.config import TIERS, TierSpec, load as load_config
from okuro.system.port_registry import embed_url as _resolve_embed_url


def _resolve_tier_spec() -> TierSpec:
    """Same tier-resolution precedence as embed.server — env → file → high."""
    env_tier = os.environ.get("OKURO_EMBED_TIER", "").lower().strip()
    if env_tier in TIERS:
        return TIERS[env_tier]  # type: ignore[index]
    try:
        cfg = load_config()
    except (ValueError, OSError):
        cfg = None
    if cfg is not None:
        return cfg.spec
    return TIERS["high"]


_TIER_SPEC: TierSpec = _resolve_tier_spec()
_OKURO_EMBED_URL = _resolve_embed_url()
_TIMEOUT = float(os.environ.get("OKURO_EMBED_TIMEOUT", "30"))
# Request sizing. One request is meant to take at most this share of _TIMEOUT,
# so the timeout only fires for a service that is stuck, never for one that is
# merely doing a big job on a slow host. Measured 2026-11-17 on a CPU (Ryzen 7
# 7700, 4 threads, low tier): ~1 ms per char, i.e. 8 cortex chunks = 39-68 s —
# a fixed "N texts per request" cannot fit every host, a measured rate can.
_REQUEST_SHARE = 0.25
_MAX_REQUEST_TEXTS = max(1, int(os.environ.get("OKURO_EMBED_REQUEST_MAX_TEXTS", "32")))
# Learned per process by _learn(): seconds per char, and the char budget of the
# next request (0 = one text — the first request, and the one after a timeout).
_s_per_char: float | None = None
_request_chars: float = 0.0
# Mirror server-side cap. Qwen3-Embedding-0.6B's 32k context produces
# multi-GB attention allocations on long inputs. Truncate at the same
# budget the embed service uses so daemon-side fallback can't OOM the GPU.
# Default raised 512 → 2048 (F14) to match the server and fit the larger
# token chunks the cortex chunker now emits. Override via OKURO_EMBED_MAX_SEQ.
_LOCAL_MAX_SEQ_LEN = int(os.environ.get("OKURO_EMBED_MAX_SEQ", "2048"))
# Hard ceiling on the in-process fallback (model load + encode). The fallback
# exists to survive a brief okuro-embed outage, NOT to freeze a tool call: a
# stalled local load that used to block read_memory for ~2.7h must instead
# fail fast so callers degrade (e.g. to lexical search). Override via
# OKURO_EMBED_FALLBACK_TIMEOUT.
_FALLBACK_TIMEOUT = float(os.environ.get("OKURO_EMBED_FALLBACK_TIMEOUT", "20"))
# The in-process model on a GPU (float32 0.6B + its batch working set): the
# estimate until the GPU owner measured it — 3.8 GB on gpu1, 2026-11-17 09:30.
_LOCAL_VRAM_GB = 4.0
# How long the fallback waits for GPU room before it loads on the CPU (part of
# _FALLBACK_TIMEOUT: a stalled load must never freeze a tool call).
_LOCAL_GPU_WAIT_S = 2.0

# When the embed HTTP service is unreachable we fall back to in-process
# encoding, but retrying HTTP on every single call spams the log with
# "connection refused" warnings during onboarding — before the service has
# been installed there's nothing listening on the embed port and every
# roles_match / cortex lookup logs a fresh ECONNREFUSED. Track the last
# failure and skip the HTTP probe until the circuit-breaker window elapses,
# so a long batch of embedding lookups produces ONE warning instead of dozens.
_SERVICE_BREAKER_S = 30.0
_service_failed_at: float = 0.0

_local_model = None
# Where _local_model was loaded ("cpu" | "cuda", as gpu_hold.device_for chose).
_local_device = "cpu"
_fallback_warned = False
# Single-worker pool used to bound the in-process fallback. Lazily created so
# importing the client costs nothing when the HTTP service is healthy.
_fallback_executor: concurrent.futures.ThreadPoolExecutor | None = None
# (executor, job, monotonic time) of a fallback job a caller already gave up
# on while it still runs — see _run_bounded. Keyed on the executor, so a fresh
# pool (a test resets it) never inherits another pool's stall.
_fallback_stalled: tuple | None = None
_fallback_lock = threading.Lock()


class EmbeddingsUnavailable(RuntimeError):
    """sentence-transformers isn't installed and the HTTP embed service is unreachable."""


class _ServiceBusy(Exception):
    """okuro-embed accepted the request but did not answer within _TIMEOUT."""


class _FallbackStalled(Exception):
    """A fallback job a caller already gave up on is still running."""

    def __init__(self, age_s: float):
        super().__init__(f"stalled for {age_s:.0f}s")
        self.age_s = age_s


def _local_model_dir() -> str | None:
    """Vendored model dir for the active tier IF present on disk, else None.

    ``None`` means an in-process load would require pulling the model from
    HuggingFace over the network — which must NEVER happen synchronously inside
    a tool call (see ``_local_fallback``).
    """
    p = Path(__file__).parent / "models" / _TIER_SPEC.bundled_dirname
    return str(p) if (p / "config.json").exists() else None


def _bundled_model_path() -> str:
    """Return the vendored model dir if present, else the HF id as fallback."""
    return _local_model_dir() or _TIER_SPEC.model_id


def _run_bounded(fn, timeout: float):
    """Run ``fn`` on the fallback worker, raising TimeoutError past ``timeout``.

    On timeout the worker thread is intentionally left running (a blocked
    native load/encode can't be cancelled) but the caller returns immediately.
    Because the fallback never touches the network (see ``_local_fallback``),
    a lingering worker does bounded local-disk/CPU work only.

    While that abandoned job still runs, a later caller raises
    :class:`_FallbackStalled` AT ONCE instead of queueing behind it for its
    own full ``timeout``. Measured 2026-11-28 on main 94df5cc09, a load stuck
    on IO, ``_FALLBACK_TIMEOUT`` 20 s: the second call and four concurrent
    ones after it each waited the whole 20 s — and in the shared daemon every
    such call holds one of the MCP tool workers (okuro.mcp._offload) for that
    long. Once the stuck job ends, the next caller tries again.
    """
    global _fallback_executor, _fallback_stalled
    with _fallback_lock:
        if _fallback_executor is None:
            _fallback_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="okuro-embed-fallback"
            )
        pool = _fallback_executor
        stalled = _fallback_stalled
        if stalled is not None and stalled[0] is pool and not stalled[1].done():
            raise _FallbackStalled(time.monotonic() - stalled[2])
        fut = pool.submit(fn)
    try:
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        with _fallback_lock:
            cur = _fallback_stalled
            if cur is None or cur[0] is not pool or cur[1].done():
                _fallback_stalled = (pool, fut, time.monotonic())
        raise


def _encode_local(texts: list[str], stop: threading.Event | None = None) -> list[list[float]]:
    """Load (once) and run the vendored model. Caller guarantees it exists.

    Encodes one micro-batch at a time and returns early once ``stop`` is set —
    the caller gave up (see _local_fallback), so nobody reads the rest. A job
    whose caller gave up while it was still queued starts nothing — not even
    the model load.
    """
    global _local_model, _local_device
    if stop is not None and stop.is_set():
        return []
    if _local_model is None:
        from sentence_transformers import SentenceTransformer

        # Force float32 weights. The model on disk carries a bf16 torch_dtype;
        # loaded as-is, the in-process path fed float32 inputs into bf16 weights
        # → "mat1 and mat2 must have the same dtype: float != BFloat16" matmul
        # crash. float32 is the safe last-resort dtype and matches the HTTP
        # server's CPU/MPS path.
        _model_kwargs = None
        try:
            import torch as _torch
            _model_kwargs = {"dtype": _torch.float32}
        except Exception:
            _model_kwargs = None
        # R1 (slotline step 3a): onto the GPU only under a lease the GPU owner
        # granted BEFORE the load — else the CPU. With no device named,
        # sentence-transformers picks CUDA: okuro-daemon put 3.8 GB on gpu1
        # unasked (2026-11-17 09:30).
        from okuro.inference import gpu_hold

        subject = f"embed:{_TIER_SPEC.model_id}"
        device, lease = gpu_hold.device_for(subject, estimate_gb=_LOCAL_VRAM_GB,
                                            caller="embed (in-process fallback)",
                                            wait_s=_LOCAL_GPU_WAIT_S)
        if device == "cpu":
            # The service's CPU thread cap holds in-process too: uncapped,
            # torch takes every core (the 600 % peg) — and in a cortex child
            # it would compete with the service it stands in for.
            import torch as _torch

            from okuro.embed.server import _cpu_thread_cap

            _torch.set_num_threads(_cpu_thread_cap())
        try:
            _local_model = SentenceTransformer(
                _local_model_dir(), device=device, model_kwargs=_model_kwargs,
            )
        except BaseException:
            if lease:
                gpu_hold.release(subject)
            raise
        gpu_hold.ready(lease)
        _local_model.max_seq_length = _LOCAL_MAX_SEQ_LEN
        _local_device = device
    step = 1 if _local_device == "cpu" else 8   # see server._CPU_ENCODE_BATCH
    out: list[list[float]] = []
    for s in range(0, len(texts), step):
        if stop is not None and stop.is_set():
            return out
        out.extend(_local_model.encode(texts[s:s + step], convert_to_numpy=True,
                                       batch_size=step).tolist())
    return out


def is_available() -> bool:
    """True when in-process embedding is possible (sentence-transformers installed).

    Answered by the import system's finder, NOT by importing it. Importing
    sentence-transformers pulls torch + transformers: measured 2026-11-15 at
    8.8 s CPU and 826 MB RSS per process (most of it unmarshalling their
    bytecode), and every 5-minute cortex child paid that just to learn a
    yes/no — via tier_policy.should_embed — while its embeddings go to
    okuro-embed over HTTP. A process that really embeds in-process imports it
    in _encode_local / _local_fallback.
    """
    import importlib.util

    try:
        return importlib.util.find_spec("sentence_transformers") is not None
    except (ImportError, ValueError):
        return False


_INSTALL_HINT = (
    "sentence-transformers is not installed. Re-run ./install.sh from the "
    "okuro repo (it now installs the embed extras automatically), or do it "
    "manually from the venv: `./venv/bin/pip install -e '.[embed-cpu]' "
    "--index-url https://download.pytorch.org/whl/cpu` "
    "(swap embed-cpu → embed-apple on macOS arm64, embed-cuda for NVIDIA, "
    "embed-rocm for AMD)."
)


def _local_fallback(texts: list[str]) -> list[list[float]]:
    """Last resort: load model in-process — bounded and offline-only.

    Two hard guarantees so a fallback can never freeze a tool call (the P1
    MCP-freeze defect):

    1. No synchronous network download. If the active tier's model isn't
       vendored on disk, loading it would pull from HuggingFace inside the
       request — raise ``EmbeddingsUnavailable`` instead. The model must be
       served by okuro-embed or pre-fetched out-of-band, never downloaded here.
    2. Bounded. The model load + encode runs under a hard timeout; a stall
       raises ``EmbeddingsUnavailable`` rather than blocking indefinitely.

    Callers already degrade on ``EmbeddingsUnavailable`` (e.g. lexical search).
    """
    global _fallback_warned
    if not _fallback_warned:
        logger.warning(
            "okuro-embed service unreachable at %s — loading model in-process. "
            "Each process doing this wastes ~600MB RAM. "
            "Check that okuro-embed.service is running.",
            _OKURO_EMBED_URL,
        )
        _fallback_warned = True

    # Checked BEFORE the import: importing sentence-transformers (torch +
    # transformers) only to refuse cost the first caller 2.9 s on this host
    # (measured 2026-11-28, tier model not vendored) and the process ~800 MB.
    if _local_model is None and _local_model_dir() is None:
        raise EmbeddingsUnavailable(
            f"okuro-embed is unreachable and the '{_TIER_SPEC.tier}' tier model "
            f"({_TIER_SPEC.model_id}) is not vendored on disk. Refusing to "
            "download from HuggingFace inside a request (it would freeze the "
            "caller). Start okuro-embed (`systemctl --user start okuro-embed`) "
            "or pre-fetch the model out-of-band."
        )

    try:
        import sentence_transformers  # noqa: F401
    except ImportError as exc:
        raise EmbeddingsUnavailable(_INSTALL_HINT) from exc

    stop = threading.Event()
    try:
        return _run_bounded(lambda: _encode_local(texts, stop), _FALLBACK_TIMEOUT)
    except _FallbackStalled as exc:
        raise EmbeddingsUnavailable(
            f"in-process embedding is still stalled ({exc.age_s:.0f}s since a "
            "caller gave up on it) while okuro-embed is down — failing at once "
            "instead of queueing behind it. Start okuro-embed "
            "(`systemctl --user start okuro-embed`)."
        ) from None
    except concurrent.futures.TimeoutError as exc:
        # The worker cannot be killed, but it stops at its next micro-batch:
        # an abandoned encode must not run on to the end of a large file.
        stop.set()
        raise EmbeddingsUnavailable(
            f"in-process embedding stalled past {_FALLBACK_TIMEOUT:.0f}s while "
            "okuro-embed is down — failing fast instead of hanging. Start "
            "okuro-embed (`systemctl --user start okuro-embed`)."
        ) from exc


def _next_request_end(texts: list[str], start: int) -> int:
    """End index of the request that starts at ``start``: at least one text,
    then as many as fit the char budget (and _MAX_REQUEST_TEXTS)."""
    end = start + 1
    total = len(texts[start])
    while (end < len(texts) and end - start < _MAX_REQUEST_TEXTS
           and total + len(texts[end]) <= _request_chars):
        total += len(texts[end])
        end += 1
    return end


def _learn(chars: int, seconds: float) -> None:
    """Size the next request from how fast the service just answered.

    Target: a request takes at most _REQUEST_SHARE of _TIMEOUT, so a slow
    host (a CPU at ~1 ms per char) sends one or two chunks per request and a
    GPU sends many. The budget at most doubles per request (slow start): a
    rate learned on short texts underestimates long ones.
    """
    global _s_per_char, _request_chars
    rate = seconds / max(1, chars)
    _s_per_char = rate if _s_per_char is None else 0.5 * _s_per_char + 0.5 * rate
    target = (_TIMEOUT * _REQUEST_SHARE) / max(_s_per_char, 1e-9)
    _request_chars = min(target, 2 * max(chars, _request_chars))


def refresh_service_url() -> str:
    """Re-resolve the okuro-embed URL after this install's ports changed in
    this process. Returns the new URL.

    ``_OKURO_EMBED_URL`` is read once, at import — and okuro's CLI imports this
    module at startup, before ``okuro init`` claims the install's ports. On a
    host whose 13334 belongs to another install, init's own embeds then went
    to THAT install's okuro-embed (probe L1, 2026-11-30: HTTP 401). The
    breaker is reset too: a failure against the old URL says nothing about
    the new one.
    """
    global _OKURO_EMBED_URL, _service_failed_at
    _OKURO_EMBED_URL = _resolve_embed_url()
    _service_failed_at = 0.0
    return _OKURO_EMBED_URL


def _post(texts: list[str]) -> list[list[float]]:
    """One /embed request. A read timeout (connected, no answer in time)
    raises _ServiceBusy; anything else propagates as unreachable."""
    payload = json.dumps({"texts": texts}).encode()
    req = urllib.request.Request(
        f"{_OKURO_EMBED_URL}/embed",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    try:
        # urllib wraps connect/send errors in URLError (incl. a connect
        # timeout); a timeout while WAITING for the answer arrives bare.
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            data = json.loads(resp.read())
    except urllib.error.URLError:
        raise
    except TimeoutError as exc:
        raise _ServiceBusy(str(exc) or "timed out") from exc
    _learn(sum(len(t) for t in texts), time.monotonic() - t0)
    return data["embeddings"]


def embed(texts: list[str]) -> list[list[float]]:
    """Generate embeddings via HTTP service, fallback to local model on error.

    Sent as several small requests, each sized to answer well inside
    _TIMEOUT on this host (see _learn). A service that is reachable but too
    slow is BUSY, not down: that raises EmbeddingsUnavailable and never starts
    the same work again in-process (on a GPU-less host that doubled the CPU load while
    the service kept encoding the abandoned request).
    """
    global _service_failed_at, _request_chars

    if not texts:
        return []

    # Circuit-breaker: skip the HTTP probe while it recently failed.
    # Without this, during onboarding (before the embed service is even
    # installed) every roles_match / cortex query repeats the
    # connect-refuse round trip + warning log. One warning per
    # _SERVICE_BREAKER_S window is enough.
    now = time.monotonic()
    if _service_failed_at and (now - _service_failed_at) < _SERVICE_BREAKER_S:
        return _local_fallback(texts)

    out: list[list[float]] = []
    i = 0
    try:
        while i < len(texts):
            j = _next_request_end(texts, i)
            out.extend(_post(texts[i:j]))
            i = j
        # Success resets the breaker — transient blips recover quickly.
        _service_failed_at = 0.0
        return out
    except _ServiceBusy as exc:
        _request_chars = 0.0   # next request: one text, then learn again
        raise EmbeddingsUnavailable(
            f"okuro-embed at {_OKURO_EMBED_URL} did not answer a "
            f"{j - i}-text request within {_TIMEOUT:.0f}s ({exc}) — busy, not "
            "down: not falling back to an in-process model (that would run the "
            "same work twice on this host). Retry later, or raise "
            "OKURO_EMBED_TIMEOUT on a slow host."
        ) from exc
    except Exception as exc:
        # First failure in this window: warn once. Subsequent failures
        # within _SERVICE_BREAKER_S skip the warning (handled by the early
        # return above).
        if not _service_failed_at or (now - _service_failed_at) >= _SERVICE_BREAKER_S:
            logger.warning(
                "okuro-embed unreachable at %s (%s) — using in-process model; "
                "suppressing this warning for %ds",
                _OKURO_EMBED_URL, exc, int(_SERVICE_BREAKER_S),
            )
        _service_failed_at = now
        # Requests already answered stand; only the rest goes in-process.
        return out + _local_fallback(texts[i:])


def embed_one(text: str) -> list[float]:
    """Generate embedding for a single text (DOCUMENT side — embed raw)."""
    return embed([text])[0]


# Instruction-tuned models (Qwen3-Embedding) are ASYMMETRIC: a retrieval QUERY
# must be wrapped "Instruct: {task}\nQuery: {q}" while documents are embedded
# raw. Skipping the wrapper collapses discrimination (every doc lands at
# cos~0.6) — the regression that made roles_match rank a UX task onto
# frontend-engineer. Non-instruction models (gte-modernbert) take the text
# as-is. Detect by the active tier's model id so switching tiers stays correct.
_DEFAULT_QUERY_INSTRUCTION = (
    "Given a task, retrieve the description of the expert role best suited to perform it."
)


def _is_instruction_model(spec: TierSpec = _TIER_SPEC) -> bool:
    return "qwen3-embedding" in spec.model_id.lower()


def embed_query(text: str, instruction: str | None = None) -> list[float]:
    """Embed a retrieval QUERY (asymmetric).

    For instruction-tuned models the query is wrapped with an instruction
    prefix; documents must still be embedded via ``embed``/``embed_one`` (raw).
    For non-instruction models the text is embedded unchanged, so callers can
    always route queries through here regardless of the active tier.
    """
    if _is_instruction_model():
        instr = instruction or _DEFAULT_QUERY_INSTRUCTION
        text = f"Instruct: {instr}\nQuery: {text}"
    return embed_one(text)


def to_bytes(vec: list[float]) -> bytes:
    """Pack float list into bytes for sqlite-vec (little-endian float32)."""
    return struct.pack(f"<{len(vec)}f", *vec)
