# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE schema check — the tables and columns the code's own migrations define, against a live store. Read-only; it reports, migrations change the schema.
# index:
#   imports | constants
#   def expected_schema   (fresh store built from the migrations, cached per migration set, in-process and on disk)
#   def live_schema       (PRAGMA table_info over a read-only connection or an open db)
#   class SchemaDrift / def schema_drift
#   def packet_line       (the bootstrap System bullet)
#   def open_read_only
# AGENT_HEADER_END -->
"""Does the live store carry every table and column the code expects?

Plan class A14 ("live DB schema behind the code"): code read columns the live
store did not have — a merged migration never applied because merges skipped
the deploy (todo 98194a68: ``no such column: independent_runs`` in
distill_lessons_review and a degraded bootstrap section), or a column the code
read and no migration ever created (todo 77c473a8: ``projects.design_profile``,
every bootstrap degraded for months). Each was found by an agent tripping on
it; nothing asked the question up front.

THE EXPECTED SCHEMA is the code's own: every migration on disk applied to a
fresh, empty store in a temp directory. That is what the code was written and
tested against (every test fixture migrates a fresh store the same way). A
column the code reads that no migration creates fails there first — in the
tests — and a column a migration creates that the live store lacks is
reported here.

THE CHECK NEVER WRITES TO THE STORE IT CHECKS. The CLI opens it ``mode=ro``;
the in-process reader (bootstrap) only runs ``PRAGMA table_info`` and reads
``_migrations``. Migrations are applied by the runner (deploy, daemon boot,
``okuro migrate``), never by this module.

Virtual tables (vec0, FTS5) and their shadow tables are out of scope: their
shape is reconciled by ``okuro.embed.repair`` and their columns are not what a
query against a missing migration trips on. Extra live columns (a branch's
migration applied to the shared store) are not drift either: the code does not
read what it does not know.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

#: Tables the runner owns, not the migrations.
_RUNNER_TABLES = frozenset({"_migrations"})
#: The expected schema of the last migration set, under okuro's state dir.
_DISK_CACHE = "schema-expected.json"

_cache: dict[str, dict[str, tuple[str, ...]]] = {}
_cache_lock = threading.Lock()


def _migration_set_key(scanned: Iterable[tuple[Any, Path]]) -> str:
    """Hash of every migration's name AND bytes — an edited migration is a
    different expected schema, not the cached one."""
    h = hashlib.sha256()
    for _num, mig in scanned:
        h.update(mig.name.encode())
        h.update(b"\0")
        h.update(mig.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _tables_and_columns(fetchall: Callable[[str], list]) -> dict[str, tuple[str, ...]]:
    """``{table: columns}`` for every ordinary table, virtual tables and their
    shadow tables excluded. ``fetchall`` returns rows as dicts or tuples."""

    def col(row, key, idx):
        return row[key] if isinstance(row, dict) else row[idx]

    master = fetchall(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    )
    virtual = {
        col(r, "name", 0) for r in master
        if (col(r, "sql", 1) or "").lstrip().upper().startswith("CREATE VIRTUAL TABLE")
    }
    out: dict[str, tuple[str, ...]] = {}
    for r in master:
        name = col(r, "name", 0)
        if name in virtual or name in _RUNNER_TABLES:
            continue
        if any(name.startswith(v + "_") for v in virtual):
            continue  # a virtual table's shadow table (fts5 _data, vec0 _chunks …)
        quoted = name.replace('"', '""')
        cols = fetchall(f'PRAGMA table_info("{quoted}")')
        out[name] = tuple(col(c, "name", 1) for c in cols)
    return out


def expected_schema(migrations_dir: Path | None = None) -> dict[str, tuple[str, ...]]:
    """``{table: columns}`` the code's migrations produce on a fresh store.

    Built once per migration set (name + bytes) in a throwaway temp store with
    the runner's own apply (no snapshot, no vec realignment — nothing outside
    the temp directory is touched), then cached in-process.
    """
    from .sqlite import MIGRATIONS_DIR, _scan_migrations

    directory = migrations_dir or MIGRATIONS_DIR
    scanned = _scan_migrations(directory)
    key = _migration_set_key(scanned)
    with _cache_lock:
        hit = _cache.get(key)
    if hit is None:
        hit = _read_disk_cache(key)
    if hit is not None:
        with _cache_lock:
            _cache[key] = hit
        return hit

    schema = _build(scanned)
    with _cache_lock:
        _cache[key] = schema
    _write_disk_cache(key, schema)
    return schema


def _build(scanned: list) -> dict[str, tuple[str, ...]]:
    """Apply ``scanned`` to an empty store in a temp directory and read it back."""
    from .sqlite import SQLiteDB

    with tempfile.TemporaryDirectory(prefix="okuro-schema-check-") as tmp:
        fresh = SQLiteDB(Path(tmp) / "expected.db")
        try:
            fresh._ensure_migrations_table()
            fresh._apply_pending(list(scanned), "schema-check")
            return _tables_and_columns(lambda sql: fresh.fetchall(sql))
        finally:
            fresh.close()


def _disk_cache_path() -> Path:
    from .engine import okuro_home

    return okuro_home() / "state" / _DISK_CACHE


def _read_disk_cache(key: str) -> dict[str, tuple[str, ...]] | None:
    """The expected schema the last build wrote — only for the SAME migration
    set. Building takes ~1.4 s (292 migrations, measured 2026-11-28); the
    deploy builds it right after migrating, so the daemon's first bootstrap
    after a restart reads it instead."""
    try:
        data = json.loads(_disk_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("key") != key:
        return None
    tables = data.get("tables")
    if not isinstance(tables, dict):
        return None
    return {str(t): tuple(str(c) for c in cols) for t, cols in tables.items()}


def _write_disk_cache(key: str, schema: dict[str, tuple[str, ...]]) -> None:
    """Best-effort and atomic; a read-only home just means no cache."""
    path = _disk_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": key, "tables": {t: list(c) for t, c in schema.items()}}),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def open_read_only(path: str | Path) -> sqlite3.Connection:
    """A connection that cannot write: ``mode=ro``. The sqlite-vec extension is
    not loaded — virtual tables are skipped by name, never queried."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    return conn


def live_schema(fetchall: Callable[[str], list]) -> dict[str, tuple[str, ...]]:
    """``{table: columns}`` of a live store, through any ``fetchall(sql)``."""
    return _tables_and_columns(fetchall)


@dataclass
class SchemaDrift:
    """What the live store lacks that the code expects."""

    missing_tables: list[str] = field(default_factory=list)
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    pending: list[str] = field(default_factory=list)
    expected_tables: int = 0

    @property
    def ok(self) -> bool:
        return not self.missing_tables and not self.missing_columns

    def items(self) -> list[str]:
        """``table`` and ``table.column`` names, tables first."""
        return list(self.missing_tables) + [
            f"{t}.{c}" for t, cols in sorted(self.missing_columns.items()) for c in cols
        ]

    def verdict(self, limit: int = 6) -> str:
        """The finding without its subject: ``matches the code (…)`` or
        ``BEHIND the code — missing t.c, …; N migration(s) pending: …``."""
        pending = ""
        if self.pending:
            pending = (f"{len(self.pending)} migration(s) pending: {', '.join(self.pending[:3])}"
                       + (" …" if len(self.pending) > 3 else ""))
        if self.ok:
            return (f"matches the code ({self.expected_tables} tables"
                    + (f"; {pending}" if pending else "") + ")")
        names = self.items()
        shown = ", ".join(names[:limit]) + (f" (+{len(names) - limit} more)" if len(names) > limit else "")
        return f"BEHIND the code — missing {shown}; " + (pending or "no migration pending")

    def line(self, limit: int = 6) -> str:
        """One line for a log or a terminal."""
        return "schema " + self.verdict(limit)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "missing_tables": self.missing_tables,
            "missing_columns": self.missing_columns,
            "pending": self.pending,
            "expected_tables": self.expected_tables,
            "line": self.line(),
        }


def schema_drift(
    fetchall: Callable[[str], list],
    migrations_dir: Path | None = None,
) -> SchemaDrift:
    """Compare the live store behind ``fetchall`` with the code's migrations.

    Read-only by construction: ``sqlite_master``, ``PRAGMA table_info`` and
    ``SELECT name FROM _migrations``. A store with no ``_migrations`` table
    reports every migration pending.
    """
    from .sqlite import MIGRATIONS_DIR, _scan_migrations

    directory = migrations_dir or MIGRATIONS_DIR
    expected = expected_schema(directory)
    live = live_schema(fetchall)

    drift = SchemaDrift(expected_tables=len(expected))
    for table, cols in sorted(expected.items()):
        have = live.get(table)
        if have is None:
            drift.missing_tables.append(table)
            continue
        gone = [c for c in cols if c not in set(have)]
        if gone:
            drift.missing_columns[table] = gone

    try:
        rows = fetchall("SELECT name FROM _migrations")
        applied = {r["name"] if isinstance(r, dict) else r[0] for r in rows}
    except sqlite3.DatabaseError:
        applied = set()
    drift.pending = [m.name for _n, m in _scan_migrations(directory) if m.name not in applied]
    return drift


def packet_line(db: Any = None) -> str | None:
    """The bootstrap's schema bullet, or None when there is nothing to say.

    Said when the live store lacks a table or column the serving code's
    migrations define, or when a migration is pending — the two states todos
    98194a68 and 77c473a8 were found in by accident. Silent when the store
    matches and nothing is pending, and for a store okuro never migrated (no
    ``_migrations`` table: an install still being set up, not drift).
    """
    if db is None:
        from okuro.db import get_db

        db = get_db()
    fetchall = lambda sql: db.fetchall(sql)  # noqa: E731
    if not fetchall("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '_migrations'"):
        return None
    drift = schema_drift(fetchall)
    if drift.ok and not drift.pending:
        return None
    return (f"- **schema**: {drift.verdict()} — the deploy applies migrations; "
            "`okuro migrate --check-schema` names each")
