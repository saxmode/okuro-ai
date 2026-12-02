-- <!-- AGENT_HEADER
-- role: code
-- purpose: 164_questionnaire_consent module
-- index: content
-- AGENT_HEADER_END -->
-- The consent record and the named sender of a people survey.
--
-- Until now neither survey transport told a respondent who was asking, why,
-- what was kept, for how long, or how to have it deleted — and nothing
-- recorded that they had agreed. Both now show a privacy notice before the
-- first question, and an import without an agreement is refused.
--
--   sender          the name the notice showed as the person asking and
--                   responsible for the answers. Chosen per survey, default
--                   the owner. Stored at mint time for a /q/{token} link, and
--                   from the returned file for an offline survey.
--   consent_at      when the respondent agreed (their device clock, UTC).
--   notice_version  which wording of the notice they agreed to
--                   (peer.survey_i18n.NOTICE_VERSION).
--
-- Offline surveys get a row here too (token 'offline-<hex>', status
-- 'applied'), so their consent AND their fill time (started_at /
-- answered_at, migration 125) land where questionnaire_timings already
-- reads them.
--
-- NULLABLE, no default, no backfill: a row answered before this migration
-- carries no consent, and inventing one would be a false record.
--
-- Rollback: ALTER TABLE person_questionnaires DROP COLUMN <col>; on
-- SQLite >= 3.35, or leave them — nothing requires them on old rows.

ALTER TABLE person_questionnaires ADD COLUMN sender TEXT;
ALTER TABLE person_questionnaires ADD COLUMN consent_at TEXT;
ALTER TABLE person_questionnaires ADD COLUMN notice_version TEXT;
