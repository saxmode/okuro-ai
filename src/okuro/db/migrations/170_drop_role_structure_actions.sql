-- <!-- AGENT_HEADER
-- role: code
-- purpose: 170_drop_role_structure_actions — turn the open rows of the
--   deleted structural-maintenance engine into todos, then drop its three
--   tables.
-- index: content
-- AGENT_HEADER_END -->
--
-- A SECOND ORCHESTRATOR, DELETED.
--
-- `role_structure_actions` was a work queue with its own state machine
-- (proposed → researched → planned → critiqued → approved → implemented →
-- verified, plus rejected / superseded / restored), its own review gate, its
-- own dispatch claim and its own panel. okuro already has all four of those
-- things, once, in the orchestrator — and it had them while this table was
-- being built.
--
-- Two engines for one job are not a fallback. They are two places the same
-- defect has to be fixed, and the duplicate is the one that does not get the
-- fix. The evidence is on the clock: the weekly structural run
-- `task-rolestruct-20260921-060005-…` had been parked since 2026-09-21 in a
-- decision gate with an empty decision list, and the orchestrator's own stop
-- cannot clear a task in `waiting_user` — so neither engine could move it.
--
-- The owner ruled on 2026-09-30: delete the dead engine now, close the four
-- flow gaps as a generic orchestrator step afterwards, and build the roles
-- flow definition last. See the plan artifact "S5 dissolve — measured cut
-- list (2026-09-30)".
--
-- WHAT REPLACES IT. The mechanical half of the work — compute a plan, diff
-- it, write it, verify it, reverse it — stays in
-- `okuro/roles/structural_update.py` and is now entered with a PLAN ARTIFACT
-- id instead of a row id. The ordering, the approval and the review become a
-- normal flow with a decision gate. A dead source feed becomes a todo (see
-- `roles/source_poll.open_health_actions`), because a thing somebody has to
-- act on is what a todo already is.
--
-- ------------------------------------------------------------------------
-- WHY THE OPEN ROWS BECOME TODOS AND ARE NOT SIMPLY DROPPED.
--
-- A row in a terminal state is history: `verified`, `rejected`,
-- `superseded` and `restored` all record a decision that was taken, and the
-- decision does not become untaken because the table hosting it goes. Those
-- rows leave with the table.
--
-- Everything else is an OPEN COMMITMENT. Somebody noticed that a spec moved
-- and okuro's roles had not followed; dropping that silently would lose the
-- finding and keep the symptom. So each such row becomes a todo carrying its
-- own title and, in the detail, the source, the run and the state it had
-- reached. The todo is the honest shape: the work is still owed and there is
-- no longer a machine that would do it by itself.
--
-- Measured against the live store on 2026-09-30: two open rows, both
-- `source_health` alarms on the arXiv feed. Written as a set-based INSERT
-- rather than against that count, because a fresh install has none and a
-- store polled once more before this migration lands has three.
--
-- `source` is 'system': the rows were opened by the poller and by agents,
-- never typed by the user, and `todos.source` has a CHECK that allows
-- exactly user / agent / system / ingress.
--
-- `source_event_id` is derived from the action id, so this conversion
-- deduplicates against itself and against the poller's own key shape
-- (`roles.source_health:<source>:<alarm>`) rather than colliding with it.
--
-- ------------------------------------------------------------------------
-- WHY DROP AND NOT KEEP THE TABLE AROUND EMPTY.
--
-- An empty table with no writer is an invitation. The next session that
-- greps for "where do structural findings go" finds a schema, a CHECK
-- constraint listing ten states and four migrations of history, and
-- reasonably concludes the container is the answer. DP09: remove before add.
-- The history stays readable in migrations 158, 160 and 163, which is where
-- history belongs.
--
-- Three tables go together because they are one structure: the container,
-- its event log, and the singleton claim its dispatcher took. Nothing else
-- references any of them — `role_structure_sources`, `source_fetches` and
-- `source_fetch_runs` (migration 157) are the SOURCE REGISTRY and they stay,
-- because `GET /api/roles/structure-sources` still reads them and
-- `roles/evidence.py` still writes them.
--
-- DROP TABLE removes a table's indexes with it; the explicit DROP INDEX
-- statements are here so a reader of this file can see the whole set that
-- leaves, and every statement carries IF EXISTS so a store that never had
-- these tables migrates as cleanly as one that did.

-- ── the open commitments, before anything is dropped ────────────────

INSERT INTO todos (
    id, title, detail, status, priority, project,
    source, source_event_id, context
)
SELECT
    lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4'
        || substr(lower(hex(randomblob(2))), 2) || '-'
        || substr('89ab', abs(random()) % 4 + 1, 1)
        || substr(lower(hex(randomblob(2))), 2) || '-'
        || lower(hex(randomblob(6))),
    a.title,
    'Carried over from the deleted role-structure action container '
        || '(migration 170).' || char(10) || char(10)
        || 'state at cut : ' || COALESCE(a.state, '—') || char(10)
        || 'kind         : ' || COALESCE(a.kind, '—') || char(10)
        || 'source       : ' || COALESCE(a.source_id, '—') || char(10)
        || 'run          : ' || COALESCE(a.run_id, '—') || char(10)
        || 'evidence     : ' || COALESCE(a.evidence_url, '—') || char(10)
        || 'roles named  : ' || COALESCE(a.affected_role_ids, '[]') || char(10)
        || char(10)
        || 'The engine that would have carried this to done no longer '
        || 'exists. The work is still owed; it is now somebody''s to pick '
        || 'up, or to drop on purpose.',
    'open',
    2,
    'okuro',
    'system',
    'roles.structure_action:' || a.id,
    json_object(
        'action_id', a.id,
        'state_at_cut', a.state,
        'kind', a.kind,
        'source_id', a.source_id,
        'run_id', a.run_id,
        'migrated_by', 'migration-170'
    )
FROM role_structure_actions a
WHERE a.state NOT IN ('verified', 'rejected', 'superseded', 'restored');

-- ── the engine's own schema ─────────────────────────────────────────

DROP INDEX IF EXISTS idx_role_structure_dispatch_claims_open;
DROP TABLE IF EXISTS role_structure_dispatch_claims;

DROP INDEX IF EXISTS idx_role_structure_action_events_action;
DROP TABLE IF EXISTS role_structure_action_events;

DROP INDEX IF EXISTS idx_role_structure_actions_open_health;
DROP INDEX IF EXISTS idx_role_structure_actions_run;
DROP INDEX IF EXISTS idx_role_structure_actions_source;
DROP INDEX IF EXISTS idx_role_structure_actions_kind;
DROP INDEX IF EXISTS idx_role_structure_actions_state;
DROP TABLE IF EXISTS role_structure_actions;
