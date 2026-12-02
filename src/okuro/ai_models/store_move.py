# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Move okuro's models with the model store as ONE transaction (3.3.0
#          model store parity with backups, U1 + U3): okuro's own bundle store
#          items AND the model folders okuro's pulls downloaded into the store
#          being left; every link and manifest path that names them follows;
#          a failure before the sources are deleted undoes everything, so
#          every model keeps working from the old place.
# index:
#   class Move / MoveFailed / MoveNotVerified
#   copy: _sha256 / _copy_file / _copy_verified / _tree / _remove (sha256 verified)
#   in_use            (engine registry rows + active broker leases, by bundle id)
#   runtimes_working  (okuro-gpu runtime job / in_flight + ComfyUI /queue: refuse all)
#   _activation_locks (held for the whole run; one held elsewhere = refused)
#   class Transaction (plan -> stage -> [config by caller] -> commit -> verify
#                      -> delete_sources -> inventory; undo on any failure;
#                      units from bundles AND from pull_records, both re-pointed)
#   _foreign_files    (a recorded folder that also holds someone else's file stays)
# AGENT_HEADER_END -->
"""Move okuro's models with the model store — one transaction.

**What moves** (:meth:`Transaction.plan`):

* *items* — :func:`bundle.root_items` of the old bundle store (bundle dirs,
  okuro's state files) into the new one;
* *units* — the folder a pull downloaded into the store being LEFT: a bundle
  in the old bundle store whose ``source.store`` names that store and whose
  ``source.store_path`` lies in it, and which okuro did not adopt (no
  ``source.adopted_from``). It lands at the same relative path in the new
  store. A pull that made no bundle (an embedding model, a component alone)
  is found by its record (:mod:`okuro.ai_models.pull_records`); its folder
  moves only when every file in it is one okuro's pulls recorded — a folder
  that also holds someone else's file stays whole, said in ``not_moved``.
  Files no okuro pull downloaded never move.

**Never**: an overwrite; a read-only (observed) folder; a unit an engine
serves or a lease holds (``not_moved`` "in use" — its bundle links keep
pointing at it, it keeps working); a picture/video model whose new place the
runtime does not read; a bundle whose relative link would dangle. A bundle
being ACTIVATED refuses the whole move (its activation writes into the old
dir) — the activation locks are held for the whole run — and so does a model
runtime that is working (a ComfyUI render reads model files through okuro's
links: :func:`runtimes_working`). A unit left "in use" is recorded on its
bundles (``source.move_left``); any later move, also a re-run to the current
store, carries it.

**Order** — each step logged so it can be undone until the sources go:

1. plan + refusals (nothing written);
2. stage: every move across disks is copied to a hidden name beside its
   target, sha256 of the source as read vs the copy read back, tree compare;
3. the caller writes the pick and re-resolves (``model_store.set_store``);
4. commit: rename into place (same disk: the source itself); re-point every
   link under okuro's bundles and okuro's ComfyUI model dirs whose target is
   a moved path, and every manifest path (``engine_args``, ``source``,
   ``qualification``) under one;
5. verify: the re-resolved root is the new one, every moved bundle loads,
   every link and manifest path that resolved before resolves;
6. delete the sources of the moves across disks;
7. inventory: the old unit rows marked missing (a rescan no longer sees
   them), the new paths registered.

A failure in 2–5 runs the log backwards: copies removed, renames reversed,
links and manifests restored, config.yaml as it was.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.ai_models.store_move")

_CHUNK = 8 * 1024 * 1024


class MoveFailed(RuntimeError):
    """The move stopped before its sources were deleted; undo follows."""


class MoveNotVerified(MoveFailed, OSError):
    """A copy did not match its source."""


@dataclass
class Move:
    """One thing that moves: an okuro item, or a unit a pull downloaded."""

    src: Path
    dst: Path
    kind: str                         # item | unit
    same_dev: bool
    staged: Optional[Path] = None
    bundles: tuple = ()               # unit: the bundle ids that use it
    rel: str = ""                     # unit: its path in the store
    store: str = ""                   # unit: the store it comes from
    olds: tuple = ()                  # src as configured and as resolved

    @property
    def name(self) -> str:
        return self.rel or self.src.name


# --- copy, verified ------------------------------------------------------------


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_file(src: Path, dst: Path, tick: Callable[[int], None] = lambda n: None) -> None:
    """Copy one file, hashing the source as it is read, then hash the copy
    back from disk: the two must agree or the copy is not verified."""
    import hashlib

    h = hashlib.sha256()
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        for chunk in iter(lambda: fi.read(_CHUNK), b""):
            h.update(chunk)
            fo.write(chunk)
            tick(len(chunk))
        fo.flush()
        os.fsync(fo.fileno())
    shutil.copystat(src, dst)
    back = _sha256(dst)
    tick(dst.stat().st_size)
    if back != h.hexdigest():
        raise MoveNotVerified(f"{dst} does not match {src}")


def _tree(root: Path) -> dict:
    """``rel -> kind`` for everything under ``root`` (links never followed)."""
    if root.is_symlink():
        return {".": ("link", os.readlink(root))}
    if root.is_file():
        return {".": ("file", root.stat().st_size)}
    out: dict = {".": ("dir",)}
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                out[rel] = ("dir",)
            elif p.is_file():
                out[rel] = ("file", p.stat().st_size)
            else:
                raise MoveNotVerified(f"{p} is not a file, folder or link")
    return out


def _copy_verified(src: Path, dst: Path, tick: Callable[[int], None] = lambda n: None) -> None:
    """Copy ``src`` (a folder, file or link) to ``dst`` — links as links,
    never followed — and check the whole tree against the source."""
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    elif src.is_file():
        _copy_file(src, dst, tick)
    else:
        dst.mkdir()
        for dirpath, dirs, files in os.walk(src, followlinks=False):
            here = dst / Path(dirpath).relative_to(src)
            for name in dirs + files:
                s, d = Path(dirpath) / name, here / name
                if s.is_symlink():
                    os.symlink(os.readlink(s), d)
                elif s.is_dir():
                    d.mkdir()
                elif s.is_file():
                    _copy_file(s, d, tick)
                else:
                    raise MoveNotVerified(f"{s} is not a file, folder or link")
        for dirpath, dirs, _files in os.walk(src, topdown=False, followlinks=False):
            for name in dirs:
                if not (Path(dirpath) / name).is_symlink():
                    shutil.copystat(Path(dirpath) / name,
                                    dst / Path(dirpath).relative_to(src) / name)
        shutil.copystat(src, dst)
    if _tree(src) != _tree(dst):
        raise MoveNotVerified(f"{dst} does not hold what {src} holds")


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif p.exists() or p.is_symlink():
        p.unlink()


def _size(p: Path) -> int:
    if p.is_symlink():
        return 0
    if p.is_file():
        return p.stat().st_size
    n = 0
    for dirpath, _dirs, files in os.walk(p, followlinks=False):
        for f in files:
            fp = os.path.join(dirpath, f)
            if not os.path.islink(fp):
                try:
                    n += os.path.getsize(fp)
                except OSError:
                    pass
    return n


def _dev(p: Path) -> Optional[int]:
    p = Path(p)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return p.stat().st_dev
    except OSError:
        return None


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# --- in use -------------------------------------------------------------------


def in_use() -> dict[str, str]:
    """``{bundle id: why}`` for every bundle a live engine serves (the engine
    registry, dead rows pruned) or an active broker lease holds."""
    out: dict[str, str] = {}
    try:
        from okuro.inference.engine_registry import EngineRegistry

        for r in EngineRegistry().list_running():
            out[str(r["model_id"])] = f"in use: served by a running engine (pid {r['pid']})"
    except Exception:  # noqa: BLE001 — no registry readable: nothing known served
        log.debug("engine registry unreadable", exc_info=True)
    try:
        from okuro.inference.broker import _default_db_path

        path = _default_db_path()
        if path.is_file():
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                rows = con.execute(
                    "SELECT model_id, gpu_index FROM leases WHERE state='active' "
                    "AND (? - heartbeat_at) <= ttl_s", (time.time(),)).fetchall()
            finally:
                con.close()
            for model_id, gpu in rows:
                out.setdefault(str(model_id), f"in use: holds a GPU lease on GPU {gpu}")
    except Exception:  # noqa: BLE001
        log.debug("lease table unreadable", exc_info=True)
    return out


def _runtime_rows() -> Optional[list]:
    """okuro-gpu's runtime status — ``GET /v1/gpu/runtimes`` over its control
    socket, what ``okuro gpu runtime list`` reads (cli/cmd_gpu.py), through the
    one control-socket client (inference.lease_client.owner_call). None when
    okuro-gpu is not running (no socket: no runtime runs). Raises when the
    socket is there and does not answer, or answers with an error."""
    from okuro.inference.gpu_service import control_socket_path
    from okuro.inference.lease_client import owner_call

    if not control_socket_path().exists():
        return None
    status, data = owner_call("GET", "/v1/gpu/runtimes", timeout=10.0)
    if status >= 400:
        raise RuntimeError(f"GET /v1/gpu/runtimes answered {status}: {data.get('error') or data}")
    rows = data.get("items", data)
    return rows if isinstance(rows, list) else []


def _comfy_queue(upstream: str) -> Optional[dict]:
    """ComfyUI's own ``GET /queue`` (never the door) — what the governor's
    ``_queue_idle`` and the GPU page read; None when unreadable or no ComfyUI."""
    from okuro.inference.gpu_governor import _http

    status, q = _http("GET", f"{str(upstream).rstrip('/')}/queue", timeout=5.0)
    return q if status == 200 and isinstance(q, dict) else None


def runtimes_working() -> Optional[str]:
    """Why one of okuro's model runtimes (ComfyUI …) is working now, or None.

    Per running runtime: its current ``job`` (the door's X-Okuro-Job key) and
    requests ``in_flight`` through its door — the counters
    ``Runtime.busy_reasons`` reads first (inference/runtimes.py) — then, for a
    ComfyUI, its own queue (``queue_running`` / ``queue_pending``), which also
    sees a render started from ComfyUI's own page. A render reads model files
    through okuro's links: while one runs, nothing may move. okuro-gpu
    present but silent = cannot tell = a reason too."""
    try:
        rows = _runtime_rows()
    except Exception as exc:  # noqa: BLE001
        return f"okuro cannot tell whether its model runtimes are working (okuro-gpu: {exc})"
    for r in rows or []:
        if r.get("state") != "running":
            continue
        name = r.get("name") or "a model runtime"
        if r.get("job"):
            return f"{name} is working on {r['job']}"
        if int(r.get("in_flight") or 0) > 0:
            return f"{name} has {r['in_flight']} request(s) in flight"
        q = _comfy_queue(r["upstream"]) if r.get("upstream") else None
        if q and (q.get("queue_running") or q.get("queue_pending")):
            return f"{name} is rendering (its ComfyUI queue is not empty)"
    return None


@contextlib.contextmanager
def _activation_locks(bundle_dirs: list[Path]):
    """Hold every bundle's activation lock for the whole move (no activation
    starts mid-move). Yields the ids whose lock someone else holds.

    The SAME lock activation takes (inference.activation._activation_lock), so
    there is one lock implementation and one platform guard to keep."""
    from okuro.inference.activation import _activation_lock

    busy: list[str] = []
    with contextlib.ExitStack() as stack:
        for d in bundle_dirs:
            if not stack.enter_context(_activation_lock(d)):
                busy.append(d.name)
        yield busy


# --- links and manifests ---------------------------------------------------------


def _rewrite(obj, moves: list[tuple[str, str]]):
    if isinstance(obj, dict):
        return {k: _rewrite(v, moves) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rewrite(v, moves) for v in obj]
    if isinstance(obj, str):
        for old, new in moves:
            if _under(obj, old):
                return new + obj[len(old):]
    return obj


def _path_strings(obj, at: str = "") -> dict[str, str]:
    """``{json position: string}`` for every absolute path string."""
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_path_strings(v, f"{at}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(_path_strings(v, f"{at}[{i}]"))
    elif isinstance(obj, str) and obj.startswith(os.sep):
        out[at] = obj
    return out


def _target(link: str) -> str:
    t = os.readlink(link)
    return t if os.path.isabs(t) else os.path.normpath(os.path.join(os.path.dirname(link), t))


def _links_under(roots: list[Path]) -> list[str]:
    out: list[str] = []
    for r in roots:
        if not r.is_dir():
            continue
        for dirpath, dirs, files in os.walk(r, followlinks=False):
            for n in dirs + files:
                p = os.path.join(dirpath, n)
                if os.path.islink(p):
                    out.append(p)
    return out


def _comfy_model_dirs() -> list[Path]:
    """okuro's ComfyUI model dirs: the home's, and every revision home's."""
    out: list[Path] = []
    try:
        from okuro.inference import comfy_install

        out.append(comfy_install.model_root())
    except Exception:  # noqa: BLE001
        log.debug("no ComfyUI home", exc_info=True)
    try:
        from okuro.inference.comfy_install import model_root
        from okuro.inference.comfy_revisions import list_revisions

        out += [model_root(Path(r["home"])) for r in list_revisions() if r.get("home")]
    except Exception:  # noqa: BLE001
        log.debug("no ComfyUI revisions", exc_info=True)
    seen, uniq = set(), []
    for p in out:
        k = os.path.realpath(p)
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


# --- the transaction ---------------------------------------------------------------


@dataclass
class Transaction:
    old_root: Path
    new_root: Path
    old_store: object = None          # store_scan.ModelStore being left (or None)
    new_store: object = None          # store_scan.ModelStore picked
    moves: list = field(default_factory=list)
    not_moved: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    total_bytes: int = 0
    _undo: list = field(default_factory=list)
    _links_before: dict = field(default_factory=dict)
    _paths_before: dict = field(default_factory=dict)
    _done_bytes: int = 0
    _progress: Optional[Callable[[int, int], None]] = None

    # -- 1. plan ---------------------------------------------------------------

    def same_root(self) -> bool:
        return os.path.realpath(self.old_root) == os.path.realpath(self.new_root)

    def plan(self) -> None:
        """What moves, what stays and why. Writes nothing. With the bundle
        store already in place (a re-run to the current store), only the
        LEFTOVERS move: units an earlier move left behind (``move_left``)."""
        from .bundle import load_bundle, root_items

        items = [] if self.same_root() else root_items(self.old_root)
        for item in items:
            dst = self.new_root / item.name
            why = None
            if dst.exists() or dst.is_symlink():
                why = "already at the new place — never overwritten"
            else:
                why = _escaping_link(item)
            if why:
                self.not_moved.append({"name": item.name, "why": why})
                continue
            self.moves.append(Move(item, dst, "item",
                                   _dev(item) == _dev(self.new_root),
                                   olds=(str(item), os.path.realpath(item))))
        dirs = ([m.src for m in self.moves if m.kind == "item"] if not self.same_root()
                else [d for d in root_items(self.old_root) if d.is_dir()])
        self.moves += self._plan_units([load_bundle(d) for d in dirs
                                        if (d / "bundle.json").is_file()])
        for m in self.moves:
            if not m.same_dev:
                self.total_bytes += 2 * _size(m.src)       # copy + read back
        self._snapshot()

    def _plan_units(self, bundles: list) -> list[Move]:
        """The folders okuro's pulls downloaded that follow the pick: every
        unit in the store being left, and every unit an earlier move left
        behind (``source.move_left``, in use then) wherever it is."""
        old, new = self.old_store, self.new_store
        if new is None:
            return []
        from .store_scan import configured_stores

        stores = {s.name: s for s in configured_stores()}
        if old is not None:
            stores.setdefault(old.name, old)
        busy = in_use()
        try:
            from .placement import search_dir_of, search_dirs

            dirs = search_dirs()
        except Exception:  # noqa: BLE001 — no runtime readable: no runtime rule
            dirs, search_dir_of = [], None
        try:
            from .observe import observe_root_of
        except Exception:  # noqa: BLE001
            observe_root_of = None
        units: dict[str, tuple[str, list[str]]] = {}

        def _in_store(sp, from_name) -> Optional[str]:
            """``sp`` normalized when it is a folder inside the store it names."""
            frm = stores.get(from_name)
            if frm is None or not sp:
                return None
            root = os.path.normpath(str(frm.path))
            sp = os.path.normpath(str(sp))
            if sp == root or not _under(sp, root) or not os.path.exists(sp):
                return None
            return sp

        for b in bundles:
            src = (b.source or {}) if b is not None else {}
            sp, from_name = src.get("store_path"), src.get("store")
            if b is None or not sp or src.get("adopted_from") or from_name == new.name:
                continue
            if not (old is not None and from_name == old.name) and not src.get("move_left"):
                continue
            sp = _in_store(sp, from_name)
            if sp is None:
                continue
            units.setdefault(sp, (from_name, []))[1].append(b.id)
        # the folders okuro's pulls downloaded that no bundle names (an
        # embedding model, a component alone…): the pull records (pull_records)
        recorded: dict[str, set] = {}
        if old is not None and old.name != new.name:
            from .pull_records import folders

            for sp, row in folders().items():
                sp = _in_store(sp, row.get("store")) if row.get("store") == old.name else None
                if sp is None:
                    continue
                # a bundle's folder with a record is checked the same way: a
                # file no pull of okuro's downloaded keeps the folder where it is
                recorded[sp] = row["files"]
                if sp not in units:
                    units[sp] = (old.name, [])
        out: list[Move] = []
        for sp, (from_name, ids) in sorted(units.items()):
            frm = stores[from_name]
            rel = os.path.relpath(sp, os.path.normpath(str(frm.path)))
            src, dst = Path(sp), Path(new.path) / rel
            why = next((busy[i] for i in ids if i in busy), None)
            if why is None and sp in recorded:
                why = _foreign_files(src, recorded[sp])
            if why is None and (dst.exists() or dst.is_symlink()):
                why = "already at the new place — never overwritten"
            if why is None and observe_root_of is not None and observe_root_of(sp):
                why = f"{observe_root_of(sp)} is a folder okuro only reads"
            if why is None:
                why = _escaping_link(src)
            if why is None and search_dir_of is not None and dirs \
                    and search_dir_of(sp, None, dirs) is not None \
                    and search_dir_of(str(dst), None, dirs) is None:
                why = (f"the picture & video tool reads it only from {frm.path} — "
                       f"{new.path} has no folder it reads for it")
            if why:
                self.not_moved.append({"name": rel, "why": why, "bundles": ids,
                                       "store": from_name})
                continue
            out.append(Move(src, dst, "unit", _dev(src) == _dev(dst.parent),
                            bundles=tuple(ids), rel=rel, store=from_name,
                            olds=(sp, os.path.realpath(sp))))
        return out

    def _sweep_roots(self) -> list[Path]:
        return [self.old_root, self.new_root, *_comfy_model_dirs()]

    def _snapshot(self) -> None:
        """What resolves BEFORE the move — verify demands it still does."""
        for link in _links_under(self._sweep_roots()):
            self._links_before[link] = os.path.exists(link)
        for m in self.moves:
            man = m.src / "bundle.json"
            if m.kind == "item" and man.is_file():
                try:
                    data = json.loads(man.read_text())
                except (OSError, ValueError):
                    continue
                self._paths_before[m.name] = {
                    at: s for at, s in _path_strings(data).items() if os.path.exists(s)}

    def mapping(self) -> list[tuple[str, str]]:
        pairs = {(o, str(m.dst)) for m in self.moves for o in m.olds}
        return sorted(pairs, key=lambda p: -len(p[0]))

    # -- 2. stage ----------------------------------------------------------------

    def _tick(self, n: int) -> None:
        self._done_bytes += n
        if self._progress is not None:
            self._progress(self._done_bytes, self.total_bytes)

    def _mkdirs(self, d: Path) -> None:
        missing = []
        p = d
        while not p.exists():
            missing.append(p)
            p = p.parent
        for p in reversed(missing):
            p.mkdir()
            self._undo.append(("rmdir", p))

    def stage(self, on_progress: Optional[Callable[[int, int], None]] = None) -> None:
        """Copy every move across disks to a hidden name beside its target."""
        self._progress = on_progress
        for m in self.moves:
            if m.same_dev:
                continue
            self._mkdirs(m.dst.parent)
            m.staged = m.dst.parent / f".{m.dst.name}.moving-{os.getpid()}"
            self._undo.append(("remove", m.staged))
            try:
                _copy_verified(m.src, m.staged, self._tick)
            except MoveNotVerified as exc:
                raise MoveNotVerified(f"copy not verified, nothing moved: {exc}") from exc
            except OSError as exc:
                raise MoveFailed(f"copy of {m.name} failed, nothing moved: {exc}") from exc

    def log_write(self, path: Path, before: Optional[str]) -> None:
        """Record a file the caller rewrote (config.yaml), for undo."""
        self._undo.append(("write", path, before))

    def log_dir(self, d: Path) -> None:
        self._mkdirs(d)

    # -- 4. commit ---------------------------------------------------------------

    def commit(self) -> None:
        for m in self.moves:
            if m.dst.exists() or m.dst.is_symlink():
                raise MoveFailed(f"{m.dst} appeared during the move — never overwritten")
            self._mkdirs(m.dst.parent)
            if m.same_dev:
                os.rename(m.src, m.dst)
                self._undo.append(("rename", m.src, m.dst))
            else:
                os.rename(m.staged, m.dst)
                self._undo = [u for u in self._undo if u != ("remove", m.staged)]
                self._undo.append(("remove", m.dst))
        moves = self.mapping()
        for link in _links_under(self._sweep_roots()):
            t = _target(link)
            for old, new in moves:
                if _under(t, old):
                    self._relink(link, new + t[len(old):])
                    break
        from .bundle import root_items

        seen: set = set()
        for d in root_items(self.new_root) + root_items(self.old_root):
            if (d / "bundle.json").is_file() and os.path.realpath(d) not in seen:
                seen.add(os.path.realpath(d))
                self._repoint(d / "bundle.json", moves)
        self._repoint_pulls(moves)
        self._mark_left()

    def _repoint_pulls(self, moves: list[tuple[str, str]]) -> None:
        """Every pull record (pull_records) whose folder moved names the new
        place and the store it is in now."""
        from .pull_records import load

        for path, data in load():
            new = _rewrite(data, moves)
            sp = str(new.get("store_path") or "")
            if (self.new_store is not None and new.get("store") != self.new_store.name
                    and _under(sp, os.path.normpath(str(self.new_store.path)))):
                new["store"] = self.new_store.name              # its files followed
            if new == data:
                continue
            text = path.read_text()
            tmp = path.with_name(f".{path.name}.moving")
            tmp.write_text(json.dumps(new, indent=2))
            os.replace(tmp, path)
            self._undo.append(("write", path, text))

    def _mark_left(self) -> None:
        """A unit left "in use" is recorded on its bundles (``source.move_left``)
        so a later move — also a re-run to the current store — carries it."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for n in self.not_moved:
            if not str(n.get("why", "")).startswith("in use") or not n.get("bundles"):
                continue
            for bid in n["bundles"]:
                d = self.new_root / bid
                if not (d / "bundle.json").is_file():
                    d = self.old_root / bid
                man = d / "bundle.json"
                if not man.is_file():
                    continue
                text = man.read_text()
                data = json.loads(text)
                data.setdefault("source", {})["move_left"] = {
                    "store": n.get("store") or (self.old_store.name if self.old_store else None),
                    "to": self.new_store.name, "why": n["why"], "at": now}
                tmp = man.with_name(".bundle.json.moving")
                tmp.write_text(json.dumps(data, indent=2))
                os.replace(tmp, man)
                self._undo.append(("write", man, text))

    def _relink(self, link: str, target: str) -> None:
        before = os.readlink(link)
        tmp = os.path.join(os.path.dirname(link), f".{os.path.basename(link)}.moving")
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(target, tmp)
        os.replace(tmp, link)
        self._undo.append(("link", link, before))

    def _repoint(self, manifest: Path, moves: list[tuple[str, str]]) -> None:
        text = manifest.read_text()
        data = json.loads(text)
        new = _rewrite(data, moves)
        src = new.get("source") if isinstance(new.get("source"), dict) else None
        if (src and self.new_store is not None and src.get("store") != self.new_store.name
                and src.get("store_path") and not src.get("adopted_from")
                and _under(str(src.get("store_path")), os.path.normpath(str(self.new_store.path)))):
            src["store"] = self.new_store.name             # its files followed
            src.pop("move_left", None)
        if new == data:
            return
        tmp = manifest.with_name(".bundle.json.moving")
        tmp.write_text(json.dumps(new, indent=2))
        os.replace(tmp, manifest)
        self._undo.append(("write", manifest, text))

    # -- 5. verify ---------------------------------------------------------------

    def verify(self, resolved_root: Path) -> None:
        from .bundle import load_bundle

        if os.path.realpath(resolved_root) != os.path.realpath(self.new_root):
            raise MoveFailed(f"okuro's models resolve to {resolved_root}, not "
                             f"{self.new_root} — nothing moved")
        moves = self.mapping()
        for link, ok in self._links_before.items():
            now = link
            for old, new in moves:
                if _under(link, old):
                    now = new + link[len(old):]
                    break
            if ok and not os.path.exists(now):
                raise MoveFailed(f"{now} no longer resolves after the move")
        for m in self.moves:
            if m.kind != "item" or not (m.dst / "bundle.json").is_file():
                continue
            b = load_bundle(m.dst)
            if b is None:
                raise MoveFailed(f"{m.dst} does not load as a bundle after the move")
            now = _path_strings(json.loads((m.dst / "bundle.json").read_text()))
            for at in self._paths_before.get(m.name, {}):
                if at in now and not os.path.exists(now[at]):
                    raise MoveFailed(f"{m.name}: {at[1:]} names {now[at]}, which is not there")

    # -- undo ----------------------------------------------------------------------

    def undo(self) -> list[str]:
        """Run the log backwards. Returns what could not be undone."""
        left: list[str] = []
        for op in reversed(self._undo):
            try:
                if op[0] == "rename":
                    os.rename(op[2], op[1])
                elif op[0] == "remove":
                    _remove(Path(op[1]))
                elif op[0] == "link":
                    tmp = os.path.join(os.path.dirname(op[1]), f".{os.path.basename(op[1])}.undo")
                    if os.path.lexists(tmp):
                        os.unlink(tmp)
                    os.symlink(op[2], tmp)
                    os.replace(tmp, op[1])
                elif op[0] == "write":
                    if op[2] is None:
                        Path(op[1]).unlink(missing_ok=True)
                    else:
                        tmp = Path(op[1]).with_name(Path(op[1]).name + ".undo")
                        tmp.write_text(op[2])
                        os.replace(tmp, op[1])
                elif op[0] == "rmdir":
                    if Path(op[1]).is_dir() and not any(Path(op[1]).iterdir()):
                        Path(op[1]).rmdir()
            except OSError as exc:
                left.append(f"{op[0]} {op[1]}: {exc}")
        self._undo = []
        return left

    # -- 6. delete / 7. inventory -------------------------------------------------------

    def inventory(self) -> None:
        """Old unit rows missing, new paths registered. Never undone: a
        failure is a warning (the next store scan catches up)."""
        units = [m for m in self.moves if m.kind == "unit"]
        if not units:
            return
        from .acquire import Destination, register_unit

        for m in units:
            try:
                _mark_gone(m.store, m.rel)
                register_unit(Destination(
                    store=self.new_store.name, store_path=Path(self.new_store.path),
                    tier=self.new_store.tier, bucket=os.path.dirname(m.rel),
                    leaf=os.path.basename(m.rel), rel_path=m.rel, path=m.dst))
            except Exception as exc:  # noqa: BLE001
                self.warnings.append(f"{m.rel}: the inventory did not follow ({exc}); "
                                     f"the next store scan does")

    def delete_sources(self) -> None:
        for m in self.moves:
            if m.same_dev:
                continue
            try:
                _remove(m.src)
            except OSError as exc:
                self.warnings.append(f"{m.name}: copied and verified, but the old copy "
                                     f"could not be removed: {exc}")
        self._undo = []


def _escaping_link(item: Path) -> Optional[str]:
    """Why ``item`` cannot move: a RELATIVE link inside it points out of it."""
    if not item.is_dir() or item.is_symlink():
        return None
    top = os.path.realpath(item)
    for dirpath, dirs, files in os.walk(item, followlinks=False):
        for name in dirs + files:
            p = os.path.join(dirpath, name)
            if os.path.islink(p) and not os.path.isabs(os.readlink(p)):
                t = os.path.normpath(os.path.join(dirpath, os.readlink(p)))
                if not _under(t, top):
                    return (f"its link {os.path.relpath(p, item)} points out of it by a "
                            f"relative path and would break")
    return None


#: what a Hugging Face download keeps inside the folder it downloads into
_HUB_BOOKKEEPING = ".cache"


def _foreign_files(folder: Path, recorded) -> Optional[str]:
    """Why a folder okuro's pulls recorded cannot move: it also holds files
    no pull of okuro's downloaded (they are someone else's, and stay — so
    the folder stays whole). None when every file is a recorded one."""
    mine = {str(f).strip("/") for f in recorded}
    for dirpath, dirs, files in os.walk(folder, followlinks=False):
        rel_dir = os.path.relpath(dirpath, folder)
        if rel_dir == ".":
            dirs[:] = [d for d in dirs if d != _HUB_BOOKKEEPING]
        for name in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            rel = os.path.normpath(os.path.join(rel_dir, name))
            if rel not in mine:
                return (f"its folder also holds {rel}, which okuro did not download — "
                        f"the folder stays whole where it is")
    return None


def _mark_gone(store_name: str, rel_path: str) -> int:
    """Rows at / below the old path that a scoped rescan no longer sees."""
    from okuro.db import get_db

    from .store_scan import resolve_store, scan_path

    store = resolve_store(store_name)
    if store is None:
        return 0
    seen = {u.unit_id for u in scan_path(store, rel_path).units}
    db = get_db()
    rel = rel_path.strip("/")
    n = 0
    for r in db.fetchall(
            "SELECT unit_id FROM model_units WHERE store = ? AND status != 'missing' "
            "AND (rel_path = ? OR rel_path LIKE ?)", (store_name, rel, rel + "/%")):
        if r["unit_id"] not in seen:
            db.execute("UPDATE model_units SET status = 'missing', note = ?, "
                       "last_seen = datetime('now') WHERE unit_id = ?",
                       ("moved with the model store", r["unit_id"]))
            n += 1
    return n


__all__ = ["Move", "MoveFailed", "MoveNotVerified", "Transaction", "in_use"]
