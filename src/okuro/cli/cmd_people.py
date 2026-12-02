# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro people — operator commands for the people module. Today:
#   migrate-profile-v1 (v1 slider values with a real source → profile v2 rows).
# index:
#   def people (group) | def migrate_profile_v1
# AGENT_HEADER_END -->
"""okuro people — operator commands for the people module."""

from __future__ import annotations

import json

import click
from rich.markup import escape

from .output import console, data_table, heading, info, ok, warn


@click.group()
def people():
    """People module — operator commands."""


@people.command("migrate-profile-v1")
@click.option("--dry-run", "mode", flag_value="dry", default=True,
              help="Report what would be written (default). Writes nothing.")
@click.option("--apply", "mode", flag_value="apply",
              help="Write the rows the dry run reports as 'insert'.")
@click.option("--person", "person_id", default=None, help="Only this person id.")
@click.option("--json", "as_json", is_flag=True, help="Print the full report as JSON.")
def migrate_profile_v1(mode: str, person_id: str | None, as_json: bool):
    """Map v1 slider values with a REAL source into Cognitive Profile v2.

    Real source = a survey answer (not a survey prior) or a manual write that
    names its writer. Role priors, unrated legacy values and the prohibited v1
    axes are never mapped; each is listed under 'skipped' with its reason.
    Also moves PEOPLE's legacy comm-needs rows (person_modality,
    person_comm_needs) into v2 formats/length; proposals are skipped.
    Idempotent: an existing v2 value is never touched.
    """
    from okuro.peer.profile_v2.migrate_v1 import migrate

    report = migrate(apply=(mode == "apply"), person_id=person_id)
    if as_json:
        click.echo(json.dumps(report, indent=2, ensure_ascii=False))
        return
    c = report["counts"]
    heading(f"Profile v1 → v2 ({report['mode']}) — {report['persons_scanned']} persons")
    if report["rows"]:
        console.print(data_table(
            ["person", "lens", "key", "value", "source", "conf", "from", "action"],
            [[escape(str(cell)) for cell in (
                r["person_id"], r["lens"], r["key"],
                json.dumps(r["value"], ensure_ascii=False), r["source"],
                f"{r['confidence']:.2f}", "; ".join(r["from"]), r["action"])]
             for r in report["rows"]]))
    else:
        info("Nothing with a real source to map.")
    for reason, n in sorted(c["skipped_by_reason"].items(), key=lambda kv: -kv[1]):
        info(f"skipped {n}× — {reason}")
    if report["mode"] == "apply":
        ok(f"{c['inserted']} rows written, {c['exists']} already present, "
           f"{c['migrated_before']} handled by an earlier run (never re-inserted).")
    else:
        warn(f"Dry run: {c['insert']} rows would be written, {c['exists']} already present, "
             f"{c['migrated_before']} handled by an earlier run. Re-run with --apply to write them.")
