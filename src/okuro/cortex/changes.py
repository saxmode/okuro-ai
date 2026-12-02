# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Cortex change detection — a persistent stat index and directory cache, so a pass skips unchanged files without opening them
# index:
#   imports
#   constants
#   class FileStat
#   class StatRow
#   def ensure_schema
#   def legacy_mode
#   class StatIndex
#   class RootChanges
#   def detect
#   def detect_dirty
#   def seed_scan_rows
# AGENT_HEADER_END -->
"""Change detection for cortex by tracking what changed, not re-reading it all.

Until 2026-11 every 5-minute cortex pass re-read the corpus to find out what
had changed: the index walk opened and hashed every one of ~58k eligible
files, the scanner re-parsed every untracked file (and every file of a non-git
root), the enrich walk re-loaded every sidecar, and the exclusion matcher was
rebuilt three times per root by walking the whole tree for ``.gitignore``
files. Measured 2026-11-15: ~148 s median at ~98% of one core, every 5 min.

This module replaces that with three persistent tables in cortex's store:

* ``cortex_file_stat`` — per consumer (``scan``, ``index``, ``enrich``) the
  (mtime_ns, size, inode, device) a file had when that consumer last processed
  it, plus its content hash. A file whose stat is unchanged is skipped without
  being opened; a changed stat costs one read + hash, and only a changed hash
  reaches the consumer. A file modified within :data:`RACY_WINDOW_NS` of the
  moment it was recorded (or with an mtime in the future — clock skew) is
  re-checked on the next pass, so an edit landing in the same timestamp tick
  as the record is never lost (git's "racy clean" rule).
* ``cortex_dir_cache`` — per directory its (mtime_ns, inode, device) and the
  verdict of the walk: subdirectories descended into, candidate files after
  exclusion, presence of ``.gitignore`` / sidecar. A directory's mtime changes
  whenever an entry is created, removed or renamed in it, so an unchanged
  directory needs no ``scandir`` and none of its files an exclusion check.
* ``cortex_root_state`` — per root the exclusion-matcher signature (the stat of
  every ``.gitignore`` it was built from, the per-root override file, the git
  worktree marker, the nested roots, the rule constants). The matcher is
  compiled once per root per pass from the remembered ``.gitignore`` list —
  never by walking the tree to find them — and every cached verdict is
  dropped when the signature changes.

The change SOURCE is either a walk over the dir cache (:func:`detect`) or the
inotify watcher's dirty queue (okuro.cortex.watch, :func:`detect_dirty`); the
consumers do not care which. ``OKURO_CORTEX_CHANGE_DETECTION=legacy`` restores
the old full re-read in every consumer.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

#: "legacy" = the pre-2026-11 full re-read in every consumer (deploy fallback).
MODE_ENV = "OKURO_CORTEX_CHANGE_DETECTION"
#: A file or directory whose mtime is this close to (or after) the moment it
#: was recorded is re-checked next pass: a second write inside the same
#: timestamp tick would otherwise leave an identical stat behind.
RACY_WINDOW_NS = 2_000_000_000
#: Bump to drop every remembered verdict (dir cache) when the walk rules change.
RULES_VERSION = 1

SIDECAR_NAME = ".okuro-index.yaml"
GITIGNORE_NAME = ".gitignore"

CONSUMER_SCAN = "scan"
CONSUMER_INDEX = "index"
CONSUMER_ENRICH = "enrich"

STATE_DONE = "done"          # processed at this stat
STATE_SKIPPED = "skipped"    # looked at, nothing to index (no header, exhaust, unreadable)
STATE_PENDING = "pending"    # work left (enrich budget cut, failures to retry)
STATE_META = "meta"          # a sidecar a consumer has seen (index: entries compared)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cortex_file_stat (
    consumer      TEXT NOT NULL,
    path          TEXT NOT NULL,
    root          TEXT NOT NULL,
    mtime_ns      INTEGER,
    size          INTEGER,
    ino           INTEGER,
    dev           INTEGER,
    content_hash  TEXT,
    aux           TEXT,
    state         TEXT NOT NULL,
    recheck_after REAL NOT NULL DEFAULT 0,
    doc_id        TEXT,
    -- Clustered by root: a walk reads one root's rows as one range scan.
    PRIMARY KEY (consumer, root, path)
) WITHOUT ROWID;
-- One row per file per consumer, whichever root recorded it last (a file
-- moving to a nested root replaces its row instead of duplicating it).
CREATE UNIQUE INDEX IF NOT EXISTS idx_cortex_file_stat_path
    ON cortex_file_stat(consumer, path);
-- The few rows that ask to be looked at again (racy, pending, retry later):
-- an idle pass reads only these, never a root's full row set.
CREATE INDEX IF NOT EXISTS idx_cortex_file_stat_recheck
    ON cortex_file_stat(consumer, root, recheck_after) WHERE recheck_after > 0;

CREATE TABLE IF NOT EXISTS cortex_dir_cache (
    root      TEXT NOT NULL,
    rel       TEXT NOT NULL,
    mtime_ns  INTEGER NOT NULL,
    ino       INTEGER NOT NULL,
    dev       INTEGER NOT NULL,
    racy      INTEGER NOT NULL DEFAULT 0,
    listing   TEXT NOT NULL,
    PRIMARY KEY (root, rel)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS cortex_root_state (
    root               TEXT PRIMARY KEY,
    signature          TEXT,
    inputs             TEXT,
    last_walk_started  REAL NOT NULL DEFAULT 0,
    last_full_started  REAL NOT NULL DEFAULT 0,
    last_consistency   REAL NOT NULL DEFAULT 0,
    updated_at         REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cortex_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_SCHEMA_FLAG = "_cortex_changes_schema"


def ensure_schema(db) -> None:
    """Create the change-detection tables (idempotent, once per db object —
    flagged ON the object, so a recycled id() never vouches for a new one)."""
    if getattr(db, _SCHEMA_FLAG, False):
        return
    db.conn.executescript(_SCHEMA)
    try:
        setattr(db, _SCHEMA_FLAG, True)
    except AttributeError:
        pass


def legacy_mode() -> bool:
    """True when ``OKURO_CORTEX_CHANGE_DETECTION=legacy`` asks for the old
    full re-read (the deploy fallback)."""
    return os.environ.get(MODE_ENV, "").strip().lower() == "legacy"


def _db(db=None):
    """``db`` (or the okuro singleton) with the change-detection tables."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    ensure_schema(db)
    return db


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileStat:
    mtime_ns: int
    size: int
    ino: int
    dev: int

    @classmethod
    def of(cls, st: os.stat_result) -> "FileStat":
        return cls(st.st_mtime_ns, st.st_size, st.st_ino, st.st_dev)

    @classmethod
    def at(cls, path: str) -> Optional["FileStat"]:
        try:
            return cls.of(os.stat(path))
        except OSError:
            return None


@dataclass(frozen=True)
class StatRow:
    path: str
    root: str
    mtime_ns: Optional[int]
    size: Optional[int]
    ino: Optional[int]
    dev: Optional[int]
    content_hash: Optional[str]
    aux: Optional[str]
    state: str
    recheck_after: float
    doc_id: Optional[str]

    def matches(self, st: Optional[FileStat]) -> bool:
        return st is not None and (self.mtime_ns, self.size, self.ino, self.dev) == (
            st.mtime_ns, st.size, st.ino, st.dev)


def is_racy(mtime_ns: int, now_ns: Optional[int] = None) -> bool:
    """A timestamp too close to now (or in the future) to vouch for content."""
    now_ns = time.time_ns() if now_ns is None else now_ns
    return mtime_ns > now_ns - RACY_WINDOW_NS


def stale(row: Optional[StatRow], st: Optional[FileStat], aux: Optional[str] = None,
          now: Optional[float] = None) -> bool:
    """Whether a consumer must look at a file again: never seen, stat changed,
    aux (what else its output depends on) changed, or flagged for a recheck."""
    if row is None or not row.matches(st):
        return True
    if aux is not None and row.aux != aux:
        return True
    if row.recheck_after:
        now = time.time() if now is None else now
        if row.recheck_after <= now:
            return True
    return False


def hash_file(path: str) -> Optional[str]:
    """md5 of the raw bytes (12 hex) — the stat index's content identity."""
    try:
        h = hashlib.md5()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()[:12]
    except OSError:
        return None


_ROW_COLS = ("path, root, mtime_ns, size, ino, dev, content_hash, aux, state, "
             "recheck_after, doc_id")


class StatIndex:
    """One consumer's view of the stat index.

    Writes are buffered and flushed in batches; a row is recorded only AFTER
    the consumer's work for that file succeeded, so a crash or a kill leaves
    the file stale (redone), never falsely done.
    """

    FLUSH_EVERY = 500

    def __init__(self, consumer: str, db=None):
        self.consumer = consumer
        self.db = _db(db)
        ensure_schema(self.db)
        self._pending: dict[str, tuple] = {}
        self._forget: set[str] = set()

    # --- generation -------------------------------------------------------

    def check_generation(self, generation: str) -> bool:
        """Drop this consumer's rows when what they were computed under changed
        (embedding tier, chunking, scan rules). True when rows were dropped."""
        key = f"stat_index_generation:{self.consumer}"
        row = self.db.fetchone("SELECT value FROM cortex_meta WHERE key = ?", (key,))
        if row is not None and row["value"] == generation:
            return False
        with self.db.write():
            self.db.execute("DELETE FROM cortex_file_stat WHERE consumer = ?",
                            (self.consumer,))
            self.db.execute(
                "INSERT INTO cortex_meta (key, value, updated_at) VALUES (?, ?, datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (key, generation),
            )
        return row is not None

    # --- reads -----------------------------------------------------------

    @staticmethod
    def _row(r: dict) -> StatRow:
        return StatRow(r["path"], r["root"], r["mtime_ns"], r["size"], r["ino"],
                       r["dev"], r["content_hash"], r["aux"], r["state"],
                       r["recheck_after"] or 0.0, r["doc_id"])

    def rows_for_root(self, root: str) -> dict[str, StatRow]:
        rows = self.db.fetchall(
            f"SELECT {_ROW_COLS} FROM cortex_file_stat WHERE consumer = ? AND root = ?",
            (self.consumer, str(root)),
        )
        return {r["path"]: self._row(r) for r in rows}

    def rows_for_paths(self, paths: Iterable[str]) -> dict[str, StatRow]:
        out: dict[str, StatRow] = {}
        paths = list(dict.fromkeys(paths))
        for i in range(0, len(paths), 500):
            chunk = paths[i:i + 500]
            rows = self.db.fetchall(
                f"SELECT {_ROW_COLS} FROM cortex_file_stat WHERE consumer = ? "
                f"AND path IN ({','.join('?' * len(chunk))})",
                (self.consumer, *chunk),
            )
            out.update({r["path"]: self._row(r) for r in rows})
        return out

    def rows_under(self, prefix: str) -> dict[str, StatRow]:
        """Rows at or below directory ``prefix`` (range scan on the key)."""
        base = prefix.rstrip("/") + "/"
        rows = self.db.fetchall(
            f"SELECT {_ROW_COLS} FROM cortex_file_stat WHERE consumer = ? "
            "AND path >= ? AND path < ?",
            (self.consumer, base, base[:-1] + "0"),  # '0' sorts right after '/'
        )
        return {r["path"]: self._row(r) for r in rows}

    def pending_for_root(self, root: str, now: Optional[float] = None) -> dict[str, StatRow]:
        """Rows that ask to be looked at again regardless of their stat."""
        now = time.time() if now is None else now
        # A pending row always carries a recheck time (record() below), so one
        # range on the partial index answers both questions.
        rows = self.db.fetchall(
            f"SELECT {_ROW_COLS} FROM cortex_file_stat WHERE consumer = ? AND root = ? "
            "AND recheck_after > 0 AND recheck_after <= ?",
            (self.consumer, str(root), now),
        )
        return {r["path"]: self._row(r) for r in rows}

    def missing_docs(self, root: str) -> list[str]:
        """Index rows recorded as done whose header document is no longer live
        (pruned, reclaimed, cleared) — they must be indexed again."""
        rows = self.db.fetchall(
            "SELECT s.path FROM cortex_file_stat s WHERE s.consumer = ? AND s.root = ? "
            "AND s.state = ? AND s.doc_id IS NOT NULL AND NOT EXISTS ("
            "  SELECT 1 FROM cortex_docs d WHERE d.id = s.doc_id AND d.deleted_at IS NULL)",
            (self.consumer, str(root), STATE_DONE),
        )
        return [r["path"] for r in rows]

    def missing_vectors(self, root: str) -> list[str]:
        """Done rows whose header vector is gone (the daily full pass)."""
        try:
            rows = self.db.fetchall(
                "SELECT s.path FROM cortex_file_stat s WHERE s.consumer = ? AND s.root = ? "
                "AND s.state = ? AND s.doc_id IS NOT NULL AND NOT EXISTS ("
                "  SELECT 1 FROM vec_cortex v WHERE v.id = s.doc_id)",
                (self.consumer, str(root), STATE_DONE),
            )
        except Exception:  # noqa: BLE001 — no vec table (air tier)
            return []
        return [r["path"] for r in rows]

    # --- writes ----------------------------------------------------------

    def record(self, path: str, root: str, st: FileStat, *, state: str = STATE_DONE,
               content_hash: Optional[str] = None, aux: Optional[str] = None,
               doc_id: Optional[str] = None, recheck_after: Optional[float] = None,
               now_ns: Optional[int] = None) -> None:
        """Remember that this consumer handled ``path`` at stat ``st``."""
        if recheck_after is None:
            racy = is_racy(st.mtime_ns, now_ns)
            recheck_after = time.time() if (racy or state == STATE_PENDING) else 0.0
        self._forget.discard(path)
        self._pending[path] = (
            self.consumer, path, str(root), st.mtime_ns, st.size, st.ino, st.dev,
            content_hash, aux, state, recheck_after, doc_id,
        )
        if len(self._pending) >= self.FLUSH_EVERY:
            self.flush()

    def forget(self, paths: Iterable[str]) -> None:
        for p in paths:
            self._pending.pop(p, None)
            self._forget.add(p)
        if len(self._forget) >= self.FLUSH_EVERY:
            self.flush()

    def flush(self) -> None:
        if not self._pending and not self._forget:
            return
        pending, forget = list(self._pending.values()), list(self._forget)
        self._pending, self._forget = {}, set()
        with self.db.write() as conn:
            if forget:
                conn.executemany(
                    "DELETE FROM cortex_file_stat WHERE consumer = ? AND path = ?",
                    [(self.consumer, p) for p in forget],
                )
            if pending:
                conn.executemany(
                    "INSERT OR REPLACE INTO cortex_file_stat (consumer, path, root, "
                    "mtime_ns, size, ino, dev, content_hash, aux, state, "
                    "recheck_after, doc_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    pending,
                )


# ---------------------------------------------------------------------------
# what a walk considers
# ---------------------------------------------------------------------------


def _candidate_rules():
    """(extensions, filenames, binary) of every file SOME consumer wants: the
    scanner's header-capable types and the indexer's indexable types."""
    from .core import FILENAME_WRAPPERS, HEADER_WRAPPERS
    from .vectorstore import BINARY_EXTENSIONS, INDEXABLE_EXTENSIONS, SUPPORTED_FILENAMES

    exts = frozenset(HEADER_WRAPPERS) | INDEXABLE_EXTENSIONS
    names = frozenset(FILENAME_WRAPPERS) | SUPPORTED_FILENAMES
    return exts, names, BINARY_EXTENSIONS


def _rules_fingerprint() -> str:
    from .exclusions import (
        DATA_EXHAUST_EXTENSIONS, DEFAULT_DIR_DENY, DEFAULT_FILE_DENY_PATTERNS,
        DEFAULT_KEEP_OVERRIDES,
    )

    exts, names, binary = _candidate_rules()
    blob = json.dumps([
        RULES_VERSION, sorted(DEFAULT_DIR_DENY), list(DEFAULT_FILE_DENY_PATTERNS),
        list(DEFAULT_KEEP_OVERRIDES), sorted(exts), sorted(names), sorted(binary),
        sorted(DATA_EXHAUST_EXTENSIONS),
    ])
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def is_candidate_name(name: str, rules=None) -> bool:
    exts, names, binary = rules or _candidate_rules()
    low = name.lower()
    ext = os.path.splitext(low)[1]
    if ext in binary:
        return False
    return ext in exts or low in names


def _git_dir_of(root: Path) -> Optional[Path]:
    for p in (root, *root.parents):
        g = p / ".git"
        if g.exists():
            return g
    return None


def _worktree_marker(root: Path) -> Optional[list]:
    """A cheap stand-in for ``git worktree list``: the stat of the repo's
    ``.git/worktrees`` directory, which git touches whenever a linked worktree
    is added or removed. None = no cheap marker (``.git`` is a file — the root
    is itself a worktree or submodule), so the caller asks git every time."""
    g = _git_dir_of(root)
    if g is None:
        return ["no-git"]
    if not g.is_dir():
        return None
    st = FileStat.at(str(g / "worktrees"))
    return ["wt", str(g), list(vars(st).values()) if st else None]


@dataclass
class _Inputs:
    """What the exclusion verdicts of one root depend on."""

    gitignores: list[str]            # root-relative, ancestors before descendants
    gitignore_stats: dict[str, list]  # rel -> [mtime_ns, size, ino]
    override_stat: Optional[list]
    worktree_marker: Optional[list]
    worktree_dirs: list[str]
    nested: list[str]                 # root-relative nested registered roots
    extra_deny: list[str]
    extra_keep: list[str]
    rules: str

    def signature(self) -> str:
        blob = json.dumps([
            self.gitignores, self.gitignore_stats, self.override_stat,
            self.worktree_marker, self.worktree_dirs, self.nested,
            self.extra_deny, self.extra_keep, self.rules,
        ], sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()

    def to_json(self) -> str:
        return json.dumps(vars(self))

    @classmethod
    def from_json(cls, raw: Optional[str]) -> Optional["_Inputs"]:
        if not raw:
            return None
        try:
            return cls(**json.loads(raw))
        except (TypeError, ValueError):
            return None


def _stat_list(path: str) -> Optional[list]:
    st = FileStat.at(path)
    return [st.mtime_ns, st.size, st.ino] if st else None


@functools.lru_cache(maxsize=4096)
def _resolved(p: str) -> Path:
    """Path.resolve, once per path per process (a pass resolves the same
    67 root paths for every root otherwise)."""
    try:
        return Path(p).resolve()
    except (OSError, ValueError):
        return Path(p)


def _nested_roots(root: Path, nested: Optional[Iterable[Path]]) -> list[str]:
    if nested is None:
        try:
            from .roots import registered_roots

            nested = [r.path for r in registered_roots()]
        except Exception:  # noqa: BLE001
            nested = []
    rr = str(_resolved(str(root))).rstrip("/") + "/"
    out = []
    for p in nested:
        pr = str(_resolved(str(p)))
        if pr.startswith(rr):   # string prefix: pathlib's is_relative_to is 30x slower
            out.append(pr[len(rr):])
    return sorted(set(out))


# ---------------------------------------------------------------------------
# the result
# ---------------------------------------------------------------------------


@dataclass
class RootChanges:
    """What one pass knows about one root's files.

    ``complete`` — ``candidates`` lists EVERY eligible file of the root (a
    walk), so a consumer row absent from it is a file that is gone or no longer
    eligible. A dirty-queue pass (``complete=False``) lists only what changed;
    ``gone`` / ``gone_prefixes`` then name what was removed.
    """

    root: Path
    mode: str                                   # walk | full | delta
    complete: bool
    candidates: dict[str, FileStat] = field(default_factory=dict)
    sidecars: dict[str, Optional[FileStat]] = field(default_factory=dict)  # dir -> stat
    ext_counts: dict[str, dict] = field(default_factory=dict)              # dir -> {ext: n}
    gone: set[str] = field(default_factory=set)
    gone_prefixes: set[str] = field(default_factory=set)
    started_at: float = 0.0
    stats: dict = field(default_factory=dict)
    nested: list = field(default_factory=list)   # root-relative nested roots
    _matcher: object = None

    def ext_count(self, directory: str, ext: str) -> Optional[int]:
        counts = self.ext_counts.get(directory)
        if counts is None:
            return None
        return counts.get(ext, 0)

    def touch_sidecar(self, directory: str) -> None:
        """A consumer rewrote ``directory``'s sidecar: later consumers in the
        same pass must see the new stat."""
        self.sidecars[directory] = FileStat.at(os.path.join(directory, SIDECAR_NAME))

    @property
    def matcher(self):
        return self._matcher


# ---------------------------------------------------------------------------
# the walk
# ---------------------------------------------------------------------------


def _root_state(db, root: str) -> Optional[dict]:
    return db.fetchone("SELECT * FROM cortex_root_state WHERE root = ?", (root,))


def _save_root_state(db, root: str, **cols) -> None:
    cols["updated_at"] = time.time()
    names = ", ".join(cols)
    marks = ", ".join("?" * len(cols))
    updates = ", ".join(f"{k} = excluded.{k}" for k in cols)
    db.execute(
        f"INSERT INTO cortex_root_state (root, {names}) VALUES (?, {marks}) "
        f"ON CONFLICT(root) DO UPDATE SET {updates}",
        (root, *cols.values()),
    )


class _Restart(Exception):
    """The ignore-file set changed mid-walk: every cached verdict is suspect."""


class _Walker:
    def __init__(self, root: Path, db, *, nested=None, extra_deny=(), extra_keep=()):
        self.root = root
        self.root_s = str(root)
        self.db = db
        self.extra_deny = list(extra_deny)
        self.extra_keep = list(extra_keep)
        self.nested = _nested_roots(root, nested)
        self.nested_set = set(self.nested)
        self.rules = _candidate_rules()
        self.stats = {"dirs_listed": 0, "dirs_cached": 0, "files_statted": 0,
                      "exclusion_checks": 0, "matcher_compiled": 0}

    # --- inputs / matcher --------------------------------------------------

    def current_inputs(self, stored: Optional[_Inputs]) -> _Inputs:
        """The inputs as they are NOW for the ignore files we already know of —
        a stat per known ``.gitignore``, never a tree walk."""
        from .exclusions import PER_ROOT_OVERRIDE_RELPATH, _linked_worktree_dirs

        marker = _worktree_marker(self.root)
        if stored is not None and marker is not None and marker == stored.worktree_marker:
            wt = stored.worktree_dirs
        else:
            wt = sorted(_linked_worktree_dirs(self.root))
        gis = list(stored.gitignores) if stored else []
        return _Inputs(
            gitignores=gis,
            gitignore_stats={g: _stat_list(os.path.join(self.root_s, g)) for g in gis},
            override_stat=_stat_list(os.path.join(self.root_s, str(PER_ROOT_OVERRIDE_RELPATH))),
            worktree_marker=marker,
            worktree_dirs=wt,
            nested=self.nested,
            extra_deny=self.extra_deny,
            extra_keep=self.extra_keep,
            rules=_rules_fingerprint(),
        )

    def compile(self, inputs: _Inputs):
        from .exclusions import compile_matcher, gitignore_lines_from

        self.stats["matcher_compiled"] += 1
        lines = gitignore_lines_from(
            self.root, [self.root / g for g in inputs.gitignores])
        return compile_matcher(
            self.root, gitignore_lines=lines,
            worktree_dirs=frozenset(inputs.worktree_dirs),
            extra_deny=self.extra_deny, extra_keep=self.extra_keep,
        )

    # --- listing -----------------------------------------------------------

    def _prune(self, matcher, abs_dir: str, rel: str, subdirs: list[str]) -> list[str]:
        kept = matcher.prune_dirs(abs_dir, subdirs)
        if self.nested_set:
            kept = [d for d in kept
                    if (f"{rel}/{d}" if rel else d) not in self.nested_set]
        return kept

    def _scandir(self, abs_dir: str) -> tuple[list[str], list[str]]:
        """(subdirectories to descend into, non-directory names) — the split
        os.walk(followlinks=False) makes."""
        subdirs, files = [], []
        try:
            with os.scandir(abs_dir) as it:
                for e in it:
                    try:
                        is_dir = e.is_dir()
                    except OSError:
                        is_dir = False
                    if is_dir:
                        try:
                            if e.is_symlink():
                                continue  # listed by os.walk, never descended
                        except OSError:
                            continue
                        subdirs.append(e.name)
                    else:
                        files.append(e.name)
        except OSError:
            pass
        return subdirs, files

    def _listing(self, matcher, abs_dir: str, rel: str) -> dict:
        from .exclusions import DATA_EXHAUST_EXTENSIONS

        subdirs, files = self._scandir(abs_dir)
        self.stats["dirs_listed"] += 1
        kept_dirs = self._prune(matcher, abs_dir, rel, subdirs)
        cands, counts = [], {}
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in DATA_EXHAUST_EXTENSIONS:
                counts[ext] = counts.get(ext, 0) + 1
            if not is_candidate_name(name, self.rules):
                continue
            self.stats["exclusion_checks"] += 1
            if matcher.is_excluded(f"{rel}/{name}" if rel else name):
                continue
            cands.append(name)
        return {
            "d": kept_dirs, "f": cands, "x": counts,
            "g": GITIGNORE_NAME in files, "s": SIDECAR_NAME in files,
        }

    # --- the walk ----------------------------------------------------------

    def walk(self, *, full: bool) -> RootChanges:
        started = time.time()
        now_ns = time.time_ns()
        state = _root_state(self.db, self.root_s)
        stored = _Inputs.from_json(state["inputs"]) if state else None
        inputs = self.current_inputs(stored)
        sig_ok = stored is not None and state["signature"] == inputs.signature()
        relist_all = full or not sig_ok
        cache = {} if relist_all else self._load_cache()
        try:
            changes, new_cache, gitignores = self._walk_once(
                inputs, cache, relist_all=relist_all, now_ns=now_ns)
        except _Restart:
            relist_all = True
            changes, new_cache, gitignores = self._walk_once(
                inputs, {}, relist_all=True, now_ns=now_ns)
        if relist_all:
            # The ignore files the walk found ARE the matcher's inputs now.
            inputs.gitignores = gitignores
            inputs.gitignore_stats = {
                g: _stat_list(os.path.join(self.root_s, g)) for g in gitignores}
        changes.mode = "full" if full else "walk"
        changes.nested = list(self.nested)
        changes.started_at = started
        changes.stats = dict(self.stats)
        self._store(inputs, new_cache, full_cache=relist_all, cache_before=cache,
                    started=started, full=full)
        return changes

    def _load_cache(self) -> dict:
        rows = self.db.fetchall(
            "SELECT rel, mtime_ns, ino, dev, racy, listing FROM cortex_dir_cache "
            "WHERE root = ?", (self.root_s,))
        return {r["rel"]: r for r in rows}

    def _walk_once(self, inputs: _Inputs, cache: dict, *, relist_all: bool, now_ns: int):
        changes = RootChanges(root=self.root, mode="walk", complete=True)
        new_cache: dict[str, tuple] = {}
        matcher = None
        gitignores: list[str] = []
        if relist_all:
            # The verdicts depend on every .gitignore, found by the same walk:
            # list first, then compile once, then classify.
            listed = self._list_tree(inputs)
            gitignores = self._ordered_gitignores(listed)
            inputs.gitignores = gitignores
            matcher = self.compile(inputs)
            order = list(listed)
        else:
            order = None
            listed = None

        stack = [""] if order is None else None
        idx = 0
        while True:
            if order is not None:
                if idx >= len(order):
                    break
                rel = order[idx]
                idx += 1
            else:
                if not stack:
                    break
                rel = stack.pop()
            abs_dir = os.path.join(self.root_s, rel) if rel else self.root_s
            if order is not None:
                st, raw = listed[rel]
                listing = self._classify(matcher, abs_dir, rel, raw)
            else:
                st = FileStat.at(abs_dir)
                if st is None:
                    continue
                row = cache.get(rel)
                if (row is not None and not row["racy"]
                        and (row["mtime_ns"], row["ino"], row["dev"]) == (st.mtime_ns, st.ino, st.dev)):
                    listing = json.loads(row["listing"])
                    self.stats["dirs_cached"] += 1
                else:
                    if matcher is None:
                        matcher = self.compile(inputs)
                    listing = self._listing(matcher, abs_dir, rel)
                    known = row is not None and json.loads(row["listing"]).get("g")
                    if listing["g"] != bool(known) and (listing["g"] or known):
                        raise _Restart()
                stack.extend(f"{rel}/{d}" if rel else d for d in reversed(listing["d"]))
            new_cache[rel] = (st.mtime_ns, st.ino, st.dev,
                              1 if is_racy(st.mtime_ns, now_ns) else 0, listing)
            for name in listing["f"]:
                p = os.path.join(abs_dir, name)
                self.stats["files_statted"] += 1
                fst = FileStat.at(p)
                if fst is not None:
                    changes.candidates[p] = fst
            if listing["x"]:
                changes.ext_counts[abs_dir] = listing["x"]
            if listing["s"]:
                changes.sidecars[abs_dir] = FileStat.at(os.path.join(abs_dir, SIDECAR_NAME))
        changes._matcher = matcher
        return changes, new_cache, gitignores

    def _list_tree(self, inputs: _Inputs) -> dict:
        """Every directory the walk reaches → (stat, raw listing), top-down.
        Pruning needs no .gitignore (directory names, worktrees, nested roots)."""
        from .exclusions import ExclusionMatcher

        pruner = ExclusionMatcher(root=self.root, worktree_dirs=frozenset(inputs.worktree_dirs))
        listed: dict[str, tuple] = {}
        stack = [""]
        while stack:
            rel = stack.pop()
            abs_dir = os.path.join(self.root_s, rel) if rel else self.root_s
            st = FileStat.at(abs_dir)
            if st is None:
                continue
            subdirs, files = self._scandir(abs_dir)
            self.stats["dirs_listed"] += 1
            kept = self._prune(pruner, abs_dir, rel, subdirs)
            listed[rel] = (st, (kept, files))
            stack.extend(f"{rel}/{d}" if rel else d for d in reversed(kept))
        return listed

    @staticmethod
    def _ordered_gitignores(listed: dict) -> list[str]:
        out = [(rel.count("/") + (1 if rel else 0), rel)
               for rel, (_st, (_d, files)) in listed.items() if GITIGNORE_NAME in files]
        out.sort()
        return [f"{rel}/{GITIGNORE_NAME}" if rel else GITIGNORE_NAME for _depth, rel in out]

    def _classify(self, matcher, abs_dir: str, rel: str, raw) -> dict:
        from .exclusions import DATA_EXHAUST_EXTENSIONS

        kept_dirs, files = raw
        cands, counts = [], {}
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in DATA_EXHAUST_EXTENSIONS:
                counts[ext] = counts.get(ext, 0) + 1
            if not is_candidate_name(name, self.rules):
                continue
            self.stats["exclusion_checks"] += 1
            if matcher.is_excluded(f"{rel}/{name}" if rel else name):
                continue
            cands.append(name)
        return {"d": kept_dirs, "f": cands, "x": counts,
                "g": GITIGNORE_NAME in files, "s": SIDECAR_NAME in files}

    def _store(self, inputs: _Inputs, new_cache: dict, *, full_cache: bool,
               cache_before: dict, started: float, full: bool) -> None:
        changed = []
        for rel, (m, i, d, racy, listing) in new_cache.items():
            old = cache_before.get(rel)
            if (not full_cache and old is not None and not old["racy"] and not racy
                    and (old["mtime_ns"], old["ino"], old["dev"]) == (m, i, d)):
                continue
            changed.append((self.root_s, rel, m, i, d, racy,
                            json.dumps(listing, separators=(",", ":"))))
        cols = {"signature": inputs.signature(), "inputs": inputs.to_json(),
                "last_walk_started": started}
        if full:
            cols["last_full_started"] = started
        with self.db.write() as conn:
            if full_cache:
                conn.execute("DELETE FROM cortex_dir_cache WHERE root = ?", (self.root_s,))
            else:
                gone = [rel for rel in cache_before if rel not in new_cache]
                if gone:
                    conn.executemany(
                        "DELETE FROM cortex_dir_cache WHERE root = ? AND rel = ?",
                        [(self.root_s, rel) for rel in gone])
            if changed:
                conn.executemany(
                    "INSERT OR REPLACE INTO cortex_dir_cache "
                    "(root, rel, mtime_ns, ino, dev, racy, listing) VALUES (?,?,?,?,?,?,?)",
                    changed)
            _save_root_state(self.db, self.root_s, **cols)


def _reachable(root: Path) -> bool:
    """A missing, non-directory or EMPTY root (an unmounted mountpoint) is
    unreachable: never read it as "every file was deleted"."""
    try:
        if not root.is_dir():
            return False
        with os.scandir(root) as it:
            return next(it, None) is not None
    except OSError:
        return False


def detect(root: Path, *, full: bool = False, nested=None, extra_deny=(),
           extra_keep=(), db=None) -> Optional[RootChanges]:
    """Every eligible file of ``root`` with its stat, from a walk that reuses
    the directory cache (``full=True`` re-lists every directory and rebuilds
    the matcher — the daily safety net). None when the root is unreachable."""
    root = Path(root)
    if not _reachable(root):
        return None
    db = _db(db)
    return _Walker(root, db, nested=nested, extra_deny=extra_deny,
                   extra_keep=extra_keep).walk(full=full)


def root_matcher(root: Path, db=None, nested=None):
    """The root's matcher compiled from its remembered inputs (no tree walk);
    falls back to build_matcher when the root has never been walked."""
    from .exclusions import build_matcher

    db = _db(db)
    w = _Walker(Path(root), db, nested=nested)
    state = _root_state(db, str(root))
    stored = _Inputs.from_json(state["inputs"]) if state else None
    if stored is None:
        return build_matcher(Path(root)), w
    return w.compile(w.current_inputs(stored)), w


def walk_signature_ok(root: Path, db=None, nested=None) -> bool:
    """Whether the remembered matcher inputs still hold (no .gitignore,
    override or worktree change) — a dirty-queue pass may then trust its
    cached verdicts; otherwise it must walk."""
    db = _db(db)
    state = _root_state(db, str(root))
    stored = _Inputs.from_json(state["inputs"]) if state else None
    if stored is None or not state["signature"]:
        return False
    w = _Walker(Path(root), db, nested=nested)
    cur = w.current_inputs(stored)
    return state["signature"] == cur.signature()


def detect_dirty(root: Path, entries: Iterable[tuple[str, str]], *, db=None,
                 nested=None) -> Optional[RootChanges]:
    """Turn the watcher's dirty entries for ``root`` — (kind, absolute path),
    kind in file | gone | dir | dir_gone | meta — into a RootChanges the
    consumers handle exactly like a walk's (``complete=False``).

    A ``meta`` entry (a .gitignore changed) or a matcher-input change makes the
    exclusion verdicts suspect: returns None and the caller walks instead.
    """
    root = Path(root)
    if not _reachable(root):
        return None
    db = _db(db)
    entries = list(entries)
    if any(kind in ("meta", "rescan") for kind, _ in entries):
        return None
    if not walk_signature_ok(root, db, nested=nested):
        return None
    w = _Walker(root, db, nested=nested)

    class _LazyMatcher:
        """Compiled on the first entry that needs a verdict: an idle root
        (no entries) costs no .gitignore read and no pathspec compile."""

        _m = None

        def __getattr__(self, name):
            if _LazyMatcher._m is None:
                state = _root_state(db, str(root))
                stored = _Inputs.from_json(state["inputs"]) if state else None
                _LazyMatcher._m = w.compile(w.current_inputs(stored))
            return getattr(_LazyMatcher._m, name)

    matcher = _LazyMatcher()
    ch = RootChanges(root=root, mode="delta", complete=False, started_at=time.time())
    root_s = str(root)
    rules = w.rules
    nested_set = w.nested_set

    def admitted(path: str) -> Optional[str]:
        """Root-relative path when a walk would reach and keep this file."""
        try:
            rel = os.path.relpath(path, root_s)
        except ValueError:
            return None
        if rel.startswith(".."):
            return None
        relp = Path(rel)
        if any(rel == n or rel.startswith(n + "/") for n in nested_set):
            return None
        if not matcher.reaches(relp.parent):
            return None
        if not is_candidate_name(relp.name, rules):
            return None
        w.stats["exclusion_checks"] += 1
        return None if matcher.is_excluded(rel) else rel

    def add_file(path: str) -> None:
        name = os.path.basename(path)
        d = os.path.dirname(path)
        if name == SIDECAR_NAME:
            ch.sidecars[d] = FileStat.at(path)
            return
        if not os.path.isfile(path):
            ch.gone.add(path)
            return
        if admitted(path) is None:
            ch.gone.add(path)  # no longer eligible: consumers drop their rows
            return
        st = FileStat.at(path)
        if st is None:
            ch.gone.add(path)
            return
        ch.candidates[path] = st
        if d not in ch.ext_counts:
            from .exclusions import DATA_EXHAUST_EXTENSIONS

            if os.path.splitext(name)[1].lower() in DATA_EXHAUST_EXTENSIONS:
                counts: dict = {}
                try:
                    for n in os.listdir(d):
                        e = os.path.splitext(n)[1].lower()
                        if e in DATA_EXHAUST_EXTENSIONS:
                            counts[e] = counts.get(e, 0) + 1
                except OSError:
                    pass
                ch.ext_counts[d] = counts

    def add_tree(path: str) -> None:
        """A directory appeared (created or moved in): everything under it."""
        try:
            rel = os.path.relpath(path, root_s)
        except ValueError:
            return
        if rel.startswith("..") or not matcher.reaches(Path(rel)):
            return
        if any(rel == n or rel.startswith(n + "/") for n in nested_set):
            return
        for dirpath, dirnames, filenames in os.walk(path, onerror=lambda _e: None):
            drel = os.path.relpath(dirpath, root_s)
            dirnames[:] = w._prune(matcher, dirpath, drel, dirnames)
            for f in filenames:
                add_file(os.path.join(dirpath, f))

    for kind, path in entries:
        if kind == "file":
            add_file(path)
        elif kind == "gone":
            if os.path.basename(path) == SIDECAR_NAME:
                ch.sidecars[os.path.dirname(path)] = None
            elif not os.path.exists(path):
                ch.gone.add(path)
            else:
                add_file(path)  # deleted and re-created before we looked
        elif kind == "dir":
            add_tree(path)
        elif kind == "dir_gone":
            if os.path.isdir(path):
                add_tree(path)
            else:
                ch.gone_prefixes.add(path.rstrip("/"))
    for p in list(ch.gone):
        ch.candidates.pop(p, None)
    ch._matcher = _LazyMatcher._m
    ch.nested = list(w.nested)
    ch.stats = dict(w.stats)
    return ch


def gone_paths(ch: RootChanges, rows: dict[str, StatRow], index: StatIndex) -> list[str]:
    """The paths a consumer must drop: absent from a complete walk, named gone,
    or under a removed directory — and really not there any more (a file that
    is still on disk under another registered root is the other root's)."""
    out: list[str] = []
    if ch.complete:
        cand = ch.candidates
        out = [p for p, r in rows.items() if r.state != STATE_META and p not in cand]
    else:
        out = [p for p in ch.gone if p in rows]
        for prefix in ch.gone_prefixes:
            for p, r in index.rows_under(prefix).items():
                if r.state != STATE_META and not os.path.exists(p):
                    out.append(p)
    return out


def split_gone(ch: RootChanges, paths: Iterable[str]) -> tuple[list[str], list[str]]:
    """(drop, forget): ``drop`` = vanished or now excluded — the consumer
    removes what it derived from them; ``forget`` = still on disk under a
    nested registered root, whose own pass owns it from now on — only the
    row goes, never the other root's documents."""
    root_s = str(ch.root)
    drop, forget = [], []
    for p in paths:
        if os.path.exists(p):
            rel = os.path.relpath(p, root_s)
            if any(rel == n or rel.startswith(n + "/") for n in ch.nested):
                forget.append(p)
                continue
        drop.append(p)
    return drop, forget


def root_state(root: Path, db=None) -> Optional[dict]:
    db = _db(db)
    return _root_state(db, str(root))


def note_consistency(root: Path, db=None) -> None:
    db = _db(db)
    _save_root_state(db, str(root), last_consistency=time.time())


# ---------------------------------------------------------------------------
# one-time seeding of the scanner rows from the old git marker
# ---------------------------------------------------------------------------


def seed_scan_rows(root: Path, ch: RootChanges, index: StatIndex) -> int:
    """First stat-index pass of a git root: files the old regime would not
    have rescanned (tracked, unchanged since ``.agent_scan_marker``) are
    recorded as scanned at their current stat, so the switch costs no
    re-parse of the whole corpus. Untracked and changed files are left for the
    scanner. Returns the number of rows seeded; 0 when there is no marker."""
    marker = root / ".agent_scan_marker"
    try:
        commit = marker.read_text().strip()
    except OSError:
        return 0
    if not commit:
        return 0

    def git(*args) -> Optional[set[str]]:
        try:
            out = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                 text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode != 0:
            return None
        return {ln for ln in out.stdout.splitlines() if ln}

    top = git("rev-parse", "--show-toplevel")
    tracked = git("ls-files")
    changed = git("diff", "--name-only", commit)
    if not top or tracked is None or changed is None:
        return 0
    base = Path(next(iter(top)))
    # git prints paths relative to the toplevel for diff, to cwd (-C root) for ls-files
    changed_abs = {str(base / n) for n in changed}
    tracked_abs = {str(root / n) for n in tracked}
    n = 0
    for p, st in ch.candidates.items():
        if p in tracked_abs and p not in changed_abs and not is_racy(st.mtime_ns):
            index.record(p, str(root), st, state=STATE_DONE, recheck_after=0.0)
            n += 1
    index.flush()
    return n
