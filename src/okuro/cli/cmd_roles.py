# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro roles — role framework.
# index: imports | def roles | def roles_list | def roles_match | def roles_get
# AGENT_HEADER_END -->
"""okuro roles — role framework."""

import click

from okuro.roles.structure_cli import structure

from .output import console, data_table


@click.group()
def roles():
    """Browse and match expert roles."""


# The structural update pipeline, mounted as `okuro roles structure …`.
# It lives in the roles package rather than here because its commands are
# thin wrappers over `roles.structural_update`, and a flow node's prompt
# names the argv — so the group has to be importable and testable without
# going through the CLI's own module.
roles.add_command(structure)


@roles.command("list")
@click.option("--domain", default=None, help="Filter by domain.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def roles_list(domain, as_json):
    """List available roles."""
    from okuro.roles import list_roles

    result = list_roles(domain=domain)

    if as_json:
        import json
        console.print(json.dumps(result, indent=2, default=str))
        return

    if not result:
        console.print("[dim]No roles found[/dim]")
        return

    rows = []
    for r in result:
        rows.append([
            r.get("id", "?"),
            r.get("name", "?"),
            r.get("domain", "?"),
        ])
    table = data_table(["ID", "NAME", "DOMAIN"], rows)
    console.print(table)


@roles.command("match")
@click.argument("task")
@click.option("--top", default=3, help="Number of matches to show.")
def roles_match(task, top):
    """Find best role for a task."""
    from okuro.roles.resolver import match_roles

    matches = match_roles(task, top_k=top)
    if not matches:
        console.print("[dim]No matching roles[/dim]")
        return

    rows = []
    for m in matches:
        rows.append([
            m.get("id", "?"),
            m.get("domain", "?"),
            f"{m.get('similarity', 0):.2f}",
            m.get("match_type", "?"),
        ])
    table = data_table(["ID", "DOMAIN", "SIMILARITY", "TYPE"], rows)
    console.print(table)


@roles.command("get")
@click.argument("role_id")
def roles_get(role_id):
    """Show full role definition."""
    from okuro.roles import get_role

    role = get_role(role_id)
    if not role:
        console.print(f"[red]Role not found: {role_id}[/red]")
        raise SystemExit(1)

    import json
    console.print(json.dumps(role, indent=2, default=str))


# ── role releases: text is private until the owner releases it ──────────
# Owner rule 2026-11-03 (okuro.roles.release). There is deliberately NO
# release verb here: the release is the owner's tap on WORK · Agents. These
# commands only read, ask, and record what the public repo already ships.


@roles.group("release")
def release_group():
    """Role text waiting for the owner's release to public."""


@release_group.command("status")
def release_status():
    """List the role texts waiting for the owner's release."""
    from okuro.roles import release

    rows = release.pending()
    if not rows:
        console.print("Nothing waits for a release.")
        return
    for r in rows:
        kind = "new role" if r["new_role"] else "changed text"
        words = f" · private words: {', '.join(r['private_words'])}" if r["private_words"] else ""
        console.print(f"{r['role_id']}  ({kind}) — asked by {r['requested_by']}{words}")
    console.print("The owner releases or keeps them private on WORK · Agents.")


@release_group.command("check")
@click.option("--tree", "tree", default=".", type=click.Path(exists=True, file_okay=False),
              help="A checkout whose migrations to check (default: here).")
def release_check(tree):
    """Check every role text a tree ships; file a request for each unreleased one."""
    from pathlib import Path

    from okuro.roles import release

    findings = release.gate_findings(Path(tree))
    if not findings:
        console.print("Every role text this tree ships is released.")
        return
    for rid, why in findings:
        console.print(f"{rid}: {why}")
    raise SystemExit(1)


@release_group.command("baseline")
@click.option("--public-repo", required=True, type=click.Path(exists=True, file_okay=False),
              help="A clone of the public release repo.")
@click.option("--ref", default="origin/main", show_default=True)
def release_baseline(public_repo, ref):
    """Record the role text the public repo ALREADY ships as released.

    Reads only the given ref of a clone of the public release repo, so it can
    never release text that is not public yet.
    """
    from pathlib import Path

    from okuro.roles import release

    try:
        res = release.baseline_from_public(Path(public_repo), ref=ref)
    except release.ReleaseRefused as exc:
        console.print(f"[red]{exc}[/red]")
        raise SystemExit(1)
    console.print(f"Public repo at {res['commit']} ships {res['public_roles']} roles; "
                  f"recorded {res['recorded']} as released.")
