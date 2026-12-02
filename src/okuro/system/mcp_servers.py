# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Enumerate live okuro MCP server subprocesses — relay shims named as shims — and flag orphans / stale ones.
# index: imports | def _commits_after | relay markers (_is_entry, _backs, sweep_relay_markers) | def find_mcp_servers | def format_server_report
# AGENT_HEADER_END -->
"""Orphan / stale MCP-server detection.

Each agent session spawns its own ``python -m okuro.mcp.server`` subprocess as
a child of its client (claude / cursor / codex / an Electron desktop app).
Since relay P3 that process is usually a ~47 MB relay SHIM that forwards every
call to okuro-daemon and runs no okuro tool code, so "frozen at its boot" is
true only of an in-process server (the relay's fallback). The command line is
the same for both, so a shim is told apart by the runtime marker it keeps
(:mod:`okuro.mcp.relay_marker`), believed only for a live okuro MCP entry not
younger than the marker. A shim is reported as ``relay`` with its upstream and
age, never as stale: a merge restarts the daemon under it, so "/mcp reconnect"
is advice it does not need. A shim started before markers existed is counted
as in-process until its own reconnect.
Two failure modes leave one of these running long after it should be gone, both
serving code frozen at its boot when in-process (see system/code_version.py):

  - ORPHAN — the client exited without reaping the server, so the process is
    reparented to init (ppid == 1). Measured 2026-07-19: a windowless
    claude-desktop held a 25h-old server nobody knew was running.
  - STALE — the client is alive but the server has drifted many commits behind
    HEAD, or is simply very old. It answers tool calls with code no longer on
    disk, invisibly (the strict-freshness gate now blocks these per session,
    but only once the agent makes a call — a truly idle orphan is never gated).

This module only DETECTS and reports. It never kills: an MCP server may belong
to a live session on another terminal, and reaping the wrong one drops that
agent mid-task. Reaping is a deliberate, opt-in action for a human or a future
gated task, not a side effect of a scan.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Only the importable package can change what a running server executes — same
# subtree code_version watches.
from okuro.system.code_version import checkout_root

_SERVER_CMD_MARKER = "okuro.mcp.server"
# A server older than this with commits behind is stale enough to flag even if
# its client is still alive — nobody restarts a window they forgot is open.
_STALE_AGE_HOURS = 24.0
#: A shim writes its marker after the entry switch (up to its 10 s health
#: wait), so the marker is never older than the process. This much slack
#: covers the clock granularity of a process's create time; a marker older
#: than that belongs to a dead process whose pid was reused.
_MARKER_SLACK_S = 2.0
#: A marker being written (tmp + rename) older than this was abandoned.
_TMP_MAX_AGE_S = 60.0


def _commits_after(root, started: float) -> int:
    """Commits that landed after ``started`` — the count this process cannot
    have loaded. 0 on any git failure (never invent drift)."""
    if root is None:
        return 0
    since = datetime.fromtimestamp(started, timezone.utc).isoformat()
    try:
        proc = subprocess.run(
            ["git", "log", f"--since={since}", "--pretty=%h"],
            cwd=root, capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode != 0:
        return 0
    return len([ln for ln in proc.stdout.splitlines() if ln.strip()])


# ---------------------------------------------------------------------------
# Relay markers — which entry processes are shims
# ---------------------------------------------------------------------------

def _is_entry(cmdline) -> bool:
    """The okuro MCP entry's command line — shim and in-process alike."""
    return any(_SERVER_CMD_MARKER in part for part in (cmdline or []))


def _backs(marker: dict, created: float) -> bool:
    """True when a live entry process created at ``created`` wrote ``marker``."""
    return marker["started_at"] >= created - _MARKER_SLACK_S


def _home(home) -> Optional[Path]:
    if home is not None:
        return Path(home)
    try:
        from okuro.db.engine import okuro_home

        return okuro_home()
    except Exception:  # noqa: BLE001
        return None


def sweep_relay_markers(home=None, now_ts: Optional[float] = None) -> list[str]:
    """Remove relay markers no live shim backs. Returns the removed names.

    A marker stays only while its pid is alive, runs the okuro MCP entry, and
    is not younger than the marker (a reused pid). Unreadable markers and
    temp files abandoned mid-write go too. Never raises.
    """
    from okuro.mcp import relay_marker

    base = _home(home)
    if base is None:
        return []
    d = relay_marker.marker_dir(base)
    if not d.is_dir():
        return []
    try:
        import psutil

        live = {p.info["pid"]: p.info
                for p in psutil.process_iter(["pid", "cmdline", "create_time"])}
    except Exception:  # noqa: BLE001 — without a process table nothing is provably dead
        return []
    now = now_ts if now_ts is not None else _now()
    valid = relay_marker.read_all(base)
    removed: list[str] = []
    for path in sorted(d.iterdir()):
        try:
            if path.name.endswith(relay_marker.TMP_SUFFIX):
                drop = now - path.stat().st_mtime > _TMP_MAX_AGE_S
            elif path.suffix == ".json":
                pid = int(path.stem) if path.stem.isdigit() else None
                info = live.get(pid) if pid is not None else None
                marker = valid.get(pid) if pid is not None else None
                drop = (marker is None or info is None or not _is_entry(info.get("cmdline"))
                        or not _backs(marker, info.get("create_time") or now))
            else:
                continue
            if drop:
                path.unlink(missing_ok=True)
                removed.append(path.name)
        except OSError:
            continue
    return removed


def find_mcp_servers(stale_age_hours: float = _STALE_AGE_HOURS,
                     now_ts: Optional[float] = None, home=None) -> list[dict]:
    """Every live okuro MCP server subprocess, classified.

    Returns one dict per process:
      pid, ppid, age_hours, create_time, parent_name, parent_alive, commits_behind,
      kind ∈ {'relay-shim','in-process'}, upstream, relay_protocol,
      classification ∈ {'orphan','relay','stale','healthy'}.

    Classification:
      orphan  — reparented to init (ppid == 1): the client is gone. Shim or not.
      relay   — a relay shim with a live client: it runs no okuro tool code,
                so it is never stale (``commits_behind`` 0, ``upstream`` set).
      stale   — an in-process server, client alive, commits_behind > 0 and
                older than `stale_age_hours` (an old server serving superseded code).
      healthy — everything else.

    ``home`` is the okuro home whose relay markers are read (default: this
    install's). Never raises: a monitoring scan that can crash is worse than no scan.
    """
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return []

    root = checkout_root()
    now = now_ts if now_ts is not None else _now()
    markers: dict[int, dict] = {}
    base = _home(home)
    if base is not None:
        try:
            from okuro.mcp import relay_marker

            markers = relay_marker.read_all(base)
        except Exception:  # noqa: BLE001 — without markers every entry is in-process
            markers = {}
    out: list[dict] = []

    for proc in psutil.process_iter(["pid", "ppid", "cmdline", "create_time"]):
        try:
            if not _is_entry(proc.info.get("cmdline")):
                continue
            pid = proc.info["pid"]
            ppid = proc.info.get("ppid") or 0
            created = proc.info.get("create_time") or now
            age_hours = max(0.0, (now - created) / 3600.0)

            parent_alive = ppid > 1 and psutil.pid_exists(ppid)
            parent_name = None
            if parent_alive:
                try:
                    parent_name = psutil.Process(ppid).name()
                except Exception:  # noqa: BLE001
                    parent_name = None

            marker = markers.get(pid)
            shim = marker is not None and _backs(marker, created)
            # A shim serves no okuro code of its own: nothing to be behind on.
            behind = 0 if shim else _commits_after(root, created)

            if ppid <= 1 or not parent_alive:
                cls = "orphan"
            elif shim:
                cls = "relay"
            elif behind > 0 and age_hours >= stale_age_hours:
                cls = "stale"
            else:
                cls = "healthy"

            out.append({
                "pid": pid,
                "ppid": ppid,
                "age_hours": round(age_hours, 1),
                "create_time": created,
                "parent_name": parent_name,
                "parent_alive": parent_alive,
                "commits_behind": behind,
                "kind": "relay-shim" if shim else "in-process",
                "upstream": marker["upstream"] if shim else None,
                "relay_protocol": marker["protocol"] if shim else None,
                "classification": cls,
            })
        except Exception:  # noqa: BLE001 — one bad process must not kill the scan
            continue

    return out


def _now() -> float:
    import time
    return time.time()


def format_server_report(servers: list[dict]) -> str:
    """Human-readable one-line-per-server report, worst first."""
    if not servers:
        return "No okuro MCP servers running."
    order = {"orphan": 0, "stale": 1, "healthy": 2, "relay": 2}
    rows = sorted(servers, key=lambda s: order.get(s["classification"], 3))
    lines = []
    for s in rows:
        parent = s["parent_name"] or ("dead" if not s["parent_alive"] else "?")
        if s.get("kind") == "relay-shim":
            what = f", relay shim -> {s.get('upstream')}"
        else:
            what = f", {s['commits_behind']} commits behind" if s["commits_behind"] else ""
        lines.append(
            f"[{s['classification']}] pid={s['pid']} age={s['age_hours']}h "
            f"parent={parent}{what}"
        )
    return "\n".join(lines)
