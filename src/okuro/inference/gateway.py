# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Loopback local-model gateway, hosted by okuro-gpu (option C,
#          2026-11-15 — okuro-daemon on an install that has not moved it,
#          gateway_host). One stable
#          endpoint (127.0.0.1:13337) for every INSTALLED bundle: OpenAI
#          /v1/models + /v1/chat/completions and Anthropic /v1/messages (+
#          count_tokens), proxied by `model` to the engine serving it, which
#          is started on demand and unloaded (real kill) after an idle time.
#          A bundle that is not activated yet is ACTIVATED on its first use,
#          through the same GPU queue, before the request is served. Decision
#          bundles (capability "decide") answer POST /v1/decide (alias
#          /v1/systemone, the Jev wire shape) with typed, calibrated decisions.
# index:
#   constants / idle + queue-wait config
#   class ModelUnavailable
#   class LocalModelManager   (also the Studio's manager: caller_prefix, require_activated)
#     models / resolve_model / acquire / acquire_ex / release / owns / unload / tick
#     note_caller / callers / note_helper (a writing job's model, recorded in the ledger)
#     unload_idle / sweep_owned / sweep_orphans / stop_all
#     _activate / _ensure_activated / _start / _stop / _default_start
#     decision_model         (which decide bundle answers a /v1/decide)
#   class ContextBook        (an engine's SHARED context is a capacity: each request books
#                             its prompt + answer limit, the rest of the context without
#                             one, the whole when not countable; runs when it fits, else
#                             waits in line; never "Context size has been exceeded")
#     _answer_limit / _engine_context (/props) / _prompt_tokens (/apply-template + /tokenize)
#   def build_app            (Starlette ASGI app — injectable manager + transport;
#                             note_asker: who asks each model and why — X-Okuro-Purpose
#                             from okuro units only —, GET /okuro/callers,
#                             POST /okuro/warm: load a model into FREE room only,
#                             POST /okuro/ready: phase 1 — wait for the GPU grant,
#                             NDJSON keep-alive; X-Okuro-Ready: 1 = phase 2,
#                             never queues; a client that hangs up gives its
#                             queue place back)
#   REQUESTS / def in_flight_requests  (this process's gateway requests, named — the
#                             daemon's deploy drain waits for them)
#   async def run_housekeeping (orphan sweep, then manager.tick every minute)
#   async def serve          (one door: bind loopback or take a socket, run; housekeeping
#                             and engine teardown optional — okuro-gpu runs ONE manager
#                             behind two doors and does both once)
# AGENT_HEADER_END -->
"""The local-model gateway.

Why a gateway and not the engines' own ports: every engine binds a dynamic
port in 13300–13332 when it starts, and it only exists while it runs. A client
— the bridge's ``local`` provider, Claude Code (``ANTHROPIC_BASE_URL``),
OpenCode, Continue, aider — needs ONE address that is always there and that
answers for a model whether or not its engine is up right now. This is it.

Lifetime of an engine behind the gateway:

- **activate on first use** — a model that is installed but has never been run
  here is offered (``/v1/models`` says ``state: installed``,
  ``first_use_wait: true``) and the first request for it pays for the proof:
  the manager runs :func:`okuro.inference.activation.activate_bundle` at
  INTERACTIVE priority through the same GPU queue, which loads it, proves chat
  + speed + tools, measures VRAM, stops it, and stamps the bundle — then the
  request is served from a fresh engine. Nothing is activated eagerly: no
  bulk pass, no background sweep of the store, and a first-use activation that
  cannot get the GPU in time is reported to the caller instead of being queued
  for the daemon. A failed one is stamped and held off
  (:func:`okuro.inference.activation.recent_failure`) so a retrying client
  cannot turn one broken bundle into a stream of GPU loads.
- **start on demand, through the queue** — a request names ``model`` (a bundle
  id, or a tier alias ``fast`` / ``standard`` / ``quality`` / ``long-ctx``,
  which resolve to activated models only); if no engine serves it, the manager
  plans the placements
  (:func:`okuro.inference.placement.plan` at the activated ``serving_ctx``,
  activated GPU first, GPUs the engine failed on excluded) and starts one
  under an INTERACTIVE lease: it waits its turn in the GPU queue — PATIENT by
  default (the broker's deadline follows when the blocker is expected to free
  the room: a runtime's current job by its learned duration, capped by
  ``broker.PATIENCE_CAP_S``), or a fixed ``OKURO_LOCAL_QUEUE_WAIT_S`` when it
  is set — then the request is answered 503 with the queue position, the
  reason, what it waited for and that ETA.
- **scheduled callers (P5)** — a request with ``X-Okuro-Priority: background``
  loads (activates or starts) at BACKGROUND priority under the GPU owner's
  admission policy, the runtime doors' rule: at night, with user programs
  holding the GPU, it is skipped at once — ``503``, ``X-Okuro-Skipped: 1``,
  ``kind: skipped`` + ``explain``, no Retry-After — and the owner is told; by
  day it waits and the owner is alerted. Without the header a request is
  interactive and waits (alerted by night too). The decisions, events and
  notices are the broker's policy's (:mod:`okuro.inference.gpu_policy`).
- **kept ready without a request** — ``POST /okuro/warm {model}`` loads an
  ACTIVATED model's engine into room that is free NOW (an opportunistic
  broker request at background priority: it never evicts, never waits, never
  alerts) or, when it is up, touches its idle clock. No room → 503 ``kind:
  no_room``: nothing was evicted or queued, the caller asks again later. The
  engine is an ordinary evictable one — a picture that needs its room still
  stops it. (Studio keeps its reader ready this way.)
- **waiting is not generating (two phases)** — ``POST /okuro/ready {model}``
  is PHASE 1: it waits for the model's GPU grant (activation and start
  included) exactly as a request would — patient, bounded by the broker's
  deadline — and answers ``200`` NDJSON at once: a ``{"state": "waiting"}``
  line every :data:`READY_KEEPALIVE_S` while it waits, then ONE final
  ``{"state": "ready"}`` or ``{"state": "failed", "status", "error"}`` (the
  same error object a one-phase request would get). PHASE 2 is the request
  itself with ``X-Okuro-Ready: 1``: it never queues — an engine that is not
  up (evicted between the phases) answers ``409 kind: not_ready`` and the
  client goes back to phase 1. So a client's own timeout bounds GENERATION
  only, and a waiter's patience is the broker's along the whole chain
  (okuro.bridge.local.wait_ready is the client).
- **a caller that hangs up gives its queue place back** — the proxy, the
  decide route and phase 1 watch the client connection while they wait for a
  grant: once every client waiting on a start is gone, the broker drops its
  ticket within a poll (``should_continue``; GPU event ``refused:
  abandoned``). A load already granted runs to its end.
- **in flight is counted on the lease** — every proxied request holds a
  ``begin_use``/``end_use`` count on the engine's lease, so no waiter, no idle
  unload and no other process can stop an engine mid-request. An idle one
  (nothing in flight) is evictable: a waiter that needs the GPU stops it for
  real (contention-aware unload) instead of being refused.
- **owned by this process** — the manager's EngineRunner holds the broker lease
  and its heartbeat thread lives in the long-lived process that hosts the
  gateway — okuro-gpu (:mod:`okuro.inference.gateway_host`), which restarts
  only when nothing is in flight through any of its doors — so a lease no
  longer dies with whichever short-lived process started the engine, and a
  deploy's okuro-daemon restart never touches an engine.
- **idle unload** — an engine with no request in flight for ``idle_s``
  (default 30 min; ``OKURO_LOCAL_IDLE_UNLOAD_S`` or convention
  ``inference.local_idle_unload_min``) is stopped for real: process killed,
  lease released, registry row removed.
- **orphans** — a text engine whose lease is gone (its owner died) or whose
  owner was a previous gateway process is killed on the next tick; nothing
  else will ever free that VRAM.
- **teardown** — okuro-gpu stops the engines its manager owns once both doors
  have finished what is in flight (it restarts only at idle). okuro-daemon,
  when it still hosts the gateway, NEVER stops an engine on its way out: its
  stop lets in-flight answers finish, and what it leaves is the next owner's
  orphan sweep's (a deploy restart must not be what kills inference).

Loopback only: :func:`serve` refuses any host but 127.0.0.1 / ::1 / localhost.
No local inference (no GPU, no bundle) degrades cleanly: ``/v1/models`` is
empty, ``/health`` answers 503 ``no-local-models``, a request 404s — nothing
starts, nothing crashes. Bundles on disk but none activated yet is a working
state, not a broken one: ``/health`` answers 200 ``activation-required``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

from okuro.system.inflight import InFlight

log = logging.getLogger("okuro.inference.gateway")

#: the ledger write that ends a request's use (Broker.end_use: a SQLite write
#: under busy_timeout 10 s) never runs on the event loop the gateway — inside
#: the GPU owner, every door and the status — runs on (slotline step 1, p0
#: S3-15): one FIFO thread takes it, so a request's end never overtakes it
_END_USE: list = []
_END_USE_LOCK = threading.Lock()


def _end_use_pool():
    with _END_USE_LOCK:
        if not _END_USE:
            from concurrent.futures import ThreadPoolExecutor

            _END_USE.append(ThreadPoolExecutor(1, thread_name_prefix="okuro-gateway-end-use"))
        return _END_USE[0]


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
GATEWAY_CALLER_PREFIX = "local-gateway"
#: askers kept per model (LocalModelManager.note_caller)
CALLERS_KEPT = 8
#: a connection's asker is looked up once and kept this long (keep-alive reuse)
CALLER_CACHE_S = 60.0
#: the units whose X-Okuro-Purpose words are kept: okuro's own services. Any
#: other caller's words are ignored — the GPU page never repeats them.
PURPOSE_UNITS = frozenset({"okuro-orchestrator.service", "okuro-daemon.service"})
#: Every manager caller is ``<prefix>:<pid>``; an engine whose owner pid is
#: dead is an orphan whichever manager started it.
MANAGER_CALLER_PREFIXES = (GATEWAY_CALLER_PREFIX, "studio-text", "serving")
DEFAULT_IDLE_S = 30 * 60.0
DEFAULT_QUEUE_WAIT_S = 120.0
_TICK_S = 60.0
#: POST /okuro/ready writes a progress line at least this often while it waits.
READY_KEEPALIVE_S = 10.0
#: A phase-2 request says it already waited for its grant (never queues).
READY_HEADER = "X-Okuro-Ready"
#: How often a waiting request looks whether its client is still there.
DISCONNECT_POLL_S = 0.5
# Response headers that describe the hop, not the payload.
_HOP_HEADERS = {"content-length", "transfer-encoding", "connection", "keep-alive",
                "content-encoding", "server", "date"}
# Request headers worth forwarding to the engine.
_FORWARD_HEADERS = ("content-type", "accept", "anthropic-version", "anthropic-beta")
_TIER_ALIASES = ("fast", "standard", "quality", "long-ctx")


def idle_unload_s() -> float:
    """Idle time before an engine is unloaded: env, then convention, then 30 min."""
    raw = os.environ.get("OKURO_LOCAL_IDLE_UNLOAD_S", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            log.warning("OKURO_LOCAL_IDLE_UNLOAD_S=%r is not a number — using default", raw)
    try:
        from okuro.yu.conventions import get_convention

        minutes = get_convention("inference.local_idle_unload_min", None)
        if minutes is not None:
            return max(0.0, float(minutes) * 60.0)
    except Exception:  # noqa: BLE001 — config must never stop the gateway
        pass
    return DEFAULT_IDLE_S


def queue_wait_s() -> Optional[float]:
    """How long a request waits in the GPU queue before a 503: a fixed
    ``OKURO_LOCAL_QUEUE_WAIT_S`` when set, else None = patient (the broker's
    deadline follows the blocker's ETA). Measured 2026-11-15: the fixed 120 s
    ran out while a Make render held the card for 150-600 s — every
    translator step of the next film was refused (HTTP 503)."""
    raw = os.environ.get("OKURO_LOCAL_QUEUE_WAIT_S", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            log.warning("OKURO_LOCAL_QUEUE_WAIT_S=%r is not a number — waiting patiently", raw)
    return None


def gateway_enabled() -> bool:
    return os.environ.get("OKURO_LOCAL_GATEWAY", "").strip().lower() not in (
        "0", "off", "false", "no")


class NotActivated(RuntimeError):
    """A warm (``opportunistic``) start for a model that is not activated: a
    warm never pays an activation — the model's first real use does."""


class ModelUnavailable(RuntimeError):
    """A local model could not be served right now.

    ``queue`` carries the broker's wait status (position, reason) when the
    request timed out in the GPU queue. ``activation`` carries the first-use
    activation stamp when that is what did not succeed — state, reason and the
    per-GPU results, so the caller reads what happened instead of a bare 503.
    """

    def __init__(self, message: str = "", *, queue: Optional[dict] = None,
                 activation: Optional[dict] = None, skipped: bool = False,
                 explain: Optional[dict] = None):
        super().__init__(message)
        self.queue = queue or {}
        self.activation = activation or {}
        #: P5: the night rule skipped this scheduled (background) request —
        #: user programs hold the GPU. A clean skip, not a failure: the door
        #: answers 503 with ``X-Okuro-Skipped`` and ``explain`` (who holds what).
        self.skipped = bool(skipped)
        self.explain = explain or (self.queue.get("explain") if self.queue else None) or {}


#: Error kinds of a start that FAILED — not a GPU that is busy. A client
#: honours ``Retry-After`` (the start guard's remaining backoff) instead of
#: asking again at once: asking sooner is refused without a lease anyway.
START_FAILED, BACKING_OFF, ON_COLD_MEDIA = "start_failed", "backing_off", "on_cold_media"
START_FAILURE_KINDS = (START_FAILED, BACKING_OFF, ON_COLD_MEDIA)


class ModelStartFailed(ModelUnavailable):
    """The model's engine could not be STARTED — a different thing from "no
    GPU room". ``kind`` :data:`START_FAILED` (this request's start failed) or
    :data:`BACKING_OFF` (earlier starts failed; refused before any lease
    until the backoff is spent). ``cause`` is the start guard's cause class
    (missing_files, crash, oom, …), ``retry_after_s`` the backoff left — the
    wire's ``Retry-After``."""

    def __init__(self, message: str = "", *, kind: str = START_FAILED,
                 cause: Optional[str] = None, retry_after_s: Optional[float] = None, **kw):
        super().__init__(message, **kw)
        self.kind = kind
        self.cause = cause
        self.retry_after_s = retry_after_s


class ModelOnColdMedia(ModelStartFailed):
    """The model's weights are on cold media (the RAID): okuro never runs a
    model from there (engine.EngineOnColdMedia). A real request reads it as
    a start failure (503 ``kind: on_cold_media``, Retry-After, a need marked
    for a parked unit); a warm answers it plainly — not "no room", which it
    is not."""

    def __init__(self, message: str = "", *, parked: bool = False, **kw):
        kw.setdefault("kind", ON_COLD_MEDIA)
        kw.setdefault("cause", ON_COLD_MEDIA)
        super().__init__(message, **kw)
        self.parked = parked


class ModelNotReady(ModelUnavailable):
    """A phase-2 request (``X-Okuro-Ready: 1``) for a model whose engine is
    not up — evicted between the phases: 409 ``kind: not_ready``, the client
    waits for its grant again (POST /okuro/ready). Never queued."""


class CallerGone(ModelUnavailable):
    """Every client waiting on this start hung up: nothing is started."""


def _start_failed(bundle_id: str, exc, *, kind: str = START_FAILED) -> "ModelStartFailed":
    """An engine start refusal/failure (engine.EngineStartError) as the
    gateway's :class:`ModelStartFailed`, keeping cause and Retry-After."""
    from okuro.inference.engine import EngineBackingOff

    if isinstance(exc, EngineBackingOff):
        kind = BACKING_OFF
    return ModelStartFailed(f"could not start {bundle_id}: {exc}", kind=kind,
                            cause=getattr(exc, "cause", None),
                            retry_after_s=getattr(exc, "retry_after_s", None))


@dataclass
class _Tracked:
    endpoint: str
    owned: bool
    last_used: float
    in_flight: int = 0
    lease_id: str = ""
    gpu: Optional[int] = None


@dataclass
class LocalModelManager:
    """Which local model runs where, started on demand, unloaded when idle.

    ``starter(bundle_id) -> (endpoint, lease_id, gpu[, held])``,
    ``stopper(bundle_id) -> bool`` and ``activator(bundle_id) -> stamp`` are
    injectable for tests; the defaults run real engines through one
    EngineRunner owned by this process and the real activation. ``held``
    says the starter already counted the triggering request on the lease.

    ``lister`` / ``installed_lister`` are the two halves of the catalog:
    what okuro has proved here, and what is on disk awaiting a first-use
    activation.

    The Studio runs the same class in its own process (``caller_prefix``
    ``studio-text``, ``require_activated=False``, never idle-unloaded): the
    broker queue and the lease in-flight counts are what keep two managers
    from stepping on each other's engines.
    """

    starter: Optional[Callable[[str], tuple]] = None
    stopper: Optional[Callable[[str], bool]] = None
    lister: Optional[Callable[[], list]] = None
    installed_lister: Optional[Callable[[], list]] = None
    activator: Optional[Callable[[str], dict]] = None
    clock: Callable[[], float] = time.monotonic
    idle_s: Optional[float] = None
    registry: object = None
    broker: object = None
    caller_prefix: str = GATEWAY_CALLER_PREFIX
    #: okuro-gpu's manager: its engines hold their own leases and outlive the
    #: process, and a new process re-attaches to them (:meth:`adopt_running`)
    adopt_engines: bool = False
    require_activated: bool = True
    priority: str = "interactive"
    wait_s: Optional[float] = None
    _state: dict = field(default_factory=dict)
    _locks: dict = field(default_factory=dict)
    _guard: threading.Lock = field(default_factory=threading.Lock)
    _runner: object = None
    #: WHO asked each model lately (door_caller): bundle id -> the last askers,
    #: newest last — the GPU page names a model's work by it
    _callers: dict = field(default_factory=dict)
    #: (unit, pid, bundle id) the writing guard recorded a helper for already
    #: (note_helper): it is not asked again
    _helpers_noted: set = field(default_factory=set)
    #: bundle id -> the should_continue of every request waiting on it now
    #: (None = a caller that cannot hang up): a start is abandoned only when
    #: ALL of them are gone
    _waiters: dict = field(default_factory=dict)
    #: the tokens every request of this process holds in each engine's shared
    #: context (:class:`ContextBook`) — one for every door of this manager
    context_book: "ContextBook" = field(default_factory=lambda: ContextBook())
    #: bundle id -> the lease id each OPEN request of this process was counted
    #: on (one entry per acquire, removed by its release): a release ends
    #: exactly a lease a request was counted on — never the lease tracked now,
    #: which an engine restart may have replaced (GPU architecture v1, step 1c)
    _counted: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.idle_s is None:
            self.idle_s = idle_unload_s()
        if self.wait_s is None:
            self.wait_s = queue_wait_s()
        self.caller = f"{self.caller_prefix}:{os.getpid()}"

    # ---- catalog ---------------------------------------------------------
    def _activated(self) -> list[dict]:
        if self.lister is not None:
            return list(self.lister())
        from okuro.bridge.local_models import activated_models

        return activated_models(include_decide=True)

    def _installed(self) -> list[dict]:
        """Bundles on disk a text engine can serve that are NOT activated yet.

        Offerable — the first request for one activates it — but never a tier
        target and never started without that activation.
        """
        if self.installed_lister is not None:
            return list(self.installed_lister())
        from okuro.bridge.local_models import installed_models

        return installed_models(include_decide=True)

    def _tiers(self, activated: list[dict]) -> dict:
        from okuro.bridge.local_models import tier_map

        explicit = {}
        try:
            from okuro.bridge.config import _load_config_raw

            explicit = ((_load_config_raw().get("providers") or {}).get("local") or {}).get("models") or {}
        except Exception:  # noqa: BLE001
            explicit = {}
        return tier_map(activated, explicit)

    def models(self) -> list[dict]:
        """Every local model for /v1/models, activated and installed alike.

        Each row says which state it is in (``state``, ``activated``) and
        whether asking for it costs a first-use activation
        (``first_use_wait``). Only activated models hold tiers.
        """
        activated = self._activated()
        tiers = self._tiers(activated)
        with self._guard:
            running = set(self._state)
        out = []
        for m in activated:
            out.append({**m, "state": m.get("state") or "activated", "activated": True,
                        "first_use_wait": False,
                        "tiers": [t for t, bid in tiers.items() if bid == m["id"]],
                        "running": m["id"] in running})
        for m in self._installed():
            out.append({**m, "state": m.get("state") or "none", "activated": False,
                        "first_use_wait": True, "tiers": [], "running": False})
        return out

    def reasoning_for(self, bundle_id: str) -> Optional[dict]:
        """The reasoning-off switch for ``bundle_id``, or None. Keyed by the
        resolved bundle id, so a tier alias and the id agree."""
        for m in self.models():
            if m["id"] == bundle_id:
                return m.get("reasoning")
        return None

    def tools_ok(self, bundle_id: str) -> Optional[bool]:
        """What ``bundle_id``'s activation proved about tool calling: True,
        False (its tool round trip failed — it serves chat only) or None (not
        claimed, or not activated yet)."""
        for m in self.models():
            if m["id"] == bundle_id:
                return m.get("tools_ok")
        return None

    def resolve_model(self, name: Optional[str]) -> Optional[str]:
        """Bundle id for a request's ``model``.

        An activated id, an INSTALLED id (it gets activated on first use), or
        a tier alias — aliases resolve to activated models only, so routing
        by tier never lands on a model okuro has not proved.
        """
        if not name:
            return None
        activated = self._activated()
        ids = {m["id"] for m in activated}
        if name in ids:
            return name
        if any(m["id"] == name for m in self._installed()):
            return name
        alias = name.split("/", 1)[1] if name.startswith("local/") else name
        if alias in _TIER_ALIASES:
            return self._tiers(activated).get(alias)
        return None

    def decision_model(self, name: Optional[str] = None) -> Optional[dict]:
        """The decide bundle row that answers a ``/v1/decide``, or None.

        ``name`` (a bundle id) wins when it is a decide bundle. Otherwise
        ``OKURO_DECIDE_MODEL``, then the activated decide bundle with the
        fastest measured probe, then an installed one (it is activated on
        this first use). A chat model is never picked: it was not trained to
        put the answer in one letter.
        """
        rows = [m for m in self.models() if m.get("capability") == "decide"]
        if not rows:
            return None
        wanted = name or os.environ.get("OKURO_DECIDE_MODEL", "").strip() or None
        if wanted and wanted != "decide":
            return next((m for m in rows if m["id"] == wanted), None)

        def speed(m: dict) -> float:
            ms = ((m.get("decide") or {}).get("probe_ms")) or []
            return sum(ms) / len(ms) if ms else float("inf")

        ready = sorted((m for m in rows if m.get("activated")), key=lambda m: (speed(m), m["id"]))
        return ready[0] if ready else sorted(rows, key=lambda m: m["id"])[0]

    # ---- request lifecycle -----------------------------------------------
    def _lock_for(self, bundle_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(bundle_id, threading.Lock())

    def _registry(self):
        if self.registry is None:
            from okuro.inference.engine_registry import EngineRegistry

            self.registry = EngineRegistry()
        return self.registry

    def _live_row(self, bundle_id: str) -> Optional[tuple[str, str]]:
        """``(endpoint, lease_id)`` of the live engine serving ``bundle_id``."""
        reg = self._registry()
        lookup = getattr(reg, "lookup", None)
        if lookup is not None:
            row = lookup(bundle_id)
            return (row["endpoint"], row.get("lease_id") or "") if row else None
        ep = reg.resolve(bundle_id)
        return (ep, "") if ep else None

    def _own_engine_died(self, bundle_id: str) -> bool:
        """The engine this manager's runner started for ``bundle_id`` has
        exited. Asked of the process itself: the registry row is keyed by
        bundle id, so after another process registered the same id it shows
        THAT engine alive — and the dead one's port may be another model's."""
        eng = self._runner.get(bundle_id) if self._runner is not None else None
        return eng is not None and eng.process.poll() is not None

    def _begin_use(self, lease_id: str) -> bool:
        """Count a request on the lease. False only when it is being evicted
        or is gone — then its engine must not be used."""
        if not lease_id:
            return True
        fn = getattr(self._broker(), "begin_use", None)
        if fn is None:
            return True
        try:
            return fn(lease_id) is not False
        except Exception:  # noqa: BLE001 — an unreadable ledger never blocks a request
            log.exception("begin_use(%s) failed", lease_id)
            return True

    def _end_use(self, lease_id: str) -> None:
        fn = getattr(self._broker(), "end_use", None) if lease_id else None
        if fn is not None:
            try:
                fn(lease_id)
            except Exception:  # noqa: BLE001
                log.exception("end_use(%s) failed", lease_id)

    def _lease_in_flight(self, lease_id: str) -> int:
        fn = getattr(self._broker(), "in_flight", None) if lease_id else None
        if fn is None:
            return 0
        try:
            return int(fn(lease_id) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def acquire(self, bundle_id: str, *, on_status: Optional[Callable[[str], None]] = None,
                priority: Optional[str] = None,
                should_continue: Optional[Callable[[], bool]] = None,
                start: bool = True) -> str:
        """Endpoint serving ``bundle_id``, starting it if needed; counts a request in flight."""
        return self.acquire_ex(bundle_id, on_status=on_status, priority=priority,
                               should_continue=should_continue, start=start)[0]

    def _someone_waits(self, bundle_id: str) -> bool:
        """Whether any request waiting on ``bundle_id`` still has its client."""
        with self._guard:
            waiting = list(self._waiters.get(bundle_id) or ())
        for alive in waiting:
            if alive is None:
                return True
            try:
                if alive():
                    return True
            except Exception:  # noqa: BLE001 — an unreadable client counts as there
                return True
        return not waiting

    def acquire_ex(self, bundle_id: str, *,
                   on_status: Optional[Callable[[str], None]] = None,
                   priority: Optional[str] = None,
                   opportunistic: bool = False,
                   should_continue: Optional[Callable[[], bool]] = None,
                   start: bool = True) -> tuple[str, bool]:
        """``(endpoint, started_now)``; the request is counted until :meth:`release`.

        ``priority`` is THIS request's place in the GPU queue when it has to
        load something (activation or start): ``background`` for a scheduled
        caller (P5 — skipped at night when user programs hold the GPU,
        :class:`ModelUnavailable` with ``skipped``), ``interactive`` otherwise;
        None = the manager's own. An engine that is already up serves anyone.
        ``opportunistic`` — a start (when one is needed) takes only room that
        is free NOW: never evicts, never waits (:meth:`Broker.acquire`), and
        never activates (:class:`NotActivated`).

        ``should_continue`` — False once this request's client hung up. A
        start it is waiting on (queued for the GPU, or for another request's
        start behind the per-bundle lock) is abandoned once EVERY request
        waiting on this bundle is gone (:class:`CallerGone`, the broker drops
        the ticket). ``start=False`` — phase 2 of a two-phase request: an
        engine that is not up is :class:`ModelNotReady`, never started.
        """
        with self._guard:
            self._waiters.setdefault(bundle_id, []).append(should_continue)
        try:
            return self._acquire_ex(bundle_id, on_status=on_status, priority=priority,
                                    opportunistic=opportunistic,
                                    should_continue=should_continue, start=start)
        finally:
            with self._guard:
                ws = self._waiters.get(bundle_id) or []
                if should_continue in ws:
                    ws.remove(should_continue)
                if not ws:
                    self._waiters.pop(bundle_id, None)

    def _acquire_ex(self, bundle_id: str, *, on_status, priority, opportunistic,
                    should_continue, start) -> tuple[str, bool]:
        with self._lock_for(bundle_id):
            started = False
            dying: set[str] = set()  # leases the broker is evicting right now
            for _ in range(3):
                with self._guard:
                    tracked = self._state.get(bundle_id)
                row = self._live_row(bundle_id)
                if row is not None and row[1] and row[1] in dying:
                    row = None  # its row outlives the kill for a moment: never borrow it
                if tracked is not None and tracked.owned and self._own_engine_died(bundle_id):
                    # The row cannot say so when another process registered the
                    # same id since (one row per id): its port may already be
                    # another model's. Stop ours through the runner (targeted).
                    log.warning("engine for %s died — restarting on demand", bundle_id)
                    self._runner.stop(bundle_id)
                    self._forget(bundle_id)
                    tracked = None
                if tracked is not None and row is None:
                    log.warning("engine for %s is gone — restarting on demand", bundle_id)
                    self._forget(bundle_id)
                    tracked = None
                if tracked is None and row is not None:
                    # Somebody else's engine (the Studio, a CLI) already serves it:
                    # route to it, never unload it.
                    tracked = _Tracked(endpoint=row[0], owned=False, last_used=self.clock(),
                                       lease_id=row[1])
                held = False
                if tracked is None and not start:
                    raise ModelNotReady(f"{bundle_id} is not up (it was unloaded since its grant) "
                                        f"— wait for the GPU grant again (POST /okuro/ready)")
                if tracked is None and should_continue is not None and not should_continue():
                    raise CallerGone(f"{bundle_id}: the caller went away before its start",
                                     queue={"abandoned": True})
                if tracked is None:
                    res = tuple(self._start(
                        bundle_id, on_status=on_status, priority=priority,
                        opportunistic=opportunistic,
                        should_continue=(None if should_continue is None and opportunistic
                                         else (lambda: self._someone_waits(bundle_id)))))
                    endpoint, lease_id, gpu = res[:3]
                    held = len(res) > 3 and bool(res[3])
                    tracked = _Tracked(endpoint=endpoint, owned=True, last_used=self.clock(),
                                       lease_id=lease_id or "", gpu=gpu)
                    started = True
                    log.info("%s started %s at %s", self.caller_prefix, bundle_id, endpoint)
                if not held and not self._begin_use(tracked.lease_id):
                    log.warning("engine for %s is being evicted — acquiring it anew", bundle_id)
                    dying.add(tracked.lease_id)
                    self._forget(bundle_id)
                    continue
                tracked.in_flight += 1
                tracked.last_used = self.clock()
                with self._guard:
                    self._state[bundle_id] = tracked
                    self._counted.setdefault(bundle_id, []).append(tracked.lease_id)
                return tracked.endpoint, started
            raise ModelUnavailable(f"{bundle_id}: its engine kept being evicted while starting")

    def note_caller(self, bundle_id: str, caller: dict, *, at: Optional[float] = None,
                    purpose: Optional[str] = None) -> None:
        """A request's asker, as the gateway found it: its systemd unit, and the
        okuro background job or task it belongs to when it has one. ``purpose``
        (the X-Okuro-Purpose words, clean) is kept only when the unit is one
        of okuro's own services (:data:`PURPOSE_UNITS`); every entry carries
        the key, None without one."""
        from collections import deque

        from okuro.bridge.local import clean_purpose

        keep = {k: caller[k] for k in ("job", "task", "unit", "program", "pid") if caller.get(k)}
        said = clean_purpose(purpose) if keep.get("unit") in PURPOSE_UNITS else None
        with self._guard:
            ring = self._callers.setdefault(bundle_id, deque(maxlen=CALLERS_KEPT))
            ring.append({"at": float(at if at is not None else time.time()), **keep,
                         "purpose": said})

    def callers(self) -> dict:
        """bundle id -> its last askers (newest last)."""
        with self._guard:
            return {bid: list(ring) for bid, ring in self._callers.items()}

    def note_helper(self, bundle_id: str, caller: dict) -> bool:
        """The writing guard (owner rule 2026-11-20): a request of an okuro
        job's unit was served ``bundle_id`` — while that unit writes prompts
        (its live declaration in the GPU ledger) the model is one it writes
        with (its writer, its judge: measured 2026-11-23, both asked from the
        job's own unit), recorded on the declaration (writing_guard.note_helper:
        durable, exact; the broker reads whether it is live). Asked once per
        (unit, process, model) once recorded. Off the event loop: it reads and
        may write the ledger. Never raises."""
        unit = str(caller.get("unit") or "")
        if not unit or not caller.get("job") or self.broker is None:
            return False
        key = (unit, caller.get("pid"), bundle_id)
        with self._guard:
            if key in self._helpers_noted:
                return True
        try:
            from okuro.inference import writing_guard

            decl = self.broker.writing_of(unit)
            done = bool(decl) and writing_guard.note_helper(
                unit, int(decl["pid"]), int(decl["start_ticks"]), bundle_id,
                db_path=self.broker.db_path)
        except Exception:  # noqa: BLE001 — the guard never fails a request
            log.debug("gateway: helper %s of %s not recorded", bundle_id, unit, exc_info=True)
            return False
        if done:
            with self._guard:
                if len(self._helpers_noted) > 4096:
                    self._helpers_noted.clear()
                self._helpers_noted.add(key)
        return done

    def release(self, bundle_id: str) -> None:
        """The request ends: counted down here at once; its ledger use ends
        on the end-use thread when called on an event loop (the gateway's
        async handlers), here otherwise."""
        with self._guard:
            tracked = self._state.get(bundle_id)
            if tracked is not None:
                tracked.in_flight = max(0, tracked.in_flight - 1)
                tracked.last_used = self.clock()
            counted = self._counted.get(bundle_id) or []
            lease_id = counted.pop(0) if counted else None
            if not counted:
                self._counted.pop(bundle_id, None)
        if lease_id is None:
            return      # no open request of this process was counted: nothing to end
        if lease_id and _on_event_loop():
            _end_use_pool().submit(self._end_use, lease_id)
        else:
            self._end_use(lease_id)

    def owns(self, bundle_id: str) -> bool:
        with self._guard:
            t = self._state.get(bundle_id)
        return t is not None and t.owned

    def unload(self, bundle_id: str, *, force: bool = False) -> bool:
        """Stop an engine this manager owns — refused while a request is in
        flight on it (here or in another process) unless ``force``."""
        with self._lock_for(bundle_id):
            with self._guard:
                t = self._state.get(bundle_id)
            if t is None or not t.owned:
                return False
            if not force and (t.in_flight or self._lease_in_flight(t.lease_id)):
                return False
            self._stop(bundle_id)
            self._forget(bundle_id)
            return True

    def _forget(self, bundle_id: str) -> None:
        with self._guard:
            self._state.pop(bundle_id, None)

    # ---- housekeeping ----------------------------------------------------
    def unload_idle(self) -> list[str]:
        """Stop owned engines idle for ``idle_s`` with nothing in flight."""
        now = self.clock()
        with self._guard:
            idle = [bid for bid, t in self._state.items()
                    if t.owned and t.in_flight == 0 and now - t.last_used >= self.idle_s]
            gone = [bid for bid, t in self._state.items() if not t.owned and t.in_flight == 0]
        for bid in gone:  # borrowed engines: stop tracking, never stop them
            self._forget(bid)
        stopped = []
        for bid in idle:
            with self._lock_for(bid):
                with self._guard:
                    t = self._state.get(bid)
                    if t is None or t.in_flight or now - t.last_used < self.idle_s:
                        continue
                if self._lease_in_flight(t.lease_id):
                    continue  # another process is mid-request on it
                self._stop(bid)
                self._forget(bid)
                stopped.append(bid)
                log.info("local gateway unloaded idle %s", bid)
        return stopped

    def _lease_alive(self, lease_id: str) -> bool:
        if not lease_id:
            return True
        try:
            lease = self._broker().get_lease(lease_id)
        except Exception:  # noqa: BLE001
            return True
        return lease is not None and lease.state == "active"

    def _broker(self):
        if self.broker is None:
            from okuro.inference.broker import Broker

            self.broker = Broker()
        return self.broker

    def sweep_owned(self) -> list[str]:
        """Owned engines whose lease was revoked (evicted/expired) are killed:
        a lease-only eviction must not leave a process squatting the VRAM.

        Each engine is decided under its bundle lock (the one a request holds
        while it replaces the engine) and only if it is still the engine the
        snapshot saw: owned, same lease. A request may have handled a death
        between the snapshot and here (``acquire_ex`` stops the dead engine
        and borrows another process's): stopping by bundle id then would
        force-evict THAT engine (review S3, 2026-11-05)."""
        with self._guard:
            owned = [(bid, t.lease_id) for bid, t in self._state.items() if t.owned]
        dropped = []
        for bid, lease_id in owned:
            with self._lock_for(bid):
                with self._guard:
                    t = self._state.get(bid)
                if t is None or not t.owned or t.lease_id != lease_id:
                    continue  # no longer the engine the snapshot saw
                if self._lease_alive(lease_id):
                    continue
                log.warning("lease of %s is gone — stopping its engine", bid)
                self._stop(bid)
                self._forget(bid)
                dropped.append(bid)
        return dropped

    def sweep_orphans(self) -> list[str]:
        """Kill text engines nobody owns any more.

        An engine is an orphan when its lease is not active (its owner died
        and stopped heartbeating) or its lease belongs to a manager process
        (gateway or Studio) that no longer exists. Only text-bundle engines with a lease are
        considered — never ComfyUI, never a row registered without a lease.
        """
        from okuro.ai_models.bundle import scan_bundles
        from okuro.inference.engine_registry import _pid_alive

        try:
            text_ids = {b.id for b in scan_bundles() if b.capability in ("llm", "vlm", "decide")}
        except Exception:  # noqa: BLE001
            return []
        with self._guard:
            mine = set(self._state)
        killed = []
        for row in self._registry().list_running():
            mid = row.get("model_id")
            if mid in mine or mid not in text_ids or not row.get("lease_id"):
                continue
            lease = self._broker().get_lease(row["lease_id"])
            caller = getattr(lease, "caller", "") or ""
            orphan = lease is None or lease.state != "active"
            prefix, _, owner = caller.partition(":")
            if not orphan and owner and prefix in MANAGER_CALLER_PREFIXES:
                try:
                    orphan = not _pid_alive(int(owner))
                except ValueError:
                    orphan = False
            if orphan:
                log.warning("killing orphaned engine %s (lease %s, caller %r)",
                            mid, getattr(lease, "state", "missing"), caller)
                self._stop(mid)
                killed.append(mid)
        return killed

    def adopt_running(self, *, health=None, identity=None, verify=None) -> dict:
        """Re-attach to the engines a previous process of THIS manager family
        started (okuro-gpu across its own restarts: ``adopt_engines``) —
        BEFORE the first orphan sweep, which would otherwise see their dead
        owner pid. For each registry row whose lease caller is
        ``<caller_prefix>:<pid>``:

        - adoptable = the lease is active, not being evicted, within its TTL
          and held by the ENGINE itself (pid + start ticks, ``engine=1``);
          the process is that engine (:func:`engine.engine_identity`: bundle
          alias, port, lease scope); the port answers healthy and lists the
          bundle. Then the lease is taken over (:meth:`Broker.take_over`:
          heartbeat + caller), the runner heartbeats it and this manager owns
          it again — idle unload, eviction and unload work as before; its
          in-flight count starts at 0 (a dead process's counts are not live).
        - anything else of this family is unhealthy or unknown: stopped,
          lease released, row dropped.

        Rows of other families (the Studio, a CLI) are left to the orphan
        sweep's own rules. Each bundle is decided under its bundle lock.
        Returns ``{"adopted": [...], "killed": [{bundle, why}], "kept": [...]}``."""
        from okuro.bridge.local import check_http_ok, check_serves
        from okuro.inference.engine import EngineRunner, engine_identity

        health = health or (lambda ep: check_http_ok(ep + "/health"))
        identity = identity or check_serves
        verify = verify or engine_identity
        broker = self._broker()
        out = {"adopted": [], "killed": [], "kept": []}
        try:
            rows = list(self._registry().list_running())
        except Exception:  # noqa: BLE001
            log.exception("adoption: engine registry unreadable — nothing adopted")
            return out
        family = f"{self.caller_prefix}:"
        for row in rows:
            bid, lease_id = row.get("model_id"), row.get("lease_id") or ""
            pid, endpoint = int(row.get("pid") or 0), str(row.get("endpoint") or "")
            if not bid or not lease_id:
                continue
            try:
                lease = broker.get_lease(lease_id)
            except Exception:  # noqa: BLE001
                lease = None
            caller = getattr(lease, "caller", "") or ""
            if lease is not None and not caller.startswith(family):
                out["kept"].append(bid)            # another manager's engine
                continue
            owner = caller[len(family):] if lease is not None else ""
            if owner.isdigit() and int(owner) != os.getpid() and _owner_alive(int(owner)):
                # the same family in another LIVE process (okuro-daemon's
                # gateway on an install that has not moved it): its engine
                out["kept"].append(bid)
                continue
            with self._lock_for(bid):
                why = self._adoptable(lease, row, health=health, identity=identity,
                                      verify=verify)
                if why is None and not broker.take_over(lease_id, caller=self.caller):
                    why = "its lease could not be taken over (ended or past its TTL)"
                if why is None:
                    if self._runner is None:
                        self._runner = EngineRunner(broker, registry=self._registry())
                    holder = broker.holder_of(lease_id) or {}
                    self._runner.adopt(bid, endpoint=endpoint, pid=pid, lease_id=lease_id,
                                       gpu_index=int(row.get("gpu_index") or 0),
                                       tier=str(row.get("tier") or ""),
                                       start_ticks=holder.get("start_ticks") or None)
                    with self._guard:
                        self._state[bid] = _Tracked(endpoint=endpoint, owned=True,
                                                    last_used=self.clock(), lease_id=lease_id,
                                                    gpu=int(row.get("gpu_index") or 0))
                    out["adopted"].append(bid)
                    log.info("adopted engine %s (pid %s, %s, lease %s)", bid, pid, endpoint,
                             lease_id)
                    continue
                if lease is None:
                    continue                       # no lease: the orphan sweep's rules
                self._kill_unadoptable(bid, pid, lease_id, row, why, verify=verify)
                out["killed"].append({"bundle": bid, "why": why})
        return out

    def _adoptable(self, lease, row: dict, *, health, identity, verify) -> Optional[str]:
        """None when ``row``'s engine may be adopted, else why not."""
        from okuro.inference.broker import EVICTING, proc_start_ticks

        bid, pid = row["model_id"], int(row.get("pid") or 0)
        if lease is None or getattr(lease, "state", "") != "active":
            return "its lease is not active"
        if getattr(lease, "phase", "") == EVICTING:
            return "it is being evicted"
        holder = self._broker().holder_of(row["lease_id"]) or {}
        if not holder.get("engine") or int(holder.get("pid") or 0) != pid:
            return "its lease is not held by the engine itself (started by an older owner)"
        ticks = proc_start_ticks(pid)
        if ticks is None or (holder.get("start_ticks") and int(ticks) != holder["start_ticks"]):
            return "its process is gone (pid reused or exited)"
        ok, why = verify(pid, bundle_id=bid, endpoint=row["endpoint"], lease_id=row["lease_id"])
        if not ok:
            return why
        if not (health(row["endpoint"]) or {}).get("healthy"):
            return "its port does not answer healthy"
        if (identity(row["endpoint"], bid) or {}).get("serves") is not True:
            return f"its port does not list {bid}"
        return None

    def _kill_unadoptable(self, bid: str, pid: int, lease_id: str, row: dict, why: str, *,
                          verify) -> None:
        """Stop an engine of this family that cannot be adopted — only a
        process PROVEN to be that engine (the lease's holder by pid + start
        ticks, or its own command line + scope), never a pid the kernel
        reused — and release its lease and registry row."""
        import signal

        from okuro.inference.broker import proc_start_ticks

        broker = self._broker()
        holder = broker.holder_of(lease_id) or {}
        same = bool(pid) and (
            (int(holder.get("pid") or 0) == pid and bool(holder.get("start_ticks"))
             and proc_start_ticks(pid) == holder["start_ticks"])
            or verify(pid, bundle_id=bid, endpoint=row.get("endpoint") or "",
                      lease_id=lease_id)[0])
        if same:
            from okuro.inference import proc_signal

            # the identity just proven, pinned for the signal (one seam, pidfd)
            ticks = holder.get("start_ticks") if int(holder.get("pid") or 0) == pid else None
            proc_signal.signal_process(pid, signal.SIGTERM, ticks=ticks or proc_start_ticks(pid))
        with contextlib.suppress(Exception):
            broker.release(lease_id)
        with contextlib.suppress(Exception):
            self._registry().unregister(bid, pid=pid or None)
        log.warning("not adopted, %s: %s (pid %s, lease %s)%s", bid, why, pid, lease_id,
                    " — stopped" if same else "")

    def tick(self) -> dict:
        """One housekeeping pass (the serve loop runs it every minute)."""
        return {"unloaded": self.unload_idle(), "revoked": self.sweep_owned(),
                "orphans": self.sweep_orphans()}

    def stop_all(self) -> list[str]:
        with self._guard:
            owned = [bid for bid, t in self._state.items() if t.owned]
        for bid in owned:
            self._stop(bid)
            self._forget(bid)
        return owned

    # ---- activation on first use -------------------------------------------
    def _activate(self, bundle_id: str, *,
                  on_status: Optional[Callable[[str], None]] = None,
                  priority: Optional[str] = None,
                  should_continue: Optional[Callable[[], bool]] = None) -> dict:
        """Run one activation for ``bundle_id`` and return its stamp."""
        if self.activator is not None:
            return _call(self.activator, bundle_id, priority,
                         **({"should_continue": should_continue} if should_continue else {}))
        from okuro.inference.activation import activate_bundle
        from okuro.inference.broker import INTERACTIVE

        def waiting(status: dict) -> None:
            if on_status is not None:
                on_status(f"Waiting for the GPU to activate {bundle_id} "
                          f"({status.get('waited_s', 0):.0f}s) — {status.get('reason')}")

        # INTERACTIVE: somebody's request is blocked on this, so it takes its
        # turn ahead of background work — unless that request said it is a
        # scheduled job (P5: then the night rule may skip it). stamp_pending=
        # False: a queue timeout is reported to that caller, never enqueued
        # for the daemon.
        return activate_bundle(bundle_id, broker=self._broker(), registry=self._registry(),
                               priority=priority or INTERACTIVE, wait_s=self.wait_s,
                               stamp_pending=False, on_wait=waiting,
                               should_continue=should_continue)

    def _ensure_activated(self, bundle_id: str, *,
                          on_status: Optional[Callable[[str], None]] = None,
                          priority: Optional[str] = None,
                          should_continue: Optional[Callable[[], bool]] = None) -> None:
        """Activate ``bundle_id`` if this is its first use. Runs under the
        per-bundle lock, so concurrent requests share one activation.

        Raises :class:`ModelUnavailable` — with the activation stamp attached —
        when it did not activate. A bundle that is not installed at all is left
        to :meth:`_default_start`, which names it properly.
        """
        from okuro.inference.activation import failure_retry_after, recent_failure

        if any(m["id"] == bundle_id for m in self._activated()):
            return
        row = next((m for m in self._installed() if m["id"] == bundle_id), None)
        if row is None:
            return
        cooling = recent_failure(row)
        if cooling:
            # Not a hot loop: a failed activation is a GPU load that ended in
            # an error, and repeating it every request would keep a card busy
            # failing the same way. `okuro models activate <id>` still retries.
            raise ModelStartFailed(f"{bundle_id} is installed but not activated — {cooling}",
                                   kind=BACKING_OFF, cause="activation_failed",
                                   retry_after_s=failure_retry_after(row),
                                   activation={**row, "retry": "okuro models activate "
                                                              f"{bundle_id}"})
        if on_status is not None:
            on_status(f"First use of {row.get('display_name') or bundle_id}: activating it "
                      f"(one GPU load, then your answer)…")
        log.info("first use of %s — activating it now (interactive)", bundle_id)
        t0 = time.monotonic()
        stamp = self._activate(bundle_id, on_status=on_status, priority=priority,
                               should_continue=should_continue) or {}
        took = time.monotonic() - t0
        if stamp.get("activated") is True:
            log.info("first-use activation of %s succeeded in %.1fs (gpu %s, ctx %s)",
                     bundle_id, took, stamp.get("gpu"), stamp.get("serving_ctx"))
            return
        why = stamp.get("error") or stamp.get("reason") or "activation did not succeed"
        if stamp.get("skipped"):
            raise ModelUnavailable(f"{bundle_id} not activated — {why}", skipped=True,
                                   explain=stamp.get("explain"))
        activation = {k: v for k, v in stamp.items() if k != "ok"}
        if stamp.get("start_refused"):
            # the start guard refused it before any lease (backing off, files
            # missing): a start failure with its Retry-After, not a busy GPU
            raise ModelStartFailed(f"could not activate {bundle_id}: {why}",
                                   kind=stamp.get("start_refused"), cause=stamp.get("cause"),
                                   retry_after_s=stamp.get("retry_after_s"),
                                   activation=activation)
        log.warning("first-use activation of %s failed after %.1fs: %s", bundle_id, took, why)
        if stamp.get("state") == "failed":
            raise ModelStartFailed(f"could not activate {bundle_id} on first use: {why}",
                                   cause=stamp.get("cause") or "activation_failed",
                                   retry_after_s=failure_retry_after(stamp),
                                   activation=activation)
        raise ModelUnavailable(f"could not activate {bundle_id} on first use: {why}",
                               activation=activation)

    # ---- real engines ------------------------------------------------------
    def _start(self, bundle_id: str, *, on_status: Optional[Callable[[str], None]] = None,
               priority: Optional[str] = None, opportunistic: bool = False,
               should_continue: Optional[Callable[[], bool]] = None) -> tuple:
        if self.require_activated:
            if opportunistic:
                if not any(m["id"] == bundle_id for m in self._activated()):
                    raise NotActivated(f"{bundle_id} is not activated yet — its first real use "
                                       f"activates it")
            else:
                self._ensure_activated(bundle_id, on_status=on_status, priority=priority,
                                       should_continue=should_continue)
        if self.starter is not None:
            return _call(self.starter, bundle_id, priority,
                         **({"opportunistic": True} if opportunistic else {}),
                         **({"should_continue": should_continue} if should_continue else {}))
        return self._default_start(bundle_id, on_status=on_status, priority=priority,
                                   opportunistic=opportunistic, should_continue=should_continue)

    def _stop(self, bundle_id: str) -> bool:
        if self.stopper is not None:
            return self.stopper(bundle_id)
        if self._runner is not None and self._runner.get(bundle_id) is not None:
            return self._runner.stop(bundle_id)
        from okuro.inference.text_serve import stop_engine

        return stop_engine(bundle_id, force=True)

    def _placements(self, bundle) -> tuple:
        """``(served_bundle, placements)`` — at the activated serving ctx when
        there is one, else the serving ctx the planner picks."""
        from okuro.inference import placement as P
        from okuro.inference.activation import _failed_gpus

        q = bundle.qualification or {}
        failed = _failed_gpus(q)
        # VRAM nothing here can wait for or free (okuro-embed's standing lease
        # on GPU1): sized against the empty card, a split's GPU1 share asked
        # 20.8 GB next to it and waited forever, while activation — which
        # passes it — had placed the same model at 19.5 GB (2026-11-01).
        resident = P.resident_gb(self._broker())
        ctx = q.get("serving_ctx") if q.get("activated") is True else None
        if ctx and P.context_cap(bundle):
            ctx = min(int(ctx), P.context_cap(bundle))   # activated before its cap
        if ctx:
            served = replace(bundle, context_length=int(ctx))
            prefer = P.preferred_gpu(bundle)
            places = P.plan(served, ctx=int(ctx), exclude_gpus=failed,
                            prefer_gpu=q.get("gpu") if prefer is None else prefer,
                            resident=resident)
            if not places or places[0].speed == "fast":
                return served, places
            floor = P.context_floor(bundle)
            if floor and (q.get("placement") or {}).get("speed") == "fast":
                # An engine that exists for its context is served as activated
                # or not at all: no smaller context (Q4 below), no RAM offload of
                # what was tested at GPU speed. Measured 2026-11-01: right after
                # an eviction the freed VRAM still read as resident, and the 524k
                # engine came up at 262144 while its client sized prompts for
                # 524288. Refusing is honest; the cards free up in seconds.
                raise ModelUnavailable(
                    f"{bundle.id} is served at its full {int(ctx)}-token context on the graphics "
                    f"cards or not at all (context floor {floor}), and they have no room for "
                    f"that right now — try again shortly; `okuro gpu reclaim --dry-run` shows "
                    f"what holds them")
            # Q4 (speed-aware context, 2026-09-26): at the tested context this
            # machine can only serve it from system RAM now (a card got
            # smaller, something resident grew). A smaller context that keeps
            # it on the graphics card(s) beats an offload at 2-20x slower —
            # the same order activation uses (placement.choose_serving_ctx).
            alt_ctx, alt = P.choose_serving_ctx(bundle, exclude_gpus=failed, resident=resident)
            if alt and alt[0].speed == "fast":
                log.info("%s: serving at ctx %s on GPU(s) %s instead of offloading at ctx %s",
                         bundle.id, alt_ctx, list(alt[0].gpus), ctx)
                return replace(bundle, context_length=alt_ctx), alt
            return served, places
        ctx, places = P.choose_serving_ctx(bundle, exclude_gpus=failed, resident=resident)
        return (replace(bundle, context_length=ctx) if ctx else bundle), places

    def _default_start(self, bundle_id: str, *,
                       on_status: Optional[Callable[[str], None]] = None,
                       priority: Optional[str] = None, opportunistic: bool = False,
                       should_continue: Optional[Callable[[], bool]] = None) -> tuple:
        from okuro.ai_models.bundle import bundles_root, load_bundle
        from okuro.inference.broker import WARM, BrokerRejection, BrokerSkipped
        from okuro.inference.engine import (EngineOnColdMedia, EngineRunner, EngineStartError,
                                            EngineStartRefused)
        from okuro.inference.start_guard import gpu_key

        bundle = load_bundle(bundles_root() / bundle_id)
        if bundle is None:
            raise ModelUnavailable(f"{bundle_id} is not an installed bundle")
        if self.require_activated and (bundle.qualification or {}).get("activated") is not True:
            raise ModelUnavailable(f"{bundle_id} is not an activated bundle")
        served, places = self._placements(bundle)
        if not places:
            raise ModelUnavailable(
                f"could not start {bundle_id}: no servable GPU this engine can run on "
                f"holds it at ctx {served.context_length}")
        if self._runner is None:
            self._runner = EngineRunner(self._broker(), registry=self._registry())
        if on_status is not None:
            on_status(f"Loading {bundle.display_name or bundle.id} onto the GPU…")

        def waiting(status: dict) -> None:
            if on_status is not None:
                on_status(f"Waiting for the GPU ({status.get('waited_s', 0):.0f}s) — "
                          f"{status.get('reason')}")

        errors, causes = [], []
        keys = [gpu_key(getattr(p, "gpus", None)) for p in places]
        while places:
            try:
                eng = self._runner.start(served, placements=places, tier=WARM, caller=self.caller,
                                         priority=priority or self.priority, wait_s=self.wait_s,
                                         evictable=True, hold_use=True, on_wait=waiting,
                                         opportunistic=opportunistic,
                                         engine_holds_lease=self.adopt_engines,
                                         **({"should_continue": should_continue}
                                            if should_continue else {}))
                return eng.endpoint, eng.lease_id, eng.gpu_index, True
            except BrokerSkipped as exc:   # P5: the policy recorded + announced it
                raise ModelUnavailable(str(exc), queue=getattr(exc, "queue", None),
                                       skipped=True) from exc
            except BrokerRejection as exc:  # incl. BrokerTimeout: waited its turn, no grant
                raise ModelUnavailable(f"could not start {bundle_id}: {exc}",
                                       queue=getattr(exc, "queue", None)) from exc
            except EngineOnColdMedia as exc:   # before any lease: no placement helps
                raise ModelOnColdMedia(f"could not start {bundle_id}: {exc}", parked=exc.parked,
                                       retry_after_s=exc.retry_after_s) from exc
            except EngineStartRefused as exc:  # start guard, before any lease: files / backoff
                if errors:   # this request already failed a start: say THAT, with the backoff
                    break
                raise _start_failed(bundle_id, exc) from exc
            except EngineStartError as exc:
                errors.append(str(exc))
                causes.append(getattr(exc, "cause", None))
                bad = getattr(exc, "placement", None)
                if bad is None:
                    break
                places = [p for p in places if p != bad]
        why = "; ".join(errors) or "no placement"
        # a FAILED start, not a busy GPU: Retry-After = when any of its
        # placements may be tried again (the start guard's backoff)
        raise ModelStartFailed(f"could not start {bundle_id}: {why}",
                               cause=next((c for c in reversed(causes) if c), None),
                               retry_after_s=self._runner.breaker.retry_after(bundle_id, keys)
                               if errors else None)


def _owner_alive(pid: int) -> bool:
    from okuro.inference.engine_registry import _pid_alive

    try:
        return bool(_pid_alive(int(pid)))
    except Exception:  # noqa: BLE001 — unknown: treat as alive, touch nothing
        return True


def _call(fn: Callable, bundle_id: str, priority: Optional[str], **extra):
    """An injected starter/activator, given the request's priority (and any
    ``extra`` keyword) when it takes one — older single-argument ones still work."""
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    takes_all = any(p.kind is p.VAR_KEYWORD for p in params.values())
    kw = {k: v for k, v in {"priority": priority, **extra}.items() if takes_all or k in params}
    return fn(bundle_id, **kw)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _error(status: int, message: str, error_type: str, *, headers: Optional[dict] = None,
           **extra):
    from starlette.responses import JSONResponse

    return JSONResponse({"error": {"message": message, "type": error_type, **extra}},
                        status_code=status,
                        headers=headers)


def _unavailable(exc: "ModelUnavailable"):
    """503 for a model that cannot be served now. A P5 skip (night rule, a
    scheduled caller, user programs on the GPU) is the runtime door's answer
    on the OpenAI wire: ``X-Okuro-Skipped: 1``, no Retry-After, ``kind:
    skipped`` and ``explain`` (who holds how much) in the error object."""
    from okuro.inference.gpu_policy import SKIPPED_HEADER

    extra = {k: v for k, v in (("queue", exc.queue), ("activation", exc.activation)) if v}
    if isinstance(exc, ModelNotReady):
        return _error(409, str(exc), "not_ready_error", kind="not_ready")
    if isinstance(exc, CallerGone):
        # nobody reads it: the client is gone (499 = nginx's "client closed")
        return _error(499, str(exc), "client_closed_error", kind="abandoned")
    if exc.skipped:
        return _error(503, str(exc), "overloaded_error", headers={SKIPPED_HEADER: "1"},
                      kind="skipped", skipped=True, explain=exc.explain or None, **extra)
    if isinstance(exc, ModelStartFailed):
        return _start_failed_error(exc, **extra)
    return _error(503, str(exc), "overloaded_error", **extra)


def _failed_line(resp) -> dict:
    """An error response as phase 1's final NDJSON line: its status and the
    very error object a one-phase request would have got."""
    try:
        body = json.loads(bytes(resp.body) or b"{}")
    except ValueError:
        body = {}
    return {"state": "failed", "status": int(resp.status_code),
            "error": body.get("error") or {"message": "failed", "type": "api_error"},
            "retry_after": resp.headers.get("retry-after")}


def _retry_after_header(seconds: Optional[float]) -> dict:
    """``{"Retry-After": "<whole seconds, at least 1>"}`` — or {} when unknown."""
    if seconds is None:
        return {}
    import math

    return {"Retry-After": str(max(1, int(math.ceil(float(seconds)))))}


def _start_failed_error(exc: "ModelStartFailed", *, status: int = 503, **extra):
    """A failed start on the wire: ``kind`` start_failed | backing_off |
    on_cold_media, the ``cause``, ``retry_after_s`` and the ``Retry-After``
    header — a client tells it from "GPU busy" (``overloaded_error`` with no
    kind, or ``no_room`` / ``skipped``) and waits that long."""
    body = {"kind": exc.kind, "cause": exc.cause, "retry_after_s": exc.retry_after_s,
            "start_failed": True, **extra}
    if isinstance(exc, ModelOnColdMedia):
        body["parked"] = exc.parked
    return _error(status, str(exc), "start_failed_error",
                  headers=_retry_after_header(exc.retry_after_s) or None,
                  **{k: v for k, v in body.items() if v is not None})


@contextlib.asynccontextmanager
async def _client_watch(request):
    """While a request waits for its GPU grant: a :class:`threading.Event`
    set once its client hangs up (polled every :data:`DISCONNECT_POLL_S`, the
    body already read) — what the broker's ``should_continue`` reads."""
    gone = threading.Event()

    async def watch() -> None:
        while not gone.is_set():
            try:
                if await request.is_disconnected():
                    gone.set()
                    return
            except Exception:  # noqa: BLE001 — unreadable: assume it is still there
                return
            await asyncio.sleep(DISCONNECT_POLL_S)

    task = asyncio.ensure_future(watch())
    try:
        yield gone
    finally:
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


# ---------------------------------------------------------------------------
# An engine's context is a capacity (GPU architecture v1, engine host)
# ---------------------------------------------------------------------------
#: Requests that generate (and so fill an engine's context).
GENERATION_PATHS = ("/v1/chat/completions", "/v1/completions", "/v1/messages")


class ContextBook:
    """The tokens requests hold in each engine's SHARED context — the owner's
    slot model applied to llama-server's context, as the broker applies it to
    VRAM: a request books its size against the engine's room; it runs at once
    (in parallel) when it fits, else it waits in line (first come, first
    served — the head is never overtaken, so nothing starves); it frees its
    tokens, exactly, when its response ends.

    Why (measured 2026-11-18): llama-server started without ``--parallel``
    runs 4 slots that share ONE ``--ctx-size`` (kv_unified). Idle slots are
    cleared on demand, so only requests in flight count — and when they
    exceed the context, decode fails and EVERY open request gets 500
    "Context size has been exceeded" (24,974 + 8,188 tokens on a 32,768
    context). Nothing in okuro counted that room.

    Thread-safe: the doors of one manager may run on different event loops;
    a waiter is woken on its own loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, int] = {}
        self._line: dict[str, list] = {}

    def held(self, endpoint: str) -> int:
        with self._lock:
            return self._held.get(endpoint, 0)

    def waiting(self, endpoint: str) -> int:
        with self._lock:
            return sum(1 for t in self._line.get(endpoint, ()) if t["state"] == "waiting")

    def snapshot(self) -> dict:
        """``{endpoint: {"held": tokens, "waiting": requests}}`` now."""
        with self._lock:
            eps = set(self._held) | set(self._line)
            return {ep: {"held": self._held.get(ep, 0),
                         "waiting": sum(1 for t in self._line.get(ep, ())
                                        if t["state"] == "waiting")} for ep in eps}

    def try_take(self, endpoint: str, need: int, capacity: int) -> Optional[dict]:
        """A ticket admitted at once (nobody waits ahead and it fits), else a
        WAITING ticket placed at the end of the engine's line."""
        need = max(1, min(int(need), int(capacity)))
        ticket = {"endpoint": endpoint, "need": need, "capacity": int(capacity),
                  "state": "waiting", "wake": None}
        with self._lock:
            line = self._line.setdefault(endpoint, [])
            held = self._held.get(endpoint, 0)
            if not line and held + need <= capacity:
                self._held[endpoint] = held + need
                ticket["state"] = "held"
            else:
                line.append(ticket)
        return ticket

    def bind(self, ticket: dict, wake: Callable[[], None]) -> None:
        """How a waiting ticket is woken (called on its own loop); wakes at
        once when it was admitted before it was bound."""
        with self._lock:
            ticket["wake"] = wake
            admitted = ticket["state"] == "held"
        if admitted:
            wake()

    def withdraw(self, ticket: dict) -> None:
        """A waiter whose client went away leaves the line; one admitted in
        the meantime gives its tokens back. Either way the line moves on."""
        with self._lock:
            if ticket["state"] == "waiting":
                ticket["state"] = "gone"
                line = self._line.get(ticket["endpoint"], [])
                if ticket in line:
                    line.remove(ticket)
            elif ticket["state"] == "held":
                ticket["state"] = "released"
                self._held[ticket["endpoint"]] = max(
                    0, self._held.get(ticket["endpoint"], 0) - ticket["need"])
            woken = self._admit(ticket["endpoint"])
        for wake in woken:
            wake()

    def release(self, ticket: Optional[dict]) -> None:
        """The request's response ended: its tokens are free (once)."""
        if ticket is None:
            return
        with self._lock:
            if ticket["state"] != "held":
                return
            ticket["state"] = "released"
            ep = ticket["endpoint"]
            self._held[ep] = max(0, self._held.get(ep, 0) - ticket["need"])
            woken = self._admit(ep)
        for wake in woken:
            wake()

    def _admit(self, endpoint: str) -> list:
        """Under the lock: admit waiters from the head while each fits."""
        woken = []
        line = self._line.get(endpoint, [])
        while line:
            head = line[0]
            if head["state"] != "waiting":
                line.pop(0)
                continue
            held = self._held.get(endpoint, 0)
            if held + head["need"] > head["capacity"]:
                break
            line.pop(0)
            head["state"] = "held"
            self._held[endpoint] = held + head["need"]
            if head["wake"] is not None:
                woken.append(head["wake"])
        return woken


def _answer_limit(payload: dict) -> Optional[int]:
    """The most tokens the request may generate, when it says (OpenAI
    ``max_tokens`` / ``max_completion_tokens``, llama.cpp ``n_predict``,
    Anthropic ``max_tokens``); None = until the context is full."""
    for key in ("max_tokens", "max_completion_tokens", "n_predict"):
        v = payload.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            return v
    return None


def _text_only(messages) -> Optional[list]:
    """OpenAI-shaped messages whose content is text only, else None (an
    image, audio or tool block has tokens the text template cannot count)."""
    if not isinstance(messages, list):
        return None
    out = []
    for m in messages:
        if not isinstance(m, dict):
            return None
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if not isinstance(p, dict) or p.get("type") != "text":
                    return None
                parts.append(str(p.get("text") or ""))
            content = "".join(parts)
        elif content is not None and not isinstance(content, str):
            return None
        out.append({**m, "content": content or ""})
    return out


async def _engine_context(client, endpoint: str) -> Optional[int]:
    """The tokens an engine's requests share (llama-server ``/props``:
    ``default_generation_settings.n_ctx``, the slot context — the whole
    pool when slots share it), or None for an engine that does not say."""
    try:
        r = await client.get(endpoint.rstrip("/") + "/props", timeout=10.0)
        n = ((r.json() or {}).get("default_generation_settings") or {}).get("n_ctx") \
            if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — an engine without /props: not counted
        return None
    return int(n) if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None


async def _prompt_tokens(client, endpoint: str, path: str, payload: dict) -> Optional[int]:
    """The request's prompt in the engine's OWN tokens: its chat template
    applied (``/apply-template``, with the request's tools and template
    switches) and tokenized (``/tokenize``). None when it cannot be counted
    exactly (a non-text block, an engine that does not answer)."""
    base = endpoint.rstrip("/")
    try:
        if path == "/v1/completions":
            prompt = payload.get("prompt")
            if not isinstance(prompt, str):
                return None
        else:
            messages = _text_only(payload.get("messages"))
            if messages is None:
                return None
            if path == "/v1/messages" and payload.get("system"):
                system = _text_only([{"role": "system", "content": payload.get("system")}])
                if system is None:
                    return None
                messages = system + messages
            body = {"messages": messages}
            for key in ("tools", "chat_template_kwargs", "tool_choice"):
                if payload.get(key) is not None:
                    body[key] = payload[key]
            r = await client.post(base + "/apply-template", json=body, timeout=30.0)
            prompt = (r.json() or {}).get("prompt") if r.status_code == 200 else None
            if not isinstance(prompt, str):
                return None
        r = await client.post(base + "/tokenize", json={"content": prompt}, timeout=30.0)
        tokens = (r.json() or {}).get("tokens") if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — not countable: the caller books the whole context
        return None
    return len(tokens) if isinstance(tokens, list) else None


class ContextNeverFits(Exception):
    """A prompt larger than the engine's whole context: it can never run."""


def upstream_client(holder: dict, url: str, *, timeout, transport=None) -> "httpx.AsyncClient":
    """The gateway's upstream httpx client for ``url``, made once per kind and kept in ``holder``: an engine on this
    computer is reached with ``trust_env=False`` — never through a proxy env var (owner decision 2026-11-28, todo
    953eaead; okuro.net.loopback) — anything else with httpx's defaults."""
    import httpx

    from okuro.net.loopback import httpx_options

    opts = httpx_options(url)
    key = "direct" if opts else "env"
    c = holder.get(key)
    if c is None:
        c = httpx.AsyncClient(timeout=timeout, transport=transport, **opts)
        holder[key] = c
    return c


def build_app(manager: LocalModelManager, *, transport=None, upstream_timeout_s: float = 900.0,
              aliases: Optional[dict] = None):
    """The gateway ASGI app. ``transport`` is an httpx transport for tests.

    ``aliases`` ({name: bundle id}, the serving door's legacy model names):
    a request naming one is served by that bundle, and /v1/models lists each
    name whose bundle is here beside the bundle ids (``alias_of``).
    """
    aliases = dict(aliases or {})
    import httpx
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import JSONResponse, StreamingResponse

    class _ClosingStreamingResponse(StreamingResponse):
        """A streamed answer that runs ``on_close`` when the response ends —
        also when its body was never started (the client went away before the
        first byte), which the body generator's own ``finally`` never sees.
        So a request's in-flight count never outlives its response."""

        def __init__(self, content, on_close, **kw):
            super().__init__(content, **kw)
            self._on_close = on_close

        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                await self._on_close()
    from starlette.routing import Route

    from okuro.inference.gpu_policy import request_priority

    timeout = httpx.Timeout(connect=10.0, read=upstream_timeout_s, write=60.0, pool=10.0)
    client_holder: dict = {}

    def client(url: str) -> "httpx.AsyncClient":
        return upstream_client(client_holder, url, timeout=timeout, transport=transport)

    book = getattr(manager, "context_book", None)

    def free(ticket: Optional[dict]) -> None:
        if book is not None:
            book.release(ticket)

    async def book_context(endpoint: str, path: str, payload: Optional[dict], bundle_id: str,
                           request: Request, *, whole: bool = False):
        """``(ticket, refusal)`` — the request's tokens booked in its engine's
        shared context BEFORE it is sent (:class:`ContextBook`): its prompt in
        the engine's own tokens + its answer limit; without a limit the rest
        of the context (the engine may fill it); not countable, or ``whole``
        (a decision: its prompts are made inside it), the whole context. A
        prompt the whole context cannot hold is refused at once (400, never a
        wait that cannot end). An engine that does not say its context (no
        llama-server ``/props``) is not counted: ``(None, None)``."""
        if book is None or (not whole and path not in GENERATION_PATHS):
            return None, None
        capacity = await _engine_context(client(endpoint), endpoint)
        if capacity is None:
            return None, None
        prompt = None if whole else await _prompt_tokens(client(endpoint), endpoint, path, payload or {})
        limit = None if whole else _answer_limit(payload or {})
        if prompt is not None and prompt >= capacity:
            return None, _error(
                400, f"{bundle_id}: the prompt is {prompt} tokens and the model's whole context is "
                     f"{capacity} tokens — it can never fit; shorten it or name a model with a "
                     f"larger context", "invalid_request_error", kind="context_never_fits",
                prompt_tokens=prompt, context_tokens=capacity)
        if whole:
            need, why = capacity, "a decision: the whole context"
        elif prompt is None:
            need, why = capacity, "its size cannot be counted: the whole context"
        elif limit is None:
            need, why = capacity, f"prompt {prompt} tokens, no answer limit: the rest of the context"
        else:
            need, why = min(capacity, prompt + limit), f"prompt {prompt} + answer limit {limit} tokens"
        ticket = book.try_take(endpoint, need, capacity)
        if ticket["state"] == "held":
            return ticket, None
        loop = asyncio.get_running_loop()
        admitted = asyncio.Event()
        book.bind(ticket, lambda: loop.call_soon_threadsafe(admitted.set))
        t0 = time.monotonic()
        log.info("gateway: %s waits for room in its engine's context: needs %d of %d tokens (%s); "
                 "%d tokens held by requests in flight, %d waiting", bundle_id, ticket["need"],
                 capacity, why, book.held(endpoint), book.waiting(endpoint))
        try:
            async with _client_watch(request) as gone:
                while not admitted.is_set():
                    if gone.is_set():
                        book.withdraw(ticket)
                        return None, _error(
                            499, f"{bundle_id}: the client went away while it waited for room in "
                                 "the model's context", "client_closed_error", kind="abandoned")
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(admitted.wait(), DISCONNECT_POLL_S)
        except BaseException:
            book.withdraw(ticket)
            raise
        log.info("gateway: %s got room in its engine's context after %.1f s (%d tokens)",
                 bundle_id, time.monotonic() - t0, ticket["need"])
        return ticket, None

    async def health(_request: Request):
        models = await run_in_threadpool(manager.models)
        ready = [m for m in models if m.get("activated")]
        # An installed-but-unactivated model is servable — it costs one
        # activation first — so the gateway is up for it. 503 only when there
        # is no local model at all (okuro-air, an empty bundle store).
        status = "ok" if ready else ("activation-required" if models else "no-local-models")
        body = {"status": status, "models": len(ready), "installed": len(models) - len(ready)}
        return JSONResponse(body, status_code=200 if models else 503)

    async def list_models(_request: Request):
        models = await run_in_threadpool(manager.models)
        rows = [_model_row(m) for m in models]
        by_id = {r["id"]: r for r in rows}
        for name, target in sorted(aliases.items()):
            if target in by_id and name not in by_id:
                rows.append({**by_id[target], "id": name, "alias_of": target, "tiers": []})
        return JSONResponse({"object": "list", "data": rows})

    def _model_row(m: dict) -> dict:
        return {
            "id": m["id"], "object": "model", "type": "model", "created": 0,
            "owned_by": "okuro-local", "display_name": m.get("display_name") or m["id"],
            # "decide" = a decision model: ask it through /v1/decide, not chat.
            "capability": m.get("capability") or "llm",
            # context_length is what it will actually SERVE: null until the
            # activation picks it, so a client sizes its prompt conservatively
            # rather than trusting the manifest's claim (kept beside it).
            "context_length": m.get("serving_ctx"),
            "manifest_context_length": m.get("context_length"),
            "tools": m.get("tools_ok"),
            # A thinking model's reasoning-off switch, so a client knows it can
            # ask for thinking back (the gateway serves it OFF by default).
            "reasoning": m.get("reasoning"),
            "tiers": m.get("tiers", []), "running": m.get("running", False),
            # activated == proven here; installed == on disk, first request
            # pays an activation (one GPU load) before its answer.
            "state": m.get("state"), "activated": bool(m.get("activated")),
            "first_use_wait": bool(m.get("first_use_wait")),
        }

    asker_cache: dict = {}
    # Bundles whose chat template rejects a `system` role (learned on the
    # first 500, then merged up front). See the self-healing retry below.
    system_hostile: set = set()

    async def note_asker(request: Request, bundle_id: str) -> None:
        """Record WHO asks this model (door_caller: the local process behind the
        connection, named by its systemd unit). Best effort: never fails or
        holds a request beyond the lookup's budget; a kept-alive connection is
        looked up once per CALLER_CACHE_S."""
        try:
            client, server = request.client, request.scope.get("server")
            if not client or not server:
                return
            key = (client.port, server[1])
            hit = asker_cache.get(key)
            now = time.monotonic()
            if hit is None or now - hit[0] > CALLER_CACHE_S:
                from okuro.inference.door_caller import who_is

                caller = await run_in_threadpool(who_is, int(client.port), int(server[1]))
                if len(asker_cache) > 256:
                    asker_cache.clear()
                asker_cache[key] = hit = (now, caller)
            if hit[1]:
                # WHY it asks: read per request (a kept-alive connection asks
                # for many reasons); note_caller keeps it from okuro's units only
                from okuro.bridge.local import PURPOSE_HEADER, purpose_of_header

                manager.note_caller(bundle_id, hit[1],
                                    purpose=purpose_of_header(request.headers.get(PURPOSE_HEADER)))
                if hit[1].get("job"):
                    # an okuro job asks: a model its writing uses (the writing guard)
                    await run_in_threadpool(manager.note_helper, bundle_id, hit[1])
        except Exception:  # noqa: BLE001 — naming the asker never fails a request
            log.debug("gateway: asker of %s not found", bundle_id, exc_info=True)

    async def warm_route(request: Request):
        """``{model}`` -> load its engine WITHOUT a request for it, into FREE
        room only (opportunistic, background priority: nothing is evicted,
        queued or alerted), or — when it is up — touch its idle clock.
        200 ``{model, state: started | ready, gpu}`` · 503 ``{kind: no_room}``
        (ask again later) · 409 ``{kind: not_activated}`` (its first real use
        activates it) · 409 ``{kind: on_cold_media, parked}`` (its weights are
        on the RAID; refused without a need mark — a warm is nobody's request)
        · 404 not a local model · 400 no model named."""
        from okuro.inference.broker import BACKGROUND

        try:
            payload = json.loads(await request.body() or b"{}")
        except ValueError:
            return _error(400, "request body is not JSON", "invalid_request_error")
        name = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(name, str) or not name.strip():
            return _error(400, "name the model to keep ready: {model}", "invalid_request_error")
        target = aliases.get(name) if aliases else None
        bundle_id = await run_in_threadpool(manager.resolve_model, target or name)
        if bundle_id is None:
            return _error(404, f"model {name!r} is not a local model okuro has installed",
                          "not_found_error")
        await note_asker(request, bundle_id)

        def warm_now() -> tuple[bool, Optional[int]]:
            # acquire AND release in ONE worker call: a request cancelled while
            # it waits here (the client went away, the server stops) can never
            # leave the engine in flight — in flight it is never evicted or
            # idle-unloaded. The worker finishes either way; so does the release.
            _endpoint, started = manager.acquire_ex(bundle_id, priority=BACKGROUND,
                                                    opportunistic=True)
            try:
                with manager._guard:
                    tracked = manager._state.get(bundle_id)
                return started, (tracked.gpu if tracked is not None else None)
            finally:
                manager.release(bundle_id)

        try:
            started, gpu = await run_in_threadpool(warm_now)
        except NotActivated as exc:
            return _error(409, str(exc), "not_activated_error", kind="not_activated")
        except ModelOnColdMedia as exc:
            # refused quietly (no need marked, nothing counted): the plain why
            return _error(409, str(exc), "cold_media_error", kind="on_cold_media",
                          parked=exc.parked, retry_after_s=exc.retry_after_s,
                          headers=_retry_after_header(exc.retry_after_s) or None)
        except ModelStartFailed as exc:
            # its start failed / backs off: NOT "no room" — ask after Retry-After
            return _start_failed_error(exc)
        except ModelUnavailable as exc:
            return _error(503, str(exc), "overloaded_error",
                          kind="skipped" if exc.skipped else "no_room",
                          **({"queue": exc.queue} if exc.queue else {}))
        except Exception as exc:  # noqa: BLE001 — never 500 without a reason
            log.exception("warm(%s) failed", bundle_id)
            return _error(503, f"could not start {bundle_id}: {exc}", "overloaded_error",
                          kind="no_room")
        return JSONResponse({"model": bundle_id, "state": "started" if started else "ready",
                             "gpu": gpu})

    async def callers_route(_request: Request):
        """Who asked each model lately — loopback only, like the gateway."""
        return JSONResponse({"callers": manager.callers()})

    async def proxy(request: Request):
        raw = await request.body()
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            return _error(400, "request body is not JSON", "invalid_request_error")
        if not isinstance(payload, dict):
            return _error(400, "request body must be a JSON object", "invalid_request_error")
        name = payload.get("model")
        target = None
        if isinstance(name, str) and aliases:
            # the legacy server also took "llama-3.1-8b" for "llama-3-1-8b"
            target = aliases.get(name) or aliases.get(name.lower().replace(".", "-").replace("_", "-"))
        bundle_id = await run_in_threadpool(manager.resolve_model, target or name)
        if bundle_id is None:
            models = await run_in_threadpool(manager.models)
            ids = {m["id"] for m in models}
            extra = {"aliases": sorted(a for a, t in aliases.items() if t in ids)} if aliases else {}
            why = (f"model {name!r} is the legacy name of {target!r}, which is not installed here"
                   if target else f"model {name!r} is not a local model okuro has installed")
            return _error(404, why, "not_found_error", available=[m["id"] for m in models],
                          installed=[m["id"] for m in models if not m.get("activated")], **extra)
        if request.url.path != "/v1/messages/count_tokens":
            await note_asker(request, bundle_id)
        # THE OUTER GUARD, for clients okuro does not build the payload for —
        # an external agent (Cursor, antigravity) pointed at this gateway. The
        # okuro paths already carry the floor; this fills it for everyone else,
        # only on the generation endpoints and only where the client set none.
        # `raw` is re-encoded once below if either rewrite touched the payload.
        from okuro.bridge.local import (with_anti_repetition, with_answer_budget,
                                         with_reasoning_off, with_system_merge)

        touched = bundle_id != name
        if request.url.path in ("/v1/chat/completions", "/v1/completions"):
            before = json.dumps(payload, sort_keys=True)
            with_anti_repetition(payload)
            # A bundle already known to reject the `system` role gets the merge
            # up front, so only its FIRST ever request pays the 500+retry below.
            if bundle_id in system_hostile:
                with_system_merge(payload)
            # Thinking OFF by default for a reasoning model — the switch comes
            # from the model's own row, so this is generic, not a per-model
            # string here. A client that wants thinking sets
            # chat_template_kwargs.enable_thinking=true and keeps it.
            reasoning = await run_in_threadpool(manager.reasoning_for, bundle_id)
            with_reasoning_off(payload, reasoning)
            # And for a thinking model whose switch does NOT work (reasoning
            # controllable=False), reasoning-off is a no-op, so bound its answer
            # instead — otherwise it runs the full budget without answering.
            # Only when the client set no/oversized max_tokens; a smaller ask
            # wins. /v1/models still carries `reasoning` so the UI can warn.
            with_answer_budget(payload, reasoning)
            touched = touched or json.dumps(payload, sort_keys=True) != before
        if payload.get("tools") and await run_in_threadpool(manager.tools_ok, bundle_id) is False:
            # Served for the capability it PROVED: its activation passed chat
            # and failed the tool round trip, so a request with tools would
            # only reach the engine's own error (a 500 on llama-server).
            return _error(400, f"{bundle_id} serves chat only here: its tool round trip failed "
                               "at activation — send the request without tools, or name a "
                               "model whose /v1/models row says tools: true",
                          "invalid_request_error", capability="chat")
        if bundle_id != name:
            payload["model"] = bundle_id
        if touched:
            raw = json.dumps(payload).encode()
        # A chat template that rejects the `system` role answers 500 with a
        # Jinja message. The SELF-HEALING MERGE folds system into the first
        # user turn and retries ONCE (then the bundle is remembered above).
        # Generation endpoints only; the merge touched no other path.
        can_merge = request.url.path in ("/v1/chat/completions", "/v1/completions")
        merge_tried = bundle_id in system_hostile
        # phase 2 of a two-phase request (X-Okuro-Ready: 1): it already waited
        # for its grant — an engine that is not up is 409 not_ready, never queued
        phase2 = request.headers.get(READY_HEADER, "").strip() == "1"
        while True:
            t_acquire = time.monotonic()
            try:
                async with _client_watch(request) as gone:
                    endpoint = await run_in_threadpool(
                        manager.acquire, bundle_id, priority=request_priority(request.headers.raw),
                        should_continue=lambda: not gone.is_set(), start=not phase2)
            except ModelUnavailable as exc:
                return _unavailable(exc)
            except Exception as exc:  # noqa: BLE001 — never 500 without a reason
                log.exception("acquire(%s) failed", bundle_id)
                return _error(503, f"could not start {bundle_id}: {exc}", "overloaded_error")
            if gone.is_set():
                # granted after its client hung up: nothing to answer, the
                # engine stays up for the next caller
                manager.release(bundle_id)
                return _error(499, f"{bundle_id}: the client went away while it waited",
                              "client_closed_error", kind="abandoned")
            # its tokens in the engine's shared context: it runs when they fit,
            # else waits in line — never a 500 "Context size has been exceeded"
            # for every request in flight (ContextBook)
            try:
                ticket, refused = await book_context(endpoint, request.url.path, payload,
                                                     bundle_id, request)
            except BaseException:
                manager.release(bundle_id)
                raise
            if refused is not None:
                manager.release(bundle_id)
                return refused

            url = endpoint.rstrip("/") + request.url.path
            if request.url.query:
                url += "?" + request.url.query
            headers = {k: v for k, v in request.headers.items() if k.lower() in _FORWARD_HEADERS}
            t_send = time.monotonic()
            try:
                upstream = await client(url).send(
                    client(url).build_request("POST", url, content=raw, headers=headers), stream=True)
            except httpx.HTTPError as exc:
                free(ticket)
                manager.release(bundle_id)
                # THE TYPE IS THE DIAGNOSIS, SO IT IS NEVER DROPPED. httpx raises
                # several of these with an EMPTY message — a timeout or a reset
                # connection stringifies to "" — and the owner received exactly
                # that: "did not answer: " and nothing else, with no line in any
                # log. Which phase failed, and how long each took, is what tells
                # a cold-start race from a dead engine from a slow prompt.
                now = time.monotonic()
                reason = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                log.warning(
                    "engine for %s did not answer at %s — %s (acquire %.1fs, send %.1fs, %d-byte body)",
                    bundle_id, url, reason, t_send - t_acquire, now - t_send, len(raw),
                    exc_info=True)
                return _error(502, f"engine for {bundle_id} did not answer: {reason}", "api_error")
            except BaseException:
                free(ticket)
                manager.release(bundle_id)     # cancelled while sent: the count ends here
                raise

            if upstream.status_code == 500 and can_merge and not merge_tried:
                err = (await upstream.aread()).decode("utf-8", "replace")
                await upstream.aclose()
                free(ticket)
                manager.release(bundle_id)
                low = err.lower()
                if "system" in low and "roles are supported" in low and with_system_merge(payload):
                    merge_tried = True
                    system_hostile.add(bundle_id)
                    log.info("gateway: %s rejects the system role — merged system into the "
                             "first user turn and retried", bundle_id)
                    raw = json.dumps(payload).encode()
                    continue
                return _error(500, err or f"{bundle_id} engine error", "api_error")
            break

        closed = False

        async def close() -> None:
            # once, whichever comes first: the body ran out (or failed), or the
            # response ended without ever starting the body
            nonlocal closed
            if closed:
                return
            closed = True
            try:
                await upstream.aclose()
            finally:
                free(ticket)
                manager.release(bundle_id)

        async def body():
            # aiter_bytes: decoded as it arrives (content-encoding is dropped
            # from the forwarded headers, so the body must be decoded too) and
            # yielded chunk by chunk — SSE reaches the client unbuffered.
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await close()

        try:
            out_headers = {k: v for k, v in upstream.headers.items()
                           if k.lower() not in _HOP_HEADERS}
            return _ClosingStreamingResponse(body(), close, status_code=upstream.status_code,
                                             headers=out_headers)
        except BaseException:
            await close()
            raise

    async def decide_route(request: Request):
        """Typed decisions: ``{model?, state, questions}`` → ``{answers, ...}``.

        The engine is acquired exactly like a chat request — started on demand
        under a lease, activated on first use, the request counted in flight —
        and every question is one prefill on it (inference/decide.py).
        """
        from okuro.inference.decide import DecideError, decide

        try:
            payload = json.loads(await request.body() or b"{}")
        except ValueError:
            return _error(400, "request body is not JSON", "invalid_request_error")
        if not isinstance(payload, dict) or "questions" not in payload:
            return _error(400, "body must be {state, questions[, model]}", "invalid_request_error")
        row = await run_in_threadpool(manager.decision_model, payload.get("model"))
        if row is None:
            return _error(404, "no local decision model is installed"
                          + (f" named {payload.get('model')!r}" if payload.get("model") else ""),
                          "not_found_error")
        await note_asker(request, row["id"])
        protocol = (row.get("decision") or {}).get("protocol")
        if not protocol:
            return _error(500, f"{row['id']} carries no decision protocol", "api_error")
        if payload.get("warm_only") and await run_in_threadpool(manager._live_row, row["id"]) is None:
            # An opportunistic caller (a background classification) asked not
            # to pay a GPU load: answer only from an engine that is up.
            return _error(409, f"{row['id']} is not running and warm_only was set",
                          "not_warm_error")
        try:
            async with _client_watch(request) as gone:
                endpoint = await run_in_threadpool(
                    manager.acquire, row["id"], priority=request_priority(request.headers.raw),
                    should_continue=lambda: not gone.is_set(),
                    start=request.headers.get(READY_HEADER, "").strip() != "1")
        except ModelUnavailable as exc:
            return _unavailable(exc)
        except Exception as exc:  # noqa: BLE001
            log.exception("acquire(%s) failed", row["id"])
            return _error(503, f"could not start {row['id']}: {exc}", "overloaded_error")
        if gone.is_set():
            manager.release(row["id"])
            return _error(499, f"{row['id']}: the client went away while it waited",
                          "client_closed_error", kind="abandoned")
        ticket = None
        try:
            # its prefills share the engine's context with every chat on it
            ticket, refused = await book_context(endpoint, request.url.path, None, row["id"],
                                                 request, whole=True)
            if refused is not None:
                return refused
            out = await run_in_threadpool(decide, endpoint, protocol, payload.get("state"),
                                          payload["questions"])
        except DecideError as exc:
            return _error(422, str(exc), "invalid_request_error")
        except Exception as exc:  # noqa: BLE001
            log.warning("decision on %s failed: %s", row["id"], exc)
            return _error(502, f"decision engine {row['id']} failed: {exc}", "api_error")
        finally:
            free(ticket)
            manager.release(row["id"])
        return JSONResponse({"model": row["id"], "protocol": protocol, **out})

    async def ready_route(scope, receive, send) -> None:
        """PHASE 1 — ``{model}`` -> wait for its GPU grant (activation and
        start included, the request's priority, patient: the broker's
        deadline), then give the engine back to its idle clock. ``200``
        NDJSON at once: ``{"state": "waiting", "waited_s", "status"}`` every
        :data:`READY_KEEPALIVE_S`, then one final ``{"state": "ready",
        "model", "gpu", "started", "waited_s"}`` or ``{"state": "failed",
        "status", "error", "waited_s"}`` — ``error`` the very object a
        one-phase request gets. A client that hangs up gives its queue place
        back. 400 / 404 as plain JSON errors."""
        body = b""
        while True:
            msg = await receive()
            if msg.get("type") == "http.disconnect":
                return
            body += msg.get("body", b"") or b""
            if not msg.get("more_body"):
                break

        async def plain(resp) -> None:
            await resp(scope, receive, send)

        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return await plain(_error(400, "request body is not JSON", "invalid_request_error"))
        name = payload.get("model") if isinstance(payload, dict) else None
        if isinstance(payload, dict) and payload.get("decide"):
            # the decision model /v1/decide would pick for this name (None = default)
            row = await run_in_threadpool(manager.decision_model, name)
            if row is None:
                return await plain(_error(404, "no local decision model is installed"
                                          + (f" named {name!r}" if name else ""),
                                          "not_found_error"))
            bundle_id = row["id"]
        else:
            if not isinstance(name, str) or not name.strip():
                return await plain(_error(400, "name the model to wait for: {model}",
                                          "invalid_request_error"))
            target = aliases.get(name) if aliases else None
            bundle_id = await run_in_threadpool(manager.resolve_model, target or name)
            if bundle_id is None:
                return await plain(_error(404, f"model {name!r} is not a local model okuro "
                                               f"has installed", "not_found_error"))
        # who waits for it (as every route does): a list run warming its
        # writer at its begin names it a model the run writes with
        await note_asker(Request(scope), bundle_id)
        priority = request_priority(scope.get("headers") or [])
        gone = threading.Event()
        said: list[str] = []
        t0 = time.monotonic()

        def wait_for_grant() -> dict:
            # acquire AND release in ONE worker call (as warm): a waiter whose
            # client went away can never leave the engine counted in flight
            try:
                _ep, started = manager.acquire_ex(bundle_id, priority=priority,
                                                  on_status=said.append,
                                                  should_continue=lambda: not gone.is_set())
            except ModelUnavailable as exc:
                return _failed_line(_unavailable(exc))
            except Exception as exc:  # noqa: BLE001 — never a silent failure
                log.exception("ready(%s) failed", bundle_id)
                return _failed_line(_error(503, f"could not start {bundle_id}: {exc}",
                                           "overloaded_error"))
            try:
                with manager._guard:
                    tracked = manager._state.get(bundle_id)
                return {"state": "ready", "model": bundle_id, "started": bool(started),
                        "gpu": tracked.gpu if tracked is not None else None}
            finally:
                manager.release(bundle_id)

        async def until_gone() -> None:
            while True:
                msg = await receive()
                if msg.get("type") == "http.disconnect":
                    return

        work = asyncio.ensure_future(run_in_threadpool(wait_for_grant))
        watch = asyncio.ensure_future(until_gone())

        async def line(obj: dict, more: bool = True) -> None:
            obj = dict(obj, waited_s=round(time.monotonic() - t0, 1))
            await send({"type": "http.response.body", "more_body": more,
                        "body": (json.dumps(obj) + "\n").encode()})

        try:
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/x-ndjson"),
                                    (b"cache-control", b"no-store")]})
            while True:
                done, _ = await asyncio.wait({work, watch}, timeout=READY_KEEPALIVE_S,
                                             return_when=asyncio.FIRST_COMPLETED)
                if work in done:
                    await line(work.result(), more=False)
                    return
                if watch in done:
                    gone.set()          # the broker drops the ticket within a poll
                    return
                await line({"state": "waiting", "model": bundle_id,
                            "status": said[-1] if said else None})
        except OSError:
            gone.set()                  # the client is gone mid-write
        finally:
            if not work.done():
                gone.set()
            watch.cancel()

    class _Ready:
        """POST /okuro/ready as a raw ASGI app: it streams its own lines
        and is the only reader of its connection (the hang-up signal)."""

        async def __call__(self, scope, receive, send) -> None:
            await ready_route(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        for key in list(client_holder):
            c = client_holder.pop(key, None)
            if c is not None:
                await c.aclose()

    return Starlette(routes=[
        Route("/health", health, methods=["GET"]),
        Route("/v1/models", list_models, methods=["GET"]),
        Route("/v1/chat/completions", proxy, methods=["POST"]),
        Route("/v1/completions", proxy, methods=["POST"]),
        Route("/v1/messages", proxy, methods=["POST"]),
        Route("/v1/messages/count_tokens", proxy, methods=["POST"]),
        Route("/v1/decide", decide_route, methods=["POST"]),
        Route("/v1/systemone", decide_route, methods=["POST"]),
        Route("/okuro/callers", callers_route, methods=["GET"]),
        Route("/okuro/warm", warm_route, methods=["POST"]),
        Route("/okuro/ready", _Ready(), methods=["POST"]),
    ], lifespan=lifespan)


def _finish_in_flight(app, draining: asyncio.Event):
    """ASGI wrapper: a graceful stop lets every in-flight answer finish.

    uvicorn announces its own graceful shutdown to a running request as
    ``http.disconnect`` — the same message a client hang-up produces — and
    Starlette's StreamingResponse stops streaming on it, so an answer being
    proxied when the gateway stops was cut mid-body (measured: a client got
    "InvalidChunkLength" at the okuro-gpu restart). Once ``draining`` is set
    and the request body is fully read, that disconnect is held back: the
    response completes, and the waiting receive is cancelled with it. A body
    still being uploaded at that moment gets the disconnect as before (its
    handler could not finish anyway)."""
    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        body_done = False

        async def recv():
            nonlocal body_done
            msg = await receive()
            if msg.get("type") == "http.request" and not msg.get("more_body"):
                body_done = True
            elif msg.get("type") == "http.disconnect" and body_done and draining.is_set():
                await asyncio.Event().wait()         # cancelled when the response is done
            return msg

        return await app(scope, recv, send)

    return wrapped


def _bind_loopback(host: str, port: int) -> socket.socket:
    """Bind the listening socket ourselves: a busy port becomes an OSError the
    daemon supervisor can retry, instead of uvicorn's sys.exit(1)."""
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"local gateway binds loopback only, refusing host {host!r}")
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1" if host == "localhost" else host, port))
        # listening from the moment it exists: a client that connects before
        # uvicorn serves is queued, never refused (uvicorn listens again)
        sock.listen(2048)
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(False)
    return sock


#: Every gateway request in THIS process, named by method + route (never a
#: body): what okuro-daemon's deploy drain waits for while it still hosts the
#: gateway (okuro.mcp.drain.health_fields → restart_safe).
REQUESTS = InFlight()


def in_flight_requests() -> list[dict]:
    """``[{"name", "running_s", "door"}]`` — gateway requests running here now."""
    return REQUESTS.snapshot()


def _counted(app, door: str):
    """ASGI wrapper: each HTTP request is in :data:`REQUESTS` until its call returns."""
    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        token = REQUESTS.enter(f"{scope.get('method', '?')} {scope.get('path', '?')}", door=door)
        try:
            return await app(scope, receive, send)
        finally:
            REQUESTS.leave(token)

    return wrapped


async def run_housekeeping(manager: LocalModelManager, should_exit: Callable[[], bool],
                           tick_s: float = _TICK_S) -> None:
    """The manager's upkeep: an orphan sweep at once, then :meth:`LocalModelManager.tick`
    (idle unload, revoked leases, orphans) every ``tick_s`` until ``should_exit()``.
    ONE loop per manager, however many doors serve it."""
    try:
        await asyncio.to_thread(manager.sweep_orphans)
    except Exception:  # noqa: BLE001
        log.exception("orphan sweep failed")
    while not should_exit():
        await asyncio.sleep(tick_s)
        if should_exit():
            break
        try:
            await asyncio.to_thread(manager.tick)
        except Exception:  # noqa: BLE001 — housekeeping never stops serving
            log.exception("gateway tick failed")


async def serve(stop_event: Optional[asyncio.Event] = None, *, host: str = "127.0.0.1",
                port: Optional[int] = None, manager: Optional[LocalModelManager] = None,
                sock: Optional[socket.socket] = None, transport=None,
                tick_s: float = _TICK_S, aliases: Optional[dict] = None,
                guard: Optional[Callable] = None, housekeeping: bool = True,
                stop_engines: bool = True, door: str = "gateway") -> None:
    """Run one gateway door until ``stop_event`` is set (or the task is cancelled).

    ``sock`` — an already-bound socket (tests bind port 0; okuro-gpu passes
    the one systemd holds).

    ``guard`` — ``guard(app) -> app``, an ASGI wrapper that authenticates
    every request (the serving door's :class:`okuro.inference.serving.
    ServingGuard`). Only with one may ``sock`` listen beyond loopback: an
    address other machines can reach is never served without auth.

    ``housekeeping`` — run the manager's upkeep loop here (False when the
    caller runs ONE loop for a manager shared by several doors).
    ``stop_engines`` — stop the engines the manager owns on the way out:
    False for okuro-daemon (a deploy restart never stops an engine) and for
    okuro-gpu's doors (it stops them once, after every door is done).

    A stop through ``stop_event`` is graceful: the listener closes, every
    request in flight runs to its end (:func:`_finish_in_flight`), then it
    returns. Cancelling the task instead cuts them.
    """
    import uvicorn

    if not gateway_enabled():
        log.info("local gateway disabled (OKURO_LOCAL_GATEWAY)")
        return
    if sock is None:
        from okuro.system.port_registry import local_gateway_port

        sock = _bind_loopback(host, port or local_gateway_port())
    else:
        bound = sock.getsockname()[0]
        if bound not in ("127.0.0.1", "::1") and guard is None:
            raise ValueError(f"local gateway binds loopback only, got a socket on {bound!r}")
    manager = manager or LocalModelManager()
    app = build_app(manager, transport=transport, aliases=aliases)
    if guard is None:
        # K6: loopback is not an identity — a local caller is trusted by the
        # UID that owns its socket (okuro's own, security.trusted_uids);
        # anyone else needs an inference token
        from okuro.inference.serving import ServingGuard

        def guard(inner):
            return ServingGuard(inner, surface="gateway")
    app = _counted(guard(app), door)
    draining = asyncio.Event()
    app = _finish_in_flight(app, draining)

    class _Server(uvicorn.Server):
        # The host process owns SIGTERM/SIGINT and stops us through stop_event.
        # A second uvicorn capturing signals beside the host's own would make
        # shutdown depend on which one installed its handler last.
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    server = _Server(uvicorn.Config(app=app, log_level="warning", access_log=False,
                                    lifespan="on"))
    bound_host, bound_port = sock.getsockname()[:2]

    async def _watch_stop() -> None:
        await stop_event.wait()
        draining.set()
        server.should_exit = True

    helpers = []
    if housekeeping:
        helpers.append(asyncio.create_task(
            run_housekeeping(manager, lambda: server.should_exit, tick_s),
            name="local-gateway-tick"))
    if stop_event is not None:
        helpers.append(asyncio.create_task(_watch_stop(), name="local-gateway-stop"))
    log.info("local gateway (%s) on http://%s:%d (trusted local users by socket UID, else a "
             "token)", door, bound_host, bound_port)
    try:
        await server.serve(sockets=[sock])
    finally:
        for t in helpers:
            t.cancel()
        if stop_engines:
            stopped = manager.stop_all()
            if stopped:
                log.info("local gateway stopped %s", ", ".join(stopped))
        try:
            sock.close()
        except OSError:
            pass


__all__ = ["CallerGone", "ContextBook", "DEFAULT_IDLE_S", "DEFAULT_QUEUE_WAIT_S",
           "GATEWAY_CALLER_PREFIX", "GENERATION_PATHS",
           "REQUESTS", "in_flight_requests", "run_housekeeping",
           "ModelNotReady", "READY_HEADER", "READY_KEEPALIVE_S",
           "MANAGER_CALLER_PREFIXES", "LocalModelManager", "ModelOnColdMedia",
           "ModelUnavailable", "ModelStartFailed", "START_FAILURE_KINDS", "build_app",
           "gateway_enabled", "idle_unload_s", "queue_wait_s", "serve", "upstream_client"]
