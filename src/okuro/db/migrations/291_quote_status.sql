-- <!-- AGENT_HEADER
-- role: code
-- purpose: quote_status — an owner_quote is checked against the owner's own
--   messages in the conversation where it was recorded, and every reader says
--   whether that check found it (artifacts, memories, thoughts).
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-28, option A: an owner_decision's proof is his
-- verbatim words, but until now the writing agent typed them in and nothing
-- checked them. okuro.sense.quote_check reads the human turns of the quote's
-- conversation (sessions.provider_session_id -> the trace store) and marks
--   unchecked  not checked yet, or the conversation is unknown to okuro
--              (Codex/Gemini under the relay forward no conversation id)
--   found      his words are in one of his own messages there
--   not_found  the transcript covers the write and his words are not in it
-- Readers print it: "owner endorsed: <q>" only when found.
--
-- quote_session_id is the okuro session that recorded the quote. A derived
-- version (a tailored artifact) inherits the quote AND this pointer, so the
-- check looks where he actually said it, not where the copy was written.
--
-- Rows that already carry a quote start 'unchecked' with their own session.
--
-- Rollback: ALTER TABLE <t> DROP COLUMN quote_status; ... DROP COLUMN quote_session_id;
--           for agent_memory, artifacts, thoughts.

ALTER TABLE agent_memory ADD COLUMN quote_status TEXT
    CHECK (quote_status IN ('unchecked', 'found', 'not_found'));
ALTER TABLE agent_memory ADD COLUMN quote_session_id TEXT;
UPDATE agent_memory SET quote_status = 'unchecked', quote_session_id = session_id
 WHERE owner_quote IS NOT NULL AND owner_quote != '';

ALTER TABLE artifacts ADD COLUMN quote_status TEXT
    CHECK (quote_status IN ('unchecked', 'found', 'not_found'));
ALTER TABLE artifacts ADD COLUMN quote_session_id TEXT;
UPDATE artifacts SET quote_status = 'unchecked', quote_session_id = session_id
 WHERE owner_quote IS NOT NULL AND owner_quote != '';

ALTER TABLE thoughts ADD COLUMN quote_status TEXT
    CHECK (quote_status IN ('unchecked', 'found', 'not_found'));
ALTER TABLE thoughts ADD COLUMN quote_session_id TEXT;
-- thoughts record no session, so an older quoted thought stays unchecked.
UPDATE thoughts SET quote_status = 'unchecked'
 WHERE owner_quote IS NOT NULL AND owner_quote != '';

CREATE INDEX IF NOT EXISTS idx_agent_memory_quote_unchecked
    ON agent_memory(quote_status) WHERE quote_status = 'unchecked';
CREATE INDEX IF NOT EXISTS idx_artifacts_quote_unchecked
    ON artifacts(quote_status) WHERE quote_status = 'unchecked';
CREATE INDEX IF NOT EXISTS idx_thoughts_quote_unchecked
    ON thoughts(quote_status) WHERE quote_status = 'unchecked';
