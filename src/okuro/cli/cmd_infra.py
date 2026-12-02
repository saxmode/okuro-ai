# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro infra — the infrastructure map on the command line (okuro-produce
#          architecture v2 P1b): map (GPUs, the current image of every install per
#          arch with its doors, the model store by kind), provides (what has a
#          node class / loader option / CLI), snapshot (one image row in full).
#          The same answers the infra_* MCP tools give (inference/infra_map).
# index: def infra (group) | infra_map | infra_provides | infra_snapshot
# AGENT_HEADER_END -->
"""okuro infra — what is installed and ready on this machine."""

import json
import sys

import click


@click.group()
def infra():
    """The installation map: GPUs, runtime images and what they provide."""


@infra.command("map")
@click.option("--family", help="Only images of this family (comfyui).")
@click.option("--arch", help="Only this GPU arch (ada, bw, sm_<NN>).")
@click.option("--json", "as_json", is_flag=True, help="The map as data.")
def infra_map(family, arch, as_json):
    """The map: GPUs, the current image of every install, the model store."""
    from okuro.inference import infra_map as M

    data = M.map_data(family=family, arch=arch)
    click.echo(json.dumps(data, indent=2, default=str) if as_json else M.render_map(data))


@infra.command("provides")
@click.argument("need", nargs=-1, required=True)
@click.option("--family", help="Only images of this family.")
@click.option("--json", "as_json", is_flag=True)
def infra_provides(need, family, as_json):
    """Which current images provide NEED: a node class, 'Class input [value]', a CLI.

    Exit 0 FOUND (a runtime's own report) · 3 UNVERIFIED (only a code read or a
    file on disk; nothing ran) · 1 not here / not seen · 2 refused."""
    from okuro.inference import infra_map as M

    try:
        res = M.provides(" ".join(need), family=family)
    except M.InfraMapError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    click.echo(json.dumps(res, indent=2, default=str) if as_json else M.render_provides(res))
    if res["verdict"] == "unverified":
        sys.exit(3)
    if not res["found"]:
        sys.exit(1)


@infra.command("snapshot")
@click.argument("digest")
@click.option("--classes", is_flag=True, help="Every node class and every choice.")
@click.option("--filter", "text", help="Only classes / choices whose name contains this.")
@click.option("--json", "as_json", is_flag=True)
def infra_snapshot(digest, classes, text, as_json):
    """One image row in full, by its digest (a unique prefix works)."""
    from okuro.inference import infra_map as M

    try:
        view = M.snapshot_view(digest, classes=classes, filter=text)
    except M.InfraMapError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    click.echo(json.dumps(view, indent=2, default=str) if as_json else M.render_snapshot(view))
