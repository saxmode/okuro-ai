-- <!-- AGENT_HEADER
-- role: code
-- purpose: 219_model_shelf_bench_per_module — the owner's bench is kept PER
--   MODULE (okuro-produce model shelf M1b; owner decision 1c3348c3 (2),
--   2026-10-18 22:31 CEST: a model benched for one Module still works in
--   another). engine_bench changes from one row per engine id (218) to one
--   row per (Module, engine id). Seeds nothing.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 219 is the next free number at the time of writing (main, every
-- worktree and every local branch end at 218 or lower). Another unmerged
-- branch may take it too: whichever merges first keeps 219, the other
-- renumbers this ONE file on merge (db/sqlite.py: migrations are contiguous).
-- Nothing else refers to the number.
--
-- Written and read by okuro.ai_models.model_shelf (bench, unbench,
-- bench_list, benched_ids, bench_map); ai_models.abilities.ability_map marks
-- each Module's engine rows from it. No column names a Module, a model or a
-- kind.
--
-- STEPS. The runner wraps a file without transaction control in ONE
-- transaction together with its _migrations row (db/sqlite.py
-- _apply_pending), so a step that fails leaves the 218 table and its rows
-- exactly as they were and records nothing.
--   1 guard  — a 218 row names an engine, not a Module. Which Modules an
--              engine belongs to is decided in code at run time
--              (ai_models/abilities.py _module_engines: a bundle's capability
--              from its bundle.json on disk, the built-in voice engines from
--              code, the live Recipes from the store). No table holds that
--              mapping, and migrations are SQL only (db/sqlite.py reads
--              *.sql; there is no code hook), so SQL cannot carry a row to
--              its Modules. A row is never dropped unasked (the owner's
--              never-delete rule): when the table holds ANY row, the
--              migration STOPS here with
--                "CHECK constraint failed: the bench-per-Module migration
--                 stopped and changed nothing: ..." (the full sentence is the
--                 constraint below; it names no number, so a renumber at
--                 merge touches the file name only)
--              and every later boot stops at the same place. To go on: note
--              the benched engine ids, empty the 218 table once the owner
--              agrees, migrate again, then bench each engine again for its
--              Modules (PUT /api/model-shelf/modules/{id}/bench/{engine}).
--   2 create — the new table, keyed (module, engine)
--   3 carry  — nothing to carry: step 1 lets only an empty table through
--   4 drop   — the old table (empty by step 1)
--   5 rename — the new table takes the old name, so every reader keeps it
-- No foreign key, trigger, view or index refers to engine_bench (218 created
-- it alone), so this plain rebuild needs no foreign-key toggle and stays on
-- the runner's one-transaction path.
--
-- engine_bench (new)
--   module      an id of `modules`: the Module the engine is benched for
--   engine      an engine id of the ability map (bundle, built-in or runtime)
--   benched_at  when the owner benched it

CREATE TEMP TABLE model_shelf_bench_guard (
    rows_by_engine_id  INTEGER NOT NULL,
    CONSTRAINT "the bench-per-Module migration stopped and changed nothing: engine_bench holds rows benched by engine id alone, and SQL cannot tell which Modules each engine belongs to. Note the rows, empty the table once the owner agrees, migrate again, then bench each engine again per Module"
        CHECK (rows_by_engine_id = 0)
);
INSERT INTO model_shelf_bench_guard (rows_by_engine_id) SELECT COUNT(*) FROM engine_bench;
DROP TABLE model_shelf_bench_guard;

CREATE TABLE engine_bench_by_module (
    module       TEXT NOT NULL,
    engine       TEXT NOT NULL,
    benched_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (module, engine)
);

DROP TABLE engine_bench;
ALTER TABLE engine_bench_by_module RENAME TO engine_bench;

-- ROLLBACK (statement, not a file — this repo has no rollback files), only
-- while the table is empty or after its rows were noted:
--   DROP TABLE engine_bench;
--   CREATE TABLE engine_bench (engine TEXT PRIMARY KEY,
--       benched_at TEXT NOT NULL DEFAULT (datetime('now')));
