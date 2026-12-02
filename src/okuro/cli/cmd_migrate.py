# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `okuro migrate` — apply pending DB migrations explicitly (or --check to
#   report); `--check-tree <tree-ish>` runs the runner's migration-number verdict
#   on a git tree, no database, for the pre-merge and deploy hooks;
#   `--check-schema` compares the live store (read-only) with the tables and
#   columns this code's migrations define (okuro.db.schema_check).
# index: imports | MIGRATIONS_PATH / BROKEN / RULE | def _tree_names |
#   def _renamed | def _renames | def _verdict_lines | def _check_tree |
#   SCHEMA_BEHIND | def _check_schema | def migrate
# AGENT_HEADER_END -->
"""Explicit database migration command.

Migrations are otherwise applied implicitly at daemon boot and during
`okuro init`. This command exposes the same apply path as a first-class,
synchronous operation so update.sh (and operators) can bring the schema
current deterministically — instead of relying on the doctor health check
to mutate the DB as a side effect (which it no longer does).

``--check-tree`` asks the runner's own question of a git tree instead of a
database: would ``db.migrate()`` refuse these migration numbers? It is the one
sentence both guards print — scripts/git-hooks/pre-merge-commit on the tree a
merge is about to commit, scripts/git-hooks/okuro-deploy on HEAD before it
applies or restarts anything — because git merges two differently named files
on one number without a conflict.
"""

from __future__ import annotations

import subprocess

import click

from .output import ok, warn, fail

#: Where the runner's migrations live inside a git tree of okuro.
MIGRATIONS_PATH = "src/okuro/db/migrations"
#: The first words of a refusal. The hooks match it, so a crash (also exit 1)
#: is never read as a verdict.
BROKEN = "MIGRATION NUMBERS BROKEN"
RULE = "next free number at merge; whoever merges second renames"


def _tree_names(tree: str) -> list[str]:
    """File names in the migrations dir of ``tree``; raises when git cannot read it."""
    out = subprocess.run(
        ["git", "ls-tree", "-z", "--full-tree", tree, "--", MIGRATIONS_PATH + "/"],
        capture_output=True, text=True, check=True,
    ).stdout
    names: list[str] = []
    for entry in out.split("\0"):
        meta, _, path = entry.partition("\t")
        if path and meta.split()[1:2] == ["blob"]:
            names.append(path.rsplit("/", 1)[-1])
    return names


def _renamed(name: str, number: int) -> str:
    prefix, _, rest = name.partition("_")
    return f"{number:0{len(prefix)}d}_{rest}"


def _renames(names: list[str], landed: set[str]) -> list[tuple[str, str, list[tuple[str, str]]]]:
    """``(old, new, alternatives)`` renames that make ``names`` pass.

    Planned by asking the verdict again after every move, so the plan obeys
    exactly the rule the runner does. A duplicate's file that is NOT in
    ``landed`` moves to the next free number (one above the highest, so it
    still applies after everything it may depend on); when ``landed`` cannot
    tell which file merged second, the other files are offered as
    alternatives. A gap is closed by moving the file just above it down, which
    keeps the apply order.
    """
    from okuro.db.sqlite import migration_numbering

    cur = {n: n for n in names}  # original name -> planned name
    alternatives: dict[str, list[str]] = {}
    for _ in range(4 * len(cur) + 4):
        verdict = migration_numbering(cur.values())
        if verdict.ok:
            break
        back = {planned: orig for orig, planned in cur.items()}
        if verdict.duplicates:
            files = next(iter(verdict.duplicates.values()))
            stay = [f for f in files if back[f] in landed]
            if len(stay) == 1:
                mover = next(f for f in files if f != stay[0])
            else:
                mover = files[-1]
                alternatives[back[mover]] = [back[f] for f in files if f != mover]
            target = max(verdict.files) + 1
        else:
            hole = verdict.missing[0]
            mover = verdict.files[min(m for m in verdict.files if m > hole)][0]
            target = hole
        cur[back[mover]] = _renamed(mover, target)
    plan = []
    for orig, planned in sorted(cur.items()):
        if orig != planned:
            num = int(planned.partition("_")[0])
            alts = [(a, _renamed(a, num)) for a in alternatives.get(orig, [])]
            plan.append((orig, planned, alts))
    return plan


def _verdict_lines(tree: str, verdict, names: list[str], landed: set[str]) -> list[str]:
    lines = [f"{BROKEN} in {tree}: db.migrate() refuses this tree "
             "(MigrationGapError) — do not merge or deploy it."]
    for num, files in verdict.duplicates.items():
        lines.append(f"  duplicate {num:03d}: {', '.join(files)}")
    for num in verdict.missing:
        below = max(m for m in verdict.files if m < num)
        above = min(m for m in verdict.files if m > num)
        lines.append(f"  missing {num:03d}: no file between "
                     f"{', '.join(verdict.files[below])} and {', '.join(verdict.files[above])}")
    lines.append(f"Rule: {RULE}.")
    plan = _renames(names, landed)
    if any(alts for _, _, alts in plan):
        lines.append("Fix — rename the file that merged second — then commit and check again:")
    else:
        lines.append("Fix, then commit and check again:")
    for old, new, alts in plan:
        lines.append(f"  git mv {MIGRATIONS_PATH}/{old} {MIGRATIONS_PATH}/{new}")
        for a_old, a_new in alts:
            lines.append(f"  or: git mv {MIGRATIONS_PATH}/{a_old} {MIGRATIONS_PATH}/{a_new}")
    return lines


def _check_tree(tree_arg: str, landed_ref: str) -> int:
    """0 clean, 1 refused, 2 the tree cannot be read. Plain text: hooks log it."""
    from okuro.db.sqlite import migration_numbering

    # `git merge-tree --write-tree` prints the tree id first and conflict
    # details after it, so its whole output can be passed as it is.
    tree = (tree_arg.strip().splitlines() or [""])[0].strip()
    try:
        names = _tree_names(tree)
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = (getattr(exc, "stderr", None) or str(exc)).strip()
        click.echo(f"Cannot read {tree or tree_arg!r} as a git tree: {detail}", err=True)
        return 2
    verdict = migration_numbering(names)
    if not verdict.files:
        click.echo(f"No numbered migrations in {tree} ({MIGRATIONS_PATH}) — nothing to check.")
        return 0
    if verdict.ok:
        count = sum(len(f) for f in verdict.files.values())
        click.echo(f"Migration numbers OK in {tree}: {count} files, highest "
                   f"{max(verdict.files):03d}, next free {verdict.next_free:03d}.")
        return 0
    try:
        landed = set(_tree_names(landed_ref))
    except (subprocess.CalledProcessError, OSError):
        landed = set()
    for line in _verdict_lines(tree, verdict, names, landed):
        click.echo(line)
    return 1


#: The first words of a schema refusal; the deploy hook matches them so a
#: crash (exit 2) is never read as a verdict.
SCHEMA_BEHIND = "schema BEHIND the code"


def _check_schema() -> int:
    """THE schema check (okuro.db.schema_check), as the deploy runs it: this
    code's migrations vs the live store, opened ``mode=ro`` — it never writes,
    migrations do. 0 = every expected table and column is there, 1 = missing
    (each named), 2 = the check could not run."""
    from okuro.db.schema_check import open_read_only, schema_drift

    from .db_helpers import default_db_path

    path = default_db_path()
    if not path.is_file():
        click.echo(f"schema check did not run: no database at {path}")
        return 2
    try:
        conn = open_read_only(path)
        try:
            drift = schema_drift(lambda sql: conn.execute(sql).fetchall())
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 — a crash is not a verdict
        click.echo(f"schema check did not run: {exc}")
        return 2
    if drift.ok:
        click.echo(drift.line())
        return 0
    for name in drift.items():
        click.echo(f"  missing: {name}")
    click.echo(drift.line())
    return 1


@click.command()
@click.option(
    "--check",
    is_flag=True,
    help="Report pending migrations without applying them (exit 1 if any pending).",
)
@click.option(
    "--check-tree",
    "tree",
    metavar="TREE-ISH",
    default=None,
    help="Check the migration NUMBERS in a git tree (commit, branch, tree id, or "
         "the output of `git merge-tree --write-tree HEAD <branch>`) without "
         "touching any database. Exit 1 on a duplicate number or a gap, naming "
         "the files and the git mv that fixes it; 2 if the tree cannot be read.",
)
@click.option(
    "--landed",
    metavar="TREE-ISH",
    default="main",
    show_default=True,
    help="With --check-tree: the tree whose migration files merged first. Of two "
         "files on one number, the one not in it is the one to rename.",
)
@click.option(
    "--check-schema",
    "check_schema",
    is_flag=True,
    help="Compare the live database with every table and column this code's "
         "migrations define, opening it READ-ONLY. Exit 0 when it carries them "
         "all, 1 when any is missing (named), 2 when the check could not run.",
)
def migrate(check: bool, tree: str | None, landed: str, check_schema: bool):
    """Apply pending database migrations (writes a pre-migration snapshot first)."""
    if tree is not None:
        raise SystemExit(_check_tree(tree, landed))
    if check_schema:
        raise SystemExit(_check_schema())

    from .db_helpers import get_db

    from okuro.db.sqlite import MigrationLockTimeout

    try:
        db = get_db()
        try:
            if check:
                # READ-ONLY, and it must stay that way: --check never takes the
                # migration lock, so asking "is anything pending?" can never
                # block behind a runner that is applying one.
                pending = db.pending_migrations()
                if pending:
                    warn(f"{len(pending)} migration(s) pending: {', '.join(pending)}")
                    raise SystemExit(1)
                ok("Database up to date")
                return
            applied = db.migrate()
        finally:
            db.close()
    except SystemExit:
        raise
    except MigrationLockTimeout as e:
        # NOT a failed migration. Another runner — typically the detached
        # post-merge auto-deploy hook — still holds the apply lock. Nothing was
        # applied and the schema is untouched, so this must not read like the
        # damage report that `fail("Migration failed")` implies.
        warn(f"Migration not attempted — {e}")
        raise SystemExit(1)
    except Exception as e:  # noqa: BLE001
        fail(f"Migration failed: {e}")
        raise SystemExit(1)

    if applied:
        ok(f"Applied {len(applied)} migration(s) — schema current")
    else:
        ok("Database already up to date")
