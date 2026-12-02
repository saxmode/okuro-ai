# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Serving trees — okuro's services run an immutable per-commit copy of the code, never the checkout, so a merge or an edit can never put the live services on stale or half-new code.
# index: MARKER | serving_dir | tree_for | prepare | place_dist | current | serving_root | source_checkout | checkout_path | code_root | environment_for | units_to_point | point_services_at | switch | unit_tree | in_use | prune
# AGENT_HEADER_END -->
"""Serving trees: what okuro's services run.

WHY. Every service used to run the checkout itself. A merge
changes files under a running daemon, so its loaded code no longer matched the
disk and the freshness gate refused EVERY okuro tool until the deploy
restarted it. Measured 2026-11-15..25: 164 such windows, p50 56 s, max 784 s,
257 minutes in ten days, 43 of 43 stale refusals inside one. The same
mechanism mixed old and new modules into one process whenever a lazy import
landed in the window, and made every uncommitted edit in the main tree stop
every agent.

WHAT. A serving tree is ``<okuro home>/run/serving/<full sha>/`` — a
``git archive`` of one commit (no ``.git``, nothing untracked) plus the built
frontend, with a :data:`MARKER` naming its commit and the checkout it came
from. A tree is written once and never edited, so the process running it is
always coherent: the freshness gate has nothing to report, and the old
process keeps answering correctly while the next tree is prepared, built and
drained. Only the restart itself is visible, and the relay shim holds calls
through it.

HOW A SERVICE SELECTS ITS TREE: ``PYTHONPATH=<tree>/src`` and nothing else.
PYTHONPATH precedes the venv's editable ``.pth``, so ``import okuro`` resolves
into the tree; the venv is shared. The working directory STAYS the checkout:
an audit of 2026-11-25 found the process cwd used as "the okuro repo" by the
cortex API's reindex root, agent CLI spawns without a cwd and the cortex root
priority — all of them keep meaning the checkout this way, and the checkout
root holds no ``okuro`` package that could shadow the tree. On systemd the
selection is one drop-in per unit (:func:`point_services_at`), leaving the
base unit — "which install" — untouched; launchd and Windows have no
drop-ins, so their definitions are re-rendered with the variable.

TWO ROOTS, NEVER CONFUSED. :func:`code_root` is the tree THIS process runs
(correct for "what code am I"). :func:`source_checkout` is the install's git
checkout (correct for git, worktrees, the suite, builds). In a checkout
process they are the same path; in a serving process they differ.

The checkout stays what CLIs, hooks and the MCP stdio shims run — they are
short-lived or tiny, and the shim talks to the daemon, which runs a tree.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import shutil
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

logger = logging.getLogger("okuro.system.serving")

try:  # POSIX only; without it a switch runs unserialized.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platform
    fcntl = None  # type: ignore[assignment]

#: The file at a serving tree's root that makes it one.
MARKER = ".okuro-serving.json"

#: Which tree serves now, and which served before it (the rollback target).
CURRENT = "current.json"

#: The systemd drop-in that selects a unit's tree. Named so it sorts after the
#: owner's own drop-ins (host.conf, path.conf, …) and wins on the two fields.
DROPIN = "90-okuro-serving.conf"

#: Units okuro points at a tree besides the service registry's own: the GPU
#: owner and its guard are rendered outside the registry (gpu_cutover,
#: gpu_guard) but run okuro code all the same.
EXTRA_UNITS = ("okuro-gpu", "okuro-gpu-guard")

#: Trees kept besides any a live process still runs: the current and the one
#: before it (one-step rollback).
KEEP_LAST = 2

#: Build outputs paired with the code (gitignored, so `git archive` leaves them
#: out): copied from the checkout into each tree. The SPA (web/dist) arrives
#: separately through :func:`place_dist` because the deploy stages it.
BUILT_ASSETS = ("src/okuro/web/export-dist", "src/okuro/web/dist-overlay")

#: Data, not code, too big to copy per commit (288 MB measured): linked from
#: the checkout. Copied where links are not allowed.
LINKED_ASSETS = ("src/okuro/embed/models",)

#: Switches remembered in current.json: which tree served from when — how a
#: running unit's tree is known (see :func:`in_use`).
_HISTORY_MAX = 50

#: A half-written tree older than this is a crashed prepare, safe to remove.
_STALE_TMP_S = 3600


def serving_dir() -> Path:
    from okuro.db.engine import okuro_home

    return Path(okuro_home()) / "run" / "serving"


def tree_for(sha: str) -> Path:
    return serving_dir() / sha


def _marker(tree: Path) -> Optional[dict]:
    try:
        return json.loads((tree / MARKER).read_text())
    except (OSError, ValueError):
        return None


def _git(source: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(source), *args], capture_output=True,
                         text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {source}: {out.stderr.strip()}")
    return out.stdout.strip()


def prepare(source: Path, rev: str = "HEAD") -> Path:
    """The serving tree of ``rev`` in the checkout ``source``, written if new.

    Extracted into a temporary sibling and renamed into place, so a tree that
    exists is always complete. Idempotent: an existing tree is returned as is.
    """
    source = Path(source).resolve()
    sha = _git(source, "rev-parse", "--verify", f"{rev}^{{commit}}")
    tree = tree_for(sha)
    if _marker(tree):
        return tree
    serving_dir().mkdir(parents=True, exist_ok=True)
    tmp = serving_dir() / f".{sha}.tmp-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    proc = subprocess.Popen(["git", "-C", str(source), "archive", "--format=tar", sha],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert proc.stdout is not None
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            tar.extractall(tmp, filter="data")
    finally:
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        rc = proc.wait()
    if rc != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"git archive {sha} failed: {err.strip()}")
    _carry_assets(tmp, source)
    (tmp / MARKER).write_text(json.dumps({
        "sha": sha, "source": str(source),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2))
    try:
        os.replace(tmp, tree)
    except OSError:
        # Another prepare of the same commit won the rename: theirs is complete.
        shutil.rmtree(tmp, ignore_errors=True)
        if not _marker(tree):
            raise
    return tree


def _carry_assets(tree: Path, source: Path) -> None:
    for rel in BUILT_ASSETS:
        src = source / rel
        if src.is_dir():
            shutil.copytree(src, tree / rel, symlinks=True, dirs_exist_ok=True)
    for rel in LINKED_ASSETS:
        src = source / rel
        if not src.is_dir():
            continue
        dst = tree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(src, dst, target_is_directory=True)
        except OSError:
            shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)


def place_dist(tree: Path, dist: Path, *, move: bool = False) -> Path:
    """Put a built frontend into ``tree`` (the services serve it from there).

    ``move`` renames a staged build in (same filesystem); otherwise the build
    is copied, which is how an unchanged frontend reaches the next tree.
    """
    target = tree / "src" / "okuro" / "web" / "dist"
    if target.exists():
        shutil.rmtree(target)
    if move:
        shutil.move(str(dist), str(target))
    else:
        shutil.copytree(dist, target, symlinks=True)
    return target


def current() -> Optional[dict]:
    """``{sha, path, previous, switched_at}`` of the tree that serves, or None."""
    try:
        data = json.loads((serving_dir() / CURRENT).read_text())
    except (OSError, ValueError):
        return None
    return data if _marker(Path(data.get("path", ""))) else None


def serving_root() -> Optional[Path]:
    cur = current()
    return Path(cur["path"]) if cur else None


def code_root() -> Path:
    """The tree THIS process runs (a serving tree or the checkout)."""
    return Path(__file__).resolve().parents[3]


def source_checkout(root: Optional[Path] = None) -> Path:
    """The install's git checkout. In a serving process that is the tree's
    ``source``; in a checkout process it is the code root itself."""
    root = Path(root) if root else code_root()
    mark = _marker(root)
    if mark and mark.get("source"):
        return Path(mark["source"])
    return root


def checkout_path(path: Path, root: Optional[Path] = None) -> Path:
    """The same file in the install's checkout — for a path a PERSON is told
    to open later (a log line, a warning, a queue item).

    A serving tree is pruned two deploys after it stops serving, so a message
    that names a file inside one points at nothing by the time it is read:
    measured 2026-11-25..27, 42 auto-deploy.log lines told the owner to
    "compare it with ~/.okuro/run/serving/<sha>/…/workflow_defs/<id>.yaml".
    The checkout copy survives every deploy. A path outside the code root (a
    wheel install, a test's tmp dir) is returned unchanged; in a checkout
    process the two roots are one, so this is the identity there.
    """
    path = Path(path)
    root = Path(root) if root else code_root()
    try:
        rel = path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return path
    return source_checkout(root) / rel


def code_sha(root: Optional[Path] = None, *, short: bool = False) -> Optional[str]:
    """The commit THIS process's code is — a tree's marker, else the
    checkout's HEAD. One answer for every "which code am I" surface (/health
    code_rev, the memory code_version stamp, the engine banner, backups); a
    tree has no .git, so asking git there answered nothing."""
    root = Path(root) if root else code_root()
    mark = _marker(root)
    sha = mark.get("sha") if mark else None
    if not sha:
        try:
            sha = _git(root, "rev-parse", "HEAD")
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return None
    return sha[:9] if short else sha


def environment_for(tree: Path) -> dict[str, str]:
    return {"PYTHONPATH": str(Path(tree) / "src")}


def units_to_point() -> list[str]:
    """Every okuro unit that runs okuro's Python. The optional registry
    (bundled SearXNG) runs a container, not okuro code, so it is not here."""
    from okuro.system.install import get_service_registry

    names = list(get_service_registry())
    return names + [u for u in EXTRA_UNITS if u not in names]


def _systemd_user_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def point_services_at(tree: Path) -> list[str]:
    """Make every installed okuro unit run ``tree`` from its next start.

    Never loads, starts or restarts anything, on any platform — the deploy
    restarts what it restarts, an update starts its services after migrating,
    and a unit left running keeps its own tree (which :func:`prune` keeps).
    Returns the units pointed.
    """
    tree = Path(tree)
    if sys.platform.startswith("linux"):
        return _point_systemd(tree)
    return _point_by_rerender(tree)


def _point_systemd(tree: Path) -> list[str]:
    unit_dir = _systemd_user_dir()
    pointed: list[str] = []
    body = (
        "# Written by okuro (okuro.system.serving): the code this unit runs.\n"
        "# Rewritten by every deploy; do not edit — `okuro service serving` instead.\n"
        "[Service]\n"
        f'Environment="PYTHONPATH={tree / "src"}"\n'
    )
    for name in units_to_point():
        if not (unit_dir / f"{name}.service").exists():
            continue
        drop = unit_dir / f"{name}.service.d"
        drop.mkdir(parents=True, exist_ok=True)
        tmp = drop / f".{DROPIN}.tmp"
        tmp.write_text(body)
        os.replace(tmp, drop / DROPIN)
        pointed.append(name)
    if pointed:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False,
                       capture_output=True, timeout=60)
    return pointed


def _point_by_rerender(tree: Path) -> list[str]:
    """launchd / Windows: no drop-ins, so the definition carries the tree.

    Writes the definition ONLY, as the drop-in above does: never loads, starts
    or restarts a unit. On launchd loading IS starting (RunAtLoad), and this
    loaded: measured 2026-11-30 on the test Mac (report 775e4264, finding L),
    update.sh's serving switch bootstrapped orchestrator, daemon and embed at
    00:15:25 Mac time, before `okuro migrate` (pid 35805) — new code against the
    unmigrated schema. A job launchd still holds keeps its tree until its
    next restart, which loads the rewritten plist
    (``DarwinServiceManager.restart``). Task Scheduler's ``/Create /F`` only
    replaces the task definition.

    Windows NOT VERIFIED from this machine (Linux); only installed units are
    rewritten."""
    from okuro.system.install import get_service_registry
    from okuro.system.service_manager import DarwinServiceManager, get_service_manager

    mgr = get_service_manager()
    pointed: list[str] = []
    for name, spec in get_service_registry(serving_tree=tree).items():
        try:
            if not mgr.is_installed(name):
                continue
            if isinstance(mgr, DarwinServiceManager):
                mgr.install(spec, load=False)
            else:
                mgr.install(spec)
            pointed.append(name)
        except Exception as exc:  # noqa: BLE001 — one unit must not stop the rest
            logger.warning("could not point %s at %s: %s", name, tree, exc)
    return pointed


@contextmanager
def _switch_lock() -> Iterator[None]:
    serving_dir().mkdir(parents=True, exist_ok=True)
    with open(serving_dir() / ".switch.lock", "w") as fh:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _is_ancestor(source: Path, older: str, newer: str) -> bool:
    out = subprocess.run(["git", "-C", str(source), "merge-base", "--is-ancestor", older, newer],
                         capture_output=True, timeout=60)
    return out.returncode == 0


def switch(tree: Path, *, force: bool = False) -> dict:
    """Make ``tree`` the serving tree and point every unit at it.

    Latest wins: deploys run concurrently (two landed 2 s apart on
    2026-11-18), so a deploy whose commit is OLDER than the one already
    serving does not switch back — unless ``force`` (a rollback). Returns
    ``{switched, sha, previous, units, reason}``.
    """
    tree = Path(tree)
    mark = _marker(tree)
    if not mark:
        raise ValueError(f"{tree} is not a serving tree (no {MARKER})")
    with _switch_lock():
        cur = current()
        if cur and cur["sha"] == mark["sha"]:
            units = point_services_at(tree)
            return {"switched": False, "sha": mark["sha"], "previous": cur.get("previous"),
                    "units": units, "reason": "already serving"}
        if (cur and not force
                and _is_ancestor(Path(mark["source"]), mark["sha"], cur["sha"])):
            return {"switched": False, "sha": cur["sha"], "previous": cur.get("previous"),
                    "units": [], "reason": f"a newer commit already serves ({cur['sha'][:9]})"}
        now = time.time()
        data = {"sha": mark["sha"], "path": str(tree),
                "previous": cur["path"] if cur else None,
                "switched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                "history": (_history(cur) + [{"path": str(tree), "at": now}])[-_HISTORY_MAX:]}
        tmp = serving_dir() / f".{CURRENT}.tmp"
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, serving_dir() / CURRENT)
        units = point_services_at(tree)
        return {"switched": True, "sha": mark["sha"], "previous": data["previous"],
                "units": units, "reason": ""}


def _history(cur: Optional[dict]) -> list[dict]:
    """``[{path, at}]`` oldest first. A current.json from before the history
    field counts as one entry at its switched_at."""
    if not cur:
        return []
    hist = cur.get("history")
    if isinstance(hist, list):
        return [h for h in hist if isinstance(h, dict) and "path" in h and "at" in h]
    try:
        at = float(calendar.timegm(time.strptime(cur["switched_at"], "%Y-%m-%dT%H:%M:%SZ")))
    except (KeyError, ValueError):
        return []
    return [{"path": cur["path"], "at": at}]


def _tree_at(history: list[dict], started: float) -> Optional[Path]:
    """The tree that served when a process started (None: before any tree)."""
    chosen = None
    for h in history:
        if h["at"] <= started:
            chosen = Path(h["path"])
    return chosen


def _units_in_use(history: list[dict]) -> set[Path]:
    """Trees the running okuro units started on.

    A unit's own process cannot tell us: okuro's services set their process
    title, which overwrites /proc/<pid>/environ (measured 2026-11-25 on the
    live okuro-daemon: 0 entries). So the tree is read off the switch history
    at the unit's start time — a unit started after a switch runs that tree
    (the drop-in already named it), one started before runs the one before.
    Children inherit their parent's tree, so the unit covers them."""
    if not history or not sys.platform.startswith("linux"):
        return set()
    used: set[Path] = set()
    for name in units_to_point():
        tree = unit_tree(name, history)
        if tree is not None:
            used.add(tree.resolve())
    return used


def unit_tree(name: str, history: Optional[list[dict]] = None) -> Optional[Path]:
    """The serving tree the running unit ``name`` started on, or None (not
    running, started before any tree, not Linux, or unreadable) — by its
    start time against the switch history (see :func:`_units_in_use`)."""
    if history is None:
        history = _history(current())
    if not history or not sys.platform.startswith("linux"):
        return None
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return None
    try:
        out = subprocess.run(["systemctl", "--user", "show", name, "-p", "MainPID", "--value"],
                             capture_output=True, text=True, timeout=10)
        pid = int((out.stdout or "0").strip() or 0)
        if pid <= 0:
            return None
        return _tree_at(history, psutil.Process(pid).create_time())
    except (OSError, ValueError, subprocess.SubprocessError, psutil.Error):
        return None


def in_use() -> set[Path]:
    """Serving trees a live process still runs: each running okuro unit's tree
    by its start time (:func:`_units_in_use`), plus any process whose
    PYTHONPATH or cwd names a tree.

    Linux reads /proc; elsewhere nothing is known, so :func:`prune` keeps
    every tree it cannot prove idle beyond :data:`KEEP_LAST`."""
    base = serving_dir().resolve()
    used: set[Path] = _units_in_use(_history(current()))
    proc = Path("/proc")
    if not proc.is_dir():
        return used
    for pid_dir in proc.iterdir():
        if not pid_dir.name.isdigit():
            continue
        candidates: list[str] = []
        try:
            candidates.append(os.readlink(pid_dir / "cwd"))
        except OSError:
            pass
        try:
            env = (pid_dir / "environ").read_bytes().split(b"\0")
            for item in env:
                if item.startswith(b"PYTHONPATH="):
                    candidates.extend(item[11:].decode(errors="replace").split(os.pathsep))
        except OSError:
            pass
        for c in candidates:
            try:
                rel = Path(c).resolve().relative_to(base)
            except (ValueError, OSError):
                continue
            if rel.parts:
                used.add(base / rel.parts[0])
    return used


def prune() -> list[str]:
    """Remove serving trees nothing needs: not current, not the previous one,
    not run by a live process. Only directories under :func:`serving_dir`
    that carry a :data:`MARKER` are ever removed; a crashed prepare's temp
    dir goes after an hour. Off Linux (no /proc) nothing is removed.
    Returns the removed tree names."""
    base = serving_dir()
    if not base.is_dir():
        return []
    removed: list[str] = []
    now = time.time()
    for tmp in base.glob(".*.tmp-*"):
        if tmp.is_dir() and now - tmp.stat().st_mtime > _STALE_TMP_S:
            shutil.rmtree(tmp, ignore_errors=True)
    if not Path("/proc").is_dir():
        return removed
    cur = current()
    keep = {Path(p).resolve() for p in (cur or {}).values()
            if isinstance(p, str) and p.startswith(str(base))}
    keep |= in_use()
    trees = sorted((t for t in base.iterdir() if t.is_dir() and _marker(t)),
                   key=lambda t: t.stat().st_mtime, reverse=True)
    for t in trees[:KEEP_LAST]:
        keep.add(t.resolve())
    for t in trees:
        if t.resolve() in keep:
            continue
        shutil.rmtree(t, ignore_errors=True)
        removed.append(t.name)
    return removed


__all__ = [
    "CURRENT", "DROPIN", "EXTRA_UNITS", "KEEP_LAST", "MARKER",
    "BUILT_ASSETS", "LINKED_ASSETS",
    "checkout_path", "code_root", "code_sha", "current", "environment_for", "in_use", "place_dist",
    "point_services_at", "prepare", "prune", "serving_dir", "serving_root",
    "source_checkout", "switch", "tree_for", "units_to_point",
]
