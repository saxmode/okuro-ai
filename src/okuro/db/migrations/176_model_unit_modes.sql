-- <!-- AGENT_HEADER
-- role: code
-- purpose: 176_model_unit_modes — discovery v2 D2b. The INSTALLED side gets
--   the same mode vocabulary the candidate side got in 172: every model unit
--   and every bundle carries the okuro.ai_models.modes ids it can do, with one
--   {mode, source, rung, confidence, evidence} record per claim. Without this,
--   "which installed model takes a picture" and "which mode does no live
--   Module cover" had nothing to join on (critique ae03c32a L2).
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing is populated here: `okuro models classify-installed`
-- (one-shot backfill, --dry-run first) and the daily model-store-scan
-- (ai_models.installed_modes, sixth pass) write it.
--
--   modes            JSON array of mode ids, registry order ('[]' = none)
--   mode_claims      JSON array of {mode, source, rung, confidence, evidence}
--   mode_rung        deciding rung (0 declared seed · 1 release templates ·
--                    2 release Civitai · 3 card / release tags · 4 header)
--   mode_state       classified | component | unknown
--                    component = a PART of a model (VAE, text encoder, LoRA …)
--                    unknown   = no evidence; never guessed
--   modes_checked_at when the claims were last derived
--
-- NULL mode_state means "never classified", which differs from 'unknown'
-- ("looked, found no evidence") — the three-state rule of 152/153/172.

ALTER TABLE model_units ADD COLUMN modes TEXT;
ALTER TABLE model_units ADD COLUMN mode_claims TEXT;
ALTER TABLE model_units ADD COLUMN mode_rung INTEGER;
ALTER TABLE model_units ADD COLUMN mode_state TEXT;
ALTER TABLE model_units ADD COLUMN modes_checked_at TEXT;
CREATE INDEX IF NOT EXISTS idx_model_units_mode_state ON model_units(mode_state);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_model_units_mode_state;
--   ALTER TABLE model_units DROP COLUMN modes_checked_at;
--   ALTER TABLE model_units DROP COLUMN mode_state;
--   ALTER TABLE model_units DROP COLUMN mode_rung;
--   ALTER TABLE model_units DROP COLUMN mode_claims;
--   ALTER TABLE model_units DROP COLUMN modes;
