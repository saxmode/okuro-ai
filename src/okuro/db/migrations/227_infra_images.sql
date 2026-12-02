-- <!-- AGENT_HEADER
-- role: code
-- purpose: 227_infra_images — the INFRASTRUCTURE MAP's rows (okuro-produce
--   architecture v2 P1b, report f763cdcd §3c / F12): one IMMUTABLE row per
--   runtime image digest — what the image is (tag, family, arch, base or
--   layer), what it was built from (base digest, layer file, lock) and what it
--   can do (a capability snapshot: node classes, loader options, torch / CUDA,
--   packs at commits). Agents read it through infra_map / infra_provides /
--   infra_snapshot so they know what is installed before they try anything.
-- index: content
-- AGENT_HEADER_END -->
--
-- Written by okuro.inference.infra_map only.
--
--   infra_images.digest      sha256:<hex> of a built image; for an install that
--                            has no image yet (today's host ComfyUI homes)
--                            pseudo:sha256:<hex> over its lock + capability
--                            source — never mistaken for a docker digest
--   infra_images.pseudo      1 = the digest above is a pseudo-digest
--   infra_images.tag         okuro/comfyui-ada:r3+<model> (image) | the
--                            revision name (pseudo row, e.g. comfyui-r1)
--   infra_images.family      comfyui | pyapp | llama …
--   infra_images.arch        ada | bw | sm_<NN> | any (a host install that every
--                            GPU's runtime runs — the doors say which GPU)
--   infra_images.kind        base | layer
--   infra_images.built_from  {base_digest, layer_yaml, lock, lock_id, home,
--                             revision}
--   infra_images.snapshot    {source, taken_at, comfyui_version, python,
--                             torch, cuda, packs, classes, class_count,
--                             loader_options, combo_options, clis, fingerprint}
--   infra_images.built_by    {task_id, how}
--
-- IMMUTABLE. A new build — or a new capability reading of an install — is a
-- new row with a new digest; the trigger below refuses every UPDATE, so no
-- writer can turn a row into something it was not. Rows may be DELETED (a
-- later clean-up of superseded pseudo rows); nothing here is a status.
-- STATUS (candidate · certified · retired) lives on comfy_revisions, which
-- points at a digest (migration 228, P1c) — never here.
--
-- NUMBER. 227 is reserved for P1b in the build plan (227-231 for wave 1-3);
-- the runner refuses a gap or a duplicate (db/sqlite.py migration_numbering).

CREATE TABLE IF NOT EXISTS infra_images (
    digest      TEXT PRIMARY KEY,
    pseudo      INTEGER NOT NULL DEFAULT 0 CHECK (pseudo IN (0, 1)),
    tag         TEXT NOT NULL,
    family      TEXT NOT NULL,
    arch        TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('base', 'layer')),
    built_from  TEXT NOT NULL DEFAULT '{}',
    snapshot    TEXT NOT NULL DEFAULT '{}',
    built_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    built_by    TEXT NOT NULL DEFAULT '{}',
    CHECK (pseudo = 0 OR digest LIKE 'pseudo:%'),
    CHECK (pseudo = 1 OR digest NOT LIKE 'pseudo:%')
);

CREATE INDEX IF NOT EXISTS idx_infra_images_family_arch ON infra_images(family, arch, built_at);

CREATE TRIGGER IF NOT EXISTS infra_images_immutable
BEFORE UPDATE ON infra_images
BEGIN
    SELECT RAISE(ABORT, 'infra_images rows are immutable: a new build or a new capability reading is a new row');
END;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP TRIGGER IF EXISTS infra_images_immutable;
--   DROP INDEX IF EXISTS idx_infra_images_family_arch;
--   DROP TABLE IF EXISTS infra_images;
--   DELETE FROM _migrations WHERE name = '227_infra_images.sql';
