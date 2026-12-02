# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The runtime marker a relay shim keeps while it runs, so a process scan can tell it from an in-process server.
# index: constants | def marker_dir | def marker_path | def write | def remove | def read_all
# AGENT_HEADER_END -->
"""Runtime markers for relay shims: ``<okuro home>/run/mcp-relay/<pid>.json``.

Every okuro stdio entry is started as ``python -m okuro.mcp.server``. Since
relay P3 that process usually becomes the stdio SHIM (:mod:`okuro.mcp.relay`),
which runs no okuro tool code; the fallback is the in-process server, which is
frozen at its boot. The command line is the same for both, so a process scan
cannot tell them apart from outside, and it used to call every shim "running
okuro code older than disk" after any merge.

So the entry writes this marker on the relay path, after the switch chose it,
and removes it when the shim returns (:func:`okuro.mcp.server.run`):

    {"pid": <pid>, "upstream": "<relay URL>", "started_at": <epoch s>,
     "protocol": <relay protocol>}

A marker is only a claim. The scan (:mod:`okuro.system.mcp_servers`) believes
it only for a LIVE process whose command line is the okuro MCP entry and that
is not younger than the marker (a reused pid), and its sweep removes every
other marker. A shim killed by a signal leaves its marker; the sweep removes it.
An in-process start clears a marker left on its own pid.

STDLIB ONLY: the shim process imports this, and it is meant to stay small.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Optional

#: Under the okuro home. Runtime state, never user data: backups exclude ``run``.
MARKER_DIR = Path("run") / "mcp-relay"
#: Suffix of a marker being written (``.<pid>.<hex>.tmp``), renamed into place.
TMP_SUFFIX = ".tmp"


def marker_dir(home: Path | str) -> Path:
    return Path(home) / MARKER_DIR


def marker_path(home: Path | str, pid: int) -> Path:
    return marker_dir(home) / f"{int(pid)}.json"


def write(home: Path | str, *, upstream: str, protocol: int, pid: Optional[int] = None,
          now: Optional[float] = None) -> Optional[Path]:
    """Write this process's marker atomically. The path, or None when it
    could not be written: a missing marker costs a label, never the session."""
    pid = os.getpid() if pid is None else int(pid)
    body = json.dumps({"pid": pid, "upstream": upstream,
                       "started_at": time.time() if now is None else now,
                       "protocol": int(protocol)})
    d = marker_dir(home)
    tmp = d / f".{pid}.{uuid.uuid4().hex}{TMP_SUFFIX}"
    try:
        d.mkdir(parents=True, exist_ok=True)
        tmp.write_text(body)
        target = marker_path(home, pid)
        os.replace(tmp, target)
        return target
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def remove(home: Path | str, pid: Optional[int] = None) -> bool:
    """Remove the marker of ``pid`` (this process by default). True when no
    marker is left; never raises."""
    pid = os.getpid() if pid is None else int(pid)
    try:
        marker_path(home, pid).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _valid(pid: int, data: object) -> bool:
    if not isinstance(data, dict):
        return False
    started = data.get("started_at")
    return (data.get("pid") == pid
            and isinstance(data.get("upstream"), str)
            and isinstance(started, (int, float)) and not isinstance(started, bool)
            and isinstance(data.get("protocol"), int))


def read_all(home: Path | str) -> dict[int, dict]:
    """Every well-formed marker under ``home``, by pid. Claims only: the scan
    decides which ones a live process backs."""
    # Imported here, not at the top: read_all runs in the daemon's sweep, and
    # the shim (which writes and removes markers) keeps its stdlib-only import
    # set. okuro.fsutil itself is stdlib only.
    from okuro.fsutil import data_entries

    out: dict[int, dict] = {}
    try:
        paths = data_entries(marker_dir(home), suffixes=(".json",))
    except OSError:
        return out
    for path in paths:
        try:
            pid = int(path.stem)
            data = json.loads(path.read_text())
        except (ValueError, OSError):
            continue
        if _valid(pid, data):
            out[pid] = data
    return out
