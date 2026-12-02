# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Which services a deploy must restart — decided per unit against the commit that unit RUNS (its serving tree), never against the merge's ORIG_HEAD; okuro-daemon is left running when every change since its commit is frontend source it never reads.
# index: NOT_READ_BY | def running_sha | def changed_since | def decide | def main (CLI for the deploy hook: exit 0 restart, 1 unchanged)
# AGENT_HEADER_END -->
"""Restart only the services whose code changed.

WHY. Every deploy restarted okuro-daemon and okuro-orchestrator, whatever the
change. 97 of the 473 deploy-triggering main commits since 2026-11-01 changed
nothing under src/okuro but the frontend sources — none of which the daemon
can read: the wheel ships without ``src/okuro/web/frontend`` (pyproject), and
the built SPA is served by okuro-orchestrator alone. Each of those restarts
cut the daemon's MCP sessions and calls for nothing.

AGAINST WHAT IT RUNS, NOT AGAINST ORIG_HEAD. A merge's own diff is the wrong
base: a merge deployed with OKURO_SKIP_DEPLOY, or one a newer deploy
coalesced (okuro.system.deploy_queue), changed code the next deploy's own
diff does not show. So the base is the commit of the serving tree the unit
STARTED on (okuro.system.serving.unit_tree). Unknown base, unknown diff, a
unit not running from a tree: restart, as before.

WHY ONLY THE FRONTEND RULE. Under serving trees a unit left running keeps its
WHOLE old tree — a module it imports later comes from that tree too. So
"none of the changed files is loaded yet" would leave a later lazy import on
old code; only paths the unit can never read are safe to skip. For the
daemon that set is the frontend source. okuro-orchestrator serves the SPA and
is always restarted when anything changed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

#: Repo-relative path prefixes a unit never reads at runtime.
NOT_READ_BY: dict[str, tuple[str, ...]] = {
    "okuro-daemon": ("src/okuro/web/frontend/",),
}


def running_sha(unit: str) -> Optional[str]:
    """Full sha of the serving tree ``unit`` started on, or None."""
    from okuro.system import serving

    tree = serving.unit_tree(unit)
    if tree is None:
        return None
    mark = serving._marker(Path(tree))
    sha = (mark or {}).get("sha")
    return str(sha) if sha else None


def changed_since(source: Path, base: str, head: str) -> Optional[list[str]]:
    """``git diff --name-only base head`` in the checkout, or None."""
    try:
        r = subprocess.run(["git", "-C", str(source), "diff", "--name-only", base, head],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]


def decide(unit: str, new_sha: str, *, runs: Optional[str],
           changed: Optional[Iterable[str]]) -> tuple[bool, str]:
    """``(restart?, why)`` for moving ``unit`` from ``runs`` to ``new_sha``."""
    if not runs:
        return True, f"{unit}: the commit it runs is unknown — restarting"
    if runs == new_sha:
        return False, f"{unit}: already runs {new_sha[:9]} — not restarted"
    if changed is None:
        return True, f"{unit}: diff {runs[:9]}..{new_sha[:9]} unreadable — restarting"
    changed = list(changed)
    skip = NOT_READ_BY.get(unit, ())
    read = [c for c in changed if not c.startswith(skip)] if skip else changed
    if read:
        return True, f"{unit}: {len(read)} of {len(changed)} changed file(s) since {runs[:9]} are code it runs (first: {read[0]})"
    return False, (f"{unit}: unchanged — all {len(changed)} file(s) changed since {runs[:9]} "
                   f"are frontend source it never reads; not restarted")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m okuro.system.restart_reach")
    ap.add_argument("unit")
    ap.add_argument("--new", required=True, help="full sha the deploy puts live")
    ap.add_argument("--source", required=True, help="the install's git checkout")
    args = ap.parse_args(argv)
    runs = running_sha(args.unit)
    changed = changed_since(Path(args.source), runs, args.new) if runs else None
    need, why = decide(args.unit, args.new, runs=runs, changed=changed)
    print(why)
    return 0 if need else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
