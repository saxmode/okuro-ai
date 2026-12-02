# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The DOOR — okuro owns a runtime's fixed host port with a small
#          HTTP/1.1 reverse proxy. The first request starts the runtime
#          (lease → start → health) while the caller waits (bounded); every
#          request resets its idle clock and counts as in flight. HTTP framing
#          by h11 on both sides, so streaming, chunked/large uploads, long
#          requests and WebSocket upgrades (raw pipe after 101) pass unchanged.
# index:
#   class Gate          (one shared start per runtime; fast path when ready)
#   class Door          (asyncio server: per-connection relay)
#     _serve_conn / _one_exchange / _find_caller (who sends a load: looked up BEFORE
#     its admission, its unit goes into it — the writing guard; a read only when it
#     waits for a start: _unit_of) / _note_caller / _pipe_raw / _error
#   class _Waiter         (a request waiting at a Gate: hang-up probe + its unit; a
#                          shared start is asked for every waiter's unit)
#   def bind_door       (listening socket; loopback unless configured)
# AGENT_HEADER_END -->
"""On-demand door for a runtime.

Per client connection: read a request head (h11 server side) → count it in
flight → wait until the runtime is ready (:class:`Gate`) → relay it to the
upstream (h11 client side) while the response streams back. Keep-alive is kept
on both sides. A ``101 Switching Protocols`` answer turns the connection into a
raw two-way pipe (a WebSocket is open until either side closes it). The door
never buffers a body; back-pressure is the socket's.

When the runtime cannot be made ready the caller gets ``503`` with a JSON
reason and ``Retry-After`` — never ``connection refused``. The JSON carries
``kind`` (``unavailable`` | ``skipped``) and ``explain`` (who holds the GPU,
P5). A scheduled caller sends ``X-Okuro-Priority: background``: at night,
with user programs holding the GPU, its start is skipped at once — ``503``,
``kind: skipped``, header ``X-Okuro-Skipped: 1``, no ``Retry-After``.

A load that knows its job names it: ``X-Okuro-Job: <engine or workflow>``
and, optionally, ``X-Okuro-Need-GB: <GB it plans to load>``. The runtime's
lease then grows to that job's need (max of the declared GB and the job's
learned peak + headroom) through admission BEFORE the request is relayed;
refused, the request never reaches the runtime (503 as above). A load
without them grows to the runtime's configured / learned plan, as before.
Only a load grows: a grow-method request outside the runtime's
``load_paths`` (ComfyUI: anything but ``/prompt`` — uploads, ``/interrupt``,
``/free``) passes like a read.

While a request waits for the runtime (its start, its load's growth), the
door watches the client connection: a client that hangs up gives its queue
place back — a shared start is abandoned once EVERY request waiting on it is
gone, its own growth at once (``should_continue``). The wait itself is
patient: one GPU-queue wait is bounded by the broker's deadline
(runtimes.queue_bound_s), not by a fixed door limit.

Nothing here blocks the event loop the whole GPU owner runs on (slotline
step 1): the readiness check (``Runtime.fast_ready`` reads the card's reach
and the learned peaks) and the caller lookup run on the owner's door pool,
a start or growth on its wait pool (``pools``, gpu_service.OwnerPools; the
loop's default executor when none is given).
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from typing import Optional

import h11

log = logging.getLogger("okuro.inference.runtime_door")

_READ = 64 * 1024
_MAX_HEAD = 256 * 1024
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


#: How often a waiting request looks whether its client is still there.
GONE_POLL_S = 0.5


class ClientGone(Exception):
    """The client hung up while its request waited for the runtime."""


def _gone_now(gone) -> bool:
    try:
        return bool(gone())
    except Exception:  # noqa: BLE001 — unreadable: the client counts as there
        return False


async def _await_or_gone(fut, gone, limit: Optional[float]) -> None:
    """Await ``fut`` (shielded) until it is done, ``limit`` s pass
    (asyncio.TimeoutError) or ``gone()`` says the client hung up (ClientGone)."""
    loop = asyncio.get_running_loop()
    end = None if limit is None else loop.time() + float(limit)
    shielded = asyncio.shield(fut)
    while True:
        step = GONE_POLL_S if end is None else max(0.0, min(GONE_POLL_S, end - loop.time()))
        done, _ = await asyncio.wait({shielded}, timeout=step)
        if done:
            return shielded.result()
        if _gone_now(gone):
            raise ClientGone("the client hung up while it waited")
        if end is not None and loop.time() >= end:
            raise asyncio.TimeoutError()


class _Waiter:
    """One request waiting at a :class:`Gate`: its hang-up probe and the unit
    that sent it (None: not known)."""

    __slots__ = ("gone", "unit")

    def __init__(self, gone, unit: Optional[str]):
        self.gone, self.unit = gone, unit


class Gate:
    """Makes one runtime ready for a request. Concurrent first requests share
    ONE start (a worker thread), the rest await it."""

    def __init__(self, runtime, *, wait_s: Optional[float] = None, pools=None):
        self.rt = runtime
        self.wait_s = wait_s
        #: gpu_service.OwnerPools (waits / door), or None: the default executor
        self.pools = pools
        self._task: Optional[asyncio.Future] = None
        #: every request waiting here now (:class:`_Waiter`: its hang-up probe
        #: and the unit that sent it)
        self._waiting: list = []

    def _someone_waits(self) -> bool:
        """The shared start's ``should_continue``: some request waiting on it
        still has its client. Empty = every one of them left because its
        client hung up (a request leaves before the start ends only then)."""
        return any(not _gone_now(w.gone) for w in list(self._waiting))

    def _waiting_units(self) -> set:
        """The shared start's ``caller_units``, read each GPU-queue round: the
        units of every request still waiting on it — while one of them writes
        prompts, the start never unloads what it writes with (the writing
        guard, R1)."""
        return {str(w.unit) for w in list(self._waiting) if w.unit and not _gone_now(w.gone)}

    def limit_s(self) -> Optional[float]:
        """How long a request waits for the SHARED start: its configured
        ``wait_s``, else the runtime's start budget and one patient queue wait
        (runtimes.queue_bound_s — the broker's cap unless the runtime sets
        ``queue_wait_s``) + 30 s."""
        if self.wait_s:
            return float(self.wait_s)
        from okuro.inference.runtimes import queue_bound_s, start_budget_s

        spec = self.rt.spec
        if not getattr(spec, "queue_wait_s", None):
            return None              # R6: a patient start is waited for while its client is there
        return queue_bound_s(spec) + start_budget_s(spec.start_timeout_s) + 30

    async def ready(self, method: str = "GET", priority: str = "interactive", *,
                    job: Optional[str] = None, need_gb: Optional[float] = None,
                    gone=None, work: Optional[str] = None,
                    caller_unit: Optional[str] = None, find_unit=None) -> None:
        """``priority`` of a start this request triggers: ``interactive``, or
        ``background`` when the caller says it is a scheduled job (header
        ``X-Okuro-Priority: background`` — skipped at night when user
        programs hold the GPU, P5). A start already under way is shared.
        ``job`` / ``need_gb``: what a load declares (its lease grows to it).
        ``gone()`` — True once this request's client hung up: it stops
        waiting (:class:`ClientGone`) and gives its queue place back.
        ``caller_unit`` — the systemd unit that sent the request: a load's own
        job admission carries it, and so does a start it waits for (the
        broker's writing guard). ``find_unit()`` (async, optional) looks the
        sender up when none was given and the request has to wait for a
        START — a read or an upload that starts the runtime is asked for too."""
        gone = gone or (lambda: False)
        if not await self._fast_ready(method, job, need_gb, work):
            me = _Waiter(gone, caller_unit)
            self._waiting.append(me)
            try:
                # the SHARED step: the runtime up (a start is one for every
                # waiting request) — never a load's job, which is admitted per
                # work below (R4). It is asked for the units of every request
                # waiting on it (_waiting_units), this one's included
                if not self._running():
                    if me.unit is None and find_unit is not None:
                        try:
                            me.unit = await find_unit()
                        except Exception:  # noqa: BLE001 — naming it never fails a request
                            me.unit = None
                    if self._task is None or self._task.done():
                        self._task = asyncio.ensure_future(self._off_loop(
                            "waits", self.rt.ensure_running, method="GET", priority=priority,
                            should_continue=self._someone_waits,
                            caller_units=self._waiting_units))
                    await _await_or_gone(self._task, gone, self.limit_s())
                # this load's own job: admitted by its work id before it is
                # relayed (also when it needs no growth)
                if not await self._fast_ready(method, job, need_gb, work):
                    own = asyncio.ensure_future(self._off_loop(
                        "waits", self.rt.ensure_running, method=method, priority=priority, job=job,
                        need_gb=need_gb, work=work, should_continue=lambda: not _gone_now(gone),
                        **({"caller_unit": caller_unit} if caller_unit else {})))
                    await _await_or_gone(own, gone, None)
            finally:
                self._waiting.remove(me)
        self.rt.note_request(method, job)

    def _running(self) -> bool:
        """The runtime is up and healthy (a read: no I/O, no lock)."""
        return bool(self.rt.fast_ready("GET"))

    async def _off_loop(self, pool: str, fn, *args, **kw):
        if self.pools is None:
            return await asyncio.to_thread(fn, *args, **kw)
        from okuro.inference.gpu_service import OwnerPools

        return await OwnerPools.run(getattr(self.pools, pool), fn, *args, **kw)

    async def _fast_ready(self, method: str, job, need_gb, work=None) -> bool:
        """``Runtime.fast_ready`` OFF the event loop: for a load it reads the
        card's reach (NVML, holder classification, the ledger) and a job's
        learned peak — measured up to seconds; on the loop it froze every
        door, the gateway and the status for that long (p0 S2-12)."""
        return bool(await self._off_loop("door", self.rt.fast_ready, method, job=job,
                                         need_gb=need_gb, work=work))


class Door:
    def __init__(self, runtime, *, host: Optional[str] = None, port: Optional[int] = None,
                 gate: Optional[Gate] = None, pools=None):
        self.rt = runtime
        addr = runtime.spec.door_addr() or ("127.0.0.1", 0)
        self.host = host or addr[0]
        self.port = int(port if port is not None else addr[1])
        self.pools = pools
        self.gate = gate or Gate(runtime, pools=pools)
        self.server: Optional[asyncio.AbstractServer] = None
        self.connections = 0

    async def start(self, sock: Optional[socket.socket] = None) -> asyncio.AbstractServer:
        sock = sock or bind_door(self.host, self.port)
        self.server = await asyncio.start_server(self._serve_conn, sock=sock, limit=_READ)
        self.port = sock.getsockname()[1]
        log.info("door for %s on %s:%d → %s", self.rt.spec.name, self.host, self.port,
                 self.rt.spec.upstream)
        return self.server

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    # ---- one client connection -----------------------------------------------
    async def _serve_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        _nodelay(writer)
        client = h11.Connection(h11.SERVER, max_incomplete_event_size=_MAX_HEAD)
        up: Optional[tuple] = None          # (reader, writer, h11.Connection)
        try:
            while True:
                event = await _next(client, reader)
                if isinstance(event, h11.ConnectionClosed) or event is None:
                    return
                if not isinstance(event, h11.Request):
                    return
                up, keep = await self._one_exchange(event, client, reader, writer, up)
                if not keep:
                    return
                if client.our_state is h11.MUST_CLOSE or client.their_state is h11.MUST_CLOSE:
                    return
                client.start_next_cycle()
        except (ConnectionError, asyncio.IncompleteReadError, h11.RemoteProtocolError) as exc:
            log.debug("door %s: client connection ended: %s", self.rt.spec.name, exc)
        except Exception:  # noqa: BLE001 — one connection never stops the door
            log.exception("door %s: connection failed", self.rt.spec.name)
        finally:
            self.connections -= 1
            if up is not None:
                _close(up[1])
            _close(writer)

    async def _one_exchange(self, req: h11.Request, client: h11.Connection,
                            reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                            up: Optional[tuple]) -> tuple[Optional[tuple], bool]:
        """Relay one request/response. Returns (upstream to reuse, keep client)."""
        method = req.method.decode("latin-1")
        priority = _priority(req.headers)
        job, need_gb = _job(req.headers)
        # R4: the load's JOB identity — the caller's work id (X-Okuro-Work),
        # else one of this request's own (admitted once, however many waits)
        work = _work(req.headers) or f"door:{self.rt.spec.name}:{next(_REQUEST_IDS)}"
        loading = method.upper() in self.rt.spec.grow_methods and \
            self.rt.spec.is_load(method, req.target.decode("latin-1"))
        # a request that loads nothing (ComfyUI /upload, /interrupt, ...) is
        # gated like a read: it never waits for the booking to grow
        if method.upper() in self.rt.spec.grow_methods and \
                not self.rt.spec.is_load(method, req.target.decode("latin-1")):
            method = "GET"
        self.rt.request_begin()
        counted = True
        # how the load's relay ended (R3, step 3a review B1): 'done' only for a
        # full answer below 400 — else its samples may only raise a profile
        outcome, status = "", 0
        waiting = getattr(self.rt, "admit_wait_begin", None)
        if waiting is not None:
            waiting()                # waiting at the door: no "work" for busy() (LB-2)
        caller: Optional[dict] = None
        try:
            try:
                try:
                    if loading:
                        # WHO sends this load (door_caller), BEFORE its
                        # admission: the broker's writing guard needs its unit
                        # (a list run's own picture never unloads what the run
                        # writes with while it writes — owner rule 2026-11-20);
                        # and a load like ComfyUI's /prompt answers at once and
                        # its client hangs up, so a lookup beside the relay
                        # finds the socket gone. Measured ~50 ms (1,440
                        # processes), capped at WALK_BUDGET_S, on the door pool
                        caller = await self._find_caller(writer)
                    unit = (caller or {}).get("unit")
                    await self.gate.ready(method, priority, job=job, need_gb=need_gb,
                                          gone=lambda: _peer_gone(reader, writer),
                                          **({"work": work} if loading else {}),
                                          **({"caller_unit": str(unit)} if loading and unit
                                             else {}),
                                          # a read / upload is named only if it
                                          # waits for a start (R1)
                                          **({} if loading else
                                             {"find_unit": lambda: self._unit_of(writer)}))
                finally:
                    if waiting is not None:
                        self.rt.admit_wait_end()
            except ClientGone:
                log.info("door %s: the client hung up while it waited — its place is given back",
                         self.rt.spec.name)
                return up, False
            except asyncio.TimeoutError:
                # the wait for its runtime outlived the door's patience: a GPU
                # wait (the caller asks again), never the work's own timeout
                from okuro.inference.wait_reason import GPU_WAIT

                await self._error(client, writer, 503, f"{self.rt.spec.name} did not become ready in time",
                                  retry_after=30, extra={"reason": GPU_WAIT})
                return up, False
            except Exception as exc:  # noqa: BLE001 — RuntimeUnavailable and friends
                from okuro.inference.wait_reason import RUNTIME_DOWN, reason_of

                skipped = bool(getattr(exc, "skipped", False))
                # a FAILED start (RuntimeStartFailed: start_failed / backing_off)
                # is told apart from "no GPU room": its kind, cause and the
                # start guard's remaining backoff as Retry-After
                kind = getattr(exc, "kind", None) or ("skipped" if skipped else "unavailable")
                await self._error(client, writer, 503, str(exc),
                                  retry_after=None if skipped
                                  else getattr(exc, "retry_after_s", None) or 30,
                                  extra={"kind": kind, "skipped": skipped,
                                         # THE wait-or-fail answer (inference/wait_reason,
                                         # step 2b): by the refusal's TYPE, never its words
                                         "reason": reason_of(exc) or RUNTIME_DOWN,
                                         "cause": getattr(exc, "cause", None),
                                         "retry_after_s": getattr(exc, "retry_after_s", None),
                                         "explain": getattr(exc, "explain", None) or None})
                return up, False
            if loading:
                # the load's sender (found before admission) is recorded on the
                # runtime once it is admitted, before the relay
                if caller:
                    self._note_caller(caller, time.time())
                if _peer_gone(reader, writer):
                    # its client left while the load waited, and the wait ended
                    # before a hang-up probe saw it (the probe polls every
                    # GONE_POLL_S): nobody would read the answer — the load is
                    # not relayed (todo 33a7e31f, measured 2026-10-31: an
                    # orphan render on GPU0; slotline step 2b)
                    log.info("door %s: the client of a load left before its relay — "
                             "not relayed", self.rt.spec.name)
                    return up, False
            if up is None or up[2].our_state is not h11.IDLE:
                if up is not None:
                    _close(up[1])
                host, port = self.rt.spec.upstream_addr()
                try:
                    ur, uw = await asyncio.open_connection(host, port, limit=_READ)
                except OSError as exc:
                    await self._error(client, writer, 502, f"upstream {host}:{port} refused: {exc}",
                                      retry_after=5)
                    return None, False
                _nodelay(uw)
                up = (ur, uw, h11.Connection(h11.CLIENT, max_incomplete_event_size=_MAX_HEAD))
            ur, uw, upc = up
            headers = list(req.headers)
            if not any(k.lower() == b"host" for k, _ in headers):    # an HTTP/1.0 caller
                headers.append((b"host", f"{host_of(self.rt)}".encode()))
            uw.write(upc.send(h11.Request(method=req.method, target=req.target, headers=headers)))
            # A request without a body ends at once: relay its end now, so a
            # 101 answer finds both sides ready to switch protocols.
            first = client.next_event()
            if isinstance(first, h11.EndOfMessage):
                uw.write(upc.send(first))
            elif isinstance(first, h11.Data):
                uw.write(upc.send(first))
            await uw.drain()

            async def request_body():
                while True:
                    ev = await _next(client, reader)
                    if isinstance(ev, h11.Data):
                        uw.write(upc.send(ev))
                        await uw.drain()
                        self.rt.touch()
                    elif isinstance(ev, h11.EndOfMessage):
                        uw.write(upc.send(ev))
                        await uw.drain()
                        return True
                    else:            # client closed mid-request
                        return False

            if isinstance(first, h11.EndOfMessage):
                body = asyncio.get_running_loop().create_future()
                body.set_result(True)
            elif first is h11.NEED_DATA or isinstance(first, h11.Data):
                body = asyncio.ensure_future(request_body())
            else:
                return None, False
            switched = False
            try:
                while True:
                    ev = await _next(upc, ur)
                    if isinstance(ev, h11.InformationalResponse):
                        writer.write(client.send(ev))
                        await writer.drain()
                        if ev.status_code == 101:
                            switched = True
                            break
                    elif isinstance(ev, h11.Response):
                        status = int(ev.status_code)
                        writer.write(client.send(h11.Response(status_code=ev.status_code,
                                                              headers=ev.headers, reason=ev.reason)))
                        await writer.drain()
                    elif isinstance(ev, h11.Data):
                        writer.write(client.send(ev))
                        await writer.drain()
                        self.rt.touch()
                    elif isinstance(ev, h11.EndOfMessage):
                        writer.write(client.send(ev))
                        await writer.drain()
                        break
                    else:            # upstream closed before a full response
                        if client.our_state in (h11.IDLE, h11.SEND_RESPONSE):
                            await self._error(client, writer, 502, "upstream closed the connection")
                        return None, False
                if not await body:
                    return None, False
            finally:
                if not body.done():
                    body.cancel()
            if switched:
                self.rt.request_end()
                counted = False
                await self._pipe_raw(reader, writer, ur, uw,
                                     client.trailing_data[0], upc.trailing_data[0])
                return None, False
            outcome = "done" if 0 < status < 400 else "failed"
            reuse = up if (upc.our_state is h11.DONE and upc.their_state is h11.DONE) else None
            if reuse is not None:
                upc.start_next_cycle()
            else:
                _close(uw)
            return reuse, True
        finally:
            if counted:
                self.rt.request_end()
            if loading:
                # a runtime that answers when its job is DONE (a model service)
                # ends that job with its relay; a ComfyUI's /prompt answers at
                # once — its job ends with its prompt (the prompt owner, or its
                # queue proven empty: GpuService.end_idle_works)
                try:
                    await self.gate._off_loop("door", self.rt.end_work, work, outcome)
                except Exception:  # noqa: BLE001 — the safety net ends it later
                    log.debug("door %s: job end of %s failed", self.rt.spec.name, work,
                              exc_info=True)

    async def _find_caller(self, writer: asyncio.StreamWriter) -> Optional[dict]:
        """The local process behind this load (its systemd unit: an okuro job,
        a task's agent, any program), looked up on the door pool — or None.
        Best effort: never fails a load."""
        try:
            peer, here = writer.get_extra_info("peername"), writer.get_extra_info("sockname")
            if not peer or not here:
                return None
            from okuro.inference.door_caller import who_is

            return await asyncio.get_running_loop().run_in_executor(
                getattr(self.pools, "door", None), who_is, int(peer[1]), int(here[1]))
        except Exception:  # noqa: BLE001 — naming the caller never fails a load
            log.debug("door %s: caller not found", self.rt.spec.name, exc_info=True)
            return None

    async def _unit_of(self, writer: asyncio.StreamWriter) -> Optional[str]:
        """The systemd unit behind this request (:meth:`_find_caller`), or None."""
        unit = ((await self._find_caller(writer)) or {}).get("unit")
        return str(unit) if unit else None

    def _note_caller(self, caller: dict, at: float) -> None:
        """Record a load's sender on the runtime — best effort."""
        try:
            self.rt.note_load_caller(caller, at=at)
        except Exception:  # noqa: BLE001 — naming the caller never fails a load
            log.debug("door %s: caller not recorded", self.rt.spec.name, exc_info=True)

    async def _pipe_raw(self, cr, cw, ur, uw, client_rest: bytes, up_rest: bytes) -> None:
        """After 101: bytes both ways until either side closes (a WebSocket)."""
        self.rt.ws_begin()
        try:
            if client_rest:
                uw.write(client_rest)
            if up_rest:
                cw.write(up_rest)

            async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter):
                try:
                    while True:
                        chunk = await src.read(_READ)
                        if not chunk:
                            break
                        dst.write(chunk)
                        await dst.drain()
                        self.rt.touch()
                finally:
                    with _suppress():
                        if dst.can_write_eof():
                            dst.write_eof()

            a = asyncio.ensure_future(pump(cr, uw))
            b = asyncio.ensure_future(pump(ur, cw))
            done, pending = await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                with _suppress():
                    t.result()
        finally:
            self.rt.ws_end()
            _close(uw)

    async def _error(self, client: h11.Connection, writer: asyncio.StreamWriter, status: int,
                     message: str, *, retry_after: Optional[float] = None,
                     extra: Optional[dict] = None) -> None:
        if client.our_state not in (h11.IDLE, h11.SEND_RESPONSE):
            return
        payload = {"error": message, "runtime": self.rt.spec.name, "door": "okuro"}
        payload.update({k: v for k, v in (extra or {}).items() if v is not None})
        body = json.dumps(payload, default=str).encode()
        headers = [("content-type", "application/json"), ("content-length", str(len(body))),
                   ("connection", "close")]
        if (extra or {}).get("skipped"):
            from okuro.inference.gpu_policy import SKIPPED_HEADER

            headers.append((SKIPPED_HEADER, "1"))
        if retry_after:
            import math

            headers.append(("retry-after", str(max(1, int(math.ceil(float(retry_after)))))))
        try:
            writer.write(client.send(h11.Response(status_code=status, headers=headers)))
            writer.write(client.send(h11.Data(data=body)))
            writer.write(client.send(h11.EndOfMessage()))
            await writer.drain()
        except (h11.LocalProtocolError, ConnectionError):
            pass


def _priority(headers) -> str:
    """``X-Okuro-Priority: background`` marks a scheduled caller (P5)."""
    from okuro.inference.gpu_policy import request_priority

    return request_priority(headers)


#: per-process ids of door requests that name no work (X-Okuro-Work)
_REQUEST_IDS = __import__("itertools").count(1)


def _work(headers) -> Optional[str]:
    """``X-Okuro-Work``: the job identity a load names (one prompt / one work)."""
    for k, v in headers:
        if k.lower() == b"x-okuro-work":
            return v.decode("latin-1").strip()[:200] or None
    return None


def _job(headers) -> tuple[Optional[str], Optional[float]]:
    """``X-Okuro-Job`` / ``X-Okuro-Need-GB``: the job a load names and the GB
    it plans to load (unreadable GB = not declared)."""
    job, need = None, None
    for k, v in headers:
        k = k.lower()
        if k == b"x-okuro-job":
            job = v.decode("latin-1").strip() or None
        elif k == b"x-okuro-need-gb":
            try:
                need = max(0.0, float(v.decode("latin-1").strip()))
            except ValueError:
                need = None
    return job, need


class _suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return exc[0] is not None and issubclass(exc[0], (Exception, asyncio.CancelledError))


async def _next(conn: h11.Connection, reader: asyncio.StreamReader):
    """Next h11 event, reading from ``reader`` as needed. None on EOF."""
    while True:
        ev = conn.next_event()
        if ev is h11.NEED_DATA:
            data = await reader.read(_READ)
            conn.receive_data(data)       # b"" = EOF → ConnectionClosed or an error
            continue
        if ev is h11.PAUSED:
            return None
        return ev


def _nodelay(writer: asyncio.StreamWriter) -> None:
    """No Nagle: a relay writes a head and its body separately, and Nagle +
    delayed ACK turned that into +40 ms per request (measured)."""
    sock = writer.get_extra_info("socket")
    if sock is not None and sock.family in (socket.AF_INET, socket.AF_INET6):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass


def _close(writer: Optional[asyncio.StreamWriter]) -> None:
    if writer is None:
        return
    try:
        writer.close()
    except Exception:  # noqa: BLE001
        pass


def host_of(runtime) -> str:
    h, p = _addr_of(runtime.upstream)
    return f"{h}:{p}"


def _addr_of(url: str) -> tuple[str, int]:
    from urllib.parse import urlparse

    u = urlparse(url)
    return u.hostname or "127.0.0.1", int(u.port or 80)


def _peer_gone(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
    """The client closed (FIN read, reset, transport closing) while its
    request waits. A request body bigger than the read buffer pauses reading,
    and then a hang-up is seen at the relay instead."""
    try:
        if writer.is_closing() or reader.exception() is not None:
            return True
    except Exception:  # noqa: BLE001
        return False
    return bool(getattr(reader, "_eof", False))


def bind_door(host: str, port: int) -> socket.socket:
    """The door's listening socket. Loopback by default; any other address
    only because the runtime's config names it (``door.host``) — the same
    exposure the runtime's own port had before."""
    if host not in _LOOPBACK:
        log.warning("door binds %s:%d (configured; not loopback)", host, port)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1" if host == "localhost" else host, int(port)))
        sock.listen(256)
    except OSError:
        sock.close()
        raise
    sock.setblocking(False)
    sock.set_inheritable(False)
    return sock


async def measure(url: str, n: int = 50) -> dict:
    """Median/95th ms of ``n`` sequential GETs over one keep-alive connection
    (latency evidence for the report; used by tests and the demo)."""
    import httpx

    out = []
    async with httpx.AsyncClient(timeout=30) as c:
        for _ in range(n):
            t = time.perf_counter()
            r = await c.get(url)
            r.read()
            out.append((time.perf_counter() - t) * 1000)
    out.sort()
    return {"n": n, "p50_ms": round(out[len(out) // 2], 3), "p95_ms": round(out[int(len(out) * 0.95) - 1], 3)}


__all__ = ["Door", "Gate", "bind_door", "measure"]
