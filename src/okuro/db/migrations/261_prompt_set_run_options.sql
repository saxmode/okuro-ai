-- <!-- AGENT_HEADER
-- role: code
-- purpose: 261_prompt_set_run_options — the REQUEST OPTIONS of a Prompt Set (Lists)
--   run: what a single Make sends beside its words, Module and quality (the
--   camera first; the Look, the picture shape and the Module's own knobs are
--   meant to join it later) frozen on the run, so every row of the run carries
--   it. prompt_set_runs.options = JSON {camera?: <camera v1>, ...}; NULL = no
--   option set = a run exactly as before this migration.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, NULL-able, no default, no row touched: every run written before
-- this migration reads "no options" and runs as before. Written by
-- okuro.media.prompt_sets.run only, and only when an option is set — a run
-- without one writes the same INSERT it always did.
--
-- NOT in extensions/isolation._MIGRATIONS on purpose: an isolation's store
-- re-runs every file listed there on each open, and an ALTER cannot run twice.
-- An isolation's store adds this column ITSELF on every open when it is
-- missing (isolation._COLUMNS / _ensure_columns) — never dependent on okuro.db
-- having been migrated first.
-- NOT RUN by the camera-on-lists slice: the daemon applies it at boot after its snapshot.

ALTER TABLE prompt_set_runs ADD COLUMN options TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_runs DROP COLUMN options;
--   DELETE FROM _migrations WHERE name = '261_prompt_set_run_options.sql';
