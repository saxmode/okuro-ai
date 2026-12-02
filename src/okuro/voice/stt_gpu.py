# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The speech recogniser (faster-whisper) on a graphics card as a
#          governed GPU tenant (okuro-ai-abilities p7, accepted 2026-09-30):
#          while its model is loaded it holds ONE okuro broker lease, kept
#          alive by a heartbeat, and after N minutes without use the model is
#          dropped and the lease released — the idle-unload rule every engine
#          follows (default 30 min). Dictation (batch + stream) and Listen's
#          file transcription load through here, so they share the model and
#          the lease. A recogniser on the CPU needs no lease and is untouched.
# index:
#   STT_MODEL_ID / DEFAULT_IDLE_MIN / ENV_IDLE / VRAM_GB / idle_unload_min
#   class GpuRecognisers  (load / touch / tick / unload_all / state)
#   RECOGNISERS           (the process-wide instance)
# AGENT_HEADER_END -->
"""Recognisers on a graphics card: one lease while loaded, released on idle.

Before this, a GPU recogniser was loaded straight onto the card by
``whisper_cpu`` / ``whisper_stream`` and stayed there for the life of the
process with no lease ("broker lease: pending integration"), invisible to the
broker's admission. Now:

* the FIRST load on a card acquires a lease sized for the model
  (:data:`VRAM_GB`) — admission like any engine (it may wait or be refused);
  a second model on the same card grows the same lease (``resize``);
* every use ``touch``-es; a heartbeat thread keeps the lease alive;
* after ``idle_unload_min`` without a use every model on that card is dropped
  and the lease released; the next use loads and leases again;
* a lease the broker no longer knows (evicted, expired) drops the models too —
  VRAM is never held unbooked.

Idle minutes: ``OKURO_STT_IDLE_UNLOAD_MIN`` → convention
``voice.stt.idle_unload_min`` → 30 (the same default as okuro's ComfyUI).
"""

from __future__ import annotations

import gc
import logging
import os
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.voice.stt_gpu")

STT_MODEL_ID = "stt:faster-whisper"
DEFAULT_IDLE_MIN = 30.0
ENV_IDLE = "OKURO_STT_IDLE_UNLOAD_MIN"
HEARTBEAT_S = 60.0
#: VRAM a recogniser is ESTIMATED to need on a card in float16 (weights +
#: decode working set) — only until the GPU owner has measured it there (R3):
#: large-v3 was booked at 4.5 GB and held up to 14.5 (p0 S3-01).
VRAM_GB = {"tiny": 0.6, "base": 0.8, "small": 1.2, "medium": 2.6, "large-v3-turbo": 2.4,
           "turbo": 2.4, "distil-large-v3": 2.4}
_LARGE_GB = 4.5


def profile_subject(size: str, compute_type: str) -> str:
    """The measured profile a recogniser is booked and learned under (R3):
    ``stt:faster-whisper/<size>/<compute>``."""
    return f"{STT_MODEL_ID}/{size}/{compute_type}"


def vram_gb(size: str) -> float:
    s = (size or "").lower()
    if s in VRAM_GB:
        return VRAM_GB[s]
    return _LARGE_GB if "large" in s else VRAM_GB.get(s.split(".")[0], _LARGE_GB)


def idle_unload_min(conv: Optional[dict] = None) -> float:
    env = os.environ.get(ENV_IDLE, "").strip()
    if env:
        try:
            return float(env)
        except ValueError:
            log.warning("%s=%r is not a number — using the default", ENV_IDLE, env)
    try:
        from okuro.inference.gpu_governor import _conv

        v = _conv("voice.stt.idle_unload_min", None, conv)
        if v is not None:
            return float(v)
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_IDLE_MIN


def _split(device: str) -> tuple[str, Optional[int]]:
    if device.startswith("cuda:"):
        return "cuda", int(device.split(":", 1)[1])
    return device, None


def _visible_cards() -> list:
    """The GPUs okuro sees, in index order (empty: none detected)."""
    try:
        from okuro.inference.comfy_revisions import visible_gpus

        return list(visible_gpus())
    except Exception:  # noqa: BLE001 — no detection: only the named card
        return []


def _local_ordinal(gpu: int) -> Optional[int]:
    """This process's CUDA ordinal of global GPU ``gpu`` (None: not visible)."""
    try:
        from okuro.capability import _visible_cuda_ordinal

        return _visible_cuda_ordinal(int(gpu))
    except Exception:  # noqa: BLE001
        return int(gpu)


def _default_load(size: str, device: str, compute_type: str):
    from faster_whisper import WhisperModel

    dev, index = _split(device)
    if dev == "cuda":
        # ctranslate2 loads cuBLAS by name at the first encode; bring the one
        # the voice-cuda extra installed into this process first (F3, 3.3.0).
        from okuro.system.native_deps import prepare_gpu_whisper

        prepare_gpu_whisper()
    kwargs: dict = {"device": dev, "compute_type": compute_type}
    if index is not None:
        kwargs["device_index"] = index
    return WhisperModel(size, **kwargs)


class GpuRecognisers:
    """Recogniser models on graphics cards, each card's models under one lease."""

    def __init__(self, *, broker_factory: Optional[Callable[[], Any]] = None,
                 loader: Callable[[str, str, str], Any] = _default_load,
                 clock: Callable[[], float] = time.monotonic,
                 idle_min: Optional[Callable[[], float]] = None,
                 heartbeat_s: float = HEARTBEAT_S, start_thread: bool = True,
                 cards: Optional[Callable[[], list]] = None):
        self._broker_factory = broker_factory
        self._cards = cards or _visible_cards
        self._broker = None
        self._load = loader
        self._clock = clock
        self._idle_min = idle_min or idle_unload_min
        self._heartbeat_s = heartbeat_s
        self._start_thread = start_thread
        self._lock = threading.RLock()
        self._models: dict[str, Any] = {}          # key -> model
        self._card_of: dict[str, int] = {}         # key -> gpu
        self._need: dict[str, float] = {}          # key -> GB
        self._lease: dict[int, str] = {}           # gpu -> lease id
        self._last_use: dict[int, float] = {}      # gpu -> last touch
        self._thread: Optional[threading.Thread] = None

    # -- broker ------------------------------------------------------------
    def broker(self):
        if self._broker is None:
            if self._broker_factory is not None:
                self._broker = self._broker_factory()
            else:
                from okuro.inference.broker import Broker

                self._broker = Broker()
        return self._broker

    # -- public ------------------------------------------------------------
    def load(self, size: str, device: str, compute_type: str):
        """The model for (size, compute), loaded and leased on first use.

        A ``cuda:N`` device names the PREFERRED card, not the only one: the
        first load asks the broker for any card the model fits on (N first)
        and loads where it is granted; later loads join the card that already
        holds a recogniser. Measured 2026-11-16: 190 of 190 recogniser leases
        in 7 days sat on GPU0 (the device was fixed at set-up), 32 were refused
        after waiting behind a video job there, while GPU1 had 13 GB free."""
        dev, want = _split(device)
        key = f"{size}/{compute_type}"
        with self._lock:
            m = self._models.get(key)
            if m is not None:
                self._last_use[self._card_of[key]] = self._clock()
                return m
            subject = profile_subject(size, compute_type)
            b = self.broker()
            if self._lease:
                # a card already holds a recogniser: the new one joins its lease
                gpu = want if want in self._lease else sorted(self._lease)[0]
                lease = self._lease[gpu]
                need = self._sized(b, subject, [{gpu: vram_gb(size)}])[0][gpu]
                total = need + sum(g for k, g in self._need.items() if self._card_of.get(k) == gpu)
                # admitted BEFORE it loads (R4), patient (R6) — never booked after the fact
                b.grow(lease, total, caller="stt", job=f"stt {key}", work=f"stt:{gpu}:{key}")
            else:
                order = [want] if want is not None else []
                order += [g for g in self._cards() if g not in order and _local_ordinal(g) is not None]
                # R3: each card books the recogniser's MEASURED peak there; the
                # table is only the estimate until it was measured
                opts = self._sized(b, subject, [{g: vram_gb(size)} for g in order]
                                   or [{want: vram_gb(size)}])
                # the model lives in THIS process: its lease dies with it
                got = b.acquire(STT_MODEL_ID, opts, caller="stt", loading=True,
                                holder_pid=os.getpid(), **self._profile_kw(b, subject))
                need = float(opts[int(getattr(got, "option", 0) or 0)].get(
                    int(getattr(got, "gpu_index", want if want is not None else 0)),
                    vram_gb(size)))
                lease = got.lease_id
                gpu = int(getattr(got, "gpu_index", want if want is not None else 0))
                self._lease[gpu] = lease
                total = need
            local = _local_ordinal(gpu)
            try:
                m = self._load(size, f"cuda:{gpu if local is None else local}", compute_type)
            except Exception:
                if not any(self._card_of.get(k) == gpu for k in self._models):
                    b.release(self._lease.pop(gpu))
                raise
            try:
                b.mark_ready(lease)
            except Exception:  # noqa: BLE001 — a lease already ready stays ready
                pass
            self._models[key] = m
            self._card_of[key] = gpu
            self._need[key] = need
            self._last_use[gpu] = self._clock()
            log.info("recogniser %s loaded on graphics card %s under lease %s (%.1f GB)",
                     size, gpu, lease, total)
        self._ensure_thread()
        return m

    @staticmethod
    def _sized(b, subject: str, options: list) -> list:
        """``options`` sized by the broker's ONE sizing rule (R3: measured
        beats the table), or as given by a broker without it."""
        sizer = getattr(b, "size_options", None)
        if sizer is None:
            return options
        try:
            return sizer(subject, options, legacy=[STT_MODEL_ID], estimate_basis="table")[0]
        except Exception:  # noqa: BLE001 — no store: the estimate
            log.debug("stt sizing unavailable", exc_info=True)
            return options

    @staticmethod
    def _profile_kw(b, subject: str) -> dict:
        """``profile=`` for a broker that learns profiles (Broker.profile_of)."""
        return {"profile": subject} if hasattr(b, "profile_of") else {}

    def touch(self, device: str) -> None:
        """A recogniser was used: every card holding one stays loaded (the
        device a caller names is only a preference — the model may sit on
        another card)."""
        with self._lock:
            now = self._clock()
            for gpu in self._lease:
                self._last_use[gpu] = now

    def tick(self) -> dict:
        """Heartbeat every lease; unload a card idle past its limit, or whose
        lease the broker dropped. Returns ``{gpu: "kept"|"idle"|"lost"}``."""
        out: dict = {}
        limit = float(self._idle_min()) * 60.0
        with self._lock:
            for gpu, lease in list(self._lease.items()):
                idle = self._clock() - self._last_use.get(gpu, 0.0)
                if idle >= limit:
                    self._unload(gpu, release=True)
                    out[gpu] = "idle"
                    continue
                alive = True
                try:
                    alive = bool(self.broker().heartbeat(lease))
                except Exception as exc:  # noqa: BLE001 — unknown: keep, retry next tick
                    log.debug("stt heartbeat failed: %s", exc)
                if not alive:
                    self._unload(gpu, release=False)
                    out[gpu] = "lost"
                else:
                    out[gpu] = "kept"
        return out

    def unload_all(self) -> None:
        with self._lock:
            for gpu in list(self._lease):
                self._unload(gpu, release=True)

    def state(self) -> dict:
        with self._lock:
            return {"leases": dict(self._lease),
                    "models": {k: self._card_of[k] for k in self._models}}

    # -- internals ----------------------------------------------------------
    def _unload(self, gpu: int, *, release: bool) -> None:
        for k in [k for k, g in self._card_of.items() if g == gpu]:
            self._models.pop(k, None)
            self._card_of.pop(k, None)
            self._need.pop(k, None)
        lease = self._lease.pop(gpu, None)
        self._last_use.pop(gpu, None)
        gc.collect()           # CTranslate2 frees the card when the model object goes
        if release and lease:
            try:
                self.broker().release(lease)
            except Exception as exc:  # noqa: BLE001
                log.warning("stt lease %s not released: %s", lease, exc)
        log.info("recogniser unloaded from graphics card %s (%s)", gpu,
                 "idle" if release else "lease gone")

    def _ensure_thread(self) -> None:
        if not self._start_thread:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="okuro-stt-lease",
                                            daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            time.sleep(self._heartbeat_s)
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — the loop never dies
                log.warning("stt lease tick failed: %s", exc)
            with self._lock:
                if not self._lease:
                    self._thread = None
                    return


RECOGNISERS = GpuRecognisers()

__all__ = ["DEFAULT_IDLE_MIN", "ENV_IDLE", "RECOGNISERS", "STT_MODEL_ID", "GpuRecognisers",
           "idle_unload_min", "vram_gb"]
