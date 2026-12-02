-- <!-- AGENT_HEADER
-- role: code
-- purpose: 275_trace_archive_first — trace_lifecycle records which tier a
--   session was compacted at and the archive generation that holds its bodies
--   (owner decision 1b946350, option A: archive first, 30 days in full).
-- index: content
-- AGENT_HEADER_END -->
--
-- compact_traces used to mark a session done with ONE timestamp,
-- compacted_at, and select only rows where it was NULL. A session the cool
-- pass compacted (tool_result bodies nulled) was therefore never visited by
-- the cold pass: measured 2026-11-23, 259,386 assistant events older than
-- 180 days still held 489 MB of bodies the cold tier was meant to drop.
--
-- Eligibility is now "a compactable body is still stored" (measured per
-- session by compact_traces itself), so no flag can strand a session again.
-- These columns are the RECORD of what happened, not the gate:
--
--   compacted_tier      tier the session was in at its latest compaction
--   archived_at         when its bodies were last confirmed in the archive
--   archive_path        newest archive generation file holding them
--   archive_sha256      digest of that file as written
--   archive_events      events in that generation
--   archive_generation  1 = <session>.jsonl.zst, N = <session>.gN.jsonl.zst
--
-- Existing compacted rows get compacted_tier = 'cool': every one of them was
-- compacted under the old policy, which at cool dropped tool_result only.
-- That value is a record; it does not block a later pass.
--
-- Rollback:
--   ALTER TABLE trace_lifecycle DROP COLUMN archive_generation;
--   ALTER TABLE trace_lifecycle DROP COLUMN archive_events;
--   ALTER TABLE trace_lifecycle DROP COLUMN archive_sha256;
--   ALTER TABLE trace_lifecycle DROP COLUMN archive_path;
--   ALTER TABLE trace_lifecycle DROP COLUMN archived_at;
--   ALTER TABLE trace_lifecycle DROP COLUMN compacted_tier;

ALTER TABLE trace_lifecycle ADD COLUMN compacted_tier TEXT;
ALTER TABLE trace_lifecycle ADD COLUMN archived_at TEXT;
ALTER TABLE trace_lifecycle ADD COLUMN archive_path TEXT;
ALTER TABLE trace_lifecycle ADD COLUMN archive_sha256 TEXT;
ALTER TABLE trace_lifecycle ADD COLUMN archive_events INTEGER;
ALTER TABLE trace_lifecycle ADD COLUMN archive_generation INTEGER;

UPDATE trace_lifecycle SET compacted_tier = 'cool'
WHERE compacted_at IS NOT NULL AND compacted_tier IS NULL;
