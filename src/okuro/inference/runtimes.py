# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Runtime manager — okuro starts, stops, health-checks and leases every
#          AI runtime on this machine (a Docker container, a systemd --user unit
#          — okuro's own ComfyUI runs as okuro-comfyui@<instance> — or a
#          container okuro creates from an image per lease) instead of
#          restart policies, cron or the tools.
#          One contract per runtime: ensure_running · stop · health · unload ·
#          vram · lease binding · idle policy. Config: conventions.gpu.runtimes
#          (subsumes the governed-tenant schema; comfyui.governed still read).
# index:
#   constants / def door_hold_s / def bound_to_reach / class RuntimeSpec / def parse_spec / def runtimes_config
#   / def spec_tenant
#   backends        class DockerBackend (cap_memory: the RAM budget's per-container cap) /
#                   SystemdUserBackend (placed in okuro-runtimes.slice) / ImageRunBackend
#                   (a fresh container per lease, labelled with it, behind the cell walls,
#                   memory = min(cell wall, RAM budget cap)) / def make_backend
#   class RuntimeStartFailed (a failed START, not "no room": kind, cause, Retry-After)
#   class Runtime   (state, door counters, busy probe, ensure_running (start guard first:
#                    preflight / start_needs + breaker — inference/start_guard), stop, unload, bind_lease,
#                    idle_tick; growing booking: start_plan / load_plan / note_request /
#                    per-job + start-footprint peaks; on_started: a hand-off, never a wait;
#                    NO lock across a GPU wait: _running_now / _start (start gate) /
#                    _grow_for outside rt.lock; _hold_by_process right after start, R8)
#   def _snapshot_notifier  (this install's on_started: the ComfyUI snapshot queue)
#   class RuntimeManager  (registry: tick, status, busy, shrink_idle (broker shrinker, K3),
#                          unload_idle (broker idle_unloader),
#                          restart_blockers (busy probe), state file)
#   def read_runtime_state / runtime_state_path
# AGENT_HEADER_END -->
"""Runtime manager.

**Contract** (every backend, :class:`Runtime`):

=================  ==========================================================
ensure_running(t)  lease (broker admission, ``vram_gb`` planned) → start →
                   wait for health; the lease is tied to the runtime's main
                   process and marked ready. A running runtime is reused.
stop()             never while a request or WebSocket is in flight, never while
                   its own queue works (``activity: comfyui``), never while the
                   starter's legacy lease (``owner_lease``) is active; releases
                   the lease.
health()           HTTP GET ``upstream + health`` answers below 500.
busy()             why the runtime is working NOW, or None — the ONE answer
                   every consumer asks (restart gate, idle unload, idle stop,
                   governor free): a request or WebSocket through its door,
                   else the runtime's own report — ComfyUI's ``/queue``
                   (running + pending), or a configured ``busy`` probe. A
                   client that polls (POST /prompt, then GET /history) has no
                   request open while its job runs; only the runtime knows.
unload()           the runtime's own free endpoint (ComfyUI ``POST /free``),
                   through the governor's progress-aware wait when one is wired.
vram()             GB its processes hold, by identity (gpu_holders: container /
                   unit / pid — P0), measured each tick.
learned peak       its measured VRAM is recorded per lease (gpu_peaks, K4) under
                   three keys: ``runtime:<name>`` (any use), ``runtime:<name>@start``
                   (what it holds right after it came up, before any load) and
                   ``runtime:<name>#<job>`` (one declared job, see below).
growing booking    the lease STARTS at what the runtime needs to come up:
                   ``start_gb`` (floor) or the learned start footprint + headroom;
                   with neither, ``vram_gb`` (the old fixed booking, until a
                   start was measured). Before a load it GROWS through admission
                   (K1, ``broker.grow``; P5 day/night policy) to the need of the
                   job about to run: a request that names its job (door headers
                   ``X-Okuro-Job`` / ``X-Okuro-Need-GB``) gets max(declared
                   need, that job's learned p95 + headroom); a load that names
                   none gets the old plan, max(``vram_gb``, learned p95 +
                   headroom). Both are capped by the GPU (K7). Idle, it shrinks
                   back to real use (K3). A job whose growth is refused never
                   reaches the runtime (the door answers 503).
lease binding      a running runtime always holds a broker lease
                   ``runtime:<name>``: acquired at start, ADOPTED (no admission:
                   the bytes are on the card) when it was started elsewhere or
                   okuro-gpu restarted, heartbeated, re-tied to a new main pid,
                   booked at real use (grows at once, settles to measured +
                   headroom once idle for ``settle_s``), released when it stops.
                   A request that may load a model (``grow_methods``) first gets
                   the planned VRAM back through the queue (``broker.grow``).
idle policy        ``idle_unload_min`` → unload, ``idle_stop_min`` → stop.
                   Idle = no request/WebSocket through the door and, for
                   ``activity: comfyui``, nothing queued and no recent job.
=================  ==========================================================

**manage**: ``full`` (okuro starts and stops it) · ``adopt`` (started outside
okuro — e.g. a nightly job: leased while it runs, never started by okuro,
stopped only by the idle policy and never while ``owner_lease`` is active) ·
``govern`` (the legacy ``comfyui.governed`` entry: freed by the governor,
listed here, not leased, started or stopped).

Config (``conventions.gpu.runtimes``)::

    - name: comfyui
      backend: docker            # docker | systemd-user (okuro's ComfyUI: okuro-comfyui@<i>)
      target: comfyui            # container / unit name
      compose: {file: /path/docker-compose.yml, service: comfyui}   # optional
      gpu: 0                     # null = no GPU, no lease
      upstream: http://127.0.0.1:13103
      health: /system_stats
      activity: comfyui          # free = POST /free, busy = its /queue
      busy: {path: /busy, key: busy}   # other runtimes: JSON value at key truthy = busy
      vram_gb: 12                # the need of a load that declares no job (regained
                                 # before such a POST; K4: a learned peak + headroom
                                 # above it wins) — and the start booking until a
                                 # start footprint is measured, when start_gb is unset
      start_gb: 4                # optional floor of the start booking (the learned
                                 # start footprint + headroom above it wins)
      load_paths: [/prompt]      # optional: which grow-method requests load
                                 # (default per activity; comfyui: /prompt)
      idle_unload_min: 30
      idle_stop_min: 120
      start_timeout_s: 240
      door: {port: 13003, host: 127.0.0.1}
      manage: full
      owner_lease: {caller: "gaso:tm-*", gpu: 1}    # adopt: the starter's lease

    - name: comfyui-ada
      backend: image             # a NEW container from the image at every start
      image: okuro/comfyui-ada:r3
      upstream: http://172.30.9.10:8188   # its fixed address on okuro-run
      network: okuro-run         # the only network a production runtime joins
      mounts:                    # src[:dst][:ro|rw] or {src, dst, mode}; read-only by default
        - /srv/models
        - /srv/outputs/comfyui:/srv/outputs/comfyui:rw
      gpu: 0
      door: {port: 13004}

``backend: image`` (Architecture v2 D1=A): the container is created per
runtime lease with ``okuro.lease=<that lease>`` and ``--gpus device=<gpu>``
(what the Docker GPU gate inspects at create), behind the cell walls — uid
65532, ``--cap-drop ALL``, ``no-new-privileges``, read-only root, ``/tmp``
a tmpfs, no docker.sock — on ``okuro-run`` (internal: no egress; the door on
the host reaches the fixed address its upstream names).
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.inference.runtimes")

RUNTIME_PREFIX = "runtime:"
#: Learned-peak keys next to ``runtime:<name>``: its start footprint, and one
#: declared job (``runtime:<name>#<job>``).
START_KEY = "@start"
JOB_SEP = "#"
_JOB_KEY_MAX = 120
#: A tracked job ends this long after its runtime was last seen busy.
JOB_IDLE_S = 10.0
FULL, ADOPT, GOVERN = "full", "adopt", "govern"
MANAGE_MODES = (FULL, ADOPT, GOVERN)
DOCKER, SYSTEMD_USER, IMAGE = "docker", "systemd-user", "image"
BACKENDS = (DOCKER, SYSTEMD_USER, IMAGE)
#: Backends whose target is a container name (gpu_holders' identity).
CONTAINER_BACKENDS = (DOCKER, IMAGE)
#: The container name an image runtime gets when its entry names none.
IMAGE_TARGET_PREFIX = "okuro-rt-"
#: Retired 2026-10-02 (P3): okuro's own ComfyUI on a free port, started by the
#: adapter inside okuro-gpu's cgroup (it died with every okuro-gpu restart).
#: It now runs as ``okuro-comfyui@<instance>`` units (comfy_service), a
#: ``systemd-user`` runtime with a door like any other.
OWN_COMFYUI = "own-comfyui"
STOPPED, STARTING, RUNNING, UNHEALTHY, STOPPING, FAILED = (
    "stopped", "starting", "running", "unhealthy", "stopping", "failed")

_COMFY_FREE_BODY = {"unload_models": True, "free_memory": True}
DEFAULT_VRAM_GB = 2.0
DEFAULT_START_TIMEOUT_S = 180.0
#: A start whose process is still alive at ``start_timeout_s`` gets up to this
#: many times that timeout (capped) before okuro gives up on it — and every
#: caller waits that long too (start_budget_s). Measured 2026-11-01: a ComfyUI
#: revision starting cold from the raid was killed at 240 s while still loading,
#: its first two pictures failed, and the restart from scratch took 113 s more.
START_GRACE_FACTOR = 3.0
START_GRACE_MAX_S = 900.0


def start_budget_s(timeout_s) -> float:
    """The longest okuro waits for an ALIVE runtime to turn healthy."""
    t = float(timeout_s or DEFAULT_START_TIMEOUT_S)
    return max(t, min(t * START_GRACE_FACTOR, max(START_GRACE_MAX_S, t)))
#: A runtime with no ``queue_wait_s`` of its own waits PATIENTLY for its lease
#: and its loads (broker ``timeout_s=None``: the deadline follows the blocker's
#: ETA, at most broker.PATIENCE_CAP_S). Kept for configs and callers that name
#: a fixed wait; it is no longer the default.
DEFAULT_QUEUE_WAIT_S = 120.0
DEFAULT_STOP_TIMEOUT_S = 60
LEASE_TTL_S = 300.0
#: A runtime idle this long has its lease booked at measured + headroom.
SETTLE_S = 300.0
HEADROOM_GB = 2.0
_EPS_GB = 0.25
#: What the display's own use moves by between a plan and its admission round
#: (tens of MB a window or a tab): kept off a booking lowered to the card's reach.
DISPLAY_SLACK_GB = 0.25


#: What a caller adds to a door's own bounds: the relay and the answer itself.
_DOOR_RELAY_S = 60.0


def queue_bound_s(spec=None) -> float:
    """The longest ONE GPU-queue wait of this runtime lasts: its configured
    ``queue_wait_s``, else the broker's patience cap (a patient wait's
    deadline never passes ``PATIENCE_CAP_S`` after it queued). ``spec`` = a
    RuntimeSpec or its raw config dict; None = the default."""
    v = spec.get("queue_wait_s") if isinstance(spec, dict) else getattr(spec, "queue_wait_s", None)
    try:
        if v:
            return float(v)
    except (TypeError, ValueError):
        pass
    from okuro.inference.broker import PATIENCE_CAP_S

    return float(PATIENCE_CAP_S)


def door_hold_s(spec=None) -> float:
    """The longest a runtime's door may hold ONE request before it relays it
    or answers 503: the shared start it waits on (Gate.ready's bound:
    ``start budget + one queue wait + 30``) and then this load's own grow (one
    more queue wait), plus :data:`_DOOR_RELAY_S`. One queue wait =
    :func:`queue_bound_s` — the broker's patience cap unless the runtime sets
    ``queue_wait_s``: no caller of a door gives up on a wait the broker still
    considers legitimate. ``spec`` = a RuntimeSpec or its raw config dict;
    None = the defaults.

    A caller of a door waits at least this long: one that gives up sooner
    reads a false "timed out" while the door still forwards its work.
    Measured 2026-10-31: Make's POST /prompt gave up after 30 s, 0.3 s before
    ComfyUI's grow to 43.5 GB was admitted (an idle engine's eviction had
    waited 30 s for its VRAM), and the clip then rendered for no one."""
    def val(key: str, default: float) -> float:
        v = spec.get(key) if isinstance(spec, dict) else getattr(spec, key, None)
        try:
            return float(v) if v else default
        except (TypeError, ValueError):
            return default

    start = start_budget_s(val("start_timeout_s", DEFAULT_START_TIMEOUT_S))
    wait = queue_bound_s(spec)
    return start + 2 * wait + 30.0 + _DOOR_RELAY_S


def bound_to_reach(gb: float, basis: str, reach: Optional[float]) -> tuple[float, str]:
    """A load that offloads anyway (ComfyUI) and is planned above what the
    card can ever admit (``reach``, Broker.reachable_gb: what stays on the
    card — the display, okuro's own services, the driver — taken off) is
    booked at that reach less :data:`DISPLAY_SLACK_GB`: it runs with a little
    more offloaded instead of waiting for room that never comes. A plan
    within reach, or an unknown reach, is unchanged. One rule for the GPU
    owner (Runtime plans) and the card check (abilities.recipe_need)."""
    if reach is None or float(gb) <= float(reach) + 1e-6:
        return gb, basis
    low = max(0.0, round(float(reach) - DISPLAY_SLACK_GB, 1))
    return low, f"{basis}; {low:.1f} GB with what stays on the card"
#: The free bar: at or below this a runtime holds only its CUDA context.
FREE_BAR_GB = 2.0
#: Health is re-checked at most this often on the request fast path.
_HEALTH_FRESH_S = 15.0
_HEALTH_POLL_S = 0.25
#: An okuro-gpu restart waits this long for open WebSockets, then goes anyway
#: (a WebSocket can stay open for as long as a browser tab does).
RESTART_WS_WAIT_S = 600.0
GROW_METHODS = ("POST", "PUT", "PATCH")
#: Which grow-method requests load a model, per ``activity``. ComfyUI loads
#: only on a queued prompt; its other POSTs (/upload/image before a graph,
#: /interrupt, /free, /queue) must never grow the booking — with a small start
#: booking a cancel would otherwise wait in the GPU queue. Empty = every
#: grow-method request is a load (other runtimes, unchanged).
LOAD_PATHS = {"comfyui": ("/prompt", "/api/prompt")}


class RuntimeUnavailable(RuntimeError):
    """The runtime cannot serve now (adopt-only and down, start failed, the
    GPU queue refused it). ``retry_after_s`` is a hint for the door."""

    def __init__(self, message: str, *, retry_after_s: Optional[float] = None,
                 explain: Optional[dict] = None, skipped: bool = False):
        super().__init__(message)
        self.retry_after_s = retry_after_s
        #: P5 — the broker's structured reason (who holds what) when the GPU
        #: queue refused it; ``skipped``: the night rule skipped a background start
        self.explain = explain or {}
        self.skipped = bool(skipped)


class RuntimeStartFailed(RuntimeUnavailable):
    """The runtime could not be STARTED — not "no GPU room". ``kind``
    ``start_failed`` (this start failed: it exited, never got healthy, the
    backend refused) or ``backing_off`` (earlier starts failed, or a file it
    needs is missing: refused before any lease). ``cause`` is the start
    guard's class; ``retry_after_s`` its remaining backoff (the door's
    Retry-After)."""

    def __init__(self, message: str, *, kind: str = "start_failed",
                 cause: Optional[str] = None, retry_after_s: Optional[float] = None, **kw):
        super().__init__(message, retry_after_s=retry_after_s, **kw)
        self.kind = kind
        self.cause = cause


def _unavailable(message: str, exc) -> RuntimeUnavailable:
    """A broker refusal as a RuntimeUnavailable that keeps its reason (P5)."""
    from okuro.inference.broker import BrokerSkipped

    queue = getattr(exc, "queue", None) or {}
    skipped = isinstance(exc, BrokerSkipped)
    return RuntimeUnavailable(str(exc) if skipped else message,
                              retry_after_s=None if skipped else 60,
                              explain=queue.get("explain"), skipped=skipped)


def _start_units(units, unit: Optional[str]):
    """The units a start is made for: a door's live set of waiting units
    (``units`` callable / iterable) plus the load's own ``unit`` — None when
    neither is known (the start is asked for nobody in particular)."""
    if units is None and not unit:
        return None
    if not callable(units):
        fixed = {str(u) for u in (units or ()) if u} | ({str(unit)} if unit else set())
        return tuple(sorted(fixed))

    def now() -> set:
        return {str(u) for u in (units() or ()) if u} | ({str(unit)} if unit else set())

    return now


def job_key(job) -> str:
    """A declared job's name as a learned-peak key ('' = none declared)."""
    key = " ".join(str(job or "").split())[:_JOB_KEY_MAX]
    return key.replace(JOB_SEP, "_")


# ---- config -------------------------------------------------------------------

@dataclass
class RuntimeSpec:
    name: str
    backend: str
    target: str = ""
    gpu: Optional[int] = None
    upstream: str = ""
    health: str = "/"
    free: Optional[dict] = None
    activity: Optional[str] = None
    vram_gb: float = DEFAULT_VRAM_GB
    #: floor of the START booking (None: learned start footprint, else vram_gb)
    start_gb: Optional[float] = None
    idle_unload_min: float = 0.0
    idle_stop_min: float = 0.0
    start_timeout_s: float = DEFAULT_START_TIMEOUT_S
    #: None = patient (the broker's ETA deadline); a number = that fixed wait
    queue_wait_s: Optional[float] = None
    stop_timeout_s: int = DEFAULT_STOP_TIMEOUT_S
    door: Optional[dict] = None
    manage: str = FULL
    owner_lease: Optional[dict] = None
    compose: Optional[dict] = None
    restart_on_stuck_free: bool = False
    grow_methods: tuple = GROW_METHODS
    #: path prefixes of the grow-method requests that load (empty: all of them)
    load_paths: tuple = ()
    #: ``{"url": ..., "key": ...}`` — the runtime's own busy report (GET; the
    #: JSON value at ``key`` truthy = working). ComfyUI needs none (its /queue).
    busy: Optional[dict] = None
    #: backend ``image``: the image, its mounts ({src, dst, mode}) and network
    #: ({name, ip} — ip is the upstream's host on okuro-run)
    image: str = ""
    mounts: tuple = ()
    network: Optional[dict] = None
    source: str = "gpu.runtimes"
    extra: dict = field(default_factory=dict)

    @property
    def model_id(self) -> str:
        return f"{RUNTIME_PREFIX}{self.name}"

    def is_load(self, method: str, path: Optional[str] = None) -> bool:
        """Does this request load a model (its booking grows first)? A
        grow method on a ``load_paths`` path; ``path`` None = unknown: a load."""
        if method.upper() not in self.grow_methods:
            return False
        if not self.load_paths or path is None:
            return True
        p = "/" + str(path).split("?", 1)[0].lstrip("/")
        return any(p == lp or p.startswith(lp.rstrip("/") + "/") for lp in self.load_paths)

    def upstream_addr(self) -> tuple[str, int]:
        u = urlparse(self.upstream)
        return (u.hostname or "127.0.0.1", int(u.port or (443 if u.scheme == "https" else 80)))

    def door_addr(self) -> Optional[tuple[str, int]]:
        if not self.door or not self.door.get("port"):
            return None
        return (str(self.door.get("host") or "127.0.0.1"), int(self.door["port"]))


def _free_call(raw, upstream: str, activity: Optional[str]) -> Optional[dict]:
    if isinstance(raw, dict):
        url = raw.get("url") or (f"{upstream.rstrip('/')}/{str(raw.get('path') or '').lstrip('/')}"
                                 if raw.get("path") else "")
        if not url:
            return None
        return {"method": str(raw.get("method") or "POST").upper(), "url": url,
                "body": raw.get("body")}
    if raw is None and activity == "comfyui" and upstream:
        return {"method": "POST", "url": f"{upstream.rstrip('/')}/free",
                "body": dict(_COMFY_FREE_BODY)}
    return None


def _busy_probe(raw, upstream: str, name: str) -> Optional[dict]:
    if raw is None:
        return None
    if not isinstance(raw, dict) or not (raw.get("url") or raw.get("path")):
        raise ValueError(f"{name}: busy needs a url or a path")
    url = raw.get("url") or f"{upstream.rstrip('/')}/{str(raw['path']).lstrip('/')}"
    return {"url": str(url), "key": str(raw.get("key") or "busy")}


#: The keys a runtime entry may carry (anything else lands in ``extra``).
SPEC_KEYS = frozenset({
    "name", "backend", "target", "gpu", "upstream", "health", "free", "activity", "vram_gb",
    "start_gb", "idle_unload_min", "idle_stop_min", "start_timeout_s", "queue_wait_s",
    "stop_timeout_s", "door", "manage", "owner_lease", "compose", "restart_on_stuck_free",
    "grow_methods", "load_paths", "busy", "image", "mounts", "network"})
#: Keys only ``backend: image`` takes.
IMAGE_KEYS = frozenset({"image", "mounts", "network"})


def _mount(raw, name: str) -> dict:
    """``src[:dst][:ro|rw]`` or ``{src, dst?, mode?}`` → ``{src, dst, mode}``
    (dst defaults to src: the same absolute path inside; mode to ``ro``)."""
    if isinstance(raw, str):
        parts = raw.split(":")
        mode = parts.pop() if len(parts) > 1 and parts[-1] in ("ro", "rw") else "ro"
        if len(parts) > 2:
            raise ValueError(f"{name}: mount {raw!r} is not src[:dst][:ro|rw]")
        raw = {"src": parts[0], "dst": parts[1] if len(parts) == 2 else parts[0], "mode": mode}
    if not isinstance(raw, dict) or not raw.get("src"):
        raise ValueError(f"{name}: a mount needs a src")
    src = os.path.normpath(str(raw["src"]))
    dst = os.path.normpath(str(raw.get("dst") or src))
    mode = str(raw.get("mode") or "ro").lower()
    if mode not in ("ro", "rw"):
        raise ValueError(f"{name}: mount mode must be ro or rw, not {mode!r}")
    for p in (src, dst):
        if not os.path.isabs(p) or "," in p or ":" in p:
            raise ValueError(f"{name}: mount path {p!r} must be absolute (no ':' or ',')")
    from okuro.inference.cell import credential_refusal, mount_refusal

    # the sweep is cached for 10 min: this runs on every config parse; the
    # container create sweeps again, fresh (ImageRunBackend.start)
    why = mount_refusal(src) or credential_refusal(src, cache_s=600.0)
    if why:
        raise ValueError(f"{name}: {why}")
    return {"src": src, "dst": dst, "mode": mode}


def _image_fields(raw: dict, name: str, upstream: str) -> dict:
    """image / mounts / network of a ``backend: image`` entry, checked."""
    from okuro.inference.cell_net import RUN_NET, run_ip

    image = str(raw.get("image") or "").strip()
    if not image or any(c.isspace() for c in image) or image.startswith("-"):
        raise ValueError(f"{name}: backend image needs an image (a tag or digest)")
    mounts = raw.get("mounts") or []
    if not isinstance(mounts, (list, tuple)):
        raise ValueError(f"{name}: mounts is a list")
    net = raw.get("network") or RUN_NET
    net_name = str(net.get("name") or RUN_NET) if isinstance(net, dict) else str(net)
    if net_name != RUN_NET:
        raise ValueError(f"{name}: a production runtime joins {RUN_NET} only (no egress, the "
                         f"door reaches it) — not {net_name!r}")
    host = urlparse(upstream).hostname or ""
    try:
        ip = str(run_ip(host))
    except ValueError as exc:
        raise ValueError(f"{name}: upstream host must be its fixed address on {RUN_NET}: {exc}") from exc
    if isinstance(net, dict) and net.get("ip") and str(net["ip"]) != ip:
        raise ValueError(f"{name}: network.ip {net['ip']} is not the upstream host {ip}")
    return {"image": image, "mounts": tuple(_mount(m, name) for m in mounts),
            "network": {"name": RUN_NET, "ip": ip}}


def parse_spec(raw: dict, *, source: str = "gpu.runtimes") -> RuntimeSpec:
    """One config entry → :class:`RuntimeSpec`. Raises ValueError on a bad entry."""
    if not isinstance(raw, dict):
        raise ValueError("a runtime entry is a mapping")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("a runtime needs a name")
    backend = str(raw.get("backend") or "").strip().lower()
    if backend == OWN_COMFYUI:
        raise ValueError(f"{name}: backend own-comfyui is retired — run okuro's ComfyUI as "
                         f"backend: systemd-user, target: okuro-comfyui@<instance> "
                         f"(okuro comfy unit / okuro comfy instance)")
    if backend not in BACKENDS:
        raise ValueError(f"{name}: backend must be one of {', '.join(BACKENDS)}")
    target = str(raw.get("target") or "").strip()
    if backend == IMAGE and not target:
        target = IMAGE_TARGET_PREFIX + name
    if not target:
        raise ValueError(f"{name}: a {backend} runtime needs a target (container / unit)")
    if backend != IMAGE and any(raw.get(k) for k in IMAGE_KEYS):
        raise ValueError(f"{name}: {', '.join(sorted(k for k in IMAGE_KEYS if raw.get(k)))} "
                         f"belong to backend: image")
    if backend == SYSTEMD_USER and not target.endswith(".service"):
        target += ".service"
    manage = str(raw.get("manage") or FULL).strip().lower()
    if manage not in MANAGE_MODES:
        raise ValueError(f"{name}: manage must be one of {', '.join(MANAGE_MODES)}")
    upstream = str(raw.get("upstream") or "").strip().rstrip("/")
    if not upstream:
        raise ValueError(f"{name}: upstream (the runtime's own URL) is required")
    if upstream and urlparse(upstream).scheme not in ("http", "https"):
        raise ValueError(f"{name}: upstream must be an http(s) URL")
    door = raw.get("door")
    if door is not None:
        if not isinstance(door, dict) or not door.get("port"):
            raise ValueError(f"{name}: door needs a port")
        u = urlparse(upstream)
        dh = str(door.get("host") or "127.0.0.1")
        if int(door["port"]) == int(u.port or 80) and dh in ("0.0.0.0", u.hostname or ""):
            raise ValueError(f"{name}: the door port and the upstream port are the same")
    gpu = raw.get("gpu")
    activity = (str(raw["activity"]).strip().lower() if raw.get("activity") else None)
    owner = raw.get("owner_lease")
    if owner is not None and not (isinstance(owner, dict) and (owner.get("caller") or owner.get("model"))):
        raise ValueError(f"{name}: owner_lease needs a caller or model glob")
    compose = raw.get("compose")
    if compose is not None and not (isinstance(compose, dict) and compose.get("file")
                                    and compose.get("service")):
        raise ValueError(f"{name}: compose needs file and service")
    image = _image_fields(raw, name, upstream) if backend == IMAGE else {}
    if image and compose is not None:
        raise ValueError(f"{name}: backend image creates its container itself (no compose)")
    known = SPEC_KEYS
    return RuntimeSpec(
        name=name, backend=backend, target=target,
        gpu=None if gpu is None or gpu == "" else int(gpu),
        upstream=upstream, health="/" + str(raw.get("health") or "/").lstrip("/"),
        free=_free_call(raw.get("free"), upstream, activity), activity=activity,
        vram_gb=float(raw.get("vram_gb", DEFAULT_VRAM_GB) or 0.0),
        start_gb=(None if raw.get("start_gb") in (None, "") else float(raw["start_gb"])),
        idle_unload_min=float(raw.get("idle_unload_min") or 0.0),
        idle_stop_min=float(raw.get("idle_stop_min") or 0.0),
        start_timeout_s=float(raw.get("start_timeout_s") or DEFAULT_START_TIMEOUT_S),
        queue_wait_s=float(raw["queue_wait_s"]) if raw.get("queue_wait_s") else None,
        stop_timeout_s=int(raw.get("stop_timeout_s") or DEFAULT_STOP_TIMEOUT_S),
        door=dict(door) if door else None, manage=manage,
        owner_lease=dict(owner) if owner else None, compose=dict(compose) if compose else None,
        restart_on_stuck_free=bool(raw.get("restart_on_stuck_free", False)),
        grow_methods=tuple(str(m).upper() for m in (raw.get("grow_methods") or GROW_METHODS)),
        load_paths=tuple("/" + str(x).strip().lstrip("/") for x in
                         (raw.get("load_paths") or LOAD_PATHS.get(activity or "", ()))),
        busy=_busy_probe(raw.get("busy"), upstream, name),
        **image,
        source=source, extra={k: v for k, v in raw.items() if k not in known})


def _legacy_governed(conv: Optional[dict]) -> Optional[RuntimeSpec]:
    """``comfyui.governed`` as a ``govern`` runtime (listed, freed by the
    governor as before — not leased, started or stopped)."""
    from okuro.inference.gpu_governor import governed_comfyui

    comfy = governed_comfyui(conv)
    if not comfy or not (comfy.get("container") or comfy.get("unit")):
        return None
    backend = DOCKER if comfy.get("container") else SYSTEMD_USER
    return RuntimeSpec(
        name=str(comfy.get("name") or "comfyui"), backend=backend,
        target=str(comfy.get("container") or comfy.get("unit")),
        gpu=None if comfy.get("gpu") is None else int(comfy["gpu"]), upstream=comfy["endpoint"],
        health="/system_stats", free=_free_call(None, comfy["endpoint"], "comfyui"),
        activity="comfyui", idle_unload_min=float(comfy.get("idle_unload_min", 30) or 0),
        manage=GOVERN, restart_on_stuck_free=bool(comfy.get("restart_on_stuck_free", False)),
        source="comfyui.governed")


def runtimes_config(conv: Optional[dict] = None, *, errors: Optional[list] = None) -> list[RuntimeSpec]:
    """Every runtime this install manages: ``gpu.runtimes`` plus the legacy
    ``comfyui.governed`` entry unless a runtime already names its container /
    unit (then the runtime entry wins). A bad entry is skipped and reported in
    ``errors``, never fatal."""
    from okuro.inference.gpu_governor import _conv

    out: list[RuntimeSpec] = []
    seen: set[str] = set()
    for raw in _conv("gpu.runtimes", [], conv) or []:
        try:
            spec = parse_spec(raw)
        except (ValueError, TypeError) as exc:
            log.warning("gpu.runtimes entry skipped: %s", exc)
            if errors is not None:
                errors.append(str(exc))
            continue
        if spec.name in seen:
            msg = f"{spec.name}: duplicate runtime name — later entry skipped"
            log.warning(msg)
            if errors is not None:
                errors.append(msg)
            continue
        seen.add(spec.name)
        out.append(spec)
    legacy = _legacy_governed(conv)
    if legacy and not any(s.name == legacy.name or (s.target and s.target == legacy.target)
                          for s in out):
        out.append(legacy)
    return out


def spec_tenant(spec: RuntimeSpec) -> Optional[dict]:
    """The runtime as a governor tenant (identity match + free call), so
    eviction for a waiting lease, holder naming and the stuck-free restart keep
    working. None for a runtime without an identity."""
    if not spec.target:
        return None
    match = ({"container": spec.target} if spec.backend in CONTAINER_BACKENDS
             else {"unit": spec.target})
    return {
        "name": spec.name, "match": match, "gpu": spec.gpu, "endpoint": spec.upstream,
        "free": spec.free, "idle_unload_min": spec.idle_unload_min,
        "activity": spec.activity,
        "restart_on_stuck_free": spec.restart_on_stuck_free,
        # an image runtime is never restarted in place: its lease label is
        # fixed at create, so a new lease means a new container
        "restart": {"container": spec.target} if spec.backend == DOCKER else None,
        # managed by the runtime manager: the governor's own idle unload skips
        # it (the manager's idle clock also sees the door's traffic)
        "runtime": spec.name if spec.manage != GOVERN else None,
    }


# ---- backends -------------------------------------------------------------------

def _run(argv: list[str], timeout: float = 120.0) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, f"{argv[0]} not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(argv[:3])} timed out after {timeout:.0f}s"
    except (subprocess.SubprocessError, OSError) as exc:
        return 126, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


class DockerBackend:
    """A container by name (compose-created ones included). ``docker start`` /
    ``docker stop -t N``; a missing container is created from ``compose``
    (``docker compose -f F up --no-start S``) when configured."""

    kind = DOCKER
    leases_itself = False

    def __init__(self, spec: RuntimeSpec, run: Callable = _run):
        self.spec = spec
        self._run = run

    def _inspect(self) -> Optional[dict]:
        rc, out = self._run(["docker", "inspect", "-f",
                             "{{.State.Running}} {{.State.Pid}} {{.State.Status}}", self.spec.target],
                            timeout=20)
        if rc != 0:
            return None
        parts = out.split()
        if len(parts) < 3:
            return None
        return {"running": parts[0] == "true", "pid": int(parts[1] or 0), "status": parts[2]}

    def running(self) -> bool:
        st = self._inspect()
        return bool(st and st["running"])

    def main_pid(self) -> Optional[int]:
        st = self._inspect()
        return st["pid"] if st and st["running"] and st["pid"] > 0 else None

    def cap_memory(self) -> Optional[str]:
        """Give the container the GPU-runtime RAM budget's per-container cap
        before it starts (runtime_slice.container_memory: a container cannot
        join okuro-runtimes.slice — the root docker daemon creates its cgroup
        under the system manager). Only LOWERS a limit: an unlimited container
        or one above the budget gets ``docker update --memory B --memory-swap
        B`` (no swap); a smaller limit of its own is kept. Best effort: a cap
        that cannot be set never blocks the start. Returns the cap set."""
        from okuro.inference.cell_net import size_bytes
        from okuro.inference.runtime_slice import container_memory

        cap = container_memory()
        if cap is None:
            return None
        rc, out = self._run(["docker", "inspect", "-f", "{{.HostConfig.Memory}}",
                             self.spec.target], timeout=20)
        try:
            have = int(out.strip() or 0) if rc == 0 else 0
        except ValueError:
            have = 0
        if 0 < have <= size_bytes(cap):
            return None
        rc, out = self._run(["docker", "update", "--memory", cap, "--memory-swap", cap,
                             self.spec.target], timeout=30)
        if rc != 0:
            log.warning("%s: RAM cap %s not set (rc %s): %s", self.spec.target, cap, rc, out[:200])
            return None
        log.info("%s: RAM capped at %s (the GPU-runtime budget)", self.spec.target, cap)
        return cap

    def start(self) -> None:
        if self._inspect() is None:
            c = self.spec.compose
            if not c:
                raise RuntimeUnavailable(f"container {self.spec.target} does not exist and no "
                                         f"compose file is configured to create it")
            rc, out = self._run(["docker", "compose", "-f", str(c["file"]), "up", "--no-start",
                                 str(c["service"])], timeout=300)
            if rc != 0:
                raise RuntimeUnavailable(f"compose create failed (rc {rc}): {out[:300]}")
        try:
            self.cap_memory()
        except Exception as exc:  # noqa: BLE001 — the budget never blocks a start
            log.warning("%s: RAM cap not set: %s", self.spec.target, exc)
        rc, out = self._run(["docker", "start", self.spec.target], timeout=120)
        if rc != 0:
            raise RuntimeUnavailable(f"docker start failed (rc {rc}): {out[:300]}")

    def stop(self) -> None:
        rc, out = self._run(["docker", "stop", "-t", str(self.spec.stop_timeout_s), self.spec.target],
                            timeout=self.spec.stop_timeout_s + 60)
        if rc != 0 and self.running():
            raise RuntimeUnavailable(f"docker stop failed (rc {rc}): {out[:300]}")


class SystemdUserBackend:
    """A ``systemd --user`` unit: start / stop / is-active, MainPID."""

    kind = SYSTEMD_USER
    leases_itself = False

    def __init__(self, spec: RuntimeSpec, run: Callable = _run,
                 place: Optional[Callable[[str], dict]] = None):
        self.spec = spec
        self._run = run
        #: puts the unit into the shared GPU-runtime RAM budget before a start
        #: (inference/runtime_slice.place); None = no placement (direct use)
        self._place = place

    def running(self) -> bool:
        rc, _ = self._run(["systemctl", "--user", "is-active", "--quiet", self.spec.target], timeout=20)
        return rc == 0

    def main_pid(self) -> Optional[int]:
        rc, out = self._run(["systemctl", "--user", "show", "-p", "MainPID", "--value",
                             self.spec.target], timeout=20)
        try:
            pid = int(out.strip() or 0) if rc == 0 else 0
        except ValueError:
            pid = 0
        return pid or None

    def place(self) -> Optional[dict]:
        """Put the unit into the shared GPU-runtime RAM budget (a drop-in, so
        EVERY later start lands there, whoever starts it). Best effort: a
        runtime that cannot be placed still starts and says so loudly — a
        missing budget must not stop production. None = no placement."""
        if self._place is None:
            return None
        try:
            return self._place(self.spec.target)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: not placed in the GPU-runtime RAM budget: %s",
                        self.spec.target, exc)
            return None

    def start(self) -> None:
        self.place()
        rc, out = self._run(["systemctl", "--user", "start", self.spec.target],
                            timeout=self.spec.start_timeout_s + 30)
        if rc != 0:
            raise RuntimeUnavailable(f"systemctl start failed (rc {rc}): {out[:300]}")

    def stop(self) -> None:
        rc, out = self._run(["systemctl", "--user", "stop", self.spec.target],
                            timeout=self.spec.stop_timeout_s + 60)
        if rc != 0:
            raise RuntimeUnavailable(f"systemctl stop failed (rc {rc}): {out[:300]}")


class ImageRunBackend(DockerBackend):
    """A container created from ``spec.image`` at every start (Architecture
    v2 D1=A): ``docker rm -f`` any leftover, then ``docker run -d`` with the
    lease the runtime manager just
    acquired as ``okuro.lease`` and ``--gpus device=<gpu>`` — the Docker GPU
    gate inspects creates only, so a fresh create per lease is what makes the
    label true. Behind the cell walls (:func:`okuro.inference.cell.wall_args`)
    on ``okuro-run`` at the fixed address its upstream names."""

    kind = IMAGE
    leases_itself = False
    #: the runtime manager hands over the lease before :meth:`start`
    labels_lease = True

    #: log lines kept from a container at its stop (it is removed right after)
    LOG_TAIL = 200

    def __init__(self, spec: RuntimeSpec, run: Callable = _run):
        super().__init__(spec, run)
        self.lease_id: Optional[str] = None
        self.last_logs: Optional[str] = None

    @staticmethod
    def memory() -> str:
        """The container's memory wall: the cell wall for a GPU container,
        lowered to the GPU-runtime RAM budget's per-container cap
        (runtime_slice.container_memory) when that is smaller. With
        ``--memory-swap`` equal to it (wall_args), no swap."""
        from okuro.inference.cell import memory_wall
        from okuro.inference.cell_net import size_bytes
        from okuro.inference.runtime_slice import container_memory

        wall = memory_wall("gpu")
        cap = container_memory()
        try:
            return cap if cap and size_bytes(cap) < size_bytes(wall) else wall
        except ValueError:
            return wall

    def run_argv(self, lease_id: Optional[str] = None) -> list[str]:
        from okuro.inference.cell import TMP_SIZE, wall_args
        from okuro.inference.lease_client import LABEL

        s = self.spec
        argv = ["docker", "run", "-d", "--name", s.target, "--label", f"okuro.runtime={s.name}"]
        if s.gpu is not None:
            if lease_id:
                argv += ["--label", f"{LABEL}={lease_id}"]
            argv += ["--gpus", f"device={int(s.gpu)}"]
        net = s.network or {}
        argv += ["--network", str(net.get("name")), "--ip", str(net.get("ip"))]
        argv += wall_args(memory=self.memory(), tmp_size=TMP_SIZE["runtime"])
        for m in s.mounts:
            argv += ["-v", f"{m['src']}:{m['dst']}:{m['mode']}"]
        return argv + [s.image]

    def start(self) -> None:
        if self.spec.gpu is not None and not self.lease_id:
            raise RuntimeUnavailable(f"{self.spec.name}: no lease to label the container with — "
                                     f"the Docker GPU gate refuses a GPU container without one")
        from okuro.inference.cell import credential_refusal

        for m in self.spec.mounts:
            why = credential_refusal(m["src"])      # fresh: a file may have appeared since the parse
            if why:
                raise RuntimeUnavailable(f"{self.spec.name}: mount refused — {why}")
        self._run(["docker", "rm", "-f", self.spec.target], timeout=60)   # absent: fine
        rc, out = self._run(self.run_argv(self.lease_id), timeout=self.spec.start_timeout_s + 60)
        if rc != 0:
            raise RuntimeUnavailable(f"docker run failed (rc {rc}): {out[:300]}")

    def stop(self) -> None:
        """``docker stop``, keep its last log lines (the runtime log), then
        ``docker rm``: a stopped container still carries ``--gpus`` and its
        old lease label, and the GPU gate inspects creates only — a
        ``docker start`` of it would get the GPU without a lease (review F5)."""
        super().stop()
        rc, out = self._run(["docker", "logs", "--tail", str(self.LOG_TAIL), self.spec.target],
                            timeout=30)
        if rc == 0 and out:
            self.last_logs = out
            log.info("runtime %s: last %d log lines of %s:\n%s", self.spec.name, self.LOG_TAIL,
                     self.spec.target, out)
        rc, out = self._run(["docker", "rm", "-f", self.spec.target], timeout=60)
        if rc != 0 and "No such container" not in out:
            raise RuntimeUnavailable(f"docker rm failed (rc {rc}): {out[:300]}")
        self.lease_id = None


def make_backend(spec: RuntimeSpec, broker=None):
    if spec.backend == DOCKER:
        return DockerBackend(spec)
    if spec.backend == IMAGE:
        return ImageRunBackend(spec)
    from okuro.inference.runtime_slice import place

    return SystemdUserBackend(spec, place=place)


def _http_status(url: str, timeout: float = 2.0) -> int:
    """HTTP status of a GET, 0 when nothing answers."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            return int(r.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError, ValueError):
        return 0


# ---- one runtime ----------------------------------------------------------------

class Runtime:
    def __init__(self, spec: RuntimeSpec, *, broker=None, backend=None, governor=None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 http_status: Callable[[str], int] = _http_status,
                 settle_s: float = SETTLE_S, headroom_gb: float = HEADROOM_GB,
                 http_json: Optional[Callable] = None, peaks=None,
                 on_started: Optional[Callable[["Runtime"], None]] = None,
                 breaker=None, preflight: Optional[Callable[["RuntimeSpec"], Optional[str]]] = None):
        self.spec = spec
        #: the start guard (inference/start_guard): the shared persisted
        #: start-failure memory and the pre-lease preflight; injectable
        self._breaker = breaker
        self._preflight = preflight
        #: told once an okuro start is healthy; it only hands work to another
        #: thread (no lock, no I/O, no waiting) — e.g. comfy_snapshot.notify.
        #: A hand-off that raises is only counted (``status``), never logged
        #: under the runtime lock and never felt by the start.
        self.on_started = on_started
        self.on_started_failures = 0
        self.broker = broker
        self.backend = backend or make_backend(spec, broker)
        self.governor = governor
        self._clock = clock
        self._sleep = sleep
        self._http_status = http_status
        self._http_json = http_json
        #: K4 — learned VRAM peaks (gpu_peaks.PeakBook); None = configured only
        self.peaks = peaks
        self._learned: Optional[dict] = None
        #: learned start footprint (``runtime:<name>@start``) and declared
        #: jobs' learned peaks (``runtime:<name>#<job>``), read off the request path
        self._learned_start: Optional[dict] = None
        self._job_learned: dict[str, Optional[dict]] = {}
        #: the declared job working now: {key, sample, since, seen, clean}
        self._job: Optional[dict] = None
        self._last_job: Optional[str] = None
        #: who sent the last loads through the door (door_caller): the GPU page
        #: names work that came in without an okuro job label by its sender
        self._callers: deque = deque(maxlen=8)
        #: True from an okuro start until its first load: what it holds then
        #: is its start footprint
        self._start_window = False
        self.settle_s = float(settle_s)
        self.headroom_gb = float(headroom_gb)
        self.lock = threading.RLock()
        #: one start at a time; held across a start's lease WAIT, which
        #: rt.lock never is — only another start ever takes it
        self._start_gate = threading.Lock()
        self.state = STOPPED
        self.lease_id: Optional[str] = None
        self.booked_gb: Optional[float] = None
        self.measured_gb: Optional[float] = None
        #: its processes on the card, ``{gpu: [pid]}`` — from the last holder
        #: read; what the card's compute measurement is summed over
        self._pids: dict[int, list[int]] = {}
        self.started_by: Optional[str] = None
        self.started_at: Optional[float] = None
        self.last_active = clock()
        self.last_error: Optional[str] = None
        self.unloaded = False
        self.owner: Optional[str] = None
        self.in_flight = 0
        #: of those, the requests still WAITING at the door (its start, its
        #: job's admission): counted for stops, never "work" for busy() —
        #: else a load waiting behind a head waiter keeps this runtime's cache
        #: from being freed for that head (review LB-2)
        self.admitting = 0
        self.ws_open = 0
        self.requests = 0
        self.last_start_s: Optional[float] = None
        self._healthy_at = 0.0
        self._holder_pid: Optional[int] = None
        #: the open job of a caller that names no work (R4: one at a time)
        self._anon_work: Optional[str] = None
        #: since when its ComfyUI queue proves it runs nothing (end_idle_works)
        self.idle_since: Optional[float] = None
        #: K7 — the config asks for more than the GPU can book (RuntimeManager)
        self.config_warning: Optional[str] = None
        #: idle stop / unload on their own thread (False: inline, for tests)
        self.background = False
        self._bg: Optional[threading.Thread] = None
        #: slotline step 3b (R10): its okuro_cap node's last acknowledged
        #: PyTorch cap (inference/comfy_cap) — used only with the switch on
        from okuro.inference.comfy_cap import CapState

        self.cap = CapState()
        #: ``(method, url, body) -> (status, json)`` for the node; None = HTTP
        self.cap_http: Optional[Callable] = None
        #: switch OFF: this owner process already made sure no cap is left
        #: on it (only a switched-on owner ever sets one — review B2)
        self._cap_checked = False

    # -- door counters (called from the event loop) -----------------------------
    def touch(self) -> None:
        self.last_active = self._clock()

    def request_begin(self) -> None:
        self.in_flight += 1
        self.requests += 1
        self.touch()

    def request_end(self) -> None:
        self.in_flight = max(0, self.in_flight - 1)
        self.touch()

    def admit_wait_begin(self) -> None:
        self.admitting += 1

    def admit_wait_end(self) -> None:
        self.admitting = max(0, self.admitting - 1)

    def note_load_caller(self, caller: dict, *, at: Optional[float] = None) -> None:
        """A load's sender, as the door found it: its systemd unit, and the
        okuro background job or task it belongs to when it has one."""
        keep = {k: caller[k] for k in ("job", "task", "unit", "program", "pid") if caller.get(k)}
        # NO runtime lock: the door calls this on okuro-gpu's event loop, and a
        # start or growth holds that lock while it waits in the GPU queue (up to
        # PATIENCE_CAP_S). Measured 2026-11-16: the whole GPU owner (status,
        # doors, gateway) froze for minutes behind one waiting load. A bounded
        # deque's append is atomic; its one reader copies it without a lock.
        self._callers.append({"at": float(at if at is not None else time.time()), **keep})

    def ws_begin(self) -> None:
        self.ws_open += 1
        self.touch()

    def ws_end(self) -> None:
        self.ws_open = max(0, self.ws_open - 1)
        self.touch()

    # -- probes --------------------------------------------------------------------
    @property
    def upstream(self) -> str:
        return self.spec.upstream

    def health(self) -> bool:
        base = self.upstream
        if not base:
            return False
        status = self._http_status(base + self.spec.health)
        ok = 0 < status < 500
        if ok:
            self._healthy_at = self._clock()
        return ok

    def _own_rows(self, holders: dict):
        """``(gpu, row)`` for every holder row that is this runtime's (by
        identity, P0: its container or its unit, on its GPU)."""
        for gpu, rows in (holders or {}).items():
            if self.spec.gpu is not None and int(gpu) != int(self.spec.gpu):
                continue
            for r in rows or []:
                if (self.spec.backend in CONTAINER_BACKENDS and r.get("container") == self.spec.target) or \
                        (self.spec.backend == SYSTEMD_USER and r.get("unit") == self.spec.target):
                    yield int(gpu), r

    def vram(self, holders: dict) -> float:
        """GB this runtime's processes hold (holder rows by identity, P0)."""
        return round(sum(float(r.get("used_mb") or 0) / 1024 for _, r in self._own_rows(holders)), 3)

    def card_busy(self) -> Optional[str]:
        """Why the CARD says this runtime is working — its processes compute
        ≥ ``gpu_holders.BUSY_SM_PCT`` — or None. The door counters, the queue
        and the busy probe only see work that came through okuro; a client on
        the upstream port or a job the runtime runs by itself is seen here
        only. None when no card reader is wired (only the GPU owner wires
        one) or nothing of it was measured."""
        read = getattr(self.governor, "card_load", None)
        if read is None or not self._pids:
            return None
        from okuro.inference.gpu_holders import card_reason, load_of

        try:
            return card_reason(load_of(self._pids, read()))
        except Exception:  # noqa: BLE001 — no reading: the other signals decide
            log.debug("runtime %s: card load not read", self.spec.name, exc_info=True)
            return None

    def owner_lease(self, leases: Optional[list] = None):
        """The starter's own (legacy) lease that is active now, or None."""
        rule = self.spec.owner_lease
        if not rule or self.broker is None:
            return None
        for ln in (self.broker.active_leases() if leases is None else leases):
            if rule.get("gpu") is not None and int(ln.gpu_index) != int(rule["gpu"]):
                continue
            if rule.get("caller") and not fnmatch.fnmatchcase(str(ln.caller), str(rule["caller"])):
                continue
            if rule.get("model") and not fnmatch.fnmatchcase(str(ln.model_id), str(rule["model"])):
                continue
            return ln
        return None

    def _tenant(self) -> Optional[dict]:
        return spec_tenant(self.spec)

    def queue_idle(self) -> Optional[bool]:
        """ComfyUI-style runtimes: True = nothing running or queued."""
        if self.spec.activity != "comfyui" or self.governor is None:
            return True
        t = self._tenant() or {"name": self.spec.name, "endpoint": self.upstream}
        return self.governor._queue_idle(t)

    def _probe_busy(self) -> Optional[str]:
        """The configured ``busy`` probe: the JSON value at its key, when
        truthy. Unreadable = no answer (None), like an unreadable /queue."""
        probe = self.spec.busy
        if not probe:
            return None
        http = self._http_json
        if http is None:
            from okuro.inference.gpu_governor import _http as http
        status, data = http("GET", probe["url"])
        if status != 200:
            return None
        val = data
        for part in str(probe["key"]).split("."):
            val = val.get(part) if isinstance(val, dict) else None
        return f"it reports {probe['key']}={val}" if val else None

    def busy_reasons(self, *, websockets: bool = True, card: bool = True) -> list[str]:
        """Every reason the runtime is working now (empty = idle). The door's
        own counters first (no I/O), then the runtime's report, then — when
        nothing else says so — the card's own measurement (``card=False``:
        the GPU owner's restart gate, which closes doors, never processes)."""
        out = []
        working = max(0, self.in_flight - self.admitting)
        if working:
            out.append(f"{working} request(s) in flight through its door")
        if websockets and self.ws_open:
            out.append(f"{self.ws_open} WebSocket(s) open through its door")
        if out:
            return out
        if self.queue_idle() is False:
            out.append("its queue is working")
        probe = self._probe_busy()
        if probe:
            out.append(probe)
        if card and not out:
            why = self.card_busy()
            if why:
                out.append(why)
        return out

    def busy(self, *, websockets: bool = True) -> Optional[str]:
        """Why this runtime is working now, or None. The one busy answer for
        the restart gate, the idle unload/stop and the governor's free."""
        reasons = self.busy_reasons(websockets=websockets)
        return reasons[0] if reasons else None

    def _wants_lease(self) -> bool:
        return (self.spec.gpu is not None and self.broker is not None
                and not self.backend.leases_itself and self.spec.manage != GOVERN)

    # -- lifecycle -----------------------------------------------------------------
    def fast_ready(self, method: str = "GET", *, job: Optional[str] = None,
                   need_gb: Optional[float] = None, work: Optional[str] = None) -> bool:
        """True when a request can go straight through (no lock, no GPU
        wait): healthy, and — for a load — its job (``work``) admitted
        already. Every other load passes the broker (R4: every job start is
        admitted, also when it needs no growth)."""
        if self.state != RUNNING or self._clock() - self._healthy_at > _HEALTH_FRESH_S:
            return False
        if method.upper() in self.spec.grow_methods and self._admits_jobs():
            return bool(work) and self.lease_id is not None and any(
                w.get("work") == work for w in self.broker.open_works(self.lease_id))
        return True

    def _admits_jobs(self) -> bool:
        """Its loads are admitted as jobs on its own lease (not booked by a
        starter's lease, owner_lease)."""
        return self._wants_lease() and self.owner is None

    def _cap(self) -> Optional[float]:
        """The GPU's bookable VRAM (capacity − headroom), None when unknown."""
        if self.broker is None or self.spec.gpu is None:
            return None
        try:
            return self.broker._gpu_capacity(int(self.spec.gpu)) - self.broker.headroom_gb
        except Exception:  # noqa: BLE001 — no capacity read: uncapped
            return None

    def plan(self) -> tuple[float, str]:
        """``(GB a load that declares no job needs, basis)`` (K4): the
        configured ``vram_gb`` is the floor; the learned p95 of this runtime's
        measured peaks + headroom wins above it, capped by the GPU."""
        from okuro.inference.gpu_peaks import learned_booking

        return learned_booking(self.spec.vram_gb, self._learned, headroom_gb=self.headroom_gb,
                               cap_gb=self._cap())

    def planned_gb(self) -> float:
        return self.plan()[0]

    def start_plan(self) -> tuple[float, str]:
        """``(GB booked at start, basis)`` — what the runtime needs to come up,
        not the worst job it may run later (that one is grown to, per job).
        ``start_gb`` is the floor, the learned start footprint + headroom wins
        above it. With neither, :meth:`plan` (the old fixed booking) until an
        okuro start was measured. Capped by the GPU (K7)."""
        from okuro.inference.gpu_peaks import learned_booking

        if self.spec.start_gb is None and not self._learned_start:
            return self._reach_bound(*self.plan())
        gb, basis = learned_booking(self.spec.start_gb or 0.0, self._learned_start,
                                    headroom_gb=self.headroom_gb, cap_gb=self._cap())
        return self._reach_bound(gb, f"start {basis}")

    def _reach_bound(self, gb: float, basis: str) -> tuple[float, str]:
        """ComfyUI offloads what does not fit: a booking it asks for above
        what its card can ever admit is lowered to that reach
        (:func:`bound_to_reach`, Broker.reachable_gb — for its OWN lease
        group: the admission function's number once every idle tenant okuro
        may evict is gone; the round re-applies it with its own reading).
        Other runtimes keep their plan — one may need every GB it declares
        (the broker gives a never-fits verdict above what can ever be
        granted). Read only where a booking is asked for (a start, a load),
        never on a status read."""
        if self.spec.activity != "comfyui" or self.broker is None or self.spec.gpu is None:
            return gb, basis
        try:
            reach = self.broker.reachable_gb(int(self.spec.gpu), group=self.lease_id or "")
        except Exception:  # noqa: BLE001 — an unreadable card: the plan as it was
            log.debug("runtime %s: card reach unreadable", self.spec.name, exc_info=True)
            reach = None
        return bound_to_reach(gb, basis, reach)

    def job_model_id(self, key: str) -> str:
        return f"{self.spec.model_id}{JOB_SEP}{key}"

    def _shape_bound(self, key: str) -> Optional[tuple[float, str]]:
        """Decision C: ``(GB, why)`` for a ComfyUI job whose shape was never
        measured on this card but is provably no larger than a measured shape
        of the same job (profiles.shape_bound) — that peak + 1 GiB; None for
        a larger, uncomparable or new shape (it books the card's reach)."""
        if not key or self.broker is None or self.spec.gpu is None \
                or not hasattr(self.broker, "profiles"):
            return None
        try:
            from okuro.inference.profiles import MEASURED, VRAM_MARGIN_GB, shape_bound

            store = self.broker.profiles()
            subject, card = self.job_model_id(key), int(self.spec.gpu)
            own = store.row(subject, str(card), f"gpu{card}") if store is not None else None
            if own is not None and own.get("source") == MEASURED:
                return None                      # measured itself: the broker books that
            got = shape_bound(store, subject, str(card), f"gpu{card}")
        except Exception:  # noqa: BLE001 — no store: the reach, as before
            log.debug("runtime %s: shape bound unreadable", self.spec.name, exc_info=True)
            return None
        if got is None:
            return None
        peak, other = got
        gb = round(peak + VRAM_MARGIN_GB, 2)
        return gb, (f"no larger than {other.rsplit('@', 1)[-1]}, measured at {peak:.2f} GB "
                    f"+ {VRAM_MARGIN_GB:.1f} GiB ({gb:.1f} GB)")

    def _job_peak(self, key: str) -> Optional[dict]:
        """A declared job's learned peak: read once, then refreshed by
        :meth:`learn` (the GPU owner's pass)."""
        if key not in self._job_learned:
            learned = None
            if self.peaks is not None:
                try:
                    learned = self.peaks.learned(self.job_model_id(key))
                except Exception:  # noqa: BLE001 — unreadable: what was declared
                    log.debug("runtime %s: job peak unreadable", self.spec.name, exc_info=True)
            self._job_learned[key] = learned
        return self._job_learned[key]

    def load_plan(self, job: Optional[str] = None,
                  need_gb: Optional[float] = None) -> tuple[float, str]:
        """``(GB, basis)`` — the ESTIMATE of a load this runtime hands the
        authority (R3): the broker books the job's MEASURED profile (model x
        runtime x job shape x card) when one exists (Broker.need_plan) and
        this estimate only until then.

        ComfyUI: a job never measured books what its card can ever admit (its
        reach, :meth:`_reach_bound` — it offloads beyond it) — unless its
        shape is provably no larger than a MEASURED shape of the same job
        on this card: then that shape's peak + 1 GiB (decision C,
        :meth:`_shape_bound`; a larger or uncomparable shape keeps the reach). The declared
        model file x 1.2 is no estimate: cosmos declared 10.1 GB and held
        15.6 GB 11 s later (p0 S3-17), and a learned peak of another shape
        (3 s clips) under-booked a longer one (S4-06). Any other runtime: the
        need it declares, else :meth:`plan`."""
        key = job_key(job)
        need = max(0.0, float(need_gb or 0.0))
        if self.spec.activity == "comfyui" and self.broker is not None \
                and self.spec.gpu is not None:
            bound = self._shape_bound(key)
            if bound is not None:
                # decision C: a shape never measured but provably no larger than a
                # measured shape of the same job books that shape's peak + 1 GiB
                gb, why = bound
                return gb, f"job {key or '?'} estimate: not measured yet — {why}"
            try:
                # the hotfix's one capacity truth: the cap for THIS runtime's
                # next job (its own lease group's reach)
                reach = self.broker.reachable_gb(int(self.spec.gpu), group=self.lease_id or "")
            except Exception:  # noqa: BLE001 — an unreadable card: as declared
                log.debug("runtime %s: card reach unreadable", self.spec.name, exc_info=True)
                reach = None
            if reach is not None:
                cap = self._cap()
                if cap is not None and cap > 0:
                    need = min(need, cap)            # K7: a declaration above the card: the card
                low = bound_to_reach(float("inf"), "", reach)[0]
                gb = max(low, need) if need <= float(reach) + 1e-6 else low
                return gb, (f"job {key or '?'} estimate: not measured yet — what its card can "
                            f"ever admit ({gb:.1f} GB; capped with what stays on the card)")
        if need <= 0:
            return self._reach_bound(*self.plan())
        from okuro.inference.gpu_peaks import learned_booking

        # K7: a declared size above the card is booked AT the card
        gb, basis = learned_booking(need, None, headroom_gb=self.headroom_gb, cap_gb=self._cap())
        return gb, f"job {key or '?'} declared" + ("" if basis == "configured" else f" ({basis})")

    def learn(self) -> Optional[dict]:
        """Re-read the learned peaks (once per GPU-owner pass, never on the
        request path): the runtime's, its start footprint, known jobs'."""
        if self.peaks is not None:
            try:
                self._learned = self.peaks.learned(self.spec.model_id)
                self._learned_start = self.peaks.learned(self.spec.model_id + START_KEY)
                for key in list(self._job_learned):
                    self._job_learned[key] = self.peaks.learned(self.job_model_id(key))
            except Exception:  # noqa: BLE001 — unreadable: keep the last value
                log.debug("runtime %s: learned peak unreadable", self.spec.name, exc_info=True)
        return self._learned

    # -- per-job peaks -------------------------------------------------------------
    def _idle_bar(self) -> float:
        """At or below this the runtime holds no job's model (its start
        footprint, or the free bar)."""
        start = float((self._learned_start or {}).get("p95_gb") or 0.0)
        return max(FREE_BAR_GB, start + 0.5)

    def note_request(self, method: str = "GET", job: Optional[str] = None) -> None:
        """The door let a request through. A load (``grow_methods``) ends the
        start window; a load that names its job starts tracking that job's
        peak. A sample counts only when the job's measurement is its own:
        the runtime held no other job's model when it began (the same job
        again, or nothing above the idle bar) and no other load overlapped."""
        if method.upper() not in self.spec.grow_methods:
            return
        self._start_window = False
        # a load: the runtime holds a model again — it may be unloaded again
        # when it idles, and "is an engine loaded?" must not read it as empty
        # (MEASURED 2026-10-17: one idle unload per start, then the reloaded
        # model stayed until the idle stop two hours later)
        self.unloaded = False
        key = job_key(job)
        now = self._clock()
        cur = self._job
        if cur is not None and cur["key"] != key:
            cur["clean"] = False             # two loads overlap: neither sample is its own
        if not key:
            return
        if cur is not None and cur["key"] == key:
            cur["seen"] = now
            return
        base = self.measured_gb
        clean = cur is None and (key == self._last_job
                                 or (base is not None and base <= self._idle_bar()))
        self._job = {"key": key, "sample": f"{self.lease_id}:{int(now)}", "since": now,
                     "seen": now, "clean": clean}

    def _observe_start(self, gb: float) -> None:
        """Record what the runtime holds before any load (its start footprint;
        a CUDA context below the peak store's floor counts as that floor)."""
        from okuro.inference.gpu_peaks import MIN_PEAK_GB

        if self.peaks is None or not self.lease_id or not gb or gb <= 0:
            return
        try:
            if self.peaks.observe(self.spec.model_id + START_KEY, self.lease_id,
                                  int(self.spec.gpu or 0), max(float(gb), MIN_PEAK_GB)):
                self._learned_start = self.peaks.learned(self.spec.model_id + START_KEY)
        except Exception:  # noqa: BLE001 — a peak record never stops a start
            log.debug("runtime %s: start footprint not recorded", self.spec.name, exc_info=True)

    def _observe_job(self) -> None:
        """GPU owner's pass: the tracked job's measurement is a sample of its
        peak; it ends once the runtime was idle for ``JOB_IDLE_S``."""
        j = self._job
        if j is None:
            return
        now = self._clock()
        if self.busy() is not None:
            j["seen"] = now
        if j["clean"] and self.peaks is not None and self.measured_gb \
                and self._one_work_open():
            try:
                if self.peaks.observe(self.job_model_id(j["key"]), j["sample"],
                                      int(self.spec.gpu or 0), float(self.measured_gb)):
                    self._job_learned[j["key"]] = self.peaks.learned(self.job_model_id(j["key"]))
            except Exception:  # noqa: BLE001 — a peak record never stops the pass
                log.debug("runtime %s: job peak not recorded", self.spec.name, exc_info=True)
        if now - j["seen"] >= JOB_IDLE_S:
            # what stays loaded is this job's model only when its sample was its own
            self._last_job = j["key"] if j["clean"] else None
            self._job = None

    def _one_work_open(self) -> bool:
        """R3: a job's sample is its own only while it is the ONE work open
        on the lease — two works side by side (two renders of the same job)
        measure both (p0 S1-12)."""
        if self.broker is None or not self.lease_id or not hasattr(self.broker, "open_works"):
            return True
        try:
            return len(self.broker.open_works(self.lease_id)) <= 1
        except Exception:  # noqa: BLE001 — unknown: not a sample
            return False

    def _measure_start(self, *, load: bool) -> None:
        """Right after an okuro start: what it holds is its start footprint.
        A start a load triggered closes the window at once (that load is a
        job, not the start)."""
        self._start_window = not load
        if self.governor is None or self.peaks is None or not self.lease_id:
            return
        try:
            gb = self.vram(self.governor.holders())
        except Exception:  # noqa: BLE001 — the GPU owner's pass measures it
            log.debug("runtime %s: start not measured", self.spec.name, exc_info=True)
            return
        self.measured_gb = gb
        self._observe_start(gb)

    def ensure_running(self, *, method: str = "GET", timeout_s: Optional[float] = None,
                       priority: str = "interactive", job: Optional[str] = None,
                       need_gb: Optional[float] = None, work: Optional[str] = None,
                       should_continue: Optional[Callable[[], bool]] = None,
                       caller_unit: Optional[str] = None, caller_units=None) -> dict:
        """Running and healthy on return, with its lease; raises RuntimeUnavailable.
        ``priority`` of its lease request: ``interactive`` (a person at a door,
        the default) or ``background`` (a scheduled job: skipped at night
        when user programs hold the GPU — P5). A load (``method`` in
        ``grow_methods``) returns only once the lease books what it needs
        (:meth:`load_plan` of ``job`` / ``need_gb``) — grown through admission.
        ``should_continue`` is polled between GPU-queue rounds (lease and
        growth): False — every client waiting on it hung up — gives the queue
        place back (RuntimeUnavailable). ``work`` — the load's job identity
        (door header ``X-Okuro-Work``): the job is admitted once per work id
        (R4); a load without one is admitted as a job of its own.
        ``caller_unit`` — the systemd unit that sent the load (the door's
        caller lookup): its job's admission carries it (the writing guard).
        ``caller_units`` — the units of every request a START is made for (the
        door's shared start: a callable read each GPU-queue round): the start's
        lease admission carries them, and the load's own unit (the writing
        guard, owner 2026-11-23 — R1)."""
        load = method.upper() in self.spec.grow_methods
        start_units = _start_units(caller_units, caller_unit)
        # NO lock is held across a GPU wait (slotline step 1, p0 S2-01/S2-33):
        # a load's growth waits in the GPU queue with rt.lock free, and a
        # start's lease request waits under the start gate only — which no
        # owner pass, no stop and nothing on the event loop ever takes.
        with self.lock:
            out = self._running_now(timeout_s)
        if out is None:
            with self._start_gate:
                out = self._start(timeout_s=timeout_s, priority=priority, load=load,
                                  should_continue=should_continue, caller_units=start_units)
        if load:
            self._grow_for(priority, job, need_gb, work=work, should_continue=should_continue,
                           caller_unit=caller_unit, caller_units=start_units)
        return out

    def _running_now(self, timeout_s: Optional[float]) -> Optional[dict]:
        """Under rt.lock: the runtime already runs — healthy, its lease bound
        (no GPU wait) — or None."""
        if not self.backend.running():
            return None
        if self.state != RUNNING or self._clock() - self._healthy_at > _HEALTH_FRESH_S:
            self._await_health(timeout_s or self.spec.start_timeout_s, started=False)
        if self.state != RUNNING:
            self.state = RUNNING
            self.started_at = self.started_at or self._clock()
            self.started_by = self.started_by or "external"
        self.bind_lease()
        return {"name": self.spec.name, "state": self.state, "started": False}

    def _start(self, *, timeout_s: Optional[float], priority: str, load: bool,
               should_continue: Optional[Callable[[], bool]], caller_units=None) -> dict:
        """Under the start gate: lease (a GPU wait, rt.lock FREE) → start →
        health (rt.lock held, as before). The holder is set as soon as the
        process exists, so the lease lives with it (R8) through its load."""
        t0 = self._clock()
        with self.lock:
            out = self._running_now(timeout_s)      # another start won the gate first
            if out is not None:
                return out
            if self.spec.manage != FULL:
                self.state = STOPPED
                raise RuntimeUnavailable(f"{self.spec.name} is not running and okuro does not "
                                         f"start it (manage: {self.spec.manage})",
                                         retry_after_s=60)
            # THE START GUARD, before any lease: the files the runtime needs
            # exist, and its last starts did not fail within their backoff
            claimed = self._guard_start()
            self.state = STARTING
            self.last_error = None
            own = self.owner_lease() if self._wants_lease() else None
        lease = None
        label = None
        try:
            if self._wants_lease():
                # A start on behalf of the holder of its starter's lease
                # (owner_lease, e.g. a nightly job's GPU lease): that lease
                # books it — a second one would queue behind it forever.
                if own is not None:
                    self.owner = label = own.lease_id
                else:
                    lease = self._acquire(priority, should_continue=should_continue,
                                          caller_units=caller_units)
                    label = lease.lease_id
        except BaseException as exc:
            with self.lock:
                self.state = FAILED
                self.last_error = str(exc)[:300]
                try:
                    self.backend.stop()
                except Exception:  # noqa: BLE001 — nothing was started
                    log.debug("runtime %s: stop after a refused lease failed", self.spec.name,
                              exc_info=True)
                self._release_claim(claimed)
            if isinstance(exc, RuntimeUnavailable) or not isinstance(exc, Exception):
                raise
            raise RuntimeUnavailable(f"{self.spec.name}: start failed — {exc}",
                                     retry_after_s=30) from exc
        with self.lock:
            if self.state != STARTING:
                # stopped (or failed) while its lease waited in the GPU queue
                # with rt.lock free: that stop wins, the lease goes back
                if lease is not None:
                    self.broker.release(lease.lease_id)
                    self.lease_id, self.booked_gb = None, None
                if own is not None:
                    self.owner = None
                self._release_claim(claimed)
                raise RuntimeUnavailable(f"{self.spec.name}: {self.state} while its start waited "
                                         f"for the GPU — not started", retry_after_s=5)
            spawned = False
            try:
                if getattr(self.backend, "labels_lease", False):
                    self.backend.lease_id = label      # the container is created with it
                spawned = True                         # from here a failure is the START's
                self.backend.start()
                if lease is not None:
                    self._hold_by_process(lease.lease_id)   # R8: before the (long) health wait
                self._await_health(timeout_s or self.spec.start_timeout_s, started=True)
                if lease is not None:
                    self._hold_by_process(lease.lease_id)
                    self.broker.mark_ready(lease.lease_id)
                    self._measure_start(load=load)
            except BaseException as exc:
                self.state = FAILED
                self.last_error = str(exc)[:300]
                try:
                    self.backend.stop()
                except Exception:  # noqa: BLE001 — the start already failed
                    log.exception("runtime %s: stop after a failed start failed", self.spec.name)
                if lease is not None:
                    self.broker.release(lease.lease_id)
                    self.lease_id, self.booked_gb = None, None
                if spawned and isinstance(exc, Exception):
                    # remembered: the next start waits out the backoff, no lease
                    from okuro.inference import start_guard as G

                    cause = G.classify(str(exc))
                    v = self.breaker.failed(self.spec.model_id, G.gpu_key(self.spec.gpu), cause,
                                            str(exc))
                    raise RuntimeStartFailed(f"{self.spec.name}: start failed — {exc}",
                                             cause=cause, retry_after_s=v.retry_after_s) from exc
                self._release_claim(claimed)
                if isinstance(exc, RuntimeUnavailable):
                    raise
                raise RuntimeUnavailable(f"{self.spec.name}: start failed — {exc}",
                                         retry_after_s=30) from exc
            self._start_succeeded()
            self.state = RUNNING
            self.started_by = "okuro"
            self.started_at = self._clock()
            self.unloaded = False
            self.last_start_s = round(self._clock() - t0, 2)
            self.touch()
            log.info("runtime %s started in %.1fs (lease %s, %.1f GB: %s)", self.spec.name,
                     self.last_start_s, self.lease_id, float(self.booked_gb or 0.0),
                     self.start_plan()[1])
            if self.on_started is not None:
                try:
                    self.on_started(self)        # hands off only: never blocks the start
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException:  # noqa: BLE001 — a hand-off never touches the start
                    self.on_started_failures += 1     # counted (status), not logged here
            return {"name": self.spec.name, "state": RUNNING, "started": True,
                    "start_s": self.last_start_s, "lease_id": self.lease_id}

    def _hold_by_process(self, lease_id: str) -> None:
        """The runtime's process becomes its lease's holder as soon as it is
        known (NA-09): the lease then lives as long as that process, LOADING
        included, whatever happens to this owner meanwhile."""
        try:
            pid = self.backend.main_pid()
        except Exception:  # noqa: BLE001 — not known yet: the next call, or the pass
            pid = None
        if pid and int(pid) != int(self._holder_pid or 0):
            self.broker.set_holder(lease_id, int(pid))
            self._holder_pid = int(pid)

    # -- the start guard -------------------------------------------------------
    @property
    def breaker(self):
        if getattr(self, "_breaker", None) is None:
            from okuro.inference.start_guard import breaker

            self._breaker = breaker()
        return self._breaker

    def start_needs(self) -> tuple[list[str], list[str]]:
        """``(paths, store tiers)`` this runtime's START needs: an image
        runtime's mount sources (docker would create a missing one as an
        empty root-owned dir), an okuro ComfyUI instance's home + python and
        the hot model store (it starts without its models, then fails every
        job), and any ``needs: [paths]`` the runtime declares."""
        s = self.spec
        paths = [m["src"] for m in s.mounts or ()]
        tiers: list[str] = []
        target = str(s.target or "")
        if s.backend == SYSTEMD_USER and target.startswith("okuro-comfyui@"):
            inst = target.split("@", 1)[1].removesuffix(".service")
            try:
                from okuro.inference.comfy_service import instance_env_path, read_env

                env = read_env(instance_env_path(inst))
                paths += [env[k] for k in ("COMFY_HOME", "COMFY_PY") if env.get(k)]
            except (ValueError, OSError):
                pass
            tiers.append("hot")
        needs = (s.extra or {}).get("needs") or []
        if isinstance(needs, str):
            needs = [needs]
        paths += [str(p) for p in needs if p]
        return paths, tiers

    def preflight(self) -> Optional[str]:
        """Why this runtime cannot start now (a file / store it needs is not
        there), or None. A few stat calls; no lease, nothing started."""
        if getattr(self, "_preflight", None) is not None:
            return self._preflight(self.spec)
        from okuro.inference import start_guard as G

        paths, tiers = self.start_needs()
        missing = G.missing_files(paths)
        if missing is not None:
            return missing.reason
        gone = G.unmounted_stores(tiers) if tiers else []
        if gone:
            return f"the model store disk {gone[0]} is not mounted"
        return None

    def _guard_start(self) -> bool:
        """Preflight + breaker before any lease. Raises
        :class:`RuntimeStartFailed` (``backing_off``) when refused; returns
        True when this start took the breaker's half-open probe."""
        from okuro.inference import start_guard as G

        key = G.gpu_key(self.spec.gpu)
        why = self.preflight()
        if why:
            v = self.breaker.failed(self.spec.model_id, G.ANY_GPU, G.MISSING_FILES, why,
                                    cap_s=G.PRECONDITION_CAP_S)
            self.last_error = why[:300]
            raise RuntimeStartFailed(f"{self.spec.name}: not started — {why}", kind="backing_off",
                                     cause=G.MISSING_FILES, retry_after_s=v.retry_after_s)
        self.breaker.recovered(self.spec.model_id)
        v = self.breaker.claim(self.spec.model_id, key)
        if not v.allowed:
            self.last_error = v.words()[:300]
            raise RuntimeStartFailed(f"{self.spec.name}: not started — {v.words()}",
                                     kind="backing_off", cause=v.cause,
                                     retry_after_s=v.retry_after_s)
        return v.claimed

    def _release_claim(self, claimed: bool) -> None:
        if claimed:
            from okuro.inference.start_guard import gpu_key

            self.breaker.release(self.spec.model_id, gpu_key(self.spec.gpu))

    def _start_succeeded(self) -> None:
        from okuro.inference.start_guard import gpu_key

        self.breaker.succeeded(self.spec.model_id, gpu_key(self.spec.gpu))

    def _acquire(self, priority: str = "interactive", *,
                 should_continue: Optional[Callable[[], bool]] = None,
                 holder_pid: Optional[int] = None, caller_units=None):
        """The runtime's ONE lease, through admission, at its start booking.
        ``holder_pid`` — a runtime that already runs (booked at its first
        load after it ran unbooked): its bytes on the card are its own.
        ``caller_units`` — the units it is started for (the writing guard)."""
        from okuro.inference.broker import BrokerRejection

        try:
            lease = self.broker.acquire(
                self.spec.model_id, [{int(self.spec.gpu): float(self.start_plan()[0])}],
                priority=priority, caller=f"{self.spec.model_id} (runtime manager)",
                ttl_s=LEASE_TTL_S, timeout_s=self.spec.queue_wait_s,
                loading=holder_pid is None, serial=self.spec.activity == "comfyui",
                **({"holder_pid": int(holder_pid)} if holder_pid else {}),
                **({"should_continue": should_continue} if should_continue else {}),
                **({"caller_units": caller_units} if caller_units is not None else {}))
        except BrokerRejection as exc:
            raise _unavailable(f"{self.spec.name}: no GPU room — {exc}", exc) from exc
        self.lease_id, self.booked_gb = lease.lease_id, float(lease.vram_gb)
        if holder_pid:
            self._holder_pid = int(holder_pid)
        return lease

    def _grow_for(self, priority: str, job: Optional[str], need_gb: Optional[float], *,
                  work: Optional[str] = None,
                  should_continue: Optional[Callable[[], bool]] = None,
                  caller_unit: Optional[str] = None, caller_units=None) -> None:
        """A load: its JOB is admitted before it reaches the runtime (R4) —
        also when it needs no growth. A runtime running without a lease gets
        its lease through admission first."""
        if not self._admits_jobs():
            return
        if self.lease_id is None:
            pid = None
            try:
                pid = self.backend.main_pid()
            except Exception:  # noqa: BLE001 — no pid known: a plain admission
                pid = None
            self._acquire(priority, should_continue=should_continue, holder_pid=pid,
                          caller_units=caller_units)
        need, basis = self.load_plan(job, need_gb)
        self._grow(priority, need=need, why=basis, job=job, work=work,
                   should_continue=should_continue, caller_unit=caller_unit)

    def job_label(self, job: Optional[str] = None) -> str:
        """The growth as the owner reads it in the queue and P5 alerts:
        ``<job> on <runtime>`` (``<runtime>`` alone for an undeclared load)."""
        key = job_key(job)
        if len(key) > 28:
            key = key[:27] + "…"
        return f"{key} on {self.spec.name}" if key else self.spec.name

    def _grow(self, priority: str = "interactive", *, need: Optional[float] = None,
              why: str = "", job: Optional[str] = None, work: Optional[str] = None,
              should_continue: Optional[Callable[[], bool]] = None,
              caller_unit: Optional[str] = None) -> None:
        """Admit the load's job (``work``) through the GPU queue — admission,
        eviction of idle tenants, the P5 policy. Refused: RuntimeUnavailable,
        and the load never reaches the runtime. ``caller_unit``: the sender's
        unit — while it writes prompts, the models it writes with are not
        this job's victims (Broker writing guard)."""
        from okuro.inference.broker import BrokerRejection

        need = float(self.planned_gb() if need is None else need)
        key = job_key(job)
        if not work:
            # a caller that names no work (not the door: it always names one)
            # starts ONE job at a time: its next load ends the one before
            prev, work = self._anon_work, f"{self.spec.name}:load:{time.monotonic_ns()}"
            self._anon_work = work
            if prev:
                self.broker.end_job(self.lease_id, work=prev)
        try:
            if self.broker.admit_job(self.lease_id, str(work),
                                     need_gb=need, job_key=self.job_model_id(key) if key else "",
                                     job=self.job_label(job), why=why or "a load",
                                     caller=f"{self.spec.model_id} (request)", priority=priority,
                                     timeout_s=self.spec.queue_wait_s,
                                     serial=self.spec.activity == "comfyui",
                                     **({"should_continue": should_continue}
                                        if should_continue else {}),
                                     **({"caller_unit": str(caller_unit)} if caller_unit
                                        else {})):
                ln = self.broker.get_lease(self.lease_id)
                self.booked_gb = float(ln.vram_gb) if ln is not None else need
                # R10 (step 3b): held to the booking BEFORE the door relays its
                # load; switched off, a cap left from before is gone before it
                self.cap_sync(push=True, why=f"admitted {work}")
                if not self._cap_checked:
                    self.cap_clear()
                return
        except BrokerRejection as exc:
            raise _unavailable(f"{self.spec.name}: no GPU room to load — {exc}", exc) from exc
        exc = RuntimeUnavailable(f"{self.spec.name}: its lease ended while the load waited — "
                                 f"not loaded", retry_after_s=5)
        exc.wait_reason = "gpu_wait"          # a wait (2b's classifier), never a failure
        raise exc

    def cap_sync(self, *, push: bool = False, why: str = "") -> Optional[dict]:
        """Slotline step 3b (R10): hold this ComfyUI to its LIVE booking
        through its okuro_cap node (inference/comfy_cap.sync) — ``push`` right
        after a job's admission, before its load is relayed; else from the
        owner's housekeeping (a job ended, the process restarted). Only with
        the switch ``gpu.slotline.comfy_cap`` on; a failure leaves it
        uncapped, never fails the load."""
        from okuro.inference import comfy_cap

        if not comfy_cap.enabled() or self.spec.activity != "comfyui" or self.broker is None \
                or self.lease_id is None or self.state != RUNNING:
            return None
        try:
            return comfy_cap.sync(self, push=push, why=why)
        except Exception:  # noqa: BLE001 — a cap call never fails the load
            log.warning("runtime %s: cap sync failed", self.spec.name, exc_info=True)
            self.cap.ack = None
            return None

    def cap_clear(self) -> Optional[dict]:
        """Slotline step 3b, switch OFF (review B2): a cap this ComfyUI still
        reports — set while the switch was on, the process outlived the
        owner's restart — is cleared (inference/comfy_cap.clear). Never fails
        the pass."""
        from okuro.inference import comfy_cap

        if self.spec.activity != "comfyui" or self.state != RUNNING or comfy_cap.enabled():
            return None
        try:
            got = comfy_cap.clear(self)
            self._cap_checked = True
            return got
        except Exception:  # noqa: BLE001
            log.warning("runtime %s: cap clear failed", self.spec.name, exc_info=True)
            return None

    def end_work(self, work: Optional[str], outcome: str = "") -> int:
        """The door's relay of a load ended: a runtime that answers when its
        job is DONE (a model service, not ComfyUI — its /prompt answers at
        once) ends that work here, its booking back to the idle footprint.
        ``outcome`` — ``done`` when the relay carried a full non-error answer
        (only then may the job's samples set its measured profile, review B1)."""
        if not work or self.lease_id is None or self.spec.activity == "comfyui":
            return 0
        return self.broker.end_job(self.lease_id, work=str(work), outcome=outcome)

    def _await_health(self, timeout_s: float, *, started: bool) -> None:
        """Healthy within ``timeout_s`` — or, while its process is still alive,
        within :func:`start_budget_s` (a slow start is waited for, never killed
        and started again from scratch)."""
        t0 = self._clock()
        deadline = t0 + float(timeout_s)
        budget = start_budget_s(timeout_s)
        polls = int(budget / _HEALTH_POLL_S) + 2              # a frozen test clock cannot hang
        said = False
        while True:
            if self.health():
                return
            polls -= 1
            alive = self.backend.running()
            if started and not alive:
                raise RuntimeUnavailable(f"{self.spec.name}: exited while starting")
            now = self._clock()
            if now >= deadline and alive and now < t0 + budget and polls > 0:
                if not said:
                    log.warning("runtime %s: still starting after %.0f s (its process is alive) "
                                "— waiting up to %.0f s", self.spec.name, now - t0, budget)
                    said = True
            elif now >= deadline or polls <= 0:
                self.state = UNHEALTHY
                waited = now - t0
                raise RuntimeUnavailable(f"{self.spec.name}: not healthy after {waited:.0f}s "
                                         f"({self.upstream}{self.spec.health})", retry_after_s=30)
            self._sleep(_HEALTH_POLL_S)

    def stop(self, *, reason: str = "requested", force: bool = False, wait: bool = True) -> dict:
        if not self.lock.acquire(blocking=wait):
            return {"name": self.spec.name, "stopped": False, "why": f"{self.state} in progress"}
        try:
            return self._stop_locked(reason=reason, force=force)
        finally:
            self.lock.release()

    def _stop_locked(self, *, reason: str, force: bool) -> dict:
        # STOPPING first, the in-flight check second: a request the door
        # counts after the check then sees STOPPING and waits for the lock
        # (and a fresh start) instead of being sent to a dying upstream.
        before, self.state = self.state, STOPPING
        why = None if force else self.stop_blocker()
        if why:
            self.state = before
            return {"name": self.spec.name, "stopped": False, "why": why}
        if not self.backend.running():
            self._released("not running")
            self._remove_dead()
            self.state = STOPPED
            return {"name": self.spec.name, "stopped": False, "why": "not running"}
        try:
            self.backend.stop()
        except Exception as exc:  # noqa: BLE001
            self.state = RUNNING if self.backend.running() else STOPPED
            self.last_error = str(exc)[:300]
            return {"name": self.spec.name, "stopped": False, "why": self.last_error}
        self._released(f"stopped: {reason}")
        self.state = STOPPED
        self.started_by, self.started_at, self.unloaded = None, None, False
        log.info("runtime %s stopped (%s)", self.spec.name, reason)
        return {"name": self.spec.name, "stopped": True, "reason": reason}

    def _remove_dead(self) -> None:
        """A container a backend created per lease (``labels_lease``) that is
        not running is removed (its logs kept): a stopped container keeps
        ``--gpus`` and its old lease label, and the GPU gate inspects creates
        only — ``docker start`` would get the GPU without a lease (review F5,
        the crash path)."""
        if not getattr(self.backend, "labels_lease", False):
            return
        try:
            self.backend.stop()
        except Exception:  # noqa: BLE001 — the next start's rm -f is the second line
            log.exception("runtime %s: removing its dead container failed", self.spec.name)

    def stop_blocker(self) -> Optional[str]:
        """Why this runtime must not be stopped now, or None."""
        if self.spec.manage == GOVERN:
            return "governed only (comfyui.governed) — okuro does not stop it"
        if self.in_flight or self.ws_open:
            return self.busy() or (f"{self.in_flight} request(s) in flight through its door "
                                   f"(waiting for the runtime)")
        own = self.owner_lease()
        if own is not None:
            return f"its starter holds lease {own.lease_id} ({own.caller})"
        return self.busy()

    def _released(self, why: str) -> None:
        if self.lease_id and self.broker is not None:
            self.broker.release(self.lease_id)
            log.info("runtime %s: lease %s released (%s)", self.spec.name, self.lease_id, why)
            from okuro.inference import gpu_events

            # the lease ledger says THAT it ended; only this line knows WHY
            gpu_events.record(self.broker.db_path, "released", gpu=self.spec.gpu,
                              subject=f"{RUNTIME_PREFIX}{self.spec.name}", lease_id=self.lease_id,
                              from_gb=self.booked_gb, detail=why)
        self.lease_id, self.booked_gb, self._holder_pid = None, None, None
        self._job, self._last_job, self._start_window = None, None, False

    def free_call(self) -> Optional[dict]:
        """The runtime's own unload call: configured, or ComfyUI's /free on
        its upstream."""
        return self.spec.free or _free_call(None, self.upstream, self.spec.activity)

    def unload(self, held_gb: float, *, why: str = "idle") -> bool:
        call = self.free_call()
        if not call:
            return False
        tenant = self._tenant()
        if self.governor is not None and tenant is not None:
            ok = self.governor._free(tenant, int(self.spec.gpu or 0), held_gb, kind="idle_unload",
                                     why=why)
        else:
            from okuro.inference.gpu_governor import _http

            status, _ = _http(call["method"], call["url"], call.get("body"))
            ok = 0 < status < 400
        self.unloaded = self.unloaded or ok
        return ok

    # -- the GPU owner's pass -----------------------------------------------------
    def refresh(self, holders: Optional[dict] = None, leases: Optional[list] = None) -> dict:
        """State, lease binding and real-use booking from one holder read.
        Skipped while a start/stop holds the lock (a start may wait minutes in
        the GPU queue; the pass never waits behind it)."""
        starting = self._start_gate.locked() and self.state == STARTING
        if starting or not self.lock.acquire(blocking=False):
            # a start holds the lock while its process comes up (and the start
            # gate while its lease waits in the GPU queue). Its lease must not
            # expire under it: heartbeat it anyway (the liveness writer does
            # too once the process is its holder, R8). Measured 2026-11-16: 63 runtime leases
            # expired in a day (21 exactly at the 300 s TTL, never heartbeated)
            # -> "running without a lease — adopted" every 5 min -> admission
            # stopped counting the runtime -> GPU1 overcommitted -> cuDNN failures.
            lid = self.lease_id
            if lid and self.owner is None and self._wants_lease():
                try:
                    self.broker.heartbeat(lid)
                except Exception:  # noqa: BLE001 — the next pass tries again
                    log.debug("runtime %s: heartbeat while busy failed", self.spec.name,
                              exc_info=True)
            return {"name": self.spec.name, "action": f"skipped ({self.state} in progress)"}
        try:
            running = self.backend.running()
            if not running:
                was = self.state
                self._pids = {}
                self._released("runtime is down")
                self.state = STOPPED if self.state != FAILED else FAILED
                self.started_by, self.started_at = None, None
                if was in (STOPPED, FAILED):
                    return {"name": self.spec.name, "action": "stopped"}
                self._remove_dead()           # it crashed: nothing left to `docker start`
                log.info("runtime %s is down (was %s)", self.spec.name, was)
                return {"name": self.spec.name, "action": "down"}
            if self.state != RUNNING:
                self.state = RUNNING
                self.started_by = self.started_by or "external"
                self.started_at = self.started_at or self._clock()
                self.touch()      # adopted now: its idle clock starts now
            if holders is not None:
                self.measured_gb = self.vram(holders)
                pids: dict[int, list[int]] = {}
                for gpu, r in self._own_rows(holders):
                    if r.get("pid"):
                        pids.setdefault(gpu, []).append(int(r["pid"]))
                self._pids = pids
            action = self.bind_lease(leases)
            if self.peaks is not None and self.lease_id and self.measured_gb:
                try:
                    self.peaks.observe(self.spec.model_id, self.lease_id, int(self.spec.gpu or 0),
                                       float(self.measured_gb))
                except Exception:  # noqa: BLE001 — a peak record never stops the pass
                    log.debug("runtime %s: peak not recorded", self.spec.name, exc_info=True)
                if self._start_window:
                    self._observe_start(float(self.measured_gb))
            self._observe_job()
            self.learn()
            return {"name": self.spec.name, "action": action}
        finally:
            self.lock.release()

    def bind_lease(self, leases: Optional[list] = None) -> str:
        """A running runtime holds at most one lease (the broker keeps one per
        runtime): find it, heartbeat it, tie it to the runtime's process."""
        if not self._wants_lease():
            return "no lease (no GPU)" if self.spec.gpu is None else "no lease of its own"
        leases = self.broker.active_leases() if leases is None else leases
        own = self.owner_lease(leases)
        if own is not None:
            self.owner = own.lease_id
            if self.lease_id:
                self._released(f"its starter's lease {own.lease_id} books it")
            return f"booked by its starter's lease {own.lease_id}"
        self.owner = None
        mine = next((ln for ln in leases if ln.lease_id == self.lease_id), None)
        if mine is None:
            mine = next((ln for ln in leases if ln.model_id == self.spec.model_id), None)
        pid = self.backend.main_pid()
        measured = float(self.measured_gb or 0.0)
        if mine is None:
            # a running runtime with no lease (started outside okuro, or its
            # lease ended under an earlier owner): its bytes are on the card —
            # RECORDED as its lease (measured + headroom), never an admission
            # and never room made after the fact (step 2a: _after_growth is
            # gone; admission counts max(booked, used) anyway, R2). The broker
            # keeps ONE lease per runtime.
            gb = round(max(measured + self.headroom_gb, self.headroom_gb), 2)
            if not pid:
                return "no main pid yet"
            ln = self.broker.adopt(self.spec.model_id, int(self.spec.gpu), gb,
                                   caller=f"{self.spec.model_id} (adopted by the runtime manager)",
                                   holder_pid=int(pid), ttl_s=LEASE_TTL_S)
            self.lease_id, self.booked_gb, self._holder_pid = ln.lease_id, gb, int(pid)
            log.info("runtime %s: running without a lease — recorded %s at %.1f GB",
                     self.spec.name, ln.lease_id, gb)
            return "adopted"
        self.lease_id, self.booked_gb = mine.lease_id, float(mine.vram_gb)
        self.broker.heartbeat(mine.lease_id)
        action = "heartbeat"
        if getattr(mine, "phase", "ready") == "loading" and not self._start_gate.locked() \
                and self.health():
            # a LOADING lease no start of THIS process is bringing up (its
            # starter — an earlier GPU owner — is gone) and a healthy runtime:
            # its load is over; without this the GPU's load slot stayed taken
            # for ever (p0 S2-14)
            self.broker.mark_ready(mine.lease_id)
            action = "load finished (left by an earlier start)"
        if pid and (int(mine.holder_pid or 0) != int(pid)
                    or not self._holder_known(mine.lease_id, int(pid))):
            # the runtime's process (its unit's / container's main pid, which
            # the backend reports now) holds the lease — with its start time,
            # so the lease lives exactly as long as that process (R8); a row
            # written without one (an older release) gets it here
            self.broker.set_holder(mine.lease_id, int(pid))
            self._holder_pid = int(pid)
            action = "re-holder"
        # no booking follows real use here any more (step 2a): what it holds
        # above its booking counts in every admission as max(booked, used) (R2)
        return action

    def _holder_known(self, lease_id: str, pid: int) -> bool:
        """The lease's holder row carries the process's start time — or it
        cannot be read now either (re-holding would record nothing)."""
        try:
            h = self.broker.holder_of(lease_id)
            if h and int(h.get("start_ticks") or 0) > 0:
                return True
            reader = getattr(self.broker, "_proc_start", None)
            return not (reader is not None and reader(int(pid)))
        except Exception:  # noqa: BLE001 — unreadable: leave the row as it is
            return True

    def idle_for_s(self) -> Optional[float]:
        """Seconds this runtime has done nothing, or None while it works (a
        request in flight, an open websocket, its busy probe, ComfyUI's own
        queue). The same reading as :meth:`idle_tick`, without its side effects."""
        if self.in_flight or self.ws_open or self.busy():
            return None
        since = self.last_active
        if self.spec.activity == "comfyui" and self.governor is not None:
            comfy = self.governor._comfy_idle_since(self._tenant() or {"name": self.spec.name,
                                                                        "endpoint": self.upstream})
            if comfy is None:
                return None
            since = max(since, comfy)
        return self._clock() - since

    def idle_tick(self) -> dict:
        """Unload after ``idle_unload_min``, stop after ``idle_stop_min``."""
        name = self.spec.name
        if self.state != RUNNING or self.spec.manage == GOVERN:
            return {"name": name, "decision": "n/a"}
        if self.spec.idle_unload_min <= 0 and self.spec.idle_stop_min <= 0:
            return {"name": name, "decision": "no idle policy"}
        if self.in_flight or self.ws_open:
            return {"name": name, "decision": "busy", "why": self.busy(),
                    "in_flight": self.in_flight, "ws_open": self.ws_open}
        if self.owner_lease() is not None:
            return {"name": name, "decision": "starter's lease active"}
        why = self.busy()
        if why:
            self.touch()                    # working: its idle clock starts after the job
            return {"name": name, "decision": "busy", "why": why}
        since = self.last_active
        if self.spec.activity == "comfyui" and self.governor is not None:
            t = self._tenant() or {"name": name, "endpoint": self.upstream}
            comfy = self.governor._comfy_idle_since(t)
            if comfy is None:
                self.touch()
                return {"name": name, "decision": "busy", "why": "its queue is working"}
            since = max(since, comfy)
        idle_s = self._clock() - since
        out = {"name": name, "idle_min": round(idle_s / 60, 1)}
        if self.spec.idle_stop_min > 0 and idle_s >= self.spec.idle_stop_min * 60:
            why = self.stop_blocker()
            if why:
                return {**out, "decision": "stop refused", "why": why}
            return {**out, **self._in_background(
                "stopping", lambda: self.stop(reason=f"idle {idle_s / 60:.0f} min", wait=False))}
        held = float(self.measured_gb or 0.0)
        if (self.spec.idle_unload_min > 0 and idle_s >= self.spec.idle_unload_min * 60
                and not self.unloaded and held > FREE_BAR_GB and self.spec.free):
            why = f"idle {idle_s / 60:.0f} min ≥ {self.spec.idle_unload_min:.0f} min"
            return {**out, "held_gb": held,
                    **self._in_background("unloading", lambda: self.unload(held, why=why))}
        return {**out, "decision": "recent"}

    def _in_background(self, decision: str, work: Callable[[], object]) -> dict:
        """An idle stop (``docker stop -t 60``) or unload (the governor's
        progress-aware wait) takes up to minutes: it runs on its own thread so
        the GPU owner's pass (reap, waiters) never waits behind it. One at a
        time per runtime. ``background=False`` (tests) runs it inline."""
        if not self.background:
            res = work()
            if decision == "stopping":
                return {"decision": "stopped" if res.get("stopped") else "stop refused",
                        "why": res.get("why")}
            return {"decision": "unloaded" if res else "unload not confirmed"}
        if self._bg is not None and self._bg.is_alive():
            return {"decision": f"{decision} (in progress)"}

        def run():
            try:
                log.info("runtime %s idle: %s → %s", self.spec.name, decision, work())
            except Exception:  # noqa: BLE001
                log.exception("runtime %s: idle %s failed", self.spec.name, decision)

        self._bg = threading.Thread(target=run, name=f"runtime-{self.spec.name}-{decision}", daemon=True)
        self._bg.start()
        return {"decision": decision}

    def status(self) -> dict:
        s = self.spec
        door = s.door_addr()
        idle_s = round(self._clock() - self.last_active, 1)
        from okuro.inference import comfy_cap

        # step 3b: what holds it to its booking — only with the switch on
        extra = {"cap": self.cap.status()} if comfy_cap.enabled() and s.activity == "comfyui" else {}
        return {
            **extra,
            "name": s.name, "backend": s.backend, "target": s.target, "manage": s.manage,
            "state": self.state, "gpu": s.gpu, "upstream": self.upstream,
            "door": f"{door[0]}:{door[1]}" if door else None,
            "lease_id": self.lease_id, "booked_gb": self.booked_gb, "vram_gb": self.measured_gb,
            "planned_gb": self.planned_gb() if self._wants_lease() else None,
            "plan_basis": self.plan()[1] if self._wants_lease() else None,
            "configured_gb": s.vram_gb, "learned": self._learned,
            "start_gb": s.start_gb,
            "start_plan_gb": self.start_plan()[0] if self._wants_lease() else None,
            "start_basis": self.start_plan()[1] if self._wants_lease() else None,
            "learned_start": self._learned_start,
            "job": (self._job or {}).get("key"),
            # the job whose model stays loaded once the runtime idles (None:
            # unknown — two loads overlapped, or none since the start)
            "last_job": self._last_job,
            # the last loads' senders (newest last): {at, job?, task?, unit, program}
            "callers": list(self._callers),
            "owner_lease": self.owner, "in_flight": self.in_flight, "ws_open": self.ws_open,
            "requests": self.requests, "idle_s": idle_s, "last_active": self.last_active,
            "idle_unload_min": s.idle_unload_min, "idle_stop_min": s.idle_stop_min,
            "idle_stop_in_s": (round(max(0.0, s.idle_stop_min * 60 - idle_s), 1)
                               if s.idle_stop_min > 0 and self.state == RUNNING else None),
            "unloaded": self.unloaded, "started_by": self.started_by,
            "last_start_s": self.last_start_s, "last_error": self.last_error, "source": s.source,
            "config_warning": self.config_warning,
            "on_started_failures": self.on_started_failures,
        }


# ---- the registry ---------------------------------------------------------------

def runtime_state_path():
    from okuro.db.engine import okuro_home

    return okuro_home() / "gpu-runtimes.json"


def _previous_idle_clocks(max_age_s: float = 6 * 3600.0) -> dict[str, tuple[str, float]]:
    """``{name: (lease id, last activity)}`` from the previous GPU owner's last
    runtime pass — only a runtime that held a lease (its instance is known by it)."""
    out: dict[str, tuple[str, float]] = {}
    for r in (read_runtime_state(max_age_s=max_age_s) or {}).get("runtimes") or []:
        try:
            if r.get("name") and r.get("lease_id") and r.get("last_active"):
                out[str(r["name"])] = (str(r["lease_id"]), float(r["last_active"]))
        except (TypeError, ValueError):
            continue
    return out


def read_runtime_state(max_age_s: float = 60.0) -> dict:
    """The GPU owner's last runtime pass, or {} when none is this fresh."""
    try:
        data = json.loads(runtime_state_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or time.time() - float(data.get("at") or 0) > max_age_s:
        return {}
    return data


def _honoured_data(exclude: set) -> tuple[list, list]:
    """The data runtimes the owner registered (runtime_data.honoured), then
    the runtimes of okuro's ComfyUI revisions (comfy_revisions.runtime_specs
    — a candidate built with a GPU), each clear of the names before it."""
    from okuro.inference.comfy_revisions import runtime_specs
    from okuro.inference.runtime_data import honoured

    specs, refused = honoured(exclude=exclude)
    more, more_refused = runtime_specs(set(exclude) | {s.name for s in specs})
    return specs + more, refused + more_refused


def _snapshot_notifier() -> Optional[Callable[["Runtime"], None]]:
    """This install's post-start notification: a healthy ComfyUI runtime is
    queued for its capability snapshot (comfy_snapshot.notify), taken on the
    snapshot module's own thread, started here — never in the start."""
    try:
        from okuro.inference import comfy_snapshot

        comfy_snapshot.start_worker()
        return comfy_snapshot.notify
    except Exception:  # noqa: BLE001 — no snapshots, the runtimes run as before
        log.warning("capability snapshots unavailable", exc_info=True)
        return None


def _send_free(rt: "Runtime") -> bool:
    """POST the runtime's own free call (ComfyUI ``/free`` on its own port),
    always sent — the governor's free skips it when the VRAM already looks
    free, which says nothing about its host-RAM cache. True on a 2xx/3xx."""
    call = rt.free_call()
    if not call:
        return False
    from okuro.inference.gpu_governor import _http

    status, _ = _http(call["method"], call["url"], call.get("body"))
    return bool(status) and 0 < int(status) < 400


#: how long a released runtime's resident RAM is watched after its free
_RAM_DROP_WAIT_S = 30.0


def _resident_after_free(rt: "Runtime") -> Optional[float]:
    """GB of host RAM the runtime's cgroup holds once its free took effect
    (anon + shmem, gpu_peaks.cgroup_resident_gb), watched up to
    :data:`_RAM_DROP_WAIT_S` for the drop; None when it cannot be read."""
    from okuro.inference import gpu_peaks

    try:
        pid = rt.backend.main_pid() or rt._holder_pid
    except Exception:  # noqa: BLE001 — no pid: nothing measured
        pid = rt._holder_pid
    path = gpu_peaks.cgroup_dir(int(pid)) if pid else None
    if path is None:
        return None
    first = gpu_peaks.cgroup_resident_gb(path)
    if first is None:
        return None
    now = first
    for _ in range(int(_RAM_DROP_WAIT_S)):
        if now < first - 0.05:
            break                       # it dropped: book what it holds now (never less)
        rt._sleep(1.0)
        got = gpu_peaks.cgroup_resident_gb(path)
        if got is None:
            break
        now = got
    return now


class RuntimeManager:
    """Every configured runtime, inside the GPU owner process — the owner's
    config (``gpu.runtimes``) plus the runtimes he registered as DATA
    (Onboarding v2 P2, :mod:`okuro.inference.runtime_data`), re-read every
    housekeeping pass (:meth:`reload_data`): a newly registered runtime's door
    opens in the running manager, no okuro-gpu restart."""

    def __init__(self, broker=None, *, governor=None, specs: Optional[list[RuntimeSpec]] = None,
                 conv: Optional[dict] = None, backend_fn: Optional[Callable] = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 http_status: Callable[[str], int] = _http_status, state_file: bool = True,
                 background: bool = True, peaks=None,
                 data_specs: Optional[Callable[[set], tuple[list, list]]] = None,
                 on_started: Optional[Callable[["Runtime"], None]] = None):
        self.broker = broker
        self.governor = governor
        self.errors: list[str] = []
        # data runtimes are read with the config (specs None = this install);
        # a caller that hands its own specs gets data only when it says so
        self._data_specs = data_specs if data_specs is not None or specs is not None \
            else _honoured_data
        # the post-start notification likewise (this install: the snapshot queue)
        self._on_started = on_started if on_started is not None or specs is not None \
            else _snapshot_notifier()
        specs = runtimes_config(conv, errors=self.errors) if specs is None else list(specs)
        self._clock = clock
        self._sleep = sleep
        self._http_status = http_status
        self._backend_fn = backend_fn
        self._background = background
        self._state_file = state_file
        #: the previous GPU owner's idle clocks (name -> (lease id, last activity)):
        #: a restart must not make every running runtime "just used" — deploys
        #: restart the owner every few minutes, and an idle stop never came due
        #: (2026-11-08: two restarts in 3 min while 16.6 GB of idle runtimes
        #: kept two 18 GB jobs waiting)
        self._idle_before: dict[str, tuple[str, float]] = _previous_idle_clocks() if state_file else {}
        self.runtimes: dict[str, Runtime] = {}
        if peaks is None and broker is not None and getattr(broker, "db_path", None):
            from okuro.inference.gpu_peaks import PeakBook

            try:
                peaks = PeakBook(broker.db_path)
            except Exception:  # noqa: BLE001 — no peak store: configured values only
                log.exception("learned peaks unavailable")
        self.peaks = peaks
        for s in specs:
            self._add(s)
        self._config_names = set(self.runtimes)
        #: data rows the manager does not honour: name -> why (said once per change)
        self.data_refused: dict[str, str] = {}
        #: runtimes added since the serve loop last took them (their doors open)
        self._added: list[Runtime] = []
        self.errors += self.capacity_warnings()
        self.reload_data()

    def _add(self, s: RuntimeSpec) -> "Runtime":
        backend = self._backend_fn(s) if self._backend_fn else make_backend(s, self.broker)
        # every managed systemd runtime gets its drop-in when the owner learns
        # of it, not only on okuro's own start: a manual `systemctl --user
        # start` or `okuro service start` then lands in the budget too
        if isinstance(backend, SystemdUserBackend):
            backend.place()
        rt = Runtime(s, broker=self.broker, backend=backend, governor=self.governor,
                     clock=self._clock, sleep=self._sleep, http_status=self._http_status,
                     peaks=self.peaks, on_started=self._on_started)
        rt.learn()
        rt.background = self._background
        self.runtimes[s.name] = rt
        return rt

    def reload_data(self) -> list["Runtime"]:
        """Re-read the data runtimes (every housekeeping pass): a runtime the
        owner registered since is added NOW — its door opens on the serve
        loop's next pass (:meth:`take_added`). A row without the owner's
        answer for its exact spec is ignored and the refusal said (log +
        state file), once per change. Returns the runtimes added."""
        if self._data_specs is None:
            return []
        try:
            specs, refused = self._data_specs(set(self._config_names))
        except Exception:  # noqa: BLE001 — a store hiccup never stops the GPU owner
            log.exception("data runtimes unreadable — kept as they were")
            return []
        new = []
        for s in specs:
            if s.name in self.runtimes:
                continue
            rt = self._add(s)
            new.append(rt)
            log.info("runtime %s: registered by the owner (data) — added, door %s", s.name,
                     s.door_addr())
        now = {}
        for name, why in refused:
            if name in self.runtimes and name not in self._config_names:
                # registered earlier in this process, refused now: it keeps
                # running until okuro-gpu restarts — said, never hidden
                why = f"{why} (still loaded since it was registered — gone after a restart)"
            now[name] = why
            if self.data_refused.get(name) != why:
                log.warning("runtime row %s not honoured: %s", name, why)
        self.data_refused = now
        if new:
            self.errors += [w for w in self.capacity_warnings()
                            if any(w.startswith(f"{rt.spec.name}:") for rt in new)]
            self._added += new
        return new

    def take_added(self) -> list["Runtime"]:
        """The runtimes added since the last call (the serve loop opens their
        doors), cleared."""
        out, self._added = self._added, []
        return out

    def capacity_warnings(self) -> list[str]:
        """K7 — every runtime whose configured ``vram_gb`` is above its GPU's
        bookable VRAM (capacity − display reserve − headroom), or whose GPU
        does not exist: said LOUDLY when the config loads (log, state file,
        the runtime's status, the GPU owner's alert), not found at first use.
        The booking is capped (:func:`gpu_peaks.learned_booking`)."""
        out = []
        if self.broker is None:
            return out
        for rt in self.runtimes.values():
            s = rt.spec
            if s.gpu is None or not rt._wants_lease():
                continue
            try:
                total = float(self.broker._gpu_total(int(s.gpu)))
                cap = float(self.broker._gpu_capacity(int(s.gpu))) - float(self.broker.headroom_gb)
            except Exception:  # noqa: BLE001 — no capacity read: nothing to check against
                continue
            if total <= 0:
                msg = f"{s.name}: gpu {s.gpu} is not detected — it can never be leased"
            elif max(s.vram_gb, s.start_gb or 0.0) > cap + 1e-6:
                key = "vram_gb" if s.vram_gb > cap + 1e-6 else "start_gb"
                val = s.vram_gb if key == "vram_gb" else s.start_gb
                msg = (f"{s.name}: {key} {val:g} GB is above gpu{s.gpu}'s bookable "
                       f"{cap:.1f} GB (capacity minus display reserve and headroom) — booked at "
                       f"{cap:.1f} GB; fix gpu.runtimes[].{key}")
            else:
                continue
            rt.config_warning = msg
            log.warning("gpu.runtimes: %s", msg)
            out.append(msg)
        return out

    def get(self, name: str) -> Runtime:
        rt = self.runtimes.get(name)
        if rt is None:
            raise KeyError(f"no runtime named {name!r} (configured: {', '.join(self.runtimes) or 'none'})")
        return rt

    def doors(self) -> list[Runtime]:
        return [rt for rt in self.runtimes.values() if rt.spec.door_addr() and rt.spec.manage != GOVERN]

    def ensure_running(self, name: str, **kw) -> dict:
        out = self.get(name).ensure_running(**kw)
        self.write_state()
        return out

    def stop(self, name: str, **kw) -> dict:
        out = self.get(name).stop(**kw)
        self.write_state()
        return out

    def tick(self, holders: Optional[dict] = None) -> list[dict]:
        """One GPU-owner pass: the data runtimes re-read (hot add), then state
        + lease binding + real-use booking, then the idle policy. ``holders``
        = gpu_holders rows (read when None)."""
        self.reload_data()
        if not self.runtimes:
            return []
        if holders is None and self.governor is not None:
            try:
                holders = self.governor.holders()
            except Exception:  # noqa: BLE001 — no holder read: booking waits a pass
                log.exception("runtime tick: holder read failed")
        leases = self.broker.active_leases() if self.broker is not None else []
        out = []
        for rt in self.runtimes.values():
            try:
                d = rt.refresh(holders, leases)
                before = self._idle_before.pop(rt.spec.name, None) if rt.lease_id else None
                if before and before[0] == rt.lease_id:
                    # the same running instance (its lease outlived the restart):
                    # it has been idle since then, not since this process began
                    rt.last_active = min(rt.last_active, before[1])
                if rt.state == RUNNING:
                    d["idle"] = rt.idle_tick()
            except Exception as exc:  # noqa: BLE001 — one runtime never stops the pass
                log.exception("runtime %s: pass failed", rt.spec.name)
                d = {"name": rt.spec.name, "error": str(exc)[:200]}
            out.append(d)
        self.write_state()
        return out

    def busy(self) -> int:
        return sum(rt.in_flight for rt in self.runtimes.values())

    def cap_sync(self) -> int:
        """Slotline step 3b, the owner's pass: switch ON — every running
        ComfyUI's cap follows its live booking (a job ended, the process
        restarted); switch OFF — any cap a ComfyUI still reports is cleared
        (review B2). Returns the runtimes answered."""
        from okuro.inference import comfy_cap

        on = comfy_cap.enabled()
        n = 0
        for rt in list(self.runtimes.values()):
            if rt.spec.activity != "comfyui" or rt.state != RUNNING:
                continue
            if on:
                got = rt.cap_sync(why="the owner's pass") if rt.lease_id else None
            else:
                got = rt.cap_clear()
            n += got is not None
        return n

    def stop_empty_idle(self, gpu: int, short_gb: float, waiting: Iterable[str] = ()) -> list[str]:
        """Room for a waiting job, the last cheap step (owner 2026-11-07,
        "cheapest first"): booking at real use (:meth:`shrink_idle`) and
        unloading (:meth:`unload_idle`) left it ``short_gb`` short on ``gpu`` —
        stop the runtimes there that have nothing an unload could give back:
        EMPTY (hold at most ``FREE_BAR_GB``) or holding a model with NO unload
        call (2026-11-08: a data runtime held 13 GB idle, no step could free it
        for two 18 GB jobs) — idle for ``FREE_FOR_WAITER_IDLE_S``, have an idle-stop policy
        (their own timer would stop them anyway — this only brings it forward)
        and are not what a waiting job needs (named in ``waiting``: the queue's
        model ids, callers and reasons). Only when stopping them all makes the
        room; largest booking first, just enough. Returns the names stopped."""
        from okuro.inference.gpu_governor import FREE_FOR_WAITER_IDLE_S

        named = " ".join(str(w) for w in waiting)
        empty: list[Runtime] = []
        for rt in self.runtimes.values():
            s = rt.spec
            if s.gpu is None or int(s.gpu) != int(gpu) or rt.state != RUNNING or s.manage == GOVERN:
                continue
            if s.idle_stop_min <= 0 or s.name in named or rt.owner_lease() is not None:
                continue
            if rt.measured_gb is None or not rt.booked_gb:
                continue
            if float(rt.measured_gb) > FREE_BAR_GB and rt.free_call():
                continue                    # it can unload: that cheaper step is unload_idle's
            idle = rt.idle_for_s()
            if idle is None or idle < FREE_FOR_WAITER_IDLE_S:
                continue
            empty.append(rt)
        empty.sort(key=lambda rt: -float(rt.booked_gb or 0.0))
        if sum(float(rt.booked_gb or 0.0) for rt in empty) + _EPS_GB < short_gb:
            return []                       # stopping them all would not make the room
        stopped: list[str] = []
        freed = 0.0
        for rt in empty:
            if freed + _EPS_GB >= short_gb:
                break
            booked = float(rt.booked_gb or 0.0)
            what = ("empty and idle" if float(rt.measured_gb or 0.0) <= FREE_BAR_GB
                    else f"idle, holding {float(rt.measured_gb):.1f} GB it cannot unload")
            why = f"{what}; a job waits for gpu{gpu} ({short_gb:.1f} GB short)"
            # a stop takes up to a minute: on its own thread, like the idle stop
            d = rt._in_background("stopping", lambda rt=rt, why=why: rt.stop(reason=why, wait=False))
            if d.get("decision") in ("stopping", "stopped"):
                stopped.append(rt.spec.name)
                freed += booked
        return stopped

    def release_for_waiter(self, gpu: int, models: Iterable[str], why: str = "") -> dict:
        """``okuro gpu reclaim``'s rule for ONE head waiter (Broker.
        waiter_reclaimer, R7): each named runtime on ``gpu`` that
        :meth:`Runtime.stop_blocker` lets go — no request or WebSocket in
        flight, no starter's lease, nothing its busy probe sees — is released:
        an idle runtime holding a cache above its booking — VRAM it measures
        above its booking, or host RAM booked above its idle footprint — is
        unloaded through its own free call (:meth:`Runtime.unload`, cheapest
        first; its booking then drops to that footprint, Broker.book_idle);
        anything else is stopped. A free needs nothing in flight and the
        runtime's OWN queue empty — an open door WebSocket alone does not
        block it (the door holds a client's WebSocket while its job waits);
        a stop needs :meth:`Runtime.stop_blocker` clear, WebSockets included.
        On its own thread (:meth:`Runtime._in_background`, like the idle
        stop): the waiter never waits behind it. Returns ``{model id: why}``
        of the runtimes it KEEPS — the head waits for them, named (R6).

        ``models`` as ``{model id: action}`` — the broker's unload planner
        (placement B step 1) chose each one's action: ``stop`` (its whole
        booking is needed: stopped, never only freed) or ``free`` (its cache
        is enough: freed through its own port; a runtime without a free call
        is stopped). Such a plan is ALL OR NOTHING: when one of them must be
        kept, none is released and each is named — the plan would not make
        the room. A plain list of model ids keeps the rule above."""
        from okuro.inference.broker import RECLAIM_FREE, RECLAIM_STOP, UNMANAGED_RUNTIME

        acts = dict(models) if isinstance(models, dict) else None
        kept: dict = {}
        go: list = []
        for model in list(models):
            rt = next((r for r in self.runtimes.values() if r.spec.model_id == model), None)
            if rt is None or rt.spec.gpu is None or (gpu is not None and int(rt.spec.gpu) != int(gpu)):
                kept[model] = UNMANAGED_RUNTIME
                continue
            if rt.state in (STOPPED, FAILED, STOPPING):
                continue                    # going already: its lease ends with it
            if rt.state != RUNNING or rt.owner_lease() is not None:
                kept[model] = (f"it is {rt.state}" if rt.state != RUNNING
                               else "its starter holds its lease")
                continue
            held, booked = float(rt.measured_gb or 0.0), float(rt.booked_gb or 0.0)
            ram_cache = 0.0
            if rt.lease_id and self.broker is not None:
                try:
                    ram_cache = float(self.broker.ram_cache_gb(rt.lease_id))
                except Exception:  # noqa: BLE001 — unread: no RAM cache known
                    ram_cache = 0.0
            reason = f"idle; {why}" if why else "idle; a job waits for its GPU"
            act = (acts or {}).get(model)
            if act == RECLAIM_STOP or not rt.free_call():
                frees = False
            elif act == RECLAIM_FREE:
                frees = True
            else:
                frees = held > booked + FREE_BAR_GB or ram_cache > _EPS_GB
            if frees:
                busy = rt.busy(websockets=False)
                if busy or (rt.ws_open and rt.queue_idle() is not True):
                    kept[model] = busy or "WebSocket open and its own queue not proven empty"
                    log.info("runtime %s kept for a waiter (free): %s", rt.spec.name, kept[model])
                    continue

                def free(rt=rt, held=held, ram_cache=ram_cache, reason=reason) -> bool:
                    if held > float(rt.booked_gb or 0.0) + FREE_BAR_GB:
                        ok = rt.unload(held, why=reason)       # VRAM: the progress-aware free
                    else:
                        ok = _send_free(rt)                    # RAM only: always sent (review B4)
                    if ok and rt.lease_id and self.broker is not None:
                        # host RAM is booked down only by what is MEASURED gone
                        # after a free that was sent (review B4): never on "ok" alone
                        ram = _resident_after_free(rt) if ram_cache > _EPS_GB else None
                        self.broker.book_idle(rt.lease_id, ram_gb=ram,
                                              why=f"cache freed: {reason}")
                    return ok

                go.append((model, rt, "unloading", free))
            else:
                blocker = rt.stop_blocker()
                if blocker:
                    log.info("runtime %s kept for a waiter (stop): %s", rt.spec.name, blocker)
                    kept[model] = blocker
                    continue
                go.append((model, rt, "stopping", lambda rt=rt, reason=reason:
                           rt.stop(reason=reason, wait=False)))
        if acts is not None and kept:
            # one plan: a kept part means it would not make the room — nothing goes
            stays = ", ".join(sorted(kept))
            for model, _rt, _what, _fn in go:
                kept[model] = f"not released: {stays} stays, and the waiter needs all of them"
            return kept
        for model, rt, what, fn in go:
            d = rt._in_background(what, fn)
            log.info("runtime %s released for a waiter on gpu%s: %s", rt.spec.name, gpu, d)
        return kept

    def unload_idle(self, gpu: int, need_gb: float, exclude_model: str = "") -> bool:
        """The governor's waiter step (serve_waiters): a waiter on ``gpu`` does
        not fit — unload every runtime there that is idle by its busy probe
        (its own free call, e.g. ComfyUI ``POST /free``), never ``exclude_model``.
        Its booking stays its idle footprint (no job is open on an idle one).
        True when any runtime unloaded."""
        freed = False
        for rt in self.runtimes.values():
            s = rt.spec
            if s.gpu is None or int(s.gpu) != int(gpu) or s.model_id == exclude_model:
                continue
            if rt.state != RUNNING or not s.free or s.manage == GOVERN:
                continue
            held = float(rt.measured_gb or 0.0)
            if held <= FREE_BAR_GB or rt.busy() or rt.owner_lease() is not None:
                continue
            if not rt.unload(held, why=f"a growth on gpu{gpu} needs {need_gb:.1f} GB"):
                continue
            freed = True
            if self.governor is not None:
                try:
                    rt.measured_gb = rt.vram(self.governor.holders())
                except Exception:  # noqa: BLE001 — the next pass measures it
                    log.debug("runtime %s: re-measure after unload failed", s.name, exc_info=True)
        return freed

    def restart_blockers(self, requested_age_s: float) -> list[str]:
        """Why okuro-gpu must not exit for a restart now (closes every door)."""
        out = []
        for rt in self.runtimes.values():
            if rt.spec.manage == GOVERN:
                continue
            # card=False: the owner's restart closes doors, never a runtime's
            # processes — work the card sees outside the door survives it
            out += [f"{rt.spec.name}: {why}" for why in
                    rt.busy_reasons(websockets=requested_age_s < RESTART_WS_WAIT_S, card=False)]
        return out

    def status(self) -> list[dict]:
        return [rt.status() for rt in self.runtimes.values()]

    def write_state(self) -> None:
        if not self._state_file:
            return
        try:
            path = runtime_state_path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"at": time.time(), "pid": os.getpid(),
                                       "runtimes": self.status(), "errors": self.errors,
                                       "data_refused": getattr(self, "data_refused", {})},
                                      default=str))
            tmp.replace(path)
        except OSError:
            log.exception("runtime state write failed")


__all__ = ["ADOPT", "BACKENDS", "CONTAINER_BACKENDS", "DISPLAY_SLACK_GB", "DOCKER", "FULL", "GOVERN",
           "IMAGE", "IMAGE_KEYS",
           "OWN_COMFYUI", "RUNNING", "RUNTIME_PREFIX",
           "STOPPED", "SYSTEMD_USER", "DockerBackend", "ImageRunBackend", "Runtime",
           "bound_to_reach", "door_hold_s", "queue_bound_s",
           "RuntimeManager", "RuntimeSpec", "RuntimeUnavailable", "SystemdUserBackend",
           "make_backend", "parse_spec", "read_runtime_state", "runtime_state_path",
           "runtimes_config", "spec_tenant"]
