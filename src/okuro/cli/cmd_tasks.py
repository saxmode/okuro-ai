# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro tasks — operator commands against an orchestrator task's store snapshots.
# index:
#   imports
#   def tasks
#   def tasks_restore
#   def tasks_close_phases (+ _tasks_dir)
# AGENT_HEADER_END -->
"""okuro tasks — operator commands for an orchestrator task.

``okuro tasks restore`` is the manual undo for a subtask that declared
``mutates_store`` and was snapshotted before it ran. ``okuro tasks
close-phases`` is the one-time repair of finished tasks left with a phase
that never closed (state.repair_unclosed_phases).

WHY THIS IS A COMMAND AND NOT A RECOVERY PATH. Nothing restores
automatically, anywhere. A snapshot is a set of rows as they were BEFORE a
subtask ran; a later subtask, the daemon, or the operator may have written the
same tables since, and no code can tell whether those writes are the ones to
discard. So the engine takes the snapshot and stops there, and a person
decides. That is also why ``--apply`` exists rather than being the default:
the bare command is a dry run that prints what it would do.
"""

import click

from .output import console, fail, info, heading, kv_table


@click.group()
def tasks():
    """Inspect and repair orchestrator task state."""


@tasks.command("restore")
@click.argument("task_id")
@click.argument("subtask_id")
@click.option("--apply", "do_apply", is_flag=True,
              help="Actually copy the rows back. Without it this is a dry run.")
@click.option("--snapshot", "snapshot_path", default="",
              help="Restore this exact sidecar instead of the newest match.")
@click.option("--dir", "dest_dir", default="",
              help="Look in this snapshot directory instead of the default.")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
def tasks_restore(task_id, subtask_id, do_apply, snapshot_path, dest_dir, yes):
    """Restore the store tables snapshotted before TASK_ID / SUBTASK_ID ran.

    Lists the matching snapshot(s) and prints what a restore would change.
    With --apply the rows are copied back into the live store inside ONE
    transaction under the migration lock, and the restore is REFUSED if the
    store's schema for those tables has changed since the snapshot was taken.
    """
    from okuro.db.sqlite import (
        SnapshotRestoreViolation,
        SnapshotSchemaMismatch,
        UnknownTableError,
    )

    from .db_helpers import get_db

    db = get_db()
    try:
        candidates = db.list_store_snapshots(task_id, dest_dir=dest_dir or None)
        # The label is "<task>-<subtask>"; matching on the FULL label rather
        # than on a substring of the filename, because subtask ids nest
        # ("1.2" is a prefix of "1.21") and a prefix match would offer to
        # restore a sibling's snapshot.
        wanted_label = f"{task_id}-{subtask_id}"
        matches = [c for c in candidates if c.get("label") == wanted_label]

        heading(f"Store snapshots for {task_id} / {subtask_id}")
        if not matches:
            if candidates:
                fail(f"no snapshot for subtask {subtask_id}")
                info(f"{len(candidates)} snapshot(s) exist for this task:")
                for c in candidates:
                    console.print(
                        f"  [dim]•[/dim] {c.get('label') or '?'} — {c['path']}",
                        soft_wrap=True,
                    )
            else:
                fail(f"no store snapshots for task {task_id}")
                info("A subtask is only snapshotted when its plan declares "
                     "mutates_store. Nothing was taken for this one.")
            raise SystemExit(1)

        for c in matches:
            marker = "[bold](newest)[/bold]" if c is matches[-1] else "        "
            console.print(
                f"           [dim]{c.get('taken_at') or '?'} · "
                f"{', '.join(c['tables']) or '?'} · "
                f"{c.get('bytes', 0)} bytes[/dim]"
            )
            # soft_wrap so the path stays ONE line whatever the terminal
            # width: this is the string an operator copies into
            # `--snapshot`, and rich breaks a long absolute path mid-token.
            console.print(f"  {marker} {c['path']}", soft_wrap=True)

        chosen = snapshot_path or matches[-1]["path"]
        if snapshot_path:
            console.print(
                f"  [dim]•[/dim] using the snapshot you named: {chosen}",
                soft_wrap=True,
            )

        try:
            plan = db.restore_tables(chosen, apply=False)
        except (UnknownTableError, SnapshotSchemaMismatch) as exc:
            fail(str(exc))
            raise SystemExit(1)

        heading("What a restore would change")
        console.print(kv_table([
            (
                table,
                f"{counts['live_before']} live row(s) -> "
                f"{counts['snapshot']} from the snapshot",
            )
            for table, counts in plan["rows"].items()
        ]))
        info("Every other table is untouched.")

        if not do_apply:
            console.print(
                "\n  [dim]Dry run. Nothing was written. Re-run with "
                "--apply to restore.[/dim]"
            )
            return

        if not yes:
            click.confirm(
                f"Replace the rows in {', '.join(plan['tables'])} with the "
                f"snapshot's? Rows written since the snapshot are discarded.",
                abort=True,
            )

        try:
            applied = db.restore_tables(chosen, apply=True)
        except SnapshotSchemaMismatch as exc:
            fail(str(exc))
            raise SystemExit(1)
        except SnapshotRestoreViolation as exc:
            fail(str(exc))
            raise SystemExit(1)

        console.print(
            f"  [green]\u2713[/green] Restored from {applied['path']}",
            soft_wrap=True,
        )
        console.print(kv_table([
            (table, f"{counts['live_after']} row(s)")
            for table, counts in applied["rows"].items()
        ]))
    finally:
        db.close()


def _tasks_dir():
    """The orchestrator's tasks dir, from its config."""
    from okuro.orchestrator.config import load_config

    return load_config().tasks_dir


@tasks.command("close-phases")
@click.option("--apply", "do_apply", is_flag=True,
              help="Actually close the phases. Without it this is a dry run.")
def tasks_close_phases(do_apply):
    """Close the phases finished tasks left open.

    A done / completed_partial task whose subtasks are all finished and whose
    gates are all answered, but with a phase still pending — the last phase of
    a run whose final step was a job (fixed in the engine; this repairs tasks
    that finished before the fix). Idempotent. Never touches a running task.
    """
    from okuro.orchestrator.state import repair_unclosed_phases

    rows = repair_unclosed_phases(_tasks_dir(), apply=do_apply)
    heading("Close finished phases" + ("" if do_apply else " — dry run"))
    if not rows:
        info("nothing to repair")
        return
    for r in rows:
        phases = ", ".join(str(p) for p in r["phases"])
        console.print(f"  {r['task_id']} [dim]({r['status']})[/dim] phase(s) {phases}",
                      soft_wrap=True)
    if do_apply:
        info(f"closed phases on {len(rows)} task(s)")
    else:
        info(f"{len(rows)} task(s) would change — run with --apply to write")
