-- <!-- AGENT_HEADER
-- role: code
-- purpose: 214_recipe_translations — the Recipe translator's memo
--   (okuro-produce). The same words under an unchanged translator and route
--   get the same model words back, so Quick vs Best, a seed pair and Recipe
--   vN vs vN+1 (prompt block unchanged) compare on the same words; a Recipe
--   version that changed its prompt block translates fresh.
-- index: content
-- AGENT_HEADER_END -->
--
-- WHY. The translator routes through okuro's bridge by capability (owner
-- decision acde8bdd: the cloud until a fitting local model exists). The
-- cloud route is the claude CLI, which takes no temperature, so the same
-- words translated twice give different text (MEASURED 2026-10-16: 132 vs
-- 129 words; the Krea onboarding's Quick and Best batches got different
-- model words for the same input). Every comparison built on fixed inputs —
-- the owner's feedback rule depends on them — compared two translations as
-- well as the thing under test.
--
-- Written and read by okuro.inference.recipe_translator only.
--
--   key        sha256 of {sha256 of the translator's instruction text (its
--              system prompt: the Recipe's whole prompt block as the
--              translator sees it), the message (mode name + the exact
--              words), provider, model} — the route that ANSWERED
--   words      the user's words, exactly as given
--   sent       the translator's answer (before the Recipe's verbatim
--              prefix / suffix / add, which apply deterministically after)
--   provider   / model — the route that answered
--   created_at when it was translated (a fresh=True call replaces the row)

CREATE TABLE IF NOT EXISTS recipe_translations (
    key         TEXT PRIMARY KEY,
    words       TEXT NOT NULL,
    sent        TEXT NOT NULL,
    provider    TEXT NOT NULL,
    model       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE recipe_translations;
