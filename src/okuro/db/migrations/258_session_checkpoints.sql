-- <!-- AGENT_HEADER
-- role: code
-- purpose: 258_session_checkpoints — Context Relay saves: the full working
--   state an agent session writes BEFORE its provider compacts the context
--   window, keyed by the NATIVE session id the provider hook hands the agent
--   (Claude session_id, Codex thread id, Antigravity conversationId). Keyed
--   natively, not by okuro's own session id, because the relay's hooks only
--   know the native id and okuro's server-side identity is not trustworthy
--   when agent CLIs run nested or concurrently (memory cde44d54). A rolling
--   save supersedes the previous one; rows are never deleted by the relay.
-- index: session_checkpoints
-- AGENT_HEADER_END -->
CREATE TABLE IF NOT EXISTS session_checkpoints (
    id                TEXT PRIMARY KEY,            -- ck-<hex12>
    native_session_id TEXT NOT NULL,               -- the provider's own session id
    provider          TEXT NOT NULL DEFAULT 'unknown',
    okuro_session_id  TEXT,                        -- okuro telemetry session at write time, if any
    project           TEXT,
    context_tokens    INTEGER,                     -- context size the hook reported, if known
    brief_json        TEXT NOT NULL,               -- goal, state, next_step, done, open_threads, ...
    supersedes        TEXT,                        -- the previous checkpoint of the same session
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_session_checkpoints_native
    ON session_checkpoints(native_session_id, created_at);
