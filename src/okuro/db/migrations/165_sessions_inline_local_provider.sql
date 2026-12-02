-- <!-- AGENT_HEADER
-- role: code
-- purpose: 165 — allow 'local' as a sessions_inline provider (local-model agent sessions).
-- index: content
-- AGENT_HEADER_END -->
-- Migration 165 — allow 'local' as a sessions_inline provider.
--
-- The streaming registry gained a LocalStreamAdapter (bridge/streaming/
-- local.py): an agent loop over an ACTIVATED local model, reached through
-- okuro's loopback gateway, with okuro's tools called over the per-session
-- HTTP MCP mount. Both of its surfaces — inline sessions and the
-- `local_agent_run` MCP tool — create a sessions_inline row, because that row
-- is what the per-session bearer resolves to, and the bearer is what puts the
-- loop's tool calls behind the same tier matrix and approval gate as every CLI
-- provider. Without this migration the INSERT dies with:
--
--   sqlite3.IntegrityError: CHECK constraint failed:
--   provider IN ('claude','antigravity','codex','ollama','vllm')
--
-- 'local' is a NEW value rather than a reuse of 'ollama' / 'vllm': those name
-- an inference server, 'local' names okuro's own gateway, which routes to
-- whichever engine serves the activated bundle (llama.cpp today). A row
-- labelled 'vllm' for a llama.cpp run would be a false audit record.
--
-- SQLite cannot ALTER a CHECK constraint, so this is the 102 pattern: the
-- 12-step rebuild (new table, copy, drop, rename, recreate indexes). The
-- column list is the CURRENT one — 102's fifteen plus the eight that 122
-- (work identity) and 128 (agent identity) added since. Every column is
-- copied by name so no value can land in the wrong slot.
--
-- foreign_keys=OFF matters here beyond style: tool_invocations.session_id
-- REFERENCES sessions_inline(id) ON DELETE CASCADE, so with foreign keys ON
-- the DROP TABLE below would run an implicit DELETE and cascade the whole
-- audit ledger away. The PRAGMA is a no-op inside a transaction, so it sits
-- BEFORE the BEGIN; the rebuild itself is atomic (BEGIN … COMMIT), and the
-- migration runner runs a PRAGMA-bearing migration as authored.
--
-- No existing row changes value. Idempotent via the _migrations ledger.
-- No machine paths.

PRAGMA foreign_keys=OFF;

BEGIN;

CREATE TABLE sessions_inline_new (
    id                   TEXT PRIMARY KEY,
    todo_id              TEXT REFERENCES todos(id) ON DELETE CASCADE,
    provider             TEXT NOT NULL
                         CHECK (provider IN ('claude','antigravity','codex','local','ollama','vllm')),
    model                TEXT,
    system_prompt_hash   TEXT,
    started_at           TEXT NOT NULL DEFAULT (datetime('now')),
    last_event_at        TEXT,
    ended_at             TEXT,
    status               TEXT NOT NULL DEFAULT 'running'
                         CHECK (status IN ('running','paused','done','cancelled','error')),
    transcript_path      TEXT,
    approval_overrides   TEXT NOT NULL DEFAULT '{}',
    mcp_token_hash       TEXT,
    mcp_token_expires_at TEXT,
    provider_session_id  TEXT,
    is_agentic           INTEGER NOT NULL DEFAULT 0,
    task_id              TEXT,
    subtask_id           TEXT,
    dispatch_epoch       TEXT,
    agent_pid            INTEGER,
    agent_host           TEXT,
    subtask_role         TEXT,
    agent_provider       TEXT,
    session_type         TEXT
);

INSERT INTO sessions_inline_new (
    id, todo_id, provider, model, system_prompt_hash,
    started_at, last_event_at, ended_at, status, transcript_path,
    approval_overrides, mcp_token_hash, mcp_token_expires_at,
    provider_session_id, is_agentic,
    task_id, subtask_id, dispatch_epoch, agent_pid, agent_host,
    subtask_role, agent_provider, session_type
)
SELECT
    id, todo_id, provider, model, system_prompt_hash,
    started_at, last_event_at, ended_at, status, transcript_path,
    approval_overrides, mcp_token_hash, mcp_token_expires_at,
    provider_session_id, is_agentic,
    task_id, subtask_id, dispatch_epoch, agent_pid, agent_host,
    subtask_role, agent_provider, session_type
FROM sessions_inline;

DROP TABLE sessions_inline;

ALTER TABLE sessions_inline_new RENAME TO sessions_inline;

-- Recreate all six indexes EXACTLY as they were (102's four + 122's two).
-- DROP TABLE takes them with it, so anything not restated here is silently
-- lost — including the partial-index WHERE clauses.
CREATE INDEX IF NOT EXISTS idx_sessions_inline_todo
    ON sessions_inline(todo_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_inline_active
    ON sessions_inline(status) WHERE status IN ('running','paused');
CREATE INDEX IF NOT EXISTS idx_sessions_inline_mcp_token_hash
    ON sessions_inline(mcp_token_hash)
    WHERE mcp_token_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_sessions_inline_provider_session_id
    ON sessions_inline(provider_session_id)
    WHERE provider_session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_sessions_inline_work
    ON sessions_inline(task_id, subtask_id)
    WHERE task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_sessions_inline_task_status
    ON sessions_inline(task_id, status)
    WHERE task_id IS NOT NULL;

COMMIT;

PRAGMA foreign_keys=ON;
