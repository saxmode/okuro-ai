-- <!-- AGENT_HEADER
-- role: code
-- purpose: 294_owner_hat_email — an owner hat may carry the email the owner uses in that hat (his work email
--   for a work hat), so the self-form's notice names it as the contact without being typed per form.
-- index: content
-- AGENT_HEADER_END -->
--
-- WHY PER HAT (lead ruling 2026-11-29, option B): the owner has several hats and wants the WORK email of the hat
-- he writes in on the form (owner decision 2026-11-29, okuro memory d25297aa: "the owner's WORK email"). One
-- profile email could not say which. The profile's identity section renders into every agent bootstrap
-- (sense/bootstrap/sections.py build_profile), so the email lives here instead.
--
-- OWNER LEVEL: agent_view.OWNER_ONLY lists owner_hats.email and agent_owner_hat drops it, like notes; the
-- people canary (tests/peer/_people_canary.py) holds it out of every agent read and both bootstrap packets.
-- Validated on write (owner_hats._validate, the self-form's email rule). NULL = none given.
--
-- Rollback: ALTER TABLE owner_hats DROP COLUMN email;

ALTER TABLE owner_hats ADD COLUMN email TEXT;
