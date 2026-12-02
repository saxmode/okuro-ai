# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro's model RECYCLE BIN. "Remove" of a model with no known use
#          never deletes: it MOVES the file or folder into a bin on the SAME
#          filesystem (one atomic rename, no copy). "Put back" returns it to
#          its exact original path within 30 days (refused if something now
#          occupies that path). After 30 days a daemon task deletes it for
#          real; "Empty now" does the same at once (its own confirmation). The
#          bin's bytes still occupy the disk until emptied.
# index:
#   BIN_DIR / KEEP_DAYS
#   def bin_dir_for        (the bin at the root of the model store holding a path)
#   def move_to_bin        (atomic rename; refuses across filesystems)
#   def entries / def bin_bytes_by_mount
#   def put_back           (exact original path; refuses a collision)
#   def empty              (delete now: all, or a list of ids)
#   def expire             (delete entries older than 30 days; daemon handler)
# AGENT_HEADER_END -->
"""The recycle bin for models (decided by the owner 2026-09-28, class fix).

Why: the consumer scan cannot see every use (a shell script's bind mount, a
consumer outside the declared roots — two such models were listed as unused on
this computer). So removal is reversible for 30 days.

Layout: ``<store root>/.okuro-recycle/<entry id>/``
  ``payload`` — the moved file or folder, renamed there unchanged;
  ``entry.json`` — ``{original_path, unit_id, name, bytes, moved_at}``.
The store scan prunes ``.okuro-recycle`` (a binned model is not a model).

A move is ``os.rename`` only: same filesystem, atomic, nothing is copied. A
path on another filesystem than its store's bin is refused rather than
copied — copying 20 GB is not a "move", and a half copy is worse than none.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.recycle")

BIN_DIR = ".okuro-recycle"
KEEP_DAYS = 30
GiB = 1024 ** 3


class RecycleError(RuntimeError):
    """A move or a put-back that cannot be done safely (message is user-facing)."""


def _store_roots() -> list[Path]:
    from okuro.ai_models.store_scan import configured_stores

    return [Path(s.path) for s in configured_stores()]


def _root_of(path: Path, roots: Iterable[Path]) -> Optional[Path]:
    p = os.path.abspath(path)
    for r in roots:
        r_abs = os.path.abspath(r)
        if p.startswith(r_abs.rstrip("/") + os.sep):
            return Path(r_abs)
    return None


def bin_dir_for(path: Path, roots: Optional[Iterable[Path]] = None) -> Path:
    """The bin of the model store that holds ``path``."""
    root = _root_of(path, _store_roots() if roots is None else roots)
    if root is None:
        raise RecycleError("That path is not inside a model store.")
    return root / BIN_DIR


def _size(path: Path) -> int:
    try:
        if path.is_symlink() or not path.is_dir():
            return os.lstat(path).st_size
    except OSError:
        return 0
    total = 0
    for dp, _ds, fs in os.walk(path, followlinks=False):
        for f in fs:
            try:
                total += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return total


def move_to_bin(path: Path, *, unit_id: str = "", name: str = "",
                roots: Optional[Iterable[Path]] = None,
                clock: Callable[[], float] = time.time) -> dict:
    """Move ``path`` into its store's bin with one rename. Refuses when the bin
    would sit on another filesystem (no copying, ever)."""
    path = Path(os.path.abspath(path))
    if not os.path.lexists(path):
        raise RecycleError("That model is not there any more.")
    from okuro.ai_models.observe import guard_reason

    why = guard_reason(unit_id=unit_id or None, path=str(path))
    if why:
        # The sink refuses too, whoever calls it: a read-only (observe) root
        # or a model a protected tool uses is never moved (critique L5).
        raise RecycleError(f"Not moved: {why}. Nothing was changed.")
    bin_dir = bin_dir_for(path, roots)
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.lstat(path).st_dev != os.stat(bin_dir).st_dev:
        raise RecycleError("The recycle bin is on another disk than this model, so it cannot "
                           "be moved there without copying. Nothing was changed.")
    eid = time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock())) + "-" + uuid.uuid4().hex[:8]
    edir = bin_dir / eid
    edir.mkdir()
    size = _size(path)
    meta = {"id": eid, "original_path": str(path), "unit_id": unit_id,
            "name": name or path.name, "bytes": size, "moved_at": clock()}
    (edir / "entry.json").write_text(json.dumps(meta, indent=2))
    try:
        os.rename(path, edir / "payload")          # atomic, same filesystem
    except OSError as exc:
        shutil.rmtree(edir, ignore_errors=True)
        raise RecycleError(f"Could not move it: {exc.strerror or exc}. Nothing was changed.")
    log.info("moved %s to the recycle bin (%s, %.2f GB)", path, eid, size / GiB)
    return {**meta, "gb": round(size / GiB, 2),
            "expires_at": meta["moved_at"] + KEEP_DAYS * 86400}


def _bins(roots: Optional[Iterable[Path]] = None) -> list[Path]:
    return [r / BIN_DIR for r in (_store_roots() if roots is None else roots)
            if (r / BIN_DIR).is_dir()]


def entries(roots: Optional[Iterable[Path]] = None) -> list[dict]:
    """Everything in the bins, newest first."""
    out = []
    for b in _bins(roots):
        for edir in b.iterdir():
            try:
                meta = json.loads((edir / "entry.json").read_text())
            except (OSError, ValueError):
                continue
            meta["dir"] = str(edir)
            meta["gb"] = round(int(meta.get("bytes") or 0) / GiB, 2)
            meta["expires_at"] = float(meta.get("moved_at") or 0) + KEEP_DAYS * 86400
            out.append(meta)
    return sorted(out, key=lambda m: -float(m.get("moved_at") or 0))


def bin_bytes_by_mount(roots: Optional[Iterable[Path]] = None,
                       mount_of: Optional[Callable[[str], str]] = None) -> dict[str, int]:
    """Bytes in the bins, per mount — they still occupy the disk."""
    if mount_of is None:
        from okuro.ai_models.space import _mount_of as mount_of
    out: dict[str, int] = {}
    for e in entries(roots):
        m = mount_of(e["dir"])
        out[m] = out.get(m, 0) + int(e.get("bytes") or 0)
    return out


def _find(eid: str, roots) -> dict:
    for e in entries(roots):
        if e["id"] == eid:
            return e
    raise KeyError(eid)


def put_back(eid: str, *, roots: Optional[Iterable[Path]] = None) -> dict:
    """Return an entry to its EXACT original path. Refuses when something now
    occupies that path (nothing is overwritten, nothing merged)."""
    e = _find(eid, roots)
    dest = Path(e["original_path"])
    if os.path.lexists(dest):
        raise RecycleError("Something else is at that place now, so it was not put back. "
                           "Move that away first.")
    payload = Path(e["dir"]) / "payload"
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.rename(payload, dest)                        # same filesystem: it came from here
    shutil.rmtree(e["dir"], ignore_errors=True)
    log.info("put back %s from the recycle bin (%s)", dest, eid)
    return {"ok": True, "id": eid, "path": str(dest), "gb": e["gb"]}


def _delete(e: dict) -> int:
    payload = Path(e["dir"]) / "payload"
    if payload.is_symlink() or (payload.exists() and not payload.is_dir()):
        payload.unlink()
    elif payload.exists():
        shutil.rmtree(payload)
    shutil.rmtree(e["dir"], ignore_errors=True)
    return int(e.get("bytes") or 0)


def empty(*, confirm: bool = False, ids: Optional[list[str]] = None,
          roots: Optional[Iterable[Path]] = None) -> dict:
    """Delete bin entries for real, now (all, or ``ids``). Needs ``confirm``."""
    if not confirm:
        raise PermissionError("emptying the recycle bin deletes for good; it needs the user's yes")
    freed, done = 0, []
    for e in entries(roots):
        if ids is None or e["id"] in ids:
            freed += _delete(e)
            done.append(e["id"])
    log.info("emptied recycle bin: %d entries, %.2f GB", len(done), freed / GiB)
    return {"ok": True, "deleted": done, "freed_gb": round(freed / GiB, 2)}


def expire(*, now: Optional[float] = None, roots: Optional[Iterable[Path]] = None) -> dict:
    """Delete entries older than 30 days (daemon, daily)."""
    now = time.time() if now is None else now
    freed, done = 0, []
    for e in entries(roots):
        if now >= e["expires_at"]:
            freed += _delete(e)
            done.append(e["id"])
    if done:
        log.info("recycle bin: %d entries past %d days deleted (%.2f GB)", len(done), KEEP_DAYS,
                 freed / GiB)
    return {"ok": True, "deleted": done, "freed_gb": round(freed / GiB, 2)}


def expire_task() -> dict:
    return expire()


__all__ = ["BIN_DIR", "KEEP_DAYS", "RecycleError", "bin_bytes_by_mount", "bin_dir_for",
           "empty", "entries", "expire", "expire_task", "move_to_bin", "put_back"]
