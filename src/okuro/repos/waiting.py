# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The waiting-to-merge list — every branch with work main does not
#          have, its age, and the one decision it needs. Read from git only.
# index:
#   class Waiting
#   def waiting   (every unmerged branch with commits of its own -> rows, oldest first)
#   def record    (write the one decision a branch waits on: branch.<b>.description)
#   def as_json
# AGENT_HEADER_END -->
"""Finished work parked on a branch (class B8: todos a593e097, 2169596a, a10ade58).

WHY. Branches waited on a review or a go with no list that showed them, and
rotted as main moved: on 2026-11-28 okuro's repo held 52 unmerged branches, the
oldest from June, and three todos each tracked one by hand — one of them for a
branch that had been merged weeks before.

EVERY FIELD IS A GIT FACT, never a guess:

=================  ========================================================
field              read from
=================  ========================================================
ahead / behind     ``git rev-list --left-right --count base...branch``
age_days           the tip's committer date
in_base_by_patch   ``git cherry base branch``: commits whose patch main already
                   has (a cherry-pick or a rebase onto main)
merge              ``git merge-tree --write-tree`` against base: clean or conflicts
worktree           ``git worktree list``
decision           ``branch.<name>.description`` (git's own branch note), written
                   by :func:`record` / ``okuro wt waiting --note``; with none
                   recorded, derived from the facts above and marked so
=================  ========================================================

A branch with no commit of its own (created, never committed on) is not
waiting on anything and is not listed. Nothing here merges, rebases or deletes.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from okuro.repos.worktree_prune import base_branch, worktrees


@dataclass(frozen=True)
class Waiting:
    branch: str
    age_days: int
    ahead: int
    behind: int
    in_base_by_patch: int
    merge: str                 # "clean" | "conflicts" | "unknown"
    worktree: Optional[Path]
    decision: str
    decision_source: str       # "recorded" | "derived"
    tip: str
    subject: str


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=check)


def _merge_state(repo: Path, base: str, branch: str) -> str:
    """clean / conflicts, by a merge git runs in memory (nothing is checked out).

    ``--quiet`` writes no objects, but git 2.53 SEGFAULTS in it on some branch
    pairs (measured 2026-11-28 on okuro's feat/d2f-int: rc 139; the same pair
    without --quiet: rc 0). Then the merge is retried without it — that run
    leaves unreferenced tree objects, which ``git gc`` drops."""
    for flags in (("--quiet",), ("--no-messages",)):
        r = _git(repo, "merge-tree", "--write-tree", *flags, base, branch, check=False)
        if r.returncode in (0, 1):
            return "clean" if r.returncode == 0 else "conflicts"
    return "unknown"


def _derived(ahead: int, in_base: int, merge: str) -> str:
    if in_base >= ahead:
        return "close: every commit is already in main by patch"
    if merge == "conflicts":
        return "rebase onto main (conflicts), then merge — or close"
    if merge == "clean":
        return "merge (clean against main) — or close"
    return "check by hand: git could not test the merge"


def _description(repo: Path, branch: str) -> str:
    r = _git(repo, "config", "--get", f"branch.{branch}.description", check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def waiting(repo: Path, *, base: Optional[str] = None,
            now: Optional[float] = None) -> list[Waiting]:
    """Every local branch carrying commits ``base`` does not have, oldest first."""
    base = base or base_branch(repo) or "main"
    now = time.time() if now is None else now
    trees = {w["branch"]: w["path"].resolve() for w in worktrees(repo) if w.get("branch")}
    refs = _git(repo, "for-each-ref", "--format=%(refname:short)\t%(committerdate:unix)\t"
                "%(objectname:short)\t%(subject)", "refs/heads/").stdout.splitlines()
    out: list[Waiting] = []
    for line in refs:
        name, when, tip, subject = (line.split("\t", 3) + ["", "", ""])[:4]
        if name == base:
            continue
        counts = _git(repo, "rev-list", "--left-right", "--count", f"{base}...{name}").stdout.split()
        behind, ahead = int(counts[0]), int(counts[1])
        if ahead == 0:
            continue                      # merged, or never committed on
        cherry = _git(repo, "cherry", base, name).stdout.splitlines()
        in_base = sum(1 for c in cherry if c.startswith("-"))
        merge = _merge_state(repo, base, name)
        note = _description(repo, name)
        out.append(Waiting(
            branch=name,
            age_days=max(0, int((now - int(when or now)) // 86400)),
            ahead=ahead, behind=behind, in_base_by_patch=in_base, merge=merge,
            worktree=trees.get(name),
            decision=note or _derived(ahead, in_base, merge),
            decision_source="recorded" if note else "derived",
            tip=tip, subject=subject,
        ))
    out.sort(key=lambda w: (-w.age_days, w.branch))
    return out


def record(repo: Path, branch: str, decision: str) -> None:
    """Write the one decision ``branch`` waits on, in git's own branch note."""
    if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}",
            check=False).returncode != 0:
        raise ValueError(f"no local branch {branch!r}")
    _git(repo, "config", f"branch.{branch}.description", decision.strip())


def as_json(rows: list[Waiting]) -> str:
    return json.dumps([{**asdict(w), "worktree": str(w.worktree) if w.worktree else None}
                       for w in rows], indent=2)


__all__ = ["Waiting", "as_json", "record", "waiting"]
