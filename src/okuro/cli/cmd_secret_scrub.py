# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro secret scrub — CLI for okuro.keyring.scrub: redact secret
#   values already stored in okuro's stores and Claude CLI files; rotation list.
# index: imports | def scrub | def _print
# AGENT_HEADER_END -->
"""okuro secret scrub — dry-run by default; prints counts and key NAMES only."""

from __future__ import annotations

import json
from pathlib import Path

import click

from .output import console


@click.command("scrub")
@click.option("--dry-run/--apply", "dry_run", default=True,
              help="Dry-run (default) reports what would change; --apply rewrites.")
@click.option("--okuro/--no-okuro", "okuro_stores", default=True,
              help="okuro.db transcript tables + okuro's transcript/log files.")
@click.option("--claude-projects", is_flag=True,
              help="Also Claude CLI's session files under ~/.claude/projects.")
@click.option("--claude-root", type=click.Path(path_type=Path), default=None,
              help="Override the Claude projects root (default ~/.claude/projects).")
@click.option("--min-age-min", type=float, default=30.0, show_default=True,
              help="Skip files modified more recently (an active session may append).")
@click.option("--residue/--no-residue", default=True,
              help="Also count values in every other okuro.db table and okuro file (read-only).")
@click.option("--db", "db_path", type=click.Path(path_type=Path), default=None,
              help="Scrub a COPY of okuro.db (e.g. a backup) in place instead of the live "
                   "store. Only its tables — no okuro files. Dry-run first.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable report.")
def scrub(dry_run, okuro_stores, claude_projects, claude_root, min_age_min, residue, db_path,
          as_json):
    """Redact stored secret values as [secret:<name>] and list keys to rotate.

    Never prints a value, a prefix, a length or a hash. Never deletes a row
    or a file, never makes a backup copy. Run dry-run, then --apply, then
    dry-run again: every store must report 0.
    """
    from okuro.keyring.scrub import open_db_copy, run

    db = None
    if db_path is not None:
        try:
            db = open_db_copy(db_path)
        except FileNotFoundError as exc:
            raise click.ClickException(str(exc))
    report = run(
        db=db,
        files=db is None,
        okuro_stores=okuro_stores,
        claude_projects=claude_projects,
        claude_root=claude_root,
        apply=not dry_run,
        min_age_s=min_age_min * 60,
        residue=residue,
    )
    if as_json:
        click.echo(json.dumps(report.as_dict(), indent=2))
        return
    _print(report)


def _print(report) -> None:
    mode = "APPLY" if report.applied else "dry-run"
    console.print(f"[bold]okuro secret scrub — {mode}[/bold] · {report.secrets} key names known")
    console.print()
    console.print(f"{'store':24} {'scanned':>9} {'hits':>6} {'sessions':>9} {'changed':>8} {'after':>6} {'skipped':>8}")
    for name, c in report.stores.items():
        after = "-" if c.after is None else str(c.after)
        console.print(
            f"{name:24} {c.scanned:>9} {c.hit_units:>6} {len(c.groups):>9} "
            f"{c.changed:>8} {after:>6} {len(c.skipped):>8}"
        )
    skipped = [s for c in report.stores.values() for s in c.skipped]
    if skipped:
        console.print("\n[bold]skipped (modified in the active window — rerun later)[/bold]")
        for s in skipped:
            console.print(f"  {s}")
    errors = [e for c in report.stores.values() for e in c.errors]
    if errors:
        console.print("\n[bold]errors[/bold]")
        for e in errors:
            console.print(f"  {e}")
    if report.residue:
        console.print("\n[bold]residue — not a transcript store, counted only[/bold]")
        for loc, n in sorted(report.residue.items()):
            console.print(f"  {n:>5}  {loc}")
    rot = report.rotation()
    if rot:
        console.print("\n[bold]rotation list[/bold]")
        console.print(f"{'name':40} {'sessions':>8} {'cloud':>8} {'last seen':>17}  stores")
        for r in rot:
            console.print(
                f"{r['name']:40} {r['sessions']:>8} {r['reached_cloud']:>8} "
                f"{(r['last_seen'] or '-'):>17}  {', '.join(r['stores'])}"
            )
    for n in report.notes:
        console.print(f"note: {n}")


def attach_scrub(cli: click.Group) -> None:
    """Hang ``scrub`` under ``okuro secret``.

    The ``secret`` group itself lives in cmd_secret.py (``okuro secret run``,
    branch feat/secret-refs). This joins it when it is registered and stands
    the group up on its own when it is not, so either branch works alone and
    the two merge without touching the same lines.
    """
    group = cli.commands.get("secret")
    if not isinstance(group, click.Group):
        group = click.Group("secret", help="Secrets by name — run, scrub.")
        cli.add_command(group)
    group.add_command(scrub)
