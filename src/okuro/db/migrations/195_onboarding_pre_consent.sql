-- <!-- AGENT_HEADER
-- role: code
-- purpose: 195_onboarding_pre_consent — the owner's advance download
--   permission given on "Try" (owner decisions P1 = A, P2 = A): "Download
--   allowed up to N GB without asking", carried by the onboarding request
--   into its run (Task.pre_consent).
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.judgement.decide (a Try with the
-- permission) only; read by okuro.ai_models.onboarding (the consumer), which
-- hands it to start_workflow. JSON of orchestrator.authority.validate_pre_consent
-- {id, covers, subjects[], budget_gb, licence_checked, licence_evidence[],
-- given_by, surface, at, request_id}. NULL = no permission: the run asks the
-- owner at its download question (owner decision D1c).

ALTER TABLE model_onboarding_requests ADD COLUMN pre_consent TEXT;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE model_onboarding_requests DROP COLUMN pre_consent;
