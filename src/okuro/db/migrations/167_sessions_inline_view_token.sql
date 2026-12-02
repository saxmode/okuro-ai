-- <!-- AGENT_HEADER
-- role: code
-- purpose: 167 — a session gets a SECOND token: the browser's read/drive token,
--   separate from the agent's tool-call credential.
-- index: content
-- AGENT_HEADER_END -->
-- Migration 167 — sessions_inline.view_token_hash
--
-- THE DEFECT THIS ENDS, measured live on 2026-09-23 against this install:
-- opening a running local-model chat killed its own tool calls.
--
--   okuro.bridge.streaming.local - ERROR - local-stream: turn failed
--   httpx.HTTPStatusError: Client error '401 Unauthorized'
--     for url 'http://127.0.0.1:.../mcp/v1/'
--
-- `mcp_token_hash` was doing two jobs with one value. It is the credential
-- the SPAWNED AGENT sends on every tool call, and it was also what the
-- browser presented to the SSE stream. The column holds one hash, so issuing
-- the browser a token meant OVERWRITING the agent's — and the agent, which
-- holds its plaintext for its whole life and never re-reads the row, started
-- getting 401 from the moment the page opened.
--
-- `/api/sessions/{id}/reissue-bearer` (migration-era wave 5) has always done
-- this; its docstring even states the old plaintext is invalidated. Nothing
-- noticed because that route is a RECOVERY path taken rarely. A chat page
-- takes it every time a conversation is opened, so the latent defect became
-- the normal case.
--
-- TWO CREDENTIALS BECAUSE THERE ARE TWO PRINCIPALS, and they do not have the
-- same rights:
--
--   mcp_token_hash   — the agent. Accepted at /mcp/v1, so it can RUN TOOLS.
--   view_token_hash  — the browser. Accepted only on /api/sessions/{id}/*,
--                      so it can read the stream and drive the session
--                      (input / approve / cancel) and CANNOT call a tool.
--
-- That is a narrowing, not a widening: before this, the token handed to a
-- browser tab was literally the agent's tool-calling credential.
--
-- An ADD COLUMN plus a partial index matching the one mcp_token_hash has.
-- Existing rows read NULL, which denies — no session silently gains a second
-- way in. Idempotent via the _migrations ledger. No machine paths.

ALTER TABLE sessions_inline ADD COLUMN view_token_hash TEXT;

CREATE INDEX IF NOT EXISTS idx_sessions_inline_view_token_hash
    ON sessions_inline(view_token_hash)
    WHERE view_token_hash IS NOT NULL;
