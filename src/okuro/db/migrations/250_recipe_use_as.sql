-- <!-- AGENT_HEADER
-- role: code
-- purpose: 250_recipe_use_as — okuro-studio v2 package S3ab: (1) the
--   catalogue table recipe_use_as, one EVIDENCE row per (Recipe version,
--   "use as" role) okuro could not derive from the Recipe itself; (2) the one
--   role word Module ports carried before the catalogue ("last") rewritten to
--   its catalogue id ("end_frame"); (3) the rows the S0-A3 role atlas proved
--   for Recipe versions of this install.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge (main was at 246 when written); renumber if
-- another lands first (the runner refuses a gap or a shared number —
-- db/sqlite.py _check_gap). Nothing refers to the number: the test finds the
-- file by its name after it.
--
-- (1) recipe_use_as — okuro.db ONLY. It is catalogue, like `recipes`: an
-- isolation's store never holds it (not in extensions/isolation.TABLES; its
-- reader resolves its handle with isolation.unscoped()).
--   recipe_id, version  the Recipe version the row speaks for (versions are
--                       immutable once tested, so a row never goes stale
--                       under its version; a new version derives afresh)
--   use_as              an id of the catalogue (media/use_as.USE_AS)
--   how                 the badge: exact | two_step | by_words | none
--   via                 JSON: what carries the role (port, slots, translator
--                       part, mode …)
--   evidence            plain words + where it was seen (slot or port names,
--                       a report id) — a row without evidence is refused
--   source              who wrote it: atlas (the S0-A3 role atlas), later
--                       test_run (a test batch proved it), owner
-- A stored row OVERRIDES what media/use_as_coverage derives for that role.
CREATE TABLE IF NOT EXISTS recipe_use_as (
    recipe_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    use_as      TEXT NOT NULL,
    how         TEXT NOT NULL CHECK (how IN ('exact', 'two_step', 'by_words', 'none')),
    via         TEXT NOT NULL DEFAULT '{}',
    evidence    TEXT NOT NULL CHECK (length(trim(evidence)) > 0),
    source      TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (recipe_id, version, use_as)
);

-- (2) "last" -> "end_frame" in every Module row's ports. recipes.ROLE_PORTS
-- wrote role "last" on flf2v's end_image port (2026-10-07) — the only role
-- word okuro ever wrote (measured 2026-11-05: 1 of 14 Module rows,
-- first-last-picture-video). Every port whose role is "last" is rewritten,
-- whatever its name; every other port and key stays as it was. A row that is
-- not JSON is left alone. recipes.check_ports still reads "last" as
-- "end_frame" (an old export or caller keeps working). Idempotent: once no
-- port says "last", the WHERE matches nothing. updated_at stays.
UPDATE modules
   SET ports = (
       SELECT json_group_object(p.key,
                  CASE WHEN p.type = 'object' AND json_extract(p.value, '$.role') = 'last'
                       THEN json_set(p.value, '$.role', 'end_frame')
                       WHEN p.type IN ('object', 'array') THEN json(p.value)
                       ELSE p.value END)
         FROM json_each(modules.ports) AS p)
 WHERE json_valid(ports)
   AND json_type(ports) = 'object'
   AND EXISTS (SELECT 1 FROM json_each(modules.ports) AS p
                WHERE p.type = 'object' AND json_extract(p.value, '$.role') = 'last');

-- (3) The S0-A3 role atlas (report 0e7efc65-46d5-4826-b9db-e3ac658efd55, §2),
-- re-read in each Recipe's own prompt block / input map on 2026-11-05: only
-- where derivation cannot see the truth (a mode that names no sound, a slot
-- okuro has no rule for). Each row is written only where THAT Recipe version
-- exists in this store AND still carries the content the row's evidence cites
-- (its fingerprint: `needle` found in the Recipe column `col` — the dialogue
-- block, the soundscape part, the [Lyrics] block, the glyph slot, the inpaint
-- mode). Recipe ids and small versions can repeat across installs; a same
-- id + version with another prompt block gets no row. On any other install
-- nothing is inserted.
INSERT OR IGNORE INTO recipe_use_as (recipe_id, version, use_as, how, via, evidence, source)
SELECT s.recipe_id, s.version, s.use_as, s.how, s.via, s.evidence, 'atlas'
  FROM (
    SELECT 'film/video.cobijada-minimax-h3-hybrid-pruned-comfyui' AS recipe_id, 4 AS version,
           'lines' AS use_as, 'exact' AS how,
           '{"port":"text","translator":"dialogue in <d>[Lang] verbatim</d>"}' AS via,
           'Its translator writes the quoted words as a dialogue block the model speaks '
           || 'verbatim (prompt block: "dialogue in <d>[Lang] verbatim.</d>"); its mode i2v '
           || 'names no sound, so this is not derived. S0-A3 report 0e7efc65 section 2, Lines.'
           AS evidence, 'prompt' AS col, '<d>[Lang] verbatim' AS needle
    UNION ALL
    SELECT 'film/video.cobijada-minimax-h3-hybrid-pruned-comfyui', 4, 'voice', 'by_words',
           '{"port":"text","translator":"voices described in the scene"}',
           'The model makes the voices; its translator describes them in words (prompt '
           || 'block). Mode i2v names no sound. S0-A3 report 0e7efc65 section 2, Voice.',
           'prompt', '<d>[Lang] verbatim'
    UNION ALL
    SELECT 'film/video.cobijada-minimax-h3-hybrid-pruned-comfyui', 4, 'sound_bed', 'by_words',
           '{"port":"text","translator":"overall_soundscape"}',
           'Its translator writes an overall_soundscape part (prompt block). Mode i2v names '
           || 'no sound. S0-A3 report 0e7efc65 section 2, Sound bed.',
           'prompt', 'overall_soundscape'
    UNION ALL
    SELECT 'first-last-picture-video/video.sakura-minimax-h3-uncensored-gguf.q8-0', 1, 'lines',
           'exact', '{"port":"text","translator":"dialogue in <d>[Lang] verbatim</d>"}',
           'Its translator writes the quoted words as a dialogue block the model speaks '
           || 'verbatim (prompt block: "dialogue in <d>[Lang] verbatim.</d>", slot shift_audio); '
           || 'mode flf2v names no sound. Read 2026-11-05; the S0-A3 atlas (0e7efc65) said none '
           || 'for First-last lines - this row corrects it from the prompt block.',
           'prompt', '<d>[Lang] verbatim'
    UNION ALL
    SELECT 'first-last-picture-video/video.sakura-minimax-h3-uncensored-gguf.q8-0', 1, 'voice',
           'by_words', '{"port":"text","translator":"voices described in the scene"}',
           'The model makes the voices; its translator describes them in words (prompt '
           || 'block). Mode flf2v names no sound. S0-A3 report 0e7efc65 section 2.',
           'prompt', '<d>[Lang] verbatim'
    UNION ALL
    SELECT 'first-last-picture-video/video.sakura-minimax-h3-uncensored-gguf.q8-0', 1,
           'sound_bed', 'by_words', '{"port":"text","translator":"overall_soundscape"}',
           'Its translator writes an overall_soundscape part (prompt block). Mode flf2v names '
           || 'no sound. S0-A3 report 0e7efc65 section 2, Sound bed (Sakura H3).',
           'prompt', 'overall_soundscape'
    UNION ALL
    SELECT 'compose/audio.yue2-3b-bf16', 2, 'lines', 'exact',
           '{"port":"text","translator":"[Lyrics] block"}',
           'Its translator writes a [Lyrics] block the model sings verbatim (prompt block: '
           || '"[Lyrics] <section tags and the words to be sung>"). S0-A3 report 0e7efc65 '
           || 'section 2, Lines.',
           'prompt', '[Lyrics]'
    UNION ALL
    SELECT 'repaint/image.sd-xl-alternative-bases.fp16', 24, 'text_on_screen', 'exact',
           '{"slots":["glyph_text","glyph_font","glyph_x","glyph_y","glyph_size"],'
           || '"translator":"TEXT (lettering) line"}',
           'okuro draws the letters into the picture (input map slots glyph_text, glyph_font, '
           || 'glyph_x, glyph_y, glyph_size); measured short words 4/4, long 2-3/4. S0-A3 '
           || 'report 0e7efc65 section 2, Text on screen.',
           'graphs', '"glyph_text"'
    UNION ALL
    SELECT 'repaint/image.sd-xl-alternative-bases.fp16', 24, 'framing', 'none',
           '{"mode":"inpaint"}',
           'Repaint changes a region inside the given picture and keeps its frame, so '
           || 'framing cannot be set by words here. S0-A3 report 0e7efc65 section 2, Framing.',
           'modes', '"inpaint"'
  ) AS s
 WHERE EXISTS (SELECT 1 FROM recipes r
                WHERE r.id = s.recipe_id AND r.version = s.version
                  AND instr(CASE s.col WHEN 'prompt' THEN r.prompt
                                       WHEN 'graphs' THEN r.graphs || r.input_map
                                       WHEN 'modes' THEN r.modes END, s.needle) > 0);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP TABLE recipe_use_as;
--   UPDATE modules SET ports = json_set(ports, '$.end_image.role', 'last')
--    WHERE json_extract(ports, '$.end_image.role') = 'end_frame';
--   DELETE FROM _migrations WHERE name = '250_recipe_use_as.sql';
