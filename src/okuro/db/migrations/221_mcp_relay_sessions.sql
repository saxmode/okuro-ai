-- <!-- AGENT_HEADER
-- role: code
-- purpose: 218_mcp_relay_sessions — the durable half of one relay session's
--   gate state (okuro MCP thin relay, plan 0cc37727 P2). One row per relay
--   state key; the in-process dict stays the working copy.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 218 because this branch's base ends at 217 and migrations must be
-- contiguous (db/sqlite.py _check_gap). Main has moved past 217 since, so at
-- the combined relay merge this ONE file is renumbered to the next free
-- number on main. Nothing else refers to the number: tests find this file by
-- its name.
--
-- Why a table of its own
--   tool_invocations.session_id has a foreign key to sessions_inline
--   (042_signals_and_sessions.sql), so the inline rebuild cannot replay a
--   relay session. A relay session also has no bearer row to vouch for it:
--   its identity is the client session id the stdio shim states on every call.
--
-- Written and read by okuro.sense.relay_store, through okuro.sense.session_state
-- only. Rows are NEVER deleted by that code; retention is an open owner
-- decision (P2 report), not a code default.
--
-- id                 the state key: relay:<sid> or relay:<sid>/agent:<id>
--                    (at most 6 + 128 + 7 + 64 = 205 characters)
-- provider           the caller's provider label, 'unknown' when none was given
-- client_session_id  <sid>: the client session the shim names, shared by a
--                    session and its nested agents
-- relay_protocol     the shim's relay protocol on the last write; NULL when the
--                    write happened outside a relay call
-- state_json         the DURABLE keys of the state dict only
--                    (session_state.DURABLE_KEYS), as one JSON object. Every
--                    write goes through the okuro.db connection, whose write
--                    seam replaces a keyring value with [secret:<name>]
-- created_at         first write (UTC, 'YYYY-MM-DD HH:MM:SS')
-- last_seen_at       the last call, refreshed at most once per 30 s per row

CREATE TABLE IF NOT EXISTS mcp_relay_sessions (
    id                 TEXT PRIMARY KEY,
    provider           TEXT NOT NULL DEFAULT 'unknown',
    client_session_id  TEXT NOT NULL,
    relay_protocol     INTEGER,
    state_json         TEXT NOT NULL DEFAULT '{}',
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

-- The retention sweep the owner is asked about reads rows by age.
CREATE INDEX IF NOT EXISTS idx_mcp_relay_sessions_last_seen
    ON mcp_relay_sessions (last_seen_at);
