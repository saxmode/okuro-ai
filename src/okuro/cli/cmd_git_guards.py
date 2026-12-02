# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro setup-git-guards — install provider-agnostic branch-integrity hooks.
# index:
#   imports
#   PRODUCT_ROOT_ENTRIES
#   _PRELUDE
#   PRE_COMMIT_HOOK
#   PRE_PUSH_HOOK
#   POST_CHECKOUT_HOOK
#   REFERENCE_TRANSACTION_HOOK
#   SHELL_WRAPPER_SNIPPET
#   HOOKS
#   def _is_git_repo
#   def _hooks_dir
#   def _worktree_roots
#   def _backfill_bindings
#   def _registered_repos
#   def _hooked_repos
#   def _write_hook
#   def hook_drift
#   def setup_git_guards
# AGENT_HEADER_END -->
"""okuro setup-git-guards — install provider-agnostic branch-integrity hooks.

Hard-won convention (memory + ORCH-PARALLEL-TREE principle): multiple
concurrent agent sessions editing the same repo ping-pong branch state,
so the MCP stdio subprocess each session spawns silently loads the wrong
code — and agents commit into each other's branches.

Enforcement lives in git hooks rather than in per-provider instruction
files because every provider (Claude Code, Codex, Gemini, Cursor, cron,
a human shell) ultimately shells out to ``git``. The hook fires in that
subprocess regardless of who spawned it. Instructions are advisory;
hooks are not.

Thirteen invariants, four hook files:

  PIN      main worktree may only commit to ``main``        (pre-commit)
  BIND     a sibling worktree may only commit to the branch
           recorded in its ``.okuro-worktree`` file          (pre-commit)
  SCOPE    denylisted paths may never be newly added, and
           the repo ROOT is an allowlist of okuro the product (pre-commit)
  CONTENT  staged additions may not carry real brand/person
           tokens (list in ~/.okuro/guard/, okuro repo only)  (pre-commit)
  ROLES    a migration may not ADD role text the owner has not
           released to public (ledger in okuro.db)         (pre-commit)
  SECRET   staged additions may not carry a credential --
           vendor-prefixed keys, PEM private keys, or a
           secret-named variable holding a long literal      (pre-commit)
  SHOT     no newly added screenshots: images under docs/,
           screenshots/, .playwright-mcp/ or named like a
           screenshot                                        (pre-commit)
  ADOPT    agent-authored files older than HEAD may not be
           silently committed by someone who did not write
           them                                              (pre-commit)
  PROTECT  no non-fast-forward push or deletion of ``main``  (pre-push)
  PUBLISH  a push may not make non-product paths public, and
           may not carry an ``--all``-shaped pile of refs     (pre-push)
  RELEASE  a push to the public release repo, or from a clone
           of it, passes ``okuro release verify-push`` on the
           pushed commit first                                (pre-push)
  STASH   no new ``git stash`` entry -- ``refs/stash`` is
           ONE stack shared by every worktree  (reference-transaction)
  TASK     a process of an okuro task (dispatcher / job runner
           marker in its env) never commits, moves a ref or
           pushes in okuro's own repo -- no bypass
                         (pre-commit, reference-transaction, pre-push)

PUBLISH is the only invariant that is range- and destination-aware. A
commit-time guard sees one staged change against one tree; a push hands
over an entire range of commits to a named remote, and after 2026-08-04
that remote is public. Both facts are knowable at pre-push and nowhere
else, which is why this is its own invariant rather than more SCOPE.

``post-checkout`` stays advisory — it warns on branch state that the
commit-time guards will later refuse, so the feedback arrives before the
work rather than after it.

Branch binding is recorded in a ``.okuro-worktree`` file at the worktree
root rather than an environment variable. Env propagation is the one
layer that genuinely differs across providers — MCP stdio subprocesses,
spawn flags and hook configs each strip or reshape it. A file read from
the worktree root makes no assumption about who spawned the shell.
"""

import os
from pathlib import Path
import stat
import subprocess
import sys

import click

from okuro.orchestrator.product_guard import TASK_ENV_MARKERS
from okuro.release.manifest import RELEASE_REPO_URL

from .output import console, ok, warn, fail, heading, info


# Chain to a pre-existing foreign hook (git-lfs, husky, ...) that
# `setup-git-guards` displaced. MUST run before any early `exit 0` in the
# okuro hook: git-lfs post-checkout, for one, has to fire on file
# checkouts that okuro's own logic ignores. A non-zero exit from the
# chained hook aborts the operation exactly as it would have before.
_CHAIN = r"""
if [ -x "$0.okuro-chained" ]; then
    "$0.okuro-chained" "$@" || exit $?
fi
"""


# --------------------------------------------------------------------------
# The base/brand boundary, as a path rule.
#
# okuro ships the base design system and okuro-ds. A user's brands, stacks,
# design systems and personal work are the USER's data and must never be in
# the bundle or reach the remote. That rule held in intent and lost to 880
# commits of agent work, because until 2026-08-04 no boundary existed that a
# machine could check.
#
# ALLOWLIST, not denylist, and only at the repo ROOT. Measured 2026-08-05:
# the tracked root is 22 entries and the set of root components ever added
# across the 2551 unpushed commits is exactly that set plus one stray. A
# denylist has to predict the next scratch directory; an allowlist does not
# have to predict anything, which is the whole difference between fixing the
# instance and fixing the class. `tmp/`, `deliverables/`, `design/`,
# `prism-w5-phasee-proof/`, a loose `blank.html` — all refused by one rule,
# along with whatever tomorrow's session drops there.
#
# Anchored at the root ON PURPOSE. `src/okuro/design/` is the product's own
# design package; a rule matching `design/` anywhere would refuse routine work
# on it within a day and be switched off with --no-verify by evening. A guard
# that cries wolf is worse than no guard.
#
# Adding an entry here is the deliberate act of saying "this is okuro, not
# the owner's workbench". That is exactly the decision that had no home before.
PRODUCT_ROOT_ENTRIES: tuple[str, ...] = (
    # directories
    ".github", "assets", "docs", "installer", "scripts", "src", "tests",
    # files
    ".gitignore", "AGENTS.md", "LICENSE", "NOTICE", "README.md", "SECURITY.md",
    "bootstrap.ps1", "bootstrap.sh", "hatch_build.py", "install.ps1",
    "install.sh", "o-kuro.svg", "pyproject.toml", "requirements-lock.txt",
    # Conventional repo furniture — not present today, but unambiguously
    # product if it ever appears. Pre-allowing these keeps the guard off the
    # path of an ordinary contribution; none of them can carry user data.
    ".dockerignore", ".editorconfig", ".gitattributes", ".pre-commit-config.yaml",
    "CHANGELOG.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md", "Dockerfile",
    "Makefile", "docker-compose.yml",
)

#: Bash `case` alternation compiled from the allowlist above. One source of
#: truth: the hooks and tests/repo/test_no_personal_data_tracked.py both read
#: PRODUCT_ROOT_ENTRIES, so the guard and its test cannot drift apart.
_PRODUCT_ROOTS_CASE = "|".join(PRODUCT_ROOT_ENTRIES)


# Shared bash prelude — resolves tree kind, branch and root. Inlined into
# each hook because hooks must be self-contained (nothing to source).
_PRELUDE = r"""
# --- resolve tree kind ------------------------------------------------
# git-dir == git-common-dir in the MAIN worktree; they differ in every
# sibling created by `git worktree add`.
_gitdir="$(git rev-parse --git-dir 2>/dev/null)" || exit 0
_commondir="$(git rev-parse --git-common-dir 2>/dev/null)"
[ -z "$_gitdir" ] && exit 0
_abs_gitdir="$(cd "$_gitdir" 2>/dev/null && pwd -P)"
_abs_commondir="$(cd "$_commondir" 2>/dev/null && pwd -P)"
_root="$(git rev-parse --show-toplevel 2>/dev/null)"
_branch="$(git symbolic-ref --short HEAD 2>/dev/null || echo "")"
if [ "$_abs_gitdir" = "$_abs_commondir" ]; then _is_main_tree=1; else _is_main_tree=0; fi
"""


# TASK — owner rule 2026-10-12 (memory 90460cf4): agents of a task never
# change okuro's own code. A task agent of the U3 run committed
# recipe_graph.py straight to main (38b265ca3) and the post-commit deploy
# restarted okuro under the running task. The marker is set ONLY by okuro's
# dispatcher and job runner, only in a child's environment
# (orchestrator/product_guard.py TASK_ENV_MARKERS), so a maintainer session —
# Claude Code in okuro/worktrees/*, a human shell — never carries it.
# okuro repo only, like SCOPE's allowlist: in a user's own project a task's
# commits are its job. NO bypass variable: an agent reads the bypass in the
# refusal and uses it. Inside a task's read-only namespace git cannot even
# take the index lock; this is the line for a task process that runs
# without that namespace (macOS, a kernel that refuses user namespaces).
_TASK_GUARD = r"""
_okuro_top="$(git rev-parse --show-toplevel 2>/dev/null)"
if [ -n "$_okuro_top" ] && [ -f "$_okuro_top/src/okuro/cli/cmd_git_guards.py" ]; then
    _okuro_task=""
    for _okuro_v in __TASK_MARKERS__; do
        if [ -n "${!_okuro_v}" ]; then _okuro_task="$_okuro_v=${!_okuro_v}"; break; fi
    done
    if [ -n "$_okuro_task" ]; then
        cat >&2 <<EOF

════════════════════════════════════════════════════════════════════
  ✗ okuro-git-guard: REFUSED — TASK: a task agent never changes okuro itself
════════════════════════════════════════════════════════════════════

  Repo:   $_okuro_top
  Marker: $_okuro_task  (set by okuro's dispatcher / job runner)

  okuro's own code changes only through its maintainers' branches and
  releases (owner rule). Nothing was committed, moved or pushed.

  What this run does instead
    1. Name the gap as a PLATFORM REQUEST in your handover:
         write_role_handover(brief={..., "outcome": "partial",
           "platform_requests": [{"summary": "<what okuro lacks>",
             "needed_for": "<what it blocks>",
             "workaround": "<what this run can still do, or empty>"}]})
    2. Finish what you can without it. okuro asks the owner; its
       maintainers take the request.
    3. Keep any draft under the task's own work directory.

EOF
        exit 1
    fi
fi
""".replace("__TASK_MARKERS__", " ".join(TASK_ENV_MARKERS))


PRE_COMMIT_HOOK = r"""#!/usr/bin/env bash
# okuro branch-integrity guard — installed by `okuro setup-git-guards`.
# Enforces PIN + BIND + SCOPE at the commit boundary. Provider-agnostic:
# fires for Claude Code, Codex, Gemini, Cursor, cron and human shells
# alike, because they all shell out to `git commit`.
__CHAIN__
__PRELUDE__
# --- TASK: a task agent never commits to okuro itself -----------------
__TASK_GUARD__
_die() {
    echo >&2 ""
    echo >&2 "════════════════════════════════════════════════════════════════════"
    echo >&2 "  ✗ okuro-git-guard: COMMIT REFUSED — $1"
    echo >&2 "════════════════════════════════════════════════════════════════════"
    echo >&2 ""
    shift
    while [ $# -gt 0 ]; do echo >&2 "  $1"; shift; done
    echo >&2 ""
    exit 1
}

# --- PIN: the main worktree may only ever commit to main --------------
if [ "$_is_main_tree" = "1" ] && [ -n "$_branch" ] && [ "$_branch" != "main" ]; then
    if [ -z "$OKURO_ALLOW_MAIN_COMMIT" ]; then
        _die "PIN — main worktree is on '$_branch', not main" \
            "Repo:   $_root" \
            "Branch: $_branch" \
            "" \
            "The main worktree owns the systemd daemons and the editable venv" \
            "install. Committing feature work here makes every concurrent" \
            "session load code from this branch." \
            "" \
            "Remedy" \
            "  1. Move the work to its own tree:  okuro wt add <topic>" \
            "  2. Restore this tree:              git checkout main" \
            "  3. Intentional? Bypass:            OKURO_ALLOW_MAIN_COMMIT=1 git commit ..."
    fi
fi

# --- BIND: a sibling worktree may only commit to its bound branch -----
# Skipped while git owns HEAD. Rebase, cherry-pick, revert, merge-conflict
# resolution and bisect all DETACH HEAD, so $_branch is empty and any
# comparison against the binding would refuse every `git commit --amend`
# at a rebase stop. Git reattaches HEAD when the sequencer finishes, and
# the next ordinary commit is checked normally.
_seq_in_progress=0
for _m in rebase-merge rebase-apply CHERRY_PICK_HEAD REVERT_HEAD MERGE_HEAD BISECT_LOG; do
    [ -e "$_gitdir/$_m" ] && _seq_in_progress=1
done

if [ "$_is_main_tree" = "0" ] && [ -n "$_branch" ] && [ "$_seq_in_progress" = "0" ] \
   && [ -f "$_root/.okuro-worktree" ]; then
    _bound="$(sed -n 's/^branch=//p' "$_root/.okuro-worktree" | head -1)"
    if [ -n "$_bound" ] && [ "$_bound" != "$_branch" ]; then
        if [ -z "$OKURO_ALLOW_BRANCH_DRIFT" ]; then
            _die "BIND — worktree is bound to '$_bound' but HEAD is '$_branch'" \
                "Tree:   $_root" \
                "Bound:  $_bound" \
                "HEAD:   $_branch" \
                "" \
                "This worktree was created for '$_bound'. Something switched it." \
                "Committing now would land your work on another agent's branch." \
                "" \
                "Remedy" \
                "  1. Go back:              git checkout $_bound" \
                "  2. New topic, new tree:  okuro wt add <topic>" \
                "  3. Intentional? Bypass:  OKURO_ALLOW_BRANCH_DRIFT=1 git commit ..."
        fi
    fi
fi

# --- SCOPE: denylisted paths may never be NEWLY added -----------------
# Only --diff-filter=A (additions). Already-tracked files were a
# deliberate past decision; this guard exists to stop `git add -A` from
# sweeping in environments, caches, databases and secrets.
_added="$(git diff --cached --diff-filter=A --name-only 2>/dev/null)"
if [ -n "$_added" ] && [ -z "$OKURO_ALLOW_SCOPE" ]; then
    _bad="$(printf '%s\n' "$_added" | grep -E \
        -e '(^|/)\.venv/' \
        -e '(^|/)venv/' \
        -e '(^|/)node_modules/' \
        -e '(^|/)__pycache__/' \
        -e '\.pyc$' \
        -e '(^|/)\.okuro/' \
        -e '(^|/)\.deploy-backups/' \
        -e '(^|/)deliverables/' \
        -e '\.(db|sqlite|sqlite3)$' \
        -e '(^|/)\.env$' \
        -e '(^|/)\.env\.' \
        -e '\.(pem|p12|pfx)$' \
        -e '(^|/)id_(rsa|ed25519|ecdsa)$' \
        || true)"
    if [ -n "$_bad" ]; then
        _lines=""
        while IFS= read -r _f; do
            [ -n "$_f" ] && _lines="$_lines
  - $_f"
        done <<< "$_bad"
        _die "SCOPE — commit adds denylisted paths" \
            "These files must not enter git history:$_lines" \
            "" \
            "Most often this is \`git add -A\` / \`git add .\` sweeping in an" \
            "environment, cache, database or secret." \
            "" \
            "Remedy" \
            "  1. Unstage them:        git restore --staged <path>" \
            "  2. Stage explicitly:    git add <specific files>" \
            "  3. Deliberate? Bypass:  OKURO_ALLOW_SCOPE=1 git commit ..."
    fi
fi

# --- SCOPE (base/brand boundary): the repo root is an ALLOWLIST -------
# Same invariant, same bypass: paths that must never enter history. The
# denylist above names environments and secrets; this names everything at
# the repo root that is not okuro the product. See PRODUCT_ROOT_ENTRIES in
# cmd_git_guards.py for why this is an allowlist and why it is root-anchored.
#
# Additions only, like the rest of SCOPE — an already-tracked file was a
# past decision and is not this guard's business. `git add -f` does NOT
# escape it: forcing past .gitignore still produces a staged addition.
#
# ONLY IN THE okuro REPO. `setup-git-guards --all-repos` installs these hooks
# into every repo the brain knows about (~18 paths share one hooks dir under
# one workspace repo alone), and "these root entries are the product" is a statement
# about okuro that is false everywhere else — applied blindly it would refuse
# every commit in every other repo. The denylist above is universal because
# a .env is a .env anywhere; an allowlist is not.
if [ -n "$_added" ] && [ -z "$OKURO_ALLOW_SCOPE" ] \
   && [ -f "$_root/src/okuro/cli/cmd_git_guards.py" ]; then
    _private=""
    while IFS= read -r _f; do
        [ -z "$_f" ] && continue
        case "${_f%%/*}" in
            __PRODUCT_ROOTS__) ;;
            *) _private="$_private
  - $_f" ;;
        esac
    done <<< "$_added"
    if [ -n "$_private" ]; then
        _die "SCOPE — commit adds paths that are not part of okuro" \
            "These live at the repo root but are not okuro the product:$_private" \
            "" \
            "okuro ships the base design system and okuro-ds. Your brands," \
            "stacks, deliverables and scratch work are YOUR data — they belong" \
            "in your instance, not in a repo that is PUBLIC on GitHub." \
            "" \
            "Remedy" \
            "  1. Unstage it:          git restore --staged <path>" \
            "  2. Keep it out of sight: add it to .gitignore" \
            "  3. This IS product? Add it to PRODUCT_ROOT_ENTRIES in" \
            "                          src/okuro/cli/cmd_git_guards.py," \
            "                          then: okuro setup-git-guards" \
            "  4. One-off? Bypass:     OKURO_ALLOW_SCOPE=1 git commit ..."
    fi
fi

# --- CONTENT: real brand/person tokens may not enter okuro's tree ------
# okuro-only, like the root allowlist. Paths say WHERE a commit writes;
# this reads WHAT it says: the ADDED lines of the staged diff, scanned
# against the user's own token list (real brands, customers, people).
# The list is ITSELF user data — it lives in ~/.okuro/guard/, never in
# this repo (a committed denylist would leak the names it protects; that
# exact mistake shipped once as a constant in design_systems/importer.py).
# A machine with no token files passes: a fresh install has no real data
# to protect. Details, anchoring and exclusions: okuro/cli/guard_content.py.
if [ -z "$OKURO_ALLOW_CONTENT" ] \
   && [ -f "$_root/src/okuro/cli/guard_content.py" ]; then
    _py="$_root/.venv/bin/python"
    [ -x "$_py" ] || _py="$(command -v python3 || command -v python || true)"
    if [ -n "$_py" ]; then
        _content_out="$(cd "$_root" && PYTHONPATH="$_root/src" "$_py" -m okuro.cli.guard_content scan-staged 2>&1)"
        if [ $? -ne 0 ]; then
            _die "CONTENT — commit adds real brand/person data or an extension's word" \
                "Staged additions carry tokens from ~/.okuro/guard/tokens.txt, or a" \
                "never-ship word of an installed extension in a file okuro ships:" \
                "$_content_out" \
                "" \
                "Real brands, customers and people are YOUR data. Code in this" \
                "repo may only reference demo entities (northwind, meridian)." \
                "" \
                "Remedy" \
                "  1. Replace the token with a demo entity, or move the data" \
                "     to ~/.okuro / the DB — then restage." \
                "  2. False positive? Remove the token from ~/.okuro/guard/" \
                "     tokens.txt (or add # comment why it stays)." \
                "  3. Deliberate? Bypass:  OKURO_ALLOW_CONTENT=1 git commit ..."
        fi
    fi
fi

# --- ROLES: role text reaches the repo only after the owner released it --
# okuro-only. Owner rule 2026-11-03: a role, new or changed, is private (the
# store) until he released THAT TEXT to public. A commit that changes a
# migration is checked for the role text it ADDS; every unreleased text
# becomes a request in his queue, and the release is his tap on the roles
# page. No bypass variable: the remedy is the release. The scanner is the
# tree's own copy, run by the tree's venv or the okuro install's python (a
# worktree has no .venv). Details: okuro/roles/release.py.
if [ -f "$_root/src/okuro/roles/release.py" ]; then
    _py="$_root/.venv/bin/python"
    [ -x "$_py" ] || _py="__OKURO_PY__"
    [ -x "$_py" ] || _py="$(command -v python3 || command -v python || true)"
    if [ -n "$_py" ]; then
        _roles_out="$(cd "$_root" && PYTHONPATH="$_root/src" "$_py" -m okuro.roles.release scan-staged 2>&1)"
        _roles_rc=$?
        # 1 = unreleased text (requests filed); any other failure = the scan
        # could not run, which files nothing (release.py UNRELEASED /
        # CHECK_FAILED) — the two need different words and remedies.
        if [ "$_roles_rc" -eq 1 ]; then
            _die "ROLES — commit adds role text the owner has not released to public" \
                "$_roles_out" \
                "" \
                "A role is private until the owner releases that exact text." \
                "Each text above is now a request in his queue (okuro Inbox;" \
                "WORK · Agents shows it under Waiting for your release)." \
                "" \
                "Remedy" \
                "  1. Keep the role in the store (it works locally) and unstage" \
                "     the migration:  git restore --staged <file>" \
                "  2. Commit the migration once he has released the text."
        elif [ "$_roles_rc" -ne 0 ]; then
            _die "ROLES — the role-release check could not run" \
                "$_roles_out" \
                "" \
                "The check builds a store from the staged migrations to see what" \
                "this commit ships, and that failed — so it cannot tell whether" \
                "role text is added. A failed scan queues nothing for the owner." \
                "" \
                "Remedy" \
                "  1. Fix what the error names (a migration that does not apply," \
                "     a gap or a duplicate in the numbering), then commit again." \
                "  2. A gap from another branch's migration: rebase onto main first."
        fi
    fi
fi

# --- SECRET: a credential may not enter the tree ----------------------
# NOT okuro-only: a leaked key is a leaked key in any repo this guard is
# installed in, and unlike CONTENT it needs no user token list to work.
# SCOPE already denies a `.env` FILE by path; a path denylist cannot see
# `API_KEY = "sk-..."` inside a .py, which is the shape that actually
# gets written. Precision over recall on purpose -- vendor-prefixed keys,
# PEM headers, and secret-NAMED variables holding a long literal, with
# placeholders and keyring/env reads excluded, plus an exact match against
# the current keyring values. Details in okuro/cli/guard_content.py.
#
# The scanner is okuro's: in the okuro repo it is the tree's own copy, in
# EVERY other repo it is the okuro install that wrote this hook (path baked in
# at install time). It used to be gated on "$_root/src/okuro" and so was dead
# in every repo but okuro itself — measured 2026-10-14.
_sg_src=""
_sg_py=""
if [ -f "$_root/src/okuro/cli/guard_content.py" ]; then
    _sg_src="$_root/src"
    _sg_py="$_root/.venv/bin/python"
elif [ -f "__OKURO_SRC__/okuro/cli/guard_content.py" ]; then
    _sg_src="__OKURO_SRC__"
fi
[ -x "$_sg_py" ] || _sg_py="__OKURO_PY__"
[ -x "$_sg_py" ] || _sg_py="$(command -v python3 || command -v python || true)"
if [ -z "$OKURO_ALLOW_SECRET" ] && [ -z "$_sg_src" ]; then
    echo >&2 "  ! okuro-git-guard: SECRET check inactive — okuro not found at __OKURO_SRC__"
    echo >&2 "    re-run: okuro setup-git-guards --repo $_root"
fi
if [ -z "$OKURO_ALLOW_SECRET" ] && [ -n "$_sg_src" ]; then
    _py="$_sg_py"
    if [ -n "$_py" ]; then
        _secret_out="$(cd "$_root" && PYTHONPATH="$_sg_src" "$_py" -m okuro.cli.guard_content scan-secrets 2>&1)"
        if [ $? -ne 0 ]; then
            _die "SECRET — commit adds a credential" \
                "Staged additions carry what looks like a live secret:" \
                "$_secret_out" \
                "" \
                "Secrets belong in the keyring, never in the tree. A commit is" \
                "durable and a push is public: once it lands, rotating the key" \
                "is the only real remedy." \
                "" \
                "Remedy" \
                "  1. keyring_set(name, value) once; the code reads it by NAME" \
                "     at runtime (okuro.keyring.refs.resolve in okuro code," \
                "     okuro secret run VAR=<name> -- <cmd> for a script or" \
                "     shell) — then restage." \
                "  2. Placeholder or fixture? Make it obviously not real:" \
                "     <YOUR_KEY>, sk-example..., or shorter than 16 chars."
        fi
    fi
fi

# --- SHOT: no screenshots in a repo, ever (owner ruling 2026-10-04) ----
# 521 PNGs once sat in okuro's docs/ because the agent doctrine said "a
# screenshot on disk is correct"; every worktree that ran the suite was dirty
# with them. Screenshots now have exactly two homes, neither of them git:
# working ones in a scratchpad (swept after a few days), delivered ones in an
# artifact (okuro's permanent image store). Instructions lag — a session
# bootstrapped before the change committed five more the same afternoon — so
# the rule is enforced here, for every provider.
#
# ADDITIONS only, like SCOPE: an image already tracked was a past decision.
# Screenshot-shaped paths only, so app assets (public/, assets/, src/) are
# untouched: anything under a docs/, screenshots/ or .playwright-mcp/
# folder, or a file named like a screenshot.
if [ -n "$_added" ] && [ -z "$OKURO_ALLOW_SCREENSHOT" ]; then
    _shots="$(printf '%s\n' "$_added" | grep -iE \
        -e '(^|/)docs/.*\.(png|jpe?g|gif|webp)$' \
        -e '(^|/)(screenshots?|\.playwright-mcp)/.*\.(png|jpe?g|gif|webp)$' \
        -e '(^|/)[^/]*screen[-_ ]?shot[^/]*\.(png|jpe?g|gif|webp)$' \
        || true)"
    if [ -n "$_shots" ]; then
        _lines=""
        while IFS= read -r _f; do
            [ -n "$_f" ] && _lines="$_lines
  - $_f"
        done <<< "$_shots"
        _die "SHOT — commit adds screenshots to the repo" \
            "Screenshots do not go into git:$_lines" \
            "" \
            "  Working screenshot (taken to look)?  Keep it in your scratchpad" \
            "                                       or ~/.okuro/scratch — it is swept." \
            "  Belongs in a deliverable?            artifact_write(images=[...]) —" \
            "                                       stored permanently, linked by id." \
            "" \
            "Remedy" \
            "  1. Unstage it:          git restore --staged <path>" \
            "  2. A real asset (logo, icon, fixture)? Put it under public/, assets/" \
            "     or src/ — or, deliberately:  OKURO_ALLOW_SCREENSHOT=1 git commit ..."
    fi
fi

# --- ADOPT: never silently commit agent-authored work you did not write -
# An untracked file carries NO provenance. Committing it converts "nobody
# has vouched for this" into "this repo ships it", permanently, under the
# committer's name. Measured 2026-07-28: a session found an orphaned
# module on disk -- untracked, zero callers, written by an earlier run it
# knew nothing about -- read it, tested it, and committed it to main.
#
# TWO conditions, because either alone is useless:
#
#   1. the file carries an AGENT_HEADER. Necessary but nowhere near
#      sufficient: okuro's own convention puts that header on EVERY new
#      source file an agent writes, so this condition alone would refuse
#      all legitimate work.
#   2. its BIRTH time predates the CURRENT HEAD commit. This is the
#      orphan signature: the file already existed while you committed
#      something else, so it is not work you just produced. A file you
#      created in this session is newer than your last commit.
#
# BIRTH TIME, NOT MTIME -- learned by watching the first cut of this guard
# stay silent on the exact case that motivated it. The adopting session had
# run mutation tests, which restore the file with `cp $BAK $SRC`. That
# refreshes mtime while creating nothing, so the file read as newer than
# HEAD and sailed through. Birth time survives it: `cp` truncates and
# rewrites the existing inode rather than replacing it, so %W still records
# when the file first appeared. Verified on this filesystem.
#
# Any content-touching tool defeats mtime the same way -- a formatter, a
# sed -i, a checkout. Only creation is the thing worth asking about.
#
# Fails OPEN by construction: no HEAD (initial commit), and any filesystem
# that does not record birth time (%W is 0 or "-") skips the check rather
# than guessing from mtime, which is the signal already known to lie.
if [ -n "$_added" ] && [ -z "$OKURO_ALLOW_ADOPT" ]; then
    _head_ts="$(git log -1 --format=%ct 2>/dev/null || echo 0)"
    if [ "$_head_ts" -gt 0 ] 2>/dev/null; then
        _orphans=""
        while IFS= read -r _f; do
            [ -z "$_f" ] && continue
            [ -f "$_f" ] || continue
            grep -q 'AGENT_HEADER' "$_f" 2>/dev/null || continue
            _mt="$(stat -c %W "$_f" 2>/dev/null || echo 0)"
            case "$_mt" in ''|*[!0-9]*) _mt=0 ;; esac
            [ "$_mt" -gt 0 ] 2>/dev/null || continue
            if [ "$_mt" -lt "$_head_ts" ]; then
                _orphans="$_orphans
  - $_f"
            fi
        done <<< "$_added"
        if [ -n "$_orphans" ]; then
            _die "ADOPT — commit adopts agent-authored work you did not write" \
                "These files carry an okuro AGENT_HEADER and were CREATED before" \
                "your own HEAD commit — they already existed while you committed" \
                "something else, so they are not work you produced here:$_orphans" \
                "" \
                "An untracked file has no author, no review and no approval." \
                "Committing it puts this repo's name on code nobody vouched for." \
                "" \
                "Remedy" \
                "  1. Find who made it:  trace_search(query='<filename>')" \
                "  2. Unstage it:        git restore --staged <path>" \
                "  3. Adopting it on purpose? Say so in the commit message, then:" \
                "                        OKURO_ALLOW_ADOPT=1 git commit ..."
        fi
    fi
fi

exit 0
""".replace("__CHAIN__", _CHAIN).replace("__PRELUDE__", _PRELUDE).replace(
    "__TASK_GUARD__", _TASK_GUARD).replace(
    "__PRODUCT_ROOTS__", _PRODUCT_ROOTS_CASE
)


PRE_PUSH_HOOK = r"""#!/usr/bin/env bash
# okuro history-protection guard — installed by `okuro setup-git-guards`.
# Enforces PROTECT (main may never be force-pushed or deleted) and PUBLISH
# (a push may not make non-product paths public).
#
# stdin protocol (git pre-push): <local-ref> <local-sha> <remote-ref> <remote-sha>
_zero="0000000000000000000000000000000000000000"

# Read stdin ONCE — a chained hook (git-lfs) needs the same ref list we do,
# and stdin can only be consumed once.
_stdin="$(cat)"

if [ -x "$0.okuro-chained" ]; then
    printf '%s\n' "$_stdin" | "$0.okuro-chained" "$@" || exit $?
fi

# --- TASK: a task agent never pushes okuro itself ---------------------
__TASK_GUARD__

# --- PUBLISH: only okuro the product may become public ----------------
# The commit-time SCOPE guard refuses an addition; this refuses the event
# that actually makes it public, and it is the only guard that can. Two
# things are knowable here and nowhere else: the FULL RANGE of commits a
# push would hand over, and the DESTINATION it hands them to.
#
# Fires on every remote by default. ONE exemption, decided 2026-08-09:
# a destination recorded in ~/.okuro/guard/private-remotes.txt skips the
# range path rule (b) — under release-by-export EVERY dev push carries
# non-product history, so without this the guard fires on every push and
# OKURO_ALLOW_PUBLISH=1 becomes a habit that also silences the release
# repo's protection. The --all-shape rule (a) holds everywhere: bulk
# publication is wrong even to a private remote. Fail-closed: no file,
# or a URL not in it, and nothing is exempt. Recording a remote there is
# a deliberate user act — the same trust model as guard/tokens-extra.txt.
_remote_name="$1"
_remote_url="$2"

_dest_private=0
_privfile="${OKURO_HOME:-$HOME/.okuro}/guard/private-remotes.txt"
if [ -f "$_privfile" ]; then
    _url_norm="${_remote_url%.git}"
    while IFS= read -r _pline; do
        _pline="${_pline%%#*}"
        _pline="$(printf '%s' "$_pline" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
        [ -z "$_pline" ] && continue
        if [ "${_pline%.git}" = "$_url_norm" ]; then _dest_private=1; break; fi
    done < "$_privfile"
fi

if [ -z "$OKURO_ALLOW_PUBLISH" ]; then
    # (a) `--all` / `--mirror` shape. A deliberate push carries one ref,
    # occasionally two. Measured 2026-08-05: this repo holds 134 local
    # branches against 5 on the remote, so one absent-minded `--all`
    # publishes 129 branches nobody reviewed.
    _nrefs="$(printf '%s\n' "$_stdin" | grep -c '[^[:space:]]' || true)"
    if [ "${_nrefs:-0}" -gt 5 ] 2>/dev/null; then
        echo >&2 ""
        echo >&2 "════════════════════════════════════════════════════════════════════"
        echo >&2 "  ✗ okuro-git-guard: PUBLISH — refusing a $_nrefs-ref push"
        echo >&2 "════════════════════════════════════════════════════════════════════"
        echo >&2 ""
        echo >&2 "  Remote: $_remote_name ($_remote_url)"
        echo >&2 ""
        echo >&2 "  This is the shape of \`git push --all\` or \`--mirror\`. Branch"
        echo >&2 "  names and every commit on them become public in one step."
        echo >&2 ""
        echo >&2 "  Remedy"
        echo >&2 "    1. Push one branch:     git push $_remote_name <branch>"
        echo >&2 "    2. Deliberate? Bypass:  OKURO_ALLOW_PUBLISH=1 git push ..."
        echo >&2 ""
        exit 1
    fi

    # (b) Every path this push would newly publish. For a branch the remote
    # already has, that is the range between the two tips; for a new branch,
    # every commit not already reachable from a remote — NOT the whole tree,
    # which would re-flag history the remote has had for months.
    #
    # Measured 2026-08-05: 0.47s across the 2551 commits main is ahead by.
    #
    # okuro-only, for the reason given at the SCOPE root check in the
    # pre-commit hook: "this is the product" does not translate to another
    # repo, and --all-repos installs this hook into every one of them.
    # Skipped for a recorded private remote (see _dest_private above).
    _pubroot="$(git rev-parse --show-toplevel 2>/dev/null)"
    if [ "$_dest_private" = "0" ] && [ -n "$_pubroot" ] && [ -f "$_pubroot/src/okuro/cli/cmd_git_guards.py" ]; then
        _added_pub=""
        while read -r _lref _lsha _rref _rsha; do
            [ -z "$_rref" ] && continue
            [ "$_lsha" = "$_zero" ] && continue   # deletion publishes nothing
            if [ "$_rsha" = "$_zero" ]; then
                _range="$_lsha --not --remotes"
            else
                _range="$_rsha..$_lsha"
            fi
            # $_range is deliberately unquoted — it carries multiple git args.
            _added_pub="$_added_pub
$(git log --diff-filter=A --name-only --pretty=format: $_range 2>/dev/null)"
        done <<< "$_stdin"

        _leak=""
        while IFS= read -r _f; do
            [ -z "$_f" ] && continue
            case "${_f%%/*}" in
                __PRODUCT_ROOTS__) ;;
                *) _leak="$_leak
  - $_f" ;;
            esac
        done <<< "$(printf '%s\n' "$_added_pub" | sort -u)"

        if [ -n "$_leak" ]; then
            echo >&2 ""
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 "  ✗ okuro-git-guard: PUBLISH — push would make non-product paths public"
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 ""
            echo >&2 "  Remote: $_remote_name ($_remote_url)"
            echo >&2 "$_leak"
            echo >&2 ""
            echo >&2 "  okuro ships the base design system and okuro-ds. Brands, stacks,"
            echo >&2 "  deliverables and scratch work are the USER's data. Once pushed,"
            echo >&2 "  a public git history cannot be taken back — only rewritten, and"
            echo >&2 "  only if nobody has cloned it."
            echo >&2 ""
            echo >&2 "  Remedy"
            echo >&2 "    1. Untrack it, keep the file:  git rm --cached -r <path>"
            echo >&2 "    2. Then ignore it:             echo '<path>/' >> .gitignore"
            echo >&2 "    3. This IS product? Add it to PRODUCT_ROOT_ENTRIES in"
            echo >&2 "                                   src/okuro/cli/cmd_git_guards.py,"
            echo >&2 "                                   then: okuro setup-git-guards"
            echo >&2 "    4. Destination is a PRIVATE dev remote? Record it once:"
            echo >&2 "                                   echo '<url>' >> ~/.okuro/guard/private-remotes.txt"
            echo >&2 "    5. Deliberate? Bypass:         OKURO_ALLOW_PUBLISH=1 git push ..."
            echo >&2 ""
            exit 1
        fi
    fi
fi

# Here-string, not a pipe: a `while` on the right of a pipe runs in a
# subshell where `exit 1` would not abort the push.
while read -r _lref _lsha _rref _rsha; do
    [ -z "$_rref" ] && continue
    case "$_rref" in
        refs/heads/main) ;;
        *) continue ;;
    esac

    # Deleting remote main.
    if [ "$_lsha" = "$_zero" ]; then
        if [ -z "$OKURO_ALLOW_MAIN_REWRITE" ]; then
            echo >&2 ""
            echo >&2 "  ✗ okuro-git-guard: PROTECT — refusing to DELETE remote main."
            echo >&2 "    Bypass: OKURO_ALLOW_MAIN_REWRITE=1 git push ..."
            echo >&2 ""
            exit 1
        fi
        continue
    fi

    # New branch on the remote — nothing to rewrite.
    [ "$_rsha" = "$_zero" ] && continue

    # Non-fast-forward: the remote tip is not an ancestor of what we push.
    if ! git merge-base --is-ancestor "$_rsha" "$_lsha" 2>/dev/null; then
        if [ -z "$OKURO_ALLOW_MAIN_REWRITE" ]; then
            _lost="$(git rev-list --count "$_lsha".."$_rsha" 2>/dev/null || echo '?')"
            echo >&2 ""
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 "  ✗ okuro-git-guard: PROTECT — non-fast-forward push to main"
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 ""
            echo >&2 "  Remote main has $_lost commit(s) your push would discard."
            echo >&2 ""
            echo >&2 "  Remedy"
            echo >&2 "    1. Integrate first:     git pull --rebase origin main"
            echo >&2 "    2. Deliberate? Bypass:  OKURO_ALLOW_MAIN_REWRITE=1 git push ..."
            echo >&2 ""
            exit 1
        fi
    fi
done <<< "$_stdin"

# --- RELEASE: the public release push is verified, never trusted ------
# Blind release audit 2026-11-25, finding B3: nothing mechanical ran at push
# time, the public tip was a hand-made commit, and six release commits were
# public because a release stacked on unpushed ones. A push is release-shaped
# when its destination is the public release repo (RELEASE_REPO_URL, baked in
# at install) or one recorded in ~/.okuro/guard/release-remotes.txt, or when
# this repo's own origin is one of those — a release clone pushing anywhere.
# Such a push carries exactly one ref, refs/heads/main, and
# `okuro release verify-push` must pass on the PUSHED commit: one commit on
# top of the remote main, its Source-sha = the frozen sha, its archive
# byte-identical to the gated export and re-gated in full, the hooks current.
# Last on purpose: the cheap guards above refuse first.
#
# The file only ADDS destinations; the release URL is always one. One bypass,
# loud and logged: OKURO_ALLOW_UNVERIFIED_RELEASE="<reason>" — the value is
# the reason, appended to ~/.okuro/guard/release-push-bypass.log. Not shown
# in the refusal: it is the owner's word, not a remedy. `git push
# --no-verify` skips every pre-push hook; no hook can stop that.
_okuro_norm_url() {
    local u="$1"
    u="${u%/}"; u="${u%.git}"; u="${u%/}"
    case "$u" in
        *://*) u="${u#*://}"; u="${u#*@}" ;;
        /*|./*|../*) ;;
        *:*) u="${u#*@}"; u="${u/:/\/}" ;;
    esac
    printf '%s' "$u" | tr '[:upper:]' '[:lower:]'
}
_rel_root="$(git rev-parse --show-toplevel 2>/dev/null)"
_rel_targets="$(_okuro_norm_url "__RELEASE_URL__")"
_rel_file="${OKURO_HOME:-$HOME/.okuro}/guard/release-remotes.txt"
if [ -f "$_rel_file" ]; then
    while IFS= read -r _rline || [ -n "$_rline" ]; do
        _rline="${_rline%%#*}"
        _rline="$(printf '%s' "$_rline" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
        [ -z "$_rline" ] && continue
        _rel_targets="$_rel_targets
$(_okuro_norm_url "$_rline")"
    done < "$_rel_file"
fi
_rel_dest="$(_okuro_norm_url "$_remote_url")"
_rel_origin="$(_okuro_norm_url "$(git config --get remote.origin.url 2>/dev/null)")"
_is_release=0
while IFS= read -r _rt; do
    [ -z "$_rt" ] && continue
    if [ "$_rt" = "$_rel_dest" ] || [ "$_rt" = "$_rel_origin" ]; then _is_release=1; break; fi
done <<< "$_rel_targets"

if [ "$_is_release" = "1" ]; then
    if [ -n "${OKURO_ALLOW_UNVERIFIED_RELEASE:-}" ]; then
        _rel_reason="$OKURO_ALLOW_UNVERIFIED_RELEASE"
        if [ "${#_rel_reason}" -lt 12 ]; then
            echo >&2 ""
            echo >&2 "  ✗ okuro-git-guard: RELEASE — the bypass takes a reason, not a flag:"
            echo >&2 "    OKURO_ALLOW_UNVERIFIED_RELEASE=\"<why, 12+ characters>\" git push ..."
            echo >&2 ""
            exit 1
        fi
        _rel_log="${OKURO_HOME:-$HOME/.okuro}/guard/release-push-bypass.log"
        if ! { mkdir -p "$(dirname "$_rel_log")" && printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
                "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${USER:-$(id -un 2>/dev/null)}" "$_rel_root" \
                "$_remote_url" "$(printf '%s' "$_stdin" | tr '\n' ';')" \
                "$(printf '%s' "$_rel_reason" | tr '\t\n' '  ')" >> "$_rel_log"; }; then
            echo >&2 "  ✗ okuro-git-guard: RELEASE — cannot write $_rel_log; an unlogged bypass is refused."
            exit 1
        fi
        echo >&2 ""
        echo >&2 "════════════════════════════════════════════════════════════════════"
        echo >&2 "  ⚠ okuro-git-guard: RELEASE PUSH NOT VERIFIED — verify-push SKIPPED"
        echo >&2 "════════════════════════════════════════════════════════════════════"
        echo >&2 ""
        echo >&2 "  Remote: $_remote_name ($_remote_url)"
        echo >&2 "  Reason: $_rel_reason"
        echo >&2 "  Logged: $_rel_log"
        echo >&2 ""
        exit 0
    fi

    _rel_sha=""
    while read -r _lref _lsha _rref _rsha; do
        [ -z "$_rref" ] && continue
        if [ "$_rref" != "refs/heads/main" ] || [ "$_lsha" = "$_zero" ]; then
            echo >&2 ""
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 "  ✗ okuro-git-guard: RELEASE — only main goes to the release repo"
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 ""
            echo >&2 "  Remote: $_remote_name ($_remote_url)"
            echo >&2 "  Refused ref: $_lref -> $_rref"
            echo >&2 "  A release is one commit on main. No other branch, no tag, no deletion."
            echo >&2 ""
            exit 1
        fi
        _rel_sha="$_lsha"
    done <<< "$_stdin"

    if [ -n "$_rel_sha" ]; then
        echo >&2 ""
        echo >&2 "okuro-git-guard: RELEASE — verifying ${_rel_sha:0:12} before it leaves"
        echo >&2 "  (okuro release verify-push; the full gates take several minutes)"
        PYTHONPATH="__OKURO_SRC__" "__OKURO_PY__" -m okuro release verify-push \
            --repo "$_rel_root" --remote "$_remote_name" --ref "$_rel_sha" 1>&2
        _rel_rc=$?
        if [ "$_rel_rc" -ne 0 ]; then
            echo >&2 ""
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 "  ✗ okuro-git-guard: RELEASE — push refused: verify-push did not pass"
            echo >&2 "════════════════════════════════════════════════════════════════════"
            echo >&2 ""
            echo >&2 "  Remote: $_remote_name ($_remote_url)"
            echo >&2 "  Commit: $_rel_sha"
            echo >&2 "  Each check above names what it found. Nothing was pushed."
            echo >&2 ""
            echo >&2 "  Remedy"
            echo >&2 "    1. Fix what the failing check names."
            echo >&2 "    2. Re-check without pushing:  okuro release verify-push --repo $_rel_root"
            echo >&2 "    3. Hooks stale?               okuro setup-git-guards --repo $_rel_root"
            echo >&2 ""
            exit 1
        fi
    fi
fi

exit 0
""".replace("__PRODUCT_ROOTS__", _PRODUCT_ROOTS_CASE).replace(
    "__TASK_GUARD__", _TASK_GUARD).replace("__RELEASE_URL__", RELEASE_REPO_URL)


POST_CHECKOUT_HOOK = r"""#!/usr/bin/env bash
# okuro concurrent-session guard — installed by `okuro setup-git-guards`.
# ADVISORY ONLY. Warns early about branch state that the pre-commit guard
# will later refuse, so the feedback arrives before the work, not after.
__CHAIN__
# Args per git docs: $1=prev_head $2=new_head $3=branch_flag
# branch_flag is 1 for `git checkout <branch>`, 0 for file checkout.
# NOTE: the chain above runs FIRST and unconditionally — git-lfs
# post-checkout must fire on file checkouts too, which this guard skips.
[ "$3" != "1" ] && exit 0
__PRELUDE__
[ -z "$_branch" ] && exit 0      # detached HEAD

# --- main worktree: warn on any switch away from main -----------------
if [ "$_is_main_tree" = "1" ]; then
    [ "$_branch" = "main" ] && exit 0
    [ -n "$OKURO_ALLOW_MAIN_SWITCH" ] && exit 0
    cat >&2 <<EOF

════════════════════════════════════════════════════════════════════
  ⚠  BRANCH SWITCH IN MAIN WORKTREE — $_branch
════════════════════════════════════════════════════════════════════

Repo:  $_root
To:    $_branch

Any concurrent Claude Code / Codex / Gemini session that spawns an MCP
stdio subprocess for this repo will now load code FROM THIS BRANCH, not
from main. Services pinned to the main tree's venv may pick this up on
next restart.

The pre-commit guard (PIN) will REFUSE commits while this tree is off
main.

Remedy
  1. Switch back:        git checkout main
  2. For branch work:    okuro wt add <topic>
  3. Intentional? Set:   export OKURO_ALLOW_MAIN_SWITCH=1

See principle ORCH-PARALLEL-TREE (bootstrap).
════════════════════════════════════════════════════════════════════

EOF
    exit 0
fi

# --- sibling worktree: warn when HEAD drifts off the bound branch -----
if [ -f "$_root/.okuro-worktree" ]; then
    _bound="$(sed -n 's/^branch=//p' "$_root/.okuro-worktree" | head -1)"
    if [ -n "$_bound" ] && [ "$_bound" != "$_branch" ]; then
        [ -n "$OKURO_ALLOW_BRANCH_DRIFT" ] && exit 0
        cat >&2 <<EOF

════════════════════════════════════════════════════════════════════
  ⚠  WORKTREE DRIFTED OFF ITS BOUND BRANCH
════════════════════════════════════════════════════════════════════

Tree:   $_root
Bound:  $_bound
HEAD:   $_branch

This worktree was created for '$_bound'. The pre-commit guard (BIND)
will REFUSE commits until HEAD returns to it.

Remedy
  1. Go back:             git checkout $_bound
  2. New topic, new tree: okuro wt add <topic>
════════════════════════════════════════════════════════════════════

EOF
    fi
fi

exit 0
""".replace("__CHAIN__", _CHAIN).replace("__PRELUDE__", _PRELUDE)


# STASH. `refs/stash` lives in the COMMON git dir: every worktree of a repo
# pushes onto and pops from one stack. Measured 2026-10-05: two agents in two
# trees each ran `stash push` + `stash pop` within seconds and each popped the
# OTHER's work (wt-prune-fix <-> cortex-tick-budget).
#
# Why this hook point, with evidence (git 2.43, throwaway repo):
#  - git has no stash hook, and an alias cannot shadow a built-in command.
#  - `stash push` writes refs/stash in a reference transaction BEFORE its
#    `reset --hard`. Refusing at `prepared` makes it exit 128 with tracked and
#    untracked changes untouched — nothing is lost, nothing is stashed.
#  - `stash pop/apply` apply first and touch the ref only to drop, so they
#    cannot be stopped; refusing NEW entries is what ends the race. Drops (new
#    value zero, or an entry already in the stash reflog) pass, so legacy
#    entries can still be cleared.
# Fires on every ref update, so it inspects nothing but refs/stash in the
# `prepared` state. Stdin is buffered because a chained hook needs it too.
REFERENCE_TRANSACTION_HOOK = r"""#!/usr/bin/env bash
# okuro shared-ref guard — installed by `okuro setup-git-guards`.
# Enforces STASH: no new entry on the stash stack every worktree shares,
# and TASK: a task agent moves no ref in okuro's own repo.
_in="$(cat)"
if [ -x "$0.okuro-chained" ]; then
    printf '%s\n' "$_in" | "$0.okuro-chained" "$@" || exit $?
fi
[ "$1" = "prepared" ] || exit 0
# --- TASK: a task agent moves no ref in okuro (commit, merge, reset,
# rebase, branch, worktree) — one place for every way history changes ---
__TASK_GUARD__
[ -n "$OKURO_ALLOW_STASH" ] && exit 0
while read -r _old _new _ref; do
    [ "$_ref" = "refs/stash" ] || continue
    [ -z "${_new//0/}" ] && continue                       # clear / last drop
    git reflog show --format=%H refs/stash 2>/dev/null | grep -qx "$_new" && continue  # drop
    cat >&2 <<'EOF'

════════════════════════════════════════════════════════════════════
  ✗  STASH REFUSED — the stash stack is shared by every worktree
════════════════════════════════════════════════════════════════════

refs/stash is ONE stack for the main tree and every sibling tree. A
parallel agent's `stash pop` takes YOUR entry and you take theirs
(measured 2026-10-05). Nothing was stashed; your changes are untouched.

Do NOT follow with `git stash pop` / `apply`: nothing of yours is on the
stack, so they apply the entry another tree left on top INTO this tree.

Instead:
  1. Commit WIP to your own branch:  git add <files> && git commit -m "wip: ..."
  2. Set a file aside:  git diff -- <f> > /tmp/<f>.patch && git checkout -- <f>
                        (later: git apply /tmp/<f>.patch)
Bypass (single-tree repo only):  OKURO_ALLOW_STASH=1 git stash ...
════════════════════════════════════════════════════════════════════

EOF
    exit 1
done <<< "$_in"
exit 0
""".replace("__TASK_GUARD__", _TASK_GUARD)


SHELL_WRAPPER_SNIPPET = r"""# Optional. Paste into ~/.bashrc to turn the post-checkout WARNING into a
# pre-checkout BLOCK. The pre-commit hook already refuses the commit; this
# just moves the failure earlier, before work happens on the wrong branch.
okuro_git_guard() {
    local gitdir commondir branch target
    if [ "$1" != "checkout" ] && [ "$1" != "switch" ]; then
        command git "$@"; return $?
    fi
    if [ -n "$OKURO_ALLOW_MAIN_SWITCH" ]; then
        command git "$@"; return $?
    fi
    gitdir="$(command git rev-parse --git-dir 2>/dev/null)" || { command git "$@"; return $?; }
    commondir="$(command git rev-parse --git-common-dir 2>/dev/null)"
    if [ "$(cd "$gitdir" && pwd -P)" != "$(cd "$commondir" && pwd -P)" ]; then
        command git "$@"; return $?   # inside a sibling worktree, no guard
    fi
    branch="$(command git symbolic-ref --short HEAD 2>/dev/null)"
    if [ "$branch" != "main" ]; then command git "$@"; return $?; fi
    target="${*: -1}"
    if [ "$target" = "main" ] || [ -z "$target" ]; then command git "$@"; return $?; fi
    echo >&2 ""
    echo >&2 "  ✗ okuro-git-guard: refusing to switch from main to '$target' in the main tree."
    echo >&2 "    Use: okuro wt add <topic>"
    echo >&2 "    Or:  OKURO_ALLOW_MAIN_SWITCH=1 git $*"
    echo >&2 ""
    return 1
}
git() { okuro_git_guard "$@"; }
"""


# name -> (script, identifying marker used for idempotent reinstall)
HOOKS = {
    "pre-commit": (PRE_COMMIT_HOOK, "okuro branch-integrity guard"),
    "pre-push": (PRE_PUSH_HOOK, "okuro history-protection guard"),
    "post-checkout": (POST_CHECKOUT_HOOK, "okuro concurrent-session guard"),
    "reference-transaction": (REFERENCE_TRANSACTION_HOOK, "okuro shared-ref guard"),
}


def _is_git_repo(path: Path) -> bool:
    """True if ``path`` is inside a git repository."""
    try:
        subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--git-dir"],
            check=True, capture_output=True, text=True,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def _hooks_dir(repo: Path) -> Path:
    """Resolve the hooks directory honoring ``core.hooksPath`` if set.

    Resolves to the *common* dir, so a single install covers the main
    worktree and every sibling created by ``git worktree add``.
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", "core.hooksPath"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        if out:
            return (repo / out).resolve() if not Path(out).is_absolute() else Path(out)
    except subprocess.CalledProcessError:
        pass
    common_dir = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    common_path = Path(common_dir)
    if not common_path.is_absolute():
        common_path = (repo / common_path).resolve()
    return common_path / "hooks"


def _worktree_roots(repo: Path) -> list[tuple[Path, str]]:
    """Return ``(root, branch)`` for every worktree of ``repo``.

    Detached-HEAD worktrees are skipped — there is no branch to bind to.
    """
    out = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        check=True, capture_output=True, text=True,
    ).stdout
    results: list[tuple[Path, str]] = []
    current: Path | None = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree "):])
        elif line.startswith("branch ") and current is not None:
            ref = line[len("branch "):]
            results.append((current, ref.removeprefix("refs/heads/")))
            current = None
    return results


def _backfill_bindings(repo: Path) -> tuple[int, int]:
    """Write ``.okuro-worktree`` into every sibling worktree missing one.

    The main worktree is skipped: PIN already pins it to ``main``, so a
    binding file there would be redundant. Returns ``(written, skipped)``.
    """
    written = skipped = 0
    main_root = Path(
        subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute",
             "--git-common-dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
    ).parent.resolve()

    for root, branch in _worktree_roots(repo):
        if root.resolve() == main_root:
            continue
        marker = root / ".okuro-worktree"
        if marker.exists():
            skipped += 1
            continue
        marker.write_text(
            "# okuro worktree binding — written by `okuro setup-git-guards`.\n"
            "# The pre-commit BIND guard refuses commits when HEAD != branch.\n"
            f"repo={repo.name}\n"
            f"branch={branch}\n"
        )
        written += 1
    return written, skipped


def _registered_repos() -> list[Path]:
    """Every repo the okuro brain knows about: managed clones + projects."""
    from ..db import get_db

    db = get_db()
    paths: list[Path] = []
    seen: set[str] = set()
    for sql in (
        "SELECT path FROM managed_repos WHERE path IS NOT NULL AND path != ''",
        "SELECT path FROM projects WHERE active = 1 AND path IS NOT NULL AND path != ''",
    ):
        try:
            rows = db.fetchall(sql)
        except Exception:
            continue
        for row in rows:
            p = str(row["path"])
            # Many project rows carry a slug-ish placeholder ('unknown/foo')
            # rather than a real location. Only absolute paths name a repo on
            # this machine; a relative one would otherwise be resolved against
            # the caller's cwd and could match an unrelated repo.
            if not p.startswith("/") or p in seen:
                continue
            seen.add(p)
            paths.append(Path(p))
    return paths


# Never hold a repo whose hooks matter, and big enough to dominate the walk.
_SCAN_PRUNE = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", "site-packages",
    ".cache", ".local", ".config", ".npm", ".pnpm-store", ".cargo", ".rustup",
    ".mozilla", "snap",
})


def _hooked_repos(roots: list[Path], max_depth: int = 8) -> list[Path]:
    """Every repo under ``roots`` whose hooks already carry an okuro guard.

    The registry is not the set of guarded repos: a repo guarded once by
    ``--repo`` and never registered (okuro/release, measured 2026-10-06)
    would otherwise silently keep its old hooks on every ``--all-repos``.
    Found by the hooks' own signature, so whatever was guarded is re-covered.
    Worktrees carry a ``.git`` FILE and share their main repo's hooks, so only
    ``.git`` directories count. Measured: ~4.5 s over ~97k dirs of $HOME.
    """
    markers = [marker for _, marker in HOOKS.values()]
    found: list[Path] = []
    for root in roots:
        base = len(root.parts)
        for dirpath, dirnames, _ in os.walk(root):
            if ".git" in dirnames:
                hooks = Path(dirpath) / ".git" / "hooks"
                for name in HOOKS:
                    try:
                        text = (hooks / name).read_text(errors="replace")
                    except OSError:
                        continue
                    if any(m in text for m in markers):
                        found.append(Path(dirpath))
                        break
            if len(Path(dirpath).parts) - base >= max_depth:
                dirnames[:] = []
            else:
                dirnames[:] = [d for d in dirnames if d not in _SCAN_PRUNE]
    return found


def _okuro_install() -> tuple[str, str]:
    """``(src_dir, python)`` of the okuro install the hooks call back into.

    The SECRET block runs okuro's scanner in repos that are not okuro, so it
    needs a path that outlives this process. A run from a worktree
    (``<checkout>/worktrees/<topic>/src``) must NOT bake that worktree in — it
    is deleted after the merge — so a git checkout resolves to its MAIN tree.
    """
    import okuro

    from okuro.system.serving import source_checkout

    # Hooks must name the CHECKOUT's guard code: a serving tree is pruned.
    src = source_checkout(Path(okuro.__file__).resolve().parent.parent.parent) / "src"
    try:
        common = subprocess.run(
            ["git", "-C", str(src), "rev-parse", "--path-format=absolute",
             "--git-common-dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        main_src = Path(common).parent / "src"
        if (main_src / "okuro" / "cli" / "guard_content.py").is_file():
            src = main_src
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        pass
    py = src.parent / ".venv" / "bin" / "python"
    if not py.exists():
        cand = Path(sys.prefix) / "bin" / "python"
        py = cand if cand.exists() else Path(sys.executable)
    return str(src), str(py)


def render_hook(script: str, install: tuple[str, str] | None = None) -> str:
    """The hook text as installed: the okuro install path baked in."""
    src, py = install or _okuro_install()
    return script.replace("__OKURO_SRC__", src).replace("__OKURO_PY__", py)


def hook_drift(repo: Path, install: tuple[str, str] | None = None) -> list[tuple[str, str]]:
    """``(hook, why)`` for every okuro hook in ``repo`` that is not exactly
    what ``okuro setup-git-guards`` would install now: missing, edited,
    rendered from an older template or for another install, or not
    executable (git skips such a hook without a word). Empty = current.

    Reads the hooks directory git actually uses (``core.hooksPath``
    honoured). Measured 2026-11-25 in the release clone: pre-push from
    Sep 13 and pre-commit from Oct 6 — whole invariants missing, and nothing
    compared them before a release commit or a push.
    """
    hooks_dir = _hooks_dir(Path(repo))
    install = install or _okuro_install()
    drift: list[tuple[str, str]] = []
    for name, (script, _marker) in HOOKS.items():
        path = hooks_dir / name
        try:
            text = path.read_text(errors="replace")
        except FileNotFoundError:
            drift.append((name, f"missing at {path}"))
            continue
        except OSError as exc:
            drift.append((name, f"unreadable: {exc}"))
            continue
        if text != render_hook(script, install):
            drift.append((name, "differs from the current template"))
        elif not os.access(path, os.X_OK):
            drift.append((name, "not executable — git skips it"))
    return drift


def _write_hook(
    hooks_dir: Path, name: str, script: str, marker: str, force: bool
) -> str:
    """Write one hook, chaining any foreign one it displaces.

    A pre-existing non-okuro hook (git-lfs, husky, ...) is MOVED to
    ``<name>.okuro-chained`` and invoked first by the okuro hook, which
    forwards its exit code. Overwriting outright would silently break
    git-lfs in every repo that uses it, so ``--force`` does not do that
    either — it only forces a re-chain of an already-chained hook.

    Returns 'installed', 'installed+chained', 'updated' or 'unchanged'.
    """
    hooks_dir.mkdir(parents=True, exist_ok=True)
    target = hooks_dir / name
    chained = hooks_dir / f"{name}.okuro-chained"
    status = "installed"

    if target.exists():
        existing = target.read_text(errors="replace")
        if marker in existing:
            # Ours already — a re-run just refreshes the script.
            status = "unchanged" if existing == script else "updated"
            if status == "unchanged":
                return status
        else:
            # Foreign hook. Preserve it rather than destroy it.
            if chained.exists() and not force:
                raise click.ClickException(
                    f"{chained} already exists; refusing to overwrite a "
                    "previously chained hook. Pass --force to re-chain."
                )
            target.replace(chained)
            chained.chmod(
                chained.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
            )
            status = "installed+chained"

    # Swapped in whole, never rewritten in place: a hook may be RUNNING (a
    # commit's pre-commit, a merge gate it chains), and bash reads a script as
    # it executes it — rewritten under it, the run continues inside the new
    # bytes at its old offset (todo 94915bbe). The rename leaves that run on
    # the inode it opened; the mode is set before the name points at the file.
    from okuro.sense.providers._profile_compliance import atomic_write_text

    base = target.stat().st_mode & 0o7777 if target.exists() else 0o644
    atomic_write_text(str(target), script,
                      mode=base | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return status


@click.command("setup-git-guards")
@click.option(
    "--repo", "repo_arg", default=None,
    help="Target repo path. Defaults to the current directory.",
)
@click.option(
    "--all-repos", is_flag=True,
    help="Install into every repo registered in the okuro brain, and every "
         "repo under $HOME whose hooks already carry an okuro guard.",
)
@click.option(
    "--force", is_flag=True,
    help="Re-chain a hook that was already chained (never destroys a foreign hook).",
)
@click.option(
    "--no-backfill", is_flag=True,
    help="Skip writing .okuro-worktree bindings into existing worktrees.",
)
@click.option(
    "--print-shell-wrapper", is_flag=True,
    help="Print the optional bash function that blocks checkout earlier.",
)
def setup_git_guards(repo_arg, all_repos, force, no_backfill, print_shell_wrapper):
    """Install provider-agnostic branch-integrity hooks in a git repo.

    \b
    PIN      main worktree may only commit to main          (pre-commit)
    BIND     a worktree may only commit to its bound branch (pre-commit)
    SECRET   no credential in a staged addition
    SCOPE    denylisted paths never added; repo root is an
             allowlist of okuro the product                 (pre-commit)
    SHOT     no newly added screenshots (docs/, screenshots/) (pre-commit)
    ADOPT    no silent commit of agent work you did not write (pre-commit)
    PROTECT  no force-push or deletion of main              (pre-push)
    PUBLISH  a push may not make non-product paths public   (pre-push)
    RELEASE  a release push passes `okuro release verify-push` (pre-push)
    STASH    no new git stash entry — one stack for every tree
                                                (reference-transaction)

    Enforcement is in git, so it applies identically to Claude Code,
    Codex, Gemini, Cursor, cron and human shells — anything that shells
    out to ``git``. Hooks install into the git *common* dir, so one run
    covers the main worktree and every sibling.
    """
    if print_shell_wrapper:
        heading("Shell wrapper (blocks checkout in the main tree)")
        info("Paste into ~/.bashrc (requires a new shell to take effect):")
        console.print()
        console.print(SHELL_WRAPPER_SNIPPET)
        return

    if all_repos:
        try:
            registered = _registered_repos()
        except Exception as exc:
            fail(f"Could not read registered repos: {exc}")
            raise SystemExit(1)
        repos, seen = [], set()
        for repo in registered + _hooked_repos([Path.home()]):
            key = str(repo.resolve())
            if key not in seen:
                seen.add(key)
                repos.append(repo)
        unregistered = len(repos) - len({str(r.resolve()) for r in registered})
        if unregistered:
            info(f"{unregistered} guarded repo(s) found by hook signature "
                 "outside the registry")
        if not repos:
            fail("No repos registered in the okuro brain.")
            raise SystemExit(1)
    else:
        repos = [Path(repo_arg or ".").resolve()]

    failures = 0
    install = _okuro_install()
    for repo in repos:
        if not _is_git_repo(repo):
            warn(f"Not a git repo, skipping: {repo}")
            continue

        heading(f"Installing git guards in {repo}")

        try:
            hooks_dir = _hooks_dir(repo)
        except subprocess.CalledProcessError as exc:
            fail(f"Could not resolve hooks dir: {exc}")
            failures += 1
            continue

        try:
            for name, (script, marker) in HOOKS.items():
                status = _write_hook(
                    hooks_dir, name, render_hook(script, install), marker, force=force
                )
                if status == "unchanged":
                    info(f"{name}: already current (no-op)")
                else:
                    ok(f"{name}: {status} -> {hooks_dir / name}")
        except click.ClickException as exc:
            fail(str(exc))
            failures += 1
            continue
        except Exception as exc:
            fail(f"Could not write hooks: {exc}")
            failures += 1
            continue

        stashed = subprocess.run(
            ["git", "-C", str(repo), "stash", "list"], capture_output=True, text=True,
        ).stdout.splitlines()
        if stashed:
            warn(f"{len(stashed)} stash entr{'y' if len(stashed) == 1 else 'ies'} left "
                 "from before STASH — a `stash pop` in ANY tree applies the newest:")
            for line in stashed[:5]:
                info(f"  {line}")

        if not no_backfill:
            try:
                written, skipped = _backfill_bindings(repo)
                if written:
                    ok(f".okuro-worktree: wrote {written} binding(s)")
                if skipped:
                    info(f".okuro-worktree: {skipped} already bound")
            except Exception as exc:
                warn(f"Backfill failed (hooks still active): {exc}")

    console.print()
    info("Bypass env vars (per invariant, use sparingly):")
    info("  OKURO_ALLOW_MAIN_COMMIT   PIN     — commit off main in the main tree")
    info("  OKURO_ALLOW_BRANCH_DRIFT  BIND    — commit off a worktree's bound branch")
    info("  OKURO_ALLOW_SCOPE         SCOPE   — add a denylisted or non-product path")
    info("  OKURO_ALLOW_CONTENT       CONTENT — commit a real brand/person token")
    info("  OKURO_ALLOW_SECRET        SECRET  — commit a credential-shaped string")
    info("  OKURO_ALLOW_SCREENSHOT    SHOT    — commit a screenshot-shaped image")
    info("  OKURO_ALLOW_ADOPT         ADOPT   — commit agent work you did not write")
    info("  OKURO_ALLOW_MAIN_REWRITE  PROTECT — force-push or delete main")
    info("  OKURO_ALLOW_PUBLISH       PUBLISH — publish non-product paths / push --all")
    info("  OKURO_ALLOW_UNVERIFIED_RELEASE=<reason>  RELEASE — push a release unverified")
    info("                            (the owner's word only; the reason is logged)")
    info("  OKURO_ALLOW_STASH         STASH   — add a git stash entry (single-tree repo)")
    info("  OKURO_ALLOW_MAIN_SWITCH   (advisory post-checkout warning only)")

    if failures:
        raise SystemExit(1)
