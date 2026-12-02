-- ORCH-BRANCH-PIN gains SHOT: nine invariants, not eight.
--
-- Same discipline as 147/148: the count is the list an agent checks itself
-- against, so the principle moves in the same commit as the guard.
--
-- WHY SHOT EXISTS (owner ruling 2026-10-04). Screenshots have two homes and
-- git is neither: working screenshots stay in a scratchpad and are swept;
-- delivered ones go into an artifact (okuro's permanent image store). The
-- doctrine change alone did not hold — a session bootstrapped before it
-- committed five PNGs the same afternoon.
--
-- Idempotent: matches on id.

UPDATE principles
SET description =
    'Branch identity is a property of the filesystem PATH, not of session '
    || 'state. One worktree = one branch, recorded in `.okuro-worktree` at '
    || 'that tree''s root; create trees with `okuro wt add <topic>`. Never '
    || 'branch-switch in a repo''s MAIN worktree; never commit from a worktree '
    || 'onto any branch but its bound one. Enforcement is in git hooks '
    || '(`okuro setup-git-guards`), NOT per-provider instruction files, '
    || 'because every provider — Claude Code, Codex, Gemini, Cursor, cron, a '
    || 'human shell — shells out to `git`, so the hook fires regardless of who '
    || 'spawned it. Nine invariants: PIN (main tree commits only to main) · '
    || 'BIND (worktree commits only to its bound branch) · SCOPE (envs, '
    || 'caches, databases, secrets never NEWLY added) · CONTENT (staged '
    || 'additions carry no real brand or person tokens) · SECRET (staged '
    || 'additions carry no credential — put it in the keyring and read it at '
    || 'runtime) · SHOT (no screenshot newly added — images under docs/, '
    || 'screenshots/, .playwright-mcp/ or named like one; deliver them via '
    || 'artifact_write images) · ADOPT (no silent commit of agent-authored '
    || 'files you did not write) · PROTECT (no force-push or deletion of main) '
    || '· PUBLISH (a push exposes no non-product path). A refused commit is a '
    || 'REAL collision — fix what it names, or move the work to its own tree.'
WHERE id = 'ORCH-BRANCH-PIN';
