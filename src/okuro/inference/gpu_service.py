# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro GPU owner service — the ONE process other tools talk to for
#          GPU access: okuro's native lease API (HTTP, scoped-token auth), the
#          GASO-protocol stand-in on its own port, the forward_auth verify
#          endpoint for scoped tokens, the housekeeping loop (reap dead
#          holders, sync the stand-in, governor idle unload) and the truth
#          pass (every holder classified, standing leases, real-use booking,
#          user-program log; P5 admission policy: alert by day, skip at night) and the runtime manager (P1: runtimes started,
#          stopped, leased; their doors on the runtimes' fixed ports; control
#          over a 0600 unix socket for the CLI) and the serving door (P2:
#          okuro's OpenAI surface for tools, gpu.serving). Loopback only (a
#          door binds elsewhere only when its config names the address; the
#          serving door then requires a scoped token from every peer that is not a
#          trusted local user by its socket's UID — K6).
# index:
#   def build_api          (Starlette: /health /auth/verify /v1/gpu/*)
#   def tcp_api / tcp_gaso (the apps as served on TCP: trusted local UID or token — K6)
#   class GpuService       (broker + governor + stand-in wiring; truth_tick; runtimes;
#                           serving door state; unload — one verb for runtimes + engines)
#   def truth_state_path / read_truth_state   (last pass, for the CLI)
#   def control_socket_path (the CLI's control socket)
#   async def serve        (bind loopback sockets, run both apps + doors + loops)
#   def request_restart / restart_requested / _waiting_here  (restart at idle)
#   class OwnerPools       (slotline step 1: every owner pass on its OWN thread; long
#                           waits on their own pool; door bookkeeping on its own pool —
#                           no client wait ever starves a pass, nothing blocks the loop)
#   class LivenessWriter   (R8: heartbeat_at of every lease whose holder lives, own thread)
#   class RemediationWorker (R7-part: frees / evictions / unloads off the owner passes)
#   GpuService.reconcile_runtimes (an owner restart never orphans a running runtime)
# AGENT_HEADER_END -->
"""okuro GPU owner service.

Native lease API (``/v1/gpu``) — every mutating call needs
``Authorization: Bearer <scoped token with gpu.lease>`` (issued by
``okuro tokens issue --tool <name> --scope gpu.lease``; never okuro's master
token):

======  ==============================  ==========================================
POST    /v1/gpu/leases                  acquire. Body: ``model`` (label),
                                        ``gpus`` = [0] / [0, 1] (whole GPUs,
                                        best first) **or** ``options`` =
                                        [{"0": 12.5}, {"0": 6, "1": 6}] (GB per
                                        GPU, best first); ``priority``
                                        interactive|background; ``wait_s``
                                        (0 = try once); ``ttl_s`` (heartbeat
                                        TTL, default 300); ``holder_pid``
                                        (lease ends 60 s after it dies).
                                        200 lease · 409 {error, kind, queue,
                                        explain} (kind never_fits | timeout |
                                        busy) · 503 kind ``skipped``: the
                                        night rule (P5) skipped a background
                                        request blocked by user programs
GET     /v1/gpu/leases                  active leases (all holders)
GET     /v1/gpu/leases/{id}             one lease · 404
POST    /v1/gpu/leases/{id}/heartbeat   keep a lease alive · 404
DELETE  /v1/gpu/leases/{id}             release · 404
GET     /v1/gpu/queue                   waiting requests in service order
GET     /v1/gpu/live                    one light reading per GPU (VRAM, load,
                                        temperature, power, holders) from the owner's NVML
                                        session, shared ≤1 s — what outside
                                        monitors read instead of nvidia-smi · 503
                                        when NVML cannot answer
GET     /v1/gpu/status                  every holder by identity and class
                                        (leased / governed / okuro / desktop /
                                        user_program), leases with their booking,
                                        queue, active user programs
                                        (``user_programs``; ``intruders`` is the
                                        same, kept), admission policy, governor mode
                                        + recent actions, ComfyUI endpoint,
                                        runtimes, the host-RAM budget
                                        (``host_ram``). Served from ONE
                                        snapshot per tick (``snapshot``:
                                        at, age_s, cost_ms)
GET     /v1/gpu/runtimes                runtimes: state, lease, idle timer, door,
                                        in flight
POST    /v1/gpu/runtimes/{name}/start   ensure running (waits; 503 + reason,
                                        kind, explain). ``?priority=background``
                                        for a scheduled start (P5 night rule)
POST    /v1/gpu/runtimes/{name}/stop    stop (409 + reason when busy;
                                        ``?force=1`` skips the busy checks)
POST    /v1/gpu/runtimes/{name}/unload  unload its models (its own free call),
                                        the server stays up; 409 when busy
POST    /v1/gpu/serving/{bundle}/unload stop a serving engine (bundle id or
                                        legacy name); 409 while a request runs
                                        on it, 404 when none serves it.
                                        Both: ``?force=1`` skips the busy check
GET     /auth/verify?scope=...          forward_auth for scoped tokens
GET     /health
======  ==============================  ==========================================

A waiting ``POST /v1/gpu/leases`` is abandoned when the client disconnects;
its queue ticket is dropped at once.

The runtime endpoints' POSTs need the same scoped token on TCP; the control
socket (``control_socket_path()``, mode 0600 — only this user) needs none.

Restart on deploy (decision D-2): the auto-deploy hook does NOT restart this
service — a restart closes every waiting acquire (a legacy ``--wait`` client
then fails with "cannot connect") and the port for ~3 s. The hook calls
``okuro gpu request-restart`` instead; the running service exits by itself at
the first housekeeping tick with NO request of its own waiting in the queue,
and systemd (``Restart=always``) starts it on the new code — and no door has a
request in flight (open WebSockets delay it up to ``RESTART_WS_WAIT_S``; a
restart closes every door for ~3 s). Granted leases
survive a restart (they live in the broker's SQLite, held by the caller's
pid). Trade-off: new code takes effect only when the GPU queue is idle; under
continuous load it waits.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import logging
import os
import socket
import threading
import time
from typing import Optional

log = logging.getLogger("okuro.inference.gpu_service")

#: R8 — how often the liveness writer renews the heartbeat of every lease whose
#: holder process lives (well inside the 300 s TTL, on its own thread).
LIVENESS_EVERY_S = 10.0
#: patient waits (lease API acquire --wait 7200, door starts and growths, the
#: runtime start/stop API) run on their own pool, never the loop's default one
WAIT_POOL_MAX = 256
#: short per-request door bookkeeping (readiness reads, caller lookup)
DOOR_POOL_MAX = 16

#: GET /v1/gpu/live serves one NVML reading to every caller for this long (s).
LIVE_MAX_AGE_S = 1.0

#: A peak sample this far above its lease's booking names what it counted.
ODD_SAMPLE_GB = 0.5

API_PORT_DEFAULT = 13339
LOOPBACK = ("127.0.0.1", "::1", "localhost")
#: The backlog a socket listens with from its bind on (uvicorn's own default).
LISTEN_BACKLOG = 2048
_HOUSEKEEPING_S = 10.0
_IDLE_TICK_S = 60.0
#: An overcommit of the same model on the same GPU is announced once per window.
OVERCOMMIT_ALERT_EVERY_S = 900.0
#: The broker's ended-group bookkeeping is pruned (Broker.prune_side_rows) this
#: often — on the first housekeeping tick, then every window; never per tick.
SIDE_ROWS_PRUNE_EVERY_S = 600.0
#: The status snapshot (GET /v1/gpu/status) is computed this often by the GPU
#: owner's own loop — once for every poller. Measured 2026-11-15: each call
#: recomputed status (nvidia-smi several times, every holder classified),
#: 12-23 s under load; one open GPU page (3 s poll, 10 s client timeout) left
#: 4 computations running, as an abandoned call cannot be cancelled.
STATUS_EVERY_S = _HOUSEKEEPING_S
#: A snapshot older than this (its loop stalled, or none runs: a test, a CLI
#: process) is recomputed on demand — one computation for every caller waiting.
STATUS_MAX_AGE_S = 3 * STATUS_EVERY_S


def api_port(conv: Optional[dict] = None) -> int:
    from okuro.inference.gpu_governor import _conv

    return int(_conv("gpu.api_port", API_PORT_DEFAULT, conv) or API_PORT_DEFAULT)


def gaso_port(conv: Optional[dict] = None) -> Optional[int]:
    """The stand-in's port, only when configured (``gpu.gaso_compat.port``)."""
    from okuro.inference.gpu_governor import _conv

    port = _conv("gpu.gaso_compat.port", None, conv)
    return int(port) if port else None


def _restart_flag():
    from okuro.db.engine import okuro_home

    return okuro_home() / "gpu-service.restart"


def request_restart() -> str:
    """Ask a running GPU service to restart itself once idle (deploy hook)."""
    import time as _t

    flag = _restart_flag()
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(str(_t.time()))
    return str(flag)


def restart_requested() -> bool:
    return _restart_flag().exists()


def _waiting_here(broker) -> int:
    """Acquire requests of THIS process still waiting in the GPU queue."""
    me = os.getpid()
    return sum(1 for w in broker.queue_report() if int(w.get("pid") or 0) == me)


def truth_state_path():
    from okuro.db.engine import okuro_home

    return okuro_home() / "gpu-truth.json"


def read_truth_state(max_age_s: float = 60.0) -> dict:
    """The GPU owner's last truth pass (booking notes, active user programs), or
    {} when there is none this fresh — a CLI process reads what the service
    measured instead of guessing without its sample history."""
    import json
    import time as _t

    try:
        data = json.loads(truth_state_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or _t.time() - float(data.get("at") or 0) > max_age_s:
        return {}
    return data


def control_socket_path():
    """``OKURO_HOME/gpu-control.sock``; a home whose path is too long for a
    unix socket (108 bytes) gets one under the user's runtime dir, named by a
    hash of the home, so each install still has its own."""
    import hashlib
    from pathlib import Path

    from okuro.db.engine import okuro_home

    path = okuro_home() / "gpu-control.sock"
    if len(str(path)) <= 100:
        return path
    run = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/okuro-{os.getuid()}")
    return run / f"okuro-gpu-{hashlib.sha256(str(okuro_home()).encode()).hexdigest()[:12]}.sock"


def _jsonable(d) -> dict:
    """A broker status dict as JSON (drops what JSON cannot carry)."""
    import json as _json

    try:
        return _json.loads(_json.dumps(d or {}, default=str))
    except (TypeError, ValueError):
        return {}


def _lease_dict(lease) -> dict:
    d = dataclasses.asdict(lease)
    d["gpus"] = list(d.get("gpus") or ())
    d["vram_by_gpu"] = {str(k): v for k, v in (d.get("vram_by_gpu") or {}).items()}
    return d


def _same_job(watch: dict, lease_id: Optional[str], job: Optional[dict]) -> bool:
    """Is ``watch`` (a ``_ram_watch`` entry) the watch of ``job`` on ``lease_id``?"""
    return job is not None and watch.get("lease_id") == lease_id \
        and watch.get("started_at") == job.get("started_at")


class OwnerPools:
    """The GPU owner's threads (slotline step 1, p0 S2-11 / S3-14). Before,
    every pass, every patient client wait and every door start shared the
    event loop's ONE default executor (20 threads here): 20 patient waiters
    stopped housekeeping, heartbeats and the truth pass until a wait ended.

    - ``housekeeping`` / ``truth`` / ``status``: one thread each, for the
      passes only;
    - ``waits``: every wait that may last minutes (lease acquire, a runtime
      start or growth through a door or the API, a stop behind a start);
    - ``door``: short per-request bookkeeping off the loop (a door's
      readiness check reads the card and the ledger, its caller lookup).
    """

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor

        self.housekeeping = ThreadPoolExecutor(1, thread_name_prefix="okuro-gpu-housekeeping")
        self.truth = ThreadPoolExecutor(1, thread_name_prefix="okuro-gpu-truth")
        self.status = ThreadPoolExecutor(1, thread_name_prefix="okuro-gpu-status")
        self.waits = ThreadPoolExecutor(WAIT_POOL_MAX, thread_name_prefix="okuro-gpu-wait")
        self.door = ThreadPoolExecutor(DOOR_POOL_MAX, thread_name_prefix="okuro-gpu-door")

    @staticmethod
    async def run(pool, fn, *args, **kw):
        """``fn(*args, **kw)`` on ``pool`` (the loop's default one when None),
        with the caller's context."""
        import contextvars
        import functools

        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        return await loop.run_in_executor(pool, functools.partial(ctx.run, fn, *args, **kw))

    def shutdown(self) -> None:
        for pool in (self.housekeeping, self.truth, self.status, self.waits, self.door):
            pool.shutdown(wait=False, cancel_futures=True)


class LivenessWriter:
    """R8 — a lease lives as long as its holder process. Every
    :data:`LIVENESS_EVERY_S`, on its own thread, ``broker.refresh_live_holders``
    renews ``heartbeat_at`` of every lease whose holder lives (pid + start
    time): a stalled pass, a growth waiting for half an hour, a process
    running old code on the shared ledger — none of them sees such a lease
    past its TTL (the 69 expiries of 11-16)."""

    def __init__(self, broker):
        self.broker = broker
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.passes = 0
        self.last: Optional[dict] = None

    def tick(self) -> Optional[dict]:
        """One pass (serve() runs it every :data:`LIVENESS_EVERY_S` on its own
        thread). None when the broker has no writer (a stand-in)."""
        fn = getattr(self.broker, "refresh_live_holders", None)
        if fn is None:
            return None
        self.last = fn()
        self.passes += 1
        return self.last

    def start(self) -> "LivenessWriter":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="okuro-gpu-liveness", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(float(LIVENESS_EVERY_S)):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 — the next pass tries again
                log.exception("lease liveness pass failed")

    def stop(self) -> None:
        self._stop.set()


class RemediationWorker:
    """R7-part — the room-making an owner pass finds (a waiter's free,
    an eviction, an idle unload: each may wait up to minutes for memory to
    come back) runs HERE, one at a time, never on a pass's thread (p0 S2-10:
    a 300 s free inside housekeeping expired every unrefreshed lease).
    One queued job per key. Not started (a CLI, a test calling a pass
    directly): a job runs inline, as before."""

    def __init__(self):
        import queue

        self._q: "queue.Queue" = queue.Queue()
        self._pending: set = set()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.done = 0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> "RemediationWorker":
        self._thread = threading.Thread(target=self._run, name="okuro-gpu-remedy", daemon=True)
        self._thread.start()
        return self

    def submit(self, key: str, fn) -> bool:
        """Queue ``fn`` under ``key``; False when one is already queued or
        running for it (it re-reads the ledger itself)."""
        if not self.running:
            fn()
            return True
        with self._lock:
            if key in self._pending:
                return False
            self._pending.add(key)
        self._q.put((key, fn))
        return True

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            key, fn = item
            try:
                fn()
            except Exception:  # noqa: BLE001 — one remediation never stops the next
                log.exception("remediation %s failed", key)
            finally:
                with self._lock:
                    self._pending.discard(key)
                self.done += 1

    def stop(self) -> None:
        self._q.put(None)


class GpuService:
    """Wires one broker, one governor, the stand-in and the token store."""

    def __init__(self, *, broker=None, governor=None, tokens=None, compat=None,
                 conv: Optional[dict] = None, utilization=None):
        from okuro.inference.broker import Broker
        from okuro.inference.gpu_governor import Governor
        from okuro.inference.gpu_holders import smi_utilization
        from okuro.keys.scoped_tokens import TokenStore

        self.broker = broker
        if self.broker is None:
            self.broker = Broker()
        self.governor = governor or Governor(self.broker.db_path, broker=self.broker)
        if self.broker._foreign_evictor is None:
            self.broker._foreign_evictor = self.governor.evict_foreign
        self.tokens = tokens or TokenStore()
        self.conv = conv
        #: R3 (step 3a review B1): when this sampler started, on the ledger's
        #: clock — a run that began before it was measured only in part, so it
        #: may raise a profile but never set or lower one
        self._profile_since = float(getattr(self.broker, "_now", time.time)())
        #: the card's compute load per process ({gpu: {pid: sm %}}) — read per
        #: status() call only, never in the admission or governor passes
        self.utilization = utilization or smi_utilization
        self._compat = compat
        self._truth = None
        #: the runtime manager — built by serve() (the GPU owner); a CLI
        #: process reads the owner's last pass from its state file instead
        self.runtimes = None
        #: the serving door (gpu.serving) — set by serve() when it is configured
        self.serving: Optional[dict] = None
        #: the loopback gateway door (127.0.0.1:13337) — set by serve() when
        #: this process hosts it (gateway_host)
        self.gateway: Optional[dict] = None
        #: the ONE engine manager behind both doors — built by serve()
        self.engines = None
        #: what the last start re-attached ({adopted, killed, kept})
        self.adoption: Optional[dict] = None
        #: K1 — bookings that grew past their GPU with nothing idle to free
        self.overcommits: list[dict] = []
        self._overcommit_alerted: dict[tuple, float] = {}
        #: monotonic time of the last side-row prune (None = not yet)
        self._pruned_at: Optional[float] = None
        #: the status snapshot ({body, mono, at, cost_ms}) every GET is served from
        self._snapshot: Optional[dict] = None
        self._snapshot_lock = threading.Lock()
        #: True while serve()'s snapshot loop runs (then GETs never compute)
        self.snapshot_loop = False
        #: how many status computations ran (tests, diagnostics)
        self.status_computations = 0
        #: class D — per runtime: the job whose host-RAM peak is watched now
        #: ({name: {lease_id, job, started_at, watch}}) and leases that ran a job
        self._ram_watch: dict = {}
        self._jobbed_leases: set = set()
        #: R9 — per-runtime host-RAM fences: the mode, read ONCE at start
        #: (OD22: a switch takes effect at the next drain-restart), the last
        #: decision per unit (measure: the simulated fence), and the fence's
        #: OWN lock — held only around a unit's cgroup read/write, never the
        #: ledger's, never across a wait (team-lead condition i)
        from okuro.inference import runtime_slice

        self.fence_mode = runtime_slice.fence_mode(conv)
        self.fences: dict = {}
        self._fence_lock = threading.Lock()
        #: unit → the grant epoch: a pass that read a booking before a grant
        #: never lowers after it (itertools.count's next() is atomic)
        self._fence_epoch: dict = {}
        self._fence_seq = itertools.count(1)
        #: the owner's threads, set by serve() (None: a CLI / test process —
        #: the loop's default executor, as before)
        self.pools: Optional[OwnerPools] = None
        #: R7-part — room-making off the owner passes (inline until started)
        self.remedy = RemediationWorker()
        self._liveness_writer = LivenessWriter(self.broker)
        self.notify = None
        # P5: every lease request this process admits (lease API, `okuro gpu
        # run|lease`, the GASO stand-in, runtime doors, the serving door) runs
        # under ONE admission policy: by day a job blocked by user programs
        # waits and the owner is alerted; at night a scheduled job is skipped.
        if self.broker.policy is None:
            from okuro.inference.gpu_policy import AdmissionPolicy

            self.broker.policy = AdmissionPolicy.from_config(conv, notifier=self._notify_lazy,
                                                             sink=self._admission_event)

    @property
    def liveness_writer(self) -> "LivenessWriter":
        """R8 — the lease-liveness writer over THIS service's broker; serve()
        runs it on its own thread (``tick()`` = one pass). A property, so a
        stand-in set on the class (a replay's control) takes its place."""
        return self._liveness_writer

    def _admission_event(self, ev: dict) -> None:
        """P5: an admission decision → the GPU event log (gpu_events kinds
        blocked · alerted · skipped · resolved · gave_up; from_gb = GB free,
        to_gb = GB needed) and, when user programs blocked it, one "blocking"
        line per program in the user-program log (the GPU page history)."""
        from okuro.inference import gpu_events

        gpu_events.record(self.broker.db_path, str(ev.get("event")), gpu=ev.get("gpu"),
                          subject=str(ev.get("job") or ""), from_gb=ev.get("free_gb"),
                          to_gb=ev.get("need_gb"), detail=str(ev.get("text") or "")[:500])
        if ev.get("event") in ("blocked", "skipped"):
            ex = ev.get("explain") or {}
            self.truth()["watch"].blocking(str(ev.get("job") or ""), ev.get("gpu"),
                                           ex.get("holders") or [], event=str(ev.get("event")))

    def _notify_lazy(self, notice, context: dict) -> list:
        if self.notify is None:
            from okuro.inference.gpu_intruders import build_notifier, observe_config

            self.notify = build_notifier(observe_config(self.conv)["notify"])
        return self.notify(notice, dict(context, kind="gpu_admission"))

    def enable_runtimes(self, manager=None):
        """Build the runtime manager (GPU owner only) and wire it to the
        governor: a runtime's busy probe (door traffic, its own queue) keeps
        the governor from freeing it."""
        from okuro.inference.runtimes import RuntimeManager

        self.runtimes = manager or RuntimeManager(self.broker, governor=self.governor, conv=self.conv)
        # slotline step 2a: no after-the-fact booking is wired any more — a job
        # is admitted before it runs (Broker.admit_job), its end gives the room
        # back (Broker.end_job); nothing books idle tenants down to real use,
        # unloads for a growth, or yields at a job boundary

        def busy(name: str):
            rt = self.runtimes.runtimes.get(name)
            return None if rt is None else rt.busy()

        self.governor.runtime_busy = busy
        # R7 for the head waiter: idle managed runtimes are released for it by
        # okuro gpu reclaim's rule (hotfix 2026-11-17, 12:44 gpu1: an idle
        # comfyui-r2 was never stopped for the waiting flux job)
        self.broker.waiter_reclaimer = self.runtimes.release_for_waiter
        # slotline step 3b (R10): the switch is read HERE, at the owner's
        # start (OD22) — the cap pass and every push follow this one reading
        from okuro.inference import comfy_cap

        if comfy_cap.enabled():
            log.info("slotline step 3b: okuro's ComfyUIs are held to their bookings (comfy_cap on)")
        # R9: a runtime's host-RAM fence is raised BEFORE its admitted job runs
        self.broker.job_granted = self.fence_on_grant
        if self.runtimes.errors:
            self._config_alert(self.runtimes.errors)
        else:
            self._config_ok()
        return self.runtimes

    def end_idle_works(self) -> int:
        """The safety net that ends a job no owner ended (a UI prompt, a
        caller from before step 2b): a ComfyUI runtime whose OWN queue proves
        it runs nothing — /queue answered, nothing running, nothing pending —
        and nothing in flight through its door for ``JOB_IDLE_S`` ends its
        open works. An unreadable queue proves nothing (unknown = busy), and
        no other runtime is judged by an idle probe: its door ends a work
        when the relay ends (R4). Returns works closed."""
        import time as _t

        from okuro.inference.runtimes import JOB_IDLE_S

        n = 0
        for rt in (self.runtimes.runtimes.values() if self.runtimes is not None else ()):
            if not rt.lease_id or rt.spec.activity != "comfyui" or not rt.broker.open_works(rt.lease_id):
                continue
            if rt.in_flight or rt.ws_open or rt.queue_idle() is not True:
                rt.idle_since = None
                continue
            since = getattr(rt, "idle_since", None)
            if since is None:
                rt.idle_since = _t.time()
                continue
            if _t.time() - since >= JOB_IDLE_S:
                n += rt.broker.end_job(rt.lease_id, at=since)
                rt.idle_since = None
        return n

    def ram_peaks(self):
        """The learned host-RAM peaks (class D, gpu_peaks.ram_book)."""
        if getattr(self, "_ram_peaks", None) is None:
            from okuro.inference.gpu_peaks import ram_book

            self._ram_peaks = ram_book(self.broker.db_path)
        return self._ram_peaks

    def learn_runtime_ram(self) -> list[dict]:
        """Class D: the host-RAM peak of every runtime JOB, learned like its
        VRAM peak — one sample per job run under the job model id
        (``<runtime>#<job>``), from the runtime unit's cgroup: its resident
        memory (anon + shmem, never the file cache) sampled every second while
        the job runs (gpu_peaks.JobRamWatch). A runtime samples its start
        footprint (``<runtime>@start``) only while it is a START: its lease
        never ran a job (the broker's record, which survives a restart of this
        owner) and its process is younger than START_SAMPLE_WINDOW_S. Measured
        2026-11-16: an owner restart adopted a warm ComfyUI, sampled it as a
        start (38.1 GB), and every idle moment after booked 41.85 GB — the age
        judge waited 6 min for host RAM that was free. Returns what was observed."""
        from okuro.inference import gpu_peaks
        from okuro.inference.gpu_peaks import cgroup_dir, cgroup_resident_gb, in_runtime_budget

        out = []
        book = self.ram_peaks()
        lock = self._ram_watch_guard()
        for rt in (self.runtimes.runtimes.values() if self.runtimes is not None else ()):
            name, lease_id = rt.spec.name, rt.lease_id
            read_at = float(getattr(self.broker, "_now", time.time)())
            job = self.broker.open_job(lease_id) if lease_id else None
            newer = False
            with lock:
                ended = self.__dict__.setdefault("_ram_watch_done", {}).pop(name, [])
                cur = self._ram_watch.get(name)
                if cur is not None and not _same_job(cur, lease_id, job):
                    # review N3: a grant's watch of a job that began AFTER this
                    # pass read the ledger (no job then, or an older one) is
                    # the newer job's — never ended and dropped here
                    seen = float(job["started_at"]) if job is not None else read_at
                    if cur["lease_id"] == lease_id and float(cur["started_at"]) > seen:
                        newer = True                  # the grant's watch of a job newer than our read
                    else:
                        self._ram_watch.pop(name, None)
                        ended.append(cur)
                        cur = None
            for old in ended:
                # review B1: the job's host-RAM high-water sets its profile only
                # when the job completed cleanly; otherwise it may only raise it
                done = self._run_complete(old["lease_id"], started_at=old["started_at"])
                self._observe_job_ram(book, rt, old, final=True, out=out, completed=done)
            if newer:
                continue                              # judged on the next pass
            pids = [p for ps in (getattr(rt, "_pids", None) or {}).values() for p in ps]
            pid = pids[0] if pids else getattr(rt, "_holder_pid", None)
            path = cgroup_dir(pid) if pid else None
            if path is None:
                continue
            if job is not None:
                self._jobbed_leases.add(lease_id)
                if cur is None:
                    cur = self._watch_job(name, lease_id, job, path)
                if len(self.broker.open_works(lease_id)) > 1:
                    cur["pooled"] = True       # works side by side: never one job's sample (R3)
                cur["watch"].sample()
                self._observe_job_ram(book, rt, cur, final=False, out=out)
            elif lease_id and lease_id not in self._jobbed_leases:
                if self.broker.ran_job(lease_id):
                    self._jobbed_leases.add(lease_id)          # warm: never a start again
                    continue
                age = gpu_peaks.proc_age_s(pid)
                if age is None or age > gpu_peaks.START_SAMPLE_WINDOW_S:
                    continue                                    # adopted / long-running: not a start
                gb = cgroup_resident_gb(path)
                if gb and book.observe(rt.spec.model_id + "@start", lease_id,
                                       int(rt.spec.gpu or 0), gb,
                                       in_budget=in_runtime_budget(path)):
                    out.append({"model_id": rt.spec.model_id + "@start", "gb": gb,
                                "in_budget": in_runtime_budget(path)})
        return out

    def _ram_watch_guard(self) -> threading.Lock:
        """The lock of ``_ram_watch``: the owner pass and the grant hook
        (admission threads) both start job watches (R9 review B2′). Held only
        around the dict, never across a reading or a write to the store."""
        return self.__dict__.setdefault("_ram_watch_lock", threading.Lock())

    def _watch_job(self, name: str, lease_id: str, job: dict, path):
        """The job's resident-peak watch (gpu_peaks.JobRamWatch, 1 s): the one
        already watching THIS job, else a new one. Another job's watch still
        in place (its end not learned yet) is handed to the next pass, never
        dropped — its final peak sets or raises that job's profile."""
        from okuro.inference.gpu_peaks import JobRamWatch

        lock = self._ram_watch_guard()
        with lock:
            cur = self._ram_watch.get(name)
            if cur is not None and _same_job(cur, lease_id, job):
                return cur
        watch = JobRamWatch(path)                     # samples now; its thread every 1 s
        new = {"lease_id": lease_id, "job": job["job"], "started_at": job["started_at"],
               "watch": watch}
        with lock:
            cur = self._ram_watch.get(name)
            if cur is not None and _same_job(cur, lease_id, job):
                won = cur                             # another thread started it meanwhile
            else:
                if cur is not None:
                    self.__dict__.setdefault("_ram_watch_done", {}).setdefault(name, []).append(cur)
                self._ram_watch[name] = won = new
        if won is not new:
            watch.close()
        return won

    def _start_job_watch(self, rt) -> Optional[dict]:
        """R9 review B2′ — a job's RAM watch starts AT ITS GRANT (the grant
        hook), before the job runs: a watch started by the next owner pass
        (0–10 s later) missed the model load, so the would-hit judge and the
        job's learned host-RAM profile both missed load peaks."""
        from okuro.inference.gpu_peaks import cgroup_dir

        if not rt.lease_id:
            return None
        job = self.broker.open_job(rt.lease_id)
        if job is None:
            return None
        pids = [p for ps in (getattr(rt, "_pids", None) or {}).values() for p in ps]
        pid = pids[0] if pids else getattr(rt, "_holder_pid", None)
        path = cgroup_dir(pid) if pid else None
        if path is None:
            return None
        return self._watch_job(rt.spec.name, rt.lease_id, job, path)

    # ---- R9: per-runtime host-RAM fences --------------------------------------------
    def _fence_state(self) -> tuple:
        """``(mode, fences, lock, epochs, seq)`` — set up by __init__; a
        stand-in service built without it gets them here once."""
        from okuro.inference import runtime_slice

        d = self.__dict__
        if "fence_mode" not in d:
            d["fence_mode"] = runtime_slice.fence_mode(self.conv)
        return (d["fence_mode"], d.setdefault("fences", {}),
                d.setdefault("_fence_lock", threading.Lock()), d.setdefault("_fence_epoch", {}),
                d.setdefault("_fence_seq", itertools.count(1)))

    @staticmethod
    def _systemd_unit(rt) -> Optional[str]:
        """The systemd --user unit of a runtime, else None. Containers and
        engine scopes are not fenced here."""
        unit = str(getattr(rt.spec, "target", "") or "")
        if rt.spec.backend != "systemd-user" or not unit:
            return None
        return unit if "." in unit else f"{unit}.service"

    @classmethod
    def _fence_unit(cls, rt) -> Optional[str]:
        """The unit of a FENCED runtime: a systemd --user runtime that holds a
        lease of its own (a runtime booked by its starter's lease is not)."""
        return cls._systemd_unit(rt) if rt.lease_id else None

    @staticmethod
    def _known_cgroup(rec: Optional[dict]):
        """The cgroup a fence record names, while it is still that cgroup
        (same path and inode: the unit has not restarted), else None."""
        from pathlib import Path

        ident = (rec or {}).get("cgroup")
        if not ident:
            return None
        path = Path(ident[0])
        try:
            return path if path.stat().st_ino == ident[1] else None
        except OSError:
            return None

    def _runtime_cgroup(self, rt, unit: str, rec: Optional[dict], *, ask_backend: bool):
        """``(cgroup, ident)`` of a runtime's unit: from its process (VRAM
        holder pids, its lease holder), else the record's cgroup while it
        lives, else (``ask_backend``, a running unit) its backend's main pid."""
        from okuro.inference import runtime_slice

        pids = [p for ps in (getattr(rt, "_pids", None) or {}).values() for p in ps]
        pid = pids[0] if pids else getattr(rt, "_holder_pid", None)
        cg = runtime_slice.unit_cgroup(unit, int(pid)) if pid else None
        if cg is None:
            cg = self._known_cgroup(rec)
            if cg is not None:
                pid = (rec or {}).get("cgroup", (None, None, 0))[2]
        if cg is None and ask_backend and rt.spec.gpu is not None:
            from okuro.inference.runtimes import RUNNING

            if getattr(rt, "state", None) == RUNNING:
                try:
                    pid = rt.backend.main_pid()
                except Exception:  # noqa: BLE001 — no pid: nothing to read this pass
                    pid = None
                cg = runtime_slice.unit_cgroup(unit, int(pid)) if pid else None
        if cg is None:
            return None, None
        try:
            return cg, (str(cg), cg.stat().st_ino, int(pid or 0))   # restarted: a new cgroup
        except OSError:
            return None, None

    def _job_peak(self, rt, unit: str) -> tuple:
        """``(new peak GB or None, commit)``: the open job's resident peak
        (its 1 s watch, gpu_peaks.JobRamWatch) when it rose since the last
        pass — also the final peak of a job that ended since (review B2: a
        spike between two passes). ``commit()`` records it as seen."""
        watches: dict = self.__dict__.setdefault("_fence_watch", {})
        cur = (self._ram_watch.get(rt.spec.name) or {}).get("watch")
        seen = watches.get(unit)

        def peak(w) -> Optional[float]:
            try:
                return float(w.peak_gb())
            except Exception:  # noqa: BLE001 — no reading: not a peak
                return None

        cands, base = [], 0.0
        if seen is not None and seen[0] is not cur:
            p = peak(seen[0])                         # the ended job's last interval
            if p is not None and p > seen[1]:
                cands.append(p)
        elif seen is not None:
            base = seen[1]
        now = peak(cur) if cur is not None else None
        if now is not None and now > base:
            cands.append(now)

        def commit() -> None:
            if cur is None:
                watches.pop(unit, None)
            else:
                watches[unit] = [cur, max(base, now or 0.0)]
        return (max(cands) if cands else None), commit

    def _fence(self, rt, unit: str, *, grant: bool, epoch: Optional[int] = None) -> Optional[dict]:
        """One fence decision for runtime ``rt`` (runtime_slice.fence_step).
        The booking is read BEFORE the fence lock; the lock covers only the
        cgroup read/write. ``epoch`` (a pass): the grant epoch the pass saw
        before reading the booking — a grant since then wins, the pass skips."""
        from okuro.inference import runtime_slice

        mode, fences, lock, epochs, _seq = self._fence_state()
        try:
            budget = runtime_slice.budget(self.conv)
        except (OSError, ValueError):
            budget = None
        if budget is None:
            return None
        cg, ident = self._runtime_cgroup(rt, unit, fences.get(unit), ask_backend=False)
        if cg is None:
            return None
        ln = self.broker.get_lease(rt.lease_id)
        if ln is None:
            return None
        booked = float(getattr(ln, "ram_gb", 0.0) or 0.0)
        # also at a grant: an ended job's last, unjudged peak meets the fence in
        # force BEFORE the new job's raise (review note: a larger next booking
        # must not hide it)
        peak, commit = self._job_peak(rt, unit)
        with lock:
            if epoch is not None and epochs.get(unit) != epoch:
                return None                            # a grant after this pass's read wins
            last = fences.get(unit) or {}
            live = (last.get("fence_gb") if mode == runtime_slice.FENCE_MEASURE
                    and last.get("cgroup") == ident else None)
            got = runtime_slice.fence_step(cg, booked, budget=budget, mode=mode, grant=grant,
                                           live_gb=live, peak_gb=peak)
            got.update(unit=unit, cgroup=ident, lease_id=rt.lease_id, booked_gb=booked)
            fences[unit] = got
            if commit is not None:
                commit()
        self._fence_report(rt, got)
        return got

    def _unfence(self, rt, unit: str, rec: Optional[dict], *, why: str) -> Optional[dict]:
        """A unit okuro does not fence (no lease of its own — booked by its
        starter's lease — or gone from the config) carries NO own limit: one
        an earlier fence left is opened, in either mode (R9 review B3)."""
        import json

        from okuro.inference import runtime_slice

        mode, fences, lock, _epochs, _seq = self._fence_state()
        if rt is not None:
            cg, ident = self._runtime_cgroup(rt, unit, rec, ask_backend=True)
        else:
            cg = self._known_cgroup(rec)
            ident = (rec or {}).get("cgroup") if cg is not None else None
        if cg is None:
            if rt is None:
                fences.pop(unit, None)                 # its cgroup is gone: nothing to open
            return None
        with lock:
            got = runtime_slice.open_fence(cg)
            fences[unit] = {"unit": unit, "cgroup": ident, "fence_gb": float("inf"),
                            "action": "open" if got["opened"] else "keep", "mode": mode,
                            "unfenced": why, "lease_id": "", "error": got.get("error")}
            if rt is None:
                fences.pop(unit, None)
        if got["opened"]:
            from okuro.inference import gpu_events

            log.info("runtime %s: its %.1f GB host-RAM limit opened — %s", unit,
                     float(got["was_gb"]), why)
            gpu_events.record(self.broker.db_path, "fence_open",
                              gpu=None if rt is None else rt.spec.gpu,
                              subject=rt.spec.name if rt is not None else unit,
                              from_gb=got["was_gb"], to_gb=None,
                              detail=json.dumps({"unit": unit, "why": why}))
        return fences.get(unit) or {"unit": unit, "action": "open" if got["opened"] else "keep"}

    def _fence_report(self, rt, got: dict) -> None:
        """Log a changed fence; a would-hit (measure) and a fence opened
        after a failed raise are gpu_events — the flip to ``enforce`` is
        decided from them (team-lead condition ii)."""
        import json

        from okuro.inference import gpu_events

        def gb(x) -> str:
            return "?" if x is None else ("max" if x == float("inf") else f"{x:.1f} GB")

        if got.get("would_hit"):
            detail = {"unit": got["unit"], "lease": got["lease_id"],
                      "memory_current_gb": got.get("used_gb"), "fence_gb": got.get("hit_fence_gb"),
                      "resident_gb": got.get("resident_gb"), "booked_gb": got.get("booked_gb"),
                      "kill": bool(got.get("kill")), "mode": got.get("mode")}
            log.warning("runtime %s: would hit its host-RAM fence (%s): memory.current %s > fence "
                        "%s, resident %s%s", rt.spec.name, got.get("mode"), gb(got.get("used_gb")),
                        gb(got.get("hit_fence_gb")), gb(got.get("resident_gb")),
                        " — an OOM kill under enforce" if got.get("kill") else " — reclaim only")
            gpu_events.record(self.broker.db_path, "fence_would_hit", gpu=rt.spec.gpu,
                              subject=rt.spec.name, lease_id=str(got["lease_id"]),
                              from_gb=got.get("used_gb"), to_gb=got.get("hit_fence_gb"),
                              detail=json.dumps(detail))
        if got.get("action") == "open":
            gpu_events.record(self.broker.db_path, "fence_open", gpu=rt.spec.gpu,
                              subject=rt.spec.name, lease_id=str(got["lease_id"]),
                              from_gb=got.get("booked_gb"), to_gb=None,
                              detail=json.dumps({"unit": got["unit"], "error": got.get("error")}))
        if got.get("cleared"):
            log.info("runtime %s: measure mode opened the host-RAM limit enforce had left on %s",
                     rt.spec.name, got["unit"])
        if got.get("action") != "keep":
            log.info("runtime %s: host-RAM fence %s → %s (%s, booked %.1f, holds %s, uses %s)%s",
                     rt.spec.name, got["action"], gb(got.get("fence_gb")), got.get("mode"),
                     float(got.get("booked_gb") or 0.0), gb(got.get("resident_gb")),
                     gb(got.get("used_gb")), " — written" if got.get("wrote") else "")

    def fence_on_grant(self, gid: str) -> Optional[dict]:
        """R9 — ``Broker.job_granted``: a job was just admitted on lease group
        ``gid``, before admit_job returns, so before the job runs:
        (1) the job's 1 s RAM watch starts NOW (review B2′: the model load
        comes first — a watch started by the next owner pass missed it, for
        the would-hit judge and for the job's learned host-RAM profile);
        (2) its runtime's fence is RAISED to cover the new booking. Never
        lowers. The grant epoch is bumped first: a pass that read the booking
        earlier skips."""
        if self.runtimes is None:
            return None
        rts = list(self.runtimes.runtimes.values())
        rt = next((r for r in rts if r.lease_id == gid), None)
        if rt is None:
            for r in rts:
                ln = self.broker.get_lease(r.lease_id) if r.lease_id else None
                if ln is not None and (ln.group_id or ln.lease_id) == gid:
                    rt = r
                    break
        if rt is None:
            return None
        try:
            self._start_job_watch(rt)
        except Exception:  # noqa: BLE001 — the next owner pass starts it instead
            log.exception("runtime %s: job RAM watch not started at its grant", rt.spec.name)
        unit = self._fence_unit(rt)
        if unit is None:
            return None
        _mode, _fences, _lock, epochs, seq = self._fence_state()
        epochs[unit] = next(seq)
        return self._fence(rt, unit, grant=True)

    def fence_runtimes(self) -> list[dict]:
        """R9 — the fence pass over every systemd-user runtime (housekeeping):
        raises a fence its BOOKING outgrew, lowers one only to its floor
        (never below what the unit holds or uses, runtime_slice.fence_step).
        A runtime without a lease of its own, and a unit gone from the
        config, keeps no own limit (opened). ``measure`` (default, read once
        at start): the same decisions on a simulated fence, nothing written
        but those openings, each would-hit a gpu_event."""
        if self.runtimes is None:
            return []
        _mode, fences, _lock, epochs, _seq = self._fence_state()
        out, seen = [], set()
        for rt in list(self.runtimes.runtimes.values()):
            unit = self._systemd_unit(rt)
            if unit is None:
                continue
            seen.add(unit)
            if rt.lease_id:
                got = self._fence(rt, unit, grant=False, epoch=epochs.setdefault(unit, 0))
            else:
                why = (f"booked by its starter's lease {rt.owner}" if getattr(rt, "owner", None)
                       else "no lease of its own")
                got = self._unfence(rt, unit, fences.get(unit), why=why)
            if got is not None:
                out.append(got)
        for unit in [u for u in list(fences) if u not in seen]:
            got = self._unfence(None, unit, fences.get(unit), why="no longer a configured runtime")
            if got is not None:
                out.append(got)
        return out

    @staticmethod
    def _observe_job_ram(book, rt, cur: dict, *, final: bool, out: list,
                         completed: bool = False) -> None:
        from okuro.inference.gpu_peaks import in_runtime_budget

        gb = cur["watch"].peak_gb()
        inside = in_runtime_budget(cur["watch"].path)
        if cur.get("pooled"):
            gb = 0.0                           # a sample of several works: not learned
        if gb and book.observe(cur["job"], f"{cur['lease_id']}:{int(cur['started_at'])}",
                               int(rt.spec.gpu or 0), gb, in_budget=inside):
            out.append({"model_id": cur["job"], "gb": gb, "exact": cur["watch"].exact,
                        "in_budget": inside})
        if gb and inside and rt.spec.gpu is not None \
                and str(cur["job"]).startswith(f"{rt.spec.model_id}#"):
            # R3/R9: the job's host-RAM profile (its high-water; a CLEANLY
            # completed job's end makes it the measured value — review B1)
            from okuro.inference.profiles import HOST, placement_of

            b = getattr(rt, "broker", None)
            store = b.profiles() if hasattr(b, "profiles") else None
            if store is not None:
                store.observe(cur["job"], placement_of([int(rt.spec.gpu)]), HOST, gb,
                              final=bool(final and completed))
        if final:
            cur["watch"].close()

    @staticmethod
    def _config_ok() -> None:
        """A clean start: an owner-notice item about a bad runtime config
        (okuro.notify.owner, key ``gpu:config``) closes — it was fixed."""
        try:
            from okuro.notify.owner import resolve

            resolve("gpu:config")
        except Exception:  # noqa: BLE001 — no table yet / no store: nothing open
            log.debug("gpu config item not closed", exc_info=True)

    def _config_alert(self, errors: list[str]) -> None:
        """K7: a runtime config the GPU cannot honour is announced when it
        loads (an owner-notice item + the bootstrap channel), once per
        GPU-owner start; a clean start closes it (``_config_ok``)."""
        if self.notify is None:
            from okuro.inference.gpu_intruders import build_notifier, observe_config

            self.notify = build_notifier(observe_config(self.conv)["notify"])
        try:
            from okuro.notify.templates import gpu_config_bad

            self.notify(gpu_config_bad(errors), {"kind": "gpu_config", "errors": errors})
        except Exception:  # noqa: BLE001 — an alert never stops the GPU owner
            log.exception("config alert failed")

    # ---- unload (K5): one verb for every runtime / engine kind ---------------
    def unload(self, kind: str, name: str, *, force: bool = False) -> tuple[int, dict]:
        """Unload ``name`` — its weights leave VRAM, the server it runs in
        may stay. ``kind`` ``runtimes``: the runtime's own free call (ComfyUI
        ``POST /free``), its booking then follows to real use. ``serving``: a
        serving-door engine (bundle id or legacy name) is stopped by its
        manager; an engine another okuro process started is evicted through
        the broker (its stop hook). Refused (409) while busy unless
        ``force``. Returns ``(HTTP status, body)``."""
        if kind in ("runtime", "runtimes"):
            return self._unload_runtime(name, force=force)
        if kind == "serving":
            return self._unload_engine(name, force=force)
        return 404, {"error": f"nothing to unload of kind {kind!r} (runtimes | serving)"}

    def _unload_runtime(self, name: str, *, force: bool) -> tuple[int, dict]:
        from okuro.inference.runtimes import RUNNING

        if self.runtimes is None:
            return 503, {"error": "this process does not manage runtimes"}
        rt = self.runtimes.runtimes.get(name)
        if rt is None:
            return 404, {"error": f"no runtime named {name!r}"}
        if rt.state != RUNNING:
            return 409, {"name": name, "unloaded": False, "why": f"not running ({rt.state})"}
        if rt.free_call() is None:
            return 409, {"name": name, "unloaded": False,
                         "why": "it has no unload call (gpu.runtimes[].free) — stop it instead"}
        why = None if force else rt.busy()
        if why:
            return 409, {"name": name, "unloaded": False, "why": why}
        held = float(rt.measured_gb or 0.0)
        ok = rt.unload(held, why="requested")
        if ok and self.governor is not None:
            try:
                rt.measured_gb = rt.vram(self.governor.holders())
            except Exception:  # noqa: BLE001 — the next pass measures it
                log.debug("runtime %s: re-measure after unload failed", name, exc_info=True)
        return (200 if ok else 502), {"name": name, "kind": "runtime", "unloaded": ok,
                                      "held_gb": round(held, 2), "vram_gb": rt.measured_gb,
                                      "booked_gb": rt.booked_gb}

    def _unload_engine(self, name: str, *, force: bool) -> tuple[int, dict]:
        from okuro.inference.engine_registry import EngineRegistry

        sv = self.serving or {}
        bundle = (sv.get("aliases") or {}).get(name, name)
        manager = self.engines or sv.get("manager")     # ONE manager behind both doors
        if manager is not None and manager.owns(bundle):
            if manager.unload(bundle, force=force):
                return 200, {"name": bundle, "kind": "serving", "unloaded": True, "by": "serving door"}
            return 409, {"name": bundle, "unloaded": False, "why": "request(s) in flight on it"}
        row = EngineRegistry(self.broker.db_path, pid_alive=self.broker._pid_alive).lookup(bundle)
        if row is None:
            return 404, {"name": bundle, "unloaded": False, "error": f"no engine serves {bundle!r}"}
        if not row.get("lease_id"):
            return 409, {"name": bundle, "unloaded": False,
                         "why": "its engine holds no lease okuro could end"}
        if not self.broker.evict(row["lease_id"], force=force):
            return 409, {"name": bundle, "unloaded": False, "why": "request(s) in flight on it"}
        return 200, {"name": bundle, "kind": "serving", "unloaded": True, "by": "broker eviction",
                     "lease_id": row["lease_id"]}

    # ---- reclaim: make room now from everything that is doing nothing ----------
    def reclaim(self, gpus: Optional[list] = None, *, dry_run: bool = False) -> dict:
        """Release every holder on ``gpus`` (all detected when None) that is
        doing nothing — the owner's "make room now", one rule per kind, each
        the rule its own verb already uses:

        - a managed runtime: stopped and its lease released unless
          ``Runtime.stop_blocker`` names a reason (a request or WebSocket in
          flight, its starter's lease, its queue working, governed only);
        - an okuro engine (evictable lease): evicted unless a request is in
          flight on it, a split engine as its whole group (``free_gpu``);
        - a governed tenant: its free call unless it is working
          (``Governor.foreign_reclaim``).

        Standing leases (always-on okuro services) and job leases are kept;
        processes okuro does not govern are listed and never touched — those
        are :mod:`okuro.inference.reclaim`'s (one holder at a time, the user
        picks the action). ``dry_run`` decides and changes nothing."""
        from okuro.inference.broker import STANDING_PREFIX
        from okuro.inference.runtimes import FAILED, GOVERN, RUNNING, RUNTIME_PREFIX, STOPPED

        if gpus is None:   # every detected GPU, as the broker's own report enumerates them
            gpus = set(self.broker._gpu_totals or {}) | set(self.broker._probe_free())
        why = "reclaim: nothing running on it"
        out = []
        for g in sorted({int(x) for x in gpus}):
            before = float(self.broker.free_report(g).get("admissible_gb") or 0.0)
            released, kept, managed = [], [], set()
            for rt in (self.runtimes.runtimes.values() if self.runtimes is not None else ()):
                s = rt.spec
                if s.gpu is None or int(s.gpu) != g or s.manage == GOVERN:
                    continue
                managed.add(s.name)
                if rt.state != RUNNING:
                    if rt.state not in (STOPPED, FAILED):
                        kept.append({"holder": s.name, "kind": "runtime", "gb": rt.booked_gb,
                                     "why": f"it is {rt.state}"})
                    continue
                row = {"holder": s.name, "kind": "runtime",
                       "gb": round(float(rt.measured_gb or rt.booked_gb or 0.0), 1)}
                blocker = rt.stop_blocker()
                if blocker:
                    kept.append(dict(row, why=blocker))
                elif dry_run:
                    released.append(dict(row, how="would stop"))
                else:
                    res = self.runtimes.stop(s.name, reason=why)
                    (released.append(dict(row, how="stopped")) if res.get("stopped")
                     else kept.append(dict(row, why=res.get("why") or "stop refused")))
            freed = self.governor.free_gpu(g, dry_run=dry_run, skip_tenants=managed, why=why)
            for d in freed["engines"] + freed["tenants"]:
                row = {k: d[k] for k in ("holder", "kind", "gb")}
                if d["decision"] == "kept":
                    kept.append(dict(row, why=d.get("why")))
                elif d["decision"] in ("stopped", "freed", "would stop", "would free"):
                    released.append(dict(row, how=d["decision"]))
                else:
                    kept.append(dict(row, why=f"free call {d['decision']}"))
            for ln in self.broker.active_leases(g):
                if ln.evictable or str(ln.model_id).startswith(RUNTIME_PREFIX):
                    continue
                standing = str(ln.model_id).startswith(STANDING_PREFIX)
                kept.append({"holder": ln.model_id, "kind": "standing" if standing else "job",
                             "gb": round(float(ln.vram_gb), 1),
                             "why": "an always-on okuro service" if standing
                             else f"a job holds this lease ({ln.caller})"})
            after = before if dry_run else float(self.broker.free_report(g).get("admissible_gb") or 0.0)
            out.append({"gpu": g, "free_before_gb": round(before, 1), "free_after_gb": round(after, 1),
                        "released": released, "kept": kept, "left_alone": self._not_okuros(g)})
        if not dry_run and self.runtimes is not None:
            self.runtimes.write_state()
        return {"dry_run": bool(dry_run), "gpus": out}

    def _not_okuros(self, gpu: int) -> list[dict]:
        """The GPU's holders okuro does not own — the screen and the user's
        programs, by the classification ``okuro gpu status`` shows (gpu_truth)
        and the display name it uses. okuro's own processes are not listed:
        their leases, runtimes and tenants are the rows above."""
        from okuro.notify.vocab import program_name

        try:
            rows = self.broker.tenants_report(int(gpu)).get(int(gpu), {}).get("holders") or []
        except Exception:  # noqa: BLE001 — a report never fails the reclaim it describes
            log.exception("reclaim: holder classification failed")
            return []
        return [{"label": program_name(r.get("identity")), "class": r.get("class"),
                 "gb": round(float(r.get("used_mb") or 0) / 1024, 1)}
                for r in rows if r.get("class") in ("desktop", "user_program", "intruder")]

    def serving_status(self) -> Optional[dict]:
        sv = self.serving
        if sv is None:
            return None
        guard = sv.get("guard")
        return {"listen": f"{sv['host']}:{sv['port']}", "state": sv.get("state"),
                "socket": sv.get("socket"), "scope": sv["scope"], "aliases": len(sv["aliases"]),
                "in_flight": guard.in_flight if guard else 0,
                "served": guard.served if guard else 0, "refused": guard.refused if guard else 0,
                "untrusted_local": guard.untrusted_local if guard else 0,
                "trusted_uids": sorted(guard.trusted_uids) if guard else None,
                "error": sv.get("error")}

    def gateway_status(self) -> Optional[dict]:
        gw = self.gateway
        if gw is None:
            return None
        guard = gw.get("guard")
        return {"listen": f"{gw['host']}:{gw['port']}", "state": gw.get("state"),
                "socket": gw.get("socket"),
                "in_flight": guard.in_flight if guard else 0,
                "served": guard.served if guard else 0, "refused": guard.refused if guard else 0,
                "error": gw.get("error")}

    def runtime_status(self) -> list[dict]:
        if self.runtimes is not None:
            return self.runtimes.status()
        from okuro.inference.runtimes import read_runtime_state, runtimes_config

        live = read_runtime_state()
        if live:
            return live.get("runtimes") or []
        return [{"name": s.name, "backend": s.backend, "target": s.target, "manage": s.manage,
                 "state": "unknown (no GPU owner pass)", "gpu": s.gpu,
                 "door": "{}:{}".format(*s.door_addr()) if s.door_addr() else None,
                 "upstream": s.upstream} for s in runtimes_config(self.conv)]

    def truth(self):
        """The truth pass's long-lived parts (built once per process)."""
        if self._truth is None:
            from okuro.inference.gpu_intruders import IntruderWatch, observe_config

            ob = observe_config(self.conv)
            # P5: a log of user programs, never an announcement — one is named
            # only when it blocks a job (gpu_policy)
            watch = IntruderWatch()
            watch.load((read_truth_state(max_age_s=1e12) or {}).get("intruders"))
            # slotline step 2a: no real-use booker (a whole-GPU lease stays
            # booked as granted; admission counts max(booked, used), R2).
            # Step 3a: no standing leases either — every okuro GPU load asks
            # before it loads (R1, gpu_hold); bytes no lease names count as
            # unattributed use in admission (R2) and the guard flags them.
            self._truth = {"watch": watch, "interval_s": ob["interval_s"], "last": {}}
        return self._truth

    def truth_tick(self) -> dict:
        """One pass: read every holder once (nvidia-smi + cgroup), book
        standing leases and whole-GPU leases at real use, classify again
        against the updated ledger, book runtimes nobody manages at their
        measured size (:meth:`reconcile_runtimes`), log user programs. Frees
        nothing; a growth it books makes its room on the remediation worker."""
        from okuro.inference.broker import owner_pass

        with owner_pass():
            return self._truth_tick()

    def _truth_tick(self) -> dict:
        import json
        import time as _t

        from okuro.inference.gpu_holders import refresh_smi_fallback
        from okuro.inference.gpu_truth import classify_live

        t = self.truth()
        t0 = _t.perf_counter()
        # the ONLY place nvidia-smi may run for holder rows, bounded (slotline E2)
        refresh_smi_fallback()
        procs = self.governor.holders()
        t_read = _t.perf_counter() - t0
        first = classify_live(self.broker, processes=procs, conv=self.conv)
        standing = self._end_standing_leases(first["leases"])
        if standing:
            first = classify_live(self.broker, processes=procs, conv=self.conv)
        booking: dict = {}
        try:
            reconciled = self.reconcile_runtimes(first)
        except Exception:  # noqa: BLE001 — a reconcile failure never stops the truth pass
            log.exception("runtime reconcile failed")
            reconciled = []
        self._record_peaks(first["leases"], first["attribution"])
        events = t["watch"].tick(first["holders"])
        cost_ms = round((_t.perf_counter() - t0) * 1000, 1)
        state = {"at": _t.time(), "cost_ms": cost_ms, "read_ms": round(t_read * 1000, 1),
                 "booking": booking, "standing": standing, "reconciled": reconciled,
                 "intruders": t["watch"].dump(),
                 "events": events, "mode": t["watch"].mode}
        t["last"] = state
        try:
            path = truth_state_path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, default=str))
            tmp.replace(path)
        except OSError:
            log.exception("truth state write failed")
        return state

    def _end_standing_leases(self, leases: list) -> list[dict]:
        """Step 3a (R1): a ``standing:<unit>`` lease was booked AFTER an okuro
        service had loaded unasked. Every okuro GPU load now asks first, so a
        standing lease left from before (R8 keeps it while its unit runs) is
        ended: its bytes still count as unattributed use in admission (R2)
        until the service holds its own lease."""
        from okuro.inference.broker import STANDING_PREFIX

        out = []
        for ln in leases:
            if not str(ln.model_id).startswith(STANDING_PREFIX) or ln.lease_id != (
                    ln.group_id or ln.lease_id):
                continue
            try:
                if self.broker.release(ln.lease_id):
                    log.info("standing lease %s (%s) ended: services lease before they load",
                             ln.lease_id, ln.model_id)
                    out.append({"lease": ln.lease_id, "unit": ln.model_id, "action": "released"})
            except Exception:  # noqa: BLE001 — the next pass tries again
                log.exception("standing lease %s not ended", ln.lease_id)
        return out

    def reconcile_runtimes(self, live: dict) -> list[dict]:
        """An owner restart never orphans a running runtime (11-16 19:02:
        trellis-image's data row was "not honoured" after the restart; its
        process kept 5.57 GiB on GPU1 and 12.5 GB RSS; nobody heartbeated its
        lease, which expired, never re-adopted). Ownership follows the
        PROCESS, not today's config or data rows:

        - an active runtime lease (``runtime:*``) whose runtime this owner
          does not manage is booked at what its processes measure now — VRAM
          (``live['attribution']``, settled margin) and host RAM (its holder's
          resident peak). Its life follows its holder (R8, the liveness writer
          and the reap): booked while it runs, released when it exits;
        - a runtime lease an earlier owner's reap ENDED while its holder still
          runs (pid + start time; the ledger keeps holder rows for an hour)
          is adopted again at that measured size.

        ``live`` = one :func:`gpu_truth.classify_live` result. Returns what
        changed."""
        if self.runtimes is None:
            return []
        from okuro.inference.broker import RUNTIME_PREFIX, SIDE_ROWS_KEEP_S, settled_gb

        managed = {rt.spec.model_id for rt in self.runtimes.runtimes.values()}
        attribution = live.get("attribution") or {}
        out: list[dict] = []
        active_models = set()
        for ln in live.get("leases") or []:
            active_models.add(str(ln.model_id))
            if not str(ln.model_id).startswith(RUNTIME_PREFIX) or ln.model_id in managed:
                continue
            if (ln.group_id or ln.lease_id) != ln.lease_id:
                continue
            a = attribution.get(ln.lease_id) or {}
            gb = float(a["gb"]) if a.get("linked") and a.get("gb") is not None else None
            out.append(self._book_measured(ln.lease_id, str(ln.model_id), ln.vram_gb,
                                           float(getattr(ln, "ram_gb", 0.0) or 0.0),
                                           None if gb is None else settled_gb(gb),
                                           int(getattr(ln, "holder_pid", 0) or 0)))
        for row in self.broker.ended_runtime_holders(since=self.broker._now() - SIDE_ROWS_KEEP_S):
            model = str(row["model_id"])
            if model in managed or model in active_models:
                continue
            gb = self._measured_gb(live.get("holders") or {}, int(row["pid"]))
            book = settled_gb(gb) if gb is not None else float(row["vram_gb"])  # unknown ≠ 0
            ln = self.broker.adopt(model, int(row["gpu_index"]), book,
                                   caller=f"{model} (its process still runs — re-adopted by the GPU owner)",
                                   holder_pid=int(row["pid"]), ttl_s=float(row["ttl_s"] or 300.0))
            active_models.add(model)
            ram = self._resident_gb(int(row["pid"]))
            if ram is not None:
                self.broker.set_ram(ln.lease_id, ram)
            log.warning("runtime %s: its lease %s ended (%s) while its process pid %s runs — "
                        "re-adopted %s at %.2f GB VRAM, %s GB host RAM", model, row["lease_id"],
                        row["state"], row["pid"], ln.lease_id, book,
                        "?" if ram is None else f"{ram:.2f}")
            out.append({"model": model, "action": "re-adopted", "lease": ln.lease_id,
                        "vram_gb": book, "ram_gb": ram})
        return [d for d in out if d]

    def _book_measured(self, lease_id: str, model: str, booked: float, booked_ram: float,
                       vram: Optional[float], holder_pid: int) -> dict:
        changed: dict = {}
        if vram is not None and abs(float(vram) - float(booked)) >= 0.25:
            self.broker.book(lease_id, float(vram),
                             why=f"{model} runs unmanaged: booked at its measured use")
            changed["vram_gb"] = round(float(vram), 2)
        ram = self._resident_gb(holder_pid) if holder_pid else None
        if ram is not None and abs(ram - booked_ram) >= 0.25:
            self.broker.set_ram(lease_id, ram)
            changed["ram_gb"] = ram
        if changed:
            log.info("runtime %s (lease %s) runs unmanaged — booked at measured %s", model,
                     lease_id, changed)
            return {"model": model, "action": "booked at measured", "lease": lease_id, **changed}
        return {}

    @staticmethod
    def _measured_gb(holders: dict, pid: int) -> Optional[float]:
        """GB the process ``pid`` holds on any card (its rows), None unknown."""
        rows = [r for rows in holders.values() for r in rows or [] if int(r.get("pid") or 0) == pid]
        if not rows or any(r.get("used_known") is False for r in rows):
            return None
        return round(sum(float(r.get("used_mb") or 0) for r in rows) / 1024, 3)

    @staticmethod
    def _resident_gb(pid: int) -> Optional[float]:
        from okuro.inference import gpu_peaks

        try:
            gb = gpu_peaks.proc_resident_peak_gb(int(pid))
        except Exception:  # noqa: BLE001 — unreadable: the booking stays as it is
            return None
        return None if gb is None else round(float(gb), 2)

    def peaks(self):
        """The learned-peak store (K4), shared with the runtime manager."""
        if self.runtimes is not None and getattr(self.runtimes, "peaks", None) is not None:
            return self.runtimes.peaks
        if getattr(self, "_peaks", None) is None:
            from okuro.inference.gpu_peaks import PeakBook

            self._peaks = PeakBook(self.broker.db_path)
        return self._peaks

    def size_whole(self, name: str, gpus: list[int]) -> tuple[Optional[list], str]:
        """N3: a whole-GPU request whose name has a learned peak → sized
        options (``gpu_peaks.size_whole_request``); else ``(None, why)``."""
        from okuro.inference.gpu_peaks import size_whole_request

        b = self.broker
        cap = {int(g): round(b._gpu_capacity(int(g)) - b.headroom_gb, 2) for g in gpus}
        try:
            book = self.peaks()
        except Exception:  # noqa: BLE001 — no store: whole GPU, as before
            book = None
        return size_whole_request(book, name, list(gpus), capacity=cap, headroom_gb=b.headroom_gb)

    def _record_peaks(self, leases: list, attribution: dict) -> None:
        """R3 — THE sampler of measured profiles (every truth pass). A lease
        group is a clean sample only when EVERY card of it is linked to its
        holder, its use and the holder's identity are KNOWN (unknown is never
        0, never a peak — E2 ``used_known`` / ``identity_known``), it is not a
        share of a holder group (``split``), and:

        - a runtime (``runtime:*``): exactly ONE work is open — that job's
          profile (subject = its job key: model x runtime x job shape). Two
          works side by side never make one sample (p0 S1-12);
        - any other lease (an engine, STT, a tool): NO work grows it — its own
          profile (subject = what it was acquired with, else its model id).

        Each card's measured GB (and an engine's resident host RAM) is that
        run's high-water: a run above the measured profile raises it at once;
        the run's END makes it the measured value (profiles.ProfileStore.
        observe). The peak book (``vram_peaks`` / ``ram_peaks``, ``okuro gpu
        peaks``) records the same clean samples of non-runtime leases."""
        from okuro.inference.broker import READY
        from okuro.inference.runtimes import RUNTIME_PREFIX

        runs: dict = self.__dict__.setdefault("_profile_runs", {})
        groups: dict[str, list] = {}
        for ln in leases:
            groups.setdefault(ln.group_id or ln.lease_id, []).append(ln)
        try:
            store = self.broker.profiles()
            book = self.peaks()
        except Exception:  # noqa: BLE001 — a peak record never stops the truth pass
            log.exception("profile store unavailable")
            return
        open_runs: set = set()
        for gid, lns in groups.items():
            try:
                works = self.broker.open_works(gid)
                open_runs.add(gid)
                open_runs.update(f"{gid}:{w['work']}" for w in works)
                sample = self._clean_sample(gid, lns, attribution, works)
                if sample is None or store is None:
                    continue
                run_id, subject, placement, devs = sample
                head = next((ln for ln in lns if ln.lease_id == gid), lns[0])
                since = getattr(self, "_profile_since", None)
                cur = runs.setdefault(run_id, {
                    "subject": subject, "placement": placement, "hw": {}, "gid": gid,
                    "work": works[0]["work"] if run_id != gid else None,
                    # review B1 (lease runs): complete = at least one clean sample
                    # taken while the lease was READY, in a lease that began after
                    # this sampler started (else only part of it was measured)
                    "since_ok": since is None or float(getattr(head, "created_at", 0) or 0)
                    >= float(since), "ready_seen": False})
                if run_id == gid and all(getattr(ln, "phase", READY) == READY for ln in lns):
                    cur["ready_seen"] = True
                for dev, gb in devs.items():
                    cur["hw"][dev] = max(float(cur["hw"].get(dev, 0.0)), float(gb))
                    store.observe(subject, placement, dev, cur["hw"][dev])
                for ln in lns:
                    if str(ln.model_id).startswith(RUNTIME_PREFIX):
                        continue
                    a = attribution.get(ln.lease_id) or {}
                    self._name_odd_sample(ln, a)
                    book.observe(ln.model_id, ln.group_id or ln.lease_id, ln.gpu_index,
                                 float(a.get("gb") or 0.0))
                if "host" in devs:
                    self.ram_peaks().observe(lns[0].model_id, gid, lns[0].gpu_index,
                                             devs["host"], in_budget=True)
            except Exception:  # noqa: BLE001 — a peak record never stops the truth pass
                log.exception("learned peaks of %s not recorded", gid)
        for run_id in [r for r in runs if r not in open_runs]:
            cur = runs.pop(run_id)
            # review B1: only a run that COMPLETED cleanly sets (or lowers, from
            # an estimate) its measured profile; one cancelled, failed, crashed
            # mid-load or begun before this sampler may only raise it. A job:
            # its outcome is done (Broker.run_complete). A lease: sampled while
            # READY — its end (holder release, eviction, a reaped process-
            # lifetime lease) says nothing about what it held
            if cur.get("work") is not None:
                done = self._run_complete(cur.get("gid") or run_id, work=cur.get("work"))
            else:
                done = bool(cur.get("ready_seen")) and bool(cur.get("since_ok"))
            for dev, gb in cur["hw"].items():
                try:
                    store.observe(cur["subject"], cur["placement"], dev, gb, final=done)
                except Exception:  # noqa: BLE001
                    log.exception("profile of %s not recorded", cur["subject"])

    def _run_complete(self, gid: str, *, work: Optional[str] = None,
                      started_at: Optional[float] = None) -> bool:
        """Broker.run_complete for this sampler (since its own start);
        unknown = not complete."""
        check = getattr(self.broker, "run_complete", None)
        if check is None:
            return False
        try:
            return bool(check(gid, work=work, started_at=started_at,
                              since=getattr(self, "_profile_since", None)))
        except Exception:  # noqa: BLE001 — unknown is never complete
            log.debug("completion of run %s unknown", gid, exc_info=True)
            return False

    def _clean_sample(self, gid: str, lns: list, attribution: dict, works: list):
        """``(run id, subject, placement, {device: GB})`` of one clean sample
        of lease group ``gid`` (see :meth:`_record_peaks`), or None."""
        from okuro.inference import gpu_peaks
        from okuro.inference.gpu_peaks import cgroup_dir, in_runtime_budget
        from okuro.inference.profiles import HOST, device_of, placement_of
        from okuro.inference.runtimes import RUNTIME_PREFIX

        devs: dict[str, float] = {}
        pids: set[int] = set()
        for ln in lns:
            a = attribution.get(ln.lease_id) or {}
            if not a.get("linked") or a.get("split") or a.get("known") is False \
                    or a.get("gb") is None:
                return None
            holders = a.get("holders") or []
            if any(h.get("identity_known") is False or h.get("used_known") is False
                   for h in holders):
                return None                    # whose bytes these are is not known
            devs[device_of(ln.gpu_index)] = float(a["gb"])
            pids.update(int(h["pid"]) for h in holders if h.get("pid"))
        head = next((ln for ln in lns if ln.lease_id == gid), lns[0])
        if str(head.model_id).startswith(RUNTIME_PREFIX):
            if len(works) != 1 or not str(works[0].get("job") or "").startswith(
                    f"{head.model_id}#"):
                return None      # between jobs (cache), works side by side, an undeclared load
            w = works[0]
            return (f"{gid}:{w['work']}", str(w["job"]),
                    placement_of([ln.gpu_index for ln in lns]), devs)
        if works:
            return None                        # a grown lease: its use is more than one job
        subject, placement = self.broker.profile_of(gid)
        if float(getattr(head, "ram_gb", 0.0) or 0.0) > 0 and pids:
            # host RAM (R9): the holder processes' resident peak — in the budget
            # only when every holder runs inside the runtime slice
            gb = sum(gpu_peaks.proc_resident_peak_gb(p) or 0.0 for p in sorted(pids))
            if gb > 0 and all(in_runtime_budget(cgroup_dir(p)) for p in pids):
                devs[HOST] = round(gb, 3)
        return gid, subject or str(head.model_id), placement, devs

    def _name_odd_sample(self, ln, a: dict) -> None:
        """A peak sample above what its lease booked, or counted from more than
        one process, names what it counted — once per lease. Measured
        2026-11-03: a 12B writer learned 12.9 GB while it really holds 9.0-9.3
        GB, and nothing said which process the sample had counted."""
        gb = float(a.get("gb") or 0.0)
        holders = a.get("holders") or []
        if gb <= float(ln.vram_gb or 0.0) + ODD_SAMPLE_GB and len(holders) <= 1:
            return
        seen = self.__dict__.setdefault("_odd_samples", set())
        if ln.lease_id in seen:
            return
        if len(seen) > 5000:
            seen.clear()
        seen.add(ln.lease_id)
        log.warning("peak sample of %s (lease %s, gpu%s): %.2f GB counted, %.2f GB booked — %s",
                    ln.model_id, ln.lease_id, ln.gpu_index, gb, float(ln.vram_gb or 0.0),
                    "; ".join(f"pid {h.get('pid')} {h.get('identity')} {h.get('used_mb')} MB "
                              f"({h.get('link')})" for h in holders) or "no holder listed")

    @property
    def compat(self):
        if self._compat is None:
            from okuro.inference.gaso_compat import GasoCompat, gpu_names_from_conventions
            from okuro.inference.gpu_governor import _conv

            interactive = _conv("gpu.gaso_compat.interactive", None, self.conv)
            self._compat = GasoCompat(
                self.broker, names=gpu_names_from_conventions(self.conv), governor=self.governor,
                interactive=tuple(interactive) if interactive else None,
                service=str(_conv("gpu.gaso_compat.service", "gaso", self.conv) or "gaso"),
                sizer=self.size_whole, reclaimer=self.reclaim)
        return self._compat

    def status_snapshot(self, *, max_age_s: Optional[float] = None) -> dict:
        """The status as GET /v1/gpu/status serves it: the latest snapshot,
        with ``snapshot: {at, age_s, cost_ms}``. Fresh enough (``max_age_s``,
        default :data:`STATUS_MAX_AGE_S` while serve()'s loop runs, 0 without
        it) → returned as is, nothing computed. Otherwise ONE computation:
        every caller that arrives while it runs waits for it and takes its
        result (single flight), so N pollers never cost N computations."""
        import time as _t

        if max_age_s is None:
            max_age_s = STATUS_MAX_AGE_S if self.snapshot_loop else 0.0
        asked = _t.monotonic()
        snap = self._snapshot
        if snap is None or asked - snap["mono"] > max_age_s:
            with self._snapshot_lock:
                snap = self._snapshot
                # a computation that finished after this call arrived is
                # fresher than the call: take it instead of computing again
                if snap is None or (snap["mono"] < asked and asked - snap["mono"] > max_age_s):
                    snap = self._refresh_locked()
        return dict(snap["body"], snapshot={"at": snap["at"], "cost_ms": snap["cost_ms"],
                                            "age_s": round(_t.monotonic() - snap["mono"], 1)})

    def refresh_status(self) -> dict:
        """Compute the snapshot now (serve()'s loop, every :data:`STATUS_EVERY_S`)."""
        with self._snapshot_lock:
            return self._refresh_locked()

    def _refresh_locked(self) -> dict:
        import time as _t

        t0 = _t.perf_counter()
        body = self.status()
        done = _t.monotonic()
        self._snapshot = {"body": body, "mono": done, "at": _t.time(),
                          "cost_ms": round((_t.perf_counter() - t0) * 1000, 1)}
        return self._snapshot

    def status(self) -> dict:
        """Computed now — every holder classified, the admission numbers, the
        queue, runtimes. Each GPU question is put to the driver ONCE here
        (``capability.probe_scope``; one free reading for every report) —
        this process's NVML session, nvidia-smi only when NVML cannot answer.
        GET /v1/gpu/status serves :meth:`status_snapshot` instead."""
        from okuro.capability import probe_scope

        self.status_computations += 1
        with probe_scope():
            return self._status()

    def _status(self) -> dict:
        from okuro.inference.comfy import endpoint_source
        from okuro.inference.gpu_holders import with_utilization

        gov = self.governor.report()
        try:
            util = self.utilization() or {}
        except Exception:  # noqa: BLE001 — a status never fails on the load reading
            log.exception("per-process GPU load not read")
            util = {}
        smi = self.broker._probe_free()
        gpus = self.broker.tenants_report(processes=with_utilization(gov["holders"], util),
                                          smi=smi)
        last = (self._truth or {}).get("last") or read_truth_state()
        notes = last.get("booking") or {}
        programs = {"mode": "observe", "active": last.get("intruders", []),
                    "pass_at": last.get("at"), "pass_cost_ms": last.get("cost_ms")}
        for idx, g in gpus.items():
            for ln in g["okuro_leases"]:
                if ln["lease_id"] in notes:
                    ln["booking"] = notes[ln["lease_id"]]
            # the broker's own admission math: what a new request gets NOW
            # (min(capacity − booked, card free) − headroom) — the page's
            # "free" is this number, never a sum of its own
            try:
                fr = self.broker.free_report(int(idx), smi=smi)
                g["admission"] = {k: fr.get(k) for k in ("total_gb", "reserve_gb", "ledger_used_gb",
                                                         "smi_free_gb", "admissible_gb", "headroom_gb")}
            except Exception:  # noqa: BLE001 — a status never fails on one GPU's numbers
                log.exception("gpu%s admission numbers not read", idx)
                g["admission"] = None
        return {
            "gpus": gpus,
            "queue": self.broker.queue_report(),
            # P5 wording: "user_programs"; "intruders" kept with the same body for older readers
            "user_programs": programs,
            "intruders": programs,
            "admission": self.admission_status(),
            "governor": {k: gov[k] for k in ("mode", "free_bar_gb", "tenants", "usage", "actions")},
            "comfyui": endpoint_source(),
            "runtimes": self.runtime_status(),
            "serving": self.serving_status(),
            "gateway": self.gateway_status(),
            # class D: the GPU runtimes' shared host-RAM budget as admission sees it
            "host_ram": self.broker.ram_report(),
            "overcommits": self.overcommits[-10:],
            # who waits BEYOND the broker's queue: Make lines (okuro's and every
            # isolation's, counts only) — a Make job waits in its line or in a
            # runtime's door until its growth asks the broker
            "make": self.make_backlog(),
        }

    @staticmethod
    def make_backlog() -> list[dict]:
        """Every Make line's live backlog (media.make.all_backlogs); [] when
        unreadable — a status never fails on it."""
        try:
            from okuro.media.make import all_backlogs

            return all_backlogs()
        except Exception:  # noqa: BLE001
            log.debug("make backlog not read", exc_info=True)
            return []

    def admission_status(self) -> dict:
        """P5: the policy's night window, whether it is night now, and the
        jobs waiting on user programs (this process's view)."""
        p = self.broker.policy
        if p is None:
            return {"policy": None}
        try:
            return {"night": p.night_label(), "is_night": p.is_night(),
                    "blocked": p.blocked_jobs()}
        except Exception:  # noqa: BLE001 — a status never fails on the policy
            log.exception("admission status failed")
            return {"policy": "error"}

    def housekeeping(self) -> None:
        """One owner pass (its own thread under serve()). Room-making it finds
        — a growth's evictions and unloads, a waiter's frees — runs on the
        remediation worker, never here (slotline step 1)."""
        from okuro.inference.broker import owner_pass

        with owner_pass():
            self._housekeeping()

    def _housekeeping(self) -> None:
        # the ledger's physical cleanup lives HERE (and in admission rounds):
        # the read reports only leave expired leases and stale tickets out
        try:
            self.broker.housekeep()
        except Exception:  # noqa: BLE001 — never stops housekeeping
            log.exception("ledger reap failed")
        # Runtimes first: their leases are booked at real use before a waiter
        # is served (an idle runtime's settled lease makes room).
        if self.runtimes is not None:
            try:
                for d in self.runtimes.tick():
                    if (d.get("idle") or {}).get("decision") in ("stopped", "unloaded") \
                            or d.get("action") in ("adopted", "down", "settled to real use"):
                        log.info("runtime pass: %s", d)
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("runtime pass failed")
            try:
                self.end_idle_works()
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("job end pass failed")
            try:
                # step 3b: switch on — each ComfyUI's cap follows its live
                # booking; off — a cap a ComfyUI still reports is cleared
                self.runtimes.cap_sync()
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("ComfyUI cap pass failed")
            try:
                self.learn_runtime_ram()
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("runtime host-RAM pass failed")
            try:
                self.fence_runtimes()
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("runtime fence pass failed")
        # okuro's own ComfyUI: the lease ledger says what it holds, even after
        # the process that launched it is gone (own_comfy).
        try:
            self.governor.own_tick()
        except Exception:  # noqa: BLE001 — never stops housekeeping
            log.exception("own ComfyUI lease pass failed")
        # Lease = real use: a waiting request gets the VRAM that is booked but
        # not really held (settle), and an idle ComfyUI is freed for it now,
        # not after the 30-minute idle unload.
        self.remedy.submit("serve_waiters", self.serve_waiters)
        if self._compat is not None:
            self._compat.monitor_tick()
        self.prune_side_rows()

    def serve_waiters(self) -> None:
        """A waiting request gets the VRAM that is booked but not really held
        (settle), and an idle ComfyUI is freed for it now, not after the
        30-minute idle unload. A free waits for its bytes to come back (up to
        minutes): the remediation worker runs this, never a pass."""
        try:
            # placement B step 1: with the broker's unload planner wired
            # (enable_runtimes), idle managed runtimes are freed or stopped for
            # a waiter by THAT planner alone — one list, the cap's own numbers
            # — never by this pass's own all-or-nothing rules as well
            planner = self.broker.waiter_reclaimer is not None
            mgr = None if planner else self.runtimes
            unload = mgr.unload_idle if mgr is not None else None
            stop = mgr.stop_empty_idle if mgr is not None else None
            for d in self.governor.serve_waiters(self.broker, unload_idle_runtimes=unload,
                                                 stop_idle_runtimes=stop, skip_runtimes=planner):
                if d.get("decision") not in ("busy", "fits after settle"):
                    log.info("serve waiters: %s", d)
        except Exception:  # noqa: BLE001 — never stops the next remediation
            log.exception("serve waiters failed")

    def restart_due(self) -> bool:
        """A requested restart may happen now: nothing waits here and no
        door has work in flight. Reads the ledger and asks runtimes over HTTP
        (their queues): an owner-pass thread runs it, never the event loop."""
        return restart_requested() and _waiting_here(self.broker) == 0 \
            and not _door_blockers(self)

    def prune_side_rows(self, *, now: Optional[float] = None) -> Optional[dict]:
        """Drop the broker's bookkeeping of lease groups that ended long ago,
        once per ``SIDE_ROWS_PRUNE_EVERY_S`` (monotonic). None = not due."""
        import time as _t

        mono = _t.monotonic() if now is None else float(now)
        if self._pruned_at is not None and mono - self._pruned_at < SIDE_ROWS_PRUNE_EVERY_S:
            return None
        self._pruned_at = mono
        try:
            out = self.broker.prune_side_rows()
        except Exception:  # noqa: BLE001 — never stops housekeeping
            log.exception("lease side-row prune failed")
            return None
        # job durations: learned from the GPU event log once (empty history)
        backfill = getattr(self.broker, "backfill_jobs", None)
        if backfill is not None:
            try:
                backfill()
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("job duration backfill failed")
        # the ledger itself: ended leases past the readers' longest window
        ledger = getattr(self.broker, "prune_ledger", None)
        if ledger is not None:
            try:
                out = dict(out, ledger=ledger())
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("lease ledger prune failed")
        # WAL is set once on the file; a switch held back at start (busy) is
        # retried here, and one passive checkpoint bounds the -wal file
        ensure, checkpoint = (getattr(self.broker, "ensure_wal", None),
                              getattr(self.broker, "checkpoint", None))
        if ensure is not None and checkpoint is not None:
            try:
                if ensure() == "wal":
                    log.debug("ledger WAL checkpoint: %s", checkpoint())
            except Exception:  # noqa: BLE001 — never stops housekeeping
                log.exception("ledger WAL upkeep failed")
        return out

    def idle_tick(self) -> list[dict]:
        return self.governor.idle_tick()


def build_api(svc: GpuService, *, trusted: bool = False):
    """The native API. ``trusted`` = served on the 0600 control socket: no
    token needed (only this user can connect)."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from okuro.inference.broker import (BACKGROUND, BURST, INTERACTIVE, BrokerNeverFits,
                                        BrokerRejection, BrokerSkipped, BrokerStillWaiting,
                                        BrokerTimeout)
    from okuro.keys.scoped_tokens import GPU_LEASE, make_verify_endpoint, token_from_headers

    # R1: the broker behind this API is THE authority — it decides; every
    # other Broker on its ledger asks it (broker._OwnerClient)
    svc.broker.is_authority = True
    from okuro.inference import broker as _broker_mod

    _broker_mod._AUTHORITY_IN_PROCESS.add(str(svc.broker.db_path))

    async def wait_call(fn, *args, **kw):
        """A call that may wait for minutes (GPU queue, a stop behind a
        start): on the owner's wait pool, never the loop's default executor
        the short calls share (slotline step 1, p0 S2-11/S2-33)."""
        pools = svc.pools
        if pools is None:
            return await asyncio.to_thread(fn, *args, **kw)
        return await OwnerPools.run(pools.waits, fn, *args, **kw)

    def auth(request: Request) -> Optional[dict]:
        if trusted:
            return {"tool": "okuro-cli"}
        return svc.tokens.verify(token_from_headers(request.headers), GPU_LEASE)

    def denied() -> JSONResponse:
        return JSONResponse({"error": "a scoped token with gpu.lease is required"}, status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="okuro gpu.lease"'})

    async def acquire(request: Request):
        who = auth(request)
        if who is None:
            return denied()
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "JSON object body required"}, status_code=400)
        model = str(body.get("model") or who["tool"])
        priority = body.get("priority", BACKGROUND)
        if priority not in (INTERACTIVE, BACKGROUND):
            return JSONResponse({"error": "priority is interactive or background"}, status_code=400)
        basis = "requested"
        if body.get("gpus") is not None:
            options, exclusive = [int(g) for g in body["gpus"]], True
            # N3 sized by default: a name with a learned peak books the peak
            # (not for a forwarded Broker request, which names its exact ask)
            sized, basis = (None, "requested") if body.get("exact") else \
                svc.size_whole(model, options)
            if sized is not None:
                options, exclusive = sized, False
        elif body.get("options"):
            options, exclusive = [{int(g): float(v) for g, v in o.items()} for o in body["options"]], False
            if not body.get("exact"):
                # R3: a measured profile beats the GB a client typed (p0 S1-10)
                options, why = svc.broker.size_options(str(body.get("profile") or model), options)
                basis = " | ".join(why) or basis
        else:
            return JSONResponse({"error": "give 'gpus' (whole GPUs) or 'options' (GB per GPU)"},
                                status_code=400)
        gone = threading.Event()

        async def watch():
            while not gone.is_set():
                if await request.is_disconnected():
                    gone.set()
                    return
                await asyncio.sleep(1.0)

        watcher = asyncio.create_task(watch())
        # R6: nobody is refused — no ``wait_s`` = patient (until granted or the
        # client hangs up); a ``wait_s`` is the caller's own deadline. R1: a
        # forwarded request (another process's Broker) names its whole ask.
        wait = body.get("wait_s")
        try:
            lease = await wait_call(
                svc.broker.acquire, model, options, exclusive=exclusive, priority=priority,
                caller=str(body.get("caller") or f"{who['tool']}:{model}"),
                ttl_s=float(body.get("ttl_s") or 300.0),
                timeout_s=None if wait is None else float(wait),
                loading=bool(body.get("loading", False)), tier=str(body.get("tier") or BURST),
                evictable=bool(body.get("evictable")), ram_gb=body.get("ram_gb"),
                serial=bool(body.get("serial")), opportunistic=bool(body.get("opportunistic")),
                holder_pid=body.get("holder_pid"), should_continue=lambda: not gone.is_set(),
                ticket_id=body.get("ticket_id"), enqueued_at=body.get("enqueued_at"),
                chunk_s=body.get("chunk_s"), request_id=body.get("request_id"),
                profile=body.get("profile"), placement=body.get("placement"),
                caller_units=[str(u) for u in (body.get("caller_units") or []) if u])
            return JSONResponse(dict(_lease_dict(lease), booking_basis=basis))
        except BrokerStillWaiting as exc:
            return JSONResponse({"kind": "waiting", "queue": _jsonable(exc.queue)}, status_code=202)
        except BrokerRejection as exc:
            # ``kind`` lets a client tell a verdict (never fits — K7; skipped by
            # the night rule — P5, 503) from a wait; ``explain`` says who holds what
            kind = ("never_fits" if isinstance(exc, BrokerNeverFits)
                    else "skipped" if isinstance(exc, BrokerSkipped)
                    else "timeout" if isinstance(exc, BrokerTimeout) else "busy")
            return JSONResponse({"error": str(exc), "kind": kind, "queue": _jsonable(exc.queue),
                                 "explain": _jsonable((exc.queue or {}).get("explain") or {})},
                                status_code=503 if kind == "skipped" else 409)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        finally:
            gone.set()
            watcher.cancel()

    async def leases(request: Request):
        return JSONResponse([_lease_dict(ln) for ln in await asyncio.to_thread(svc.broker.active_leases)])

    async def lease_detail(request: Request):
        lease = await asyncio.to_thread(svc.broker.get_lease, request.path_params["lease_id"])
        if lease is None:
            return JSONResponse({"error": "lease not found"}, status_code=404)
        return JSONResponse(_lease_dict(lease))

    async def heartbeat(request: Request):
        if auth(request) is None:
            return denied()
        ok = await asyncio.to_thread(svc.broker.heartbeat, request.path_params["lease_id"])
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)

    async def release(request: Request):
        if auth(request) is None:
            return denied()
        ok = await asyncio.to_thread(svc.broker.release, request.path_params["lease_id"])
        return JSONResponse({"released": ok}, status_code=200 if ok else 404)

    async def queue(request: Request):
        return JSONResponse(await asyncio.to_thread(svc.broker.queue_report))

    async def status(request: Request):
        # served from the snapshot (no thread, nothing computed) while it is
        # fresh; otherwise one single-flight computation for every caller
        import time as _t

        snap = svc._snapshot
        if svc.snapshot_loop and snap is not None and \
                _t.monotonic() - snap["mono"] <= STATUS_MAX_AGE_S:
            return JSONResponse(svc.status_snapshot())
        return JSONResponse(await asyncio.to_thread(svc.status_snapshot))

    async def live(request: Request):
        """The machine's one GPU reading for every outside reader (dashboards,
        monitors): this service's NVML session, shared for LIVE_MAX_AGE_S —
        so N pollers cost one reading, and none starts an nvidia-smi."""
        from okuro.system import nvml

        rows = await asyncio.to_thread(nvml.readings, LIVE_MAX_AGE_S)
        procs = await asyncio.to_thread(nvml.processes, LIVE_MAX_AGE_S)
        if rows is None:
            return JSONResponse({"error": "NVML cannot answer in the GPU owner"}, status_code=503)
        return JSONResponse({"at": time.time(), "max_age_s": LIVE_MAX_AGE_S, "source": "nvml",
                             "gpus": [dict(r.as_dict(), processes=(procs or {}).get(r.index, []))
                                      for r in rows]})

    async def runtimes(request: Request):
        return JSONResponse(await asyncio.to_thread(svc.runtime_status))

    def _runtime(request: Request):
        if svc.runtimes is None:
            return None, JSONResponse({"error": "this process does not manage runtimes"},
                                      status_code=503)
        name = request.path_params["name"]
        if name not in svc.runtimes.runtimes:
            return None, JSONResponse({"error": f"no runtime named {name!r}"}, status_code=404)
        return name, None

    async def runtime_start(request: Request):
        from okuro.inference.runtimes import RuntimeUnavailable

        if auth(request) is None:
            return denied()
        name, err = _runtime(request)
        if err is not None:
            return err
        priority = request.query_params.get("priority") or INTERACTIVE
        if priority not in (INTERACTIVE, BACKGROUND):
            return JSONResponse({"error": "priority is interactive or background"}, status_code=400)
        try:
            return JSONResponse(await wait_call(svc.runtimes.ensure_running, name,
                                                priority=priority))
        except RuntimeUnavailable as exc:
            # a failed start (RuntimeStartFailed) says so: kind start_failed /
            # backing_off, its cause and Retry-After = the start guard's backoff
            kind = getattr(exc, "kind", None) or ("skipped" if exc.skipped else "unavailable")
            retry = getattr(exc, "retry_after_s", None)
            headers = ({"Retry-After": str(max(1, int(-(-float(retry) // 1))))}
                       if retry and not exc.skipped else None)
            return JSONResponse({"error": str(exc), "runtime": name, "kind": kind,
                                 "cause": getattr(exc, "cause", None), "retry_after_s": retry,
                                 "explain": exc.explain}, status_code=503, headers=headers)

    async def runtime_stop(request: Request):
        if auth(request) is None:
            return denied()
        name, err = _runtime(request)
        if err is not None:
            return err
        force = request.query_params.get("force") in ("1", "true", "yes")
        out = await wait_call(svc.runtimes.stop, name, reason="requested", force=force)
        return JSONResponse(out, status_code=200 if out.get("stopped") or out.get("why") == "not running"
                            else 409)

    async def unload(request: Request):
        if auth(request) is None:
            return denied()
        kind = "serving" if request.url.path.startswith("/v1/gpu/serving/") else "runtimes"
        force = request.query_params.get("force") in ("1", "true", "yes")
        status, body = await wait_call(svc.unload, kind, request.path_params["name"],
                                       force=force)
        return JSONResponse(body, status_code=status)

    async def reclaim(request: Request):
        if auth(request) is None:
            return denied()
        raw = (request.query_params.get("gpu") or "all").strip().lower()
        try:
            gpus = None if raw == "all" else [int(x) for x in raw.split(",") if x.strip()]
        except ValueError:
            return JSONResponse({"error": "gpu is 'all', an index or a list (0,1)"}, status_code=400)
        dry = request.query_params.get("dry_run") in ("1", "true", "yes")
        return JSONResponse(await wait_call(svc.reclaim, gpus, dry_run=dry))

    async def health(request: Request):
        # the ledger this owner decides for: a Broker in another process on the
        # same ledger asks here instead of deciding (R1, broker._OwnerClient)
        return JSONResponse({"status": "ok", "service": "okuro-gpu", "pid": os.getpid(),
                             "ledger": str(svc.broker.db_path), "authority": True})

    async def admit_job(request: Request):
        """R1/R4: a job start on a lease, admitted by the owner (a forwarded
        ``Broker.admit_job``). 200 ``{admitted}``, 202 ``{kind: waiting}``
        (a chunk ended; ask again with ``queue.ticket_id``), 409/503 refused."""
        if auth(request) is None:
            return denied()
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "JSON object body required"}, status_code=400)
        gone = threading.Event()

        async def watch():
            while not gone.is_set():
                if await request.is_disconnected():
                    gone.set()
                    return
                await asyncio.sleep(1.0)

        watcher = asyncio.create_task(watch())
        wait = body.get("wait_s")
        try:
            ok = await wait_call(
                svc.broker.admit_job, request.path_params["lease_id"], str(body.get("work") or ""),
                need_gb=float(body.get("need_gb") or 0.0), ram_gb=body.get("ram_gb"),
                job_key=str(body.get("job_key") or ""), job=str(body.get("job") or ""),
                priority=str(body.get("priority") or INTERACTIVE),
                caller=str(body.get("caller") or ""), why=str(body.get("why") or ""),
                timeout_s=None if wait is None else float(wait), serial=bool(body.get("serial")),
                should_continue=lambda: not gone.is_set(), ticket_id=body.get("ticket_id"),
                enqueued_at=body.get("enqueued_at"), chunk_s=body.get("chunk_s"),
                caller_unit=str(body.get("caller_unit") or ""))
            return JSONResponse({"admitted": bool(ok)})
        except BrokerStillWaiting as exc:
            return JSONResponse({"kind": "waiting", "queue": _jsonable(exc.queue)}, status_code=202)
        except BrokerRejection as exc:
            kind = ("never_fits" if isinstance(exc, BrokerNeverFits)
                    else "skipped" if isinstance(exc, BrokerSkipped)
                    else "timeout" if isinstance(exc, BrokerTimeout) else "busy")
            return JSONResponse({"error": str(exc), "kind": kind, "queue": _jsonable(exc.queue)},
                                status_code=503 if kind == "skipped" else 409)
        finally:
            gone.set()
            watcher.cancel()

    async def drop_ticket(request: Request):
        """A forwarded waiter that gave up: its ticket leaves the queue now."""
        if auth(request) is None:
            return denied()
        await asyncio.to_thread(svc.broker._drop_ticket, request.path_params["ticket_id"])
        return JSONResponse({"dropped": True})

    return Starlette(routes=[
        Route("/health", health, methods=["GET"]),
        Route("/auth/verify", make_verify_endpoint(svc.tokens), methods=["GET", "POST", "HEAD"]),
        Route("/v1/gpu/leases", acquire, methods=["POST"]),
        Route("/v1/gpu/leases", leases, methods=["GET"]),
        Route("/v1/gpu/leases/{lease_id}", lease_detail, methods=["GET"]),
        Route("/v1/gpu/leases/{lease_id}", release, methods=["DELETE"]),
        Route("/v1/gpu/leases/{lease_id}/heartbeat", heartbeat, methods=["POST"]),
        Route("/v1/gpu/leases/{lease_id}/jobs", admit_job, methods=["POST"]),
        Route("/v1/gpu/queue", queue, methods=["GET"]),
        Route("/v1/gpu/queue/{ticket_id}", drop_ticket, methods=["DELETE"]),
        Route("/v1/gpu/status", status, methods=["GET"]),
        Route("/v1/gpu/live", live, methods=["GET"]),
        Route("/v1/gpu/runtimes", runtimes, methods=["GET"]),
        Route("/v1/gpu/runtimes/{name}/start", runtime_start, methods=["POST"]),
        Route("/v1/gpu/runtimes/{name}/stop", runtime_stop, methods=["POST"]),
        Route("/v1/gpu/runtimes/{name}/unload", unload, methods=["POST"]),
        Route("/v1/gpu/serving/{name}/unload", unload, methods=["POST"]),
        Route("/v1/gpu/reclaim", reclaim, methods=["POST"]),
    ])


def tcp_api(svc: GpuService):
    """The native API as served on its TCP port (K6): reads (GET/HEAD) only
    for a trusted local user by its socket's UID, or with a ``gpu.lease``
    token; every POST/DELETE keeps its own token check. ``/health`` and
    ``/auth/verify`` (it proves a token itself) stay open."""
    from okuro.keys.local_trust import IdentityGuard
    from okuro.keys.scoped_tokens import GPU_LEASE

    return IdentityGuard(build_api(svc), surface="gpu_api", tokens=svc.tokens, scope=GPU_LEASE,
                         methods=("GET", "HEAD"), open_paths=("/health", "/auth/verify"),
                         conv=svc.conv)


def tcp_gaso(svc: GpuService, app):
    """The GASO-protocol stand-in as served on its port (K6): a trusted local
    user by its socket's UID, or a ``gpu.lease`` token — before, any local
    process could acquire, kill or clean up GPU leases."""
    from okuro.keys.local_trust import IdentityGuard
    from okuro.keys.scoped_tokens import GPU_LEASE

    return IdentityGuard(app, surface="gaso", tokens=svc.tokens, scope=GPU_LEASE,
                         open_paths=("/health",), conv=svc.conv)


def bind_loopback(host: str, port: int) -> socket.socket:
    if host not in LOOPBACK:
        raise ValueError(f"the GPU service binds loopback only, refusing host {host!r}")
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1" if host == "localhost" else host, int(port)))
        # listening from the moment it exists: a client that connects before
        # uvicorn serves is queued, never refused (uvicorn listens again with
        # its own backlog) — as the runtime doors and the serving door do
        sock.listen(LISTEN_BACKLOG)
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(False)
    return sock


class GpuManagementOff(RuntimeError):
    """This edition (air) has no GPU management: the GPU owner does not run."""


async def serve(*, host: str = "127.0.0.1", port: Optional[int] = None,
                gaso_port_: Optional[int] = None, svc: Optional[GpuService] = None,
                stop_event: Optional[asyncio.Event] = None, idle: bool = True,
                runtimes: bool = True, control_path=None, serving: bool = True,
                serving_manager=None, gateway: Optional[bool] = None,
                gateway_port: Optional[int] = None, gateway_manager=None) -> None:
    """Run the native API (and the stand-in when a port is given), the
    runtime doors, the control socket, the serving door (when
    ``gpu.serving.port`` is configured) and the loopback gateway door (when
    :func:`okuro.inference.gateway_host.gateway_host` says this process hosts
    it; ``gateway`` forces it) until ``stop_event`` is set or the task is
    cancelled. Both gateway doors share ONE engine manager
    (``gateway_manager`` / ``serving_manager`` inject it)."""
    import uvicorn

    from okuro.ai_models.edition import gpu_management_enabled, host_edition
    from okuro.inference.gaso_compat import build_app as build_gaso

    # THE edition gate (owner ruling 2026-10-03): broker, governor, runtimes
    # and their doors, the serving door and the intruder watch all run inside
    # this process, so one check here keeps every one of them off an air box.
    if not gpu_management_enabled():
        raise GpuManagementOff(f"edition {host_edition()} has no GPU management "
                               f"(advanced and pro only)")

    class _Server(uvicorn.Server):
        # Two servers share one loop: the caller owns SIGTERM/SIGINT and stops
        # both through stop_event, so neither may install its own handlers.
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    svc = svc or GpuService()
    # slotline step 1: every owner pass on its own thread, long waits on their
    # own pool, the liveness writer and the remediation worker on theirs
    pools = svc.pools = OwnerPools()
    # The card's own compute measurement joins every idle decision — a
    # runtime's idle unload / stop, an unload for a waiter, a tenant's free —
    # in this process only: it is the GPU owner. One cached pmon read per pass.
    if getattr(svc.governor, "card_load", "n/a") is None:    # a real Governor, not yet wired
        from okuro.inference.gpu_holders import CardLoad

        svc.governor.card_load = CardLoad(svc.utilization)
    servers = []
    api_sock = bind_loopback(host, port or api_port())
    servers.append((_Server(uvicorn.Config(tcp_api(svc), log_level="warning",
                                           access_log=False, lifespan="off")), api_sock))
    if gaso_port_:
        g_sock = bind_loopback(host, gaso_port_)
        servers.append((_Server(uvicorn.Config(tcp_gaso(svc, build_gaso(svc.compat, monitor_s=0)),
                                               log_level="info", access_log=True,
                                               lifespan="off")), g_sock))
    doors: list = []
    pending: list = []                      # doors whose port was taken: retried each pass

    async def open_doors():
        for door in list(pending):
            try:
                await door.start()
            except OSError as exc:
                msg = f"door {door.host}:{door.port} not opened: {exc}"
                if door.rt.last_error != msg:
                    log.error("runtime %s: %s (retried every %.0fs)", door.rt.spec.name, msg,
                              _HOUSEKEEPING_S)
                door.rt.last_error = msg
                continue
            pending.remove(door)
            doors.append(door)
            if (door.rt.last_error or "").startswith("door "):
                door.rt.last_error = None

    if runtimes:
        from okuro.inference.runtime_door import Door

        manager = svc.runtimes or svc.enable_runtimes()
        manager.take_added()                # the data runtimes read at start are in doors()
        pending.extend(Door(rt, pools=pools) for rt in manager.doors())
        await open_doors()
        c_sock = _bind_control(control_path or control_socket_path())
        if c_sock is not None:
            servers.append((_Server(uvicorn.Config(build_api(svc, trusted=True), log_level="warning",
                                                   access_log=False, lifespan="off")), c_sock))

    serving_stop = asyncio.Event()          # every gateway door stops on it
    serving_task: list = []                 # the serving door's task once its socket is open
    gateway_task: list = []                 # the loopback gateway door's task, likewise
    engines_loop: list = []                 # the shared manager's ONE housekeeping loop

    async def engines():
        """The ONE engine manager behind both doors (option C): one bundle is
        one llama-server whichever door asked for it. Its leases are heartbeated
        here (caller ``local-gateway:<pid>``) but HELD by the engines
        themselves (``adopt_engines``): an okuro-gpu restart — at idle, or a
        crash — leaves them running, and this process re-attaches to every
        healthy one before its first orphan sweep (adopt_running)."""
        if svc.engines is None:
            from okuro.inference.gateway import GATEWAY_CALLER_PREFIX, LocalModelManager

            svc.engines = (gateway_manager or serving_manager
                           or LocalModelManager(caller_prefix=GATEWAY_CALLER_PREFIX,
                                                broker=svc.broker, adopt_engines=True))
            if getattr(svc.engines, "adopt_engines", False):
                try:
                    got = await asyncio.to_thread(svc.engines.adopt_running)
                    svc.adoption = got
                    log.info("engines adopted: %s; not adoptable (stopped): %s",
                             ", ".join(got["adopted"]) or "none",
                             "; ".join(f"{k['bundle']} ({k['why']})" for k in got["killed"])
                             or "none")
                except Exception:  # noqa: BLE001 — the orphan sweep still runs
                    log.exception("engine adoption failed")
        if not engines_loop:
            from okuro.inference.gateway import run_housekeeping

            engines_loop.append(asyncio.create_task(
                run_housekeeping(svc.engines, serving_stop.is_set), name="gpu-engines-tick"))
        return svc.engines

    async def open_serving():
        """Open the serving door's socket (systemd's when it holds one) and
        start the gateway on it. A taken port (the legacy gateway still on
        it) is retried every housekeeping pass, like a runtime door."""
        from okuro.inference.gateway import serve as serve_gateway
        from okuro.inference.serving import ServingGuard, open_socket

        sv = svc.serving
        try:
            sock, inherited = open_socket(sv["host"], sv["port"])
        except OSError as exc:
            msg = f"serving door {sv['host']}:{sv['port']} not opened: {exc}"
            if sv.get("error") != msg:
                log.error("%s (retried every %.0fs)", msg, _HOUSEKEEPING_S)
            sv.update(error=msg, state="waiting for port")
            return
        sv.update(error=None, state="serving", socket="systemd" if inherited else "own")

        def guard(app):
            sv["guard"] = ServingGuard(app, tokens=svc.tokens, scope=sv["scope"], conv=svc.conv)
            return sv["guard"]

        manager = await engines()
        sv["manager"] = manager            # K5: its engines unload through svc.unload
        serving_task.append(asyncio.create_task(
            serve_gateway(serving_stop, manager=manager, sock=sock, aliases=sv["aliases"],
                          guard=guard, housekeeping=False, stop_engines=False,
                          door="serving"), name="gpu-serving-door"))
        log.info("serving door on http://%s:%d (%s socket, %d legacy model names)",
                 sv["host"], sv["port"], sv["socket"], len(sv["aliases"]))

    async def open_gateway():
        """Open the loopback gateway door (127.0.0.1:13337): systemd's socket
        (okuro-gpu-gateway.socket) when it holds one, else bound here — a port
        still held (by okuro-daemon before it moved) is retried every pass.
        Loopback only: a socket on any other address is refused, never served."""
        from okuro.inference.gateway import serve as serve_gateway
        from okuro.inference.serving import ServingGuard, open_socket
        from okuro.keys.peer_uid import is_loopback

        gw = svc.gateway
        try:
            sock, inherited = open_socket(gw["host"], gw["port"])
        except OSError as exc:
            msg = f"gateway door {gw['host']}:{gw['port']} not opened: {exc}"
            if gw.get("error") != msg:
                log.error("%s (retried every %.0fs)", msg, _HOUSEKEEPING_S)
            gw.update(error=msg, state="waiting for port")
            return
        bound = sock.getsockname()[0]
        if not is_loopback(bound):
            msg = f"gateway door refused: its socket listens on {bound!r}, not loopback"
            log.error(msg)
            gw.update(error=msg, state="refused")
            sock.detach() if inherited else sock.close()
            return
        gw.update(error=None, state="serving", socket="systemd" if inherited else "own")

        def guard(app):
            # K6, as in okuro-daemon: a loopback caller is trusted by the UID
            # that owns its socket, anyone else needs an inference token
            gw["guard"] = ServingGuard(app, tokens=svc.tokens, surface="gateway", conv=svc.conv)
            return gw["guard"]

        manager = await engines()
        gw["manager"] = manager
        gateway_task.append(asyncio.create_task(
            serve_gateway(serving_stop, manager=manager, sock=sock, guard=guard,
                          housekeeping=False, stop_engines=False, door="gateway"),
            name="gpu-gateway-door"))
        log.info("local gateway on http://%s:%d (%s socket)", gw["host"], gw["port"], gw["socket"])

    if serving:
        from okuro.inference.serving import serving_config

        cfg = serving_config(svc.conv)
        if cfg["enabled"]:
            svc.serving = {**cfg, "state": "opening", "guard": None, "error": None}
            await open_serving()
    if gateway is None:
        from okuro.inference.gateway import gateway_enabled
        from okuro.inference.gateway_host import GPU, gateway_host

        gateway = gateway_host() == GPU and gateway_enabled()
    if gateway:
        from okuro.system.port_registry import local_gateway_port

        svc.gateway = {"host": "127.0.0.1", "port": int(gateway_port or local_gateway_port()),
                       "state": "opening", "guard": None, "error": None}
        await open_gateway()

    exit_for_restart = asyncio.Event()

    def record_reach():
        # what this process has imported — the deploy hook restarts okuro-gpu
        # only when a merge touches it (system/gpu_reach)
        try:
            from okuro.system.gpu_reach import record

            record()
        except Exception:  # noqa: BLE001 — a missing record only means "restart"
            log.debug("import record not written", exc_info=True)

    async def housekeeping():
        # every blocking step on the housekeeping thread, never the loop:
        # the reach record (file write), the pass, the restart check (ledger
        # read + runtimes' queue probes over HTTP), the idle tick
        n = 0
        while True:
            await asyncio.sleep(_HOUSEKEEPING_S)
            await OwnerPools.run(pools.housekeeping, record_reach)
            if pending:
                await open_doors()
            if svc.serving is not None and not serving_task:
                await open_serving()
            if svc.gateway is not None and not gateway_task and svc.gateway["state"] != "refused":
                await open_gateway()
            try:
                await OwnerPools.run(pools.housekeeping, svc.housekeeping)
            except Exception:  # noqa: BLE001
                log.exception("housekeeping failed")
            if runtimes and svc.runtimes is not None:
                # P2 hot add: a runtime the owner registered as data since the
                # last pass (the pass re-read the rows) gets its door now
                from okuro.inference.runtime_door import Door

                added = [Door(rt, pools=pools) for rt in svc.runtimes.take_added()
                         if rt.spec.door_addr() and rt.spec.manage != "govern"]
                if added:
                    pending.extend(added)
                    await open_doors()
            try:
                if await OwnerPools.run(pools.housekeeping, svc.restart_due):
                    _restart_flag().unlink(missing_ok=True)
                    log.info("restart requested and no request waiting — exiting for restart")
                    exit_for_restart.set()
                    serving_stop.set()
                    for s, _ in servers:
                        s.should_exit = True
                    return
            except Exception:  # noqa: BLE001
                log.exception("restart check failed")
            n += 1
            if idle and n % int(_IDLE_TICK_S / _HOUSEKEEPING_S) == 0:
                try:
                    decided = await OwnerPools.run(pools.housekeeping, svc.idle_tick)
                    for d in decided:
                        if d.get("decision") not in ("recent", "busy"):
                            log.info("idle unload: %s", d)
                except Exception:  # noqa: BLE001
                    log.exception("idle tick failed")

    async def truth():
        # every holder classified, standing + real-use booking, user-program
        # log (nothing is ever freed). Its own cadence, gpu.observe.interval_s.
        while True:
            try:
                interval = float(await OwnerPools.run(pools.truth, lambda: svc.truth()["interval_s"]))
            except Exception:  # noqa: BLE001
                interval = _HOUSEKEEPING_S
            await asyncio.sleep(interval)
            try:
                await OwnerPools.run(pools.truth, svc.truth_tick)
            except Exception:  # noqa: BLE001
                log.exception("truth pass failed")

    async def status_snapshot():
        # ONE status computation per tick, whoever polls (GET /v1/gpu/status
        # serves it): N open pages and abandoned calls cost nothing more.
        # Its own loop, so a long housekeeping pass never ages it.
        svc.snapshot_loop = True
        try:
            while True:
                try:
                    await OwnerPools.run(pools.status, svc.refresh_status)
                except Exception:  # noqa: BLE001
                    log.exception("status snapshot failed")
                await asyncio.sleep(STATUS_EVERY_S)
        finally:
            svc.snapshot_loop = False

    liveness = svc.liveness_writer.start()
    svc.remedy.start()
    svc.broker.remediator = svc.remedy.submit
    await OwnerPools.run(pools.housekeeping, record_reach)
    tasks = [asyncio.create_task(housekeeping(), name="gpu-housekeeping"),
             asyncio.create_task(truth(), name="gpu-truth"),
             asyncio.create_task(status_snapshot(), name="gpu-status-snapshot")]
    if stop_event is not None:
        async def _stop():
            await stop_event.wait()
            serving_stop.set()
            for s, _ in servers:
                s.should_exit = True
        tasks.append(asyncio.create_task(_stop()))
    for s, sock in servers:
        if sock.family == socket.AF_UNIX:
            log.info("okuro GPU control socket on %s", sock.getsockname())
        else:
            log.info("okuro GPU service on http://%s:%d", *sock.getsockname()[:2])
    try:
        await asyncio.gather(*(s.serve(sockets=[sock]) for s, sock in servers))
    finally:
        serving_stop.set()
        for t in serving_task + gateway_task:
            # each door finishes what is in flight through it
            with contextlib.suppress(Exception):
                await t
        for t in engines_loop:
            t.cancel()
        if svc.engines is not None and not getattr(svc.engines, "adopt_engines", False):
            # an injected manager whose engines are tied to this process
            with contextlib.suppress(Exception):
                stopped = await asyncio.to_thread(svc.engines.stop_all)
                if stopped:
                    log.info("engines stopped: %s", ", ".join(stopped))
        elif svc.engines is not None:
            # NEVER stop engines because this process exits: they hold their
            # own leases; the next okuro-gpu adopts them (only an explicit
            # unload, an idle unload or an eviction stops one)
            kept = sorted(t for t in svc.engines._state if svc.engines.owns(t))
            if kept:
                log.info("engines left running for the next okuro-gpu: %s", ", ".join(kept))
        for t in tasks:
            t.cancel()
        liveness.stop()
        svc.remedy.stop()
        svc.broker.remediator = None
        pools.shutdown()
        svc.pools = None
        for d in doors:
            with contextlib.suppress(Exception):
                await d.close()
        for _, sock in servers:
            with contextlib.suppress(OSError):
                sock.close()
        if runtimes:
            with contextlib.suppress(OSError):
                (control_path or control_socket_path()).unlink(missing_ok=True)


def _door_blockers(svc: GpuService) -> list[str]:
    """Doors with work in flight hold a restart back (logged once a minute):
    the runtime doors, the serving door and the loopback gateway door (a
    request waiting for its grant, phase 1, counts like one being answered)."""
    import time as _t

    out = []
    for label, door in (("serving door", svc.serving), ("gateway door", svc.gateway)):
        guard = (door or {}).get("guard")
        if guard and guard.in_flight:
            out.append(f"{label}: {guard.in_flight} request(s) in flight")
    try:
        age = _t.time() - float(_restart_flag().read_text().strip() or 0)
    except (OSError, ValueError):
        age = 0.0
    if svc.runtimes is not None:
        out += svc.runtimes.restart_blockers(age)
    if out and int(age) % 60 < _HOUSEKEEPING_S:
        log.info("restart requested, waiting for doors: %s", "; ".join(out))
    return out


def _bind_control(path) -> Optional[socket.socket]:
    """The CLI's control socket: a unix socket only this user can open."""
    from pathlib import Path

    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        # listening from the moment the file exists: an `okuro gpu` call (or a
        # test) that connects while the service still starts is queued, never
        # refused — measured 2026-11-18: ECONNREFUSED in that window
        sock.listen(LISTEN_BACKLOG)
    except OSError:
        log.exception("control socket %s not opened", path)
        return None
    sock.set_inheritable(False)
    return sock


__all__ = ["API_PORT_DEFAULT", "GpuManagementOff", "GpuService", "api_port", "bind_loopback", "build_api", "tcp_api",
           "tcp_gaso",
           "control_socket_path", "gaso_port", "read_truth_state", "serve", "truth_state_path"]
