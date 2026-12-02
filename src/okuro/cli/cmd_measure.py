# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro measure — list, run and check pre-registered measurements.
#   One command per measurement; every run leaves one evidence artifact.
# index: imports | EXIT codes | def measure | def list_cmd | def run_cmd |
#   def status_cmd | def run_due_cmd | def _print_result
# AGENT_HEADER_END -->
"""okuro measure — measurements that run with one command.

Exit codes are part of the contract, because the recurring definition judges
a run by its exit code: 0 ran (or dry-ran), 2 blocked, 3 refused (the
pre-registration changed), 1 failed.
"""

from __future__ import annotations

import sys

import click

from .output import console, fail, heading, info, ok, warn

EXIT_FAILED, EXIT_BLOCKED, EXIT_REFUSED = 1, 2, 3


def _table(columns: list[str], rows: list[list[str]], title: str):
    """Like ``output.data_table`` but the id column never wraps or truncates —
    an id is what the next command is typed with."""
    from rich.table import Table

    table = Table(title=title, show_lines=False)
    for i, col in enumerate(columns):
        table.add_column(col, no_wrap=(i == 0), min_width=(28 if i == 0 else None))
    for row in rows:
        table.add_row(*row)
    return table


@click.group()
def measure():
    """Pre-registered measurements: list, run, status."""


@measure.command("list")
def list_cmd():
    """Every registered measurement and what it asks."""
    from okuro.measure.registry import all_measurements

    rows = [[m.id, m.question, m.prereg_artifact_id[:8],
             f"{m.cadence_days} d" if m.cadence_days else "on demand", m.writes]
            for m in all_measurements()]
    console.print(_table(["id", "question", "pre-reg", "cadence", "writes"], rows,
                         title="Registered measurements"))


def _print_result(res) -> int:
    if res.status in ("ok", "dry-run"):
        ok(f"{res.measurement_id}: {res.outcome.verdict}")
        info(res.outcome.summary)
        if res.evidence_id:
            info(f"evidence: {res.evidence_id}")
        else:
            info("dry run — nothing written")
        return 0
    label = {"blocked": "BLOCKED", "refused": "REFUSED", "failed": "FAILED"}[res.status]
    (warn if res.status == "blocked" else fail)(f"{res.measurement_id}: {label}")
    for r in res.reasons:
        console.print(f"  - {r}")
    return {"blocked": EXIT_BLOCKED, "refused": EXIT_REFUSED}.get(res.status, EXIT_FAILED)


@measure.command("run")
@click.argument("measurement_id")
@click.option("--dry-run", is_flag=True, help="Run and print the verdict; write no evidence.")
@click.option("--show", is_flag=True, help="Print the full evidence body.")
@click.option("--opt", "opts", multiple=True, metavar="KEY=VALUE",
              help="Runner option, e.g. --opt workers=4.")
def run_cmd(measurement_id: str, dry_run: bool, show: bool, opts: tuple[str, ...]):
    """Run one measurement and store its evidence artifact."""
    from okuro.measure.runner import run_measurement

    options = dict(o.split("=", 1) for o in opts if "=" in o)
    heading(f"measure {measurement_id}")
    try:
        res = run_measurement(measurement_id, dry_run=dry_run, options=options)
    except KeyError as e:
        fail(str(e))
        sys.exit(EXIT_FAILED)
    code = _print_result(res)
    if show and res.outcome is not None:
        console.print(res.outcome.body)
    if code:
        sys.exit(code)


@measure.command("status")
@click.argument("measurement_id", required=False)
def status_cmd(measurement_id: str | None):
    """State of every measurement: fresh, overdue, never-run, blocked, prereg-changed or absent."""
    from okuro.measure.registry import all_measurements, get
    from okuro.measure.runner import status_of

    ms = [get(measurement_id)] if measurement_id else all_measurements()
    rows, details = [], []
    for m in ms:
        st = status_of(m)
        rows.append([m.id, st["state"], (st["last_run_at"] or "—")[:16], str(st["runs"]),
                     st["evidence_id"] or "—"])
        if st["reasons"]:
            details.append((m.id, st["reasons"]))
    console.print(_table(["id", "state", "last run", "runs", "evidence"], rows,
                         title="Measurements"))
    for mid, reasons in details:
        console.print(f"[bold]{mid}[/bold]")
        for r in reasons:
            console.print(f"  - {r}")


@measure.command("run-due")
def run_due_cmd():
    """Run every recurring measurement that is overdue or has never run."""
    from okuro.measure.runner import run_due

    worst = 0
    results = run_due()
    if not results:
        ok("nothing due")
    for res in results:
        code = _print_result(res)
        # A blocked measurement is reported, not a failure of the schedule.
        if code in (EXIT_FAILED, EXIT_REFUSED):
            worst = max(worst, code)
    if worst:
        sys.exit(worst)
