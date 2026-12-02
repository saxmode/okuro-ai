# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Which running user services now run older code than a commit or merge — inform only, never restart.
# index:
#   imports
#   def unit_dirs
#   def changed_files
#   def stale_units
#   def render
#   def main
# AGENT_HEADER_END -->
"""Stale running services after a commit or merge.

A commit or merge changes files on disk; a long-running service keeps serving
what it loaded at start. This module answers one question — which ACTIVE user
units have a directory the change touched — and prints the restart command.
It restarts nothing: outside okuro's own deploy, restarting is the owner's
call (decision 2026-07-29, "inform only").

The unit -> directory map is DERIVED from systemd every run (WorkingDirectory
plus absolute file paths in ExecStart), never kept by hand: a hand-kept map
written in July was stale by October (a service moved, three were added).

Run by the git hooks ``okuro stale setup-hooks`` installs, as
``python -m okuro.system.stale_services`` — a light import, so a commit pays
milliseconds, not the whole CLI.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

_PROPS = ("Id", "ActiveState", "WorkingDirectory", "ExecStart", "Environment")
_PYTHONPATH = re.compile(r'(?:^|\s)"?PYTHONPATH=([^"\s]*)')
_ARGV = re.compile(r"argv\[\]=([^;]*)")


def _parse_show(text: str) -> list[dict]:
    units: list[dict] = []
    cur: dict = {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                units.append(cur)
                cur = {}
            continue
        key, _, value = line.partition("=")
        cur[key] = value
    if cur:
        units.append(cur)
    return units


def _dirs_of(unit: dict) -> list[str]:
    """The directories a unit runs code from: its PYTHONPATH entries when it
    sets one, else its WorkingDirectory; plus the directory of every absolute
    FILE argument in ExecStart (a script path). Interpreter binaries are
    skipped — a venv's bin/ is not the service.

    PYTHONPATH wins over the working directory because it decides what
    ``import`` loads: okuro's units keep the checkout as their cwd and run a
    serving tree through PYTHONPATH (okuro.system.serving), so a change to the
    checkout touches none of them until the deploy switches them."""
    dirs: list[str] = []
    pythonpath = [os.path.normpath(p) for m in _PYTHONPATH.finditer(unit.get("Environment") or "")
                  for p in m.group(1).split(os.pathsep) if p.startswith("/")]
    wd = (unit.get("WorkingDirectory") or "").lstrip("-!")
    if pythonpath:
        dirs.extend(pythonpath)
    elif wd.startswith("/"):
        dirs.append(os.path.normpath(wd))
    for m in _ARGV.finditer(unit.get("ExecStart") or ""):
        for tok in m.group(1).split()[1:]:          # argv[0] is the binary
            if tok.startswith("/") and os.path.isfile(tok):
                dirs.append(os.path.dirname(os.path.normpath(tok)))
    return list(dict.fromkeys(dirs))


def unit_dirs(show_output: Optional[str] = None) -> list[dict]:
    """``[{unit, active, dirs}]`` for every user service, from ONE systemctl call."""
    if show_output is None:
        try:
            show_output = subprocess.run(
                ["systemctl", "--user", "show", "*.service",
                 *[f"--property={p}" for p in _PROPS]],
                capture_output=True, text=True, timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    out = []
    for u in _parse_show(show_output):
        if not u.get("Id"):
            continue
        out.append({"unit": u["Id"], "active": u.get("ActiveState") == "active",
                    "dirs": _dirs_of(u)})
    return out


def changed_files(repo: Path, base: str, head: str = "HEAD") -> list[str]:
    """Absolute paths of the files that differ between ``base`` and ``head``."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "diff", "--name-only", "--no-renames", base, head],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    root = Path(repo)
    return [str(root / p) for p in res.stdout.splitlines() if p.strip()]


def stale_units(units: list[dict], files: list[str], repo: Optional[Path] = None) -> list[dict]:
    """Active units with at least one changed file under one of their dirs.

    ``[{unit, dir, files}]`` — ``dir`` is the unit directory with the most
    changed files under it; ``files`` counts them.

    A unit directory AT OR ABOVE the repo root is ignored: it contains every
    file of the repo, so it would mark the unit stale on every commit
    (measured: two units run with WorkingDirectory=$HOME)."""
    root = os.path.normpath(str(repo)) if repo is not None else None
    stale = []
    for u in units:
        if not u["active"]:
            continue
        best_dir, best_n = None, 0
        for d in u["dirs"]:
            if root and (root == d or root.startswith(d.rstrip(os.sep) + os.sep)):
                continue
            prefix = d.rstrip(os.sep) + os.sep
            n = sum(1 for f in files if f.startswith(prefix))
            if n > best_n:
                best_dir, best_n = d, n
        if best_n:
            stale.append({"unit": u["unit"], "dir": best_dir, "files": best_n})
    return sorted(stale, key=lambda s: s["unit"])


def render(stale: list[dict], repo: Path) -> str:
    if not stale:
        return ""
    n = len(stale)
    lines = [f"okuro: {n} running service{'s' if n != 1 else ''} still run{'' if n != 1 else 's'} "
             "the code from before this change (nothing was restarted):"]
    for s in stale:
        try:
            where = os.path.relpath(s["dir"], repo)
        except ValueError:
            where = s["dir"]
        lines.append(f"  • {s['unit']} — {s['files']} changed file"
                     f"{'s' if s['files'] != 1 else ''} in {where}")
        lines.append(f"    restart: systemctl --user restart {s['unit']}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="okuro-stale-services")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--from", dest="base", required=True)
    ap.add_argument("--to", dest="head", default="HEAD")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    text = render(stale_units(unit_dirs(), changed_files(repo, a.base, a.head), repo), repo)
    if text:
        print(text, file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 — a notice must never fail a commit
        print(f"okuro: stale-service check skipped ({exc})", file=sys.stderr)
        sys.exit(0)
