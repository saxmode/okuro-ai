# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The host a Recipe DRIVER runs in (okuro-produce P2). Executed as a
#          SCRIPT by the runtime's own Python — ``<python> -I <this file>
#          <driver.py>`` from inference/recipe_driver.Session — never imported
#          by okuro and never importing okuro: stdlib only, any Python 3.9+.
#          Reads ``{"hook", "payload"}`` (JSON) on stdin, calls the driver's
#          hook, writes ``{"result": ...}`` (JSON) on stdout. Anything the driver
#          or a library prints goes to stderr (fd 1 is moved there first), so it
#          never corrupts the answer and lands in the error okuro shows. Before
#          the driver loads, outbound network is limited to loopback.
# index: REFUSED / _loopback / guard_network (socket connect / connect_ex /
#        sendto / getaddrinfo) / _load / main
# AGENT_HEADER_END -->
"""Run one hook of a Recipe driver: JSON in, JSON out.

**The network guard is cooperative, not a kernel boundary.** It wraps the
``socket`` module's own entry points (connect, connect_ex, sendto,
getaddrinfo) so every client built on them — urllib, http.client, requests,
httpx, asyncio — reaches loopback only (okuro's local gateway, the runtime).
Code that opens a raw ``_socket`` or calls into C networking directly is not
stopped; the driver is agent-written Recipe code under the owner's review,
not hostile input.
"""

import importlib.util
import ipaddress
import json
import os
import socket
import sys
import time
import traceback

REFUSED = "okuro driver: outbound network is loopback only"


def _loopback(host) -> bool:
    """Is ``host`` this computer (a loopback address or localhost)?"""
    if host is None:
        return True
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    h = str(host).strip().strip("[]").split("%", 1)[0].lower().rstrip(".")
    if h in ("", "localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def guard_network() -> None:
    """Refuse every outbound address but loopback, and every name lookup but
    localhost (no lookup = no DNS leak)."""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_sendto = socket.socket.sendto
    real_getaddrinfo = socket.getaddrinfo

    def _check(sock, address) -> None:
        if (sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple)
                and address and not _loopback(address[0])):
            raise PermissionError(f"{REFUSED} (refused {address[0]})")

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    def sendto(self, data, *args):
        if args:
            _check(self, args[-1])
        return real_sendto(self, data, *args)

    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host):
            raise socket.gaierror(socket.EAI_NONAME, f"{REFUSED} (no lookup of {host})")
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.socket.sendto = sendto
    socket.getaddrinfo = getaddrinfo


#: How long before okuro stops a hook its network waits give up, so the
#: driver's own fallback still runs (a tenth of the budget, at most this).
MARGIN_S = 15.0


def remaining():
    """Seconds this hook may still wait on the network, or None when okuro
    named no deadline (``OKURO_DRIVER_DEADLINE``, epoch seconds)."""
    try:
        deadline = float(os.environ["OKURO_DRIVER_DEADLINE"])
    except (KeyError, ValueError):
        return None
    try:
        budget = float(os.environ.get("OKURO_DRIVER_TIMEOUT_S") or 0)
    except ValueError:
        budget = 0.0
    margin = min(MARGIN_S, budget / 10) if budget > 0 else MARGIN_S
    return max(0.5, deadline - time.time() - margin)


def bound_waits() -> None:
    """Cap every socket wait at the time the hook has left (class fix,
    2026-11-01). okuro stops a hook at its deadline; a driver whose own call
    timeout is longer (180 s per call against a 240 s hook) lost the whole
    run instead of falling back. Capped, the call fails in time and the
    driver's fallback answers."""
    real_settimeout = socket.socket.settimeout
    real_connect = socket.socket.connect

    def settimeout(self, value):
        left = remaining()
        if left is not None and (value is None or value > left):
            value = left
        return real_settimeout(self, value)

    def connect(self, address):
        left = remaining()
        t = self.gettimeout()
        if left is not None and (t is None or t > left):
            real_settimeout(self, left)
        return real_connect(self, address)

    socket.socket.settimeout = settimeout
    socket.socket.connect = connect
    left = remaining()
    if left is not None:
        socket.setdefaulttimeout(left)


def _load(path: str):
    spec = importlib.util.spec_from_file_location("okuro_recipe_driver", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv) -> int:
    if len(argv) != 2:
        print("usage: recipe_driver_host.py <driver.py>", file=sys.stderr)
        return 2
    answer = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)                 # print(), C libraries, child processes -> stderr
    sys.stdout = sys.stderr
    try:
        msg = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        hook, payload = msg.get("hook"), msg.get("payload")
        guard_network()
        bound_waits()
        fn = getattr(_load(argv[1]), str(hook), None)
        if not callable(fn):
            print(f"the driver defines no {hook}()", file=sys.stderr)
            return 3
        text = json.dumps({"result": fn(payload)}, ensure_ascii=False)
    except BaseException:  # noqa: BLE001 — every failure is the driver's stderr tail
        traceback.print_exc()
        return 1
    answer.write(text)
    answer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
