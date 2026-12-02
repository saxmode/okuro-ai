# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Parked models — units a host tool moved off a HOT model store onto a
#   COLD one, listed in a ledger at the hot store root. okuro reads the ledger,
#   records which job needed a parked unit (need marks, so the human queue can
#   ask the owner), and brings ONE unit back: archive → hot store, every byte
#   checked with an O_DIRECT re-read, the archive copy never touched. Parking
#   is not okuro's: nothing here moves a file off a hot store (owner ruling
#   2026-11-01 lifts "the manager never moves files" for bring-back only).
# index: constants | ledger (ledger_lock / read_ledger / write_ledger) |
#   stores + rows (parked_rows / display_name / resolve) |
#   need marks (needs / mark_needed / clear_need / needed_rows) |
#   space (space_for / check) | hashing (sha256_direct) | overview |
#   bring_back (copy → verify → rename → ledger → clear need)
# AGENT_HEADER_END -->
"""Parked models: read the ledger, mark a need, bring one unit back.

THE DATA CONTRACT (host data, written by a tool outside okuro):

- ledger ``<hot store root>/MOVED-TO-RAID.tsv`` — TSV with a header; okuro
  reads ``name, rel, archive_rel, bytes, files, parked_at, state
  (parked|restored), restored_at, note, links``. ``rel`` is relative to the
  hot store root, ``archive_rel`` to the cold store root. okuro rewrites it
  only to mark a unit restored: under an fcntl lock on a sibling lock file,
  tmp + replace, every column it does not know kept as it was.
- hashes ``<cold store root>/.parked-hashes/<rel, "/" → "__">.sha256`` — one
  ``<sha256>  <hot-store-relative file path>`` line per file.

NOTHING MAY RUN FROM THE COLD STORE (owner ruling 2026-10-30: it is ~20x
slower), so a parked unit leaves no link behind and a job that needs one
fails. ``mark_needed`` records that; the human queue turns it into an inbox
item with a "Bring back" button; ``bring_back`` does the copy.

BRING-BACK NEVER LEAVES HALF A MODEL WHERE A JOB LOOKS. The copy goes to a
hidden staging name beside the destination and is renamed into place only
after every file's sha256 — read back from the disk with O_DIRECT, not from
the page cache — matches the hashes recorded at park time (or, for a file
those do not list, a hash of the archive copy). Any mismatch removes the
staging copy. The archive copy is only ever opened for reading.
"""

from __future__ import annotations

import csv
import errno
import hashlib
import json
import logging
import mmap
import os
import shutil
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

log = logging.getLogger("okuro.ai_models.parked")

#: The ledger's file name at a hot store root.
LEDGER_NAME = "MOVED-TO-RAID.tsv"
#: The hashes dir at a cold store root.
HASHES_DIR = ".parked-hashes"
#: Columns okuro reads; any others in the file are kept verbatim.
FIELDS = ("name", "rel", "archive_rel", "bytes", "files", "parked_at", "state",
          "restored_at", "note", "links")
PARKED, RESTORED = "parked", "restored"

#: Read / copy / hash block — 16 MiB, mmap-aligned for O_DIRECT.
BLOCK = 16 << 20
_GiB = 1 << 30

#: Weight-file endings dropped from a display name.
_WEIGHT_EXT = (".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".bin", ".onnx", ".sft")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gib(n: Optional[int]) -> str:
    return "?" if n is None else f"{n / _GiB:.1f} GiB"


# ── ledger ──────────────────────────────────────────────────────────────────


@contextmanager
def _flock(path: Path, *, blocking: bool = True) -> Iterator[None]:
    """An exclusive lock on ``path`` (created if missing) — ``flock(2)`` on
    POSIX, so a ``flock(1)`` shell on the same file excludes it too."""
    from okuro.system.file_lock import locked

    with locked(path, blocking=blocking, mode=0o664):
        yield


def ledger_lock(ledger: Path):
    """The lock every okuro write of ``ledger`` holds: a sibling lock file."""
    return _flock(ledger.with_name(ledger.name + ".lock"))


def read_ledger(ledger: Path) -> tuple[list[str], list[dict]]:
    """``(header, rows)``; ``([], [])`` when there is no ledger. Rows keep every
    column the file has, known or not."""
    if not ledger.is_file():
        return [], []
    with ledger.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        rows = [{k: v for k, v in r.items() if k is not None} for r in reader]
        return list(reader.fieldnames or []), rows


def write_ledger(ledger: Path, header: list[str], rows: list[dict]) -> None:
    """Write atomically (own tmp name + fsync + replace), the file's own column
    order first and any known column it lacks after it. Call under
    :func:`ledger_lock`."""
    fields = list(header) + [f for f in FIELDS if f not in header]
    tmp = ledger.with_name(f".{ledger.name}.okuro-{os.getpid()}.tmp")
    try:
        mode = stat.S_IMODE(ledger.stat().st_mode)
    except OSError:
        mode = 0o664
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fields, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, ledger)


# ── stores + rows ───────────────────────────────────────────────────────────


def _stores() -> tuple[list, list]:
    """``(hot, cold)`` declared model stores (``ai_models.model_stores``)."""
    from okuro.ai_models.store_scan import configured_stores

    stores = configured_stores()
    return [s for s in stores if s.tier == "hot"], [s for s in stores if s.tier == "cold"]


def _int(v) -> int:
    try:
        return int(str(v or "0").strip() or 0)
    except ValueError:
        return 0


def _norm(raw: dict, hot, colds: Optional[list]) -> dict:
    rel = str(raw.get("rel") or "").strip().strip("/")
    archive_rel = str(raw.get("archive_rel") or rel).strip().strip("/")
    row = {
        "name": str(raw.get("name") or Path(rel).name),
        "rel": rel,
        "archive_rel": archive_rel,
        "bytes": _int(raw.get("bytes")),
        "files": _int(raw.get("files")),
        "parked_at": str(raw.get("parked_at") or ""),
        "state": str(raw.get("state") or "").strip() or PARKED,
        "restored_at": str(raw.get("restored_at") or ""),
        "note": str(raw.get("note") or ""),
        "links": [p for p in str(raw.get("links") or "").split(",") if p],
        "store": hot.name,
        "hot_root": str(hot.path),
    }
    if colds is not None:
        cold = next((c for c in colds if os.path.lexists(c.path / archive_rel)), None)
        row["archive_store"] = cold.name if cold else None
        row["archive_root"] = str(cold.path) if cold else None
    return row


def parked_rows(*, locate: bool = False, include_restored: bool = False) -> list[dict]:
    """Every ledger row across the hot stores (parked only, unless asked).

    ``locate`` also finds which cold store holds each archive copy
    (``archive_store`` / ``archive_root``, None when none does) — a stat per
    row on the cold store, so the queue's 5-minute scan leaves it off.
    """
    hot, cold = _stores()
    out: list[dict] = []
    for store in hot:
        _header, raw = read_ledger(Path(store.path) / LEDGER_NAME)
        for r in raw:
            row = _norm(r, store, cold if locate else None)
            if row["rel"] and (include_restored or row["state"] == PARKED):
                out.append(row)
    return out


def display_name(row: dict) -> str:
    """The unit's name in plain words: no weight-file ending, a hub cache dir
    ``models--org--name`` as ``org/name``."""
    name = str(row.get("name") or Path(str(row.get("rel") or "")).name)
    if name.startswith("models--") and name.count("--") >= 2:
        name = "/".join(name.split("--")[1:3])
    for ext in _WEIGHT_EXT:
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def resolve(name_or_rel: str, rows: Optional[list[dict]] = None) -> tuple[Optional[dict], str, list]:
    """``(row, reason, candidates)`` — exactly one PARKED row, or a refusal.

    An exact name, rel or name stem wins; otherwise a unique substring of a
    rel (case-insensitive). Several matches are a refusal that lists them.
    """
    q = str(name_or_rel or "").strip().strip("/")
    if not q:
        return None, "name a parked model (its name or its path in the store)", []
    rows = [r for r in (rows if rows is not None else parked_rows()) if r["state"] == PARKED]
    hits = [r for r in rows if q in (r["name"], r["rel"], Path(r["name"]).stem)]
    if not hits:
        hits = [r for r in rows if q.lower() in r["rel"].lower()]
    if len(hits) == 1:
        return hits[0], "", hits
    if not hits:
        return None, f"no parked model matches {q!r}", []
    return None, (f"{len(hits)} parked models match {q!r} — name one: "
                  + ", ".join(r["rel"] for r in hits[:8])), hits


# ── need marks ──────────────────────────────────────────────────────────────


def needs_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "models" / "parked-needs.json"


def needs() -> dict:
    """``{rel: {first_at, last_at, count, by, line}}`` — {} when none."""
    try:
        data = json.loads(needs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _one_line(text: str, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def mark_needed(name_or_rel: str, *, by: str = "", line: str = "",
                at: Optional[str] = None) -> dict:
    """Record that a job needed a parked unit. Resolves to exactly one parked
    row or refuses (``ok: false`` + ``reason`` + ``candidates``)."""
    row, reason, cands = resolve(name_or_rel)
    if row is None:
        return {"ok": False, "reason": reason, "candidates": [c["rel"] for c in cands]}
    at = at or now_iso()
    path = needs_path()
    with _flock(path.with_name(path.name + ".lock")):
        data = needs()
        mark = dict(data.get(row["rel"]) or {"first_at": at, "count": 0})
        mark["last_at"] = at
        mark["count"] = int(mark.get("count") or 0) + 1
        mark["by"] = _one_line(by, 200) or mark.get("by", "")
        mark["line"] = _one_line(line, 500) or mark.get("line", "")
        data[row["rel"]] = mark
        _write_json(path, data)
    return {"ok": True, "rel": row["rel"], "name": display_name(row), "need": mark}


def clear_need(rel: str) -> bool:
    """Drop the need mark of ``rel``. True when there was one."""
    path = needs_path()
    with _flock(path.with_name(path.name + ".lock")):
        data = needs()
        if rel not in data:
            return False
        data.pop(rel)
        _write_json(path, data)
    return True


def needed_rows() -> list[dict]:
    """Parked rows that a job needed — each with its ``need`` mark."""
    marks = needs()
    if not marks:
        return []
    return [{**r, "need": marks[r["rel"]]} for r in parked_rows() if r["rel"] in marks]


# ── space ───────────────────────────────────────────────────────────────────


def _free_bytes(path: str) -> Optional[int]:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def headroom_bytes() -> int:
    """``conventions.ai_models.headroom_warn_gb`` (default 50) in bytes — the
    same safety margin a pull warns about."""
    from okuro.ai_models.acquire import headroom_warn_gb

    return int(float(headroom_warn_gb()) * _GiB)


def space_for(row: dict, *, free: Optional[int] = None, margin: Optional[int] = None) -> dict:
    """Free space on the row's hot store against its size: ``fits`` is False
    when the copy cannot finish (refused); ``warn`` when it fits but leaves
    less than the safety margin (said, never refused)."""
    free = _free_bytes(row["hot_root"]) if free is None else free
    margin = headroom_bytes() if margin is None else margin
    need = int(row.get("bytes") or 0)
    out = {"hot_free_bytes": free, "need_bytes": need, "fits": True, "short": None, "warn": None}
    if free is None:
        out.update(fits=False, short=f"The free space on {row['store']} could not be read.")
        return out
    if free < need:
        out.update(fits=False, short=f"Needs {gib(need)} on {row['store']}, only {gib(free)} free.")
    elif free - need < margin:
        out["warn"] = (f"Leaves {gib(free - need)} free on {row['store']}, under the "
                       f"{gib(margin)} safety margin.")
    return out


def check(name_or_rel: str) -> Optional[str]:
    """Why a bring-back of ``name_or_rel`` cannot start now, or None."""
    row, reason, _ = resolve(name_or_rel)
    if row is None:
        return reason
    space = space_for(row)
    return space["short"] if not space["fits"] else None


# ── hashing ─────────────────────────────────────────────────────────────────


def sha256_direct(path, on_bytes: Optional[Callable[[int], None]] = None) -> tuple[str, bool]:
    """``(sha256, read_direct)`` of the bytes ON THE DISK, not in the page cache.

    O_DIRECT into an mmap-aligned 16 MiB buffer via ``os.readv`` — coreutils
    ``dd iflag=direct`` gets EINVAL on md RAID (measured 2026-10-30) while this
    works. A short read is the file's unaligned tail: the rest is read buffered
    from that offset. A filesystem that refuses O_DIRECT (tmpfs) is read
    buffered throughout, and ``read_direct`` says so.
    """
    h = hashlib.sha256()
    size, done, direct = os.stat(path).st_size, 0, True
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_DIRECT)
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
        fd, direct = None, False
    if fd is not None:
        buf = mmap.mmap(-1, BLOCK)
        try:
            with memoryview(buf) as view:
                while done < size:
                    try:
                        n = os.readv(fd, [buf])
                    except OSError as exc:
                        if exc.errno != errno.EINVAL or done:
                            raise
                        direct = False
                        break
                    if n == 0:
                        break
                    with view[:n] as part:
                        h.update(part)
                    done += n
                    if on_bytes:
                        on_bytes(n)
                    if n < BLOCK:
                        break
        finally:
            os.close(fd)
            buf.close()
    if done < size:
        with open(path, "rb") as fh:
            fh.seek(done)
            while chunk := fh.read(BLOCK):
                h.update(chunk)
                if on_bytes:
                    on_bytes(len(chunk))
    return h.hexdigest(), direct


def _hashes_file(archive_root: str, rel: str) -> Path:
    return Path(archive_root) / HASHES_DIR / (rel.replace("/", "__") + ".sha256")


def _recorded_hashes(path: Path) -> dict[str, str]:
    """``{hot-store-relative path: sha256}`` from a hashes file ({} if none)."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "  " not in line:
            continue
        want, p = line.split("  ", 1)
        if len(want) == 64:
            out[p.strip("\n")] = want.lower()
    return out


# ── overview (the Models page and GET /api/models/parked) ───────────────────


def overview(*, include_restored: bool = False) -> dict:
    """Every parked unit with its need mark and whether it fits back now."""
    hot, _cold = _stores()
    if not hot:
        from okuro.ai_models.store_scan import FEATURE_OFF_REASON

        return {"configured": False, "reason": FEATURE_OFF_REASON, "rows": [], "stores": [],
                "hot_free_bytes": None, "headroom_warn_gb": None, "headroom_bytes": None}
    margin = headroom_bytes()
    stores = []
    for s in hot:
        try:
            u = shutil.disk_usage(str(s.path))
            stores.append({"name": s.name, "path": str(s.path), "free_bytes": u.free,
                           "total_bytes": u.total})
        except OSError:
            stores.append({"name": s.name, "path": str(s.path), "free_bytes": None,
                           "total_bytes": None})
    free_of = {s["name"]: s["free_bytes"] for s in stores}
    marks = needs()
    rows = []
    for r in parked_rows(locate=True, include_restored=include_restored):
        row = {**r, "display_name": display_name(r), "need": marks.get(r["rel"])}
        if r["state"] == PARKED:
            row.update(space_for(r, free=free_of.get(r["store"]), margin=margin))
        rows.append(row)
    # Needed first, the most recent need first; then the biggest (stable sorts).
    rows.sort(key=lambda x: -x["bytes"])
    rows.sort(key=lambda x: str((x["need"] or {}).get("last_at") or ""), reverse=True)
    return {"configured": True, "rows": rows, "stores": stores,
            "hot_free_bytes": stores[0]["free_bytes"] if stores else None,
            "headroom_warn_gb": round(margin / _GiB, 1), "headroom_bytes": margin,
            "counts": {"parked": sum(1 for r in rows if r["state"] == PARKED),
                       "needed": sum(1 for r in rows if r["need"] and r["state"] == PARKED),
                       "parked_bytes": sum(r["bytes"] for r in rows if r["state"] == PARKED)}}


# ── bring back ──────────────────────────────────────────────────────────────


class BringBackError(RuntimeError):
    """A bring-back that stopped; ``refused`` = it never copied a byte."""

    def __init__(self, msg: str, *, cause: str, refused: bool = False, permanent: bool = False):
        super().__init__(msg)
        self.cause, self.refused, self.permanent = cause, refused, permanent


def _lock_path() -> Path:
    return needs_path().with_name("bring-back.lock")


def _entries(src: Path) -> list[tuple[str, str]]:
    """``(relative path, kind)`` of everything under ``src`` — kind is
    ``dir`` | ``file`` | ``link``; ``("", kind)`` is ``src`` itself."""
    if src.is_symlink():
        return [("", "link")]
    if src.is_file():
        return [("", "file")]
    if not src.is_dir():
        raise BringBackError(f"the archive copy at {src} is not a file or a folder",
                             cause="missing_input", refused=True, permanent=True)
    out = [("", "dir")]
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        base = Path(dirpath)
        for d in sorted(dirnames):
            p = base / d
            out.append((str(p.relative_to(src)), "link" if p.is_symlink() else "dir"))
        for f in sorted(filenames):
            p = base / f
            if p.is_symlink():
                out.append((str(p.relative_to(src)), "link"))
            elif p.is_file():
                out.append((str(p.relative_to(src)), "file"))
            else:
                raise BringBackError(f"{p} is neither a file, a folder nor a link",
                                     cause="unreadable", permanent=True)
    return out


def _sub(root: Path, rel: str) -> Path:
    return root / rel if rel else root


def _copy_file(src: Path, dst: Path, on_bytes: Callable[[int], None]) -> None:
    """Copy bytes (the archive is opened read-only), fsync, keep mode + times."""
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        while chunk := fi.read(BLOCK):
            fo.write(chunk)
            on_bytes(len(chunk))
        fo.flush()
        os.fsync(fo.fileno())
    shutil.copystat(src, dst)


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def bring_back(name_or_rel: str, *,
               on_progress: Optional[Callable[[int, int], None]] = None) -> dict:
    """Copy ONE parked unit back to its hot store, verified; mark it restored.

    Returns ``{ok: True, ...}`` or ``{ok: False, reason, cause, refused,
    permanent}``. Never raises for a refusal or a failed copy, never writes
    to the archive copy, never leaves a partial copy at the destination.
    """
    lock = _flock(_lock_path(), blocking=False)
    try:
        lock.__enter__()
    except BlockingIOError:
        return _fail(BringBackError(
            "Another model is being brought back right now — try again when it is done.",
            cause="busy", refused=True))
    try:
        return _bring_back(name_or_rel, on_progress)
    except BringBackError as exc:
        return _fail(exc)
    finally:
        lock.__exit__(None, None, None)


def _fail(exc: BringBackError) -> dict:
    return {"ok": False, "reason": str(exc), "cause": exc.cause, "refused": exc.refused,
            "permanent": exc.permanent}


def _bring_back(name_or_rel: str, on_progress) -> dict:
    t0 = time.monotonic()
    row, reason, _ = resolve(name_or_rel, parked_rows(locate=True))
    if row is None:
        raise BringBackError(reason, cause="missing_input", refused=True, permanent=True)
    rel, name = row["rel"], display_name(row)
    if not row.get("archive_root"):
        raise BringBackError(f"The archive copy of {name} is not on any cold store "
                             f"(looked for {row['archive_rel']}).",
                             cause="missing_input", refused=True, permanent=True)
    src = Path(row["archive_root"]) / row["archive_rel"]
    dest = Path(row["hot_root"]) / rel
    if os.path.lexists(dest) and not (dest.is_dir() and not dest.is_symlink()
                                      and not any(dest.iterdir())):
        raise BringBackError(f"Something is already at {dest} — okuro will not overwrite it.",
                             cause="destination_taken", refused=True)
    entries = _entries(src)
    if not row["bytes"]:
        row["bytes"] = sum(_sub(src, p).stat().st_size for p, k in entries if k == "file")
    space = space_for(row)
    if not space["fits"]:
        raise BringBackError(space["short"], cause="disk_space", refused=True)

    total = 2 * row["bytes"]           # copied once, read back once
    done = 0

    def tick(n: int) -> None:
        nonlocal done
        done += n
        if on_progress:
            on_progress(done, total)

    if on_progress:
        on_progress(0, total)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # A staging copy left by a killed run: only one bring-back runs at a time
    # (the lock above), so no live run owns it.
    prefix = f".{dest.name}.bring-back-"
    for stale in [p for p in dest.parent.iterdir() if p.name.startswith(prefix)]:
        _remove(stale)
    stage = dest.with_name(f".{dest.name}.bring-back-{os.getpid()}")
    moved = False
    try:
        for p, kind in entries:
            s, d = _sub(src, p), _sub(stage, p)
            if kind == "dir":
                d.mkdir()
            elif kind == "link":
                os.symlink(os.readlink(s), d)
                try:
                    st = s.lstat()
                    os.utime(d, ns=(st.st_atime_ns, st.st_mtime_ns), follow_symlinks=False)
                except OSError:
                    pass
            else:
                _copy_file(s, d, tick)
        for p, kind in reversed(entries):       # a dir's times after its contents
            if kind == "dir":
                shutil.copystat(_sub(src, p), _sub(stage, p))
        verified = _verify(row, src, stage, entries, tick)
        if dest.is_dir() and not dest.is_symlink():
            dest.rmdir()                         # the empty dir a park left behind
        os.rename(stage, dest)
        moved = True
        _fsync_dir(dest.parent)
    except OSError as exc:
        raise BringBackError(f"Copying {name} back failed: {exc.strerror or exc}.",
                             cause="copy_failed") from exc
    finally:
        if not moved:                            # any stop, a signal included
            _remove(stage)

    at = now_iso()
    out = {"ok": True, "rel": rel, "name": name, "store": row["store"], "path": str(dest),
           "bytes": row["bytes"], "files": verified["files"], "verified": verified,
           "warning": space["warn"], "restored_at": at,
           "seconds": round(time.monotonic() - t0, 1)}
    try:
        ledger = Path(row["hot_root"]) / LEDGER_NAME
        with ledger_lock(ledger):
            header, rows = read_ledger(ledger)
            for r in rows:
                if str(r.get("rel") or "").strip("/") == rel and (r.get("state") or "") == PARKED:
                    r["state"], r["restored_at"] = RESTORED, at
            write_ledger(ledger, header, rows)
    except OSError as exc:
        # The copy is back and verified — keep it; say what is left to fix.
        log.exception("parked: ledger update failed for %s", rel)
        out.update(ok=False, cause="ledger_write", refused=False, permanent=False,
                   reason=(f"{name} is back on {row['store']} and verified, but the list of "
                           f"parked models could not be updated: {exc.strerror or exc}."))
        return out
    clear_need(rel)
    return out


def _verify(row: dict, src: Path, stage: Path, entries: list, tick) -> dict:
    """Every copied file's sha256, re-read from the disk, against the hashes
    recorded at park time — or the archive copy's, for a file they do not
    list. Every link's target against the archive's."""
    rel = row["rel"]
    recorded = _recorded_hashes(_hashes_file(row["archive_root"], rel))
    files = [p for p, k in entries if k == "file"]
    hot_rel = {p: (f"{rel}/{p}" if p else rel) for p in files}
    missing = sorted(set(recorded) - set(hot_rel.values()))
    if missing:
        raise BringBackError(f"The archive copy lacks {len(missing)} file(s) recorded when it "
                             f"was parked, e.g. {missing[0]}.", cause="integrity", permanent=True)
    by_hashes = by_archive = 0
    direct = True
    for p in files:
        got, got_direct = sha256_direct(_sub(stage, p), tick)
        direct = direct and got_direct
        want = recorded.get(hot_rel[p])
        if want is None:
            want, _ = sha256_direct(_sub(src, p))
            by_archive += 1
        else:
            by_hashes += 1
        if got != want:
            raise BringBackError(f"The copy of {hot_rel[p]} does not match its recorded "
                                 f"checksum — nothing was brought back; the archive copy is "
                                 f"untouched.", cause="integrity", permanent=True)
    for p, kind in entries:
        if kind == "link" and os.readlink(_sub(stage, p)) != os.readlink(_sub(src, p)):
            raise BringBackError(f"The link {p or rel} was not copied faithfully.",
                                 cause="integrity", permanent=True)
    return {"files": len(files), "by_hashes": by_hashes, "by_archive": by_archive,
            "links": sum(1 for _, k in entries if k == "link"), "read_direct": direct}


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


__all__ = ["BringBackError", "FIELDS", "HASHES_DIR", "LEDGER_NAME", "PARKED", "RESTORED",
           "bring_back", "check", "clear_need", "display_name", "headroom_bytes", "ledger_lock",
           "mark_needed", "needed_rows", "needs", "needs_path", "overview", "parked_rows",
           "read_ledger", "resolve", "sha256_direct", "space_for", "write_ledger"]
