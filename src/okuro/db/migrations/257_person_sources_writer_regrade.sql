-- <!-- AGENT_HEADER
-- role: code
-- purpose: 257_person_sources_writer_regrade — PEOPLE-NG carried rulings on
--   the provenance ledger: a WRITER column (who wrote the row, from the
--   session, never from tool arguments); a reject TOMBSTONE (rejected_at +
--   value_sha256, the value wiped); the OWNER source type for the owner's own
--   statements; and the class-wide re-grade of rows above their tier cap
--   (owner ruling, lead ruling D-B1-1 = A, frozen shapes v1 §1).
--   NUMBER: a placeholder from the B1 branch; the lead assigns the final
--   number at landing (order: B2 person_activity, B1 person_memory_prefs,
--   then this file).
-- index: columns | writer backfill | owner rows | re-grade
-- AGENT_HEADER_END -->

-- Who wrote the row. NULL = written before this column and not derivable.
ALTER TABLE person_sources ADD COLUMN writer TEXT;
-- A rejected proposal keeps its coordinates (person, field_path, source_ref)
-- and the hash of its value, so the same claim is never proposed again; the
-- value itself is wiped (extracted_value = JSON null).
ALTER TABLE person_sources ADD COLUMN rejected_at TEXT;
ALTER TABLE person_sources ADD COLUMN value_sha256 TEXT;

-- PA3.3 put the writer on the ref ("person_update_sliders@<writer>",
-- "person_update@<origin>"); only those two refs carry it. A web ref may
-- hold an '@' of its own, so nothing else is parsed.
UPDATE person_sources
   SET writer = substr(source_ref, instr(source_ref, '@') + 1)
 WHERE writer IS NULL
   AND (source_ref LIKE 'person\_update\_sliders%@%' ESCAPE '\'
        OR source_ref LIKE 'person\_update@%' ESCAPE '\');

-- The owner's own statements were `manual` at 1.0: the People page's slider
-- writes, writer web:* (the owner-gated page). They move to the `owner` type
-- (cap 1.0), so the clamp below cannot turn an owner statement into an agent
-- assumption: the R1 guard keeps a value while its worth is above the T0
-- cap (0.3). An agent's `manual` row is at the T0 cap already and stays
-- `manual`.
UPDATE person_sources
   SET source_type = 'owner'
 WHERE source_type = 'manual'
   AND confidence > 0.3
   AND (writer = 'web' OR writer LIKE 'web:%');

-- A `manual` row whose writer nobody can name (before the ledger named one)
-- is NOT the owner's by assumption (review m-9: fail-closed `unknown`), and
-- not clamped either: this migration does not decide it. Each such row stays
-- exactly as it was until the owner decides it (open todo).
-- The re-grade: no other row above its tier's cap (sources.SOURCE_TIERS).
UPDATE person_sources SET confidence = 0.9
 WHERE source_type = 'questionnaire' AND confidence > 0.9;
UPDATE person_sources SET confidence = 0.3
 WHERE source_type IN ('manual', 'preset', 'inferred') AND confidence > 0.3
   AND NOT (source_type = 'manual' AND writer IS NULL);
UPDATE person_sources SET confidence = 0.7
 WHERE source_type IN ('eml', 'notes', 'pdf', 'web', 'url') AND confidence > 0.7;
UPDATE person_sources SET confidence = 1.0
 WHERE source_type IN ('owner', 'negotiated') AND confidence > 1.0;

CREATE INDEX IF NOT EXISTS idx_person_sources_pending
    ON person_sources (person_id, applied, field_path);
