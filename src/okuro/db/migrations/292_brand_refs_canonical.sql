-- <!-- AGENT_HEADER
-- role: code
-- purpose: brand_refs_canonical — every stored brand reference becomes the
--   brand's own id when it differs from it only by case (plan class A19).
-- index: content
-- AGENT_HEADER_END -->
--
-- A brand id is one id whatever its case. Measured 2026-11-28: a deck stored
-- its brand_id in lower case while the brand is stored in mixed case; the
-- lookup compared exactly, 404'd, and the deck rendered unthemed.
--
-- The code half (okuro.stack.registry.find_brand_id / normalise_brand_ref)
-- makes every lookup case-blind and every writer store the brand's own id.
-- This is the data half: rows written before it carry the id in whatever case
-- their writer used, and the UI compares a stored reference exactly
-- (prism-viewer: brands.find(b => b.id === doc.brand_id)).
--
-- A row is rewritten ONLY when no brand has its id exactly and EXACTLY ONE
-- brand has it without case. An id that names no brand stays as it is (the
-- reader reports it missing, as before); two brands that differ only by case
-- leave the row untouched rather than guess. Idempotent. updated_at is left
-- alone: nothing the owner wrote changed.
--
-- Rollback: none needed — the rewrite maps each value onto the id the reader
-- already resolves it to.

UPDATE prism_docs
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = prism_docs.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = prism_docs.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = prism_docs.brand_id COLLATE NOCASE) = 1;

-- The doc JSON carries its own copy of brand_id (prism/storage.py save_doc).
UPDATE prism_docs
   SET doc = json_set(doc, '$.brand_id', brand_id)
 WHERE brand_id IS NOT NULL
   AND json_valid(doc)
   AND json_extract(doc, '$.brand_id') IS NOT NULL
   AND json_extract(doc, '$.brand_id') <> brand_id
   AND json_extract(doc, '$.brand_id') = brand_id COLLATE NOCASE;

UPDATE companies
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = companies.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = companies.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = companies.brand_id COLLATE NOCASE) = 1;

UPDATE deliveries
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = deliveries.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = deliveries.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = deliveries.brand_id COLLATE NOCASE) = 1;

UPDATE resonance_sessions
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = resonance_sessions.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = resonance_sessions.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = resonance_sessions.brand_id COLLATE NOCASE) = 1;

UPDATE sparring_sessions
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = sparring_sessions.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = sparring_sessions.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = sparring_sessions.brand_id COLLATE NOCASE) = 1;

-- brand_assets.path keeps the folder the file was written to; only the
-- reference is rewritten, so list_assets(brand) finds the asset again.
UPDATE brand_assets
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = brand_assets.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = brand_assets.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = brand_assets.brand_id COLLATE NOCASE) = 1;

UPDATE stack_project_brand
   SET brand_id = (SELECT b.id FROM brands b WHERE b.id = stack_project_brand.brand_id COLLATE NOCASE)
 WHERE brand_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM brands b WHERE b.id = stack_project_brand.brand_id)
   AND (SELECT COUNT(*) FROM brands b WHERE b.id = stack_project_brand.brand_id COLLATE NOCASE) = 1;
