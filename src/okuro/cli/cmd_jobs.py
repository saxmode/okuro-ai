# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `okuro jobs` — durable jobs in their own systemd user units
#          (okuro-job-<id>): start, list, show, cancel, reconcile.
# index: def jobs (group) | def start_cmd | def list_cmd | def show_cmd | def cancel_cmd |
#        def reconcile_cmd | def _line
# AGENT_HEADER_END -->
"""okuro jobs — durable long steps (package O4)."""

from __future__ import annotations

import json

import click


@click.group("jobs")
def jobs():
    """Durable jobs: each runs in its own systemd user unit okuro-job-<id> and
    survives whoever started it. No job starts between 03:30 and 06:30."""


def _line(j: dict) -> str:
    extra = j.get("reason") or ""
    if j.get("exit_code") is not None:
        extra = f"exit {j['exit_code']}" + (f" — {extra}" if extra and not extra.startswith("exit") else "")
    return (f"{j['id']}  {j['state']:<11} {j['kind']:<6} try {j['attempts']}  "
            f"{j['created_at']}  {extra}").rstrip()


@jobs.command("start", context_settings={"ignore_unknown_options": True,
                                         "allow_interspersed_args": True})
@click.argument("kind")
@click.option("--sh", "sh", default=None, help="One shell string instead of an argv after --.")
@click.option("--name", default=None, help="gpu: the job name (its learned VRAM peak).")
@click.option("--gpu", "gpu_", default=None, help="gpu: any, an index, or a list best-first.")
@click.option("--vram", type=float, default=None, help="gpu: GB to book.")
@click.option("--wait", "wait_s", type=float, default=None, help="gpu: seconds in the GPU queue.")
@click.option("--cwd", default=None, help="Working directory of the job.")
@click.option("--task-id", default=None)
@click.option("--subtask-id", default=None)
@click.option("--result-path", default=None, help="Where the job writes its result.")
@click.option("--args-json", "args_json", default=None,
              help="The job's args as JSON, or @file to read them (pull, test_batch, research).")
@click.option("--json", "as_json", is_flag=True)
@click.argument("cmd", nargs=-1, type=click.UNPROCESSED)
def start_cmd(kind, sh, name, gpu_, vram, wait_s, cwd, task_id, subtask_id, result_path,
              args_json, as_json, cmd):
    """Start a KIND job (shell, gpu, ...): `okuro jobs start shell -- sleep 20`.

    Put the command after `--`; okuro options go before it. Kinds that take
    structured args get them with --args-json '{...}' or --args-json @file."""
    from okuro.jobs import runner

    argv = list(cmd)
    if argv and argv[0] == "--":
        argv = argv[1:]
    args: dict = {"cmd": argv} if argv else {}
    if sh:
        args = {"sh": sh}
    if args_json is not None:
        text = args_json
        if text.startswith("@"):
            try:
                text = open(text[1:], encoding="utf-8").read()
            except OSError as exc:
                raise click.ClickException(f"--args-json: cannot read {text[1:]}: {exc}") from None
        try:
            given = json.loads(text)
        except ValueError as exc:
            raise click.ClickException(f"--args-json is not valid JSON: {exc}") from None
        if not isinstance(given, dict):
            raise click.ClickException("--args-json must be a JSON object")
        args.update(given)
    for key, val in (("name", name), ("gpu", gpu_), ("vram_gb", vram), ("wait_s", wait_s), ("cwd", cwd)):
        if val is not None:
            args[key] = val
    try:
        job_id = runner.start(kind, args, task_id=task_id, subtask_id=subtask_id,
                              result_path=result_path)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None
    job = runner.runner().store.get(job_id)
    click.echo(json.dumps(job, indent=2) if as_json else _line(job))
    if job["state"] == "failed":
        raise SystemExit(1)


@jobs.command("list")
@click.option("--state", "states", multiple=True, help="Filter by state (repeatable).")
@click.option("--limit", type=int, default=30, show_default=True)
@click.option("--json", "as_json", is_flag=True)
def list_cmd(states, limit, as_json):
    """Recent jobs, newest first (rows as stored — `reconcile` refreshes them)."""
    from okuro.jobs import runner

    rows = runner.runner().store.list(states or None, limit=limit)
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        click.echo("No jobs.")
    for j in rows:
        click.echo(_line(j))


@jobs.command("show")
@click.argument("job_id")
def show_cmd(job_id):
    """One job, refreshed from its unit."""
    from okuro.jobs import runner

    job = runner.state(job_id)
    if not job:
        raise click.ClickException(f"no job {job_id}")
    click.echo(json.dumps(job, indent=2))


@jobs.command("cancel")
@click.argument("job_id")
def cancel_cmd(job_id):
    """Stop the job's unit (if running) and mark it cancelled."""
    from okuro.jobs import runner

    job = runner.cancel(job_id)
    if not job:
        raise click.ClickException(f"no job {job_id}")
    click.echo(_line(job))


@jobs.command("reconcile")
@click.option("--json", "as_json", is_flag=True)
def reconcile_cmd(as_json):
    """Settle finished units, re-run lost ones, launch due re-queued jobs."""
    from okuro.jobs import runner

    out = runner.reconcile()
    if as_json:
        click.echo(json.dumps(out, indent=2))
        return
    click.echo(f"checked {out['checked']} · settled {len(out['settled'])} · "
               f"launched {len(out['launched'])} · requeued {len(out['requeued'])}")
