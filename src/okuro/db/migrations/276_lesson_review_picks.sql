-- <!-- AGENT_HEADER
-- role: code
-- purpose: 276_lesson_review_picks — the five mined lessons okuro puts in
--   front of the owner each ISO week (owner decision 1b946350, option L1).
-- index: content
-- AGENT_HEADER_END -->
--
-- 907 lesson candidates were mined and none was ever decided (measured
-- 2026-11-23): the Lessons page existed, nothing brought him to it. Each week
-- okuro now picks five — the best-corroborated candidate per distinct
-- (class, surface, target), so five near-duplicates of one defect cannot fill
-- the week — and the human queue shows them in "Needs you" with a Decide link
-- to the Lessons page, where Approve and Reject already live.
--
-- One row per pick. The week's set is written once (sense/distill/
-- review_batch.py, daemon task lesson-review-batch) and never refilled: a
-- decided pick leaves the queue and its slot stays empty until next week, so
-- the owner sees five a week, not an endless stream. Picks are a record of
-- what was shown; the decision itself lives on distill_lessons as before.
--
-- Rollback: DROP TABLE lesson_review_picks;

CREATE TABLE IF NOT EXISTS lesson_review_picks (
    week       TEXT    NOT NULL,              -- ISO week, e.g. 2026-W48
    lesson_id  INTEGER NOT NULL,
    rank       INTEGER NOT NULL,              -- 1 = best-corroborated
    picked_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (week, lesson_id)
);
