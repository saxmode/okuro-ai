-- <!-- AGENT_HEADER
-- role: code
-- purpose: 194_subtask_sweeps — the engine's own stamp of when it last swept a
--   subtask's artifacts and handovers; the C12 write-epoch fence reads it.
-- index: content
-- AGENT_HEADER_END -->
--
-- Why this migration exists
--   C12 refuses (lands at confidence 0.1) a write from a dispatch generation
--   older than the engine's last supersede sweep of that subtask. It used to
--   INFER the sweep time from MAX(updated_at) of superseded artifacts and
--   MAX(consumed_at) of superseded handovers. Both columns move for other
--   reasons: a subagent superseding its OWN earlier artifact bumps updated_at
--   (trigger), and a downstream step consuming a handover sets consumed_at.
--   With a correct time compare that demoted every revision (probed
--   2026-10-08); it stayed inert only because ' ' < 'T' made the string
--   compare false on the same date. The sweep is now recorded explicitly,
--   by the two sweep functions and by nothing else.
CREATE TABLE IF NOT EXISTS subtask_sweeps (
    task_id    TEXT NOT NULL,
    subtask_id TEXT NOT NULL,
    swept_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (task_id, subtask_id)
);
