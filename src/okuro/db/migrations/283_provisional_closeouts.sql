-- <!-- AGENT_HEADER
-- role: code
-- purpose: provisional_closeouts — the closeout okuro writes ITSELF for a
--   session that ended (idle, reconnect, unreachable) without session_report
--   (lesson 676, owner decision 2026-11-24, artifact 35e8bd84). The next
--   bootstrap in the project shows it; the agent confirms or corrects it.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. The next free number on this branch's base. Nothing refers to the
-- number: tests find this file by its name suffix.
--
-- Additive only: one new table, one index. No backfill — the reconciler
-- (okuro.sense.closeout_reconciler) looks back 24 hours, so sessions that
-- ended before the deploy are never written.
--
--   id            pc_<12 hex>
--   session_id    the okuro session (sessions.session_id) it closes. UNIQUE:
--                 one provisional closeout per session, written once.
--   project       the session's project (the bootstrap that shows it)
--   provider      the session's provider
--   reason        idle | reconnect | unreachable
--   auto_closed   always 1: okuro wrote it, not the agent
--   record_json   what okuro's own records say the session did: tool calls,
--                 artifacts written, todos opened / closed, memory writes,
--                 progress, the last tool call, the closeout steps missing
--   status        provisional -> confirmed | corrected (closeout_confirm)
--   resolved_at / resolved_by / correction   who confirmed or corrected it
--
-- Rollback: DROP TABLE provisional_closeouts;

CREATE TABLE IF NOT EXISTS provisional_closeouts (
    id           TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL UNIQUE,
    project      TEXT,
    provider     TEXT,
    reason       TEXT NOT NULL CHECK (reason IN ('idle', 'reconnect', 'unreachable')),
    auto_closed  INTEGER NOT NULL DEFAULT 1,
    record_json  TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'provisional'
                 CHECK (status IN ('provisional', 'confirmed', 'corrected')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at  TEXT,
    resolved_by  TEXT,
    correction   TEXT
);

CREATE INDEX IF NOT EXISTS idx_provisional_closeouts_project_status
    ON provisional_closeouts (project, status, created_at);
