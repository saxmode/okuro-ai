-- <!-- AGENT_HEADER
-- role: code
-- purpose: 180_modules_recipes — the Module contract as DATA and the
--   versioned Recipe store (okuro-produce plan 8fd459f1 R1, design
--   c6fada24 §2b/§3a, decisions D1/D2). `modules` is AUTHORITATIVE for the
--   Module list; abilities.ABILITIES and installed_modes.ABILITY_SEED become
--   seed-only (tests/ai_models/test_recipes_store.py asserts they agree with
--   these rows). `recipes` holds one row per (recipe id, version); a version
--   is immutable once tested; one live version per (module, model_ref).
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.recipes (the only writer).
--
-- modules — one row per Module (= one OUTPUT kind; its modes are the input
-- sets it serves). JSON columns:
--   output         {type, constraints{}}
--   modes          [mode id …]  (ai_models/modes.py ids; the ports follow)
--   when_modes     {mode id: engine check}   (served only when the check passes)
--   chains         {mode id: [module …]}     (served by running another Module first)
--   ports          {port: {media, required, constraints{}}}
--   user_params    {param: {kind, values|range, default}}   (the ONLY knobs Make shows)
--   quality_checks [check id …]  gates, never rankers
--   capabilities   [bundle capability …]  (which engines belong to it)
--   lineage        {supersedes?, created_from_request?}
-- placement main|more = where the Make tab lists it.
CREATE TABLE IF NOT EXISTS modules (
    id             TEXT PRIMARY KEY,
    label          TEXT NOT NULL,
    output         TEXT NOT NULL,
    modes          TEXT NOT NULL DEFAULT '[]',
    when_modes     TEXT NOT NULL DEFAULT '{}',
    chains         TEXT NOT NULL DEFAULT '{}',
    ports          TEXT NOT NULL DEFAULT '{}',
    user_params    TEXT NOT NULL DEFAULT '{}',
    quality_checks TEXT NOT NULL DEFAULT '[]',
    capabilities   TEXT NOT NULL DEFAULT '[]',
    gpu            INTEGER NOT NULL DEFAULT 1,
    judge          TEXT NOT NULL DEFAULT 'eye',
    status         TEXT NOT NULL DEFAULT 'live',      -- draft | live | retired
    placement      TEXT NOT NULL DEFAULT 'more',      -- main | more
    position       INTEGER NOT NULL DEFAULT 0,
    lineage        TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- recipes — how ONE model is used inside a Module. Identity = (id, version);
-- id is stable across versions of the same (module, model_ref). JSON
-- columns hold the design §3a groups:
--   modes        [mode id …] this version serves (empty = every Module mode)
--   runtime_pin  {comfyui, packs[], flags[]}
--   graph        ComfyUI API-format graph (runner comfy-graph only)
--   input_map    {slot: [node, field] | [[node, field] …]}
--   components   {role: file}
--   settings     {quick{}, best{}}  every value the graph needs per quality
--   size_rule    {kind, …}
--   prompt       {dialect, rewrite, negative{policy, text}}
--   weaknesses   [{text, evidence}]
--   sources      [{ref, kind, accessed, took}]
--   measured     {quick{warm_s, cold_s, vram_gb}, best{…}}
--   lineage      {note, from_gate?, rationale?, legacy_source?}
-- status draft → tested → live → retired. Test runs and decision events are
-- append-only rows in 181 (they never mutate an immutable version).
CREATE TABLE IF NOT EXISTS recipes (
    id           TEXT NOT NULL,
    version      INTEGER NOT NULL,
    module       TEXT NOT NULL,
    model_ref    TEXT NOT NULL,
    modes        TEXT NOT NULL DEFAULT '[]',
    status       TEXT NOT NULL DEFAULT 'draft',
    runner       TEXT NOT NULL,                    -- comfy-graph | comfy-builder:<family> | python | llama
    runtime_pin  TEXT NOT NULL DEFAULT '{}',
    graph        TEXT,
    input_map    TEXT NOT NULL DEFAULT '{}',
    components   TEXT NOT NULL DEFAULT '{}',
    settings     TEXT NOT NULL DEFAULT '{}',
    size_rule    TEXT NOT NULL DEFAULT '{}',
    prompt       TEXT NOT NULL DEFAULT '{}',
    weaknesses   TEXT NOT NULL DEFAULT '[]',
    sources      TEXT NOT NULL DEFAULT '[]',
    measured     TEXT NOT NULL DEFAULT '{}',
    supersedes   INTEGER,
    lineage      TEXT NOT NULL DEFAULT '{}',
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    tested_at    TEXT,
    live_at      TEXT,
    PRIMARY KEY (id, version)
);
CREATE INDEX IF NOT EXISTS idx_recipes_module_model ON recipes(module, model_ref, status);
-- One live version per (module, model_ref) — enforced by the store, too.
CREATE UNIQUE INDEX IF NOT EXISTS uq_recipes_one_live
    ON recipes(module, model_ref) WHERE status = 'live';

-- --- seed: the eight live Modules (abilities.ABILITIES + ABILITY_SEED) ------
INSERT OR IGNORE INTO modules (id, label, output, modes, when_modes, chains, ports,
    user_params, quality_checks, capabilities, gpu, placement, position) VALUES
('write', 'Write', '{"type":"text"}', '["text"]', '{}', '{}',
 '{"text":{"media":"text","required":true}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"}}',
 '["visible_tokens","time_to_answer"]', '["llm"]', 1, 'main', 1),
('see', 'See', '{"type":"text"}', '["vlm"]', '{}', '{}',
 '{"image":{"media":"image","required":true},"text":{"media":"text","required":false}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"}}',
 '["names_red_square"]', '["vlm"]', 1, 'more', 6),
('draw', 'Draw', '{"type":"image"}', '["t2i"]', '{}', '{}',
 '{"text":{"media":"text","required":true}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"},"shape":{"kind":"choice","values":["square","portrait","landscape","tall","wide"],"default":"square"},"count":{"kind":"choice","values":[1,2,4],"default":1},"engine":{"kind":"own_engine"}}',
 '["decodes","size_ok","not_blank"]', '["image"]', 1, 'main', 2),
('film', 'Film', '{"type":"video","constraints":{"seconds":[1,7]}}', '["t2v"]',
 '{"i2v":"starts_from_picture"}', '{}',
 '{"text":{"media":"text","required":true},"image":{"media":"image","required":false}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"},"seconds":{"kind":"range","range":[1,7]},"image":{"kind":"start_picture"}}',
 '["clip_ok","decodes","duration_ok"]', '["video"]', 1, 'main', 3),
('speak', 'Speak', '{"type":"audio"}', '["tts"]', '{}', '{}',
 '{"text":{"media":"text","required":true}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"}}',
 '["round_trip_words"]', '["tts"]', 0, 'main', 4),
('listen', 'Listen', '{"type":"text"}', '["stt"]', '{}', '{}',
 '{"audio":{"media":"audio","required":true}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"}}',
 '["wer_round_trip"]', '["stt"]', 0, 'more', 7),
('compose', 'Compose', '{"type":"audio","constraints":{"seconds":[5,240]}}', '["t2m-music"]',
 '{}', '{}',
 '{"text":{"media":"text","required":true}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"},"seconds":{"kind":"range","range":[5,240]}}',
 '["audible","length_ok"]', '["music"]', 1, 'main', 5),
('shape', 'Shape', '{"type":"3d"}', '["i23d"]', '{}', '{"t23d":["draw","shape"]}',
 '{"image":{"media":"image","required":false},"text":{"media":"text","required":false}}',
 '{"quality":{"kind":"choice","values":["quick","best"],"default":"quick"},"image":{"kind":"start_picture"}}',
 '["min_faces","min_vertices","not_flat"]', '["3d"]', 1, 'more', 8);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS uq_recipes_one_live;
--   DROP INDEX IF EXISTS idx_recipes_module_model;
--   DROP TABLE IF EXISTS recipes;
--   DROP TABLE IF EXISTS modules;
