-- <!-- AGENT_HEADER
-- role: code
-- purpose: memory_authority — every memory says whose word it carries
--   (owner_decision / agent_proposal / evidence / unverified), the same
--   vocabulary artifacts carry (287), so a reader can tell the owner's rule
--   or decision from an agent's claim.
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-27 (option B: one shared labelling rule; owner
-- authority only from something the owner did). Measured that day: no memory
-- records owner confirmation. confidence above the 0.8 agent cap is reached by
-- agent reinforcement alone (+0.1 per independent agent session, up to 1.0),
-- and no caller ever passed write_memory(ratified=True). So a "decision" or
-- "convention" memory an agent wrote reads exactly like one the owner made.
--
-- Values and their rules live in okuro.sense.provenance. owner_decision needs
-- owner_quote (refused at the python layer without it). Every existing row is
-- 'unverified': nobody recorded who decided, and some older decision memories
-- DO quote real owner rulings — stamping them agent_proposal would trade one
-- false attribution for the opposite one.
--
-- Rollback: ALTER TABLE agent_memory DROP COLUMN authority;
--           ALTER TABLE agent_memory DROP COLUMN owner_quote;

ALTER TABLE agent_memory ADD COLUMN authority TEXT NOT NULL DEFAULT 'unverified'
    CHECK (authority IN ('owner_decision', 'agent_proposal', 'evidence', 'unverified'));
ALTER TABLE agent_memory ADD COLUMN owner_quote TEXT;
