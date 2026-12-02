-- <!-- AGENT_HEADER
-- role: code
-- purpose: non_work_sessions — record which traced sessions are not work (harness sidechains, title calls, input that is only injected context) so markers, rates, facets and mining leave them out; record truncated injected blocks as a capture defect.
-- index: content
-- AGENT_HEADER_END -->
--
-- THE DEFECT (lesson 697, approved by the owner 2026-11-24). The harness creates
-- sessions of its own and every downstream reader scored them as work that went
-- wrong. Of the 907 mined lessons' evidence, 166 sessions were Claude Code
-- compaction sidechains (agent-acompact-*) and 20 prompt-suggestion sidechains
-- (agent-aprompt_suggestion*) — scored abandoned, underspecified, no close-out.
--
-- THE RULE lives in Python, once: okuro.sense.interaction.nonwork.classify.
-- These columns only record its verdict, written by the detector scan
-- (interaction_scanned) and by tier-0 (distill_facets). NULL means work.
--
-- WHY A COLUMN AND NOT A NEW triage VALUE. triage is CHECKed to
-- ('unusable','judge') and 'unusable' is what licenses a ledger row the
-- retention gate reads before DELETING a transcript (137). A non-work verdict
-- licenses nothing; widening that CHECK would need a table rebuild and would
-- put the two verdicts one typo apart.

ALTER TABLE interaction_scanned ADD COLUMN non_work TEXT;

ALTER TABLE distill_facets ADD COLUMN non_work TEXT;

-- Injected blocks whose end marker the capture never stored (ingesters cap a
-- row at 200 000 chars). Comma-joined kinds from
-- okuro.sense.interaction.turns.strip_injected. A defect of the capture, kept
-- apart so nothing reads the fragment as the user's words.
ALTER TABLE distill_facets ADD COLUMN capture_defect TEXT;

-- BACKFILL, structural kinds only. The two id-prefix kinds need no text, so the
-- SQL below is the Python rule's prefix test exactly (substr, case-sensitive,
-- no LIKE wildcards). The text kinds (title/summary calls, input that is only
-- injected context) are NOT copied into SQL: a second copy of a text rule
-- drifts from the first. They are recorded as sessions are re-triaged.
--
-- cluster_id is cleared with it: mining profiles clusters, and a non-work
-- session must not be a member of one. corpus.cluster_corpus skips these
-- vectors from the next clustering on. No lesson row is touched.
UPDATE distill_facets
   SET non_work = CASE
           WHEN substr(session_id, 1, 15) = 'agent-acompact-'
               THEN 'compaction_sidechain'
           ELSE 'prompt_suggestion_sidechain'
       END,
       cluster_id = NULL
 WHERE substr(session_id, 1, 15) = 'agent-acompact-'
    OR substr(session_id, 1, 24) = 'agent-aprompt_suggestion';

UPDATE interaction_scanned
   SET non_work = CASE
           WHEN substr(native_session_id, 1, 15) = 'agent-acompact-'
               THEN 'compaction_sidechain'
           ELSE 'prompt_suggestion_sidechain'
       END
 WHERE substr(native_session_id, 1, 15) = 'agent-acompact-'
    OR substr(native_session_id, 1, 24) = 'agent-aprompt_suggestion';
