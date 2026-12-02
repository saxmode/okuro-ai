# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Retire cleanly merged git worktrees — the owner's standing rule
#          (2026-08-08, re-ruled 2026-10-04): "whenever a worktree is cleanly
#          merged, it can go". The rule is enforced HERE, by checks, so no
#          agent has to remember it or ask for it.
# index:
#   class Verdict
#   def busy_dirs      (cwd of every live process — the "in use" signal)
#   def own_commits    (did the branch ever get a commit of its own? — reflog)
#   def judge          (one worktree -> Verdict — the seven checks)
#   def abandoned      (never-committed trees idle > N days — for health)
#   def matches / unknown_targets  (name one tree: dir name, branch or path)
#   def plan           (every worktree of a repo, or the named ones -> verdicts)
#   def prune          (remove what qualifies, report what stayed and why)
#   def daemon_sweep   (daemon handler: prune okuro's own repo)
# AGENT_HEADER_END -->
"""Retire cleanly merged worktrees.

A worktree goes only when ALL of these hold — each one is a fact git or the
kernel reports, never a guess:

=====  ===========  =========================================================
#      check        why
=====  ===========  =========================================================
1      merged       its HEAD is an ancestor of the base branch (merge commit
                    and fast-forward alike). A squash merge is NOT detected,
                    so such a tree is KEPT — the safe direction.
2      worked on    the branch has commits of its OWN. A branch created and
                    never committed is trivially an ancestor of main, so
                    check 1 alone called every fresh tree "merged" — it ate
                    agent trees minutes after `okuro wt add` (2026-10-04,
                    2026-10-05). Read from the branch reflog when it reaches
                    back to "branch: Created from"; without that, from
                    whether the tip sits on main's first-parent line.
3      clean        ``git status --porcelain`` is empty, untracked included.
                    Ignored files (node_modules, dist) do not count. Merged
                    commits are safe in the object store; uncommitted edits
                    exist only in the tree, so a dirty tree always stays.
4      unlocked     ``git worktree lock`` is someone's claim on it.
5      settled      the branch is older than ``GRACE_SECONDS`` — a margin for
                    whatever check 2 cannot see.
6      idle         no live process has its cwd inside the tree — a session
                    working there right now. Weak: an agent's shell resets its
                    cwd between calls, so this sees a human shell, not an
                    agent. Check 2 is what protects agent trees.
7      not main     the main worktree is never a candidate.
=====  ===========  =========================================================

Removal is ``git worktree remove`` (never ``--force``: git re-checks
cleanliness itself) then ``git branch -d`` (never ``-D``: lowercase refuses
an unmerged branch). Verified 2026-10-04 that removal unlinks a
``node_modules`` symlink without following it into main's copy.

NAMED TREES. ``prune(only=[...])`` judges and removes only the trees named —
by directory name, branch or path — so a session can retire the one tree it
just merged without sweeping everyone else's. Naming a tree narrows the
sweep; it never relaxes a check: a named tree inside its grace period, dirty
or locked stays, with the reason.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger("okuro.repos.worktree_prune")

BASE_CANDIDATES = ("main", "master")
GRACE_SECONDS = 3600

# Reflog subjects that mean the branch itself gained a commit. A fast-forward,
# a reset or a rebase only MOVES the branch onto commits it did not make.
_OWN_COMMIT = re.compile(r"^(commit|cherry-pick|revert|am)\b|^merge .*: Merge made by")
_CREATED = "branch: Created from"


@dataclass
class Verdict:
    path: Path
    branch: Optional[str]
    remove: bool
    reason: str
    removed: bool = False
    branch_deleted: bool = False
    error: Optional[str] = None
    detail: list[str] = field(default_factory=list)
    merged: bool = False        # HEAD is an ancestor of base — check 1 passed


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=check)


def main_root(repo: Path) -> Path:
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return Path(common).parent.resolve()


def base_branch(repo: Path) -> Optional[str]:
    for name in BASE_CANDIDATES:
        if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False).returncode == 0:
            return name
    return None


def worktrees(repo: Path) -> list[dict]:
    """Every worktree as {path, branch, locked, detached, prunable}."""
    out: list[dict] = []
    cur: Optional[dict] = None
    for line in _git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            cur = {"path": Path(line[9:]), "branch": None, "locked": False,
                   "detached": False, "prunable": False}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("branch "):
            cur["branch"] = line[7:].removeprefix("refs/heads/")
        elif line == "detached":
            cur["detached"] = True
        elif line.startswith("locked"):
            cur["locked"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    return out


def busy_dirs() -> Optional[list[str]]:
    """The cwd of every live process, or None when that cannot be known
    (no /proc) — the caller then keeps every tree."""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    me = os.getpid()
    cwds: list[str] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            cwds.append(os.readlink(entry / "cwd"))
        except OSError:
            continue
    return cwds


def _inside(path: Path, cwds: Iterable[str]) -> list[str]:
    root = str(path.resolve())
    return [c for c in cwds if c == root or c.startswith(root + os.sep)]


_REFLOG_LINE = re.compile(r"^[0-9a-f]+ [0-9a-f]+ .*> (\d+) [+-]\d{4}\t(.*)$")


def _reflog(repo_main: Path, branch: str) -> list[tuple[float, str]]:
    """(unix time, subject) of every reflog entry of ``branch``, newest first.

    Read from ``.git/logs/refs/heads/<branch>`` directly, not via ``git log -g``:
    the health detector reads every tree's reflog on each poll, and one file
    read beats one subprocess per tree. Missing file -> [] (caller keeps)."""
    try:
        text = (repo_main / ".git" / "logs" / "refs" / "heads" / branch).read_text(
            errors="replace")
    except OSError:
        return []
    out = [(float(m.group(1)), m.group(2)) for m in map(_REFLOG_LINE.match, text.splitlines()) if m]
    return out[::-1]


def own_commits(reflog: list[tuple[float, str]], tip: str,
                first_parent: Optional[set[str]]) -> Optional[bool]:
    """Whether the branch ever got a commit of its own; None when unknowable.

    A reflog that reaches back to its creation is complete, so it answers
    directly. Without one (expired, or the ref came from elsewhere), a tip OFF
    main's first-parent line can only be a commit made on a side branch; a tip
    ON it is either never-committed or fast-forward-merged — indistinguishable,
    so None and the tree stays."""
    if reflog and reflog[-1][1].startswith(_CREATED):
        return any(_OWN_COMMIT.search(subject) for _, subject in reflog)
    if first_parent is not None and tip not in first_parent:
        return True
    return None


def judge(wt: dict, *, repo_main: Path, base: str, cwds: Optional[list[str]],
          first_parent: Optional[set[str]] = None, now: Optional[float] = None,
          grace: Optional[float] = None) -> Verdict:
    path, branch = wt["path"], wt["branch"]
    v = lambda remove, reason, **kw: Verdict(path, branch, remove, reason, **kw)  # noqa: E731
    if path.resolve() == repo_main:
        return v(False, "main worktree")
    if wt["prunable"] or not path.is_dir():
        return v(False, "directory missing — run `git worktree prune` for the stale record")
    if wt["detached"] or not branch:
        return v(False, "detached HEAD — no branch to retire")
    if wt["locked"]:
        return v(False, "locked")
    if branch == base:
        return v(False, f"checks out {base} itself")
    if _git(path, "merge-base", "--is-ancestor", "HEAD", base, check=False).returncode != 0:
        ahead = _git(path, "rev-list", "--count", f"{base}..HEAD", check=False).stdout.strip()
        return v(False, f"not merged — {ahead or '?'} commit(s) not in {base}")
    v = lambda remove, reason, **kw: Verdict(path, branch, remove, reason, merged=True, **kw)  # noqa: E731
    reflog = _reflog(repo_main, branch)
    tip = _git(path, "rev-parse", "HEAD", check=False).stdout.strip()
    worked = own_commits(reflog, tip, first_parent)
    if worked is None:
        return v(False, "cannot tell merged from never committed (no reflog back to creation)")
    if not worked:
        return v(False, "never committed — no commit of its own yet, so nothing was merged")
    status = _git(path, "status", "--porcelain", check=False)
    if status.returncode != 0:
        return v(False, "git status failed", error=status.stderr.strip())
    dirt = status.stdout.splitlines()
    if dirt:
        return v(False, f"merged but {len(dirt)} uncommitted change(s)", detail=dirt[:20])
    grace = GRACE_SECONDS if grace is None else grace
    born = reflog[-1][0] if reflog else None
    age = (now if now is not None else time.time()) - born if born is not None else None
    if age is not None and age < grace:
        return v(False, f"created {int(age // 60)} min ago — inside the {int(grace // 60)}-min grace period")
    if cwds is None:
        return v(False, "cannot tell whether a process uses it (no /proc)")
    users = _inside(path, cwds)
    if users:
        return v(False, f"in use — {len(users)} process(es) have their cwd inside it")
    return v(True, f"merged into {base} with its own commits, clean, idle, "
                   f"{'age unknown' if age is None else f'{int(age // 3600)} h old'}")


#: A never-committed tree is kept forever by ``judge`` — so it must be SEEN:
#: the health detector reports one idle longer than this.
ABANDONED_AFTER_DAYS = 3


def abandoned(repo: Path, *, now: Optional[float] = None,
              days: Optional[float] = None) -> list[dict]:
    """Never-committed worktrees nobody has touched for ``days``.

    Idle = since the LATEST of: branch creation, and the mtime of any
    uncommitted path in the tree (an agent editing without committing is not
    idle). The index's mtime is no signal — every ``git status`` rewrites it.
    Cheap on purpose (health polls it): the reflog is a file read, and
    ``git status`` runs only for trees already older than the threshold."""
    repo_main = main_root(repo)
    now = time.time() if now is None else now
    limit = (ABANDONED_AFTER_DAYS if days is None else days) * 86400
    out: list[dict] = []
    for wt in worktrees(repo_main):
        path, branch = wt["path"], wt["branch"]
        if path.resolve() == repo_main or not branch or wt["prunable"] or not path.is_dir():
            continue
        reflog = _reflog(repo_main, branch)
        if not reflog or not reflog[-1][1].startswith(_CREATED):
            continue                                    # unknowable — not claimed
        if any(_OWN_COMMIT.search(subject) for _, subject in reflog):
            continue
        last = reflog[-1][0]
        if now - last < limit:
            continue
        dirt = _git(path, "status", "--porcelain", check=False).stdout.splitlines()
        for line in dirt:
            target = path / line[3:].split(" -> ")[-1].strip('"')
            with contextlib.suppress(OSError):
                last = max(last, target.lstat().st_mtime)
        if now - last < limit:
            continue
        out.append({"path": str(path), "branch": branch, "locked": wt["locked"],
                    "idle_days": int((now - last) // 86400), "uncommitted": len(dirt)})
    return out


def matches(wt: dict, target: str) -> bool:
    """Does *target* name worktree *wt* — its directory name, its branch
    (``feat/x``) or its path (absolute, or relative to the cwd)?"""
    t = target.rstrip("/")
    if t and (t == wt["path"].name or t == wt["branch"]):
        return True
    try:
        return Path(t).expanduser().resolve() == wt["path"].resolve()
    except OSError:
        return False


def unknown_targets(repo: Path, targets: Iterable[str]) -> list[str]:
    """The targets that name no worktree of *repo*."""
    wts = worktrees(main_root(repo))
    return [t for t in targets if not any(matches(wt, t) for wt in wts)]


def plan(repo: Path, *, only: Optional[Iterable[str]] = None) -> list[Verdict]:
    """Judge every worktree of *repo*, or only those *only* names."""
    repo_main = main_root(repo)
    base = base_branch(repo_main)
    if base is None:
        return []
    cwds = busy_dirs()
    fp = _git(repo_main, "rev-list", "--first-parent", base, check=False)
    first_parent = set(fp.stdout.split()) if fp.returncode == 0 else None
    wts = worktrees(repo_main)
    if only is not None:
        targets = list(only)
        wts = [wt for wt in wts if any(matches(wt, t) for t in targets)]
    return [judge(wt, repo_main=repo_main, base=base, cwds=cwds, first_parent=first_parent)
            for wt in wts]


def prune(repo: Path, *, dry_run: bool = False, keep_branch: bool = False,
          only: Optional[Iterable[str]] = None) -> list[Verdict]:
    """Remove every worktree ``judge`` clears — or, with *only*, every NAMED
    one it clears; return every verdict."""
    repo_main = main_root(repo)
    verdicts = plan(repo_main, only=only)
    for v in verdicts:
        if not v.remove or dry_run:
            continue
        r = _git(repo_main, "worktree", "remove", str(v.path), check=False)
        if r.returncode != 0:
            v.error = r.stderr.strip() or "git worktree remove failed"
            continue
        v.removed = True
        log.info("worktree pruned: %s (%s) — %s", v.path, v.branch, v.reason)
        if keep_branch or not v.branch:
            continue
        b = _git(repo_main, "branch", "-d", v.branch, check=False)
        if b.returncode == 0:
            v.branch_deleted = True
        else:
            v.error = f"tree removed, branch kept: {b.stderr.strip()}"
    return verdicts


def daemon_sweep() -> None:
    """Daemon handler (task ``worktree-prune``): okuro's own repo."""
    from okuro.system.serving import source_checkout

    repo = source_checkout()
    if not (repo / ".git").exists():
        log.info("worktree-prune: %s is not a git checkout — nothing to do", repo)
        return
    verdicts = prune(repo)
    removed = [v for v in verdicts if v.removed]
    failed = [v for v in verdicts if v.error]
    log.info("worktree-prune: removed %d, kept %d, errors %d", len(removed),
             len(verdicts) - len(removed), len(failed))
    for v in failed:
        log.warning("worktree-prune: %s — %s", v.path, v.error)


__all__ = ["Verdict", "abandoned", "busy_dirs", "daemon_sweep", "judge", "matches", "own_commits", "plan",
           "prune", "unknown_targets", "worktrees"]
