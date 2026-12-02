-- <!-- AGENT_HEADER
-- role: code
-- purpose: 237_more_pictures — a picture Module offers up to 32 pictures per
--   request (owner 2026-11-03: "increase the options to 8 16 and 32 pictures").
--   Module rows say what Make offers (user_params.count.values); new Modules
--   get recipes.PICTURE_COUNTS, the rows made before get it here. The engine
--   still makes at most module_runner.BATCH_MAX per run.
-- index: content
-- AGENT_HEADER_END -->
--
-- WHAT IT WRITES. A count knob that offers exactly the old [1, 2, 4] offers
-- [1, 2, 4, 8, 16, 32]. WHAT IT LEAVES. A count knob with other values (the
-- owner's own choice), every other knob and key, rows without a count knob
-- or that are not JSON. updated_at is left as it was. Idempotent: once
-- widened, the WHERE matches nothing.
UPDATE modules
   SET user_params = json_set(user_params, '$.count.values', json('[1,2,4,8,16,32]'))
 WHERE CASE WHEN json_valid(user_params)
            THEN json_extract(user_params, '$.count.values') END = '[1,2,4]';
