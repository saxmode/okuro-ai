-- <!-- AGENT_HEADER
-- role: code
-- purpose: artifact_status — an artifact is `partial` (saved in parts, more
--   sections to come) or `final` (complete), so a long deliverable survives a
--   session that dies before the last section.
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-24, lesson 170 (report 35e8bd84): a long deliverable
-- is written as a skeleton first, re-saved per section, and closed as final.
-- Until this column there was no way to tell a half-written row from a
-- finished one, so an agent buffered the whole document and lost all of it to
-- a context limit, a truncated reply or a provider error.
--
-- Every existing row is complete by construction (nothing could write a part
-- before this), so the default is 'final' and there is no backfill.
-- okuro.sense.artifacts._ALLOWED_STATUSES mirrors the CHECK at the python
-- layer so a bad value is refused with a reason instead of a raw IntegrityError.
--
-- Rollback: ALTER TABLE artifacts DROP COLUMN status;

ALTER TABLE artifacts ADD COLUMN status TEXT NOT NULL DEFAULT 'final'
    CHECK (status IN ('partial', 'final'));
