# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro stale — tell the committer which running services a commit/merge left on old code (inform only).
# index:
#   imports
#   HOOK_MARKER / def _hook_script
#   def _repos_backing_units
#   def stale (group) / def check / def setup_hooks
# AGENT_HEADER_END -->
"""okuro stale — which running services now run older code than the repo.

``okuro stale check`` answers it once; ``okuro stale setup-hooks`` installs
post-commit + post-merge hooks that answer it after every change. Inform
only: nothing is ever restarted (owner decision 2026-07-29). okuro's own repo
is skipped — it has its own auto-deploy hooks that do restart.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import click

from .output import fail, heading, info, ok, warn

HOOK_MARKER = "# okuro stale-services notice"
HOOK_NAMES = ("post-commit", "post-merge")


def _hook_script(python: str) -> str:
    return f'''#!/usr/bin/env bash
{HOOK_MARKER} — installed by `okuro stale setup-hooks`.
# INFORM ONLY: prints which running services now run older code. Restarts
# nothing and never fails the commit. Opt out: OKURO_SKIP_DEPLOY=1.

if [ -x "$0.okuro-chained" ]; then
    "$0.okuro-chained" "$@" || exit $?
fi
[ -n "$OKURO_SKIP_DEPLOY" ] && exit 0

# Services run from the MAIN tree; a commit in a sibling worktree changes
# nothing they run.
_gitdir="$(cd "$(git rev-parse --git-dir 2>/dev/null)" 2>/dev/null && pwd -P)" || exit 0
_common="$(cd "$(git rev-parse --git-common-dir 2>/dev/null)" 2>/dev/null && pwd -P)" || exit 0
[ "$_gitdir" = "$_common" ] || exit 0

case "$(basename "$0")" in
    post-merge) _base=ORIG_HEAD ;;   # also right after a fast-forward
    *)          _base=HEAD~1 ;;
esac
git rev-parse --verify --quiet "$_base" >/dev/null || exit 0

"{python}" -m okuro.system.stale_services \\
    --repo "$(git rev-parse --show-toplevel)" --from "$_base" --to HEAD || true
exit 0
'''


def _toplevel(path: str) -> Path | None:
    try:
        res = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else None


def _is_okuro_repo(repo: Path) -> bool:
    """okuro restarts itself on merge; a second hook there would only echo it."""
    from .cmd_git_guards import _hooks_dir

    try:
        return (_hooks_dir(repo) / "okuro-deploy").exists()
    except Exception:  # noqa: BLE001
        return False


def _repos_backing_units() -> list[Path]:
    """Every git repo some user unit runs code from (enabled or active)."""
    from okuro.system.stale_services import unit_dirs

    repos: dict[str, Path] = {}
    home = str(Path.home())
    for u in unit_dirs():
        for d in u["dirs"]:
            if d in ("/", home) or not Path(d).is_dir():
                continue
            top = _toplevel(d)
            if top is not None:
                repos.setdefault(str(top), top)
    return sorted(repos.values())


@click.group("stale")
def stale():
    """Which running services now run older code than their repo (inform only)."""


@stale.command("check")
@click.option("--repo", default=".", help="Repo whose change to check.")
@click.option("--from", "base", default="HEAD~1", help="Base revision (default HEAD~1).")
@click.option("--to", "head", default="HEAD", help="Head revision.")
def check(repo, base, head):
    """List active services with changed files under their directory."""
    from okuro.system.stale_services import changed_files, render, stale_units, unit_dirs

    root = _toplevel(repo)
    if root is None:
        fail(f"Not a git repo: {repo}")
        raise SystemExit(1)
    found = stale_units(unit_dirs(), changed_files(root, base, head), root)
    if found:
        click.echo(render(found, root))
    else:
        ok(f"No running service affected by {base}..{head} in {root}.")


@stale.command("setup-hooks")
@click.argument("repos", nargs=-1)
@click.option("--all", "all_repos", is_flag=True,
              help="Every repo a user service runs code from (okuro's own excluded).")
@click.option("--force", is_flag=True, help="Re-chain an already chained hook.")
def setup_hooks(repos, all_repos, force):
    """Install the inform-only post-commit + post-merge hooks.

    An existing foreign hook (git-lfs) is chained, never overwritten.
    """
    from .cmd_git_guards import _hooks_dir, _write_hook

    targets = _repos_backing_units() if all_repos else [_toplevel(r) or Path(r) for r in repos]
    if not targets:
        fail("No repo given (pass paths or --all).")
        raise SystemExit(1)
    script = _hook_script(sys.executable)
    failures = 0
    for repo in targets:
        if _is_okuro_repo(repo):
            info(f"skip {repo} — okuro deploys itself")
            continue
        heading(f"stale-service hooks in {repo}")
        try:
            hooks = _hooks_dir(repo)
            for name in HOOK_NAMES:
                status = _write_hook(hooks, name, script, HOOK_MARKER, force=force)
                ok(f"{name}: {status}")
        except Exception as exc:  # noqa: BLE001
            warn(f"failed: {exc}")
            failures += 1
    if failures:
        raise SystemExit(1)
