# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: SPACE — what each ability's engines take on disk, what can go, and
#          the one remove path okuro has. The Space bar (split by ability, from
#          real file sizes, every physical file counted once), the ranked
#          cleanup ("unused engines first, never things you made", each line with
#          its cost), removing an engine (it stays listed as "Can add again"),
#          adding it again, the early "Needs 30 GB, you have 12." warning, and
#          the optional 90-day auto-remove (default OFF).
# index:
#   GiB / fit_text / disk_fit                     (early warning, B8)
#   def engine_files                              (every physical file of an engine)
#   def builtin_dirs                              (voice/speech engines' model dirs)
#   def space_report                              (the Space bar, B5)
#   def removal_plan / def remove_engine          (B7)
#   def removed_engines / def add_again           (tombstones -> "Can add again")
#   def cleanup                                   (ranked "what can go", B6/B9)
#   def settings / def set_auto_remove            (B10 setting, default off)
#   def auto_remove_unused / def auto_remove_task (B10 daemon handler)
# AGENT_HEADER_END -->
"""Space: bytes by ability, and a remove path that never loses the user's work.

**How bytes are counted.** An engine is its bundle directory. Its files are
either real files inside that directory (okuro's own copies) or symlinks into a
model store (adopted or pulled models: the weights live once, in the store).
Every file is resolved to the physical file it names and identified by
``(device, inode)``, so a weight linked by two engines, or reachable both as a
link and as a copy, counts once — for the first ability that holds it, in the
fixed ability order. Sizes are the physical files' sizes (``stat`` of the
target), in GiB, labelled "GB" like every other okuro number.

**What removing frees.** Only files okuro owns may be deleted:

* real files inside the engine's directory (okuro copied or wrote them);
* files okuro DOWNLOADED into a model store for this engine (``source`` carries
  the pull's ``store_path`` and no ``adopted_from``) — and only when no other
  engine links the same physical file and no other tool is recorded as using
  its store unit.

Files that were on this computer before okuro used them (adopted) are never
deleted: removing such an engine only removes okuro's links, and frees nothing.
Things the user made (the asset store) are never touched by any of this.

A removed engine leaves a tombstone, so it stays listed as "Can add again".
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.space")

GiB = 1024 ** 3
_TOMBSTONES = ".removed-engines.json"
_SETTINGS = ".abilities-settings.json"
AUTO_REMOVE_DAYS = 90
AUTO_REMOVE_TEXT = "Let okuro remove engines unused for 90 days. You can get them back."
#: Ability order = the order a physical file shared by two abilities is billed in.
_ABILITY_ORDER = ("write", "see", "draw", "film", "speak", "listen", "compose", "shape")
_CAP_ABILITY = {"llm": "write", "vlm": "see", "image": "draw", "video": "film",
                "tts": "speak", "stt": "listen", "music": "compose", "3d": "shape"}
_ABILITY_NAME = {"write": "Write", "see": "See", "draw": "Draw", "film": "Film",
                 "speak": "Speak", "listen": "Listen", "compose": "Compose",
                 "shape": "Shape"}


# --- Early warning (B8) ---------------------------------------------------------

def _gb(value: float) -> str:
    return f"{value:.0f}" if value >= 1 else f"{value:.1f}"


def fit_text(need_gb: float, free_gb: float) -> str:
    """The one sentence (flow 4): "Needs 30 GB, you have 12." """
    return f"Needs {_gb(need_gb)} GB, you have {_gb(max(0.0, free_gb))}."


def disk_fit(need_gb: Optional[float], free_gb: Optional[float]) -> dict:
    """Does a download of ``need_gb`` fit ``free_gb``? ``fits`` None = unknown
    (a size or the free space could not be read)."""
    if not need_gb or free_gb is None:
        return {"fits": None, "text": None, "need_gb": need_gb, "free_gb": free_gb}
    fits = need_gb <= free_gb
    return {"fits": fits, "text": None if fits else fit_text(need_gb, free_gb),
            "need_gb": round(need_gb, 1), "free_gb": round(free_gb, 1)}


# --- Files ---------------------------------------------------------------------

def _root(root: Optional[Path]) -> Path:
    from okuro.ai_models.bundle import bundles_root

    return Path(root) if root is not None else bundles_root()


def engine_files(bundle_dir: Path) -> list[dict]:
    """Every physical file an engine directory holds or links to.

    ``{path, real, size, key, inside}`` — ``inside`` = the physical file lies in
    the engine directory itself (okuro's copy or okuro-written), ``key`` =
    ``(st_dev, st_ino)`` of the physical file. Unreadable links are skipped.
    """
    out: list[dict] = []
    base = Path(bundle_dir)
    real_base = os.path.realpath(base)
    seen: set[tuple[int, int]] = set()
    for dirpath, _dirs, files in os.walk(base, followlinks=True):
        for name in files:
            p = os.path.join(dirpath, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            real = os.path.realpath(p)
            out.append({"path": p, "real": real, "size": st.st_size, "key": key,
                        "inside": real == real_base or real.startswith(real_base + os.sep)})
    return out


class FileIndex:
    """Every engine's physical files, walked ONCE, plus who holds each file.

    One page read (the Abilities overview) needs the files of every engine
    twice over: the Space bar bills them, and each engine's removal plan asks
    "does another engine use this file?". Asked per engine that is a walk of
    every OTHER engine's directory each time — N engines, N x N walks (63
    engines: 5,442 walks, 36,255 ``realpath`` calls, 1.4 s). Built here once it
    is N walks. The index lives for ONE read: nothing is kept between
    requests, so nothing here can be stale.
    """

    def __init__(self, bundles: list) -> None:
        self.bundles = bundles
        self.by_id = {b.id: b for b in bundles}
        self._files: dict[str, list[dict]] = {}
        #: physical file ``(st_dev, st_ino)`` -> ids of the engines that hold it
        self.holders: dict[tuple[int, int], set[str]] = {}
        for b in bundles:
            files = engine_files(b.path)
            self._files[b.id] = files
            for f in files:
                self.holders.setdefault(f["key"], set()).add(b.id)

    def files_of(self, bundle) -> list[dict]:
        got = self._files.get(bundle.id)
        return engine_files(bundle.path) if got is None else got

    def held_by_another(self, engine_id: str, key: tuple[int, int]) -> bool:
        """Does an engine other than ``engine_id`` hold the physical file ``key``?"""
        return bool(self.holders.get(key, set()) - {engine_id})


def file_index(root: Optional[Path] = None, bundles: Optional[list] = None) -> FileIndex:
    from okuro.ai_models.bundle import scan_bundles

    return FileIndex(scan_bundles(_root(root)) if bundles is None else bundles)


def builtin_dirs() -> dict[str, list[Path]]:
    """Model directories of the engines okuro runs without a bundle (voice and
    speech). Only directories that exist are returned."""
    out: dict[str, list[Path]] = {}
    try:
        from okuro.peer.delivery import tts

        out["tts:kokoro"] = [tts._model_dir()]
    except Exception:  # noqa: BLE001
        pass
    hf = Path(os.environ.get("HF_HOME") or (Path.home() / ".okuro" / "hf"))
    out["stt:faster-whisper"] = sorted((hf / "hub").glob("models--Systran--faster-whisper-*"))
    try:
        from okuro.peer.delivery import tts_qwen

        qhf = Path(os.environ.get("OKURO_QWEN_HF_HOME") or tts_qwen._DEFAULT_HF_HOME)
        out["tts:qwen"] = sorted((qhf / "hub").glob("models--Qwen--Qwen3-TTS*"))
    except Exception:  # noqa: BLE001
        pass
    return {k: [p for p in v if p.exists()] for k, v in out.items()}


def _dir_files(dirs: Iterable[Path]) -> list[dict]:
    out = []
    for d in dirs:
        out += engine_files(d)
    return out


# --- The Space bar (B5) -----------------------------------------------------------

def _mount_of(path: str) -> str:
    p = Path(path).resolve()
    while not os.path.ismount(p) and p != p.parent:
        p = p.parent
    return str(p)


def _download_root() -> Path:
    """Where a new download lands: the first hot model store, else the bundle
    store (acquire.pick_store / bundles_root)."""
    try:
        from okuro.ai_models.acquire import pick_store

        store = pick_store(None)[0]
        if store is not None:
            return Path(store.path)
    except Exception:  # noqa: BLE001
        pass
    return _root(None)


def _existing(p: Path) -> Path:
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def free_gb(path: Optional[Path] = None) -> Optional[float]:
    """Free GiB on the disk a new download lands on (or ``path``'s disk)."""
    try:
        return round(shutil.disk_usage(str(_existing(path or _download_root()))).free / GiB, 1)
    except OSError:
        return None


def space_report(*, root: Optional[Path] = None, bundles: Optional[list] = None,
                 builtin: Optional[dict[str, list[Path]]] = None,
                 download_root: Optional[Path] = None,
                 usage: Optional[Callable[[str], Any]] = None,
                 other: bool = True,
                 classify_other: Optional[Callable[..., dict]] = None,
                 files_of: Optional[Callable[[Any], list[dict]]] = None) -> dict:
    """Bytes by ability, per disk, plus "other" and free on that disk.

    The first disk is the one new downloads land on — the Space bar. Other
    disks that hold engine files follow, so no byte is hidden.

    ``files_of(bundle)`` = the engine's files when the caller already walked
    them (:class:`FileIndex`); by default each engine is walked here.
    """
    from okuro.ai_models.bundle import scan_bundles

    bundles = scan_bundles(_root(root)) if bundles is None else bundles
    builtin = builtin_dirs() if builtin is None else builtin
    usage = usage or shutil.disk_usage
    if classify_other is None:
        from okuro.ai_models.space_other import classify as classify_other
    bins: dict[str, int] = {}
    if other:
        try:
            from okuro.ai_models.recycle import bin_bytes_by_mount

            bins = bin_bytes_by_mount(mount_of=_mount_of)
        except Exception as exc:  # noqa: BLE001
            log.warning("recycle bin unreadable: %s", exc)
    seen: set = set()
    per: dict[str, dict[str, int]] = {}      # mount -> ability -> bytes
    engines: dict[str, int] = {}             # engine id -> bytes billed to it
    held: dict[str, list[dict]] = {}         # mount -> physical files abilities hold

    def _bill(ability: str, eid: str, files: list[dict]) -> None:
        for f in files:
            if f["key"] in seen:
                continue
            seen.add(f["key"])
            m = _mount_of(f["real"])
            per.setdefault(m, {}).setdefault(ability, 0)
            per[m][ability] += f["size"]
            engines[eid] = engines.get(eid, 0) + f["size"]
            held.setdefault(m, []).append({"real": f["real"], "size": f["size"],
                                           "ability": ability})

    items = []
    for b in bundles:
        a = _CAP_ABILITY.get(b.capability)
        if a:
            items.append((a, b.id, lambda b=b: (files_of(b) if files_of
                                                else engine_files(b.path))))
    for eid, dirs in builtin.items():
        a = "speak" if eid.startswith("tts:") else "listen"
        items.append((a, eid, lambda dirs=dirs: _dir_files(dirs)))
    items.sort(key=lambda t: (_ABILITY_ORDER.index(t[0]), t[1]))
    for ability, eid, files in items:
        _bill(ability, eid, files())

    dl = _mount_of(str(_existing(download_root or _download_root())))
    mounts = [dl] + sorted(m for m in per if m != dl)
    disks = []
    for m in mounts:
        try:
            u = usage(m)
            total, free = u.total, u.free
        except OSError:
            total = free = None
        by = per.get(m, {})
        engines_bytes = sum(by.values())
        used = (total - free) if total is not None else None
        split = None
        if other:
            try:
                split = classify_other(m, used, held.get(m, []),
                                       bin_bytes=bins.get(m, 0))
            except Exception as exc:  # noqa: BLE001 — no inventory: "other" stays one block
                log.warning("other split unavailable on %s: %s", m, exc)
        disks.append({
            "mount": m,
            "downloads_land_here": m == dl,
            "total_gb": round(total / GiB, 1) if total is not None else None,
            "free_gb": round(free / GiB, 1) if free is not None else None,
            "abilities": [{"id": a, "name": _ABILITY_NAME[a], "gb": round(by[a] / GiB, 1)}
                          for a in _ABILITY_ORDER if by.get(a)],
            "other_gb": (round(max(0, used - engines_bytes) / GiB, 1)
                         if used is not None else None),
            # "other" split (2026-09-28): tools · not used by anything · other files
            **({"other_tools_gb": split["tools_gb"], "tools": split["tools"],
                "unused_gb": split["unused_gb"], "unused": split["unused"],
                "other_files_gb": split["other_files_gb"],
                "recycle_gb": split.get("recycle_gb", 0.0),
                "shared_gb": split["shared_gb"]} if split else {}),
        })
    return {
        "disks": disks,
        "engines_gb": {k: round(v / GiB, 2) for k, v in engines.items()},
        "counting": ("Physical files, each counted once by (device, inode): a file "
                     "several engines link to is billed to the first ability in the "
                     "order Write, See, Draw, Film, Speak, Listen, Compose, Shape. "
                     "A file an ability AND another tool use is billed to the ability "
                     "(shared_gb says how much). The rest of each model other tools "
                     "use is billed to one tool; what nothing uses is 'not used by "
                     "anything'; bytes in no model are 'other files'. GiB, shown as GB."),
    }


# --- Remove (B7) -----------------------------------------------------------------

def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _pulled_store_path(bundle) -> Optional[str]:
    """The store folder okuro downloaded this engine into, or None when the
    files were adopted (on the computer before okuro used them)."""
    src = bundle.source or {}
    if src.get("adopted_from") or src.get("source") == "local":
        return None
    sp = src.get("store_path")
    return os.path.realpath(sp) if sp else None


def _unit_has_other_users(real: str) -> bool:
    """Is the store unit holding ``real`` recorded as used by another tool?
    Unknown (no record readable) counts as yes — never delete on a guess."""
    try:
        from okuro.ai_models.consumers import unit_consumers
        from okuro.ai_models.store_scan import configured_stores
        from okuro.db import get_db

        for s in configured_stores():
            sp = os.path.realpath(s.path)
            if not real.startswith(sp + os.sep):
                continue
            rel = os.path.relpath(real, sp)
            rows = get_db().fetchall(
                "SELECT unit_id, rel_path FROM model_units WHERE store = ?", (s.name,))
            ids = [r["unit_id"] for r in rows
                   if rel == r["rel_path"] or rel.startswith(str(r["rel_path"]).rstrip("/") + "/")]
            if not ids:
                return False
            used = unit_consumers(ids)
            return any((used.get(i) or {}).get("consumers") for i in ids)
        return False
    except Exception as exc:  # noqa: BLE001
        log.info("consumer record unreadable (%s) — keeping %s", exc, real)
        return True


def _in_use_now(engine_id: str) -> bool:
    """A live GPU lease or a running engine process for this engine."""
    try:
        import sqlite3

        from okuro.inference.broker import _default_db_path

        p = _default_db_path()
        if not p.is_file():
            return False
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2.0)
        try:
            live = con.execute(
                "SELECT COUNT(*) FROM leases WHERE model_id = ? AND state IN "
                "('active','granted','ready','loading')", (engine_id,)).fetchone()[0]
            eng = con.execute("SELECT COUNT(*) FROM engines WHERE model_id = ?",
                              (engine_id,)).fetchone()[0]
        finally:
            con.close()
        return bool(live or eng)
    except Exception:  # noqa: BLE001
        return False


def removal_plan(engine_id: str, *, root: Optional[Path] = None,
                 other_users: Callable[[str], bool] = _unit_has_other_users,
                 index: Optional[FileIndex] = None) -> dict:
    """What removing ``engine_id`` deletes, keeps and frees — nothing is changed.

    Raises ``KeyError`` for an unknown engine. ``index`` = the walk of every
    engine's files when the caller plans many removals in one read
    (:class:`FileIndex`): "another engine uses this file" is then a lookup, not
    a walk of every other engine per plan.
    """
    from okuro.ai_models.bundle import load_bundle, scan_bundles

    base = _root(root)
    b = index.by_id.get(engine_id) if index is not None else None
    if b is None:
        b = load_bundle(base / engine_id)
    if b is None:
        raise KeyError(engine_id)
    if index is not None and b.id in index.by_id:
        files = index.files_of(b)

        def held_elsewhere(key) -> bool:
            return index.held_by_another(b.id, key)
    else:
        files = engine_files(b.path)
        others: set = set()
        for ob in scan_bundles(base):
            if ob.id != b.id:
                others |= {f["key"] for f in engine_files(ob.path)}

        def held_elsewhere(key) -> bool:
            return key in others
    pulled = _pulled_store_path(b)
    delete, keep = [], []
    from okuro.ai_models.observe import observe_root_of

    if pulled and observe_root_of(pulled):
        pulled = None                     # never clean up inside a read-only root
    for f in files:
        if f["inside"]:
            delete.append(f)
        elif observe_root_of(f["real"]):
            keep.append({**f, "why": "it is in a read-only model cache of another program"})
        elif held_elsewhere(f["key"]):
            keep.append({**f, "why": "another engine uses this file"})
        elif pulled and (f["real"] == pulled or f["real"].startswith(pulled + os.sep)):
            if other_users(f["real"]):
                keep.append({**f, "why": "another tool on this computer uses this file"})
            else:
                delete.append(f)
        else:
            keep.append({**f, "why": "it was on this computer before okuro used it"})
    frees = sum(f["size"] for f in delete)
    return {
        "engine": b.id,
        "name": b.display_name or b.id,
        "ability": _CAP_ABILITY.get(b.capability),
        "frees_gb": round(frees / GiB, 2),
        "delete": [{"path": f["real"], "gb": round(f["size"] / GiB, 2)} for f in delete],
        "keep": [{"path": f["real"], "gb": round(f["size"] / GiB, 2), "why": f["why"]}
                 for f in keep],
        "pulled_into": pulled,
    }


def removed_engines(root: Optional[Path] = None) -> dict:
    """Tombstones: engine id -> what is needed to list it and add it again."""
    return _load_json(_root(root) / _TOMBSTONES)


def adopted_paths(value) -> list[str]:
    """The files an engine was adopted from. ``adopted_from`` has two shapes:
    one path (:func:`~okuro.ai_models.acquire.adopt_path`) or ``{role: path}``
    (:func:`~okuro.ai_models.acquire.adopt_components`). Read it only through
    here — a reader that assumed a path crashed the ability map on a removed
    multi-file engine (2026-10-07)."""
    if isinstance(value, dict):
        return [str(v) for v in value.values() if v]
    return [str(value)] if value else []


def adopted_here(value) -> bool:
    """True when every file the engine was adopted from is still on disk."""
    paths = adopted_paths(value)
    return bool(paths) and all(os.path.exists(p) for p in paths)


def remove_engine(engine_id: str, *, confirm: bool = False, root: Optional[Path] = None,
                  other_users: Callable[[str], bool] = _unit_has_other_users,
                  in_use: Callable[[str], bool] = _in_use_now, reason: str = "user") -> dict:
    """Remove one engine. ``confirm`` must be True (the one click of consent).

    Deletes exactly what :func:`removal_plan` lists, unlinks okuro's links,
    removes the engine directory, and writes a tombstone so the engine stays
    listed as "Can add again". Never touches the asset store.
    """
    if not confirm:
        raise PermissionError("removing an engine needs the user's confirmation")
    from okuro.ai_models.bundle import load_bundle

    base = _root(root)
    if in_use(engine_id):
        raise RuntimeError("This engine is working right now. Try again when it is done.")
    plan = removal_plan(engine_id, root=base, other_users=other_users)
    b = load_bundle(base / engine_id)
    assert b is not None
    tomb = {
        "id": b.id, "name": b.display_name or b.id, "capability": b.capability,
        "ability": _CAP_ABILITY.get(b.capability),
        "size_gb": b.size_gb, "removed_at": _now(), "reason": reason,
        "freed_gb": plan["frees_gb"], "added_on": b.pulled_at,
        "catalog_id": (b.source or {}).get("catalog_id"),
        "adopted_from": (b.source or {}).get("adopted_from"),
        "family": (b.prompting or {}).get("family"),
    }
    # Store files okuro downloaded (outside the engine dir) first.
    real_base = os.path.realpath(b.path)
    for f in plan["delete"]:
        if not f["path"].startswith(real_base + os.sep):
            try:
                os.unlink(f["path"])
            except FileNotFoundError:
                pass
    pulled = plan.get("pulled_into")
    if pulled and os.path.isdir(pulled):
        for dirpath, dirs, files in os.walk(pulled, topdown=False):
            if not dirs and not files:
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass
    # Links first (never followed), then okuro's own files, then the dir.
    for dirpath, dirs, files in os.walk(b.path, topdown=True, followlinks=False):
        links = [n for n in list(files) + list(dirs) if os.path.islink(os.path.join(dirpath, n))]
        for name in links:
            os.unlink(os.path.join(dirpath, name))
        dirs[:] = [d for d in dirs if d not in links]
    shutil.rmtree(b.path)
    data = removed_engines(base)
    data[b.id] = tomb
    _save_json(base / _TOMBSTONES, data)
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass
    log.info("removed engine %s (freed %.2f GB, reason %s)", b.id, plan["frees_gb"], reason)
    return {"ok": True, **plan, "tombstone": tomb}


def forget_removed(engine_id: str, root: Optional[Path] = None) -> None:
    base = _root(root)
    data = removed_engines(base)
    if data.pop(engine_id, None) is not None:
        _save_json(base / _TOMBSTONES, data)


def add_again(engine_id: str, *, confirm: bool = False, root: Optional[Path] = None,
              adopt: Optional[Callable[..., dict]] = None,
              pull: Optional[Callable[..., dict]] = None,
              adopt_components: Optional[Callable[..., dict]] = None) -> dict:
    """Bring a removed engine back. Files still on this computer are linked
    again (no download, only a test); otherwise it downloads again — which
    needs ``confirm``. The engine then gets tested like any new one."""
    base = _root(root)
    tomb = removed_engines(base).get(engine_id)
    if not tomb:
        raise KeyError(engine_id)
    src = tomb.get("adopted_from")
    if isinstance(src, dict) and adopted_here(src):
        if adopt_components is None:
            from okuro.ai_models.acquire import adopt_components
        res = adopt_components(dict(src), bundle_id=engine_id,
                               capability=tomb.get("capability") or "",
                               family=tomb.get("family"), display_name=tomb.get("name"))
        how = "linked"
    elif src and not isinstance(src, dict) and adopted_here(src):
        if adopt is None:
            from okuro.ai_models.acquire import adopt_path as adopt
        res = adopt(src)
        how = "linked"
    else:
        if not confirm:
            raise PermissionError("adding it again downloads it; that needs the user's yes")
        cid = tomb.get("catalog_id")
        if not cid:
            raise RuntimeError("okuro no longer knows where this engine came from")
        from okuro.ai_models.acquire import pull_model

        pull = pull or pull_model
        res = pull(cid)
        how = "downloaded"
    ok = bool(res.get("ok")) if isinstance(res, dict) else bool(res)
    if ok:
        forget_removed(engine_id, base)
    return {"ok": ok, "how": how, "result": res}


# --- Ranked cleanup (B6, B9) -----------------------------------------------------

_CANNOT_WORK = ("failed", "too_big", "incomplete", "unsupported")


def _cost_line(engine: dict, ability: dict) -> str:
    name = ability["name"]
    if engine["status"] in _CANNOT_WORK:
        return "It does not work on this computer, so nothing changes."
    others = [e for e in ability["details"]["engines"]
              if e["id"] != engine["id"] and e["status"] == "ready"]
    if others:
        return (f"{name} keeps working with its other engine."
                if len(others) == 1 else f"{name} keeps working with its other engines.")
    return f"{name} stops working until you add it again."


def cleanup(amap: dict, *, last_used: dict[str, str], used_by: Callable[[str], list[str]],
            plans: Callable[[str], dict], min_gb: float = 0.05) -> dict:
    """What can go, ranked: engines that cannot work here first, then engines
    never used, then the longest unused; bigger first within a rank. Only
    engines whose removal frees space are listed; things the user made never
    are (they are not engines). Each line states its cost and who uses it."""
    from okuro.ai_models.usage import uses_line

    rows, kept_gb = [], 0.0
    for a in amap.get("abilities") or []:
        for e in (a.get("details") or {}).get("engines") or []:
            if e.get("kind") != "bundle" or e.get("status") == "removed":
                continue
            try:
                plan = plans(e["id"])
            except KeyError:
                continue
            kept_gb += sum(k["gb"] for k in plan["keep"])
            if plan["frees_gb"] < min_gb:
                continue
            lu = last_used.get(e["id"])
            rank = 0 if e["status"] in _CANNOT_WORK else (1 if not lu else 2)
            users = used_by(e["id"])
            rows.append({
                "engine": e["id"], "name": e["name"], "ability": a["id"],
                "ability_name": a["name"], "frees_gb": plan["frees_gb"],
                "last_used": lu, "status": e["status"],
                "cost": _cost_line(e, a), "uses": uses_line(users), "used_by": users,
                "_rank": (rank, lu or "", -plan["frees_gb"]),
            })
    rows.sort(key=lambda r: r["_rank"])
    for r in rows:
        r.pop("_rank")
    return {"items": rows, "kept_gb": round(kept_gb, 1)}


# --- Settings + auto-remove (B10) ---------------------------------------------------

def settings(root: Optional[Path] = None) -> dict:
    """``auto_remove`` defaults to OFF: only an explicit True turns it on."""
    data = _load_json(_root(root) / _SETTINGS)
    return {"auto_remove": data.get("auto_remove") is True,
            "auto_remove_days": AUTO_REMOVE_DAYS, "auto_remove_text": AUTO_REMOVE_TEXT}


def set_auto_remove(on: bool, root: Optional[Path] = None) -> dict:
    base = _root(root)
    data = _load_json(base / _SETTINGS)
    data["auto_remove"] = bool(on)
    data["auto_remove_changed_at"] = _now()
    _save_json(base / _SETTINGS, data)
    return settings(base)


def _ts(iso: Optional[str]) -> Optional[float]:
    from okuro.ai_models.usage import _parse_iso

    return _parse_iso(iso) if iso else None


def auto_remove_unused(*, amap: Optional[dict] = None, root: Optional[Path] = None,
                       now: Optional[float] = None, dry_run: bool = False,
                       last_used: Optional[dict] = None, history_since: Optional[str] = None,
                       used_by: Optional[Callable[[str], list[str]]] = None,
                       plans: Optional[Callable[[str], dict]] = None,
                       remove: Optional[Callable[..., dict]] = None) -> dict:
    """Remove engines unused for 90 days — only when the setting is on.

    An engine qualifies when ALL hold: the use record reaches back 90 days
    (otherwise "unused for 90 days" cannot be proven), it has no recorded use
    in that window, it arrived more than 90 days ago, no feature runs on it,
    and removing it frees space.
    """
    base = _root(root)
    if not settings(base)["auto_remove"]:
        return {"ok": True, "enabled": False, "removed": []}
    from okuro.ai_models import usage as U

    now = time.time() if now is None else now
    cutoff = now - AUTO_REMOVE_DAYS * 86400
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map(root=base)
    engines = [e for a in amap.get("abilities") or [] for e in a["details"]["engines"]
               if e.get("kind") == "bundle" and e.get("status") != "removed"]
    since = U.history_since() if history_since is None else history_since
    if not since or (_ts(since) or now) > cutoff:
        return {"ok": True, "enabled": True, "removed": [],
                "skipped": f"use record starts {since or 'nowhere'}; 90 days not provable"}
    last_used = U.last_used(engines) if last_used is None else last_used
    resolved = None
    if used_by is None:
        resolved = U.feature_engines()
        used_by = lambda eid: U.used_by(eid, resolved)  # noqa: E731
    plans = plans or (lambda eid: removal_plan(eid, root=base))
    remove = remove or (lambda eid: remove_engine(eid, confirm=True, root=base,
                                                  reason="unused-90-days"))
    removed = []
    for e in engines:
        lu = _ts(last_used.get(e["id"]))
        added = _ts(e.get("added_on"))
        if (lu and lu > cutoff) or (added is None or added > cutoff) or used_by(e["id"]):
            continue
        try:
            if plans(e["id"])["frees_gb"] <= 0:
                continue
        except KeyError:
            continue
        removed.append(e["id"])
        if not dry_run:
            remove(e["id"])
    return {"ok": True, "enabled": True, "removed": removed, "dry_run": dry_run}


def auto_remove_task() -> dict:
    """Daemon handler (daily). A no-op while the setting is off."""
    return auto_remove_unused()


__all__ = ["AUTO_REMOVE_DAYS", "AUTO_REMOVE_TEXT", "add_again", "auto_remove_task",
           "auto_remove_unused", "builtin_dirs", "cleanup", "disk_fit", "engine_files",
           "fit_text", "free_gb", "remove_engine", "removal_plan", "removed_engines",
           "set_auto_remove", "settings", "space_report"]
