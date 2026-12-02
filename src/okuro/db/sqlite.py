# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: SQLite + sqlite-vec backend for okuro.db.
# index:
#   imports
#   def _dict_factory
#   def _parse_migration_number
#   def _scan_migrations
#   class MigrationNumbering / def migration_numbering  (THE duplicate+gap verdict)
#   class MigrationGapError
#   class MigrationNewerThanCodeError
#   class UnknownTableError
#   class SnapshotSchemaMismatch
#   class SnapshotTableNotSelfContained
#   class SnapshotRestoreViolation
#   def _copy_table_rows
#   def _read_snapshot_meta
#   class SQLiteDB
#     S4 store snapshots: snapshot_tables | restore_tables |
#       list_store_snapshots | _store_snapshot_dir | _prune_store_snapshots |
#       _write_sidecar | _declared_objects | _tables_referencing
# AGENT_HEADER_END -->
"""SQLite + sqlite-vec backend for okuro.db."""

import errno
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import sqlite_vec

from . import write_budget

#: How long a write on okuro's connections waits for the writer lock before
#: "database is locked". 120 s, not 30: the weekly full VACUUM
#: (okuro.system.db_vacuum) holds the lock ~90 s on a 10 GB store — measured
#: 2026-10-05, a writer on another connection waited 92.4 s — and a write must
#: outlast it rather than fail. Every okuro.db WRITE connection comes from
#: SQLiteDB._make_conn below; the other sqlite3.connect calls on okuro.db are
#: read-only (WAL readers are never blocked by a writer).
BUSY_TIMEOUT_S = 120.0
from .interface import OkuroDB

try:  # POSIX only; absence just means the apply runs unserialized.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platform
    fcntl = None  # type: ignore[assignment]

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

# Cross-process serialization of the migration APPLY. More than one runner can
# reach migrate() against the same okuro.db at the same moment — the git
# post-merge auto-deploy hook (detached), `okuro migrate`, daemon boot,
# scripts/update.sh — and each of them used to run the apply with no mutual
# exclusion at all.
_MIGRATE_LOCK_NAME = ".okuro-migrate.lock"
_MIGRATE_LOCK_TIMEOUT = 300.0   # seconds; OKURO_MIGRATE_LOCK_TIMEOUT overrides
_MIGRATE_LOCK_POLL = 0.05       # seconds between acquire attempts
_MIGRATE_LOCK_NOTICE = 0.5      # say we are waiting once the wait is visible

# S4 — per-subtask store snapshots. A subdirectory of backups/ rather than a
# filename prefix beside the pre-migration copies, because the retention rule
# differs (two per task, versus two overall) and a glob is a weak fence: task
# ids are extensible (`task-20260930-151234` is a prefix of
# `task-20260930-151234-retry`), so `store-snapshot-<task>-*` would sweep a
# sibling task's files. One directory per task makes the prune SCOPE a
# filesystem fact instead of a regex nobody re-reads.
#: Pre-migration snapshots kept (owner 2026-11-28, "keep 2"): each one is a
#: full copy of okuro.db, measured 10 x ~18-19 GB under the old rule of ten.
_PREMIG_SNAPSHOT_KEEP = 2
_PREMIG_TS_RX = re.compile(r"-(\d{8}-\d{6})\.db$")
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_STORE_SNAPSHOT_DIRNAME = "store-snapshots"
_STORE_SNAPSHOT_KEEP = 2
_STORE_SNAPSHOT_PREFIX = "store-snapshot-"
#: Written inside every sidecar so a restore needs no parallel manifest file.
_STORE_SNAPSHOT_META = "_okuro_snapshot"
_SAFE_NAME_RX = re.compile(r"[^A-Za-z0-9._-]+")

# Numeric prefixes that are intentionally absent from the on-disk migrations.
# Sprint-1 audit C: 013/014/015 were dropped during early development — the
# numbering jumps 012 → 016. Backfilling them now would change downstream
# migration ordering for users who already passed 016, so we accept the gap as
# historical debt and forbid any NEW gap that a future contributor introduces.
# When you decide to fill the gap, remove the entries here so the gap-scan
# enforces strict contiguity.
#
# 159 WAS HERE FOR ONE AFTERNOON AND IS GONE AGAIN. Two parallel branches were
# allocated 159 and 160 so they could not collide, which left the branch
# holding 160 with a real gap until the other landed — precisely the condition
# this scan exists to catch, so the scan was right and the entry was the
# exception. 159 is on disk now, so the exemption is deleted rather than left
# inert: an exemption nobody needs is one nobody notices when the number it
# covers is later renamed or dropped.
#
# The cheaper shape next time: hand a parallel branch the NEXT free number and
# renumber on merge. Two numbers handed out at once always leaves the higher
# branch with a gap it has to be excused from.
#
# 161 WAS HERE FOR ONE AFTERNOON TOO, FOR EXACTLY THAT REASON, AND IS GONE
# AGAIN. Two branches were allocated 161 (drop `roles.origin`) and 162 (the
# third structural-action kind), so the branch holding 162 had a real gap
# until 161 landed. Both are on disk now and the higher one was renumbered to
# 163 on merge — the shape the paragraph above asks for, taken on the second
# try. The exemption is deleted rather than left inert, and it did not need
# anybody to notice: `tests/db/test_migration_safety.py` fails while both the
# file and its exemption exist, so an exemption that has been overtaken
# retires itself.
#
_ALLOWED_GAPS: frozenset[int] = frozenset({13, 14, 15})

_MIGRATION_RX = re.compile(r"^(\d+)_")


class MigrationGapError(RuntimeError):
    """Raised when migrations/ has a non-contiguous numeric sequence.

    Migrations must form an unbroken sequence from min(prefix) to max(prefix).
    Anything else means a developer either renamed a file or pushed a branch
    that referenced a migration that never landed — silent skips here corrupt
    schema state for downstream users."""


class MigrationNewerThanCodeError(RuntimeError):
    """Raised when the DB has been migrated past the highest on-disk migration.

    Indicates a binary downgrade (pip install of an older okuro version) on
    a DB that was previously migrated by a newer one. Refuse to start rather
    than run old code against a future schema."""


class MigrationLockTimeout(RuntimeError):
    """Raised when another migration runner held the apply lock too long.

    NOT a damage condition. Nothing was applied and the schema is exactly as
    it was — the only correct response is to wait and re-run. It is a distinct
    class precisely so a caller can never confuse a lost race with a partial
    schema, which is the failure this whole mechanism exists to end."""


class UnknownTableError(ValueError):
    """A caller declared a table the store does not have.

    A DECLARATION bug, not a runtime fault: retrying changes nothing, so the
    dispatcher maps it to a non-recoverable failure kind. Raised before
    anything is written, so the store and the snapshot directory are
    untouched."""


class SnapshotSchemaMismatch(RuntimeError):
    """The live store's schema for a snapshotted table is no longer the
    snapshot's.

    A restore copies ROWS into a schema it was not taken against, which is how
    a column added by a later migration silently receives the old column's
    values. Refused rather than guessed at. The distinct class exists so a
    caller can tell "this snapshot does not fit" from "the restore failed"."""


class SnapshotTableNotSelfContained(RuntimeError):
    """A declared table's own schema reaches outside the declared set.

    MEASURED, not hypothetical, against a freshly migrated store: declaring
    ``agent_memory`` alone fails with ``no such table: main.agent_memory_fts``
    the moment it has a row, because its ``AFTER INSERT`` trigger maintains an
    FTS index that is a SEPARATE table. The remedy is to declare the companion
    too — ``["agent_memory", "agent_memory_fts"]`` snapshots cleanly.

    Refused rather than papered over. The two alternatives are both worse:
    carrying the companion silently would snapshot (and later RESTORE) a table
    the caller never named, and skipping the trigger would produce a sidecar
    whose schema no longer matches the store's, which the restore gate would
    then reject anyway — at recovery time, when it is too late to fix."""


class SnapshotRestoreViolation(RuntimeError):
    """The restore would orphan a foreign-key reference into a restored table.

    Checked INSIDE the transaction via ``PRAGMA foreign_key_check`` over the
    referencing tables and rolled back, so the live store is exactly as it was.
    A restored snapshot that is older than rows pointing INTO it is the shape
    this catches."""


def _copy_table_rows(
    src: sqlite3.Connection, out: sqlite3.Connection, table: str,
) -> int:
    """Copy one table's rows, COLUMN-NAMED so order cannot drift.

    ``INSERT … SELECT *`` would bind by position, which is correct only while
    both schemas agree — and the sidecar's schema is replayed from the source's
    own DDL, so they do. Naming the columns anyway costs nothing and removes
    the only way a future change to how the sidecar is built could mis-assign
    values without failing. Same shape as ``tests/live_store._copy_rows``."""
    columns = [row[1] for row in src.execute(f'PRAGMA table_info("{table}")')]
    if not columns:
        return 0
    quoted = ", ".join(f'"{c}"' for c in columns)
    marks = ", ".join("?" for _ in columns)
    rows = src.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
    if rows:
        out.executemany(
            f'INSERT INTO "{table}" ({quoted}) VALUES ({marks})', rows
        )
    return len(rows)


def _read_snapshot_meta(path: Path) -> dict:
    """The sidecar's self-description. Opened READ-ONLY, by URI.

    The manifest lives INSIDE the sidecar rather than in a JSON file beside
    it: a snapshot and a separate manifest are two files that can be moved,
    copied or pruned independently, and a restore driven by a manifest whose
    .db is a different snapshot is worse than no restore at all."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            f'SELECT key, value FROM "{_STORE_SNAPSHOT_META}"'
        ).fetchall()
    finally:
        conn.close()
    meta = {k: v for k, v in rows}
    raw = meta.get("tables") or ""
    meta["tables"] = [t for t in raw.split(",") if t]
    return meta


def _is_ledger_collision(exc: BaseException) -> bool:
    """True if this error is the ``_migrations`` ledger's own uniqueness.

    Another runner recorded the same migration name between our read and our
    write: a LOST RACE, and the other runner's apply is the one that counts.
    Any other IntegrityError came out of the migration's own SQL and is a real
    failure. Measured 2026-09-15: the manual `okuro migrate` that lost to the
    auto-deploy hook raised exactly ``UNIQUE constraint failed:
    _migrations.name`` and the old code reported it as a partial schema.
    """
    msg = str(exc)
    return "_migrations.name" in msg or ("_migrations" in msg and "UNIQUE" in msg)


def _dict_factory(cursor, row):
    # `cursor.description` is None for statements that return ZERO-COLUMN rows.
    # `PRAGMA incremental_vacuum` is the one that matters: it yields one such
    # row per page freed, so iterating the cursor IS the reclaim — and this
    # factory used to raise `TypeError: 'NoneType' object is not iterable` on
    # the first row, aborting the drain after a couple of pages. Measured on a
    # scratch store: freelist 1002 -> 1000 per call and a traceback, versus
    # 1002 -> 0 once this returns instead of raising.
    #
    # An empty dict is the honest representation of a row with no columns, and
    # no existing query is affected: every statement that returns actual
    # columns has a description.
    if cursor.description is None:
        return {}
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


def _strip_sql_comments(sql: str) -> str:
    """SQL with ``--`` line comments and ``/* */`` blocks removed.

    Exists because a migration's PROSE must not be able to change how the
    migration is executed — see ``SQLiteDB._self_manages_txn``, which routes a
    script onto the autocommit path when it finds BEGIN, PRAGMA or VIRTUAL
    TABLE, and used to find them in header comments.

    A scanner rather than a regex, because the two cases point at each other:
    ``--`` inside a string literal is DATA (role bodies in migrations 155 and
    156 are full of it, and one of them contains the literal text
    ``transform-origin``), while a quote inside a comment is not a literal at
    all. A regex that handles one mangles the other, and the mangling would be
    silent — it only changes which words the sniff can see.

    Literals are preserved intact, including doubled-quote escapes, so the
    result is still valid SQL. Newlines survive a line comment so line numbers
    hold for anything that reports them.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                if sql[i] == quote:
                    # '' / "" is an escaped quote, not the end of the literal.
                    if i + 1 < n and sql[i + 1] == quote:
                        out.append(quote * 2)
                        i += 2
                        continue
                    out.append(quote)
                    i += 1
                    break
                out.append(sql[i])
                i += 1
            continue
        if sql.startswith("--", i):
            nl = sql.find("\n", i)
            i = n if nl == -1 else nl       # keep the newline itself
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")                 # a block comment separates tokens
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_migration_number(name: str) -> int | None:
    """Return the leading numeric prefix of a migration filename, or None.

    ``012_todos.sql`` → 12. Files without a numeric prefix are ignored by
    the gap-scan but will still be applied in lexical order — this matches
    the pre-existing behaviour and avoids breaking any side-loaded test
    fixtures that drop bare ``.sql`` files into a tmp dir.
    """
    m = _MIGRATION_RX.match(name)
    if not m:
        return None
    return int(m.group(1))


def _scan_migrations(directory: Path) -> list[tuple[int | None, Path]]:
    """Return ``[(numeric_prefix or None, path)]`` sorted by filename.

    Lexical sort matches the historical apply order — the numeric prefix is
    purely a contiguity check, not an ordering key.
    """
    return [(_parse_migration_number(p.name), p) for p in sorted(directory.glob("*.sql"))]


@dataclass(frozen=True)
class MigrationNumbering:
    """The runner's verdict on a set of migration file names.

    ``files`` maps every number to the files holding it; ``duplicates`` is the
    subset held by more than one file; ``missing`` the numbers between the
    lowest and the highest that no file holds, ``_ALLOWED_GAPS`` excused.
    """

    files: dict[int, tuple[str, ...]]
    duplicates: dict[int, tuple[str, ...]]
    missing: tuple[int, ...]

    @property
    def ok(self) -> bool:
        return not self.duplicates and not self.missing

    @property
    def next_free(self) -> int | None:
        """The number the next new migration takes: one above the highest."""
        return max(self.files) + 1 if self.files else None


def migration_numbering(names: Iterable[str]) -> MigrationNumbering:
    """Duplicate numbers and gaps in ``names`` — ONE implementation (2026-10-20).

    ``db.migrate()`` refuses a directory on this verdict (``_check_gap``), and
    so do the two guards that run before the runner ever sees a tree:
    ``okuro migrate --check-tree`` is called by the pre-merge-commit hook on the
    tree a merge is about to commit, and by ``okuro-deploy`` on HEAD before it
    applies or restarts anything. A guard with its own copy of the rule is how
    a guard and the runner come to disagree.

    WHY BEFORE THE RUNNER. Git merges two differently named files without a
    conflict, so two branches that each took the next free number merge
    cleanly into a tree the runner refuses. Measured 2026-10-19 16:26:
    feat/sources-lifecycle merged main into itself and held
    221_mcp_relay_sessions.sql AND 221_sources_deleted_at.sql.

    Only ``*.sql`` names count, as in ``_scan_migrations``; names without a
    numeric prefix are applied by the runner but take no part in the scan.
    """
    grouped: dict[int, list[str]] = {}
    for name in names:
        if not name.endswith(".sql"):
            continue
        num = _parse_migration_number(name)
        if num is not None:
            grouped.setdefault(num, []).append(name)
    files = {n: tuple(sorted(grouped[n])) for n in sorted(grouped)}
    missing: tuple[int, ...] = ()
    if files:
        span = set(range(min(files), max(files) + 1)) - _ALLOWED_GAPS
        missing = tuple(sorted(span - set(files)))
    return MigrationNumbering(
        files=files,
        duplicates={n: f for n, f in files.items() if len(f) > 1},
        missing=missing,
    )


class SQLiteDB(OkuroDB):
    """SQLite backend with sqlite-vec for vector search.

    Thread-safe: each thread gets its own connection via threading.local.
    All connections share the same PRAGMAs and sqlite-vec extension.
    """

    def __init__(self, db_path: str | Path):
        self._path = str(db_path)
        self._local = threading.local()

    def _make_conn(self) -> sqlite3.Connection:
        """Create and configure a new connection for the current thread."""
        # isolation_level=None: autocommit. We take the writer lock
        # explicitly via self.write() / self.transaction() when atomicity
        # matters. Stops implicit DEFERRED transactions from silently
        # holding the writer lock across slow work (e.g. an HTTP embed
        # call between DELETE and INSERT).
        # THE WRITE SEAM (okuro.keyring.write_seam): every INSERT / UPDATE /
        # REPLACE on this connection has its string parameters redacted, so
        # no caller — MCP, web, CLI, daemon — stores a keyring secret value.
        from okuro.keyring.write_seam import RedactingConnection

        # uri=True: SQLITE_OPEN_URI on THIS connection is what lets an
        # ``ATTACH 'file:<path>?mode=ro'`` (restore_tables) be read as a URI.
        # Without it the URI is a literal filename and the attach fails with
        # "unable to open database" — unless the sqlite library happens to be
        # built with SQLITE_USE_URI=1. Distro builds are; uv's standalone
        # CPython (bundled sqlite 3.50.4) is not. A plain path — anything not
        # starting with "file:" — is opened exactly as before.
        conn = sqlite3.connect(
            self._path, isolation_level=None, timeout=BUSY_TIMEOUT_S,
            factory=RedactingConnection, uri=True,
        )
        conn.row_factory = _dict_factory
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_S * 1000)}")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA wal_autocheckpoint=1000")
        # THE SENTINELS BEHIND agent_events' TWO SCHEMA GUARDS (migration 136):
        # okuro_distill_gate_armed for BEFORE DELETE, okuro_trace_upsert_armed
        # for BEFORE INSERT onto an existing uuid. Both ship DISARMED; the
        # retention gate and the four trace ingesters arm their own around the
        # one statement each is entitled to.
        #
        # The INSERT guard exists because `INSERT OR REPLACE` resolves a
        # conflict by DELETING the existing row, and with recursive_triggers
        # OFF — the SQLite default — that delete fires no DELETE trigger at
        # all. Measured: it drove an agent_events row straight past the
        # retention guard and left the FTS index in a state where FTS5's own
        # integrity-check passes while a content read raises "database disk
        # image is malformed".
        #
        # Turning recursive_triggers ON was tried first and REVERTED. It does
        # close that path, but it is not safe on this schema: two triggers
        # (artifacts_touch_updated_at, knowledge_saved_queries_touch_updated_at)
        # are AFTER UPDATE triggers that UPDATE their own table, which recurse
        # to the depth limit once the pragma is on — 16 failures and 3 errors
        # across artifacts, memory and orchestrator. The trigger bodies were
        # read to establish that, after an earlier pass checked only trigger
        # headers and wrongly reported the schema recursion-free.
        #
        # A raw sqlite3 shell cannot define either function, so nothing it
        # issues against agent_events even compiles.
        #
        # NOT a security boundary against okuro's own Python — any code can
        # arm a flag. They separate a deliberate delete or upsert from an
        # accidental one, and they close non-Python writers absolutely.
        #
        # Registered ONCE, each reading a thread-local flag, rather than
        # re-registered per call: sqlite3 refuses create_function while an
        # unconsumed cursor is live on the connection, and okuro's row factory
        # leaves statements active routinely.
        from .sentinels import register_all

        register_all(conn)
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._make_conn()
            self._local.conn = c
        return c

    def execute(self, sql: str, params: tuple = ()) -> Any:
        return self.conn.execute(sql, params)

    def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        return self.conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        return self.conn.execute(sql, params).fetchall()

    def executemany(self, sql: str, params_list: list[tuple]) -> None:
        # Under isolation_level=None each executemany row would autocommit
        # individually. Wrap in one writer transaction for batch atomicity.
        with self.write():
            self.conn.executemany(sql, params_list)

    @contextmanager
    def write(self):
        """Take the writer lock and commit on exit.

        Use this for any multi-statement DML that must be atomic. Single
        DML statements autocommit under isolation_level=None — no wrapper
        needed.

        EVERY HOLD IS CHARGED TO A PROCESS-WIDE DUTY BUDGET, and a caller
        that has drained its burst sleeps here — after COMMIT, never inside
        the transaction. A forced trace re-index held this lock for 97.2% of
        its wall time in 4 ms-apart bursts; no single hold was long, but the
        lock was never free long enough for SQLite's 100 ms backoff to land
        in, and a supervised daemon task timed out at 30 s and crash-looped.
        See :mod:`okuro.db.write_budget` for the measurement.
        """
        self.conn.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            # Charge in `finally` so a rolled-back transaction still pays for
            # the time it held the lock — it blocked other writers exactly as
            # a successful one would.
            pause = write_budget.charge(time.monotonic() - started)
        # Unreachable on the exception path: the `raise` above runs after
        # `finally`. An error should surface now, not one sleep later.
        if pause:
            time.sleep(pause)

    @contextmanager
    def transaction(self):
        """Backwards-compatible alias for write()."""
        with self.write() as conn:
            yield conn

    # ------------------------------------------------------------------
    # Migration safety helpers
    # ------------------------------------------------------------------

    def _ensure_migrations_table(self) -> None:
        """Create or upgrade ``_migrations`` to the 3-column schema.

        Pre-Sprint-1C the table was ``(name, applied_at)``. We add
        ``code_version`` as a NULL-default column so legacy rows survive
        the upgrade — they keep NULL, new rows record ``okuro.__version__``.
        """
        # Create with the new shape if it doesn't exist.
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS _migrations ("
            "name TEXT PRIMARY KEY, "
            "applied_at TEXT DEFAULT (datetime('now')), "
            "code_version TEXT"
            ")"
        )
        # Upgrade legacy 2-column tables: add code_version if missing.
        cols = {
            row["name"]
            for row in self.fetchall("PRAGMA table_info(_migrations)")
        }
        if "code_version" not in cols:
            self.conn.execute("ALTER TABLE _migrations ADD COLUMN code_version TEXT")

    def _check_gap(
        self,
        scanned: list[tuple[int | None, Path]],
        migrations_dir: Path,
    ) -> None:
        """Raise MigrationGapError if numbered migrations are non-contiguous
        or two files share a number.

        The verdict is :func:`migration_numbering` — the same function the
        pre-merge and deploy guards run, so they refuse exactly what this does.
        """
        verdict = migration_numbering(p.name for _, p in scanned)
        if verdict.ok:
            return
        file_list = "\n  ".join(p.name for _, p in scanned)
        problems: list[str] = []
        if verdict.missing:
            problems.append(
                f"missing migration numbers: {', '.join(f'{n:03d}' for n in verdict.missing)}"
            )
        if verdict.duplicates:
            problems.append(
                f"duplicate migration numbers: {', '.join(f'{n:03d}' for n in verdict.duplicates)}"
            )
        hint = (
            ".\nAdd the missing files (or register the gap in "
            "okuro.db.sqlite._ALLOWED_GAPS if intentional).\n"
        )
        if verdict.duplicates:
            hint += (
                "Two files on one number: next free number at merge; whoever "
                "merges second renames (`okuro migrate --check-tree HEAD` "
                "prints the git mv).\n"
            )
        raise MigrationGapError(
            f"Migration sequence in {migrations_dir} is broken — "
            + "; ".join(problems)
            + hint
            + f"Files on disk:\n  {file_list}"
        )

    def _check_db_not_newer(
        self,
        applied: set[str],
        scanned: list[tuple[int | None, Path]],
    ) -> None:
        """Raise if the DB has been migrated past anything on disk.

        Compares the maximum numeric prefix recorded in ``_migrations``
        against the maximum numeric prefix on disk. If the DB is ahead, a
        downgrade has happened — running the older binary's migrate path
        against the newer schema is unsafe."""
        disk_nums = [n for n, _ in scanned if n is not None]
        if not disk_nums:
            return
        disk_max = max(disk_nums)
        applied_nums = [
            n for n in (_parse_migration_number(name) for name in applied) if n is not None
        ]
        if not applied_nums:
            return
        db_max = max(applied_nums)
        if db_max > disk_max:
            raise MigrationNewerThanCodeError(
                f"Database has been migrated by a newer okuro "
                f"(max applied: {db_max:03d}; this binary knows up to {disk_max:03d}). "
                "Upgrade okuro or restore a backup."
            )

    # ------------------------------------------------------------------
    # Cross-process migration lock
    # ------------------------------------------------------------------

    def _lock_path(self) -> Path:
        return Path(self._path).parent / _MIGRATE_LOCK_NAME

    @staticmethod
    def _lock_holder(fh) -> str:
        """Describe whoever wrote the lock file, for the waiting message."""
        try:
            fh.seek(0)
            raw = fh.read(200).strip()
        except OSError:
            raw = ""
        if not raw:
            return "pid unknown, since unknown"
        parts = raw.split(None, 1)
        return f"pid {parts[0]}, since {parts[1] if len(parts) > 1 else 'unknown'}"

    @contextmanager
    def _migration_lock(self, timeout: float | None = None):
        """Hold an exclusive cross-process lock for the duration of the apply.

        WHY A LOCK FILE AND NOT ``BEGIN IMMEDIATE`` ON THE LEDGER. The apply
        path cannot live inside one SQL transaction: ``executescript()``
        COMMITs before it runs, and the table-rebuild migrations (063 and its
        kind) use ``PRAGMA foreign_keys=OFF``, which SQLite ignores inside a
        transaction. A SQL writer lock therefore cannot span the thing that
        needs serializing. ``flock`` is orthogonal to SQLite's own locking,
        covers the whole apply including the snapshot, and the kernel releases
        it when the holder dies — so a killed runner leaves no stale lock to
        clean up, which a pid file or a lock ROW would.

        Fails OPEN: if the platform has no ``fcntl`` or the directory is not
        writable, the apply proceeds unserialized rather than refusing to
        boot. The ledger re-check inside ``_apply_pending`` still catches the
        collision on that path.
        """
        import logging
        log = logging.getLogger("okuro.db.sqlite")

        if fcntl is None or str(self._path) == ":memory:":
            yield None
            return

        if timeout is None:
            try:
                timeout = float(
                    os.environ.get("OKURO_MIGRATE_LOCK_TIMEOUT", _MIGRATE_LOCK_TIMEOUT)
                )
            except ValueError:
                timeout = _MIGRATE_LOCK_TIMEOUT

        path = self._lock_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "a+")
        except OSError as exc:
            log.warning(
                "migration lock unavailable at %s (%s) — applying unserialized",
                path, exc,
            )
            yield None
            return

        deadline = time.monotonic() + timeout
        notice_at = time.monotonic() + _MIGRATE_LOCK_NOTICE
        announced = False
        try:
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                now = time.monotonic()
                if not announced and now >= notice_at:
                    log.warning(
                        "another migration runner holds the lock (%s) — waiting "
                        "up to %.0fs; nothing has been applied by this process",
                        self._lock_holder(fh), timeout,
                    )
                    announced = True
                if now >= deadline:
                    raise MigrationLockTimeout(
                        f"another migration runner has held the migration lock for "
                        f"more than {timeout:.0f}s ({self._lock_holder(fh)}). "
                        "NOTHING was applied and the schema is unchanged — re-run "
                        "when that runner finishes, or raise "
                        "OKURO_MIGRATE_LOCK_TIMEOUT."
                    )
                time.sleep(_MIGRATE_LOCK_POLL)

            # Stamp identity so the next waiter can name us.
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(
                    f"{os.getpid()} "
                    f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}\n"
                )
                fh.flush()
            except OSError:
                pass

            yield fh
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()

    def migration_health(self, migrations_dir: Path | None = None) -> dict[str, Any]:
        """Return a snapshot of migration state for diagnostics.

        Doctor probes call this — it never raises; it reports.
        Keys:
          - ``disk_max``: highest numeric prefix on disk (None if none)
          - ``db_max``: highest numeric prefix recorded in _migrations
          - ``gap_detected``: bool — True if a non-allowed gap exists
          - ``missing``: sorted list[int] of missing numbers (excluding allowed)
          - ``allowed_gaps``: sorted list[int] of registered intentional gaps
          - ``newer_than_code``: bool — True if db_max > disk_max
          - ``code_versions``: dict[name, code_version] from _migrations
        """
        directory = migrations_dir or MIGRATIONS_DIR
        scanned = _scan_migrations(directory)
        verdict = migration_numbering(p.name for _, p in scanned)
        disk_max = max(verdict.files) if verdict.files else None
        missing = list(verdict.missing)

        try:
            self._ensure_migrations_table()
            rows = self.fetchall("SELECT name, code_version FROM _migrations")
        except sqlite3.DatabaseError:
            rows = []

        applied_nums = [
            n
            for n in (_parse_migration_number(r["name"]) for r in rows)
            if n is not None
        ]
        db_max = max(applied_nums) if applied_nums else None
        return {
            "disk_max": disk_max,
            "db_max": db_max,
            "gap_detected": bool(missing),
            "missing": missing,
            "allowed_gaps": sorted(_ALLOWED_GAPS),
            "newer_than_code": (
                db_max is not None and disk_max is not None and db_max > disk_max
            ),
            "code_versions": {r["name"]: r["code_version"] for r in rows},
        }

    def pending_migrations(self, migrations_dir: Path | None = None) -> list[str]:
        """Names of on-disk migrations not yet applied — READ-ONLY.

        Diffs the migrations directory against the ``_migrations`` table and
        returns the unapplied names. Never applies anything (unlike
        ``migrate()``), so health checks can report drift without the side
        effect of mutating the schema. Does not run migrate()'s gap/newer
        safety checks — those gate the *apply*, which this never does.
        """
        directory = migrations_dir or MIGRATIONS_DIR
        scanned = _scan_migrations(directory)
        try:
            self._ensure_migrations_table()
            applied = {
                r["name"] for r in self.fetchall("SELECT name FROM _migrations")
            }
        except sqlite3.DatabaseError:
            applied = set()
        return [mig.name for (_num, mig) in scanned if mig.name not in applied]

    # ------------------------------------------------------------------
    # migrate()
    # ------------------------------------------------------------------

    def migrate(
        self,
        migrations_dir: Path | None = None,
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """Run pending SQL migrations.

        Safety checks performed BEFORE applying anything:
          1. Numeric prefixes form a contiguous sequence (modulo
             ``_ALLOWED_GAPS``). Otherwise raise ``MigrationGapError``.
          2. The DB has not been migrated past the highest on-disk
             migration. Otherwise raise ``MigrationNewerThanCodeError``.

        Each newly applied migration records ``okuro.__version__`` into
        ``_migrations.code_version`` so future agents can answer "which
        binary applied this row?".

        CONCURRENCY. Several callers reach this method against one okuro.db —
        the detached post-merge auto-deploy hook, ``okuro migrate``, daemon
        boot, ``scripts/update.sh``. The apply therefore runs under a
        cross-process lock, and "pending" is re-read INSIDE that lock: the
        answer computed before it is stale by construction. A runner that
        loses the race finds nothing pending and returns ``[]`` — success, not
        failure. Measured 2026-09-15: without this, the loser's ledger INSERT
        raised ``UNIQUE constraint failed: _migrations.name`` and was reported
        to the operator as a partial schema with an instruction to restore a
        backup, while the winner had applied the migration cleanly.

        ``timeout`` bounds the wait for that lock in seconds (default 300, or
        ``OKURO_MIGRATE_LOCK_TIMEOUT``). Exceeding it raises
        ``MigrationLockTimeout`` with NOTHING applied."""
        directory = migrations_dir or MIGRATIONS_DIR

        # Lazy import — avoids a circular import at module load time and
        # keeps this file standalone-importable for tests that stub the
        # version.
        from okuro import __version__ as code_version

        self._ensure_migrations_table()

        scanned = _scan_migrations(directory)
        self._check_gap(scanned, directory)

        applied = {
            r["name"]
            for r in self.fetchall("SELECT name FROM _migrations")
        }
        self._check_db_not_newer(applied, scanned)

        # Cheap pre-check OUTSIDE the lock. The overwhelmingly common call is
        # a no-op — every daemon boot makes one — and a no-op must not queue
        # behind somebody else's 14-minute table rebuild. Nothing is DECIDED
        # here; everything is re-read under the lock.
        if all(mig.name in applied for (_num, mig) in scanned):
            return []

        with self._migration_lock(timeout):
            # RE-READ under the lock. This is the check-then-act gap closed:
            # between the pre-check above and this line another runner may
            # have applied all of it.
            applied = {
                r["name"]
                for r in self.fetchall("SELECT name FROM _migrations")
            }
            self._check_db_not_newer(applied, scanned)
            pending = [
                (num, mig) for (num, mig) in scanned if mig.name not in applied
            ]

            if not pending:
                import logging
                logging.getLogger("okuro.db.sqlite").info(
                    "migrations already applied by another runner — nothing to do"
                )
                return []

            # Pre-migration snapshot. On an UPGRADE (the DB already carries
            # applied migrations) take a portable, WAL-consistent online copy
            # of the live DB before mutating schema. This is the recovery net
            # for a half-applied table-rebuild — e.g. 063's PRAGMA
            # foreign_keys=OFF + DROP/RENAME, which by SQLite rule cannot run
            # inside a transaction. Best-effort: a fresh install (no prior
            # migrations) has nothing to lose, and a snapshot failure must
            # never block boot.
            #
            # It sits INSIDE the lock and AFTER the re-check on purpose: the
            # loser of a race used to write a full second copy of the DB for
            # work it was never going to do.
            if applied:
                self._snapshot_before_migrate(pending)

            newly_applied = self._apply_pending(pending, code_version)

        # Realign vec_* tables with the active embedding tier dim. Migrations
        # 001/002/etc declare ``float[384]`` — the pre-Qwen3 default — so a
        # fresh install lands with the wrong dim for any tier ≠ low. Safe
        # mode (empty_only) skips tables with rows so an upgrade install with
        # the embed service still booting can't wipe existing vectors. The
        # manual CLI (``python -m okuro.embed.repair``) handles those.
        if newly_applied:
            try:
                from okuro.embed.repair import ensure_vec_dims
                ensure_vec_dims(empty_only=True)
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger("okuro.db.sqlite").warning(
                    "post-migrate ensure_vec_dims skipped (%s) — run "
                    "`python -m okuro.embed.repair` manually",
                    exc,
                )

        return newly_applied

    def _safe_rollback(self) -> None:
        """Leave the connection usable after a failed apply."""
        try:
            self.conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def _report_partial_schema(self, mig: Path) -> None:
        """The ONLY place that says the schema may be partial.

        It fires when the migration's OWN SQL raised inside the apply and the
        rollback state is genuinely unknown. A ledger collision and a lock
        timeout must never reach here: both mean somebody else did the work
        correctly, and telling the operator to restore a backup over them is
        how a clean deploy came to look like data damage."""
        import logging
        logging.getLogger("okuro.db.sqlite").error(
            "migration %s FAILED — schema may be partial; restore the "
            "pre-migration snapshot from %s",
            mig.name, self._backup_dir(),
        )

    def _apply_pending(self, pending: list, code_version: str) -> list[str]:
        """Apply each pending migration. Call with the migration lock HELD.

        Three outcomes per migration, and they are kept apart deliberately:
          * applied        — recorded in ``_migrations``, added to the result
          * already there  — another runner won; skipped, and that is success
          * SQL raised     — partial-schema report, then re-raise to the caller
        """
        import logging
        log = logging.getLogger("okuro.db.sqlite")

        newly_applied: list[str] = []
        for _num, mig in pending:
            # Ledger check against the LIVE table, not a set read earlier.
            # Under the lock this cannot change; without one (no fcntl, or an
            # unwritable directory) this is the last guard that stops a lost
            # race from being reported as damage.
            if self.fetchone("SELECT 1 FROM _migrations WHERE name = ?", (mig.name,)):
                log.info(
                    "migration %s already applied by another runner — skipped",
                    mig.name,
                )
                continue

            sql = mig.read_text()
            try:
                if self._self_manages_txn(sql):
                    # Migration controls its own atomicity: explicit
                    # BEGIN/COMMIT, a PRAGMA-based table rebuild (no-op inside
                    # a txn), or a virtual-table create. Run as authored, then
                    # record. (CREATE TRIGGER bodies contain BEGIN…END and are
                    # caught here too — running them as authored is correct.)
                    self.conn.executescript(sql)
                    self.conn.execute(
                        "INSERT INTO _migrations (name, code_version) VALUES (?, ?)",
                        (mig.name, code_version),
                    )
                else:
                    # Plain DDL with no transaction control. Wrap the body AND
                    # the _migrations marker in ONE atomic script so a
                    # mid-script failure leaves neither partial schema nor an
                    # orphan marker, and so a name collision on the marker
                    # rolls the body back with it. executescript() COMMITs
                    # first (a no-op under autocommit), then runs our
                    # BEGIN…COMMIT.
                    name_lit = mig.name.replace("'", "''")
                    ver_lit = code_version.replace("'", "''")
                    self.conn.executescript(
                        "BEGIN;\n" + sql + "\nINSERT INTO _migrations "
                        f"(name, code_version) VALUES ('{name_lit}', '{ver_lit}');"
                        "\nCOMMIT;"
                    )
            except sqlite3.IntegrityError as exc:
                if _is_ledger_collision(exc):
                    # A LOST RACE, not damage. The other runner's apply stands.
                    self._safe_rollback()
                    log.info(
                        "migration %s already applied by another runner "
                        "(ledger collision) — skipped",
                        mig.name,
                    )
                    continue
                # Some OTHER uniqueness — it came out of the migration's SQL.
                self._safe_rollback()
                self._report_partial_schema(mig)
                raise
            except Exception:
                # Leave the connection usable, then surface which migration
                # broke and where the snapshot is. Re-raise — the caller
                # (daemon boot wrapper / doctor) decides whether to continue;
                # the boot wrapper already fails open.
                self._safe_rollback()
                self._report_partial_schema(mig)
                raise
            newly_applied.append(mig.name)
        return newly_applied

    @staticmethod
    def _self_manages_txn(sql: str) -> bool:
        """True if a migration must run via raw executescript (autocommit).

        Three cases run as authored rather than inside an injected
        transaction:
          * explicit ``BEGIN``/``COMMIT`` in the script (already atomic) —
            also matches CREATE TRIGGER ``BEGIN…END`` bodies, which is fine
          * ``PRAGMA`` statements (e.g. foreign_keys=OFF for SQLite's
            table-rebuild procedure, which is ignored inside a transaction)
          * ``VIRTUAL TABLE`` creation (vec0 / FTS5) — kept on the
            as-authored path to avoid any in-transaction edge case
        Everything else is plain DDL we wrap in one atomic script.

        THE SNIFF READS STATEMENTS, NOT PROSE. It used to read the whole file
        text, so a migration whose HEADER merely mentioned one of these words
        was routed onto the autocommit path — where the body and the
        ``_migrations`` marker are two separate statements, and a crash
        between them leaves a migration that has already run with no ledger
        row. The next boot re-runs it forever on whatever error its first
        statement raises the second time.

        Migration 162 is how this was found: its header explains why the
        column carries no PRAGMA-visible constraint, and saying the word cost
        it its atomicity. Four already-applied migrations (038, 039, 059, 098)
        were mis-routed the same way and nobody noticed, because the crash
        window is small and a fresh install is the only place they still run.

        So comments are stripped before the words are looked for. A migration
        that really needs autocommit still says so in a STATEMENT, which is
        the only place the requirement can actually come from.
        """
        lowered = _strip_sql_comments(sql).lower()
        return "begin" in lowered or "pragma" in lowered or "virtual table" in lowered

    def _backup_dir(self) -> Path:
        from .engine import backup_root

        return backup_root(Path(self._path).parent)

    def _snapshot_before_migrate(self, pending: list) -> None:
        """Online-copy the live DB to backups/ before applying migrations.

        Uses the sqlite3 backup API (WAL-consistent, no checkpoint needed).
        Best-effort — logs and proceeds on failure so boot is never blocked.
        """
        import logging
        import os
        log = logging.getLogger("okuro.db.sqlite")
        # Avoid a redundant full-DB copy when the caller (e.g. scripts/update.sh)
        # has ALREADY taken a pre-update backup. On a multi-GB DB the duplicate
        # snapshot doubles the disk hit per update.
        if os.environ.get("OKURO_SKIP_PREMIG_SNAPSHOT") == "1":
            log.info("premig snapshot skipped (OKURO_SKIP_PREMIG_SNAPSHOT=1 — "
                     "caller already backed up)")
            return
        try:
            src = Path(self._path)
            if str(src) == ":memory:" or not src.exists():
                return
            bdir = self._backup_dir()
            bdir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            lo = pending[0][1].name.split("_")[0]
            hi = pending[-1][1].name.split("_")[0]
            dest_path = bdir / f"okuro-premig-{lo}-to-{hi}-{ts}.db"
            dest = sqlite3.connect(str(dest_path))
            try:
                with dest:
                    self.conn.backup(dest)
            finally:
                dest.close()
            log.info("pre-migration snapshot written: %s", dest_path)
            self._prune_backups(bdir, protect=dest_path)
        except Exception as exc:  # noqa: BLE001
            log.error(
                "pre-migration snapshot FAILED (%s) — proceeding WITHOUT a "
                "backup; restore manually if migration corrupts the DB", exc
            )

    @staticmethod
    def _premig_age_key(p: Path) -> tuple[str, str]:
        """Sort key = the snapshot's TIME, never its migration number.

        Names are ``okuro-premig-<lo>-to-<hi>-<YYYYmmdd-HHMMSS>.db``: a name
        sort orders by migration number, so 1000 lands before 292 and a
        migration merged late (a lower number applied after a higher one)
        lands among the oldest. A name without the stamp falls back to mtime.
        """
        m = _PREMIG_TS_RX.search(p.name)
        if m:
            return (m.group(1), p.name)
        try:
            ts = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
        except OSError:
            return ("", p.name)
        return (ts.strftime("%Y%m%d-%H%M%S"), p.name)

    @staticmethod
    def _prune_backups(
        bdir: Path, keep: int = _PREMIG_SNAPSHOT_KEEP,
        protect: Path | None = None,
    ) -> None:
        """Keep the newest ``keep`` pre-migration snapshots, by time.

        ``protect`` (the snapshot just written) always survives and counts
        toward ``keep``. A pruned snapshot takes its ``-wal``/``-shm``/
        ``-journal`` sidecars with it, and sidecars whose ``.db`` is already
        gone are removed: opening a snapshot read-only creates them, and the
        old glob left them behind on every prune. Nothing else in ``bdir``
        (full pre-update backups, store-snapshots/) is touched.
        """
        try:
            keep = max(int(keep), 1)
            snaps = sorted(bdir.glob("okuro-premig-*.db"),
                           key=SQLiteDB._premig_age_key)
            kept: list[Path] = []
            if protect is not None and Path(protect) in snaps:
                kept.append(Path(protect))
            for p in reversed(snaps):
                if len(kept) >= keep:
                    break
                if p not in kept:
                    kept.append(p)
            for old in snaps:
                if old in kept:
                    continue
                old.unlink(missing_ok=True)
                for suffix in _SQLITE_SIDECARS:
                    Path(f"{old}{suffix}").unlink(missing_ok=True)
            for suffix in _SQLITE_SIDECARS:
                for side in bdir.glob(f"okuro-premig-*.db{suffix}"):
                    base = side.with_name(side.name[: -len(suffix)])
                    if not base.exists():
                        side.unlink(missing_ok=True)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # S4 — declared-table store snapshots
    # ------------------------------------------------------------------
    #
    # WHY NOT ``_snapshot_before_migrate``. That one copies the WHOLE store,
    # which is the right net for a migration (a migration may touch anything)
    # and the wrong one per subtask: the live store measured 9.57 GB on
    # 2026-09-18, and a full copy per dispatch is the disk cost that filled
    # the root filesystem and halted that session. A subtask that declares
    # which tables it writes gets a sidecar holding exactly those, which is
    # also exactly what a restore needs.
    #
    # The two mechanisms SHARE what they should: the backups directory, the
    # UTC-timestamped name, the ``flock`` migration lock around any write to
    # the live store, and the rule that a prune only ever deletes inside its
    # own scope. They differ where the cost differs: retention is two per task
    # rather than ten overall, and a snapshot FAILURE here is fatal to the
    # caller instead of best-effort, because the caller asked for protection
    # before mutating and running unprotected is the thing it asked to avoid.

    def _store_snapshot_dir(self, dest_dir: str | Path | None = None) -> Path:
        """Where sidecars live. Explicit argument wins, then the env override."""
        if dest_dir:
            return Path(dest_dir)
        env = os.environ.get("OKURO_STORE_SNAPSHOT_DIR")
        if env:
            return Path(env)
        return self._backup_dir() / _STORE_SNAPSHOT_DIRNAME

    @staticmethod
    def _safe_name(value: str) -> str:
        """A path-safe rendering of a task / subtask id.

        Ids are already constrained (``_TASK_ID_RE`` in the API, dotted
        numbers for subtasks), so in practice this is the identity function —
        it is here because the value lands in a FILE PATH and an id is not the
        place to learn that a separator leaked in."""
        return _SAFE_NAME_RX.sub("-", str(value or "")).strip("-") or "unnamed"

    def _table_names(self) -> set[str]:
        return {
            row["name"] for row in self.fetchall(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    def _declared_objects(self, tables: "Sequence[str]") -> list[dict]:
        """Every schema object the given tables own, tables first.

        Indexes and triggers are carried so the sidecar is a real copy of the
        schema rather than a bag of columns — ``CREATE TABLE … AS SELECT``
        would have lost the constraints that make a restore verifiable.
        ``sqlite_autoindex_*`` rows carry no SQL and are correctly skipped:
        they are implied by the table's own DDL."""
        order = {"table": 0, "view": 1, "index": 2, "trigger": 3}
        rows = [
            row for row in self.fetchall(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
            )
            if row["tbl_name"] in set(tables)
        ]
        rows.sort(key=lambda r: (order.get(r["type"], 9), r["name"]))
        return rows

    def snapshot_tables(
        self,
        tables: "Sequence[str]",
        label: str,
        *,
        group: str = "",
        keep: int = _STORE_SNAPSHOT_KEEP,
        dest_dir: str | Path | None = None,
    ) -> dict:
        """Write ONE sidecar sqlite file holding only ``tables``.

        Args:
            tables: table names to carry, schema AND rows. Empty is a no-op
                returning ``None`` — an undeclared subtask must cost nothing.
            label: goes in the filename. The dispatcher passes
                ``"<task_id>-<subtask_id>"``, so the file reads
                ``store-snapshot-<task>-<subtask>-<ts>.db`` as specified.
            group: the prune SCOPE, one directory. The dispatcher passes the
                task id, which is what "keep two per task" means.
            keep: how many sidecars survive in ``group``. Pruning never looks
                outside that directory.
            dest_dir: override the location (tests, and an operator who wants
                the sidecar off the root filesystem).

        Returns:
            ``{"path", "tables", "bytes", "rows"}`` — ``rows`` is per table.

        Raises:
            UnknownTableError: a declared table is not in the store. Nothing
                is written; the check runs before the directory is created.
            OSError / sqlite3.Error: the write failed. Propagated, NOT
                swallowed — see the section comment above.

        The SOURCE is opened READ-ONLY BY URI and never ``ATTACH``ed, which is
        the rule ``tests/live_store.py`` established for the same operation:
        the sidecar is the only write handle this takes, so whatever goes
        wrong here cannot go wrong on the store being protected.
        """
        wanted = [t for t in (tables or []) if str(t).strip()]
        if not wanted:
            return {}

        src_path = Path(self._path)
        if str(src_path) == ":memory:" or not src_path.exists():
            raise OSError(f"cannot snapshot a store that is not on disk: {self._path}")

        present = self._table_names()
        missing = [t for t in wanted if t not in present]
        if missing:
            raise UnknownTableError(
                f"declared table(s) not in the store: {', '.join(sorted(missing))}. "
                f"Nothing was snapshotted. Fix the declaration — a retry "
                f"cannot make a table appear."
            )

        objects = self._declared_objects(wanted)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        base = self._store_snapshot_dir(dest_dir)
        bdir = base / self._safe_name(group) if group else base
        bdir.mkdir(parents=True, exist_ok=True)
        dest_path = bdir / f"{_STORE_SNAPSHOT_PREFIX}{self._safe_name(label)}-{ts}.db"

        # UNDER THE MIGRATION LOCK, the same one _snapshot_before_migrate is
        # called inside. A migration applying WHILE the sidecar is built would
        # be read half-applied: the DDL is copied first and the rows after, so
        # a table rebuilt in between yields a sidecar whose schema matches
        # neither the before nor the after. The restore gate would catch that
        # — at recovery time, which is exactly when it is too late. Migrations
        # are rare and the lock is free almost always, so the cost of holding
        # it here is a few microseconds per dispatch; the cost of not holding
        # it is a snapshot that silently cannot be restored.
        #
        # A timeout raises MigrationLockTimeout, which the dispatcher treats
        # as `infra` — recoverable, because a migration that is still running
        # will finish.
        with self._migration_lock():
            return self._write_sidecar(
                src_path, dest_path, bdir, wanted, objects, label, group, keep,
            )

    def _write_sidecar(
        self, src_path: Path, dest_path: Path, bdir: Path,
        wanted: list, objects: list, label: str, group: str, keep: int,
    ) -> dict:
        """Build one sidecar. Call with the migration lock HELD."""
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        out = sqlite3.connect(str(dest_path))
        rows_per_table: dict[str, int] = {}
        try:
            out.enable_load_extension(True)
            sqlite_vec.load(out)
            out.enable_load_extension(False)
            # THE SIDECAR IS THE SAME KIND OF DATABASE THE STORE IS. Without
            # this, snapshotting `agent_events` dies on the first row with
            # "no such function: okuro_trace_upsert_armed": its BEFORE INSERT
            # guard calls a sentinel that only ever existed on okuro's own
            # connections (see _make_conn), and a bare sqlite3.connect has
            # never heard of it. Registering the same set here rather than
            # naming the two functions means a sentinel added later works in
            # a sidecar on the day it is added.
            from .sentinels import register_all

            register_all(out)
            out.execute("PRAGMA foreign_keys=OFF")
            for obj in objects:
                try:
                    out.execute(obj["sql"])
                except sqlite3.Error as exc:
                    raise SnapshotTableNotSelfContained(
                        f"{obj['type']} {obj['name']} (on {obj['tbl_name']}) "
                        f"could not be recreated in the snapshot: {exc}. "
                        f"Declared tables were {', '.join(wanted)}."
                    ) from exc
            for table in wanted:
                try:
                    rows_per_table[table] = _copy_table_rows(src, out, table)
                except sqlite3.Error as exc:
                    raise SnapshotTableNotSelfContained(
                        f"copying {table} into the snapshot failed: {exc}. "
                        f"A trigger on {table} reaches a table outside the "
                        f"declared set ({', '.join(wanted)}) — declare that "
                        f"one too, or drop {table} from the declaration."
                    ) from exc
            out.execute(
                f'CREATE TABLE "{_STORE_SNAPSHOT_META}" '
                "(key TEXT PRIMARY KEY, value TEXT)"
            )
            out.executemany(
                f'INSERT INTO "{_STORE_SNAPSHOT_META}" (key, value) VALUES (?, ?)',
                [
                    ("tables", ",".join(wanted)),
                    ("label", str(label)),
                    ("group", str(group)),
                    ("taken_at", datetime.now(timezone.utc).isoformat()),
                    ("source", str(src_path)),
                ],
            )
            out.commit()
        except BaseException:
            out.close()
            src.close()
            dest_path.unlink(missing_ok=True)
            raise
        else:
            out.close()
            src.close()

        self._prune_store_snapshots(bdir, keep=keep)
        return {
            "path": str(dest_path),
            "tables": list(wanted),
            "bytes": dest_path.stat().st_size,
            "rows": rows_per_table,
        }

    @staticmethod
    def _prune_store_snapshots(bdir: Path, keep: int = _STORE_SNAPSHOT_KEEP) -> None:
        """Keep the newest ``keep`` sidecars IN THIS DIRECTORY ONLY.

        The glob is deliberately narrow and the directory is per task, so this
        cannot reach a sibling task's snapshots, the pre-migration copies, or
        anything else an operator keeps under backups/. Names carry a UTC
        timestamp with microseconds, so a lexical sort is a chronological one
        even for two snapshots inside the same second — the collision that
        corrupted orchestrator checkpoints before their timestamps grew a
        ``%f``."""
        if keep < 0:
            return
        try:
            snaps = sorted(bdir.glob(f"{_STORE_SNAPSHOT_PREFIX}*.db"))
            for old in snaps[:-keep] if keep else snaps:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def list_store_snapshots(
        self, group: str = "", *, dest_dir: str | Path | None = None,
    ) -> list[dict]:
        """Sidecars for one group (task), newest last. Never raises."""
        base = self._store_snapshot_dir(dest_dir)
        bdir = base / self._safe_name(group) if group else base
        out: list[dict] = []
        try:
            paths = sorted(bdir.glob(f"{_STORE_SNAPSHOT_PREFIX}*.db"))
        except OSError:
            return out
        for path in paths:
            entry = {"path": str(path), "tables": [], "label": "", "taken_at": ""}
            try:
                entry["bytes"] = path.stat().st_size
            except OSError:
                entry["bytes"] = 0
            try:
                meta = _read_snapshot_meta(path)
                entry["tables"] = meta["tables"]
                entry["label"] = meta.get("label", "")
                entry["taken_at"] = meta.get("taken_at", "")
            except Exception:  # noqa: BLE001 — a listing must still list
                pass
            out.append(entry)
        return out

    def restore_tables(self, snapshot_path: str | Path, *, apply: bool = False) -> dict:
        """Plan — and with ``apply`` perform — a restore from one sidecar.

        Without ``apply`` this READS ONLY: it resolves the snapshot's tables,
        compares schemas, and reports what a restore would change. That is the
        default because a restore overwrites rows a later run may have
        written, and no code path anywhere calls this automatically.

        With ``apply`` the copy-back runs under the MIGRATION LOCK and inside
        ONE transaction, so a migration cannot land mid-restore and a failure
        leaves the live store exactly as it was.

        Returns:
            ``{"path", "tables", "schema_ok", "applied", "rows"}`` where
            ``rows[t] = {"live_before", "snapshot", "live_after"}``.

        Raises:
            FileNotFoundError: no such sidecar.
            UnknownTableError: a snapshotted table is gone from the store.
            SnapshotSchemaMismatch: the store's DDL for a snapshotted table,
                index or trigger differs from the snapshot's.
            SnapshotRestoreViolation: the restore would orphan a foreign key.
        """
        path = Path(snapshot_path)
        if not path.is_file():
            raise FileNotFoundError(f"no store snapshot at {path}")

        meta = _read_snapshot_meta(path)
        tables = meta["tables"]
        if not tables:
            raise SnapshotSchemaMismatch(
                f"{path} declares no tables — it is not an okuro store snapshot"
            )

        present = self._table_names()
        missing = [t for t in tables if t not in present]
        if missing:
            raise UnknownTableError(
                f"the store no longer has {', '.join(sorted(missing))} — "
                f"this snapshot predates a migration that removed it"
            )

        # SCHEMA EQUALITY IS THE GATE, and it is compared as the DDL TEXT both
        # databases store. Comparing column lists would pass a table whose
        # constraints or indexes changed, and rows copied into a schema they
        # were not taken against is precisely the silent corruption a restore
        # is supposed to be the cure for.
        mine = {
            (o["type"], o["name"]): o["sql"] for o in self._declared_objects(tables)
        }
        snap_conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            theirs = {
                (row[0], row[1]): row[2]
                for row in snap_conn.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                    f"AND tbl_name != '{_STORE_SNAPSHOT_META}'"
                )
            }
            snap_rows = {
                t: int(snap_conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0])
                for t in tables
            }
        finally:
            snap_conn.close()

        differing = sorted(
            f"{kind} {name}"
            for kind, name in set(mine) | set(theirs)
            if mine.get((kind, name)) != theirs.get((kind, name))
        )
        if differing:
            raise SnapshotSchemaMismatch(
                f"the store's schema no longer matches this snapshot: "
                f"{', '.join(differing)}. Nothing was restored — restoring rows "
                f"into a schema they were not taken against is how a later "
                f"migration's column silently receives the old column's values."
            )

        live_before = {
            t: int(self.fetchone(f'SELECT count(*) AS n FROM "{t}"')["n"])
            for t in tables
        }
        plan = {
            "path": str(path),
            "tables": list(tables),
            "label": meta.get("label", ""),
            "taken_at": meta.get("taken_at", ""),
            "schema_ok": True,
            "applied": False,
            "rows": {
                t: {
                    "live_before": live_before[t],
                    "snapshot": snap_rows[t],
                    "live_after": live_before[t],
                }
                for t in tables
            },
        }
        if not apply:
            return plan

        referencing = self._tables_referencing(tables)
        with self._migration_lock():
            # FOREIGN KEYS OFF, THEN VERIFIED — the pair matters and the
            # obvious alternative does not work. ``PRAGMA defer_foreign_keys``
            # was measured first: DELETE-then-reinsert of the SAME parent rows
            # still fails at COMMIT (sqlite 3.45.1, the deferred counter is not
            # decremented by re-creating a rowid-alias parent), so every
            # referenced table would be unrestorable. With enforcement off the
            # delete/insert pair is free to be transiently inconsistent, and
            # ``foreign_key_check`` over the REFERENCING tables then reports —
            # inside the transaction, where a violation can still be rolled
            # back — whether the result is actually sound.
            #
            # Both PRAGMA and ATTACH sit OUTSIDE the transaction, and must:
            # ``foreign_keys`` is a no-op inside one, and ``ATTACH`` is not
            # allowed in one at all.
            self.conn.execute("PRAGMA foreign_keys=OFF")
            attached = False
            try:
                self.conn.execute(
                    "ATTACH DATABASE ? AS okuro_snap", (f"file:{path}?mode=ro",)
                )
                attached = True
                # THROUGH ``write()``, never a BEGIN of its own. A restore
                # rewrites whole tables — exactly the hold the process-wide
                # duty budget exists to cap — and a second BEGIN IMMEDIATE in
                # this module is an unbilled writer, which
                # tests/db/test_write_budget.py catches by AST scan. It also
                # gives the refusal below its rollback for free: raising
                # inside the block rolls back and re-raises.
                with self.write():
                    for table in tables:
                        self.conn.execute(f'DELETE FROM main."{table}"')
                        self.conn.execute(
                            f'INSERT INTO main."{table}" '
                            f'SELECT * FROM okuro_snap."{table}"'
                        )
                    # Rows arrive through the connection's dict factory, so
                    # the PRAGMA's own column names are the keys: "table",
                    # "rowid", "parent", "fkid".
                    violations: list[dict] = []
                    for table in referencing:
                        violations += self.conn.execute(
                            f'PRAGMA foreign_key_check("{table}")'
                        ).fetchall()
                    if violations:
                        offenders = sorted({
                            str(v.get("table") or "?") for v in violations
                        })
                        raise SnapshotRestoreViolation(
                            f"restoring {', '.join(tables)} would orphan "
                            f"{len(violations)} foreign-key reference(s) from "
                            f"{', '.join(offenders)}. "
                            f"Rolled back — the store is unchanged."
                        )
            finally:
                if attached:
                    try:
                        self.conn.execute("DETACH DATABASE okuro_snap")
                    except sqlite3.Error:
                        pass
                self.conn.execute("PRAGMA foreign_keys=ON")

        for table in tables:
            after = int(self.fetchone(f'SELECT count(*) AS n FROM "{table}"')["n"])
            plan["rows"][table]["live_after"] = after
        plan["applied"] = True
        return plan

    def _tables_referencing(self, tables: "Sequence[str]") -> list[str]:
        """Tables with a foreign key INTO any of ``tables``, plus those tables.

        The scan a restore needs is bounded by this list rather than being a
        whole-database ``foreign_key_check``: on a multi-GB store the full
        check is a table scan of everything, and the only references that a
        scoped restore can break are the ones pointing at what it replaced."""
        wanted = set(tables)
        out = set(wanted)
        for row in self.fetchall(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        ):
            name = row["name"]
            try:
                fks = self.fetchall(f'PRAGMA foreign_key_list("{name}")')
            except sqlite3.Error:
                continue
            if any(fk.get("table") in wanted for fk in fks):
                out.add(name)
        return sorted(out)

    def vec_search(
        self,
        table: str,
        embedding: bytes,
        limit: int = 10,
        partition: tuple[str, str] | None = None,
    ) -> list[dict]:
        """Search a vec0 virtual table by vector distance.

        Args:
            table: Name of the vec0 virtual table (e.g. 'vec_memory').
            embedding: Query vector as float32 bytes.
            limit: Max results.
            partition: Optional ``(column, value)`` to push an equality filter
                INTO the KNN scan via a partition-key column. For vec_cortex
                this is ``("project", slug)`` so a scoped query is filtered
                inside the scan instead of post-hoc in Python — the fix for
                scoped recall collapsing when one project dominates the index
                (F20/F21). The column MUST be a declared vec0 partition key.

        Returns:
            List of dicts with 'id' and 'distance' keys.
        """
        if partition is not None:
            col, val = partition
            # col is an identifier we control (caller passes a literal column
            # name, never user input); value is parameterised.
            rows = self.fetchall(
                f"SELECT id, distance FROM {table} "
                f"WHERE embedding MATCH ? AND {col} = ? "
                f"ORDER BY distance LIMIT ?",
                (embedding, val, limit),
            )
        else:
            rows = self.fetchall(
                f"SELECT id, distance FROM {table} "
                f"WHERE embedding MATCH ? ORDER BY distance LIMIT ?",
                (embedding, limit),
            )
        return rows

    def fts_search(
        self,
        fts_table: str,
        content_table: str,
        match_query: str,
        limit: int = 30,
        project: str | None = None,
    ) -> list[dict]:
        """BM25 search over an external-content FTS5 table (F25).

        Joins FTS hits back to ``content_table`` on rowid to recover the TEXT
        ``id`` (and apply the ``deleted_at`` / ``project`` filters), returning
        rows ordered by BM25 relevance (best first). FTS5 ``bm25()`` returns a
        NEGATIVE score where more-negative = more relevant, so we ORDER BY
        bm25 ASC.

        Returns dicts with ``id`` and ``bm25`` keys. Empty list on a malformed
        MATCH query (FTS5 raises on bad syntax) or a missing table, so a stray
        query char or a pre-migration DB never breaks the hybrid search.
        """
        scope = "AND c.project = ? " if project else ""
        params: tuple = (match_query, project) if project else (match_query,)
        sql = (
            f"SELECT c.id AS id, bm25({fts_table}) AS bm25 "
            f"FROM {fts_table} f "
            f"JOIN {content_table} c ON c.rowid = f.rowid "
            f"WHERE {fts_table} MATCH ? "
            f"AND c.deleted_at IS NULL {scope}"
            f"ORDER BY bm25 ASC LIMIT ?"
        )
        try:
            return self.fetchall(sql, params + (limit,))
        except sqlite3.OperationalError as exc:
            # Bad FTS5 MATCH syntax (unbalanced quote, etc.) or missing FTS
            # table — treat as no keyword hits rather than failing search.
            #
            # But NOT a lock. sqlite3.OperationalError also carries "database
            # is locked", and swallowing that silently drops the BM25 arm: the
            # RRF fusion degrades to vector-only and recall falls back to the
            # ~0.68 ceiling migration 101 exists to fix — intermittently, with
            # no signal, looking exactly like "there were no keyword hits".
            #
            # In WAL an ordinary reader is not blocked by an ordinary writer,
            # so the trigger is an exclusive-lock holder: okuro's own backup or
            # checkpoint. That is a transient condition worth retrying against
            # the busy_timeout already configured, not a result worth faking.
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise
            logging.getLogger("okuro.db.sqlite").warning(
                "fts_search on %s degraded to no-hits: %s", fts_table, exc
            )
            return []

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None
