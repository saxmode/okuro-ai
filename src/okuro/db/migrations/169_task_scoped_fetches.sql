-- <!-- AGENT_HEADER
-- role: code
-- purpose: 169 — a stored body can name the DISPATCHED WORK that fetched it,
--   so a reviewer can refuse a citation to a page this task never opened.
-- index: content
-- AGENT_HEADER_END -->
-- Migration 169 — source_fetch_runs.task_id / .subtask_id
--
-- WHAT THIS IS FOR. Migration 157 built an evidence store for the role-refresh
-- sweep: a registry of URLs, a content-addressed blob per distinct body, and
-- one OBSERVATION per (run, source). `verify_quote` asks that store "is this
-- sentence in the body THAT RUN fetched", and a structure finding that cannot
-- pass it does not exist. The orchestrator reviewer needs the same question
-- asked about a TASK: "is this sentence in a body THIS TASK fetched". The only
-- thing missing was a way to say which task a fetch belongs to.
--
-- WHY THE OBSERVATION ROW AND NOT `source_fetches`. The columns go on
-- `source_fetch_runs`, not on the blob table, and that is not a style
-- preference — the blob table cannot carry this answer. Migration 157 says so
-- about its own `run_id`, in its own words:
--
--     -- One row per DISTINCT body per source. `run_id` is the run that first
--     -- stored this body; the per-run linkage lives in source_fetch_runs, so
--     -- nothing reads this column to answer "what did run X see".
--
-- `source_fetches` is deduplicated by `(source_id, content_sha256)`. Two tasks
-- that fetch the same unchanged page share ONE row. A `task_id` there would
-- name whichever task stored it first, so the second task's honest fetch would
-- read as another task's evidence and the gate would refuse a citation the
-- agent actually earned. The observation row is one per (run, source) by
-- construction, which is exactly the granularity the question needs.
--
-- WHY BOTH IDS AND NOT JUST THE TASK. A task's subtasks are separate agents
-- with separate deliverables. Binding to the subtask keeps "this agent read
-- the page" distinguishable from "a sibling did", and the reviewer can still
-- ask the wider question by matching on task_id alone. Nothing is forced to
-- use the narrow one.
--
-- NULLABLE, NO DEFAULT. Every existing row was written by the poller or by
-- knowledge-fetch, neither of which belongs to dispatched work; NULL is the
-- honest value for them and no backfill can invent a better one. Nothing reads
-- these columns unless they are set, so no existing behaviour changes.
--
-- Idempotent via the _migrations ledger. No machine paths.

ALTER TABLE source_fetch_runs ADD COLUMN task_id TEXT;
ALTER TABLE source_fetch_runs ADD COLUMN subtask_id TEXT;

-- The reviewer's lookup is "every fetch of this task", optionally narrowed to
-- one subtask, so the index leads with task_id.
CREATE INDEX IF NOT EXISTS idx_source_fetch_runs_task
    ON source_fetch_runs(task_id, subtask_id);
