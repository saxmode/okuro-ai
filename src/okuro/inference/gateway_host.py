# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WHICH process serves the loopback local-model gateway
#          (127.0.0.1:13337) — okuro-gpu once its socket unit is installed
#          (option C, owner 2026-11-15), okuro-daemon otherwise — and the
#          okuro-gpu-gateway.socket user unit that holds the port across
#          okuro-gpu restarts.
# index:
#   GATEWAY_SOCKET_UNIT / ENV_HOST
#   def socket_unit_path / socket_unit_installed
#   def gateway_host           ("gpu" | "daemon" — the one predicate both read)
#   def daemon_hosts_gateway
#   def socket_unit_text       (ListenStream=127.0.0.1:<port> → okuro-gpu.service)
#   def ensure_socket          (start the installed unit when it is not active)
# AGENT_HEADER_END -->
"""Where the local-model gateway runs.

WHY IT MOVED (gotcha af3d2c2c, owner decision 2026-11-15, option C). The
gateway used to live in okuro-daemon, which every auto-deploy restarts (1-28
times a day). The daemon's SIGTERM path cancels its tasks at once, so the
gateway's graceful stop never ran: a request in flight got an HTTP 500, every
warm engine was stopped, 13337 refused connections for ~8 s, and the next
request paid a cold load (a vision model: 63 s). okuro-gpu — the GPU owner —
restarts only when nothing is in flight through it, so the gateway and its
engines live there now, next to the 0.0.0.0:13209 serving door, sharing ONE
LocalModelManager: one bundle is one llama-server whichever door asked.

THE PREDICATE. Both processes read :func:`gateway_host`:

* ``gpu`` — the ``okuro-gpu-gateway.socket`` user unit is installed (the act
  of moving it: ``okuro gpu gateway socket-unit --install``) on an edition
  with GPU management. okuro-gpu opens the gateway door (systemd's socket when
  it holds one, else its own bind, retried while the port is taken);
  okuro-daemon hosts nothing.
* ``daemon`` — anything else (an air box, an install that has not moved it):
  okuro-daemon hosts it as before.

``OKURO_GATEWAY_HOST=gpu|daemon`` overrides it (tests, a scratch setup).

THE SOCKET. Like the serving door's ``okuro-gpu-serve.socket``, the unit keeps
127.0.0.1:13337 listening in systemd while okuro-gpu restarts: a connection
that arrives in the gap waits in the kernel's accept queue and is answered by
the new process instead of being refused. Loopback only — the unit text binds
127.0.0.1 and okuro-gpu refuses a gateway socket on any other address.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.gateway_host")

GATEWAY_SOCKET_UNIT = "okuro-gpu-gateway.socket"
GPU_SERVICE_UNIT = "okuro-gpu.service"
ENV_HOST = "OKURO_GATEWAY_HOST"
GPU, DAEMON = "gpu", "daemon"


def socket_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / GATEWAY_SOCKET_UNIT


def socket_unit_installed() -> bool:
    try:
        return socket_unit_path().is_file()
    except OSError:
        return False


def gateway_host(*, env=None, installed: Optional[Callable[[], bool]] = None,
                 gpu_managed: Optional[Callable[[], bool]] = None) -> str:
    """``"gpu"`` when okuro-gpu serves the gateway, else ``"daemon"``."""
    env = os.environ if env is None else env
    forced = str(env.get(ENV_HOST, "")).strip().lower()
    if forced in (GPU, DAEMON):
        return forced
    if not (installed or socket_unit_installed)():
        return DAEMON
    if gpu_managed is None:
        from okuro.ai_models.edition import gpu_management_enabled as gpu_managed
    try:
        return GPU if gpu_managed() else DAEMON
    except Exception:  # noqa: BLE001 — an unreadable edition keeps the old host
        log.exception("edition unreadable — the daemon hosts the gateway")
        return DAEMON


def daemon_hosts_gateway(**kw) -> bool:
    return gateway_host(**kw) == DAEMON


def socket_unit_text(port: int, host: str = "127.0.0.1") -> str:
    """The user ``.socket`` unit that holds the gateway port for okuro-gpu
    across its restarts. Loopback only."""
    from okuro.keys.peer_uid import is_loopback

    if not is_loopback(host):
        raise ValueError(f"the local gateway listens on loopback only, refusing host {host!r}")
    return (
        "[Unit]\n"
        "Description=okuro local-model gateway — loopback socket held across okuro-gpu restarts\n\n"
        "[Socket]\n"
        f"ListenStream={host}:{int(port)}\n"
        f"Service={GPU_SERVICE_UNIT}\n"
        "FileDescriptorName=gateway\n"
        "Backlog=1024\n"
        "ReusePort=false\n\n"
        "[Install]\n"
        "WantedBy=sockets.target\n")


def ensure_socket(*, run=subprocess.run) -> Optional[str]:
    """Start the installed gateway socket unit when it is not active (the
    port is free once the daemon stopped serving it). Returns what happened,
    None when there is nothing to do. Never raises: the next okuro-gpu binds
    the port itself when the unit cannot hold it."""
    if not socket_unit_installed():
        return None
    try:
        state = run(["systemctl", "--user", "is-active", GATEWAY_SOCKET_UNIT],
                    capture_output=True, text=True, timeout=10).stdout.strip()
        if state == "active":
            return None
        rc = run(["systemctl", "--user", "start", GATEWAY_SOCKET_UNIT],
                 capture_output=True, text=True, timeout=20).returncode
    except Exception as exc:  # noqa: BLE001
        log.warning("%s not started: %s", GATEWAY_SOCKET_UNIT, exc)
        return f"{GATEWAY_SOCKET_UNIT}: start failed ({type(exc).__name__})"
    if rc == 0:
        log.info("%s started (was %s)", GATEWAY_SOCKET_UNIT, state or "unknown")
        return f"{GATEWAY_SOCKET_UNIT}: started (was {state or 'unknown'})"
    log.warning("%s: start failed rc=%s (was %s)", GATEWAY_SOCKET_UNIT, rc, state)
    return f"{GATEWAY_SOCKET_UNIT}: start failed rc={rc} (was {state or 'unknown'})"


__all__ = ["DAEMON", "ENV_HOST", "GATEWAY_SOCKET_UNIT", "GPU", "daemon_hosts_gateway",
           "ensure_socket", "gateway_host", "socket_unit_installed", "socket_unit_path",
           "socket_unit_text"]
