# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro cell — the onboarding workshop from the owner's shell: the
#          one-time network walls (root), their status, the arch base build,
#          and a build cell's life cycle (create / exec / put / get / steps /
#          freeze / test / ls / rm). The agent never runs this: it reaches a
#          cell only through okuro's MCP tools (P3b); this is the owner's and
#          the lead's handle on the same okuro.inference.cell API.
# index:
#   group cell
#   setup_network (root) · walls · build
#   create · exec_cmd · put · get · steps · freeze · test · ls · rm
# AGENT_HEADER_END -->
"""okuro cell — the onboarding workshop (build cells, their walls, the arch bases)."""

import json
import subprocess
import sys

import click


def _out(data) -> None:
    click.echo(json.dumps(data, indent=2, default=str))


def _cell(task: str):
    from okuro.inference.cell import Cell

    return Cell(task)


def _fail(exc: Exception) -> None:
    click.echo(f"okuro cell: {exc}", err=True)
    sys.exit(1)


@click.group()
def cell():
    """The onboarding workshop: build cells, their network walls, the arch bases."""


@cell.command("setup-network")
@click.option("--dry-run", is_flag=True, help="Print every step; change nothing (no root needed).")
def setup_network(dry_run):
    """ONE-TIME, ROOT: create okuro-build (internet, no LAN, no host) and
    okuro-run (internal), write the root-owned rules files + check script to
    /etc/okuro and enable okuro-cell-net.timer (checks every 30 s, re-applies
    on drift). No okuro code ever runs as root at boot.

    \b
      okuro cell setup-network --dry-run       (no root: every file and step printed)
      sudo python3 -I <checkout>/src/okuro/inference/cell_net.py setup
    (a plain script under sudo: root loads no okuro package)"""
    if not dry_run:
        from okuro.inference.cell_net import __file__ as net_py

        click.echo(f"run it as root: sudo python3 -I {net_py} setup", err=True)
        sys.exit(1)
    from okuro.inference.cell_net import setup_network as setup

    sys.exit(setup(dry_run=True, say=click.echo))


@cell.command("walls")
@click.option("--image", default=None,
              help="Image the measurement container runs (default: the ada base).")
def walls(image):
    """Are the walls in place? Networks as specified, the check timer active,
    its status fresh, AND a live measurement: a container on okuro-build must
    time out on every host address and the LAN gateway. No root."""
    from okuro.inference.cell import base_build_argv
    from okuro.inference.cell_net import walls_ready

    image = image or base_build_argv("comfyui", "ada")[1]
    ok, reasons = walls_ready(image=image)
    _out({"ready": ok, "image": image, "reasons": reasons})
    sys.exit(0 if ok else 1)


@cell.command("build")
@click.argument("kind", type=click.Choice(["comfyui"]))
@click.option("--arch", type=click.Choice(["ada", "bw"]), required=True)
@click.option("--tag", default=None, help="Image tag (default c-<ComfyUI commit>).")
@click.option("--no-cache", is_flag=True)
@click.option("--dry-run", is_flag=True, help="Print the docker build command only.")
def build(kind, arch, tag, no_cache, dry_run):
    """Build an arch base image (cells/<kind>/Dockerfile, target <arch>).

    \b
      okuro cell build comfyui --arch ada"""
    import shlex

    from okuro.inference.cell import base_build_argv

    argv, ref = base_build_argv(kind, arch, tag=tag, no_cache=no_cache)
    click.echo("+ " + shlex.join(argv), err=True)
    if dry_run:
        return
    rc = subprocess.call(argv)
    if rc == 0:
        click.echo(ref)
    sys.exit(rc)


@cell.command("create")
@click.argument("task")
@click.option("--image", required=True, help="The arch base (or a layer) the cell runs.")
@click.option("--store", "stores", multiple=True,
              help="A model store to mount read-only (default: every declared store).")
def create(task, image, stores):
    """Create (or start) the build cell of TASK."""
    from okuro.inference.cell import CellError

    try:
        _out(_cell(task).create(image, stores=list(stores) or None))
    except CellError as exc:
        _fail(exc)


@cell.command("exec", context_settings={"ignore_unknown_options": True})
@click.argument("task")
@click.option("--step", type=click.Choice(["pip", "pack", "apt", "script", "env"]), default=None,
              help="Mark it as an install step (recorded for the model layer).")
@click.option("--timeout", "timeout_s", type=float, default=1800.0, show_default=True)
@click.argument("cmd", nargs=-1, type=click.UNPROCESSED, required=True)
def exec_cmd(task, step, timeout_s, cmd):
    """Run CMD in TASK's cell as its user (one argument = a shell line).

    \b
      okuro cell exec TASK --step pip -- pip install -U foo==1.2"""
    from okuro.inference.cell import CellError

    args = list(cmd)
    if args and args[0] == "--":
        args = args[1:]
    try:
        res = _cell(task).exec(args[0] if len(args) == 1 else args, step=step, timeout_s=timeout_s)
    except CellError as exc:
        _fail(exc)
    if res.get("output"):
        click.echo(res.pop("output"))
    _out(res)
    sys.exit(int(res.get("rc") or 0) if res.get("ran") else 0)


@cell.command("put")
@click.argument("task")
@click.argument("src", type=click.Path(exists=True))
@click.argument("dest")
@click.option("--record", is_flag=True, help="A file install step (one file, content kept).")
def put(task, src, dest, record):
    """Copy SRC (host) into TASK's cell at DEST, written by the cell user."""
    from okuro.inference.cell import CellError

    try:
        _out(_cell(task).put(src, dest, record=record, trusted=True))
    except CellError as exc:
        _fail(exc)


@cell.command("get")
@click.argument("task")
@click.argument("cell_path")
def get(task, cell_path):
    """Copy CELL_PATH out of TASK's cell (links and special files dropped)."""
    from okuro.inference.cell import CellError

    try:
        _out(_cell(task).get(cell_path))
    except CellError as exc:
        _fail(exc)


@cell.command("steps")
@click.argument("task")
@click.option("--all", "all_", is_flag=True, help="The whole journal, not only install steps.")
def steps(task, all_):
    """The recorded install steps of TASK's cell (in order)."""
    c = _cell(task)
    _out(c.journal() if all_ else c.steps())


@cell.command("freeze")
@click.argument("task")
def freeze(task):
    """Export TASK's recorded steps + a snapshot of its layer (freeze.json)."""
    from okuro.inference.cell import CellError

    try:
        _out(_cell(task).freeze_export())
    except CellError as exc:
        _fail(exc)


@cell.command("test", context_settings={"ignore_unknown_options": True})
@click.argument("task")
@click.option("--gpu", "gpu_", default="any", show_default=True)
@click.option("--vram", type=float, default=None, help="GB to book (default: learned, else whole GPU).")
@click.option("--wait", "wait_s", type=float, default=1800.0, show_default=True)
@click.argument("cmd", nargs=-1, type=click.UNPROCESSED, required=True)
def test(task, gpu_, vram, wait_s, cmd):
    """Run CMD in a GPU test container of TASK's cell (leased, network none).

    \b
      okuro cell test TASK --gpu 0 --vram 20 -- python /opt/comfyui/main.py --quick-test-for-ci"""
    from okuro.inference.cell import CellError

    args = list(cmd)
    if args and args[0] == "--":
        args = args[1:]
    try:
        res = _cell(task).run_test(args, gpu=gpu_, vram_gb=vram, wait_s=wait_s)
    except CellError as exc:
        _fail(exc)
    if res.get("output"):
        click.echo(res.pop("output"))
    _out(res)
    sys.exit(int(res.get("rc") or 0))


@cell.command("ls")
def ls():
    """Every cell under the cells root, with its state and last activity."""
    from okuro.inference.cell import list_cells

    _out(list_cells())


@cell.command("rm")
@click.argument("task")
@click.option("--yes", is_flag=True, help="Really remove the cell and its dir.")
def rm(task, yes):
    """Remove TASK's cell and everything under its dir (the owner's call)."""
    c = _cell(task)
    if not yes:
        _out({"would_remove": c.status(), "confirm": f"okuro cell rm {task} --yes"})
        return
    _out(c.destroy())
