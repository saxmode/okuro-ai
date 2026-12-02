# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro tests — which okuro test runs hold or wait for the host-wide
#   heavy / browser slot, and which tests a change affects.
# index: tests | status | affected
# AGENT_HEADER_END -->
"""``okuro tests`` — the test governor's view (okuro.system.suite_governor).

``status`` shows every run that holds or waits for a slot, across all
worktrees and sessions of this user. ``affected`` prints what
``pytest --affected`` would run, without running it.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from .output import console


@click.group()
def tests():
    """okuro test runs: who holds the host-wide slots, what a change affects."""


@tests.command("status")
@click.option("--json", "as_json", is_flag=True, help="machine-readable state")
def status(as_json: bool):
    """Active and queued okuro test runs (heavy + browser slots)."""
    from okuro.system import suite_governor as G

    pol = G.policy()
    if as_json:
        click.echo(json.dumps(G.snapshot(pol), indent=1))
        return
    if not pol.enabled:
        console.print("  governor OFF (OKURO_TEST_GOVERNOR=off in this shell)")
    for line in G.status_lines(pol):
        console.print(f"  {line}", markup=False, highlight=False)
    console.print(f"  policy: max {pol.max_workers} worker(s) · heavy = 2+ workers or "
                  f"{pol.heavy_files}+ files · queue wait {pol.queue_wait_s}s · "
                  f"{'FULL SPEED' if pol.full_speed else 'nice 19 / idle IO'}",
                  markup=False, highlight=False)


@tests.command("affected")
@click.option("--base", default=None, help="git ref to compare against (default: merge base with main)")
@click.option("--repo", type=click.Path(file_okay=False, path_type=Path), default=Path("."),
              help="checkout to inspect (default: current directory)")
def affected(base: str | None, repo: Path):
    """The test files `pytest --affected` would run for this checkout."""
    import subprocess

    from okuro.system import affected_tests as A

    root = Path(subprocess.run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, check=True).stdout.strip())
    base = base or A.merge_base(root, "main")
    changed = A.changed_since(root, base)
    sel = A.select(root, changed)
    console.print(f"  {len(changed)} changed file(s) since {base[:12]} -> "
                  f"{len(sel.tests)} test file(s)", markup=False, highlight=False)
    for t in sel.tests:
        console.print(f"    {t}  ({'; '.join(sel.why[t])})", markup=False, highlight=False)
    if sel.wide:
        console.print(f"  WIDE (whole suite): {', '.join(sel.wide)}", markup=False, highlight=False)
    if sel.unmatched:
        console.print(f"  no test names: {', '.join(sel.unmatched)}", markup=False, highlight=False)
