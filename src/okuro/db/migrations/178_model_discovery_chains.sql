-- <!-- AGENT_HEADER
-- role: code
-- purpose: 178_model_discovery_chains — discovery v2 D4. Each discovery row
--   carries the chains it UNLOCKS: typed paths of <= 2 hops through the mode
--   graph (okuro.ai_models.chains) where the candidate is one node and every
--   other node is installed or live on this computer. Requirement R4 (memory
--   2fd4a3ef): when a model makes a chain possible, it shows in the research.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing is populated here: the chain pass at the end of
-- model-suggestions and of model-store-scan writes it.
--
--   chains            JSON array of chain objects (best first, capped), each
--                     {modes, label, hops[{mode, status, members}], edges,
--                      status, new, known_good, also_needs}
--   chains_new        how many chains need THIS candidate (its mode has no
--                     installed or live member yet) — the unlock count
--   chains_total      every chain it takes part in, new or alternative
--   chains_checked_at when the chains were last derived
--
-- NULL chains = never derived; '[]' = derived, unlocks nothing (three-state
-- rule of 152/153/172/176).

ALTER TABLE model_discoveries ADD COLUMN chains TEXT;
ALTER TABLE model_discoveries ADD COLUMN chains_new INTEGER;
ALTER TABLE model_discoveries ADD COLUMN chains_total INTEGER;
ALTER TABLE model_discoveries ADD COLUMN chains_checked_at TEXT;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE model_discoveries DROP COLUMN chains_checked_at;
--   ALTER TABLE model_discoveries DROP COLUMN chains_total;
--   ALTER TABLE model_discoveries DROP COLUMN chains_new;
--   ALTER TABLE model_discoveries DROP COLUMN chains;
