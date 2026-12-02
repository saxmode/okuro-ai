# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro comfy — okuro's own ComfyUI install and its runtime instances:
#          install a pinned ComfyUI + venv + the pinned custom-node packs + the
#          model paths into a home (repeatable, idempotent), show it, write the
#          okuro-comfyui@.service template and one environment file per
#          instance. Never starts anything: the runtime manager does.
#          Runtime revisions (P1): plan / build a NEW home beside the old one,
#          list, certify, retire; show / diff a revision's capability snapshot
#          (what its runtime reported — no GPU), snapshot (take one now).
# index:
#   group comfy
#   install (--consent) / status / unit (--install) / instance / cap-node (step 3b)
#   group revision: list / plan / build (--consent) / certify / retire /
#                   show / diff / snapshot
# AGENT_HEADER_END -->
"""okuro comfy — okuro's ComfyUI install and its systemd instances."""

import json
from pathlib import Path

import click


@click.group()
def comfy():
    """okuro's own ComfyUI: install, instances (okuro-comfyui@.service)."""


def _home(home):
    from okuro.inference import comfy_install

    return Path(home).expanduser() if home else comfy_install.comfy_home()


def _rebase(pairs) -> dict:
    out = {}
    for p in pairs:
        if "=" not in p:
            raise click.BadParameter(f"{p!r}: use OLD=NEW", param_hint="--rebase")
        old, new = p.split("=", 1)
        out[old] = new
    return out


@comfy.command("install")
@click.option("--consent", is_flag=True,
              help="Agree to clone GPL-3.0 ComfyUI and the custom-node packs and pip-install their deps.")
@click.option("--home", type=click.Path(), default=None,
              help="Install home (default: conventions.comfyui.home, else ~/.okuro/comfyui).")
@click.option("--ref", default=None, help="ComfyUI tag/commit (default: the pinned release).")
@click.option("--packs", type=click.Choice(["runtime", "none"]), default="runtime", show_default=True,
              help="runtime = the pinned packs okuro's runtime instances load.")
@click.option("--models-root", "models_roots", multiple=True, type=click.Path(exists=True),
              help="A ComfyUI-style models dir on this machine to read (each subdir = one kind).")
@click.option("--model-paths", "model_paths", type=click.Path(exists=True), default=None,
              help="Another install's extra_model_paths.yaml to include (see --rebase).")
@click.option("--rebase", multiple=True, help="Path prefix move for --model-paths, OLD=NEW.")
def install(consent, home, ref, packs, models_roots, model_paths, rebase):
    """Install (or complete) a pinned ComfyUI home. Idempotent: present parts are kept."""
    from okuro.inference import comfy_install, comfy_nodes

    h = _home(home)
    extra = ""
    if model_paths:
        extra = comfy_install.rebase_model_paths(Path(model_paths).read_text(), _rebase(rebase))
    try:
        st = comfy_install.install(consent=consent, home=h, ref=ref or comfy_install.DEFAULT_REF,
                                   models_roots=tuple(Path(r) for r in models_roots),
                                   extra_yaml=extra)
        nodes = None
        if packs == "runtime":
            nodes = comfy_nodes.install_custom_nodes(list(comfy_nodes.RUNTIME_PACKS),
                                                     consent=consent, home=h)
    except comfy_install.ComfyInstallError as exc:
        raise click.ClickException(str(exc))
    except comfy_nodes.ComfyNodeError as exc:
        raise click.ClickException(str(exc))
    lock = comfy_install.write_lock(h, packs=(nodes or {}).get("packs"))
    if _revisions().sync_packs(h) is not None:          # every pack on disk, not only these
        lock = comfy_install.read_lock(h)
    click.echo(json.dumps({"status": st, "nodes": nodes, "lock": lock}, indent=2))


@comfy.command("status")
@click.option("--home", type=click.Path(), default=None)
def status(home):
    """What the install at HOME is: ref, commit, torch, packs at their commits."""
    from okuro.inference import comfy_install

    h = _home(home)
    click.echo(json.dumps({**comfy_install.status(h), "lock": comfy_install.read_lock(h)}, indent=2))


@comfy.command("unit")
@click.option("--home", type=click.Path(), default=None)
@click.option("--install", "do_install", is_flag=True,
              help="Write it to ~/.config/systemd/user and daemon-reload. Never starts an instance.")
def unit(home, do_install):
    """Print (or --install) the ONE okuro-comfyui@.service template (every
    home: each instance's env file names its own). --install first moves
    HOME's pre-template instance env files (<home>/instances/*.env) next to
    the template, adding COMFY_HOME + COMFY_PY; the old files are kept."""
    from okuro.inference import comfy_install, comfy_service

    h = _home(home)
    if not comfy_install.is_installed(h):
        raise click.ClickException(f"no ComfyUI install at {h} (okuro comfy install --consent)")
    if do_install:
        click.echo(json.dumps(comfy_service.install_unit(h), indent=2))
        return
    click.echo(comfy_service.unit_text(), nl=False)


@comfy.command("instance")
@click.argument("name", required=False)
@click.option("--home", type=click.Path(), default=None)
@click.option("--from-config", is_flag=True, help="Every instance in conventions.comfyui.instances.")
@click.option("--gpu", type=int, default=None)
@click.option("--port", type=int, default=None)
@click.option("--listen", default="127.0.0.1", show_default=True)
@click.option("--output-dir", default="")
@click.option("--input-dir", default="")
@click.option("--user-dir", default="")
@click.option("--arg", "args", multiple=True, help="Extra ComfyUI flag (repeat), e.g. --arg=--cache-ram --arg=32")
def instance(name, home, from_config, gpu, port, listen, output_dir, input_dir, user_dir, args):
    """Write an instance's environment file (<instances dir>/NAME.env, running HOME). Never starts it."""
    from okuro.inference import comfy_service

    h = _home(home)
    if from_config:
        specs = comfy_service.instances_config()
        if not specs:
            raise click.ClickException("conventions.comfyui.instances is empty")
        if name:
            specs = {name: specs[name]} if name in specs else {}
    else:
        if not name or port is None:
            raise click.UsageError("NAME and --port are required (or --from-config)")
        specs = {name: {"gpu": gpu, "port": port, "listen": listen, "output_dir": output_dir,
                        "input_dir": input_dir, "user_dir": user_dir, "args": tuple(args)}}
    try:
        out = [comfy_service.write_instance(h, n, **s) for n, s in specs.items()]
    except ValueError as exc:
        raise click.ClickException(str(exc))
    click.echo(json.dumps(out, indent=2))


@comfy.command("cap-node")
@click.option("--home", type=click.Path(), default=None,
              help="The ComfyUI home (default: conventions.comfyui.home); a revision's home too.")
@click.option("--remove", is_flag=True, help="Remove okuro's okuro_cap node from HOME.")
def cap_node(home, remove):
    """Install (or --remove) okuro's okuro_cap node in HOME/custom_nodes —
    slotline step 3b: it holds that ComfyUI to its GPU booking (a PyTorch
    cap okuro sets per job, switch gpu.slotline.comfy_cap). Idempotent; a
    running ComfyUI loads it at its next start. Writes nothing else."""
    from okuro.inference import comfy_cap

    try:
        out = comfy_cap.install_node(_home(home), remove=remove)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc))
    click.echo(json.dumps(out, indent=2))


# ---- runtime revisions (P1): an update is a NEW home beside the old one ----------

@comfy.group("revision")
def revision():
    """ComfyUI runtime revisions: each is one home (ref, commit, torch, packs).
    An update is a NEW revision beside the old one; a Recipe pins the one it
    was tested on (runtime_pin.comfyui_revision)."""


def _revisions():
    from okuro.inference import comfy_revisions

    return comfy_revisions


def _echo_row(row: dict) -> None:
    click.echo(json.dumps(row, indent=2, default=str))


@revision.command("list")
@click.option("--json", "as_json", is_flag=True)
def revision_list(as_json):
    """Every revision (the installed ComfyUI is adopted as the first one)."""
    rows = _revisions().list_revisions()
    if as_json:
        click.echo(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        click.echo("no ComfyUI revision (no install yet: okuro comfy install --consent)")
        return
    cr = _revisions()
    for r in rows:
        door = ", ".join(f"gpu{rt['gpu']} door :{rt['door']}"
                         for rt in cr.runtimes_of(r) if rt.get("door")) or "no own runtime"
        click.echo(f"{r['name']:<14} {r['status']:<10} {r['ref'] or '?':<10} "
                   f"{(r['git_commit'] or '?')[:10]}  torch {r['torch'] or '?'} "
                   f"(CUDA {r['cuda'] or '?'}, python {r['python'] or '?'})  "
                   f"{len(r['packs'])} packs  {door}  {r['home']}")


@revision.command("plan")
@click.option("--ref", required=True, help="ComfyUI tag or commit to build.")
@click.option("--source", default=None, help="Revision whose packs + model paths it takes "
                                              "(default: the installed one).")
@click.option("--name", default=None, help="Default: the next comfyui-r<N>.")
@click.option("--root", type=click.Path(), default=None,
              help="Default: conventions.comfyui.revisions_root, else beside the bundle store.")
def revision_plan(ref, source, name, root):
    """What a build WOULD download and install, with sizes where known. Writes nothing."""
    cr = _revisions()
    try:
        p = cr.plan(ref, source=source, name=name, root=Path(root) if root else None)
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))
    click.echo(json.dumps(p, indent=2, default=str))


@revision.command("build")
@click.option("--ref", required=True, help="ComfyUI tag or commit to build.")
@click.option("--consent", is_flag=True,
              help="Agree to clone GPL-3.0 ComfyUI + the source's custom-node packs and "
                   "pip-install torch and their requirements into a new home.")
@click.option("--source", default=None)
@click.option("--name", default=None)
@click.option("--root", type=click.Path(), default=None)
@click.option("--home-only", is_flag=True,
              help="Build the home only — no runtime (default: one on every GPU).")
@click.option("--arg", "args", multiple=True, help="Extra ComfyUI flag for its instances (repeat).")
@click.option("--vram-gb", type=float, default=None)
def revision_build(ref, consent, source, name, root, home_only, args, vram_gb):
    """Build a CANDIDATE revision in a new home (never over an existing one),
    with a runtime on every GPU (door + lease, started on demand)."""
    cr = _revisions()
    try:
        row = cr.build(consent=consent, ref=ref, source=source, name=name,
                       root=Path(root) if root else None, gpus=() if home_only else None,
                       args=tuple(args), vram_gb=vram_gb,
                       created_by="okuro comfy revision build (CLI)")
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))
    _echo_row(row)


@revision.command("promote")
@click.argument("name")
@click.option("--consent", is_flag=True,
              help="Agree to install the node packs other revisions have and NAME lacks "
                   "(clone + their requirements).")
@click.option("--dry-run", is_flag=True, help="Show what it would do; change nothing.")
def revision_promote(name, consent, dry_run):
    """Approve NAME: okuro's Recipes move to it. Certifies it, brings in the
    node packs other revisions have, refreshes its node list, re-pins every
    Recipe version that passes the cheap check (no GPU) and retires the
    revisions nothing is pinned to any more. The install the studio
    instances run (and the programs on it) stays as it is."""
    from okuro.ai_models import recipes as R
    from okuro.cli.cmd_gpu import _control

    cr = _revisions()
    try:
        out = cr.promote(name, consent=consent, dry_run=dry_run,
                         decision_ref=R.owner_token("cli"), surface="cli", actor="owner (CLI)",
                         control=None if dry_run else _control)
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))
    verb = "would" if dry_run else "did"
    click.echo(f"{name}: {'dry run — nothing changed' if dry_run else 'promoted'}")
    click.echo(f"  packs {verb} come in: {', '.join(out['packs_added']) or 'none'}")
    click.echo(f"  Recipe versions that {verb} move: {len(out['moved'])}")
    for k in out["kept"]:
        click.echo(f"  stays: {k['id']} v{k['version']} — {k['why']}")
    click.echo(f"  retired: {', '.join(out['retired']) or 'none'}")


@revision.command("runtimes")
@click.argument("name")
def revision_runtimes(name):
    """Give NAME a runtime on every GPU it has none on (a revision built
    before every build got one per GPU). Writes only the new instances' env
    files; starts nothing."""
    cr = _revisions()
    try:
        row = cr.add_runtimes(name)
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))
    added = row.get("added") or []
    click.echo(f"{name}: " + (f"added {', '.join(added)}" if added else
                              "already has a runtime on every GPU"))
    for rt in cr.runtimes_of(row):
        click.echo(f"  {rt['name']:<20} gpu{rt['gpu']}  door :{rt['door']}  port :{rt['port']}")


@revision.command("certify")
@click.argument("name")
def revision_certify(name):
    """candidate -> certified."""
    cr = _revisions()
    try:
        _echo_row(cr.certify(name))
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))


@revision.command("retire")
@click.argument("name")
def revision_retire(name):
    """-> retired: Recipes pinned to it fail loudly (listed); its home stays on disk."""
    cr = _revisions()
    try:
        _echo_row(cr.retire(name))
    except cr.RevisionError as exc:
        raise click.ClickException(str(exc))


# ---- capability snapshot: what a revision's runtime itself reported ----------------

def _snapshot_fail(exc: Exception) -> click.ClickException:
    """One line, non-zero exit: a refusal as it is said, a file-system error
    (e.g. an unwritable home) with its kind — never a traceback."""
    from okuro.inference import comfy_snapshot

    if isinstance(exc, comfy_snapshot.SnapshotError):
        return click.ClickException(str(exc))
    return click.ClickException(f"{exc.__class__.__name__}: {exc}")


def _snapshot_out(fn, as_json: bool) -> None:
    from okuro.inference import comfy_snapshot

    try:
        res = fn(comfy_snapshot)
    except (comfy_snapshot.SnapshotError, OSError) as exc:
        raise _snapshot_fail(exc)
    click.echo(json.dumps(res, indent=2, default=str) if as_json else comfy_snapshot.render(res))


@revision.command("show")
@click.argument("name")
@click.option("--classes", is_flag=True, help="List every node class.")
@click.option("--filter", "text", default=None,
              help="List the node classes whose name, display name, category or module "
                   "(= pack) contains TEXT.")
@click.option("--node", default=None, help="One node class: its inputs and outputs.")
@click.option("--input", "inp", default=None,
              help="One input's options: CLASS.INPUT (e.g. LoaderName.type), or INPUT with --node.")
@click.option("--previous", is_flag=True, help="Read the previous (last different) snapshot.")
@click.option("--json", "as_json", is_flag=True)
def revision_show(name, classes, text, node, inp, previous, as_json):
    """What NAME's runtime itself reported the last time okuro started it
    (/object_info, /system_stats) and when. Read from disk: no GPU, no lease,
    nothing started. Says so when no snapshot was taken yet or the home
    changed since."""
    _snapshot_out(lambda sn: sn.query(name, classes=classes, filter=text, node=node, input=inp,
                                      previous=previous), as_json)


@revision.command("diff")
@click.argument("name")
@click.argument("other", required=False)
@click.option("--input", "inputs", multiple=True,
              help="CLASS.INPUT whose options to compare (repeat).")
@click.option("--json", "as_json", is_flag=True)
def revision_diff(name, other, inputs, as_json):
    """Node classes added / removed from NAME to OTHER (or from NAME's previous
    snapshot to its latest), and options added / removed on each --input.
    Read from disk: no GPU."""
    _snapshot_out(lambda sn: sn.compare(name, other, inputs=inputs), as_json)


@revision.command("snapshot")
@click.argument("name")
@click.option("--runtime", default=None, help="Which runtime that runs NAME's home (default: "
                                              "a running one, else the first).")
def revision_snapshot(name, runtime):
    """Take NAME's capability snapshot now from a runtime that runs its home —
    one already running, else started THROUGH okuro (GPU lease, start,
    health). It never stops anything: the runtime's idle policy does."""
    from okuro.cli.cmd_gpu import _control
    from okuro.inference import comfy_snapshot

    try:
        out = comfy_snapshot.snapshot_now(name, control=_control, runtime=runtime)
    except (comfy_snapshot.SnapshotError, OSError) as exc:
        raise _snapshot_fail(exc)
    click.echo(json.dumps(out, indent=2, default=str))
