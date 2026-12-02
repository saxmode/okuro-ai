# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro state backup + restore — WAL-consistent okuro.db snapshots
#   plus EVERYTHING else in ~/.okuro that is not a regenerable cache, used by
#   `okuro backup` and the update flow. The corruption guard is stopping the
#   DB-writer services, not closing windows.
# index:
#   paths
#   def create_backup
#   def list_backups
#   def restore_backup
#   service control
# AGENT_HEADER_END -->
"""okuro state backup + restore.

Every backup is a self-contained directory under the backup root —
``backup.dir`` in config.yaml (or $OKURO_BACKUP_DIR), default
``~/.okuro/backups/``; see ``okuro.db.engine.backup_root``:

    <UTC-timestamp>-<label>/
        okuro.db          WAL-consistent online copy (sqlite3 .backup API)
        <every other entry of ~/.okuro>   config.yaml, keyring/, tokens,
                          corpora/, deliveries/, roles/, guard/, … — copied
                          as-is; other *.db files via the sqlite backup API
        manifest.json     timestamp, label, git sha, schema version, row
                          counts, the entries carried and the ones excluded

WHAT IS EXCLUDED, AND WHY IT IS A DENYLIST. The backup used to be an
allowlist — db, keyring, then three more folders added in 2026-08 — and it
drifted every time ~/.okuro gained a new kind of data: measured 2026-09-09,
config.yaml, the API tokens, corpora, deliveries and attachments (~1.8 GB
of data with no other copy) were not in it. The update stakes a user's data
on this backup, so the rule is inverted: EVERYTHING is carried except the
entries in EXCLUDED_ENTRIES, which are regenerable caches (models, indexes,
build output), clones with their own remotes, and the backups themselves.
A new kind of user data is therefore backed up on the day it appears.

STORES CONFIGURED OUTSIDE ~/.okuro. The blob store (``blobs.dir``: artifact
and transcript images) and the cold trace archive (``distill.archive_dir``)
may live on another volume. Both default inside ~/.okuro — a fresh install
is covered by the denylist above — but a configured root is not an entry of
~/.okuro, and was silently left out (found 2026-10-04: 898 MB of blobs).
They are carried under ``external/<name>/``. Both hold write-once,
content-addressed files, so a backup HARD-LINKS every file the previous
backup already holds and copies only what is new: N backups cost one copy
plus the growth, not N copies. Restore puts back only files missing at the
store's current root; it never overwrites one.

WHICH HOME, WHICH KEYRING. The okuro home is ``$OKURO_HOME`` when set (what
every okuro service reads), else the passwd home's ``.okuro`` as before. The
keyring vault is per UID BY DESIGN (``KeyringStorage``: the passwd home,
whatever ``$HOME`` or ``$OKURO_HOME`` say), so with ``OKURO_HOME`` set it is
not inside the okuro home. A backup of the install's own home therefore
carries the vault the keyring module really uses under ``keyring/``, and a
restore puts it back there. A caller that names a ``base`` backs up that tree,
its own ``keyring/`` included, as before.

Restore stops the DB-writer services first (so no stale process holds the
DB open), snapshots the CURRENT state as a safety net, swaps the files in,
then restarts. Pure SQLite + the OS-abstracting service manager → identical
on Linux (systemd-user) and macOS (launchd).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import stat
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import os

from okuro.keyring.storage import real_user_home

# Number of full backups to keep. Each is a complete copy of okuro.db, which
# can be multi-GB (cortex index + event telemetry), so the default is modest.
# Override with OKURO_BACKUP_RETENTION for machines with small DBs / lots of disk.
try:
    RETENTION = max(1, int(os.environ.get("OKURO_BACKUP_RETENTION", "5")))
except ValueError:
    RETENTION = 5

# Total byte budget for all full backups of a single okuro.db. A multi-GB DB
# (cortex index + event telemetry) × RETENTION would dwarf the disk, so the
# effective retention is ALSO capped by this budget. Override with
# OKURO_BACKUP_MAX_BYTES. Default 50 GB.
_DEFAULT_MAX_BACKUP_BYTES = 50 * 1024 ** 3


def _max_backup_bytes() -> int:
    try:
        return max(1, int(os.environ.get("OKURO_BACKUP_MAX_BYTES",
                                         str(_DEFAULT_MAX_BACKUP_BYTES))))
    except ValueError:
        return _DEFAULT_MAX_BACKUP_BYTES


def _effective_keep(db_size: int) -> int:
    """Retention capped so total full backups stay within the byte budget.

    A 24 GB DB with the 50 GB budget keeps 2; a 50 MB DB keeps the full
    RETENTION. Always at least 1.
    """
    if db_size <= 0:
        return RETENTION
    return min(RETENTION, max(1, _max_backup_bytes() // db_size))

#: Top-level entries of ~/.okuro that a backup deliberately does NOT carry.
#: Every one is regenerable from the network, from the repo, or from the
#: data that IS carried — or is itself a backup. Anything not listed here
#: ships in every backup, by construction.
EXCLUDED_ENTRIES = frozenset({
    "backups", ".deploy-backups",          # the backups themselves
    "hf", "models", "comfyui",             # downloaded model weights
    "cortex", "prism-cache", "cache",      # indexes and caches rebuilt by the daemon
    "webview", "voice-previews",           # build output / generated previews
    "repos",                               # managed clones with their own remotes
    "proof",                               # regenerable screenshots
    "logs",                                # runtime logs
    "scratch",                             # agents' working screenshots (swept)
    "run",                                 # runtime markers of live processes (relay shims)
})

#: The main database and its WAL sidecars — copied via the sqlite backup
#: API, never as files.
_DB_ENTRIES = ("okuro.db", "okuro.db-wal", "okuro.db-shm")

# Stop order = writers last-to-first; start order = the reverse. embed does
# not write okuro.db but is cycled for a clean, consistent restart.
_STOP_ORDER = ["okuro-orchestrator", "okuro-daemon", "okuro-embed"]
_START_ORDER = ["okuro-embed", "okuro-daemon", "okuro-orchestrator"]


# ── paths ───────────────────────────────────────────────────────────────────

def okuro_dir() -> Path:
    """The okuro home a backup covers: ``$OKURO_HOME`` when set — the home every
    okuro service reads (``db.engine.okuro_home``) — else the passwd home's
    ``.okuro``, unchanged for installs that never set it."""
    env = os.environ.get("OKURO_HOME")
    if env:
        return Path(env)
    return real_user_home() / ".okuro"


def keyring_dir() -> Path:
    """The vault this install's keyring module reads and writes. Per UID by
    design, so it may sit outside :func:`okuro_dir`. Asked of the keyring
    module, never re-derived here."""
    from okuro.keyring.storage import KeyringStorage

    return KeyringStorage().keys_file.parent


def _keyring_source(base: Path, own_home: bool) -> Path:
    """The keyring a backup of ``base`` carries: the install's real vault for
    its own home, else ``base/keyring``."""
    return keyring_dir() if own_home else Path(base) / "keyring"


def db_path() -> Path:
    return okuro_dir() / "okuro.db"


def backups_dir(base: Optional[Path] = None) -> Path:
    """Where backups of ``base`` (default: the live okuro home) live."""
    from okuro.db.engine import backup_root
    return backup_root(base or okuro_dir())


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _schema_version(db_file: Path) -> Optional[str]:
    """Latest applied migration name from the ``_migrations`` table."""
    try:
        con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT name FROM _migrations ORDER BY name DESC LIMIT 1"
            ).fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except Exception:
        return None


_COUNT_TABLES = [
    "tasks", "agent_memory", "persons", "artifacts", "progress",
    "roles", "sessions", "todos", "reminders", "thoughts",
]


def _row_counts(db_file: Path) -> dict:
    counts: dict = {}
    try:
        con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        try:
            for t in _COUNT_TABLES:
                try:
                    counts[t] = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                except Exception:
                    pass
        finally:
            con.close()
    except Exception:
        pass
    return counts


def _git_sha() -> Optional[str]:
    """The commit of the okuro code this process runs (best-effort)."""
    try:
        from okuro.system.serving import code_sha

        sha = code_sha(short=True)
        if sha:
            return sha
        repo = Path(__file__).resolve().parents[3]  # src/okuro/system/.. → repo
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() or None if out.returncode == 0 else None
    except Exception:
        return None


def _backup_db_wal_safe(src: Path, dst: Path) -> None:
    """WAL-consistent online copy — never shutil.copy a live SQLite DB."""
    source = sqlite3.connect(str(src))
    try:
        dest = sqlite3.connect(str(dst))
        try:
            with dest:
                source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()


def _is_special(p: Path) -> bool:
    """A socket, FIFO or device node — runtime plumbing, not data, and
    unreadable as a file (opening a socket raises ENXIO). The GPU owner's
    control socket in ~/.okuro broke every full backup this way (2026-10-04)."""
    try:
        mode = p.lstat().st_mode
    except OSError:
        return True
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode))


#: Folder names that hold working output, never data: Playwright MCP's
#: screenshot dumps land in whatever directory an agent works in, including
#: ~/.okuro/orchestrator (19 MB copied into every backup until 2026-10-04).
_WORKING_DIRS = frozenset({".playwright-mcp"})


def _ignore_special(directory: str, names: list[str]) -> set[str]:
    return {n for n in names
            if n in _WORKING_DIRS or _is_special(Path(directory) / n)}


def _holds_backups(p: Path, bdir: Path) -> bool:
    """True when ``p`` is, or contains, the backup root — a backup dir
    configured INSIDE the okuro home under another name than ``backups``
    would otherwise be copied into every backup, recursively."""
    try:
        r, b = p.resolve(), bdir.resolve()
    except OSError:
        return False
    return r == b or r in b.parents


def backup_entries(base: Path) -> list[str]:
    """Every top-level entry of ``base`` a backup carries, sorted."""
    bdir = backups_dir(Path(base))
    return sorted(
        p.name for p in Path(base).iterdir()
        if p.name not in EXCLUDED_ENTRIES and p.name not in _DB_ENTRIES
        and not _is_special(p) and not _holds_backups(p, bdir)
    )


def _tree_bytes(paths: list[Path]) -> int:
    total = 0
    for p in paths:
        if p.is_symlink():
            continue
        if p.is_file():
            total += p.stat().st_size
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and not f.is_symlink():
                    total += f.stat().st_size
    return total


def _copy_entry(src: Path, dst: Path) -> None:
    """Copy one ~/.okuro entry into a backup dir, preserving what it is."""
    if src.is_symlink():
        if dst.is_symlink() or dst.exists():
            dst.unlink() if not dst.is_dir() or dst.is_symlink() else shutil.rmtree(dst)
        os.symlink(os.readlink(src), dst)
    elif src.is_dir():
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True, ignore=_ignore_special)
    elif src.suffix == ".db":
        try:
            _backup_db_wal_safe(src, dst)
        except sqlite3.Error:
            shutil.copy2(src, dst)
    else:
        shutil.copy2(src, dst)


# ── stores configured outside ~/.okuro ─────────────────────────────────────

EXTERNAL_DIR = "external"


def external_stores(base: Path) -> dict[str, Path]:
    """Configured write-once stores whose root is OUTSIDE ``base`` (inside,
    the denylist already carries them). Missing roots are skipped."""
    roots: dict[str, Path] = {}
    try:
        from okuro.db.blobs import blob_root
        roots["blobs"] = blob_root()
    except Exception:
        pass
    try:
        from okuro.sense.distill.archive import archive_root
        roots["trace-archive"] = archive_root()
    except Exception:
        pass
    base_r = Path(base).resolve()
    out = {}
    for name, root in roots.items():
        try:
            r = root.resolve()
        except OSError:
            continue
        if r.is_dir() and r != base_r and base_r not in r.parents:
            out[name] = r
    return out


def _previous_external(bdir: Path, name: str) -> Optional[Path]:
    """The newest earlier backup's copy of store ``name``, if any."""
    for p in sorted(bdir.glob("*-*"), reverse=True):
        cand = p / EXTERNAL_DIR / name
        if (p / "manifest.json").exists() and cand.is_dir():
            return cand
    return None


def _external_new_bytes(src: Path, prev: Optional[Path]) -> int:
    total = 0
    for f in src.rglob("*"):
        if f.is_file() and not f.is_symlink():
            if prev is None or not (prev / f.relative_to(src)).is_file():
                total += f.stat().st_size
    return total


def _sync_immutable(src: Path, dst: Path, prev: Optional[Path]) -> dict:
    """Copy a write-once tree, hard-linking files ``prev`` already holds."""
    files = linked = copied = copied_bytes = 0
    for f in src.rglob("*"):
        if not f.is_file() or f.is_symlink() or f.name.endswith(".tmp"):
            continue
        rel = f.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        files += 1
        old = prev / rel if prev is not None else None
        if old is not None and old.is_file() and old.stat().st_size == f.stat().st_size:
            try:
                os.link(old, target)
                linked += 1
                continue
            except OSError:
                pass
        shutil.copy2(f, target)
        copied += 1
        copied_bytes += f.stat().st_size
    return {"files": files, "linked": linked, "copied": copied, "copied_bytes": copied_bytes}


def _restore_external(src_dir: Path, base: Path) -> dict:
    """Put back files missing at each store's CURRENT root; never overwrite."""
    out: dict[str, int] = {}
    ext = src_dir / EXTERNAL_DIR
    if not ext.is_dir():
        return out
    roots = external_stores(base)
    for store in sorted(p for p in ext.iterdir() if p.is_dir()):
        root = roots.get(store.name)
        if root is None:
            continue
        restored = 0
        for f in store.rglob("*"):
            if f.is_file():
                target = root / f.relative_to(store)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, target)
                    restored += 1
        out[store.name] = restored
    return out


# ── create ──────────────────────────────────────────────────────────────────

def create_backup(label: str = "manual", *, include_keyring: bool = True,
                   base: Optional[Path] = None) -> dict:
    """Snapshot the current okuro state. Returns the manifest (+ ``path``).

    Without ``base`` this is the install's own home, and its keyring is the
    per-UID vault (:func:`keyring_dir`); with ``base``, that tree as it is.
    """
    own_home = base is None
    base = base or okuro_dir()
    src_db = base / "okuro.db"
    if not src_db.exists():
        raise FileNotFoundError(f"no okuro.db at {src_db} — nothing to back up")

    db_size = src_db.stat().st_size
    bdir = backups_dir(base)
    bdir.mkdir(parents=True, exist_ok=True)

    keyring_src = _keyring_source(base, own_home)
    entries = [e for e in backup_entries(base) if e != "keyring"]
    if include_keyring and keyring_src.is_dir():
        entries = sorted(entries + ["keyring"])
    externals = external_stores(base)
    prev_ext = {n: _previous_external(bdir, n) for n in externals}
    total_bytes = db_size + _tree_bytes(
        [keyring_src if e == "keyring" else base / e for e in entries]) + sum(
        _external_new_bytes(root, prev_ext[n]) for n, root in externals.items())

    # Disk safety: prune to (keep-1) FIRST so the new copy reuses freed space,
    # then REFUSE if there still isn't room for the whole backup + 10%
    # headroom. Without this, backing up a multi-GB DB can fill the disk and
    # break the very update the backup was meant to protect.
    keep = _effective_keep(total_bytes)
    _prune(bdir, keep=max(0, keep - 1))
    free = shutil.disk_usage(bdir).free
    needed = int(total_bytes * 1.1)
    if free < needed:
        raise OSError(
            f"insufficient disk for backup: need ~{needed / 1e9:.1f} GB, only "
            f"{free / 1e9:.1f} GB free at {bdir}. Free space or prune "
            f"{bdir}, move backups to a bigger volume (`okuro backup dir "
            f"<path> --move`), or lower OKURO_BACKUP_RETENTION / "
            f"OKURO_BACKUP_MAX_BYTES."
        )

    safe_label = "".join(c if (c.isalnum() or c in "-_") else "-" for c in label) or "manual"
    stamp = _utc_stamp()
    dest = bdir / f"{stamp}-{safe_label}"
    dest.mkdir(parents=True, exist_ok=True)

    try:
        manifest = _fill_backup(base, dest, src_db, entries, externals, prev_ext,
                                stamp, safe_label, total_bytes, keyring_src)
    except BaseException:
        # a dir without manifest.json is invisible to list/prune but keeps its
        # disk: never leave one behind
        shutil.rmtree(dest, ignore_errors=True)
        raise
    _prune(bdir, keep=keep)
    return manifest


def _fill_backup(base: Path, dest: Path, src_db: Path, entries: list[str],
                 externals: dict, prev_ext: dict, stamp: str, safe_label: str,
                 total_bytes: int, keyring_src: Optional[Path] = None) -> dict:
    _backup_db_wal_safe(src_db, dest / "okuro.db")

    # Everything else, by denylist: config, tokens, keyring, personal roles,
    # design kits, the guard list, corpora, deliveries, attachments, flows,
    # stacks, … — whatever is there today and whatever appears tomorrow.
    keyring_src = keyring_src or base / "keyring"
    vanished: list[str] = []
    for name in entries:
        try:
            _copy_entry(keyring_src if name == "keyring" else base / name, dest / name)
        except FileNotFoundError:
            # listed, then gone: a transient marker (gpu-service.restart is
            # consumed by the GPU owner within seconds). Nothing to carry.
            vanished.append(name)
        except shutil.Error as exc:
            gone = [e for e in exc.args[0] if "No such file" in str(e[-1])]
            if len(gone) != len(exc.args[0]):
                raise
            vanished.extend(str(Path(e[0]).relative_to(base)) for e in gone)
    carried_external = {
        name: dict(_sync_immutable(root, dest / EXTERNAL_DIR / name, prev_ext[name]),
                   source=str(root))
        for name, root in externals.items()
    }
    excluded = sorted(
        p.name for p in base.iterdir() if p.name in EXCLUDED_ENTRIES
    )

    manifest = {
        "timestamp": stamp,
        "label": safe_label,
        "git_sha": _git_sha(),
        "schema_version": _schema_version(dest / "okuro.db"),
        "db_bytes": (dest / "okuro.db").stat().st_size,
        "bytes_total": total_bytes,
        "keyring": (dest / "keyring").exists(),
        # where the carried keyring came from: the per-UID vault for the
        # install's own home, which may sit outside it (OKURO_HOME set)
        "keyring_source": str(keyring_src) if "keyring" in entries else None,
        # a keyring/ inside the home that this install does NOT use: left out
        "keyring_not_in_use": (str(base / "keyring") if (base / "keyring").is_dir()
                               and (base / "keyring") != keyring_src else None),
        "entries": entries,
        # kept for readers of older manifests: the carried entries other
        # than the keyring
        "extras": [e for e in entries if e != "keyring"],
        "excluded": excluded,
        "vanished": vanished,
        "external": carried_external,
        "counts": _row_counts(dest / "okuro.db"),
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
    manifest["path"] = str(dest)
    return manifest


def _prune(bdir: Path, keep: Optional[int] = None) -> None:
    """Keep the newest ``keep`` backup dirs (timestamp-prefixed names sort).

    Reads the module-level RETENTION at call time (not as a default arg) so
    the limit stays overridable.
    """
    if keep is None:
        keep = RETENTION
    try:
        dirs = sorted(p for p in bdir.glob("*-*") if (p / "manifest.json").exists())
        for old in dirs[:-keep]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


# ── list ──────────────────────────────────────────────────────────────────

def list_backups(base: Optional[Path] = None) -> list[dict]:
    """Newest-first. Includes both full backups (dirs) and legacy
    migrate snapshots (okuro-premig-*.db files) so either can be restored."""
    base = base or okuro_dir()
    bdir = backups_dir(base)
    out: list[dict] = []
    if not bdir.exists():
        return out
    for p in sorted(bdir.glob("*-*"), reverse=True):
        mf = p / "manifest.json"
        if mf.exists():
            try:
                m = json.loads(mf.read_text())
            except Exception:
                m = {}
            m["id"] = p.name
            m["kind"] = "full"
            m["path"] = str(p)
            out.append(m)
    for f in sorted(bdir.glob("okuro-premig-*.db"), reverse=True):
        out.append({
            "id": f.name, "kind": "premig", "path": str(f),
            "db_bytes": f.stat().st_size,
            "schema_version": _schema_version(f),
        })
    return out


def _resolve_backup(backup_id: str, base: Path) -> Path:
    """Return the okuro.db file to restore from, for a full-dir id, a premig
    file name, the literal 'latest', or an absolute path."""
    bdir = backups_dir(base)
    if backup_id == "latest":
        items = list_backups(base)
        if not items:
            raise FileNotFoundError("no backups found")
        backup_id = items[0]["id"]
    cand_dir = bdir / backup_id
    if (cand_dir / "okuro.db").exists():
        return cand_dir / "okuro.db"
    cand_file = bdir / backup_id
    if cand_file.exists() and cand_file.suffix == ".db":
        return cand_file
    p = Path(backup_id)
    if p.exists():
        return (p / "okuro.db") if p.is_dir() else p
    raise FileNotFoundError(f"backup not found: {backup_id}")


# ── restore ─────────────────────────────────────────────────────────────────

def restore_backup(backup_id: str, *, manage_services: bool = True,
                   make_safety: bool = True, base: Optional[Path] = None) -> dict:
    """Stop writers → safety-snapshot current → swap DB (+ keyring) → restart.

    Without ``base`` the keyring goes back to the per-UID vault the install
    reads (:func:`keyring_dir`), wherever ``OKURO_HOME`` points.
    """
    own_home = base is None
    base = base or okuro_dir()
    src_db = _resolve_backup(backup_id, base)
    src_dir = src_db.parent

    safety = None
    if make_safety and (base / "okuro.db").exists():
        safety = create_backup("pre-restore", base=None if own_home else base)

    stopped: list[str] = []
    if manage_services:
        stopped = stop_services()

    live = base / "okuro.db"
    # Drop stale WAL/SHM so the swapped-in DB is read cleanly.
    for sidecar in (live.with_name("okuro.db-wal"), live.with_name("okuro.db-shm")):
        try:
            sidecar.unlink(missing_ok=True)
        except OSError:
            pass
    shutil.copy2(src_db, live)

    # Everything the backup carries comes back — driven by the backup dir
    # itself, not by a second list that could drift from create_backup's.
    # Additive: entries that exist live but not in the backup are left alone.
    restored: list[str] = []
    if src_dir.is_dir():
        for entry in sorted(src_dir.iterdir()):
            if entry.name in ("okuro.db", "manifest.json", EXTERNAL_DIR):
                continue
            target = (_keyring_source(base, own_home) if entry.name == "keyring"
                      else base / entry.name)
            _copy_entry(entry, target)
            restored.append(entry.name)

    restored_external = _restore_external(src_dir, base) if src_dir.is_dir() else {}

    if manage_services:
        start_services()

    return {
        "restored_from": str(src_db),
        "restored_entries": restored,
        "restored_external": restored_external,
        "safety_backup": safety["path"] if safety else None,
        "services_cycled": stopped,
    }


# ── export / import (single-file cross-machine transfer) ────────────────────

def export_backup(dest: Path, *, backup_id: Optional[str] = None,
                  label: str = "export", base: Optional[Path] = None) -> dict:
    """Pack a backup into one .tgz for scp to another machine.

    With no ``backup_id`` a fresh snapshot of the current state is taken first.
    The archive holds a single top-level dir (the backup id) so import is
    unambiguous.
    """
    own_home = base is None
    base = base or okuro_dir()
    if backup_id:
        src_dir = backups_dir(base) / backup_id
        if not (src_dir / "okuro.db").exists():
            raise FileNotFoundError(f"backup not found: {backup_id}")
        bid = backup_id
        mf = src_dir / "manifest.json"
        manifest = json.loads(mf.read_text()) if mf.exists() else {}
    else:
        manifest = create_backup(label, base=None if own_home else base)
        src_dir = Path(manifest["path"])
        bid = src_dir.name

    dest = Path(dest)
    if not (dest.name.endswith(".tgz") or dest.name.endswith(".tar.gz")):
        dest = dest.with_name(dest.name + ".tgz")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(src_dir, arcname=bid)
    return {
        "path": str(dest), "id": bid,
        "keyring": manifest.get("keyring"),
        "bytes": dest.stat().st_size,
    }


def import_backup(tgz: Path, *, base: Optional[Path] = None) -> dict:
    """Unpack an exported .tgz into the backup root. Returns the backup id."""
    base = base or okuro_dir()
    tgz = Path(tgz)
    if not tgz.exists():
        raise FileNotFoundError(f"archive not found: {tgz}")
    bdir = backups_dir(base)
    bdir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tgz, "r:gz") as tar:
        names = tar.getnames()
        if not names:
            raise ValueError("empty archive")
        bid = Path(names[0]).parts[0]
        # filter='data' blocks path-traversal / absolute members (py3.12+).
        tar.extractall(bdir, filter="data")

    imported = bdir / bid
    if not (imported / "okuro.db").exists():
        raise ValueError(f"archive did not contain a valid backup ({bid})")
    keyring_present = (imported / "keyring").exists()
    return {"id": bid, "path": str(imported), "keyring": keyring_present}


# ── backup location (``backup.dir``) ────────────────────────────────────────

def check_backup_dir(path: str | Path) -> dict:
    """Can ``path`` hold okuro backups? Never creates or writes anything."""
    p = Path(str(path)).expanduser()
    out: dict = {"path": str(p), "exists": p.is_dir(), "writable": False,
                 "free_bytes": None, "error": None}
    if not p.is_absolute():
        out["error"] = "path must be absolute"
        return out
    # the nearest existing ancestor decides writability and free space
    probe = p
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        out["error"] = f"{probe} is not a directory"
        return out
    out["writable"] = os.access(probe, os.W_OK | os.X_OK)
    out["free_bytes"] = shutil.disk_usage(probe).free
    if not out["writable"]:
        out["error"] = f"{probe} is not writable"
    return out


_SKIP_FSTYPES = frozenset({"squashfs", "tmpfs", "devtmpfs", "overlay", "vfat", "efivarfs"})


def _volume_dev(p: Path) -> Optional[int]:
    """Device id of the volume ``p`` lives on (its nearest existing ancestor)."""
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return p.stat().st_dev
    except OSError:
        return None


def suggest_backup_dirs() -> list[dict]:
    """Candidate backup directories, ONE per writable local volume, most free
    space first. Per volume the candidate is: the dir in use if it lives
    there, else the default dir (home volume) or ``<mount>/okuro-backups``.
    So the dir in use and the default each appear once, never twice."""
    import psutil

    current = backups_dir()
    default = okuro_dir() / "backups"
    current_dev = _volume_dev(current)
    home_dev = _volume_dev(okuro_dir())
    out: list[dict] = []
    seen: set[int] = set()
    for part in psutil.disk_partitions(all=False):
        mp = Path(part.mountpoint)
        if part.fstype in _SKIP_FSTYPES or str(mp).startswith(("/boot", "/snap", "/System")):
            continue
        dev = _volume_dev(mp)
        if dev is None or dev in seen:
            continue
        seen.add(dev)
        on_home = dev == home_dev
        if dev == current_dev:
            path = current
        else:
            path = default if on_home else mp / "okuro-backups"
        check = check_backup_dir(path)
        if check["error"]:
            continue
        out.append({
            **check,
            "mountpoint": str(mp),
            "home_volume": on_home,
            "in_use": path == current,
            "is_default": path == default,
            "items": len(_okuro_items(path)),
        })
    out.sort(key=lambda c: c["free_bytes"] or 0, reverse=True)
    if not any(c["in_use"] for c in out):
        # in use on a volume the scan skips (network share, filtered fs):
        # still shown, first, because it is what is in effect
        out.insert(0, {**check_backup_dir(current), "mountpoint": "",
                       "home_volume": current_dev == home_dev, "in_use": True,
                       "is_default": current == default,
                       "items": len(_okuro_items(current))})
    return out


def _okuro_items(bdir: Path) -> list[Path]:
    """What okuro itself wrote into a backup root — full backups, premig
    snapshots, table snapshots. Anything else there is left alone."""
    if not bdir.is_dir():
        return []
    from okuro.db.sqlite import _STORE_SNAPSHOT_DIRNAME
    return sorted(
        p for p in bdir.iterdir()
        if (p.is_dir() and (p / "manifest.json").exists())
        or (p.is_file() and p.name.startswith("okuro-premig-") and p.suffix == ".db")
        or (p.is_dir() and p.name == _STORE_SNAPSHOT_DIRNAME)
    )


def set_backup_dir(path: str | Path, *, move: bool = False,
                   base: Optional[Path] = None) -> dict:
    """Point every okuro backup at ``path``: writes ``backup.dir`` to
    config.yaml. With ``move``, the backups okuro already wrote follow it
    (a move across volumes is copy + delete, one item at a time).

    Moves only when the resolver, re-read AFTER the write, agrees that
    ``base``'s backups now live at ``path`` — never on a guess."""
    from okuro.db import engine

    base = base or okuro_dir()

    check = check_backup_dir(path)
    if check["error"]:
        raise ValueError(f"cannot use {check['path']} for backups: {check['error']}")
    new = Path(check["path"])
    new.mkdir(parents=True, exist_ok=True)
    old = backups_dir(base)

    import yaml
    cfg_path = Path(engine.CONFIG_PATH) if engine.CONFIG_PATH is not None else engine.config_path()
    data: dict = {}
    if cfg_path.exists():
        data = yaml.safe_load(cfg_path.read_text()) or {}
    data["backup"] = {**(data.get("backup") or {}), "dir": str(new)}
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_name(cfg_path.name + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False))
    os.replace(tmp, cfg_path)

    effective = backups_dir(base)
    moved: list[str] = []
    if move and effective.resolve() == new.resolve() and old.resolve() != new.resolve():
        for item in _okuro_items(old):
            target = new / item.name
            if target.exists():
                continue  # never overwrite a backup already at the target
            shutil.move(str(item), str(target))
            moved.append(item.name)

    return {
        "dir": str(effective),
        "previous": str(old),
        "moved": moved,
        "left_behind": [p.name for p in _okuro_items(old)] if old.resolve() != new.resolve() else [],
        "env_override": os.environ.get(engine.BACKUP_DIR_ENV),
    }


# ── service control (best-effort, OS-abstracted) ────────────────────────────

def _manager():
    from okuro.system.service_manager import get_service_manager
    return get_service_manager()


def stop_services() -> list[str]:
    mgr = _manager()
    done = []
    for name in _STOP_ORDER:
        try:
            mgr.stop(name)
            done.append(name)
        except Exception:
            pass
    return done


def start_services() -> list[str]:
    mgr = _manager()
    done = []
    for name in _START_ORDER:
        try:
            mgr.start(name)
            done.append(name)
        except Exception:
            pass
    return done
