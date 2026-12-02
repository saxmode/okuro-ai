# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: stdio entrypoint — picks the relay shim or the in-process server at start, then runs it.
# index: imports | def _reap_orphaned_servers | entry switch (constants, EntryDecision, probe_health, choose_entry) | async def main | def _marker_home | def run
# AGENT_HEADER_END -->
"""stdio MCP entry — one subprocess per client session.

Every client launches ``python -m okuro.mcp.server``, and no client config
names anything else. At start that process takes ONE of two paths (:func:`run`):

* RELAY — it becomes the small stdio shim (:mod:`okuro.mcp.relay`): the shim
  owns the client's session and forwards each request to okuro-daemon's
  stateless ``/mcp/relay``, so a deploy restarts the service under the session
  instead of staling it.
* IN-PROCESS — the full server in this process (:func:`main`), as before the
  relay: dispatch, middleware and tools from :mod:`okuro.mcp._registry`.

Relay when ALL hold, else in-process (:func:`choose_entry`):

1. ``OKURO_MCP_RELAY`` is not ``"0"`` — the per-process escape hatch;
2. the file switch ``<okuro home>/mcp_relay_disabled`` does not exist — the
   owner's kill switch, no client config edited;
3. the daemon's MCP port is configured and its bearer token file exists;
4. the daemon's ``/health`` answers, as THIS install, within
   :data:`HEALTH_WAIT_S` — a session starting during a deploy restart waits for
   the daemon instead of falling back and going stale at the next deploy.

The choice is made once per process and written to stderr with its reason. A
running session keeps its path until the client restarts this process. A shim
also keeps a runtime marker (:mod:`okuro.mcp.relay_marker`) so a process scan
can name it a shim: its command line is the in-process server's.

The HTTP entry point is :mod:`okuro.mcp.http_server`; it shares the registry,
so every tool is reachable identically on all paths.
"""

import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("okuro.mcp.server")


def _reap_orphaned_servers() -> None:
    """SIGTERM sibling ``okuro.mcp.server`` processes that have been orphaned.

    A stdio MCP server is bound to the Claude process that spawned it via the
    stdin/stdout pipes. When that parent dies the server should exit on stdin
    EOF — but a server stuck inside a blocking call (historically the untimed
    in-process embedding fallback) couldn't, so orphans piled up (6 seen, aged
    up to 54h). The fail-fast fallback fixes the root cause; this reaps any
    that still slip through.

    Safe across concurrent sessions: an ACTIVE session's server always has a
    live parent (ppid != 1), so only init-reparented orphans are killed. The
    current process is never targeted. Best-effort — failures are swallowed.
    """
    self_pid = os.getpid()
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,args="],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or "okuro.mcp.server" not in parts[2]:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if pid == self_pid or ppid != 1:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            logger.warning(
                "reaped orphaned okuro.mcp.server pid=%d (parent dead)", pid
            )
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Entry switch
# ---------------------------------------------------------------------------

#: Per-process escape hatch: "0" forces the in-process server.
RELAY_ENV = "OKURO_MCP_RELAY"
#: The owner's kill switch, under the okuro home: while this file exists, new
#: starts take the in-process server. Rollback = create it + reconnect.
RELAY_DISABLED_FILE = "mcp_relay_disabled"
#: How long a start waits for the daemon's /health before falling back. A
#: deploy restart takes ~1.7 s (measured 2026-10-18).
HEALTH_WAIT_S = 10.0
_PROBE_INTERVAL_S = 0.25
_PROBE_TIMEOUT_S = 1.0

PATH_RELAY = "relay"
PATH_IN_PROCESS = "in-process"

#: probe_health verdicts
HEALTH_OURS = "ours"
HEALTH_FOREIGN = "foreign"
HEALTH_DOWN = "down"


@dataclass(frozen=True)
class EntryDecision:
    path: str
    reason: str
    url: Optional[str] = None
    token_path: Optional[Path] = None

    def line(self) -> str:
        """The one stderr line that says which path and why."""
        if self.path == PATH_RELAY:
            return f"okuro MCP entry: relay shim -> {self.url} ({self.reason})"
        return f"okuro MCP entry: in-process server ({self.reason})"


def probe_health(base_url: str, timeout: float = _PROBE_TIMEOUT_S) -> tuple[str, str]:
    """Ask the daemon's ``/health`` who it is: (verdict, detail).

    ``ours`` only for an ``ok`` payload whose install identity is THIS install:
    the port is host-wide, and the bearer must never go to another account's
    daemon. An identity that cannot be confirmed is not ours (fails closed),
    the same rule every okuro client applies to its services.
    """
    import httpx

    from okuro.system.install_identity import (
        describe_install,
        identity_from_payload,
        is_own_install,
    )

    try:
        resp = httpx.get(f"{base_url}/health", timeout=timeout, trust_env=False)
    except httpx.HTTPError as exc:
        return HEALTH_DOWN, type(exc).__name__
    if resp.status_code != 200:
        return HEALTH_DOWN, f"HTTP {resp.status_code}"
    try:
        payload = resp.json()
    except ValueError:
        return HEALTH_DOWN, "not JSON"
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return HEALTH_DOWN, "not ok"
    remote = identity_from_payload(payload)
    if not is_own_install(remote):
        return HEALTH_FOREIGN, describe_install(remote)
    return HEALTH_OURS, ""


def choose_entry(
    *,
    wait_s: float = HEALTH_WAIT_S,
    probe: Callable[[str], tuple[str, str]] = probe_health,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> EntryDecision:
    """Relay or in-process for this start, with the reason (module docstring)."""
    if (os.environ.get(RELAY_ENV) or "").strip() == "0":
        return EntryDecision(PATH_IN_PROCESS, f"{RELAY_ENV}=0")

    from okuro.db.engine import okuro_home
    from okuro.system.port_registry import mcp_http_port

    from .relay import RELAY_PATH, TOKEN_FILE

    home = okuro_home()
    switch = home / RELAY_DISABLED_FILE
    if switch.exists():
        return EntryDecision(PATH_IN_PROCESS, f"file switch {switch} exists")
    port = mcp_http_port()
    if port is None:
        return EntryDecision(PATH_IN_PROCESS, "okuro-daemon has no MCP port configured "
                                              "(mcp.http.port)")
    token_path = home / TOKEN_FILE
    if not token_path.is_file():
        return EntryDecision(PATH_IN_PROCESS, f"no bearer token file at {token_path}")

    base = f"http://127.0.0.1:{port}"
    start = clock()
    deadline = start + wait_s
    while True:
        verdict, detail = probe(base)
        if verdict == HEALTH_OURS:
            return EntryDecision(
                PATH_RELAY, f"daemon /health answered after {clock() - start:.1f} s",
                url=base + RELAY_PATH, token_path=token_path,
            )
        if verdict == HEALTH_FOREIGN:
            return EntryDecision(PATH_IN_PROCESS, f"port {port} is held by another "
                                                  f"okuro install: {detail}")
        now = clock()
        if now >= deadline:
            return EntryDecision(PATH_IN_PROCESS, f"daemon /health did not answer within "
                                                  f"{wait_s:g} s (last: {detail})")
        sleep(min(_PROBE_INTERVAL_S, deadline - now))


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

async def main() -> None:
    """The in-process server: the whole registry in this process."""
    from mcp.server.stdio import stdio_server

    from ._registry import build_mcp_server

    _reap_orphaned_servers()
    server = build_mcp_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def _marker_home() -> Optional[Path]:
    """The okuro home the relay marker lives under, or None if unknowable."""
    try:
        from okuro.db.engine import okuro_home

        return okuro_home()
    except Exception:  # noqa: BLE001 — a label must never cost the client okuro
        return None


def run() -> None:
    """``python -m okuro.mcp.server``: choose the path, say which and why, run it.

    On the relay path the shim holds ``<okuro home>/run/mcp-relay/<pid>.json``
    while it runs (:mod:`okuro.mcp.relay_marker`): the command line is the same
    on both paths, and the marker is how a process scan tells a shim, which
    runs no okuro tool code, from an in-process server frozen at its boot.
    """
    from . import relay_marker

    home = _marker_home()
    if home is not None:
        relay_marker.remove(home)  # a dead shim's marker left on a reused pid
    try:
        decision = choose_entry()
    except Exception as exc:  # noqa: BLE001 — a switch fault must never cost the client okuro
        decision = EntryDecision(PATH_IN_PROCESS, f"entry switch failed: "
                                                  f"{type(exc).__name__}: {exc}")
    print(decision.line(), file=sys.stderr, flush=True)

    if decision.path == PATH_RELAY:
        _reap_orphaned_servers()
        from .relay import RELAY_PROTOCOL
        from .relay import run as run_relay

        marker = (relay_marker.write(home, upstream=decision.url, protocol=RELAY_PROTOCOL)
                  if home is not None else None)
        try:
            run_relay(decision.url, decision.token_path)
        finally:
            if marker is not None:
                relay_marker.remove(home)
        return

    import asyncio

    from okuro.system import exit_deadline

    # When the client closes stdin, a tool still running on the offload pool
    # (okuro.mcp._offload) would otherwise hold this process open, unseen.
    exit_deadline.arm_at_exit("okuro-mcp-stdio")
    asyncio.run(main())


if __name__ == "__main__":
    run()
