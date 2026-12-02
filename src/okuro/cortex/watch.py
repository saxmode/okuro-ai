# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: inotify watcher over the cortex roots feeding a debounced dirty queue, so an edit is indexed within seconds and an idle pass reads nothing
# index:
#   imports
#   constants
#   def watcher_enabled
#   class Inotify
#   class CortexWatcher
#   def claim_dirty
#   def release_dirty
#   def watch_states
#   def covers
#   async def run_watcher
# AGENT_HEADER_END -->
"""Change notification for cortex: inotify instead of looking.

The watcher runs inside okuro-daemon (the long-lived process; it runs as the
user, so inotify, not fanotify). It watches every directory a cortex walk
reaches — the same pruning as the walk: never ``.git``, ``node_modules``,
``.venv``, dot-directories, linked worktrees, or another root's tree — and
turns events into rows of ``cortex_dirty``; after a quiet second it asks the
scheduler for a ``cortex`` run, which indexes exactly those paths
(okuro.cortex.changes.detect_dirty).

The dirty queue is authoritative for a root only while the watcher vouches
for it (``cortex_watch_state``): status ``watching``, a fresh heartbeat, and
a stat walk of the root that STARTED after the last moment events could have
been missed (``invalid_at``: the end of the watch setup, a queue overflow).
Anything else — the watcher down, ``IN_Q_OVERFLOW``, the watch limit
(``ENOSPC``), a network/FUSE filesystem where inotify misses remote writes —
makes the next pass walk that root through the stat index instead, so the
watcher only ever makes a pass cheaper, never less correct.
"""

from __future__ import annotations

import asyncio
import ctypes
import errno
import logging
import os
import select
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

WATCH_ENV = "OKURO_CORTEX_WATCH"            # "0" disables the watcher
DEBOUNCE_S = 1.0          # quiet time before a burst is written + a run asked for
MAX_DELAY_S = 5.0         # a continuous stream is still flushed this often
MIN_RUN_GAP_S = 5.0       # at most one triggered run per this many seconds
HEARTBEAT_S = 60.0
HEARTBEAT_STALE_S = 180.0  # an older heartbeat = the watcher is gone
ROOTS_REFRESH_S = 300.0
COLLAPSE_AT = 20_000      # more pending paths than this for one root → "rescan"

IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_UNMOUNT = 0x00002000
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_DONT_FOLLOW = 0x02000000
IN_EXCL_UNLINK = 0x04000000
IN_ISDIR = 0x40000000

WATCH_MASK = (IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO
              | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF
              | IN_ONLYDIR | IN_DONT_FOLLOW | IN_EXCL_UNLINK)

#: Filesystems where a write made by another machine produces no local event.
UNRELIABLE_FS = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs",
    "davfs", "ncpfs", "gpfs", "lustre", "fuse", "fuseblk", "sshfs", "virtiofs",
})

#: The watcher's share of the user's inotify budget (fs.inotify.max_user_watches,
#: one per-USER kernel limit shared by every program of that user — editors,
#: vite, GNOME search, ...). Measured 2026-11-15: taking watches greedily until
#: ENOSPC held 28.6k of the default 65,536 and `pnpm dev` failed with ENOSPC.
#: Beyond its share the watcher stops adding watches and the remaining roots
#: fall back to stat walks, exactly as on ENOSPC. Override: OKURO_CORTEX_WATCH_SHARE.
WATCH_SHARE_DEFAULT = 0.25
WATCH_SHARE_ENV = "OKURO_CORTEX_WATCH_SHARE"
#: Budget when the limit cannot be read (keeps the watcher modest, never greedy).
WATCH_BUDGET_FALLBACK = 8192
_MAX_USER_WATCHES = "/proc/sys/fs/inotify/max_user_watches"


def _max_user_watches() -> int:
    try:
        return int(Path(_MAX_USER_WATCHES).read_text())
    except (OSError, ValueError):
        return -1


def watch_budget(limit: Optional[int] = None) -> int:
    """How many watches the cortex watcher may hold: its share of the user's
    max_user_watches (default 25 %), never the whole budget."""
    share = WATCH_SHARE_DEFAULT
    raw = os.environ.get(WATCH_SHARE_ENV, "").strip()
    if raw:
        try:
            v = float(raw)
            if 0.0 < v <= 1.0:
                share = v
            else:
                log.warning("%s=%r outside (0, 1] — using %.2f", WATCH_SHARE_ENV, raw, share)
        except ValueError:
            log.warning("%s=%r is not a number — using %.2f", WATCH_SHARE_ENV, raw, share)
    limit = _max_user_watches() if limit is None else int(limit)
    if limit <= 0:
        return WATCH_BUDGET_FALLBACK
    return max(1, int(limit * share))


STATUS_STARTING = "starting"
STATUS_WATCHING = "watching"
STATUS_LIMIT = "limit"              # ENOSPC or own budget: not every directory is watched
STATUS_UNSUPPORTED = "unsupported"  # network / FUSE filesystem
STATUS_LOST = "lost"                # the root itself moved / was unmounted

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cortex_dirty (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    root  TEXT NOT NULL,
    path  TEXT NOT NULL,
    kind  TEXT NOT NULL,
    at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cortex_watch_state (
    root        TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    since       REAL,
    invalid_at  REAL NOT NULL DEFAULT 0,
    heartbeat   REAL NOT NULL DEFAULT 0,
    watches     INTEGER NOT NULL DEFAULT 0,
    pid         INTEGER,
    detail      TEXT
);
"""

_SCHEMA_FLAG = "_cortex_watch_schema"


def ensure_schema(db) -> None:
    if getattr(db, _SCHEMA_FLAG, False):
        return
    db.conn.executescript(_SCHEMA)
    try:
        setattr(db, _SCHEMA_FLAG, True)
    except AttributeError:
        pass


def _db(db=None):
    if db is None:
        from okuro.db import get_db

        db = get_db()
    ensure_schema(db)
    return db


def watcher_enabled() -> bool:
    """On by default on Linux; ``OKURO_CORTEX_WATCH=0`` or the legacy change
    detection turns it off (the passes then walk the stat index)."""
    from .changes import legacy_mode

    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get(WATCH_ENV, "").strip().lower() in ("0", "false", "no", "off"):
        return False
    return not legacy_mode()


# ---------------------------------------------------------------------------
# inotify (ctypes — no dependency; watchdog cannot prune what it watches)
# ---------------------------------------------------------------------------

_EVENT_HEAD = struct.Struct("iIII")


class Inotify:
    """Thin inotify(7) binding. ``read`` returns (wd, mask, cookie, name)."""

    def __init__(self):
        if not sys.platform.startswith("linux"):
            # watcher_enabled() keeps it off elsewhere; built anyway, say why.
            raise OSError(errno.ENOSYS, f"inotify(7) is Linux-only — not on {sys.platform}")
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._libc.inotify_init1.argtypes = [ctypes.c_int]
        self._libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            e = ctypes.get_errno()
            raise OSError(e, os.strerror(e))
        self.fd = fd
        self._poll = select.poll()
        self._poll.register(fd, select.POLLIN)

    def add_watch(self, path: str, mask: int = WATCH_MASK) -> int:
        wd = self._libc.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if wd < 0:
            e = ctypes.get_errno()
            raise OSError(e, os.strerror(e), path)
        return wd

    def rm_watch(self, wd: int) -> None:
        self._libc.inotify_rm_watch(self.fd, wd)  # EINVAL for a gone watch: fine

    def read(self, timeout: float) -> list[tuple[int, int, int, str]]:
        if not self._poll.poll(int(timeout * 1000)):
            return []
        out = []
        while True:
            try:
                buf = os.read(self.fd, 1 << 16)
            except BlockingIOError:
                break
            if not buf:
                break
            i = 0
            while i + _EVENT_HEAD.size <= len(buf):
                wd, mask, cookie, length = _EVENT_HEAD.unpack_from(buf, i)
                i += _EVENT_HEAD.size
                name = buf[i:i + length].split(b"\0", 1)[0]
                i += length
                out.append((wd, mask, cookie, os.fsdecode(name)))
        return out

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


def _mount_fstype(path: str) -> Optional[str]:
    """The filesystem type of the mount ``path`` lives on (longest mountpoint)."""
    best, fstype = "", None
    try:
        with open("/proc/self/mountinfo") as fh:
            for line in fh:
                left, _, right = line.partition(" - ")
                mp = left.split()[4].replace("\\040", " ")
                if (path == mp or path.startswith(mp.rstrip("/") + "/")) and len(mp) > len(best):
                    best, fstype = mp, right.split()[0]
    except OSError:
        return None
    return fstype


def _fs_unreliable(fstype: Optional[str]) -> bool:
    if not fstype:
        return False
    return fstype in UNRELIABLE_FS or fstype.startswith("fuse.")


# ---------------------------------------------------------------------------
# the watcher
# ---------------------------------------------------------------------------


class _Root:
    def __init__(self, path: str, pruner, nested: set[str]):
        self.path = path
        self.pruner = pruner
        self.nested = nested          # absolute paths of nested registered roots
        self.status = STATUS_STARTING
        self.since: Optional[float] = None
        self.invalid_at = time.time()
        self.watches = 0
        self.detail = ""


class CortexWatcher:
    """Watches every registered root; events become ``cortex_dirty`` rows.

    ``backend`` is an :class:`Inotify` (or a fake with the same four calls in
    tests); ``roots_fn`` returns the root paths; ``on_dirty`` is called (from
    the watcher thread) after a flush that holds work for a cortex pass.
    """

    def __init__(self, *, backend=None, roots_fn: Optional[Callable[[], list]] = None,
                 on_dirty: Optional[Callable[[], None]] = None, db=None,
                 clock: Callable[[], float] = time.time, budget: Optional[int] = None):
        self.backend = backend if backend is not None else Inotify()
        #: most watches this watcher may hold (its share of max_user_watches)
        self.budget = watch_budget() if budget is None else int(budget)
        self.budget_hit = False
        self._roots_fn = roots_fn or _registered_root_paths
        self.on_dirty = on_dirty
        self.db = db
        self.clock = clock
        self.roots: dict[str, _Root] = {}
        self.wd_to: dict[int, tuple[str, str]] = {}   # wd -> (root, directory)
        self.dir_wd: dict[str, int] = {}              # directory -> wd
        self.pending: dict[tuple[str, str], str] = {}  # (root, path) -> kind
        self._triggering = False
        self._first_pending = 0.0
        self._last_event = 0.0
        self._last_run_request = 0.0
        self._last_heartbeat = 0.0
        self._last_roots = 0.0
        self._rules = None
        self.limit_hit = False
        self.needed_watches = 0

    # --- setup ---------------------------------------------------------------

    def _database(self):
        if self.db is None:
            self.db = _db()
        else:
            ensure_schema(self.db)
        return self.db

    def _pruner(self, root: str):
        from .exclusions import ExclusionMatcher, _linked_worktree_dirs

        return ExclusionMatcher(root=Path(root),
                                worktree_dirs=_linked_worktree_dirs(Path(root)))

    def sync_roots(self) -> None:
        """Watch new roots, drop removed ones (called at start and every
        ROOTS_REFRESH_S — a root registered while the daemon runs)."""
        self._last_roots = self.clock()
        want = sorted({str(Path(p)) for p in self._roots_fn()}, key=len)
        for gone in [r for r in self.roots if r not in want]:
            self._drop_root(gone)
        for r in want:
            nested = {n for n in want if n != r and n.startswith(r.rstrip("/") + "/")}
            if r in self.roots:
                self.roots[r].nested = nested
                continue
            self._add_root(r, nested)
        self.heartbeat(force=True)

    def _add_root(self, root: str, nested: set[str]) -> None:
        info = _Root(root, self._pruner(root), nested)
        self.roots[root] = info
        if _fs_unreliable(_mount_fstype(root)):
            info.status = STATUS_UNSUPPORTED
            info.detail = f"filesystem {_mount_fstype(root)}: inotify misses remote writes"
            return
        if self.limit_hit:
            info.status = STATUS_LIMIT
            return
        ok = self._watch_tree(root, root, mark_files=False)
        info.invalid_at = self.clock()   # covered only by a walk that starts after this
        info.since = info.invalid_at
        info.status = STATUS_WATCHING if ok else STATUS_LIMIT

    def _drop_root(self, root: str) -> None:
        mine = [d for d, w in self.dir_wd.items() if self.wd_to.get(w, (None,))[0] == root]
        for d in mine:
            if d in self.dir_wd:
                self._unwatch(d)
        self.roots.pop(root, None)
        try:
            self._database().execute("DELETE FROM cortex_watch_state WHERE root = ?", (root,))
        except Exception:  # noqa: BLE001
            log.debug("watch state row not removed for %s", root, exc_info=True)

    def _skip_dir(self, info: _Root, parent: str, name: str) -> bool:
        if not info.pruner.prune_dirs(parent, [name]):
            return True
        return os.path.join(parent, name) in info.nested

    def _watch_tree(self, root: str, top: str, *, mark_files: bool) -> bool:
        """Watch ``top`` and every directory below it a walk would reach.
        ``mark_files`` (a directory that appeared after setup) also queues its
        files, which may have been written before the watch existed. False
        when the watch limit was hit."""
        info = self.roots[root]
        stack = [top]
        while stack:
            d = stack.pop()
            if d not in self.dir_wd and len(self.dir_wd) >= self.budget:
                self._on_limit(root, top, budget=True)
                return False
            try:
                wd = self.backend.add_watch(d)
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    self._on_limit(root, top)
                    return False
                continue  # vanished / unreadable: nothing to watch there
            self.wd_to[wd] = (root, d)
            if d not in self.dir_wd:
                info.watches += 1
            self.dir_wd[d] = wd
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                continue
            for e in entries:
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if not self._skip_dir(info, d, e.name):
                        stack.append(e.path)
                elif mark_files and self._relevant(e.name):
                    self._queue(root, e.path, "file")
        return True

    def _on_limit(self, root: str, top: str, *, budget: bool = False) -> None:
        """ENOSPC, or the watcher's own budget reached: stop adding watches;
        the remaining roots fall back to stat walks. The log names the exact
        number of watches the roots need."""
        self.limit_hit = True
        self.budget_hit = self.budget_hit or budget
        need = self.count_dirs()
        self.needed_watches = need
        limit = _max_user_watches()
        info = self.roots[root]
        info.status = STATUS_LIMIT
        if budget:
            info.detail = (f"cortex watch budget reached ({self.budget} watches = its share "
                           f"of max_user_watches={limit}); the cortex roots need {need} "
                           f"watches — the rest fall back to stat walks (raise "
                           f"fs.inotify.max_user_watches or {WATCH_SHARE_ENV} to watch all)")
            log.warning("cortex watch: %s", info.detail)
            return
        info.detail = (f"inotify watch limit reached (max_user_watches={limit}); the "
                       f"cortex roots need {need} watches for themselves alone, plus "
                       "what other processes of this user hold")
        log.error("cortex watch: %s — falling back to stat walks", info.detail)

    def count_dirs(self) -> int:
        """Directories the watcher needs across every root (no watch added)."""
        n = 0
        for root, info in self.roots.items():
            stack = [root]
            while stack:
                d = stack.pop()
                n += 1
                try:
                    with os.scandir(d) as it:
                        for e in it:
                            try:
                                if e.is_dir(follow_symlinks=False) and not self._skip_dir(info, d, e.name):
                                    stack.append(e.path)
                            except OSError:
                                continue
                except OSError:
                    continue
        return n

    def _unwatch(self, directory: str, *, rm: bool = True) -> None:
        """Forget ``directory`` and everything below it."""
        base = directory.rstrip("/") + "/"
        for d in [d for d in self.dir_wd if d == directory or d.startswith(base)]:
            wd = self.dir_wd.pop(d)
            r, _ = self.wd_to.pop(wd, (None, None))
            if r in self.roots:
                self.roots[r].watches -= 1
            if rm:
                self.backend.rm_watch(wd)

    # --- events --------------------------------------------------------------

    def _relevant(self, name: str) -> bool:
        from .changes import GITIGNORE_NAME, SIDECAR_NAME, _candidate_rules, is_candidate_name

        if self._rules is None:
            self._rules = _candidate_rules()
        return name in (GITIGNORE_NAME, SIDECAR_NAME) or is_candidate_name(name, self._rules)

    def _queue(self, root: str, path: str, kind: str) -> None:
        now = self.clock()
        if not self.pending:
            self._first_pending = now
        self._last_event = now
        self.pending[(root, path)] = kind

    def handle(self, events: Iterable[tuple[int, int, int, str]]) -> None:
        from .changes import GITIGNORE_NAME

        for wd, mask, _cookie, name in events:
            if mask & IN_Q_OVERFLOW:
                self.overflow()
                continue
            where = self.wd_to.get(wd)
            if where is None:
                continue
            root, d = where
            info = self.roots.get(root)
            if info is None:
                continue
            if mask & IN_IGNORED:
                if self.dir_wd.get(d) == wd:
                    self.dir_wd.pop(d, None)
                    info.watches -= 1
                self.wd_to.pop(wd, None)
                continue
            if mask & (IN_DELETE_SELF | IN_MOVE_SELF | IN_UNMOUNT):
                if d == root:
                    info.status = STATUS_LOST
                    info.invalid_at = self.clock()
                    info.detail = "the root directory itself moved or was unmounted"
                    self._queue(root, root, "rescan")
                continue
            path = os.path.join(d, name)
            if mask & IN_ISDIR:
                if mask & (IN_CREATE | IN_MOVED_TO):
                    if self._skip_dir(info, d, name):
                        continue
                    if path in self.dir_wd:
                        self._unwatch(path, rm=False)
                    if not self._watch_tree(root, path, mark_files=True):
                        info.invalid_at = self.clock()
                    self._queue(root, path, "dir")
                elif mask & (IN_DELETE | IN_MOVED_FROM):
                    if path in self.dir_wd:
                        self._unwatch(path, rm=bool(mask & IN_MOVED_FROM))
                    self._queue(root, path, "dir_gone")
                continue
            if not self._relevant(name):
                continue
            if name == GITIGNORE_NAME:
                self._queue(root, path, "meta")
            elif mask & (IN_DELETE | IN_MOVED_FROM):
                self._queue(root, path, "gone")
            else:
                self._queue(root, path, "file")

    def overflow(self) -> None:
        """The kernel dropped events: every root's queue is incomplete."""
        now = self.clock()
        log.warning("cortex watch: inotify queue overflow — the next pass walks every root")
        for root, info in self.roots.items():
            info.invalid_at = now
            self._queue(root, root, "rescan")
        self.heartbeat(force=True)

    # --- flushing ------------------------------------------------------------

    def flush_due(self) -> bool:
        if not self.pending:
            return False
        now = self.clock()
        return now - self._last_event >= DEBOUNCE_S or now - self._first_pending >= MAX_DELAY_S

    def flush(self) -> int:
        """Write the pending paths; ask for a run when any of them is work
        (a sidecar write is cortex's own output — it waits for the next pass)."""
        from .changes import SIDECAR_NAME

        if not self.pending:
            return 0
        pending, self.pending = self.pending, {}
        now = self.clock()
        per_root: dict[str, list] = {}
        for (root, path), kind in pending.items():
            per_root.setdefault(root, []).append((root, path, kind, now))
        rows: list[tuple] = []
        for root, items in per_root.items():
            if len(items) > COLLAPSE_AT:
                rows.append((root, root, "rescan", now))
            else:
                rows.extend(items)
        db = self._database()
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO cortex_dirty (root, path, kind, at) VALUES (?, ?, ?, ?)", rows)
        work = any(not (k == "file" and os.path.basename(p) == SIDECAR_NAME)
                   for _r, p, k, _t in rows)
        if work:
            self.request_run()
        return len(rows)

    def request_run(self) -> None:
        now = self.clock()
        if self.on_dirty is None:
            return
        if now - self._last_run_request < MIN_RUN_GAP_S:
            self._triggering = True   # asked again once the gap has passed
            return
        self._last_run_request = now
        self._triggering = False
        try:
            self.on_dirty()
        except Exception:  # noqa: BLE001 — the 5-minute tick still runs
            log.warning("cortex watch: run request failed", exc_info=True)

    def heartbeat(self, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._last_heartbeat < HEARTBEAT_S:
            return
        self._last_heartbeat = now
        rows = [(r, i.status, i.since, i.invalid_at, now, i.watches, os.getpid(), i.detail)
                for r, i in self.roots.items()]
        if not rows:
            return
        db = self._database()
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO cortex_watch_state (root, status, since, invalid_at, heartbeat, "
                "watches, pid, detail) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(root) DO UPDATE SET "
                "status=excluded.status, since=excluded.since, invalid_at=excluded.invalid_at, "
                "heartbeat=excluded.heartbeat, watches=excluded.watches, pid=excluded.pid, "
                "detail=excluded.detail", rows)

    def step(self, timeout: float = 0.5) -> None:
        """One loop iteration: read, flush when due, heartbeat, refresh roots."""
        events = self.backend.read(timeout)
        if events:
            self.handle(events)
        if self.flush_due():
            self.flush()
        elif self._triggering and self.clock() - self._last_run_request >= MIN_RUN_GAP_S:
            self.request_run()
        self.heartbeat()
        if self.clock() - self._last_roots >= ROOTS_REFRESH_S:
            self.sync_roots()

    def run(self, stop: threading.Event) -> None:
        t0 = time.process_time()
        self.sync_roots()
        log.info(
            "cortex watch: %d directories watched across %d roots in %.1fs CPU (%s)",
            len(self.dir_wd), len(self.roots), time.process_time() - t0,
            ", ".join(f"{s}={n}" for s, n in self.status_counts().items()),
        )
        try:
            while not stop.is_set():
                self.step()
        finally:
            if self.pending:
                try:
                    self.flush()
                except Exception:  # noqa: BLE001
                    log.debug("final dirty flush failed", exc_info=True)
            self.backend.close()

    def status_counts(self) -> dict:
        out: dict = {}
        for i in self.roots.values():
            out[i.status] = out.get(i.status, 0) + 1
        return out


def _registered_root_paths() -> list[str]:
    from .roots import registered_roots

    return [str(r.path) for r in registered_roots()]


# ---------------------------------------------------------------------------
# the consuming side (a cortex pass, in the run_task child)
# ---------------------------------------------------------------------------


def claim_dirty(db=None, limit: int = 200_000) -> tuple[dict[str, list[tuple[str, str]]], int]:
    """The queued (kind, path) entries per root, and the highest id read."""
    db = _db(db)
    ensure_schema(db)
    rows = db.fetchall(
        "SELECT id, root, path, kind FROM cortex_dirty ORDER BY id LIMIT ?", (limit,))
    by_root: dict[str, list[tuple[str, str]]] = {}
    max_id = 0
    for r in rows:
        by_root.setdefault(r["root"], []).append((r["kind"], r["path"]))
        max_id = max(max_id, r["id"])
    return by_root, max_id


def release_dirty(max_id: int, roots: Iterable[str], db=None) -> None:
    """Delete the claimed entries of the roots this pass finished."""
    roots = list(roots)
    if not max_id or not roots:
        return
    db = _db(db)
    with db.write() as conn:
        for i in range(0, len(roots), 500):
            chunk = roots[i:i + 500]
            conn.execute(
                f"DELETE FROM cortex_dirty WHERE id <= ? AND root IN ({','.join('?' * len(chunk))})",
                (max_id, *chunk))


def drop_dirty_except(roots: Iterable[str], max_id: int, db=None) -> None:
    """Entries of roots that are no longer registered can never be consumed."""
    roots = list(roots)
    if not max_id:
        return
    db = _db(db)
    marks = ",".join("?" * len(roots)) or "NULL"
    db.execute(f"DELETE FROM cortex_dirty WHERE id <= ? AND root NOT IN ({marks})",
               (max_id, *roots))


def watch_states(db=None) -> dict[str, dict]:
    db = _db(db)
    ensure_schema(db)
    return {r["root"]: r for r in db.fetchall("SELECT * FROM cortex_watch_state")}


def covers(ws: Optional[dict], rs: Optional[dict], now: Optional[float] = None) -> bool:
    """Whether the dirty queue alone tells a pass everything that changed
    under a root: the watcher is watching it, alive, and a walk began after
    the last moment it could have missed an event."""
    now = time.time() if now is None else now
    if not ws or ws.get("status") != STATUS_WATCHING:
        return False
    if now - (ws.get("heartbeat") or 0) > HEARTBEAT_STALE_S:
        return False
    if not rs:
        return False
    return (rs.get("last_walk_started") or 0) > (ws.get("invalid_at") or 0)


# ---------------------------------------------------------------------------
# daemon entry point
# ---------------------------------------------------------------------------


async def run_watcher(stop_event: asyncio.Event, on_dirty: Callable[[], None]) -> None:
    """Run the watcher on a thread until ``stop_event`` (or cancellation)."""
    thread_stop = threading.Event()

    async def _relay():
        await stop_event.wait()
        thread_stop.set()

    relay = asyncio.create_task(_relay())
    try:
        watcher = CortexWatcher(on_dirty=on_dirty)
        await asyncio.to_thread(watcher.run, thread_stop)
    finally:
        thread_stop.set()
        relay.cancel()
