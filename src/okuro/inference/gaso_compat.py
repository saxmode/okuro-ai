# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: GASO stand-in — okuro answers the legacy GPU arbiter's HTTP
#          protocol (routes, bodies, status codes, JSON shapes) on its port so
#          the tools that lease GPUs through it keep working unchanged, while
#          every lease is an okuro broker lease (exclusive whole-GPU). The
#          legacy kill paths are replaced by targeted governor actions.
# index:
#   class GasoCompat (state: gaso_leases table; names ↔ device ids)
#     acquire / release / kill / cleanup / lease_json / gpus / queue / history
#     monitor_tick (sync ended broker leases, run the lease's release_hook)
#   def build_app   (Starlette app — the protocol surface)
# AGENT_HEADER_END -->
"""GASO protocol stand-in over okuro's broker.

Protocol (the legacy daemon's routes, reproduced exactly):

======  ================================  =====================================
POST    /api/v1/acquire                   200 lease · 400 {"error"} · 409 {"error"}
                                          (night skip, P5: 409 {"error", "kind":
                                          "skipped", "skipped": true, "explain"})
POST    /api/v1/release/{lease_id}        200 lease · 404 {"error"}
GET     /api/v1/leases                    200 [lease]  (active only)
GET     /api/v1/leases/{lease_id}         200 lease · 404 {"error": "Lease not found"}
POST    /api/v1/kill/{lease_id}           200 lease · 404 {"error"}
GET     /api/v1/gpus                      200 [gpu state]
GET     /api/v1/queue                     200 [queue entry]
POST    /api/v1/cleanup/{gpu_name}        200 {"gpu", "cleaned"} · 400 {"error"}
GET     /api/v1/history?limit=N           200 [lease]
GET     /health                           200 {"status": "ok", ...}
POST    /api/v1/legacy                    status | cleanup · 400 {"error"}
======  ================================  =====================================

Mapping to okuro (deliberate deviations, all toward "never kill"):

- a lease is an EXCLUSIVE broker lease on the named GPU (``prefer`` then
  ``fallback``) — unless the name has a learned VRAM peak: then it books that
  peak + headroom and shares the card (P5, sized by default), holder = ``caller_pid`` (released 60 s after it dies, like
  the legacy reaper), TTL = ``timeout`` (default 7200 s) from acquisition;
- "GPU not free" is answered by the governor (free a governed tenant such as
  ComfyUI through its own endpoint) and otherwise by WAITING — never by
  killing every compute process on the card;
- ``katana`` jumps the queue (interactive priority) but never preempts a
  running lease; ``kill`` / ``release`` end the lease and run the lease's own
  ``release_hook`` — they do not signal the caller's process tree;
- ``cleanup`` stops idle okuro engines and frees governed tenants on that
  GPU; everything else is left alone and ``cleaned`` reports the free bar.

GPU names come from ``conventions.gpus`` (``[{id, name}]``), overridable by
``conventions.gpu.gaso_compat.names``.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import sqlite3
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from okuro.inference.broker import (BACKGROUND, INTERACTIVE, STANDING_PREFIX, Broker,
                                    BrokerRejection, BrokerSkipped)
from okuro.inference.ledger_con import ClosingConnection

log = logging.getLogger("okuro.inference.gaso_compat")

DEFAULT_TIMEOUT_S = 7200
_WAIT_FOREVER_S = 10 * 365 * 24 * 3600.0
_DEFAULT_INTERACTIVE = ("tm-openai-gateway*",)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gaso_leases (
    lease_id     TEXT PRIMARY KEY,
    broker_lease TEXT NOT NULL DEFAULT '',
    name         TEXT NOT NULL,
    gpu_name     TEXT NOT NULL,
    device_id    INTEGER NOT NULL,
    status       TEXT NOT NULL,
    priority     TEXT NOT NULL DEFAULT 'normal',
    acquired_at  TEXT,
    released_at  TEXT,
    timeout      INTEGER NOT NULL DEFAULT 7200,
    caller_pid   INTEGER,
    purpose      TEXT,
    release_hook TEXT,
    requested_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_gaso_status ON gaso_leases(status);
"""


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or datetime.now(timezone.utc)).isoformat()


def gpu_names_from_conventions(conv: Optional[dict] = None) -> dict[str, int]:
    """``{name: device_id}`` — ``gpu.gaso_compat.names`` wins, else
    ``conventions.gpus`` (``[{id, name}]``), else ``GPU0``/``GPU1``…"""
    from okuro.inference.gpu_governor import _conv

    names = _conv("gpu.gaso_compat.names", None, conv)
    if isinstance(names, dict) and names:
        return {str(v): int(k) for k, v in names.items()}
    out = {}
    for g in _conv("gpus", [], conv) or []:
        if isinstance(g, dict) and g.get("name") is not None and g.get("id") is not None:
            out[str(g["name"])] = int(g["id"])
    return out


def nvidia_smi_state(device_id: int) -> dict:
    """``{vram_total_mb, vram_used_mb, vram_free_mb, gpu_utilization, temperature}``
    — from this process's NVML session, else one ``nvidia-smi -i N`` call.
    Raises when the GPU cannot be read (the caller skips that GPU)."""
    from okuro.system import nvml

    rows = nvml.readings()
    if rows is not None:
        for r in rows:
            if r.index == int(device_id):
                return {"vram_total_mb": r.total_mib, "vram_used_mb": r.used_mib,
                        "vram_free_mb": r.free_mib, "gpu_utilization": int(r.util_pct or 0),
                        "temperature": int(r.temperature_c or 0)}
        raise LookupError(f"no GPU with index {device_id}")
    out = subprocess.run(
        ["nvidia-smi", "-i", str(int(device_id)),
         "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
         "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=15, check=True).stdout
    p = [x.strip() for x in out.strip().split(",")]
    return {"vram_total_mb": int(p[0]), "vram_used_mb": int(p[1]), "vram_free_mb": int(p[2]),
            "gpu_utilization": int(p[3]), "temperature": int(p[4])}


class GasoSkipped(LookupError):
    """The night rule (P5) skipped this request — answered 409 like any "no
    GPU" (the protocol's clients know 409), with ``skipped`` and ``explain``."""

    def __init__(self, message: str, explain: Optional[dict] = None):
        super().__init__(message)
        self.explain = explain or {}


class GasoCompat:
    def __init__(
        self,
        broker: Optional[Broker] = None,
        *,
        names: Optional[dict[str, int]] = None,
        governor=None,
        smi: Optional[Callable[[int], dict]] = None,
        interactive: Optional[tuple] = None,
        service: str = "gaso",
        default_timeout_s: int = DEFAULT_TIMEOUT_S,
        hook_caller: Optional[Callable[[dict, str], dict]] = None,
        sizer: Optional[Callable[[str, list], tuple]] = None,
        reclaimer: Optional[Callable[..., dict]] = None,
    ):
        self.broker = broker or Broker()
        self.names = dict(names) if names is not None else gpu_names_from_conventions()
        self.by_id = {v: k for k, v in self.names.items()}
        self.governor = governor
        self._smi = smi or nvidia_smi_state
        self.interactive = tuple(interactive if interactive is not None else _DEFAULT_INTERACTIVE)
        self.service = service
        self.default_timeout_s = int(default_timeout_s)
        self._hook_caller = hook_caller
        #: N3 (P5) — ``sizer(model_id, gpus) -> (options | None, basis)``: a
        #: name with a learned VRAM peak books the peak, not the whole card
        self._sizer = sizer
        #: the GPU owner's reclaim (GpuService.reclaim): ``/cleanup`` releases
        #: what is idle by the same rule as ``okuro gpu reclaim`` (runtimes
        #: too); without it (a bare stand-in) the governor's engine + tenant half
        self._reclaimer = reclaimer
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)

    # ---- state -----------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.broker.db_path), timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        return con

    def _row(self, lease_id: str) -> Optional[sqlite3.Row]:
        with self._connect() as con:
            return con.execute("SELECT * FROM gaso_leases WHERE lease_id=?", (lease_id,)).fetchone()

    @staticmethod
    def lease_json(r) -> dict:
        hook = None
        if r["release_hook"]:
            try:
                hook = json.loads(r["release_hook"])
            except ValueError:
                hook = None
        return {
            "lease_id": r["lease_id"], "name": r["name"], "gpu": r["gpu_name"],
            "device_id": r["device_id"], "status": r["status"], "priority": r["priority"],
            "acquired_at": r["acquired_at"], "released_at": r["released_at"],
            "timeout": r["timeout"], "caller_pid": r["caller_pid"], "purpose": r["purpose"],
            "release_hook": hook,
        }

    def _device(self, name: str) -> int:
        if name not in self.names:
            raise ValueError(f"Unknown GPU: {name}")
        return self.names[name]

    def _priority(self, name: str, katana: bool) -> str:
        if katana or any(fnmatch.fnmatch(name or "", p) for p in self.interactive):
            return INTERACTIVE
        return BACKGROUND

    # ---- acquire / release / kill ----------------------------------------
    def acquire(self, body: dict, *, should_continue: Optional[Callable[[], bool]] = None) -> dict:
        """The protocol's acquire. Raises ValueError (→400) or LookupError
        (→409, "No GPU available ...")."""
        requested_at = _iso()
        prefer = body.get("prefer")
        if not prefer:
            raise ValueError("Missing 'prefer' field")
        fallback = body.get("fallback")
        order = [self._device(prefer)]
        if fallback:
            order.append(self._device(fallback))
        name = body.get("name", "unnamed")
        katana = bool(body.get("katana", False))
        wait = bool(body.get("wait", False))
        timeout = int(body.get("timeout") or self.default_timeout_s)
        caller_pid = body.get("caller_pid")
        caller_pid = int(caller_pid) if caller_pid not in (None, "") else None
        hook = body.get("release_hook")
        pid_ok = (lambda: self.broker._pid_alive(caller_pid)) if caller_pid else (lambda: True)

        def keep_waiting() -> bool:
            return pid_ok() and (should_continue() if should_continue else True)

        options, exclusive = order, True
        if self._sizer is not None:
            try:
                sized, basis = self._sizer(f"gaso:{name}", order)
            except Exception:  # noqa: BLE001 — sizing never refuses a request: whole GPU
                log.exception("sizing %s failed — whole GPU", name)
                sized = None
            if sized is not None:
                options, exclusive = sized, False
                log.info("%s books its learned peak (%s), not the whole GPU", name, basis)
        try:
            lease = self.broker.acquire(
                f"gaso:{name}", options, exclusive=exclusive, tier="burst",
                priority=self._priority(name, katana), caller=f"gaso:{name}",
                ttl_s=float(timeout), timeout_s=_WAIT_FOREVER_S if wait else 0.0,
                loading=False, holder_pid=caller_pid, should_continue=keep_waiting)
        except BrokerSkipped as exc:
            raise GasoSkipped(str(exc), (exc.queue or {}).get("explain")) from exc
        except BrokerRejection as exc:
            if wait:
                raise LookupError(f"Wait abandoned (prefer={prefer}, fallback={fallback}): "
                                  f"{exc.queue.get('reason', exc)}") from exc
            raise LookupError(f"No GPU available (prefer={prefer}, fallback={fallback})") from exc
        gid = uuid.uuid4().hex[:8]
        with self._connect() as con:
            con.execute(
                "INSERT INTO gaso_leases (lease_id, broker_lease, name, gpu_name, device_id, status, "
                "priority, acquired_at, released_at, timeout, caller_pid, purpose, release_hook, "
                "requested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (gid, lease.lease_id, name, self.by_id.get(lease.gpu_index, str(lease.gpu_index)),
                 lease.gpu_index, "active", "katana" if katana else "normal", _iso(), None, timeout,
                 caller_pid, body.get("purpose"), json.dumps(hook) if hook else None, requested_at))
        log.info("granted %s on %s to %r (okuro lease %s)", gid, self.by_id.get(lease.gpu_index),
                 name, lease.lease_id)
        return self.lease_json(self._row(gid))

    def _end(self, lease_id: str, status: str, *, require_active: bool) -> dict:
        with self._lock:
            r = self._row(lease_id)
            if r is None:
                raise LookupError(f"Lease not found: {lease_id}")
            if require_active and r["status"] != "active":
                raise LookupError(f"Lease {lease_id} is not active (status={r['status']})")
            if r["status"] == "active":
                self._run_hook(r, why=status)
            if r["broker_lease"]:
                self.broker.release(r["broker_lease"])
            with self._connect() as con:
                con.execute("UPDATE gaso_leases SET status=?, released_at=? WHERE lease_id=?",
                            (status, _iso(), lease_id))
            return self.lease_json(self._row(lease_id))

    def release(self, lease_id: str) -> dict:
        return self._end(lease_id, "released", require_active=True)

    def kill(self, lease_id: str) -> dict:
        return self._end(lease_id, "killed", require_active=False)

    def _run_hook(self, r, *, why: str) -> Optional[dict]:
        """The lease's own release_hook (the caller asked for it), only when the
        GPU still holds more than the free bar — the legacy order."""
        if not r["release_hook"]:
            return None
        try:
            hook = json.loads(r["release_hook"])
        except ValueError:
            return None
        if self._free_enough(int(r["device_id"])):
            return None
        if self._hook_caller is not None:
            return self._hook_caller(hook, why)
        if self.governor is not None:
            return self.governor.call_hook(hook, gpu=int(r["device_id"]), tenant=r["name"], why=why)
        return None

    def _free_enough(self, device_id: int) -> bool:
        used = self.broker._foreign_used().get(int(device_id), 0.0)
        return used <= self.broker.exclusive_free_gb

    # ---- cleanup / reports -----------------------------------------------
    def cleanup(self, gpu_name: str) -> bool:
        dev = self._device(gpu_name)
        if self._reclaimer is not None:
            self._reclaimer([dev])
        elif self.governor is not None:
            self.governor.free_gpu(dev)
        return self._free_enough(dev)

    def gpus(self) -> list[dict]:
        out = []
        queue = self.broker.queue_report()
        active_okuro = self.broker.active_leases()
        for name, dev in self.names.items():
            try:
                st = self._smi(dev)
            except Exception as exc:  # noqa: BLE001 — the legacy daemon skipped such a GPU
                log.error("Failed to get state for GPU %s: %s", name, exc)
                continue
            with self._connect() as con:
                r = con.execute("SELECT * FROM gaso_leases WHERE device_id=? AND status='active' "
                                "ORDER BY acquired_at LIMIT 1", (dev,)).fetchone()
            active = self.lease_json(r) if r is not None else None
            if active is None:
                # an okuro-native lease holds this GPU: show it, do not pretend "free"
                # (a standing lease only records an okuro service's resident
                # VRAM — it does not hold the GPU, gpu_booking)
                native = next((ln for ln in active_okuro if ln.gpu_index == dev
                               and not ln.model_id.startswith(STANDING_PREFIX)), None)
                if native is not None:
                    active = {
                        "lease_id": native.lease_id, "name": f"okuro:{native.model_id}", "gpu": name,
                        "device_id": dev, "status": "active", "priority": "normal",
                        "acquired_at": _iso(datetime.fromtimestamp(native.created_at, timezone.utc)),
                        "released_at": None, "timeout": int(native.ttl_s),
                        "caller_pid": native.holder_pid or None,
                        "purpose": f"okuro {native.caller}".strip(), "release_hook": None,
                    }
            out.append({"name": name, "device_id": dev, **st, "active_lease": active,
                        "queue_depth": sum(1 for w in queue if dev in w["gpus"])})
        return out

    def queue(self) -> list[dict]:
        out = []
        for w in self.broker.queue_report():
            base = str(w.get("ticket_id") or "")[:8]
            for n, dev in enumerate(w["gpus"]):
                out.append({
                    "lease_id": base if n == 0 else f"{base}_fb",
                    "name": str(w["model_id"]).removeprefix("gaso:"),
                    "gpu_name": self.by_id.get(dev, str(dev)),
                    "priority": "katana" if w["priority"] == INTERACTIVE else "normal",
                    "queued_at": _iso(datetime.fromtimestamp(float(w.get("enqueued_at") or 0),
                                                             timezone.utc)),
                })
        return out

    def leases(self) -> list[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM gaso_leases WHERE status='active'").fetchall()
        return [self.lease_json(r) for r in rows]

    def waits(self, since_iso: str = "") -> list[dict]:
        """Per granted lease: requested → acquired seconds (measurement only;
        not part of the protocol)."""
        with self._connect() as con:
            rows = con.execute("SELECT name, gpu_name, requested_at, acquired_at, released_at, status "
                               "FROM gaso_leases WHERE acquired_at >= ? ORDER BY acquired_at",
                               (since_iso,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["wait_s"] = round((datetime.fromisoformat(r["acquired_at"])
                                     - datetime.fromisoformat(r["requested_at"])).total_seconds(), 1)
                d["held_s"] = round((datetime.fromisoformat(r["released_at"])
                                     - datetime.fromisoformat(r["acquired_at"])).total_seconds(), 1) \
                    if r["released_at"] else None
            except (TypeError, ValueError):
                d["wait_s"] = d["held_s"] = None
            out.append(d)
        return out

    def history(self, limit: int = 20) -> list[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM gaso_leases ORDER BY acquired_at DESC LIMIT ?",
                               (int(limit),)).fetchall()
        return [self.lease_json(r) for r in rows]

    def lease(self, lease_id: str) -> Optional[dict]:
        r = self._row(lease_id)
        return self.lease_json(r) if r is not None else None

    # ---- monitor -----------------------------------------------------------
    def monitor_tick(self) -> list[str]:
        """Reap (TTL / dead holder) in the broker, then mirror every ended
        broker lease into the protocol state and run its release_hook."""
        self.broker.reap()
        ended = []
        with self._connect() as con:
            rows = con.execute(
                "SELECT g.*, l.state AS broker_state FROM gaso_leases g "
                "LEFT JOIN leases l ON l.lease_id=g.broker_lease WHERE g.status='active'").fetchall()
        for r in rows:
            state = r["broker_state"]
            if state == "active":
                continue
            status = {"expired": "expired", "evicted": "killed"}.get(state or "", "released")
            self._run_hook(r, why=f"auto-{status}")
            with self._connect() as con:
                con.execute("UPDATE gaso_leases SET status=?, released_at=? WHERE lease_id=? "
                            "AND status='active'", (status, _iso(), r["lease_id"]))
            log.warning("lease %s (%s) ended: %s", r["lease_id"], r["name"], status)
            ended.append(r["lease_id"])
        return ended


# ---- HTTP surface -------------------------------------------------------------

def build_app(compat: GasoCompat, *, monitor_s: float = 10.0):
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    def err(msg: str, code: int) -> JSONResponse:
        return JSONResponse({"error": msg}, status_code=code)

    async def _body(request: Request):
        raw = await request.body()
        if not raw:
            return {}
        return json.loads(raw)

    async def acquire(request: Request):
        try:
            body = await _body(request)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return err("Invalid JSON body", 400)
        gone = threading.Event()

        async def watch():
            while not gone.is_set():
                if await request.is_disconnected():
                    gone.set()
                    return
                await asyncio.sleep(1.0)

        watcher = asyncio.create_task(watch()) if body.get("wait") else None
        try:
            lease = await asyncio.to_thread(compat.acquire, body,
                                            should_continue=lambda: not gone.is_set())
            return JSONResponse(lease)
        except ValueError as exc:
            return err(str(exc), 400)
        except GasoSkipped as exc:
            return JSONResponse({"error": str(exc), "kind": "skipped", "skipped": True,
                                 "explain": exc.explain}, status_code=409)
        except LookupError as exc:
            return err(str(exc), 409)
        finally:
            gone.set()
            if watcher is not None:
                watcher.cancel()

    async def release(request: Request):
        try:
            return JSONResponse(await asyncio.to_thread(compat.release, request.path_params["lease_id"]))
        except LookupError as exc:
            return err(str(exc), 404)

    async def kill(request: Request):
        try:
            return JSONResponse(await asyncio.to_thread(compat.kill, request.path_params["lease_id"]))
        except LookupError as exc:
            return err(str(exc), 404)

    async def leases(request: Request):
        return JSONResponse(await asyncio.to_thread(compat.leases))

    async def lease_detail(request: Request):
        lease = await asyncio.to_thread(compat.lease, request.path_params["lease_id"])
        if lease is None:
            return err("Lease not found", 404)
        return JSONResponse(lease)

    async def gpus(request: Request):
        return JSONResponse(await asyncio.to_thread(compat.gpus))

    async def queue(request: Request):
        return JSONResponse(await asyncio.to_thread(compat.queue))

    async def cleanup(request: Request):
        name = request.path_params["gpu_name"]
        try:
            cleaned = await asyncio.to_thread(compat.cleanup, name)
        except ValueError as exc:
            return err(str(exc), 400)
        return JSONResponse({"gpu": name, "cleaned": cleaned})

    async def history(request: Request):
        try:
            limit = int(request.query_params.get("limit", "20"))
        except ValueError:
            limit = 20
        return JSONResponse(await asyncio.to_thread(compat.history, limit))

    async def health(request: Request):
        return JSONResponse({"status": "ok", "service": compat.service, "pid": os.getpid(),
                             "timestamp": _iso(), "provider": "okuro"})

    async def legacy(request: Request):
        try:
            body = await _body(request)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return err("Invalid JSON", 400)
        action = body.get("action", "")
        if action == "status":
            return JSONResponse({"gpus": await asyncio.to_thread(compat.gpus)})
        if action == "cleanup":
            try:
                ok = await asyncio.to_thread(compat.cleanup, body.get("gpu", ""))
            except ValueError as exc:
                return err(str(exc), 400)
            return JSONResponse({"status": "ok" if ok else "failed"})
        return err(f"Unknown action: {action}", 400)

    @asynccontextmanager
    async def lifespan(app):
        async def loop():
            while True:
                try:
                    await asyncio.to_thread(compat.monitor_tick)
                except Exception:  # noqa: BLE001 — monitoring never stops serving
                    log.exception("monitor tick failed")
                await asyncio.sleep(monitor_s)

        task = asyncio.create_task(loop()) if monitor_s > 0 else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    return Starlette(routes=[
        Route("/api/v1/acquire", acquire, methods=["POST"]),
        Route("/api/v1/release/{lease_id}", release, methods=["POST"]),
        Route("/api/v1/leases", leases, methods=["GET"]),
        Route("/api/v1/leases/{lease_id}", lease_detail, methods=["GET"]),
        Route("/api/v1/kill/{lease_id}", kill, methods=["POST"]),
        Route("/api/v1/gpus", gpus, methods=["GET"]),
        Route("/api/v1/queue", queue, methods=["GET"]),
        Route("/api/v1/cleanup/{gpu_name}", cleanup, methods=["POST"]),
        Route("/api/v1/history", history, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/api/v1/legacy", legacy, methods=["POST"]),
    ], lifespan=lifespan)


__all__ = ["DEFAULT_TIMEOUT_S", "GasoCompat", "GasoSkipped", "build_app", "gpu_names_from_conventions",
           "nvidia_smi_state"]
