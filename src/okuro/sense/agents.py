# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Agent presence layer — tracks live CLI/orchestrator processes via (provider, host, pid) + heartbeat, independent of work-unit sessions.
# index:
#   def caller_identity         - who the calling agent is: its own process (stdio) or its chat (relay)
#   def upsert_heartbeat        - per-tool-call stamp (debounced, HEARTBEAT_DEBOUNCE_S), creates agent row on first call
#   def forget_stamps           - drop this process's memory of its stamps (the reaper's first step)
#   def close_dead_agents       - reaper: pid-dead or heartbeat-timeout
#   def get_live_agents         - query live agents for /api/live-agents
# AGENT_HEADER_END -->
"""Agent presence layer.

An **agent** is a long-lived process that speaks to okuro via MCP (a claude-code
CLI, a codex terminal, an orchestrator subprocess, etc.). It outlives any single
work-unit session and can run many of them in sequence.

`sessions` keeps its meaning: one bootstrap → one task → one session_report.
`agents` answers "which processes are alive right now?" which the Live-Agents
panel and pulse view need, and which `sessions.ended_at IS NULL` cannot answer
(the agent stays alive after session_report is called).

A RELAY CHAT IS ITS OWN AGENT (owner decision B, 2026-11-23). Under the thin
relay every Claude Code / Codex chat calls okuro through okuro-daemon, so
``os.getpid()`` names the DAEMON, and all live chats of a provider shared one
agent row keyed on the daemon pid. Every deploy restarts the daemon, that pid
died, ``close_dead_agents`` ended the row and cascaded the end to every live
chat's session (measured 2026-11-22: 6 sessions ended 'agent_ended' by the two
evening deploys; Live Agents showed 1 agent while 4 chats were active). A relay
call's agent is now keyed on its CHAT — the relay session id the shim states
(``relay:<sid>``; nested agents of the chat are part of it). stdio agents (the
MCP server is the client's own child) and orchestrator subagents (their CLI pid
travels in the work identity) keep their pid keys.

A RELAY CHAT'S PID IS ITS CLIENT'S (todo 57963c2e). The shim states the pid of
the client that started it (header X-Okuro-Relay-Client-Pid); the row carries
it as a liveness hint — never in the key — so ``close_dead_agents`` ends a chat
whose client died at its next 5-minute sweep (pid_dead) instead of after the
30-minute heartbeat timeout (<=35 min). A deploy does not touch it: the client
outlives the daemon. A shim that states no pid (older than this), or a pid that
does not exist when the call arrives, leaves the row on the heartbeat timeout.
"""

from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone


_LIVE_SUFFIX = ":live"

#: An agent's heartbeat is written at most this often (todo 857f3de7). Every
#: tool call stamps it, and each stamp was a SELECT and an UPDATE on okuro.db
#: (measured on relay P2's throwaway daemon: both on each of 5,978 calls). The
#: reaper reads it against a 30-minute timeout, so a stamp within this window
#: adds nothing — the same debounce as a relay row's ``last_seen_at``
#: (session_state.RELAY_SEEN_DEBOUNCE_S).
HEARTBEAT_DEBOUNCE_S = 30.0

#: The clock of the debounce. A name of its own so a test can move time.
_heartbeat_clock = time.monotonic

#: (store, identity key) -> (agent id, when its heartbeat was written, the pid it
#: wrote). This process's memory of its own last stamps; the row stays the truth.
_stamped: dict[tuple[str, str], tuple[str, float, int | None]] = {}
_stamped_lock = threading.Lock()


def _store_token(db) -> str:
    """Which store a stamp went to: a memory of one store never answers for another."""
    return str(getattr(db, "_path", None) or id(db))


def forget_stamps() -> None:
    """Drop this process's memory of its stamps: the next stamp of every agent writes."""
    with _stamped_lock:
        _stamped.clear()


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _my_host() -> str:
    try:
        return socket.gethostname()
    except Exception:
        return "unknown"


def _identity_key(
    provider: str,
    host: str,
    pid: int | None,
    transport: str,
    http_session_id: str | None,
) -> str:
    """Stable per-agent key.

    stdio: (provider, host, pid) uniquely identifies a CLI subprocess.
    http:  shared daemon serves many clients — key off Mcp-Session-Id.
    relay: one chat behind the thin relay — key off its relay session id.
    """
    if transport == "http" and http_session_id:
        return f"{provider}:http:{http_session_id}{_LIVE_SUFFIX}"
    if transport == RELAY_TRANSPORT and http_session_id:
        return f"{provider}:relay:{http_session_id}{_LIVE_SUFFIX}"
    return f"{provider}:{host}:{pid}{_LIVE_SUFFIX}"


#: The transport label of an agent that is one relay chat.
RELAY_TRANSPORT = "relay"


def caller_identity() -> dict:
    """The calling agent's identity for this request: ``{pid, transport, http_session_id}``.

    A relay call (``session_state.relay_base_session`` bound by /mcp/relay) is
    its chat: transport 'relay', keyed on the relay session id. Its pid is the
    CLIENT's, as the shim stated it — never this process, which is the shared
    daemon — and only while that process exists; else None. Anything else is
    this process (stdio: the MCP server is a child of its client).
    """
    try:
        from okuro.sense.session_state import RELAY_KEY_PREFIX, relay_base_session, relay_client_pid

        base = relay_base_session.get()
        client_pid = relay_client_pid.get()
    except Exception:  # noqa: BLE001 — identity plumbing never fails a call
        base, client_pid = None, None
    if base:
        # A stated pid that is not running now is no client (a launcher that
        # exited, another pid namespace): trusting it would end a live chat.
        pid = client_pid if client_pid and _pid_alive(client_pid) else None
        return {"pid": pid, "transport": RELAY_TRANSPORT, "http_session_id": base[len(RELAY_KEY_PREFIX):]}
    return {"pid": os.getpid(), "transport": "stdio", "http_session_id": None}


def _resolve(pid, transport, http_session_id) -> tuple:
    """Explicit arguments win; with none given, the caller's own identity."""
    if pid is None and transport is None and http_session_id is None:
        ident = caller_identity()
        return ident["pid"], ident["transport"], ident["http_session_id"]
    return (pid if pid is not None else (None if transport == RELAY_TRANSPORT else os.getpid()),
            transport or "stdio", http_session_id)


def upsert_heartbeat(
    provider: str,
    pid: int | None = None,
    transport: str | None = None,
    http_session_id: str | None = None,
) -> str | None:
    """Stamp a heartbeat for the current agent. Creates on first call.

    With no pid/transport given, the agent is :func:`caller_identity` — a relay
    call stamps its chat, never the daemon process. Must never raise — called
    from the MCP hot path on every tool call. Returns agent_id on success, None
    on error or skipped (provider unknown).

    Debounced: an agent this process stamped less than
    :data:`HEARTBEAT_DEBOUNCE_S` ago answers from memory, with no read and no
    write — unless the call states a relay client pid other than the one
    written (a resumed chat: its new pid is written at once). The reaper of
    this process forgets its stamps (:func:`close_dead_agents`), so an agent it
    ended is reopened by its next stamp; one ended by another process's reaper
    is reopened at the latest one window later.
    """
    if not provider or provider == "unknown":
        return None
    pid, transport, http_session_id = _resolve(pid, transport, http_session_id)
    host = _my_host()
    key = _identity_key(provider, host, pid, transport, http_session_id)
    now = _now_utc_str()

    # A relay chat's pid is not in its key: the latest client pid a call
    # states replaces the stored one (a resumed chat runs in a new
    # process); a stamp that knows none (the orchestrator's telemetry tail,
    # an older shim) keeps it. Any other transport's pid IS its key.
    new_pid = pid if transport == RELAY_TRANSPORT else None

    try:
        from okuro.db import get_db
        db = get_db()
        memo_key = (_store_token(db), key)
        at = _heartbeat_clock()
        with _stamped_lock:
            seen = _stamped.get(memo_key)
        if (seen is not None and at - seen[1] < HEARTBEAT_DEBOUNCE_S
                and (new_pid is None or new_pid == seen[2])):
            return seen[0]
        row = db.fetchone(
            "SELECT id, ended_at FROM agents WHERE identity_key = ?",
            (key,),
        )
        if row is None:
            agent_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO agents
                       (id, provider, host, pid, transport, identity_key,
                        started_at, last_heartbeat_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (agent_id, provider, host, pid, transport, key, now, now),
            )
            db.conn.commit()
            with _stamped_lock:
                _stamped[memo_key] = (agent_id, at, pid)
            return agent_id

        agent_id = row["id"]
        if row["ended_at"] is not None:
            # Pid reuse or recovered agent — reopen.
            db.execute(
                """UPDATE agents
                      SET last_heartbeat_at=?, ended_at=NULL, end_reason=NULL,
                          pid=COALESCE(?, pid)
                    WHERE id=?""",
                (now, new_pid, agent_id),
            )
        else:
            db.execute(
                "UPDATE agents SET last_heartbeat_at=?, pid=COALESCE(?, pid) WHERE id=?",
                (now, new_pid, agent_id),
            )
        db.conn.commit()
        with _stamped_lock:
            prior = seen[2] if seen is not None else None
            _stamped[memo_key] = (agent_id, at, new_pid if new_pid is not None else prior)
        return agent_id
    except Exception:
        return None


def get_current_agent_id(
    provider: str,
    pid: int | None = None,
    transport: str | None = None,
    http_session_id: str | None = None,
) -> str | None:
    """Look up agent_id for the current process without stamping a heartbeat.

    Used by session creation/report to link the session row to its agent.
    Returns None if no row exists yet — the caller should have already
    stamped a heartbeat (which creates the row) before calling this.
    """
    if not provider or provider == "unknown":
        return None
    pid, transport, http_session_id = _resolve(pid, transport, http_session_id)
    host = _my_host()
    key = _identity_key(provider, host, pid, transport, http_session_id)
    try:
        from okuro.db import get_db
        row = get_db().fetchone(
            "SELECT id FROM agents WHERE identity_key = ?",
            (key,),
        )
        return row["id"] if row else None
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    """True while a process with ``pid`` exists on this host.

    ``psutil.pid_exists``, never a bare ``os.kill(pid, 0)``: on Windows (a
    supported platform, system/service_manager.WindowsServiceManager) os.kill
    with any signal but the two CTRL events TERMINATES the process (Python
    docs, os.kill) — and since a relay chat's row carries its CLIENT's pid,
    that probe would end the owner's chat client. On POSIX psutil.pid_exists is
    the same signal-0 probe (PermissionError = exists).
    """
    try:
        from okuro.system.pid import pid_exists

        return pid_exists(pid)
    except Exception:  # noqa: BLE001 — a failed probe never ends an agent
        return True


def close_dead_agents(heartbeat_timeout_min: int = 30) -> int:
    """Reap agents whose pid is dead or whose heartbeat is stale.

    Called by the maintenance cycle alongside close_orphaned_sessions.
    Returns the number of agents closed.
    """
    from okuro.db import get_db

    # an agent ended here must be reopened by its next stamp, never answered from memory
    forget_stamps()
    db = get_db()
    my_host = _my_host()
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(minutes=heartbeat_timeout_min)

    rows = db.fetchall(
        "SELECT id, host, pid, last_heartbeat_at FROM agents WHERE ended_at IS NULL"
    )
    closed = 0
    for r in rows:
        pid_dead = False
        if r["host"] == my_host and r["pid"]:
            pid_dead = not _pid_alive(r["pid"])

        hb_old = True  # default: if parse fails, treat as stale
        try:
            hb_dt = datetime.fromisoformat(r["last_heartbeat_at"].replace("Z", "+00:00"))
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=timezone.utc)
            hb_old = hb_dt < cutoff
        except (ValueError, TypeError, AttributeError):
            pass

        if pid_dead or hb_old:
            db.execute(
                """UPDATE agents
                      SET ended_at=?, end_reason=?
                    WHERE id=? AND ended_at IS NULL""",
                (_now_utc_str(),
                 "pid_dead" if pid_dead else "heartbeat_timeout",
                 r["id"]),
            )
            closed += 1

    # Cascade: close any still-open sessions whose agent just died.
    db.execute(
        """UPDATE sessions
              SET ended_at = COALESCE(ended_at, datetime('now')),
                  end_reason = COALESCE(end_reason, 'agent_ended')
            WHERE ended_at IS NULL
              AND agent_id IN (SELECT id FROM agents WHERE ended_at IS NOT NULL)"""
    )
    db.conn.commit()
    return closed


def get_live_agents(limit: int = 50) -> list[dict]:
    """List live agents with their current open session, if any.

    Used by /api/live-agents to drive the pulse view and the "Now" page
    Live-Agents zone.
    """
    from okuro.db import get_db

    db = get_db()
    return db.fetchall(
        """
        SELECT
            a.id,
            a.provider,
            a.host,
            a.pid,
            a.transport,
            a.started_at,
            a.last_heartbeat_at,
            (SELECT s.task_hint FROM sessions s
               WHERE s.agent_id = a.id AND s.ended_at IS NULL
            ORDER BY s.started_at DESC LIMIT 1)          AS current_task_hint,
            (SELECT s.project FROM sessions s
               WHERE s.agent_id = a.id AND s.ended_at IS NULL
            ORDER BY s.started_at DESC LIMIT 1)          AS current_project,
            (SELECT s.session_id FROM sessions s
               WHERE s.agent_id = a.id AND s.ended_at IS NULL
            ORDER BY s.started_at DESC LIMIT 1)          AS current_session_id,
            (SELECT COUNT(*) FROM sessions s WHERE s.agent_id = a.id) AS total_sessions
        FROM agents a
        WHERE a.ended_at IS NULL
        ORDER BY a.last_heartbeat_at DESC
        LIMIT ?
        """,
        (limit,),
    )
