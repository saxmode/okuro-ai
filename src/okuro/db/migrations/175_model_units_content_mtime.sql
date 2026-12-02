-- <!-- AGENT_HEADER
-- role: code
-- purpose: 175_model_units_content_mtime — discovery v2 D1b. The newest mtime
--   over a unit's files, recorded by the stat-only store walk. With size it is
--   the "did this unit change" signal: the daily walk (every store, raid
--   included) re-identifies only units that are new or whose size/mtime
--   changed, and never reads a byte of an unchanged one.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, nullable. NULL = not walked since this migration; the first walk
-- fills it without resetting any identity (a NULL is never "changed").

ALTER TABLE model_units ADD COLUMN content_mtime REAL;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE model_units DROP COLUMN content_mtime;
