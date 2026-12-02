-- <!-- AGENT_HEADER
-- role: code
-- purpose: 225_comfy_revisions — ComfyUI runtime REVISIONS as data (okuro-produce
--   P1, owner-approved direction 2026-10-21). A revision is one ComfyUI home:
--   the git ref it was built at and the commit that ref resolved to, its venv's
--   python / torch / CUDA, the custom-node packs at their commits, a status.
--   An update is a NEW revision beside the old one (a new home); each Recipe
--   pins the revision it was tested on (runtime_pin.comfyui_revision), so
--   older Recipes keep theirs. The install okuro already has is adopted as
--   the first revision on first read — nothing is moved.
-- index: content
-- AGENT_HEADER_END -->
--
-- Written by okuro.inference.comfy_revisions only.
--
-- WHY A TABLE OF ITS OWN, NOT `runtimes` (207). A runtimes row is a runtime
-- SPEC (door, upstream, unit) honoured only on the owner's register-runtime
-- answer, with a closed key set (runtimes.SPEC_KEYS, unknown keys refused).
-- A revision is an INSTALL (ref, commit, venv facts, packs, a lifecycle of
-- its own: candidate -> certified -> retired), and most revisions have no
-- runtime at all (the adopted install runs as the owner's config runtimes).
-- The runtime a candidate gets is derived from the row (`runtime` below) and
-- handed to the runtime manager next to the data runtimes; its build is
-- already behind the owner's consent-download answer.
--
--   comfy_revisions.name        comfyui-r<N> (also its instance / unit name)
--   comfy_revisions.home        the ComfyUI home (one row per home)
--   comfy_revisions.ref         the git ref asked for (tag or commit)
--   comfy_revisions.git_commit  the commit that ref resolved to in the home
--   comfy_revisions.python      the venv's python version (pyvenv.cfg)
--   comfy_revisions.torch       torch in the venv (with its +cuXYZ build tag)
--   comfy_revisions.cuda        the CUDA that torch was built for
--   comfy_revisions.packs       [{name, repo, ref, commit}] custom-node packs
--   comfy_revisions.lock        okuro-install.json of the home, as written
--   comfy_revisions.runtime     {instance, gpu, port, door, vram_gb, start_gb,
--                               idle_unload_min, idle_stop_min} or NULL
--   comfy_revisions.source      the revision it was built from (NULL: adopted)
--   comfy_revisions.status      candidate | certified | retired
--
-- NUMBER. Next free after main (224). feat/sources-feeds held an unmerged
-- kept 225 at the runtime-slice merge; feat/sources-feeds (also 225) renumbers if it merges after. The runner refuses
-- a gap or a duplicate (db/sqlite.py _check_gap); nothing refers to this
-- number.

CREATE TABLE IF NOT EXISTS comfy_revisions (
    name          TEXT PRIMARY KEY,
    home          TEXT NOT NULL UNIQUE,
    ref           TEXT,
    git_commit    TEXT,
    python        TEXT,
    torch         TEXT,
    cuda          TEXT,
    packs         TEXT NOT NULL DEFAULT '[]',
    lock          TEXT NOT NULL DEFAULT '{}',
    runtime       TEXT,
    source        TEXT,
    status        TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('candidate', 'certified', 'retired')),
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    certified_at  TEXT,
    retired_at    TEXT
);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP TABLE comfy_revisions;
--   DELETE FROM _migrations WHERE name = '225_comfy_revisions.sql';
