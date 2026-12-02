# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Remove agents' WORKING screenshots once they are old — the half of
#          the owner's image rule (2026-10-04) that says "not used: remove".
#          The other half: an image put into an artifact is copied into the
#          permanent artifact store (okuro.sense.artifact_images) and never
#          removed. So a working copy is never needed after that.
# index:
#   def working_dirs  (where working screenshots land, from config + defaults)
#   def sweep         (delete image files older than max_age_days)
#   def daemon_sweep  (daemon handler)
# AGENT_HEADER_END -->
"""Working screenshots.

WHERE THEY LAND (measured 2026-10-04): the agent harness's session
scratchpads (``/tmp/claude-<uid>/…/scratchpad``), ``.playwright-mcp/`` output
folders that the Playwright MCP creates in whatever directory an agent works
in (repos, ``~/.okuro/orchestrator``), and ``$OKURO_HOME/scratch`` — okuro's
own working folder, the one the instructions name.

WHAT IS DELETED: image files (png, jpeg, gif, webp) in those places whose
modification time is older than ``working_images.max_age_days`` (default 3).
Nothing else — no other file type, no file outside those places. The age is
the only "in use" signal needed: an image that matters went into an artifact
and was copied into the permanent store when it was written.

``.playwright-mcp`` folders are found by walking ``working_images.roots``
(default: the user's home), pruning dependency trees and okuro's own stores;
a folder inside a git repo is only swept when git ignores it, so a sweep can
never dirty a tree.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger("okuro.sense.working_images")

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
DEFAULT_MAX_AGE_DAYS = 3
PLAYWRIGHT_DIR = ".playwright-mcp"
SCRATCH_DIRNAME = "scratch"
#: Never walked into: dependencies, VCS internals, okuro's own stores.
_PRUNE = {"node_modules", ".git", ".venv", "venv", "__pycache__", "backups", "blobs",
          ".cache", "worktrees", "release.old", ".local", "snap"}
_MAX_DEPTH = 6


def _config() -> dict:
    from okuro.db.engine import _load_config

    section = _load_config().get("working_images")
    return section if isinstance(section, dict) else {}


def max_age_days() -> float:
    try:
        v = float(_config().get("max_age_days", DEFAULT_MAX_AGE_DAYS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_AGE_DAYS
    return v if v > 0 else DEFAULT_MAX_AGE_DAYS


def scratch_dir() -> Path:
    """okuro's own working folder for screenshots: ``$OKURO_HOME/scratch``."""
    from okuro.db.engine import okuro_home

    return okuro_home() / SCRATCH_DIRNAME


def _harness_scratchpads() -> list[Path]:
    if not hasattr(os, "getuid"):
        # The harness names its folder by UID (``claude-<uid>``); Windows has
        # no UID, so there is no such folder to find — and a sweep deletes.
        return []
    root = Path(tempfile.gettempdir()) / f"claude-{os.getuid()}"
    return [p for p in root.glob("*/*/scratchpad") if p.is_dir()] if root.is_dir() else []


def _walk_for(roots: Iterable[Path], name: str) -> list[Path]:
    found: list[Path] = []
    for root in roots:
        root = Path(root).expanduser()
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, _files in os.walk(root):
            if name in dirnames:
                found.append(Path(dirpath) / name)
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [] if depth >= _MAX_DEPTH else [
                d for d in dirnames
                if d != name and d not in _PRUNE and not d.startswith("release.old")]
    return found


def _git_ignored(path: Path) -> Optional[bool]:
    """True/False inside a git repo, None outside one."""
    probe = path / "x.png"
    try:
        r = subprocess.run(["git", "-C", str(path), "check-ignore", "-q", str(probe)],
                           capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        return True
    if r.returncode == 1:
        return False
    return None                                    # 128: not a repo


def working_dirs() -> list[Path]:
    cfg = _config()
    roots = [Path(p) for p in (cfg.get("roots") or [str(Path.home())])]
    dirs = [scratch_dir(), *_harness_scratchpads()]
    for d in _walk_for(roots, PLAYWRIGHT_DIR):
        if _git_ignored(d) is False:
            continue                               # tracked or not ignored: hands off
        dirs.append(d)
    seen, out = set(), []
    for d in dirs:
        key = str(d.resolve()) if d.exists() else str(d)
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def sweep(*, dry_run: bool = False, now: Optional[float] = None,
          dirs: Optional[list[Path]] = None, days: Optional[float] = None) -> dict:
    """Delete working image files older than ``days`` in the working dirs."""
    now = now or time.time()
    cutoff = now - (days if days is not None else max_age_days()) * 86400
    removed = kept = failed = 0
    freed = 0
    first_error = ""
    for d in (dirs if dirs is not None else working_dirs()):
        for f in d.rglob("*"):
            if f.suffix.lower() not in IMAGE_EXT or not f.is_file() or f.is_symlink():
                continue
            st = f.stat()
            if st.st_mtime >= cutoff:
                kept += 1
                continue
            if not dry_run:
                try:
                    f.unlink()
                except OSError as exc:
                    failed += 1
                    first_error = first_error or f"{f}: {exc.strerror or exc}"
                    continue
            removed += 1
            freed += st.st_size
    return {"removed": removed, "kept_recent": kept, "freed_bytes": freed,
            "dry_run": dry_run, "failed": failed, "first_error": first_error}


def daemon_sweep() -> None:
    """Daemon handler (task ``working-image-sweep``).

    Files it could not delete stay on disk: the run is partial (skipped when
    none went) — okuro.system.job_status.
    """
    from okuro.system.job_status import finish

    out = sweep()
    log.info("working-image-sweep: %s", out)
    finish(out["removed"], out["failed"], "expired working images",
           why=out["first_error"][:200])


__all__ = ["daemon_sweep", "max_age_days", "scratch_dir", "sweep", "working_dirs"]
