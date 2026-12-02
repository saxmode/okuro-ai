-- <!-- AGENT_HEADER
-- role: code
-- purpose: 184_onboarding_request_consumer — the onboarding request row
--   carries its run (okuro-produce O8). task_id = the `model-onboarding`
--   workflow task started for it (one per request, stamped BEFORE the spawn
--   so a restart never starts a second); outcome = live | rejected | stopped
--   once status is done; note = the plain reason for a failed/cancelled end
--   or a refused start; started_at / finished_at bound the run.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.onboarding (the consumer) only.
-- Status lifecycle (no CHECK — judgement._open_request owns the closed set
-- done / cancelled / failed): queued → researching → testing → waiting →
-- done (+ outcome) | failed | cancelled.

ALTER TABLE model_onboarding_requests ADD COLUMN task_id TEXT;
ALTER TABLE model_onboarding_requests ADD COLUMN outcome TEXT;
ALTER TABLE model_onboarding_requests ADD COLUMN note TEXT;
ALTER TABLE model_onboarding_requests ADD COLUMN started_at TEXT;
ALTER TABLE model_onboarding_requests ADD COLUMN finished_at TEXT;

CREATE INDEX IF NOT EXISTS idx_onboarding_requests_status
    ON model_onboarding_requests(status, created_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_onboarding_requests_status;
--   ALTER TABLE model_onboarding_requests DROP COLUMN finished_at;
--   ALTER TABLE model_onboarding_requests DROP COLUMN started_at;
--   ALTER TABLE model_onboarding_requests DROP COLUMN note;
--   ALTER TABLE model_onboarding_requests DROP COLUMN outcome;
--   ALTER TABLE model_onboarding_requests DROP COLUMN task_id;
