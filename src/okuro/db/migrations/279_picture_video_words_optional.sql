-- <!-- AGENT_HEADER
-- role: code
-- purpose: 279_picture_video_words_optional — Studio slice 1 (owner,
--   2026-11-23: "if i create a film i can add an image. if no prompt, then
--   it's animating the image from the models standard. the prompt is adding
--   property text to the film"). A Module that turns a PICTURE into a video
--   (mode i2v, as a mode or a when-mode) starts from the picture alone: its
--   words port becomes OPTIONAL. Keyed on the mode registry id, no Module is
--   named. The planner (studio_plan.inputs_of) and Make (make.words_optional)
--   both read this flag, so one data row decides it for both.
-- index: content
-- AGENT_HEADER_END -->
--
-- A row whose ports, modes or when_modes are not JSON, or whose text port is
-- missing or already optional, is left as it is (idempotent). updated_at moves.
UPDATE modules
   SET ports = json_set(ports, '$.text.required', json('false')),
       updated_at = datetime('now')
 WHERE json_valid(ports) AND json_type(ports) = 'object'
   AND json_type(ports, '$.text') = 'object'
   AND json_type(ports, '$.text.required') = 'true'
   AND json_valid(modes) AND json_type(modes) = 'array'
   AND json_valid(when_modes) AND json_type(when_modes) = 'object'
   AND (EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'i2v')
        OR json_type(when_modes, '$.i2v') IS NOT NULL);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   UPDATE modules SET ports = json_set(ports, '$.text.required', json('true')) WHERE json_valid(ports) AND json_type(ports, '$.text.required') = 'false' AND json_valid(when_modes) AND json_type(when_modes, '$.i2v') IS NOT NULL;
