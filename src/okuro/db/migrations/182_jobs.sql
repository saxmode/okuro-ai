-- <!-- AGENT_HEADER
-- role: code
-- purpose: 182_jobs — the durable job store (okuro.jobs, package O4). One row
--   per long step the orchestrator or onboarding starts (shell command, GPU
--   job, later pull / test_batch / research). Each job runs in its own
--   transient systemd user unit okuro-job-<id>; the row's owner is that UNIT
--   NAME, never a pid, so the job survives the death of whoever started it.
-- index: content
-- AGENT_HEADER_END -->
--
-- WHICH STORE OWNS WHICH KIND (do not merge them):
--   make_jobs  (media/make.py, created ad hoc)  = Make runs, owned by the API
--              process (pid + start), resumed by _make_resume_loop.
--   jobs       (this table, okuro.jobs)         = orchestrator / onboarding
--              long steps, owned by a systemd unit, settled by
--              okuro.jobs.reconcile().
--   mcp/jobs.py and inference/studio_jobs.py stay in memory by design.
--
-- state: queued | running | waiting_gpu | done | failed | cancelled | requeued
--   requeued = not a failure (night skip 79, lease timeout 75, okuro-gpu
--   down 69, a GPU-wait "timed out", the 03:30-06:30 quiet window); it starts
--   again once not_before has passed.
-- Timestamps: ISO-8601 UTC with a Z (okuro.clock.utc_iso) — they sort as text.
--
-- Additive. okuro.jobs.store also runs these statements (all IF NOT EXISTS)
-- so the table exists before the ledger has applied this file.

CREATE TABLE IF NOT EXISTS jobs (
    id           TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,                 -- okuro.jobs.kinds registry key
    owner_unit   TEXT NOT NULL,                 -- okuro-job-<id> (systemd user unit)
    args         TEXT NOT NULL DEFAULT '{}',    -- JSON, shape owned by the kind
    state        TEXT NOT NULL DEFAULT 'queued',
    exit_code    INTEGER,
    reason       TEXT,                          -- plain words: why failed / requeued
    attempts     INTEGER NOT NULL DEFAULT 0,    -- launches so far
    lost         INTEGER NOT NULL DEFAULT 0,    -- runs whose unit ended without an exit code
    result_path  TEXT,
    log_path     TEXT,
    task_id      TEXT,
    subtask_id   TEXT,
    not_before   TEXT,                          -- earliest (re)start, UTC ISO
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_jobs_task ON jobs(task_id, subtask_id);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_jobs_task;
--   DROP INDEX IF EXISTS idx_jobs_state;
--   DROP TABLE IF EXISTS jobs;
