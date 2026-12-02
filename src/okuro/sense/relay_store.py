# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: SQL for the mcp_relay_sessions table — load one row, write one row,
#   refresh last_seen_at, delete rows idle past the owner's retention window.
#   No policy: okuro.sense.session_state decides WHEN.
# index: constants | _db | _now | load | upsert | touch | delete_idle | count
# AGENT_HEADER_END -->
"""The durable half of a relay session's gate state, and nothing else.

Policy lives in :mod:`okuro.sense.session_state` — which keys are durable,
when a write is due, when an idle dict leaves memory. This module only talks
to the table, so the write count is easy to observe (tests and the latency
measurement wrap :func:`upsert` and :func:`touch`).

EVERY WRITE GOES THROUGH ``get_db()``. Its connection class is the write seam
(okuro.keyring.write_seam.RedactingConnection), which replaces any keyring
value in a string parameter of an INSERT or UPDATE with ``[secret:<name>]``.
``state_json`` is such a parameter, so a secret that reached a durable field —
a task hint is free text — is stored redacted. tests/sense/test_relay_state.py
proves it on the real path.

A SHORT LOCK WAIT, ON PURPOSE. okuro.db waits up to 120 s for the writer lock.
These writes run on the MCP serving loop (post_tool_call) where a long wait
would stall every relay session at once, so they wait at most
:data:`WRITE_BUSY_TIMEOUT_MS` and raise; the caller keeps the change in memory
and retries on the session's next call.

ONE DELETE, THE RETENTION SWEEP. Owner decision 2026-10-18 23:25 CEST (memory
75589e25): a row idle for more than :data:`RETENTION_DAYS` days is removed by
the daemon's EXISTING session-hygiene task (okuro.daemon._handlers.
session_hygiene, every 5 min); 7 days and "never" were rejected. Nothing else
deletes a row — tests/sense/test_relay_state.py pins exactly one DELETE here.
"""

from __future__ import annotations

from datetime import datetime, timezone

#: The table, named once.
TABLE = "mcp_relay_sessions"

#: Longest wait for the writer lock before a write gives up (and is retried on
#: the next call). See the module docstring.
WRITE_BUSY_TIMEOUT_MS = 500

#: A row whose last_seen_at is more than this many days old is removed by the
#: session-hygiene sweep. Owner decision, see the module docstring.
RETENTION_DAYS = 30


def _now(ts: float | None = None) -> str:
    """UTC in SQLite's datetime('now') format, which the table defaults use."""
    when = (
        datetime.fromtimestamp(ts, tz=timezone.utc) if ts is not None
        else datetime.now(timezone.utc)
    )
    return when.strftime("%Y-%m-%d %H:%M:%S")


def load(key: str) -> str | None:
    """The stored ``state_json`` of ``key``, or None when there is no row.

    Raises on a database error; the caller decides what a failed read means.
    """
    from okuro.db import get_db

    row = get_db().fetchone(f"SELECT state_json FROM {TABLE} WHERE id = ?", (key,))
    if row is None:
        return None
    return row["state_json"] if isinstance(row, dict) else row[0]


def upsert(
    key: str,
    *,
    client_session_id: str,
    provider: str,
    relay_protocol: int | None,
    state_json: str,
    ts: float | None = None,
) -> None:
    """Write ``state_json`` for ``key`` and stamp ``last_seen_at``. One statement.

    ``created_at`` is set by the first write only. A NULL ``relay_protocol``
    (a write outside a relay call) keeps whatever the row already had.
    """
    from okuro.db import get_db, temporary_busy_timeout

    now = _now(ts)
    db = get_db()
    with temporary_busy_timeout(db, WRITE_BUSY_TIMEOUT_MS):
        db.execute(
            f"""
            INSERT INTO {TABLE}
                (id, provider, client_session_id, relay_protocol, state_json,
                 created_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                provider       = excluded.provider,
                relay_protocol = COALESCE(excluded.relay_protocol, relay_protocol),
                state_json     = excluded.state_json,
                last_seen_at   = excluded.last_seen_at
            """,
            (key, provider or "unknown", client_session_id, relay_protocol,
             state_json, now, now),
        )


def touch(key: str, *, ts: float | None = None) -> None:
    """Refresh ``last_seen_at`` of an existing row. A missing row is a no-op."""
    from okuro.db import get_db, temporary_busy_timeout

    db = get_db()
    with temporary_busy_timeout(db, WRITE_BUSY_TIMEOUT_MS):
        db.execute(
            f"UPDATE {TABLE} SET last_seen_at = ? WHERE id = ?", (_now(ts), key)
        )


def delete_idle(days: float = RETENTION_DAYS, *, ts: float | None = None) -> list[str]:
    """Delete every row last seen more than ``days`` days before ``ts`` (now).

    One statement, so a row refreshed between a read and the delete can never
    be reported as deleted. Returns the deleted ids. Waits for the writer lock
    at most :data:`WRITE_BUSY_TIMEOUT_MS` and raises; the sweep runs again in
    five minutes.
    """
    from okuro.db import get_db, temporary_busy_timeout

    now = ts if ts is not None else datetime.now(timezone.utc).timestamp()
    cutoff = _now(now - days * 86400.0)
    db = get_db()
    with temporary_busy_timeout(db, WRITE_BUSY_TIMEOUT_MS):
        rows = db.fetchall(
            f"DELETE FROM {TABLE} WHERE last_seen_at < ? RETURNING id", (cutoff,)
        )
    return sorted(r["id"] if isinstance(r, dict) else r[0] for r in rows)


def count() -> int:
    """How many rows the table holds."""
    from okuro.db import get_db

    row = get_db().fetchone(f"SELECT COUNT(*) AS n FROM {TABLE}")
    return int(row["n"] if isinstance(row, dict) else row[0])


__all__ = [
    "RETENTION_DAYS",
    "TABLE",
    "WRITE_BUSY_TIMEOUT_MS",
    "count",
    "delete_idle",
    "load",
    "touch",
    "upsert",
]
