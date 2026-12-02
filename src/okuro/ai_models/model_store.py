# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE model-store resolver (Onboarding v2 M3): where NEW model pulls
#          land. One answer for every pull surface (acquire.pick_store), the
#          CLI (`okuro models store`), the onboarding step and the Settings
#          picker — the backup-location pattern (backup.dir) for models.
#          okuro's own models (the bundle store) follow the pick; with
#          move=True they go along, and so do the model folders okuro's pulls
#          downloaded into the store being left (store_move, one transaction).
# index:
#   CONVENTION_KEY / ENV_KEY
#   def chosen_name / def chosen_store  (the owner's choice, or None)
#   def resolve          (-> (ModelStore | None, why) — the one rule)
#   def check_path       (can a folder hold models? never creates anything)
#   def suggestions      (one new-store folder per volume that holds no store yet)
#   def leftovers        (model folders an earlier move left behind, in use then)
#   def bundles_location (okuro's own models: where, why, pinned, items, leftovers)
#   def location         (current + candidates + suggestions, with free space)
#   def would_move / def preflight  (the API's job choice; refusals before any write)
#   def set_store        (write the choice to config.yaml; a new folder is declared;
#                         move=True runs store_move.Transaction)
# AGENT_HEADER_END -->
"""Where new models land.

**The rule** (``resolve``): a store named by the caller wins; then the
owner's choice (``conventions.ai_models.pull_store`` in config.yaml, or
``$OKURO_PULL_STORE``); then the first HOT declared store; then the first
declared store. The choice names a declared WRITABLE store
(``store_scan.configured_stores``) — an observe root is never a destination.

**Set** (``set_store``) writes config.yaml the way ``okuro backup dir`` writes
``backup.dir`` (``system.backup.set_backup_dir``): read, change one key, write
atomically. A folder that is not yet a declared store is declared one
(``tier: hot``) under a name derived from its path.

**okuro's own models follow the pick** (``bundle.resolve_bundles_root``):
the bundle store lives in ``<chosen store>/okuro/bundles`` unless
``$OKURO_BUNDLES_ROOT`` or ``ai_models.bundles_root`` pins it. With ``move``,
:mod:`okuro.ai_models.store_move` carries the items okuro wrote there AND the
model folders its pulls downloaded into the store being left, as one
transaction — the backup move's rules and more: only okuro's items and
downloads (a bundle's ``source.store_path``, or a pull's record in
:mod:`okuro.ai_models.pull_records` when no bundle names it), never an overwrite, copies sha256-verified before config.yaml is
written, the resolver re-read and agreeing, links and manifest paths
following, a failure undoing all of it, a read-only (observed) folder and a
model in use never moved. Files okuro did not download stay.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.ai_models.model_store")

CONVENTION_KEY = "ai_models.pull_store"
ENV_KEY = "OKURO_PULL_STORE"


def chosen_name() -> Optional[str]:
    """The store the owner chose for new pulls, or None (no choice made)."""
    env = os.environ.get(ENV_KEY, "").strip()
    if env:
        return env
    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention(CONVENTION_KEY, None)
    except Exception:  # noqa: BLE001 — unreadable config = no choice
        raw = None
    return str(raw).strip() if raw else None


def chosen_store():
    """The declared WRITABLE store the owner chose, or None (no choice, or
    the chosen name is not declared any more). Never the first-hot fallback."""
    name = chosen_name()
    if not name:
        return None
    from .store_scan import configured_stores

    return next((s for s in configured_stores() if s.name == name), None)


def resolve(store: Optional[str] = None):
    """``(ModelStore, why)`` new pulls land in, or ``(None, reason)``."""
    from .store_scan import FEATURE_OFF_REASON, configured_stores

    stores = configured_stores()
    if not stores:
        return None, FEATURE_OFF_REASON
    if store:
        for s in stores:
            if s.name == store:
                return s, f"store named on the command line: {s.name}"
        try:
            from .observe import observe_names

            if store in observe_names():
                return None, (f"{store} is a read-only store (okuro observes it); "
                              f"a pull never lands there")
        except Exception:  # noqa: BLE001
            pass
        return None, (f"unknown store: {store} — declared stores are "
                      f"{', '.join(s.name for s in stores)}")
    name = chosen_name()
    note = ""
    if name:
        for s in stores:
            if s.name == name:
                return s, f"the model store you chose ({s.name})"
        note = f"your chosen store {name} is not declared any more; "
    hot = [s for s in stores if s.tier == "hot"]
    if hot:
        return hot[0], f"{note}the first hot store ({hot[0].name}); none chosen"
    return stores[0], (f"{note}no hot store is declared, so the first declared store "
                       f"({stores[0].name}) is the destination")


def _runtime_dirs_under(path: Path) -> int:
    """How many folders the graph runtime reads lie in ``path`` (W8: a pull
    for it lands in one of them)."""
    try:
        from .placement import dirs_for, search_dirs

        return len({d.path for d in dirs_for(None, search_dirs(), inside=path)})
    except Exception:  # noqa: BLE001 — no runtime readable: 0, said
        return 0


def check_path(path) -> dict:
    """Can ``path`` hold new models? Never creates or writes anything."""
    p = Path(str(path or "")).expanduser()
    out: dict = {"path": str(p), "exists": p.is_dir(), "writable": False,
                 "free_bytes": None, "total_bytes": None, "runtime_dirs": 0,
                 "error": None}
    if not str(path or "").strip() or not p.is_absolute():
        out["error"] = "path must be absolute"
        return out
    probe = p
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        out["error"] = f"{probe} is not a directory"
        return out
    try:
        from .observe import observe_root_of

        ro = observe_root_of(str(p))
    except Exception:  # noqa: BLE001
        ro = None
    if ro:
        out["error"] = f"{p} is inside {ro}, a folder okuro only reads — models never land there"
        return out
    usage = shutil.disk_usage(probe)
    out.update(writable=os.access(probe, os.W_OK | os.X_OK), free_bytes=usage.free,
               total_bytes=usage.total, runtime_dirs=_runtime_dirs_under(p))
    if not out["writable"]:
        out["error"] = f"{probe} is not writable"
    return out


def _store_row(s, in_use: bool) -> dict:
    d = s.to_dict()
    chk = check_path(s.path)
    return {"name": s.name, "path": str(s.path), "tier": s.tier, "exists": d["exists"],
            "free_bytes": chk["free_bytes"], "total_bytes": chk["total_bytes"],
            "used_pct": d["used_pct"], "runtime_dirs": chk["runtime_dirs"],
            "in_use": in_use}


def _dev(p: Path) -> Optional[int]:
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return p.stat().st_dev
    except OSError:
        return None


def suggestions(stores=None) -> list[dict]:
    """One folder per writable local volume that holds no model store yet —
    ``<mount>/okuro-models`` (``~/okuro-models`` on the home volume) — most
    free space first; the backup picker's per-volume rule. Nothing created."""
    import psutil

    from okuro.system.backup import _SKIP_FSTYPES

    from .store_scan import configured_stores

    stores = configured_stores() if stores is None else stores
    taken = {_dev(Path(s.path)) for s in stores}
    home_dev = _dev(Path.home())
    out: list[dict] = []
    for part in psutil.disk_partitions(all=False):
        mp = Path(part.mountpoint)
        if part.fstype in _SKIP_FSTYPES or str(mp).startswith(("/boot", "/snap", "/System")):
            continue
        dev = _dev(mp)
        if dev is None or dev in taken:
            continue
        taken.add(dev)
        path = (Path.home() if dev == home_dev else mp) / "okuro-models"
        chk = check_path(str(path))
        if not chk["error"]:
            out.append({**chk, "mountpoint": str(mp), "home_volume": dev == home_dev})
    out.sort(key=lambda c: c["free_bytes"] or 0, reverse=True)
    return out


def _pinned(source: str, root: Path) -> Optional[str]:
    """What holds okuro's bundle store in place regardless of the pick."""
    from .bundle import CONVENTION_KEY, ENV_KEY

    if source == "env":
        return f"{ENV_KEY}={root}"
    if source == "config":
        return f"{CONVENTION_KEY}: {root} in config.yaml"
    return None


def leftovers(root: Optional[Path] = None, store: Optional[str] = None) -> list[dict]:
    """Model folders an earlier move left behind (they were in use): bundles in
    okuro's bundle store whose ``source.move_left`` is set and whose files are
    still in another store than ``store`` (default: the chosen one). A move
    to the current store (``set_store(<current>, move=True)``) carries them."""
    from .bundle import load_bundle, resolve_bundles_root, root_items

    root = Path(root) if root is not None else resolve_bundles_root()[0]
    if store is None:
        cur = chosen_store()
        store = cur.name if cur is not None else None
    out: dict[str, dict] = {}
    for d in root_items(root):
        if not (d / "bundle.json").is_file():
            continue
        b = load_bundle(d)
        src = (b.source or {}) if b is not None else {}
        left, sp = src.get("move_left"), src.get("store_path")
        if not left or not sp or src.get("adopted_from") or src.get("store") == store \
                or not os.path.exists(sp):
            continue
        row = out.setdefault(sp, {"path": sp, "store": src.get("store"), "bundles": [],
                                  "why": left.get("why")})
        row["bundles"].append(b.id)
    return sorted(out.values(), key=lambda r: r["path"])


def bundles_location() -> dict:
    """okuro's own models (the bundle store): where, why, what holds them
    there, how many okuro items a move would carry, and the model folders an
    earlier move left behind (``leftovers``)."""
    from .bundle import resolve_bundles_root, root_items

    root, source, why = resolve_bundles_root()
    pinned = _pinned(source, root)
    return {"root": str(root), "source": source, "why": why,
            "follows_store": source == "store", "pinned": pinned,
            "items": len(root_items(root)),
            "leftovers": [] if pinned else leftovers(root)}


def location() -> dict:
    """Where new models land now, and every declared store it could be."""
    from .store_scan import configured_stores

    current, why = resolve()
    stores = configured_stores()
    return {"configured": bool(stores),
            "chosen": bool(chosen_name()) and current is not None
            and current.name == chosen_name(),
            "why": why,
            "current": (_store_row(current, True) if current is not None else None),
            "candidates": [_store_row(s, current is not None and s.name == current.name)
                           for s in stores],
            "suggestions": suggestions(stores),
            "bundles": bundles_location()}


def _name_for(path: Path, taken: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", path.name.lower()).strip("-") or "models"
    name, i = base, 2
    while name in taken:
        name, i = f"{base}-{i}", i + 1
    return name


# --- the move: okuro's models follow the pick (store_move.Transaction) -------


def _overlaps(a: Path, b: Path) -> bool:
    """One of the two folders lies inside the other (not equal)."""
    ra, rb = os.path.realpath(a), os.path.realpath(b)
    return ra != rb and (ra.startswith(rb + os.sep) or rb.startswith(ra + os.sep))


def _resolve_pick(target: str, stores: list):
    """``(declared store | None, store to declare | None)`` for ``target`` (a
    declared store's name, or an absolute folder). Raises ValueError."""
    raw = str(target or "").strip()
    pick = next((s for s in stores if s.name == raw), None)
    if pick is not None:
        return pick, None
    chk = check_path(raw)
    if chk["error"]:
        raise ValueError(f"cannot use {chk['path']} for models: {chk['error']}")
    p = os.path.normpath(chk["path"])
    for s in stores:
        sp = os.path.normpath(str(s.path))
        if p == sp:
            return s, None
        if p.startswith(sp + os.sep) or sp.startswith(p + os.sep):
            raise ValueError(f"{p} overlaps the {s.name} store ({sp}) — pick that store, "
                             f"or a folder outside it")
    return None, {"name": _name_for(Path(p), {s.name for s in stores}), "path": p,
                  "tier": "hot"}


def _write_pick(pick, added) -> tuple[Path, Optional[str]]:
    """Write the pick to config.yaml (atomic); ``(path, text before)``."""
    import yaml

    from okuro.db import engine
    from okuro.yu.conventions import reload_conventions

    cfg_path = (Path(engine.CONFIG_PATH) if engine.CONFIG_PATH is not None
                else engine.config_path())
    before = cfg_path.read_text() if cfg_path.exists() else None
    data: dict = (yaml.safe_load(before) or {}) if before is not None else {}
    ai = data.setdefault("conventions", {}).setdefault("ai_models", {})
    if added is not None:
        Path(added["path"]).mkdir(parents=True, exist_ok=True)
        ai["model_stores"] = list(ai.get("model_stores") or []) + [added]
    ai["pull_store"] = added["name"] if added is not None else pick.name
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_name(cfg_path.name + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False))
    os.replace(tmp, cfg_path)
    reload_conventions()
    return cfg_path, before


def would_move(target: str) -> bool:
    """Would ``set_store(target, move=True)`` carry anything? (okuro has
    items, nothing pins its bundle store, and the pick changes where they
    live — or an earlier move left model folders behind.) The API runs such
    a set as a background job. okuro's items include the folders its pulls
    downloaded into the store being left with no bundle (pull_records)."""
    from .bundle import bundles_root_in, resolve_bundles_root, root_items
    from .pull_records import to_carry
    from .store_scan import configured_stores

    root, source, _ = resolve_bundles_root()
    if _pinned(source, root):
        return False
    previous = resolve()[0]
    if not root_items(root) and not to_carry(previous.name if previous else None):
        return False
    try:
        pick, added = _resolve_pick(target, configured_stores())
    except ValueError:
        return False
    new_root = bundles_root_in(added["path"] if added is not None else pick.path)
    name = added["name"] if added is not None else pick.name
    return (os.path.realpath(new_root) != os.path.realpath(root)
            or bool(leftovers(root, name)))


def preflight(target: str) -> Optional[str]:
    """Why ``set_store(target, move=True)`` cannot run now, or None. Writes
    nothing on disk except activation lock files okuro's activation makes too."""
    from .bundle import bundles_root_in, resolve_bundles_root, root_items
    from .store_move import _activation_locks
    from .store_scan import configured_stores

    try:
        pick, added = _resolve_pick(target, configured_stores())
    except ValueError as exc:
        return str(exc)
    root, source, _ = resolve_bundles_root()
    new_root = bundles_root_in(added["path"] if added is not None else pick.path)
    if not _pinned(source, root) and _overlaps(root, new_root):
        return (f"okuro's models in {root} cannot move to {new_root}: one folder lies "
                f"inside the other")
    with _activation_locks([p for p in root_items(root) if p.is_dir()]) as busy:
        if busy:
            return f"{', '.join(busy)} is being activated — try again when it is done"
    from .store_move import runtimes_working

    working = runtimes_working()
    if working:
        return f"{working} — a running model must not move; try again when it is done"
    return None


def _result(*, now, why, previous, added, root, root_why, source, old_root, txn=None,
            ok=True, error=None) -> dict:
    from .bundle import root_items

    same = os.path.realpath(root) == os.path.realpath(old_root)
    units = [m for m in (txn.moves if txn is not None and ok else []) if m.kind == "unit"]
    return {"ok": ok, "error": error,
            "store": now.name if now else None, "path": str(now.path) if now else None,
            "why": why, "previous": previous.name if previous else None,
            "declared": added if ok else None, "env_override": os.environ.get(ENV_KEY) or None,
            "bundles_root": str(root), "bundles_why": root_why,
            "previous_bundles_root": str(old_root),
            "bundles_pinned": _pinned(source, root),
            "moved": [m.name for m in txn.moves if m.kind == "item"]
            if txn is not None and ok else [],
            "moved_files": [{"rel": m.rel, "from": str(m.src), "to": str(m.dst),
                             "bundles": list(m.bundles)} for m in units],
            "not_moved": list(txn.not_moved) if txn is not None else [],
            "warnings": list(txn.warnings) if txn is not None else [],
            "left_behind": [] if same else [p.name for p in root_items(old_root)]}


def set_store(target: str, *, move: bool = False,
              on_progress: Optional[Callable[[int, int], None]] = None) -> dict:
    """Make ``target`` (a declared store's name, or an absolute folder) the
    store new pulls land in: writes config.yaml. okuro's own models (the
    bundle store, ``bundle.resolve_bundles_root``) follow the pick unless
    something pins them.

    With ``move``: ONE transaction (``store_move.Transaction``) carries
    okuro's items and the model folders its pulls downloaded into the store
    being left; copies are verified BEFORE config.yaml is written, the
    resolver is re-read after the write and must agree, links and manifest
    paths follow, and any failure before the sources are deleted undoes all
    of it (config included) — every model keeps working from the old place.
    ``on_progress(done, total)`` counts bytes copied + read back.

    Planned from config.yaml as it is on disk NOW: another process (the CLI,
    a ``model_store_move`` job) may have moved the store since this process
    last read it, and a plan from that remembered view would carry nothing
    and orphan what the last move put in place."""
    from okuro.yu.conventions import reload_conventions

    from .bundle import bundles_root_in, resolve_bundles_root
    from .store_scan import ModelStore, configured_stores

    reload_conventions()
    stores = configured_stores()
    previous, _ = resolve()
    old_root, old_source, _ = resolve_bundles_root()
    pick, added = _resolve_pick(target, stores)
    pinned = _pinned(old_source, old_root)
    new_store = pick or ModelStore(added["name"], Path(added["path"]), added["tier"])
    new_root = bundles_root_in(new_store.path)
    if move and not pinned and _overlaps(old_root, new_root):
        raise ValueError(
            f"okuro's models in {old_root} cannot move to {new_root}: one folder lies "
            f"inside the other — pick a store outside {old_root}")
    if move and not pinned and (os.path.realpath(old_root) != os.path.realpath(new_root)
                                or leftovers(old_root, new_store.name)):
        return _set_and_move(new_store, pick, added, previous, old_root, new_root, on_progress)

    _write_pick(pick, added)
    now, why = resolve()
    picked = now is not None and now.name == new_store.name     # no env override
    # okuro's models follow the pick: its okuro folder is made now, so the
    # resolver answers the new place from here on (the backup move's
    # new.mkdir) — unless env or config.yaml pins the bundle store
    if picked and resolve_bundles_root()[1] in ("store", "default"):
        try:
            bundles_root_in(now.path).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("cannot make okuro's folder in %s: %s", now.path, exc)
    root, source, root_why = resolve_bundles_root()   # re-resolved after the write
    return _result(now=now, why=why, previous=previous, added=added, root=root,
                   root_why=root_why, source=source, old_root=old_root)


def _set_and_move(new_store, pick, added, previous, old_root: Path, new_root: Path,
                  on_progress) -> dict:
    from okuro.yu.conventions import reload_conventions

    from .bundle import resolve_bundles_root, root_items
    from .store_move import MoveFailed, Transaction, _activation_locks, runtimes_working

    txn = Transaction(old_root, new_root, old_store=previous, new_store=new_store)
    old_why = resolve_bundles_root()[2]

    def failed(error: str, **kw) -> dict:
        root, source, why_root = resolve_bundles_root()
        return _result(now=previous, why=resolve()[1], previous=previous, added=added,
                       root=root, root_why=why_root, source=source, old_root=old_root,
                       txn=txn, ok=False, error=error)

    try:
        from .observe import observe_root_of

        ro = observe_root_of(str(old_root)) or observe_root_of(str(new_root))
    except Exception:  # noqa: BLE001
        ro = None
    if ro:
        txn.not_moved = [{"name": p.name, "why": f"{ro} is a folder okuro only reads"}
                         for p in root_items(old_root)]
        return failed(f"{ro} is a folder okuro only reads — nothing moved")

    with _activation_locks([p for p in root_items(old_root) if p.is_dir()]) as busy:
        if busy:
            return failed(f"{', '.join(busy)} is being activated — nothing moved; "
                          f"try again when it is done")
        working = runtimes_working()
        if working:
            return failed(f"{working} — a running model must not move; nothing moved, "
                          f"try again when it is done")
        reload_conventions()
        now_root = resolve_bundles_root()[0]
        if os.path.realpath(now_root) != os.path.realpath(old_root):
            # another process moved the store after this move was asked for:
            # a plan from old_root would carry nothing and orphan what is in now_root
            return failed(f"okuro's models are in {now_root} now, not {old_root} — "
                          f"another move changed config.yaml; nothing moved, try again")
        txn.plan()
        short = _short_of_space(txn)
        if short:
            return failed(short)
        try:
            txn.stage(on_progress)
            cfg_path, before = _write_pick(pick, added)
            txn.log_write(cfg_path, before)
            now, why = resolve()
            if now is None or now.name != new_store.name:
                raise MoveFailed(f"{ENV_KEY}={os.environ.get(ENV_KEY)} wins over config.yaml "
                                 f"— nothing moved")
            txn.log_dir(new_root)
            root, source, root_why = resolve_bundles_root()   # re-resolved after the write
            if source != "store":
                raise MoveFailed(f"okuro's models resolve to {root} ({root_why}) — "
                                 f"nothing moved")
            txn.commit()
            txn.verify(resolve_bundles_root()[0])
        except BaseException as exc:  # noqa: BLE001 — every failure undoes the move,
            planned = [m.name for m in txn.moves]          # a cancelled job's too
            txn.warnings += txn.undo()
            reload_conventions()
            if not isinstance(exc, Exception):
                raise
            txn.not_moved = [{"name": n, "why": str(exc)} for n in planned] + txn.not_moved
            log.warning("model store move undone: %s", exc)
            return failed(str(exc))
        txn.delete_sources()
        txn.inventory()          # after the delete: the old rows are seen gone
    root, source, root_why = resolve_bundles_root()
    log.info("model store move: %s -> %s (%s; was %s)", old_root, root, root_why, old_why)
    return _result(now=now, why=why, previous=previous, added=added, root=root,
                   root_why=root_why, source=source, old_root=old_root, txn=txn)


def _short_of_space(txn) -> Optional[str]:
    """Why the copies across disks do not fit where they go, or None."""
    from .store_move import _dev

    need: dict = {}
    where: dict = {}
    for m in txn.moves:
        if not m.same_dev:
            from .store_move import _size

            d = _dev(m.dst.parent)
            need[d] = need.get(d, 0) + _size(m.src)
            where[d] = m.dst.parent
    for d, n in need.items():
        p = where[d]
        while not p.exists() and p != p.parent:
            p = p.parent
        free = shutil.disk_usage(p).free
        if n > free:
            return (f"the move needs {n / 1e9:,.1f} GB on {p}, {free / 1e9:,.1f} GB is free "
                    f"— nothing moved")
    return None


__all__ = ["CONVENTION_KEY", "ENV_KEY", "bundles_location", "check_path", "chosen_name",
           "chosen_store", "leftovers", "location", "preflight", "resolve", "set_store",
           "suggestions", "would_move"]
