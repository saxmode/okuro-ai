# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Who holds a service's port — the service, the app window, another process or install — and bringing the service up without ever serving in its place.
# index:
#   imports | constants
#   class PortHolder (line, blocks_service, named)
#   class Outcome
#   def unit_port
#   def check
#   def serving / wait_serving / bring_up
#   def update_marker / update_in_progress
#   def main   (CLI for the deploy hook, update.sh and deploy.sh)
# AGENT_HEADER_END -->
"""Who holds a service's port, and is it the service?

THE DEFECT CLASS (measured 2026-11-18). A deploy restarted
okuro-orchestrator; in the seconds nothing answered on 13333 the owner opened
the app window, which found "no server", started the API IN-PROCESS on 13333
and served its own copy of the code. The service then failed to bind five
times ("[Errno 98] address already in use") and stayed FAILED for seven
hours. Every surface that looked at the port called that healthy:

* ``install_identity.verify_port`` says "ours" — the in-process copy IS this
  install, so the credential check (its real job) is right to trust it;
* the deploy hook logged "restarted okuro-orchestrator … deploy done":
  ``systemctl restart`` returns at fork, long before the bind fails;
* ``bind_failure_line`` found an "ours" holder and said "holder could not be
  resolved".

"This install" is not "this service". This module answers the second
question: is the port held by the service's own process (its manager's main
PID or a child of it), by the app window, by some other process, or by
another install — and it says so in one plain sentence with the fix.

The app launcher uses :func:`bring_up` so that, when a service is installed,
it starts the SERVICE and never serves in its place; the deploy hook,
``scripts/update.sh`` and ``scripts/deploy.sh`` use :func:`main` to say who
holds the port instead of reporting a restart that did not take.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

#: The process title of the app window (``okuro dashboard`` / bare ``okuro``).
#: cmd_dashboard sets it with setproctitle; it is how a holder is recognised
#: as the app window — including an app window still running older code,
#: which is the one that can hold a service port.
APP_WINDOW_TITLE = "okuro-dashboard"

#: How long the app window and the scripts wait for a service to answer.
#: Measured boot of okuro-orchestrator: 5 s (2026-11-18 journal, start →
#: "Application startup complete"); a crash-looping unit reaches systemd's
#: start limit (5 × RestartSec=5 s + boots) inside this window, so a dead
#: service fails on its own state long before the timeout.
SERVE_WAIT_S = 120.0

#: How long the app window waits for a running update before giving up.
UPDATE_WAIT_S = 30 * 60.0

#: An update marker older than this is stale whatever its pid says.
_UPDATE_MARKER_MAX_AGE_S = 3 * 3600.0

EXIT_OK = 0
EXIT_BLOCKED = 3     # another process holds the port — the service cannot bind
EXIT_NOT_SERVING = 4  # nothing blocks, but the service did not answer

#: Holder states that make a start pointless: the service cannot bind.
_BLOCKING = ("app-window", "other-process", "other-install")


@dataclass
class PortHolder:
    """What holds ``port`` — as seen from service ``unit``."""

    unit: str
    port: int
    #: free | service | app-window | other-process | other-install | unknown
    state: str
    pid: Optional[int] = None
    name: Optional[str] = None
    detail: Optional[str] = None

    @property
    def blocks_service(self) -> bool:
        return self.state in _BLOCKING

    @property
    def named(self) -> bool:
        """Whether the holder has a NAME: a pid, the app window, another
        install's owner. "Something answers on the port and no pid resolves"
        is not a name — it is what the service's own socket looks like in the
        seconds after a restart (measured 2026-11-20, deploy 69277bb13: an
        unidentified holder 3 s after the restart, the unit's own pid serving
        10 s later)."""
        return not (self.state == "other-process" and self.pid is None)

    def line(self) -> str:
        """ONE plain sentence: who holds the port, and the fix when it is wrong."""
        fix = f"okuro service start {self.unit}"
        if self.state == "service":
            return f"{self.unit} is serving on port {self.port} (pid {self.pid})"
        if self.state == "free":
            return f"nothing is listening on port {self.port} — {self.unit} is not serving"
        if self.state == "unknown":
            return f"{self.unit} has no port declared on this install"
        if self.state == "app-window":
            return (f"the app window ({self.name or APP_WINDOW_TITLE}, pid {self.pid}) "
                    f"is serving on {self.port} — close it, then run: {fix}")
        if self.state == "other-install":
            return (f"port {self.port} is held by another okuro install: {self.detail} — "
                    f"{self.unit} cannot bind; stop that install or move this one "
                    f"(okuro ports reassign)")
        who = (f"{self.name or 'a process'} (pid {self.pid})" if self.pid
               else "an unidentified process")
        # An unnamed holder carries what was measured (_unnamed_evidence),
        # so the line itself is the instrumentation (todo 30f8dcc7).
        seen = f" [measured: {self.detail}]" if self.detail and not self.pid else ""
        return (f"port {self.port} is held by {who}, not by {self.unit} — "
                f"stop it, then run: {fix}{seen}")


@dataclass
class Outcome:
    """Result of waiting for (or bringing up) a service."""

    ok: bool
    #: the plain sentence a person reads — what happened, and the fix
    line: str
    holder: Optional[PortHolder] = None

    @property
    def exit_code(self) -> int:
        if self.ok:
            return EXIT_OK
        if self.holder is not None and self.holder.blocks_service:
            return EXIT_BLOCKED
        return EXIT_NOT_SERVING


# ── ports and processes ──────────────────────────────────────────────────────

def unit_port(unit: str) -> Optional[int]:
    """The port this install declares for ``unit`` (okuro-orchestrator → 13333),
    or None for a unit without one. Never a literal: port_registry decides."""
    from okuro.system.port_registry import service_ports

    port = service_ports().get(unit.removeprefix("okuro-"))
    return int(port) if port else None


def _listen_rows(port: int) -> Optional[list[tuple[int, int]]]:
    """``(uid, inode)`` of every LISTEN socket on ``port`` from /proc/net/tcp
    and tcp6, or None where there is no such table (not Linux)."""
    rows: list[tuple[int, int]] = []
    found_table = False
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path, "r", encoding="ascii", errors="replace") as fh:
                found_table = True
                next(fh, None)
                for line in fh:
                    cols = line.split()
                    if len(cols) < 10 or cols[3] != "0A":  # TCP_LISTEN
                        continue
                    if not cols[1].endswith(f":{port:04X}"):
                        continue
                    try:
                        rows.append((int(cols[7]), int(cols[9])))
                    except ValueError:
                        continue
        except OSError:
            continue
    return rows if found_table else None


def _pids_holding(inodes: set[int]) -> tuple[list[int], list[int]]:
    """``(holders, unreadable)``: pids with an fd on one of the socket
    ``inodes``, and pids of THIS user whose fd table could not be read.
    Linux only — it reads ``/proc/<pid>/fd``; elsewhere it finds nobody."""
    if not sys.platform.startswith("linux"):
        return [], []
    wanted = {f"socket:[{i}]" for i in inodes if i}
    holders: set[int] = set()
    unreadable: list[int] = []
    me = os.getuid()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except PermissionError:
            try:
                if os.stat(f"/proc/{pid}").st_uid == me:
                    unreadable.append(pid)
            except OSError:
                pass
            continue
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"/proc/{pid}/fd/{fd}") in wanted:
                    holders.add(pid)
                    break
            except OSError:
                continue
    return sorted(holders), sorted(unreadable)


def _unnamed_evidence(port: int) -> str:
    """What was measured when a listener on ``port`` has no nameable pid: the
    LISTEN rows (uid, socket inode) and this user's processes whose fd table
    is unreadable — the only places such a holder can hide (todo 30f8dcc7)."""
    rows = _listen_rows(port)
    if rows is None:
        return "no /proc/net/tcp on this platform"
    if not rows:
        return "no LISTEN row (the socket closed during the check)"
    holders, unreadable = _pids_holding({inode for _uid, inode in rows})
    parts = [", ".join(f"LISTEN inode {inode} uid {uid}" for uid, inode in rows)]
    parts.append(f"held by pid {', '.join(map(str, holders))}" if holders
                 else "no readable process holds it")
    if unreadable:
        named = [f"{p} ({_process_label(p) or '?'})" for p in unreadable[:5]]
        parts.append("fd table unreadable for this user's pid " + ", ".join(named))
    return "; ".join(parts)


def _listener_pids(port: int) -> list[int]:
    """PIDs with a LISTEN socket on ``port`` that this user may see.

    LINUX: the LISTEN rows (socket inodes) are read FIRST, then the process
    fd tables are searched for those inodes. The order is the point: psutil's
    net_connections scans the fd tables first and the socket table after, so
    a socket that appears between the two comes back with no pid — measured
    2026-11-28: a child that starts listening while check() polls back to
    back was called "an unidentified process" in 43 of 150 trials, 2 of 120
    at the deploy hook's 0.5 s poll (the live rate: 3 false PARTIALs in 147
    deploys). Read socket-first, a listener is either seen with its holder
    or not seen at all.

    ELSEWHERE psutil.net_connections() (Windows); on macOS it needs root, so
    fall back to asking our own processes one by one (each may list its own
    sockets). Another user's listener yields no pid here — the other-install
    check in :func:`check` covers that case.
    """
    rows = _listen_rows(port)
    if rows is not None:
        if not rows:
            return []
        holders, _unreadable = _pids_holding({inode for _uid, inode in rows})
        return holders
    import psutil

    found: set[int] = set()
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                found.add(c.pid)
        return sorted(found)
    except (psutil.AccessDenied, PermissionError, OSError):
        pass
    for proc in psutil.process_iter():
        try:
            conns = getattr(proc, "net_connections", None) or proc.connections
            if any(c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
                   for c in conns(kind="tcp")):
                found.add(proc.pid)
        except (psutil.Error, OSError):
            continue
    return sorted(found)


def _connects(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _process_label(pid: int) -> Optional[str]:
    """The holder's name as ``ps`` shows it (setproctitle'd titles included)."""
    import psutil

    try:
        p = psutil.Process(pid)
        cmd = [c for c in p.cmdline() if c]
        if cmd:
            return os.path.basename(cmd[0].split()[0]) or p.name()
        return p.name()
    except (psutil.Error, OSError, IndexError):
        return None


def _is_app_window(pid: int) -> bool:
    import psutil

    try:
        p = psutil.Process(pid)
        return APP_WINDOW_TITLE in p.name() or APP_WINDOW_TITLE in " ".join(p.cmdline())
    except (psutil.Error, OSError):
        return False


def _is_same_or_child(pid: int, main: int) -> bool:
    if pid == main:
        return True
    import psutil

    try:
        return any(p.pid == main for p in psutil.Process(pid).parents())
    except (psutil.Error, OSError):
        return False


def _manager(mgr):
    if mgr is not None:
        return mgr
    from okuro.system.service_manager import get_service_manager

    return get_service_manager()


def check(unit: str, *, mgr=None, port: Optional[int] = None,
          timeout: float = 1.0) -> PortHolder:
    """Who holds ``unit``'s port right now.

    Order: another install (identity block or socket uid) → the service's own
    process (its manager's main PID, or a child of it) → the app window (by
    process title) → anything else. When the backend cannot name a main PID
    (Windows Task Scheduler) an ACTIVE service holding its own port is taken
    as the service — the one case left unproven, and the app window is still
    recognised before it.
    """
    from okuro.system.install_identity import (
        describe_install, is_own_install, probe_identity, socket_owner_uid,
    )

    if port is None:
        port = unit_port(unit)
    if not port:
        return PortHolder(unit, 0, "unknown")

    probe = probe_identity(port, timeout=timeout)
    ident = probe.identity
    if ident is not None and not is_own_install(ident):
        return PortHolder(unit, port, "other-install",
                          detail=describe_install(ident, socket_owner_uid(port)))

    pid: Optional[int] = None
    if ident is not None:
        try:
            pid = int(ident.get("pid"))
        except (TypeError, ValueError):
            pid = None
    if pid is None:
        pids = _listener_pids(port)
        pid = pids[0] if pids else None

    if pid is None:
        uid = socket_owner_uid(port)
        if uid is not None and hasattr(os, "getuid") and uid != os.getuid():
            return PortHolder(unit, port, "other-install",
                              detail=describe_install(None, uid))
        if not (probe.reachable or uid is not None or _connects(port)):
            return PortHolder(unit, port, "free")
        # Something listens NOW — after the pid scan found nobody. A socket
        # that appeared during this check (a service binding right after its
        # restart) is exactly that; ask again, socket first: what was seen
        # above exists before this scan begins, so its holder is found unless
        # it truly cannot be read — and then the line says what was measured.
        pids = _listener_pids(port)
        pid = pids[0] if pids else None
        if pid is None:
            return PortHolder(unit, port, "other-process", detail=_unnamed_evidence(port))

    mgr = _manager(mgr)
    try:
        main = mgr.main_pid(unit)
    except Exception:  # noqa: BLE001 — a diagnostic never raises
        main = None
    name = _process_label(pid)
    if main and _is_same_or_child(pid, main):
        return PortHolder(unit, port, "service", pid=pid, name=name)
    if _is_app_window(pid):
        return PortHolder(unit, port, "app-window", pid=pid, name=APP_WINDOW_TITLE)
    if main is None:
        try:
            active = bool(mgr.status(unit).get("active"))
        except Exception:  # noqa: BLE001
            active = False
        if active:
            return PortHolder(unit, port, "service", pid=pid, name=name,
                              detail="main pid not reported by this backend")
    return PortHolder(unit, port, "other-process", pid=pid, name=name)


# ── readiness ────────────────────────────────────────────────────────────────

def _health_ok(port: int, timeout: float = 1.0) -> bool:
    """The orchestrator answers /api/health; daemon and embed answer /health."""
    from urllib.request import urlopen

    for path in ("/api/health", "/health"):
        try:
            with urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:  # okuro-net: fixed-host
                if resp.status == 200 and "json" in (resp.headers.get("Content-Type") or ""):
                    return True
        except Exception:  # noqa: BLE001 — not answering is the answer
            continue
    return False


def serving(unit: str, *, mgr=None) -> Optional[PortHolder]:
    """The holder when ``unit`` itself answers its health endpoint, else None."""
    port = unit_port(unit)
    if not port or not _health_ok(port):
        return None
    holder = check(unit, mgr=mgr, port=port)
    return holder if holder.state == "service" else None


def _unit_failed(mgr, unit: str) -> bool:
    try:
        return mgr.status(unit).get("state") == "failed"
    except Exception:  # noqa: BLE001
        return False


def wait_serving(unit: str, *, mgr=None, timeout: float = SERVE_WAIT_S,
                 poll: float = 0.5,
                 report: Optional[Callable[[str], None]] = None) -> Outcome:
    """Wait until ``unit`` answers on its port FROM ITS OWN PROCESS.

    Readiness is the health endpoint answering — never a timer. Fails early
    on what will not resolve by waiting: a NAMED holder of the port (another
    pid, the app window, another install), or the unit in its manager's
    failed state. A holder that cannot be named is re-checked until the
    timeout, and only then reported — naming it is what makes it final.
    """
    mgr = _manager(mgr)
    port = unit_port(unit)
    if not port:
        return Outcome(False, PortHolder(unit, 0, "unknown").line())
    started = time.monotonic()
    holder = PortHolder(unit, port, "free")
    while True:
        waited = time.monotonic() - started
        if _health_ok(port):
            holder = check(unit, mgr=mgr, port=port)
            if holder.state == "service":
                return Outcome(True, holder.line(), holder)
        else:
            holder = check(unit, mgr=mgr, port=port)
        if holder.blocks_service and holder.named:
            return Outcome(False, holder.line(), holder)
        if _unit_failed(mgr, unit):
            return Outcome(False, f"{unit} failed to start — see: {mgr.log_hint(unit)}",
                           holder)
        if waited >= timeout:
            if holder.blocks_service:
                return Outcome(False, holder.line(), holder)
            return Outcome(False, (f"{unit} did not answer on port {port} within "
                                   f"{int(timeout)} s — see: {mgr.log_hint(unit)}"), holder)
        if report is not None:
            report(f"waiting for {unit} on port {port} ({int(waited)} s)")
        time.sleep(poll)


def bring_up(unit: str, *, mgr=None, timeout: float = SERVE_WAIT_S,
             update_timeout: float = UPDATE_WAIT_S, poll: float = 0.5,
             report: Optional[Callable[[str], None]] = None) -> Outcome:
    """Make the installed service ``unit`` serve — never serve in its place.

    1. An update holding the services down on purpose is waited out, never
       started under (update.sh stops them for its migration window).
    2. A port held by anything but the service ends here with the plain line.
    3. A service that is not active is started through its manager.
    4. Readiness is :func:`wait_serving` — the health endpoint answering.
    """
    mgr = _manager(mgr)
    say = report or (lambda _msg: None)

    if update_in_progress():
        say("okuro is updating — the window opens when the update is done")
        deadline = time.monotonic() + update_timeout
        while update_in_progress():
            if time.monotonic() >= deadline:
                return Outcome(False, ("okuro is still updating — open okuro again "
                                       "once the update has finished"))
            time.sleep(max(poll, 1.0))

    port = unit_port(unit)
    holder = check(unit, mgr=mgr, port=port)
    if holder.state == "service" and port and _health_ok(port):
        return Outcome(True, holder.line(), holder)
    if holder.blocks_service:
        return Outcome(False, holder.line(), holder)

    try:
        active = bool(mgr.status(unit).get("active"))
    except Exception:  # noqa: BLE001
        active = False
    if not active:
        say("okuro is starting…")
        try:
            mgr.start(unit)
        except Exception as exc:  # noqa: BLE001 — every backend's failure becomes one sentence
            return Outcome(False, (f"{unit} could not be started ({exc}) — run: "
                                   f"okuro service install {unit}  (details: "
                                   f"{mgr.log_hint(unit)})"), holder)
    return wait_serving(unit, mgr=mgr, timeout=timeout, poll=poll, report=report)


# ── the update marker ────────────────────────────────────────────────────────

def update_marker() -> Path:
    """``$OKURO_HOME/state/update.pid`` — written by scripts/update.sh while it
    holds the services down, removed when it ends (any exit)."""
    from okuro.db.engine import okuro_home

    return okuro_home() / "state" / "update.pid"


def update_in_progress() -> Optional[int]:
    """PID of a running update that holds the services down, else None.

    The marker alone is not trusted: its pid must be alive, still be an
    update/install script (pid reuse), not be this process or one of its
    parents (install.sh ends with ``exec okuro`` under the update's pid), and
    the marker must be younger than a few hours.
    """
    import psutil

    path = update_marker()
    try:
        pid = int(path.read_text().split()[0])
        age = time.time() - path.stat().st_mtime
    except (OSError, ValueError, IndexError):
        return None
    if age > _UPDATE_MARKER_MAX_AGE_S:
        return None
    try:
        me = psutil.Process()
        if pid == me.pid or pid in {p.pid for p in me.parents()}:
            return None
        cmd = " ".join(psutil.Process(pid).cmdline())
    except (psutil.Error, OSError):
        return None
    if "update.sh" not in cmd and "install.sh" not in cmd:
        return None
    return pid


# ── CLI: the deploy hook, update.sh and deploy.sh ────────────────────────────

def main(argv: Optional[list[str]] = None) -> int:
    """``python -m okuro.system.service_port <unit> [--wait SECONDS]``

    Prints ONE line — who holds the port, or why the service is not serving —
    and exits 0 (free / the service), 3 (another process holds the port) or
    4 (nothing blocks, but the service did not answer in time).
    """
    ap = argparse.ArgumentParser(prog="python -m okuro.system.service_port")
    ap.add_argument("unit")
    ap.add_argument("--wait", type=float, default=None, metavar="SECONDS",
                    help="wait up to SECONDS for the unit to answer from its own process")
    args = ap.parse_args(argv)

    if args.wait is not None:
        outcome = wait_serving(args.unit, timeout=args.wait)
        print(outcome.line)
        return outcome.exit_code
    holder = check(args.unit)
    print(holder.line())
    return EXIT_BLOCKED if holder.blocks_service else EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
