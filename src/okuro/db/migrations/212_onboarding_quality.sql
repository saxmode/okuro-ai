-- <!-- AGENT_HEADER
-- role: code
-- purpose: 212_onboarding_quality — the quality the owner chose on "Try"
--   (owner, 2026-10-15: "asks the user after clicking 'try' what quality
--   should be used"), carried by the onboarding request into the onboarding
--   prompt so the research step pulls exactly those files.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.judgement.decide (a Try with a quality
-- choice) and copied by start_again; read by okuro.ai_models.onboarding_prompt.
-- JSON of okuro.ai_models.try_choices.chosen {choice small|balanced|best|only,
-- label, size_gb, precision, speed, files[{path, size_gb}]}. NULL = no choice
-- (an older Try, or a model whose files okuro could not read): research picks.

ALTER TABLE model_onboarding_requests ADD COLUMN quality TEXT;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE model_onboarding_requests DROP COLUMN quality;
