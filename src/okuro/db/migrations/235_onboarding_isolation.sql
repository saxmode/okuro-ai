-- <!-- AGENT_HEADER
-- role: code
-- purpose: 235_onboarding_isolation — the isolation (okuro.extensions.isolation)
--   a Try was made inside. A request that names one runs inside it or not at
--   all: the consumer (ai_models/onboarding.consume_once) leaves it queued
--   with a note until okuro's onboarding can carry that isolation — it never
--   runs outside it. NULL = a normal Try.
-- index: content
-- AGENT_HEADER_END -->

ALTER TABLE model_onboarding_requests ADD COLUMN isolation TEXT;

-- Down:
--   ALTER TABLE model_onboarding_requests DROP COLUMN isolation;
