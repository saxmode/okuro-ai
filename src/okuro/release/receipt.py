# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: the release gates' receipt — the one record that outlives `okuro release`.
# index:
#   imports
#   def receipt_path
#   def outcome
#   def build_receipt
#   def write_receipt
#   def read_receipt
#   def tree_entries / def tree_digest / def tree_diff
#   def is_full_sha / def export_record_path / def write_export_record / def read_export_record
# AGENT_HEADER_END -->
"""The release gates' receipt — ``$OKURO_HOME/gates/release.json``.

Before this file the gates PERSISTED NOTHING: ``run_gates`` returned a dict,
the CLI printed it, the process exited, and no verdict outlived it — a board
could only ever say "unknown, re-run" (a 14-minute answer). Every
``okuro release export|gates|commit`` now leaves one receipt, overwritten by
the next run.

SAME SHAPE AS THE TEST-GATE RECEIPTS beside it (``full-suite.json``:
``sha, ok, failures, summary, at``) so one reader shape fits the directory —
but a DIFFERENT MECHANISM: those are the dev test loop, this is the export
boundary. Release-only fields ride alongside: ``command``, ``version``,
``export_dir``, ``smoke_ran``, ``gates`` (every gate in run order, run or
not), ``release_commit``.

``ok`` IS TRI-STATE, and the third state is the point:

* ``false`` — a gate that ran found something. A known failure.
* ``null``  — nothing that ran found anything, but the slow gates
  (install-smoke, spend) were skipped. Not a pass, and NOT a failure: a reader
  that renders it as "gates failed" reports a failure that did not happen.
* ``true``  — every gate ran, none found anything (``gates.verdict``).

Writing the receipt never decides the release: the CLI's exit code is the
verdict, and a receipt that cannot be written is a printed warning.

THE RECEIPT NAMES THE BYTES, NOT ONLY THE SHA. ``tree_sha256`` is a digest of
every path, content and executable bit the gates judged (:func:`tree_digest`).
A sha alone said which commit an export came from; it said nothing about
whether the tree that later reached the release clone was that export.

ONE RECORD PER SOURCE SHA beside the receipt —
``$OKURO_HOME/gates/release-exports/<sha>.json``, written by ``export`` and by
``commit`` and never overwritten by a run over another sha. ``release.json``
is the LAST run, whatever it was; a ``gates`` run over some other directory
replaces it. The per-sha record is what ``release commit`` checks its
``--source-sha`` against and what ``release verify-push`` compares the pushed
tree with.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .gates import GATES, Finding, gate_name, verdict

#: The receipt keeps this many finding lines; ``summary`` carries the count.
MAX_FAILURES = 50


def receipt_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "gates" / "release.json"


def outcome(results: dict[str, list[Finding]], *, smoke_ran: bool) -> bool | None:
    """True / False / None — see the module docstring."""
    if any(results.values()):
        return False
    return True if verdict(results, smoke_ran=smoke_ran) else None


def build_receipt(
    results: dict[str, list[Finding]],
    *,
    smoke_ran: bool,
    command: str,
    export_dir: Path,
    source_sha: str | None = None,
    version: str | None = None,
    release_commit: str | None = None,
    tree: dict | None = None,
    now: datetime | None = None,
) -> dict:
    ok = outcome(results, smoke_ran=smoke_ran)
    gates = [
        {"name": n, "ran": n in results, "findings": len(results.get(n, []))}
        for n in (gate_name(g) for g in GATES)
    ]
    failures = [f"{f.gate}: {f.path} — {f.detail}" for fs in results.values() for f in fs]
    total = len(failures)
    ran = sum(1 for g in gates if g["ran"])
    if ok is False:
        failing = [g["name"] for g in gates if g["findings"]]
        summary = f"{total} finding(s) in {', '.join(failing)}"
    elif ok is None:
        skipped = [g["name"] for g in gates if not g["ran"]]
        summary = f"{ran} of {len(gates)} gates clean — not run: {', '.join(skipped)}"
    else:
        summary = f"all {len(gates)} gates clean"
    return {
        "sha": source_sha,
        "ok": ok,
        "failures": failures[:MAX_FAILURES],
        "summary": summary,
        "at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "command": command,
        "version": version,
        "export_dir": str(export_dir),
        "smoke_ran": smoke_ran,
        "gates": gates,
        "release_commit": release_commit,
        # The bytes the gates judged (tree_digest) — None when not measured.
        "tree_sha256": (tree or {}).get("sha256"),
        "tree_files": (tree or {}).get("files"),
    }


def write_receipt(receipt: dict, path: Path | None = None) -> Path:
    """Atomic: a reader sees the previous receipt or this one, never half."""
    path = Path(path) if path is not None else receipt_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".release.", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(receipt, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def read_receipt(path: Path | None = None) -> dict | None:
    """The last receipt, or None when no release run ever wrote one (or the
    file is unreadable — a reader says "unknown", it never guesses)."""
    path = Path(path) if path is not None else receipt_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ── the bytes ────────────────────────────────────────────────────────────

def tree_entries(root: Path) -> dict[str, str]:
    """``{path: entry}`` for every file and symlink under ``root``.

    git's own store (any ``.git`` component) is skipped, as the gates skip
    it. An entry is ``f<x>:<sha256>`` for a regular file — ``x`` is 1 when
    the owner may execute it, the one mode bit git records — ``l:<target>``
    for a symlink (never followed), ``?:special`` for anything else.
    Directories are not entries: git does not track them either.
    """
    root = Path(root)
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                out[rel] = "l:" + os.readlink(p)
            elif name not in filenames:
                continue  # a real directory — walked, not an entry
            elif p.is_file():
                h = hashlib.sha256()
                with open(p, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                x = 1 if p.stat().st_mode & stat.S_IXUSR else 0
                out[rel] = f"f{x}:{h.hexdigest()}"
            else:
                out[rel] = "?:special"
    return out


def tree_digest(root: Path | None = None, *, entries: dict[str, str] | None = None) -> dict:
    """``{"sha256", "files"}`` over :func:`tree_entries` — equal exactly when
    two trees hold the same paths with the same bytes and executable bits."""
    entries = tree_entries(root) if entries is None else entries
    h = hashlib.sha256()
    for rel in sorted(entries):
        h.update(f"{rel}\0{entries[rel]}\n".encode("utf-8", "surrogateescape"))
    return {"sha256": h.hexdigest(), "files": len(entries)}


def tree_diff(a: dict[str, str], b: dict[str, str], *, a_name: str = "first",
              b_name: str = "second", limit: int = 20) -> list[str]:
    """What differs between two :func:`tree_entries` maps, for a refusal."""
    out = [f"changed: {p}" for p in sorted(a.keys() & b.keys()) if a[p] != b[p]]
    out += [f"only in the {a_name}: {p}" for p in sorted(a.keys() - b.keys())]
    out += [f"only in the {b_name}: {p}" for p in sorted(b.keys() - a.keys())]
    return out[:limit] + ([f"… and {len(out) - limit} more"] if len(out) > limit else [])


# ── one record per source sha ────────────────────────────────────────────

_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def is_full_sha(sha: str | None) -> bool:
    return bool(sha) and bool(_FULL_SHA.fullmatch(sha))


def export_record_path(sha: str) -> Path:
    """Where the gate record of the export of ``sha`` lives. Full shas only:
    a prefix would let two commits share one record."""
    if not is_full_sha(sha):
        raise ValueError(f"not a full 40-character sha: {sha!r}")
    return receipt_path().parent / "release-exports" / f"{sha}.json"


def write_export_record(receipt: dict) -> Path:
    """Keep ``receipt`` as the record of its source sha (atomic)."""
    return write_receipt(receipt, export_record_path(receipt["sha"]))


def read_export_record(sha: str) -> dict | None:
    """The last export/commit gate record for ``sha``, or None."""
    if not is_full_sha(sha):
        return None
    return read_receipt(export_record_path(sha))
