-- <!-- AGENT_HEADER
-- role: code
-- purpose: 172_model_discovery_modes — Discovery v2 package D2. Keep the mode
--   evidence the source already publishes (HF pipeline_tag, the FULL tag list,
--   base_model) on each discovery, plus the modes derived from it by
--   okuro.ai_models.mode_classifier with one {source, rung, confidence,
--   evidence} record per claim. Until now catalog.from_hf_model fetched the
--   tags and kept five of them, so "what can this model turn into what" was
--   unanswerable from the table (audit 059a82c4 §6).
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing here is populated by the migration: every column is
-- written by `okuro.ai_models.discoveries.upsert_discovery` on the next scan.
-- NULL means "not captured / not classified yet", which is a different fact
-- from an empty JSON array ("classified, no mode found") — the same
-- three-state rule 152 and 153 set for `relation` and `interesting`.
--
--   pipeline_tag  the source's single task tag, verbatim (HF only)
--   source_tags   JSON array — EVERY tag the source returned, verbatim
--   base_model    the declared base repo (HF cardData.base_model, first)
--   modes         JSON array of okuro.ai_models.modes ids, registry order
--   mode_claims   JSON array of {mode, source, rung, confidence, evidence}
--   mode_rung     the deciding rung (1 templates · 2 Civitai · 3 HF tags ·
--                 4 header · 5 card LLM)

ALTER TABLE model_discoveries ADD COLUMN pipeline_tag TEXT;
ALTER TABLE model_discoveries ADD COLUMN source_tags TEXT;
ALTER TABLE model_discoveries ADD COLUMN base_model TEXT;
ALTER TABLE model_discoveries ADD COLUMN modes TEXT;
ALTER TABLE model_discoveries ADD COLUMN mode_claims TEXT;
ALTER TABLE model_discoveries ADD COLUMN mode_rung INTEGER;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE model_discoveries DROP COLUMN mode_rung;
--   ALTER TABLE model_discoveries DROP COLUMN mode_claims;
--   ALTER TABLE model_discoveries DROP COLUMN modes;
--   ALTER TABLE model_discoveries DROP COLUMN base_model;
--   ALTER TABLE model_discoveries DROP COLUMN source_tags;
--   ALTER TABLE model_discoveries DROP COLUMN pipeline_tag;
