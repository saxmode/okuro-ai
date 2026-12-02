# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Does a deploy change code okuro-gpu RUNS? okuro-gpu records the
#          source files of every okuro module it has imported (its own
#          import graph, as Python resolved it — nothing hand-picked); the
#          deploy hook asks okuro-gpu to restart only when the merge touches
#          one of them (or a file beside them, or the dependencies), and
#          otherwise logs "okuro-gpu unchanged, not restarted".
# index:
#   REACH_FILE / def reach_path
#   def loaded_files           (okuro source files in sys.modules, repo-relative)
#   def record                 (write them atomically; only when the set grew)
#   def read_reach
#   def restart_needed         (changed paths × reach → (bool, reason))
#   def changed_paths          (git diff --name-only base..head)
# AGENT_HEADER_END -->
"""Which deploys okuro-gpu must restart for.

WHY NOT A HAND-PICKED LIST. "inference/ and the GPU service's dependencies"
drifts the day someone adds an import. WHY NOT A STATIC IMPORT CLOSURE.
Measured 2026-11-15: following every import (function-level included) from
``okuro.inference.gpu_service`` reaches 1,143 of okuro's 1,311 source files —
every deploy would restart it; following only module-level imports reaches 38
and misses the lazy ones (the gateway, the engines, the notifier).

WHAT IS SOUND. The running process writes the files of the okuro modules it
has ACTUALLY imported (:func:`record`, refreshed as it imports more). A
deploy whose changed files are all outside that set leaves every loaded
module byte-identical to the new tree, and anything okuro-gpu imports later
is read from the new tree — no mixed versions. So: restart iff the diff
touches a loaded file, a non-Python file in a loaded module's directory
(package data it may read), or the dependency set (``pyproject.toml``,
``uv.lock``). No record (never written, unreadable) = restart, as before.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable, Optional

REACH_NAME = "gpu-service.modules.json"
#: Files whose change can alter what any module does without touching one.
DEPENDENCY_FILES = ("pyproject.toml", "uv.lock")


def reach_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / REACH_NAME


def _src_root() -> Path:
    import okuro

    return Path(okuro.__file__).resolve().parent.parent      # .../src


def loaded_files(modules: Optional[dict] = None, *, src: Optional[Path] = None) -> list[str]:
    """Repo-relative paths (``src/okuro/...py``) of every imported okuro module."""
    modules = sys.modules if modules is None else modules
    src = (src or _src_root()).resolve()
    repo = src.parent
    out = set()
    for name, mod in list(modules.items()):
        if not (name == "okuro" or name.startswith("okuro.")):
            continue
        f = getattr(mod, "__file__", None)
        if not f:
            continue
        try:
            p = Path(f).resolve()
            out.add(str(p.relative_to(repo)))
        except (ValueError, OSError):
            continue
    return sorted(out)


_last_count = {"n": -1}


def record(path: Optional[Path] = None, *, modules: Optional[dict] = None,
           force: bool = False) -> Optional[int]:
    """Write :func:`loaded_files` (atomic) when the set of loaded okuro
    modules changed since the last write. Returns how many, or None."""
    modules = sys.modules if modules is None else modules
    n = sum(1 for k in list(modules) if k == "okuro" or k.startswith("okuro."))
    if n == _last_count["n"] and not force:
        return None
    files = loaded_files(modules)
    path = path or reach_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "at": time.time(), "files": files}))
    os.replace(tmp, path)
    _last_count["n"] = n
    return len(files)


def read_reach(path: Optional[Path] = None) -> Optional[list[str]]:
    try:
        data = json.loads((path or reach_path()).read_text())
        files = data.get("files")
        return list(files) if isinstance(files, list) and files else None
    except (OSError, ValueError, AttributeError):
        return None


def restart_needed(changed: Iterable[str], reach: Optional[Iterable[str]]) -> tuple[bool, str]:
    """``(restart?, why)`` for a deploy that changed ``changed`` (repo-relative)."""
    changed = [c for c in changed if c]
    if reach is None:
        return True, "okuro-gpu's import record is missing — restarting to be safe"
    loaded = set(reach)
    dirs = {str(Path(f).parent) for f in loaded}
    for c in changed:
        if c in DEPENDENCY_FILES:
            return True, f"{c} changed (dependencies)"
        if c in loaded:
            return True, f"{c} is loaded by okuro-gpu"
        if not c.endswith(".py") and str(Path(c).parent) in dirs:
            return True, f"{c} sits beside a module okuro-gpu loaded"
    return False, f"none of the {len(changed)} changed file(s) is code okuro-gpu runs"


def changed_paths(base: str, head: str = "HEAD", *, cwd: Optional[str] = None) -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}", f"{head}"], cwd=cwd,
                         capture_output=True, text=True, check=True).stdout
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


__all__ = ["DEPENDENCY_FILES", "changed_paths", "loaded_files", "reach_path", "read_reach",
           "record", "restart_needed"]
