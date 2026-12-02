-- <!-- AGENT_HEADER
-- role: code
-- purpose: artifact_authority — every artifact says whose word it carries
--   (owner_decision / agent_proposal / evidence) and which session wrote it,
--   so a reader can tell an agent's recommendation from an owner's decision.
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-27 ("go as recommended", options A + B's flag).
-- Measured the same day: asked "what strategic direction has the owner
-- approved?", artifact search returned three agent reports from one
-- conversation in its top five, and two local models read them as the
-- owner's approval. No approval existed. The rows carried created_by=NULL,
-- status=final, confidence=0.8 — exactly what an owner-ratified deliverable
-- looks like — and no field said who decided anything.
--
-- authority
--   owner_decision  records a decision the owner made; owner_quote holds his
--                   own words (refused at the python layer without them)
--   agent_proposal  an agent's recommendation or analysis — never the owner's
--   evidence        measured or captured facts, no decision content
--   unverified      written before this column existed. Never writable: it
--                   means "nobody recorded who decided", which is the truth
--                   about every older report and plan.
-- Older kind='evidence' rows are raw captured output by definition, so they
-- backfill to 'evidence'. Everything else stays 'unverified' — some older
-- rows DO record real owner decisions, and stamping them agent_proposal
-- would trade one false attribution for the opposite one.
--
-- session_id  the okuro telemetry session that wrote the row, derived
--             server-side like agent_memory.session_id. Search uses it (and
--             task_id) to flag results that share one source. Older rows keep
--             NULL: no backfill could honestly reconstruct it.
--
-- okuro.sense.artifacts mirrors the vocabulary at the python layer so a bad
-- value is refused with a reason instead of a raw IntegrityError.
--
-- Rollback: ALTER TABLE artifacts DROP COLUMN authority;
--           ALTER TABLE artifacts DROP COLUMN owner_quote;
--           DROP INDEX IF EXISTS idx_artifacts_session;
--           ALTER TABLE artifacts DROP COLUMN session_id;

ALTER TABLE artifacts ADD COLUMN authority TEXT NOT NULL DEFAULT 'unverified'
    CHECK (authority IN ('owner_decision', 'agent_proposal', 'evidence', 'unverified'));
ALTER TABLE artifacts ADD COLUMN owner_quote TEXT;
ALTER TABLE artifacts ADD COLUMN session_id TEXT;

UPDATE artifacts SET authority = 'evidence' WHERE kind = 'evidence';

CREATE INDEX IF NOT EXISTS idx_artifacts_session
    ON artifacts(session_id)
    WHERE session_id IS NOT NULL;
