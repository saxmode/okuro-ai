-- <!-- AGENT_HEADER
-- role: code
-- purpose: thought_authority — every thought says whether the owner endorsed
--   it, with the same vocabulary as artifacts (287) and memories (288).
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-28 (option A+): what matters about an idea is not who
-- had it but whether the owner ENDORSED it. An agent's idea he said yes to is
-- his decision; his own idea he never committed to is still an idea. Until
-- this column, capture_thought stored source='agent' for every MCP capture —
-- including the owner's own ideas — and nothing recorded endorsement at all.
--
-- Values and rules live in okuro.sense.provenance: owner_decision needs
-- owner_quote (his words, verbatim) and is printed "owner endorsed: <quote>".
-- Every existing row is 'unverified': nobody recorded an endorsement.
--
-- Rollback: ALTER TABLE thoughts DROP COLUMN authority;
--           ALTER TABLE thoughts DROP COLUMN owner_quote;

ALTER TABLE thoughts ADD COLUMN authority TEXT NOT NULL DEFAULT 'unverified'
    CHECK (authority IN ('owner_decision', 'agent_proposal', 'evidence', 'unverified'));
ALTER TABLE thoughts ADD COLUMN owner_quote TEXT;
