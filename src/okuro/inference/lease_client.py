# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The client side of okuro's GPU lease contract — ONE way in for a
#          script, a service or a container that uses a GPU: plan the booking
#          (requested GB · learned peak · whole GPU), acquire through the GPU
#          owner's control socket (same user: no token), heartbeat, release.
#          `okuro gpu run` and `okuro gpu lease` are built on it; okuro code
#          that leases from inside Python uses GpuLease.
# index:
#   class LeaseError / LeaseTimeout / LeaseNeverFits / LeaseSkipped / OwnerUnavailable
#   def owner_call           (one request on okuro-gpu's control socket)
#   def gpu_candidates       ("any" | "0" | "0,1" → GPU indexes)
#   def profile_sizes        (R3: per card, the measured profile + margin, else the
#                             largest estimate incl. the requested GB — profiles.booking)
#   def plan_booking         (profile sizes > requested GB > whole GPU — K7 caps)
#   def acquire / heartbeat / release
#   class GpuLease           (context manager: acquire, heartbeat thread, release)
#   def lease_env            (CUDA_VISIBLE_DEVICES + CUDA_DEVICE_ORDER + OKURO_LEASE_*)
#   def lease_unit_name      (okuro-lease-<id> — the transient unit P0 links to the lease)
# AGENT_HEADER_END -->
"""okuro GPU lease client.

The contract every GPU user enters through, whatever its shape:

- **booking** — per card, the MEASURED profile of ``name`` there + margin
  (R3: a typed ``vram_gb`` never beats it — p0 S1-10); until measured, the
  largest estimate (samples learned before profiles, the typed ``vram_gb``);
  with neither, the WHOLE GPU — an unknown job never shares a card on a
  guess, and its first run teaches the next one its size;
- **queueing** — a busy GPU is waited for (``wait_s``), never a failure; a
  booking that can never fit is refused at once and loudly (K7); at night a
  ``background`` request that user programs block is skipped at once
  (:class:`LeaseSkipped`, P5) — a clean skip, not an error;
- **holder** — ``holder_pid`` (default: this process) ties the lease to a
  process: when it is gone the GPU owner releases the lease (no leak when
  the caller is killed);
- **identity** — a job launched under the lease runs in the transient unit
  :func:`lease_unit_name`, so every process of it is linked to the lease
  (gpu_truth "lease unit"); a container carries the label ``okuro.lease``.

Transport: the GPU owner's control socket (mode 0600 — only this user can
connect, so no token). The native TCP API (:13339) needs a scoped token for
every POST/DELETE and is for other users and containers.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("okuro.inference.lease_client")

#: The lease's heartbeat TTL when a heartbeat thread runs (GpuLease, gpu run).
HEARTBEAT_TTL_S = 300.0
#: Without a heartbeat thread (``okuro gpu lease acquire`` from another
#: process) the holder pid ends the lease; the TTL is only the last resort.
HOLDER_TTL_S = 7 * 24 * 3600.0
#: Default wait in the GPU queue: a busy GPU is waited for, not a failure.
DEFAULT_WAIT_S = 7200.0
UNIT_PREFIX = "okuro-lease-"
LABEL = "okuro.lease"


class LeaseError(Exception):
    """No lease. ``status`` is the GPU owner's HTTP status (0: no answer)."""

    def __init__(self, message: str, *, status: int = 0, body: Optional[dict] = None):
        super().__init__(message)
        self.status = status
        self.body = body or {}


class LeaseTimeout(LeaseError):
    """Waited the full ``wait_s`` in the GPU queue without a grant."""


class LeaseNeverFits(LeaseError):
    """The booking is larger than every candidate GPU even when empty (K7)."""


class LeaseSkipped(LeaseError):
    """The night rule skipped this scheduled request: user programs hold the
    GPU (P5). Not a failure — the job should end cleanly and run another
    time. ``explain`` says who holds what."""

    @property
    def explain(self) -> dict:
        return dict(self.body.get("explain") or {})


class OwnerUnavailable(LeaseError):
    """okuro-gpu is not running (no control socket / no answer)."""


def owner_call(method: str, path: str, body: Optional[dict] = None, *, timeout: float = 30.0,
               socket_path=None) -> tuple[int, dict]:
    """One request to okuro-gpu over its control socket → ``(status, json)``."""
    import httpx

    from okuro.inference.gpu_service import control_socket_path

    sock = socket_path or control_socket_path()
    if not os.path.exists(str(sock)):
        raise OwnerUnavailable(f"okuro-gpu is not running (no control socket at {sock})")
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), timeout=timeout) as c:
            r = c.request(method, f"http://okuro-gpu{path}", json=body)
    except httpx.TimeoutException as exc:
        raise LeaseTimeout(f"okuro-gpu did not answer within {timeout:.0f}s") from exc
    except httpx.TransportError as exc:
        raise OwnerUnavailable(f"okuro-gpu control socket {sock}: {exc}") from exc
    try:
        data = r.json()
    except ValueError:
        data = {"error": r.text}
    return r.status_code, data if isinstance(data, dict) else {"items": data}


def gpu_candidates(gpu: str = "any", known: Optional[list[int]] = None) -> list[int]:
    """``"any"`` → every GPU (``known``, default: detected); ``"1"`` / ``"0,1"``
    → those, in that order (best first)."""
    spec = str(gpu or "any").strip().lower()
    if spec in ("any", "", "*"):
        if known is None:
            from okuro.capability import capabilities

            known = sorted(int(g["index"]) for g in capabilities().get("gpus", []) or [])
        if not known:
            raise LeaseError("no GPU detected")
        return list(known)
    try:
        out = [int(x) for x in spec.split(",") if x.strip() != ""]
    except ValueError as exc:
        raise LeaseError(f"--gpu takes any, an index or a list (0,1), not {gpu!r}") from exc
    if not out:
        raise LeaseError(f"--gpu {gpu!r} names no GPU")
    return out


@dataclass
class Booking:
    """What a lease request books: ``gb`` per GPU (None = whole GPU) and why;
    ``per_gpu`` — a size of its own per card (measured profiles)."""
    gpus: list[int]
    gb: Optional[float]
    basis: str          # profile | requested | learned | whole GPU
    notes: list[str] = field(default_factory=list)
    per_gpu: dict = field(default_factory=dict)

    def body(self) -> dict:
        if self.gb is None:
            return {"gpus": list(self.gpus)}
        return {"options": [{str(g): round(float(self.per_gpu.get(g, self.gb)), 2)}
                            for g in self.gpus]}

    def describe(self) -> str:
        return ("whole GPU" if self.gb is None else f"{self.gb:.1f} GB") + f" ({self.basis})"


def profile_sizes(name: str, gpus: list[int], *, estimate: Optional[float] = None,
                  db_path=None, capacity: Optional[dict[int, float]] = None
                  ) -> tuple[Optional[dict[int, float]], str]:
    """R3 — ``({gpu: GB}, basis)`` for ``name`` on each candidate card: its
    MEASURED profile there + margin, else the largest estimate (samples
    learned before profiles, ``estimate`` = the typed GB) — profiles.booking,
    the one rule every booking follows. ``capacity`` = bookable GB per card:
    a learned size above it books it (K7 — a job that ran there never turns
    into a never-fits); a typed size above it stays (plan_booking drops that
    card). ``(None, why)`` when nothing is measured or typed for any card
    (the caller books the whole GPU)."""
    try:
        from okuro.inference.broker import _default_db_path
        from okuro.inference.profiles import booking, device_of, placement_of, store_for

        db = db_path if db_path is not None else _default_db_path()
        store = store_for(db)
        out: dict[int, float] = {}
        why: list[str] = []
        for g in gpus:
            plan = booking(store, str(name), placement_of([g]), device_of(g), estimate=estimate,
                           estimate_basis="requested", db_path=db,
                           cap_gb=(capacity or {}).get(int(g)))
            if plan.source == "none":
                continue
            out[int(g)] = plan.gb
            why.append(f"gpu{int(g)} {plan.basis}")
    except Exception:  # noqa: BLE001 — no store: the typed size / whole GPU, as before
        log.debug("profile of %s unreadable", name, exc_info=True)
        return None, "profiles unreadable"
    if not out:
        return None, "nothing measured or requested"
    return out, "; ".join(why)


def plan_booking(name: str, gpus: list[int], *, vram_gb: Optional[float] = None,
                 learned: Optional[dict] = None, headroom_gb: float = 2.0,
                 capacity: Optional[dict[int, float]] = None,
                 per_gpu: Optional[dict[int, float]] = None, per_gpu_basis: str = "") -> Booking:
    """The booking for ``name`` on ``gpus`` (best first).

    ``per_gpu`` (:func:`profile_sizes`: the measured profile per card, else
    its largest estimate) wins; else ``vram_gb`` (requested); else a learned
    peak (``{p95_gb, n}``) + headroom; else the whole GPU. ``capacity`` =
    bookable GB per GPU (capacity − headroom): a size above a GPU's drops
    that GPU with a note, above every candidate it is refused (K7 — never a
    silent permanent wait); a learned size is capped to the largest
    candidate."""
    cap = {int(k): float(v) for k, v in (capacity or {}).items()}
    notes: list[str] = []
    if per_gpu:
        sized = {int(g): float(v) for g, v in per_gpu.items() if int(g) in {int(x) for x in gpus}}
        fits = [g for g in gpus if g in sized and (g not in cap or sized[g] <= cap[g] + 1e-6)]
        for g in gpus:
            if g in sized and g not in fits:
                notes.append(f"gpu{g} dropped: {sized[g]:.1f} GB > its bookable {cap[g]:.1f} GB")
        if not fits:
            raise LeaseNeverFits(
                f"{name}: can never fit — "
                + ", ".join(f"gpu{g} needs {sized[g]:.1f} GB, bookable {cap.get(g, 0.0):.1f} GB"
                            for g in gpus if g in sized))
        return Booking(list(fits), round(max(sized[g] for g in fits), 2),
                       f"profile: {per_gpu_basis}" if per_gpu_basis else "profile", notes,
                       per_gpu={g: round(sized[g], 2) for g in fits})
    if vram_gb is not None:
        gb = float(vram_gb)
        if gb <= 0:
            raise LeaseError(f"--vram must be > 0 GB, not {vram_gb}")
        basis = "requested"
    elif learned and float(learned.get("p95_gb") or 0) > 0:
        gb = round(float(learned["p95_gb"]) + float(headroom_gb), 2)
        basis = f"learned p95 {float(learned['p95_gb']):.1f} GB + {headroom_gb:.1f} over {learned.get('n', '?')} run(s)"
        known = [cap[g] for g in gpus if g in cap]
        if known and gb > max(known):
            notes.append(f"learned booking {gb:.1f} GB capped at {max(known):.1f} GB (largest GPU)")
            gb = round(max(known), 2)
    else:
        return Booking(list(gpus), None, "whole GPU — no peak learned for this name yet")
    if cap:
        fits = [g for g in gpus if g not in cap or gb <= cap[g] + 1e-6]
        for g in gpus:
            if g not in fits:
                notes.append(f"gpu{g} dropped: {gb:.1f} GB > its bookable {cap[g]:.1f} GB")
        if not fits:
            raise LeaseNeverFits(
                f"{name}: {gb:.1f} GB can never fit — "
                + ", ".join(f"gpu{g} bookable {cap[g]:.1f} GB" for g in gpus if g in cap))
        gpus = fits
    return Booking(list(gpus), round(gb, 2), basis, notes)


def bookable_capacity(headroom_gb: float = 2.0) -> dict[int, float]:
    """GB a lease can book per GPU when the card is empty (capacity minus the
    display reserve minus the broker's headroom)."""
    from okuro.capability import capabilities

    out = {}
    for g in capabilities().get("gpus", []) or []:
        out[int(g["index"])] = round(float(g.get("vram_gb") or 0) - float(g.get("reserve_gb") or 0)
                                     - float(headroom_gb), 2)
    return out


def learned_peak(name: str) -> Optional[dict]:
    try:
        from okuro.inference.gpu_peaks import PeakBook

        return PeakBook().learned(name)
    except Exception:  # noqa: BLE001 — no store: book whole GPU
        log.debug("learned peak of %s unreadable", name, exc_info=True)
        return None


def acquire(name: str, *, gpu: str = "any", vram_gb: Optional[float] = None,
            wait_s: float = DEFAULT_WAIT_S, holder_pid: Optional[int] = None,
            ttl_s: float = HEARTBEAT_TTL_S, priority: str = "background",
            booking: Optional[Booking] = None, socket_path=None) -> dict:
    """Wait for a lease; returns the lease dict plus ``booking`` (its plan).
    Raises :class:`LeaseTimeout`, :class:`LeaseNeverFits`,
    :class:`OwnerUnavailable` or :class:`LeaseError`."""
    if booking is None:
        cands = gpu_candidates(gpu)
        # R3: the measured profile per card beats the typed vram_gb (p0 S1-10)
        cap = bookable_capacity()
        per, why = profile_sizes(name, cands, estimate=vram_gb, capacity=cap)
        booking = plan_booking(name, cands, vram_gb=vram_gb, per_gpu=per, per_gpu_basis=why,
                               capacity=cap)
    body = dict(booking.body(), model=name, priority=priority, wait_s=float(wait_s),
                ttl_s=float(ttl_s), holder_pid=int(holder_pid or os.getpid()))
    status, data = owner_call("POST", "/v1/gpu/leases", body, timeout=float(wait_s) + 60.0,
                              socket_path=socket_path)
    if status == 200:
        return dict(data, booking={"gb": booking.gb, "basis": booking.basis,
                                   "notes": booking.notes})
    msg = str(data.get("error") or f"HTTP {status}")
    kind = data.get("kind")
    if kind == "never_fits":
        raise LeaseNeverFits(msg, status=status, body=data)
    if kind == "skipped":
        raise LeaseSkipped(msg, status=status, body=data)
    if kind == "timeout" or (status == 409 and float(wait_s) > 0):
        raise LeaseTimeout(msg, status=status, body=data)
    raise LeaseError(msg, status=status, body=data)


def heartbeat(lease_id: str, *, socket_path=None) -> bool:
    status, _ = owner_call("POST", f"/v1/gpu/leases/{lease_id}/heartbeat", socket_path=socket_path)
    return status == 200


def release(lease_id: str, *, socket_path=None) -> bool:
    status, _ = owner_call("DELETE", f"/v1/gpu/leases/{lease_id}", socket_path=socket_path)
    return status == 200


def lease_unit_name(lease_id: str) -> str:
    return f"{UNIT_PREFIX}{lease_id}"


def lease_env(lease: dict, base: Optional[dict] = None) -> dict:
    """The environment a leased job runs with: only the granted GPU visible,
    numbered like nvidia-smi (PCI bus order), and the lease named."""
    env = dict(os.environ if base is None else base)
    gpus = [int(g) for g in (lease.get("gpus") or [lease.get("gpu_index")]) if g is not None]
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    env["CUDA_VISIBLE_DEVICES"] = ",".join(str(g) for g in gpus)
    env["OKURO_LEASE_ID"] = str(lease["lease_id"])
    env["OKURO_GPU"] = ",".join(str(g) for g in gpus)
    return env


class GpuLease:
    """``with GpuLease("my-tool", gpu="1", vram_gb=8) as lease:`` — acquire
    (waiting in the queue), heartbeat while the block runs, release on exit
    (also on an exception). ``lease.gpu`` is the granted GPU index,
    ``lease.env()`` the environment for a child process."""

    def __init__(self, name: str, *, gpu: str = "any", vram_gb: Optional[float] = None,
                 wait_s: float = DEFAULT_WAIT_S, priority: str = "background",
                 holder_pid: Optional[int] = None, heartbeat_s: float = 60.0, socket_path=None):
        self.name = name
        self.kw = dict(gpu=gpu, vram_gb=vram_gb, wait_s=wait_s, priority=priority,
                       holder_pid=holder_pid, ttl_s=HEARTBEAT_TTL_S, socket_path=socket_path)
        self.heartbeat_s = float(heartbeat_s)
        self.socket_path = socket_path
        self.lease: Optional[dict] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def lease_id(self) -> Optional[str]:
        return (self.lease or {}).get("lease_id")

    @property
    def gpu(self) -> Optional[int]:
        return None if self.lease is None else int(self.lease["gpu_index"])

    def env(self, base: Optional[dict] = None) -> dict:
        return lease_env(self.lease or {}, base)

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            try:
                if not heartbeat(self.lease_id, socket_path=self.socket_path):
                    log.warning("lease %s: heartbeat refused (lease gone)", self.lease_id)
            except LeaseError as exc:
                log.warning("lease %s: heartbeat failed: %s", self.lease_id, exc)

    def __enter__(self) -> "GpuLease":
        self.lease = acquire(self.name, **self.kw)
        self._thread = threading.Thread(target=self._beat, name=f"lease-{self.lease_id}",
                                        daemon=True)
        self._thread.start()
        return self

    def close(self) -> bool:
        self._stop.set()
        if self.lease is None:
            return False
        try:
            return release(self.lease_id, socket_path=self.socket_path)
        except LeaseError as exc:
            log.warning("lease %s: release failed (%s) — the holder reaper ends it", self.lease_id, exc)
            return False

    def __exit__(self, *exc) -> None:
        self.close()


__all__ = ["Booking", "DEFAULT_WAIT_S", "GpuLease", "HEARTBEAT_TTL_S", "HOLDER_TTL_S", "LABEL",
           "LeaseError", "LeaseNeverFits", "LeaseSkipped", "LeaseTimeout", "OwnerUnavailable", "UNIT_PREFIX",
           "acquire", "bookable_capacity", "gpu_candidates", "heartbeat", "learned_peak",
           "lease_env", "lease_unit_name", "owner_call", "plan_booking", "profile_sizes", "release"]
