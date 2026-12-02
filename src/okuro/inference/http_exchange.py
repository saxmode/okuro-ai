# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE cancellable HTTP exchange (slotline step 2b, review LB-2) for a
#          request a runtime door may HOLD for minutes (a ComfyUI /prompt
#          while its booking grows, a runtime-http model request): the
#          exchange runs on a worker thread, the caller polls its cancel, and
#          a cancel shuts the socket down — a FIN the door reads at once, so it
#          gives the load's GPU-queue place back and never relays it.
# index: Cancelled | exchange
# AGENT_HEADER_END -->
"""A cancellable HTTP/1.1 exchange over http.client.

Measured 2026-11-17: an httpx client closed from another thread fails its
blocked request but sent NO FIN within 5 s (the peer still saw a client);
``socket.shutdown(SHUT_RDWR)`` from another thread wakes the request at once
and the peer reads EOF immediately. The door's hang-up probe
(runtime_door._peer_gone) reads exactly that EOF.
"""

from __future__ import annotations

import http.client
import logging
import socket
import threading
import urllib.parse
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.http_exchange")

#: how often a waiting exchange looks at its caller's cancel (s)
CANCEL_POLL_S = 0.5


class Cancelled(Exception):
    """The caller cancelled while the exchange waited. ``sent``: the request
    may have reached the server (it was being sent or awaited its answer)."""

    def __init__(self, message: str, *, sent: bool):
        super().__init__(message)
        self.sent = bool(sent)


def exchange(method: str, url: str, *, headers: Optional[dict] = None,
             data: Optional[bytes] = None, timeout: float = 30.0,
             connect_timeout: float = 30.0,
             should_cancel: Optional[Callable[[], bool]] = None
             ) -> tuple[int, str, bytes]:
    """``(status, content type, body)`` of one exchange. With
    ``should_cancel``: run on a worker thread; once it answers True the
    socket is shut down (the server — a runtime door — sees the client
    gone) and :class:`Cancelled` is raised at once. A cancel before the
    request is sent sends nothing. Errors of the exchange are raised on the
    caller's thread as they happened (socket.timeout, ConnectionError, …)."""
    u = urllib.parse.urlsplit(url)
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(u.hostname or "127.0.0.1", u.port, timeout=float(connect_timeout))
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    if should_cancel is not None and should_cancel():
        raise Cancelled("cancelled before the request was sent", sent=False)
    out: dict = {}
    lock = threading.Lock()

    def go() -> None:
        try:
            conn.connect()
            conn.sock.settimeout(float(timeout))
            with lock:
                out["sock"] = conn.sock
                if out.get("cancelled"):
                    return                # cancelled while it connected: nothing is sent
                out["sending"] = True
            conn.request(method, path, body=data, headers=dict(headers or {}))
            resp = conn.getresponse()
            out["r"] = (resp.status, resp.getheader("content-type", "") or "", resp.read())
        except BaseException as exc:  # noqa: BLE001 — re-raised on the caller's thread
            out["exc"] = exc
        finally:
            conn.close()

    if should_cancel is None:
        go()
    else:
        t = threading.Thread(target=go, name="okuro-http-exchange", daemon=True)
        t.start()
        while t.is_alive():
            t.join(CANCEL_POLL_S)
            if t.is_alive() and should_cancel():
                with lock:
                    out["cancelled"] = True
                    sock, sent = out.get("sock"), bool(out.get("sending"))
                if sock is not None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                log.info("%s %s cancelled while it waited (the connection is shut down)",
                         method, url)
                raise Cancelled("cancelled while it waited for the answer", sent=sent)
    if "exc" in out:
        raise out["exc"]
    return out["r"]


__all__ = ["CANCEL_POLL_S", "Cancelled", "exchange"]
