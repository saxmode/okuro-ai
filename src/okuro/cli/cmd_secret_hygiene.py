# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `okuro secret audit | migrate-configs | restore-config` — find and
#   remove plaintext secret values outside the keyring. Output: paths, key
#   paths, line numbers and keyring NAMES only.
# index: attach | audit | migrate_configs | restore_config
# AGENT_HEADER_END -->
"""Secret hygiene rule 1 on the command line (attached to ``okuro secret``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click


def _echo_findings(findings) -> None:
    for f in findings:
        click.echo("  " + f.line())


def attach(group: click.Group) -> None:
    group.add_command(audit)
    group.add_command(migrate_configs)
    group.add_command(restore_config)


@click.command("audit")
@click.argument("paths", nargs=-1, type=click.Path(path_type=Path))
@click.option("--configs", is_flag=True, help="The client configs okuro knows (default with no paths).")
@click.option("--repos", "repo_root", type=click.Path(path_type=Path), default=None,
              help="Scan the TRACKED files of every git repo under this root.")
@click.option("--depth", default=4, show_default=True, help="Repo search depth under --repos.")
@click.option("--json", "as_json", is_flag=True)
def audit(paths, configs, repo_root, depth, as_json):
    """Find secret values outside the keyring — names and places only.

    \b
    okuro secret audit                      client configs
    okuro secret audit --repos ~            every repo under $HOME
    okuro secret audit FILE [FILE...]       structured configs or text files
    """
    from okuro.keyring.config_migrate import default_targets
    from okuro.keyring.leak_scan import ValueSet, iter_git_repos, scan_config, scan_repo

    values = ValueSet.from_keyring()
    report: dict = {"secrets": values.size, "configs": {}, "repos": {}}
    targets = list(paths)
    if configs or (not paths and repo_root is None):
        targets += default_targets()
    for p in targets:
        if p.exists():
            report["configs"][str(p)] = [f.as_dict() for f in scan_config(p, values)]
    if repo_root is not None:
        for repo in iter_git_repos(repo_root.expanduser(), depth):
            found = scan_repo(repo, values)
            if found:
                report["repos"][str(repo)] = [f.as_dict() for f in found]
    if as_json:
        click.echo(json.dumps(report, indent=2))
    else:
        click.echo(f"keyring secret values compared: {report['secrets']}")
        for path, items in report["configs"].items():
            click.echo(f"[{len(items)}] {path}")
            for it in items:
                click.echo(f"    {it['where']} | {','.join(it['names']) or '-'} | {','.join(it['kinds']) or '-'}")
        for repo, items in report["repos"].items():
            click.echo(f"[{len(items)}] repo {repo}")
            for it in items:
                click.echo(f"    {it['path']}:{it['where']} | {','.join(it['names']) or '-'} | {','.join(it['kinds']) or '-'}")
    total = sum(len(v) for v in report["configs"].values()) + sum(len(v) for v in report["repos"].values())
    sys.exit(1 if total else 0)


@click.command("migrate-configs")
@click.argument("paths", nargs=-1, type=click.Path(path_type=Path))
@click.option("--apply", is_flag=True, help="Write the changes (default: show the plan).")
@click.option("--json", "as_json", is_flag=True)
def migrate_configs(paths, apply, as_json):
    """Replace plaintext secrets in client configs with keyring NAMES.

    Each file is first copied ENCRYPTED with the vault's key to
    ~/.okuro/keyring-config-backups/ (0600, verified). MCP servers then start
    through `okuro secret run VAR=<name>`; allow-rules that embed a literal
    value are removed; values not yet in the keyring are stored under new
    names. Nothing is printed but names and key paths.
    """
    from okuro.keyring.config_migrate import default_targets, migrate

    plans = migrate(list(paths) or default_targets(), apply=apply)
    if as_json:
        click.echo(json.dumps([p.as_dict() for p in plans], indent=2))
        return
    for p in plans:
        if p.error == "absent":
            continue
        state = "applied" if p.applied else ("clean" if not p.before else "plan")
        click.echo(f"[{state}] {p.path}  before={p.before} after={p.after}")
        for c in p.changes:
            click.echo(f"    {c.action:<11} {c.where}  {', '.join(c.names)}")
        if p.new_keys:
            click.echo(f"    new keyring names: {', '.join(p.new_keys)}")
        if p.unresolved:
            click.echo(f"    UNRESOLVED: {', '.join(p.unresolved)}")
        if p.backup:
            click.echo(f"    encrypted backup: {p.backup}")
        if p.error:
            click.echo(f"    ERROR: {p.error}")


@click.command("restore-config")
@click.argument("backup", type=click.Path(exists=True, path_type=Path))
@click.argument("dest", type=click.Path(path_type=Path))
def restore_config(backup, dest):
    """Decrypt an encrypted config backup back over DEST (human use)."""
    from okuro.keyring.agent_guard import refuse_in_agent_session
    from okuro.keyring.config_migrate import restore_backup
    from okuro.keyring.storage import KeyringStorage

    refuse_in_agent_session("okuro secret restore-config")
    restore_backup(backup, dest, KeyringStorage())
    click.echo(f"restored {dest}")
