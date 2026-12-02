# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: where the release stands — read-only, from the release clone and the gates' receipt.
# index:
#   imports
#   def _git
#   def _version_at
#   def _count
#   def _dev_repo
#   def release_state
# AGENT_HEADER_END -->
"""Where the release stands — one read for the board's release strip.

okuro-kanban decision 6: release is a CONDITIONAL STRIP, not a lane and not a
swimlane. This module is its data. It reads three things, writes nothing and
never touches the network:

* the RELEASE CLONE (``<dev repo>/release``): the version its HEAD carries, the
  version ``origin/main`` carries AS LAST FETCHED, how many release commits are
  written but not pushed, and the ``Source-sha`` the HEAD release was built
  from;
* the DEV REPO: how many commits landed since that source sha — a written
  release is a SNAPSHOT, not a pointer, and it ages silently (measured
  2026-09-19: a staged 3.0.2 was 658 dev commits old when push approval came);
* the gates' RECEIPT (okuro.release.receipt), with the same distance for the
  sha it verified.

No clone, no strip: an installed okuro IS a clone of the release repo and has
no ``release/`` beside it, so this returns None there and the board shows
nothing. Every git call is bounded; a call that fails reads as "unknown"
(None), never as zero.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

_SOURCE_SHA = re.compile(r"^Source-sha:\s*([0-9a-f]{7,40})\s*$", re.M)
_TIMEOUT_S = 5


def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True, text=True, timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _version_at(clone: Path, ref: str) -> str | None:
    text = _git(clone, "show", f"{ref}:pyproject.toml")
    if text is None:
        return None
    try:
        return tomllib.loads(text)["project"]["version"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        return None


def _count(cwd: Path, range_: str) -> int | None:
    out = _git(cwd, "rev-list", "--count", range_)
    return int(out) if out and out.isdigit() else None


def _dev_repo() -> Path | None:
    """The checkout this okuro runs from: ``src/okuro`` → its repo root."""
    import okuro

    root = Path(okuro.__file__).resolve().parents[2]
    return root if (root / ".git").exists() else None


def release_state(repo: Path | None = None, *, receipt: dict | None = None,
                  read_receipt_file: bool = True) -> dict | None:
    """The release strip's facts, or None when this machine has no release clone.

    ``receipt`` overrides the receipt file (tests); with ``read_receipt_file``
    False and no override, the receipt is reported absent.
    """
    repo = Path(repo) if repo is not None else _dev_repo()
    if repo is None:
        return None
    clone = repo / "release"
    if not (clone / ".git").exists():
        return None
    head = _git(clone, "rev-parse", "HEAD")
    if head is None:
        return None

    has_upstream = _git(clone, "rev-parse", "--verify", "-q", "origin/main") is not None
    message = _git(clone, "log", "-1", "--format=%B", "HEAD") or ""
    m = _SOURCE_SHA.search(message)
    source_sha = m.group(1) if m else None
    dev_head = _git(repo, "rev-parse", "HEAD")

    if receipt is None and read_receipt_file:
        from .receipt import read_receipt

        receipt = read_receipt()
    slim = None
    if receipt:
        slim = {k: receipt.get(k) for k in ("ok", "summary", "at", "sha", "command", "version")}
        slim["behind"] = _count(repo, f"{receipt['sha']}..HEAD") if receipt.get("sha") else None

    return {
        "version": _version_at(clone, "HEAD"),
        "written_at": _git(clone, "log", "-1", "--format=%cI", "HEAD"),
        "subject": _git(clone, "log", "-1", "--format=%s", "HEAD"),
        # As last FETCHED — this module never fetches. None = no upstream ref.
        "public_version": _version_at(clone, "origin/main") if has_upstream else None,
        "unpushed": _count(clone, "origin/main..HEAD") if has_upstream else None,
        "source_sha": source_sha,
        "source_behind": _count(repo, f"{source_sha}..HEAD") if source_sha else None,
        "dev_head": dev_head,
        "receipt": slim,
    }
