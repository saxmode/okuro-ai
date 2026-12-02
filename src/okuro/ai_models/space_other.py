# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The Space bar's "other", split into what a person can act on:
#          models OTHER TOOLS on this computer use (named by tool, in plain
#          words — okuro never deletes those), models with NO KNOWN USE (a
#          ranked list; "Move to recycle bin" with consent — never a delete),
#          what sits in the recycle bin, and other files.
#          Every physical byte lands in exactly one segment.
# index:
#   tool_label                   (consumer name -> plain words, config overridable)
#   def classify                 (one disk: tools / not used / other files / shared)
#   def remove_unused            (consent-gated, re-verified, MOVES to the recycle bin)
# AGENT_HEADER_END -->
"""What "other" on the Space bar is made of.

**Segments, disjoint by construction** (one disk, each byte once):

1. an ability — a file an okuro engine uses (``space.space_report`` bills it
   first, by (device, inode));
2. **other tools** — the rest of every inventory unit that a tool on this
   computer references (the consumer map), named by tool. A unit two tools
   use is billed to one of them (PROTECTED tier first, then most references)
   and lists the other under ``also``;
3. **not used by anything** — the rest of every unit nothing references and
   no guard (below) protects;
4. **other files** — bytes on the disk that are in no model unit at all.

A file okuro uses AND another tool uses is billed to the ability (1) and
reported under ``shared_gb`` for that ability, so no byte is counted twice.

**Guards against a false "not used" verdict.** The consumer map resolves
references by name; a reference it could NOT resolve is a "dead ref"
(``unit_id`` NULL — 216 rows on this computer, the same rows the map also
flags unreachable). A dead ref still proves a tool wants that model, so:

* a unit whose name, file name or directory matches a dead ref (compared with
  the consumer map's own separator-blind ``norm``) is billed to that tool, never
  "not used";
* a unit any of whose files was READ in the last 30 days (``atime`` — the stores
  are mounted ``relatime``, so a read updates it at most daily) is billed to
  "Programs okuro cannot name": something uses it that no config names (e.g. a
  path a program computes at run time). Reads that hit many unreferenced
  models in the same minute are a scan, not a use (okuro's own scans now read
  with O_NOATIME, ``ai_models.noatime``; older scans left such bursts);
* okuro's own stores (bundles, the okuro cache) are never "not used".

* paths in ``conventions.ai_models.keep_paths`` are "Kept on purpose".

What stays unprovable, and is said on the page: a model a program loads by a
computed path or a shell script mounts, not read for 30 days and not in
``keep_paths`` (measured 2026-09-28 on this computer: keysync's checkpoint and
musicgen-large are in the "not used" list for exactly this reason — the owner
adds them to keep_paths or to the consumer roots).
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.space_other")

GiB = 1024 ** 3
RECENT_READ_DAYS = 30
#: This many unreferenced models read within one minute = a scan, not a use.
BULK_READ_UNITS = 5
OKURO_CONSUMERS = ("okuro-bridge-local",)      # okuro itself, not "another tool"
OKURO_STORES = ("bundles", "okuro")
UNNAMED = "Unknown programs (used recently)"
#: Units under a read-only observe root (HF cache, other installs' dirs,
#: docker model mounts): another program's files. Never "not used".
OBSERVED = "Model caches of other programs (read-only)"
KEPT = "Kept on purpose"
OKURO_HELPERS = "okuro's own helpers"
OKURO_PARTS = "Other parts of models okuro uses"

#: Well-known applications, spelled the way their makers spell them.
_KNOWN = {"comfyui": "ComfyUI", "comfyui-workflows": "ComfyUI", "open-webui": "Open WebUI",
          "openwebui": "Open WebUI", "automatic1111": "Automatic1111", "forge": "Forge",
          "ollama": "Ollama", "tm-inference": "Local model server"}


def tool_label(consumer: str, overrides: Optional[dict] = None) -> str:
    """A consumer name in plain words. ``conventions.ai_models.consumer_labels``
    ({consumer: label}) wins; then well-known apps; then the name itself with
    its tool prefix dropped ("tm-flux-ui" -> "Flux ui"); a short project
    prefix before a code-like part becomes the project ("mrd-i2v" -> "MRD
    tools")."""
    c = str(consumer or "").strip()
    if overrides and c in overrides:
        return str(overrides[c])
    low = c.lower()
    if low in _KNOWN:
        return _KNOWN[low]
    parts = [p for p in low.replace("_", "-").split("-") if p]
    if parts and parts[0] == "tm" and len(parts) > 1:
        parts = parts[1:]
    if not parts:
        return c
    # "mrd-i2v": a short project prefix before a code-like part (digits) is
    # the project's name ("MRD tools"); "flux-ui" stays words ("Flux ui").
    if (len(parts) > 1 and len(parts[0]) <= 4 and parts[0].isalpha()
            and any(ch.isdigit() for ch in "".join(parts[1:]))):
        return f"{parts[0].upper()} tools"
    words = " ".join(parts)
    return words[:1].upper() + words[1:]


def _labels() -> dict:
    try:
        from okuro.yu.conventions import get_convention

        v = get_convention("ai_models.consumer_labels", {}) or {}
        return v if isinstance(v, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _keep_paths() -> list[str]:
    """``conventions.ai_models.keep_paths``: model paths the owner marked as
    used by something okuro cannot see (a path a program computes, a shell
    script's bind mount). Never "not used by anything". Default: none."""
    try:
        from okuro.yu.conventions import get_convention

        v = get_convention("ai_models.keep_paths", []) or []
        return [str(x) for x in v] if isinstance(v, list) else []
    except Exception:  # noqa: BLE001
        return []


def _kept(path: str, keep: list[str]) -> bool:
    for k in keep:
        k = os.path.expanduser(k).rstrip("/")
        if path == k or path.startswith(k + os.sep) or k.startswith(path + os.sep):
            return True
    return False


# --- inputs (injectable) ----------------------------------------------------------

def _store_roots() -> dict[str, Path]:
    from okuro.ai_models.store_scan import inventory_stores

    return {s.name: Path(s.path) for s in inventory_stores()}


def _observe_names() -> set[str]:
    try:
        from okuro.ai_models.observe import observe_names

        return observe_names()
    except Exception:  # noqa: BLE001
        return set()


def _rows(db=None) -> tuple[list[dict], list[dict]]:
    """(units, consumer refs) from the inventory the daily scan wrote."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    units = [dict(r) for r in db.fetchall(
        "SELECT unit_id, name, store, rel_path, size_bytes, status, first_seen "
        "FROM model_units WHERE status != 'missing'")]
    refs = [dict(r) for r in db.fetchall(
        "SELECT consumer, unit_id, tier, model_ref, reachable FROM model_consumers")]
    return units, refs


def _mount_of(path: str) -> str:
    p = Path(path)
    while not os.path.ismount(p) and p != p.parent:
        p = p.parent
    return str(p)


def _walk(path: Path) -> Iterable[os.stat_result]:
    """stat of every file of a unit, never following links (a link's own
    target is some other unit's business)."""
    try:
        st = os.lstat(path)
    except OSError:
        return
    if not os.path.isdir(path) or os.path.islink(path):
        yield st
        return
    for dp, _ds, fs in os.walk(path, followlinks=False):
        for f in fs:
            try:
                yield os.lstat(os.path.join(dp, f))
            except OSError:
                continue


def last_read(path: Path) -> Optional[float]:
    """Newest atime over the unit's files (None when unreadable)."""
    ts = [st.st_atime for st in _walk(path)]
    return max(ts) if ts else None


def _file_names(path: Path, limit: int = 2000) -> set[str]:
    from okuro.ai_models.consumers import norm

    out: set[str] = set()
    if not os.path.isdir(path) or os.path.islink(path):
        out.add(norm(path.name))
        return out
    for dp, _ds, fs in os.walk(path, followlinks=False):
        for f in fs:
            out.add(norm(f))
            if len(out) >= limit:
                return out
    return out


def _dead_owner(unit: dict, path: Path, dead: list[dict]) -> Optional[str]:
    """The consumer whose UNRESOLVED reference names this unit, or None."""
    from okuro.ai_models.consumers import norm

    if not dead:
        return None
    uname = norm(Path(unit["rel_path"]).name)
    segs = {norm(s) for s in Path(unit["rel_path"]).parts}
    names = None
    for r in dead:
        ref = str(r.get("model_ref") or "").replace("\\", "/").rstrip("/")
        if not ref:
            continue
        rparts = [norm(p) for p in ref.split("/") if p]
        base = rparts[-1] if rparts else ""
        if base == uname or (len(rparts) > 1 and rparts[-2] in segs):
            return r["consumer"]
        if base and "." in base:          # a file name: look inside the unit
            if names is None:
                names = _file_names(path)
            if base in names:
                return r["consumer"]
    return None


# --- classify one disk ----------------------------------------------------------------

def classify(mount: str, used_bytes: Optional[int], engine_files: list[dict], *,
             units: Optional[list[dict]] = None, refs: Optional[list[dict]] = None,
             roots: Optional[dict[str, Path]] = None, now: Optional[float] = None,
             read_at: Callable[[Path], Optional[float]] = last_read,
             labels: Optional[dict] = None, keep: Optional[list[str]] = None,
             bin_bytes: int = 0, observed: Optional[set[str]] = None,
             guard: Optional[Callable[..., Optional[str]]] = None) -> dict:
    """Split one disk's non-ability bytes. ``engine_files`` = the physical
    files abilities hold on this disk: ``[{real, size, ability}]``."""
    if units is None or refs is None:
        units, refs = _rows()
    roots = _store_roots() if roots is None else roots
    now = time.time() if now is None else now
    labels = _labels() if labels is None else labels
    keep = _keep_paths() if keep is None else keep
    observed = _observe_names() if observed is None else observed
    recent = now - RECENT_READ_DAYS * 86400

    users: dict[str, list[dict]] = {}
    dead = [r for r in refs if not r.get("unit_id")]
    for r in refs:
        if r.get("unit_id") and r["consumer"] not in OKURO_CONSUMERS:
            users.setdefault(r["unit_id"], []).append(r)

    eng = sorted(engine_files, key=lambda f: f["real"])
    tools: dict[str, dict] = {}
    unused: list[dict] = []
    candidates: list[tuple] = []
    shared: dict[str, int] = {}

    def _bill_tool(label: str, nbytes: int, unit_id: str, also: Iterable[str] = (),
                   probable: bool = False) -> None:
        t = tools.setdefault(label, {"name": label, "bytes": 0, "units": 0, "also": set(),
                                     "probable": False})
        t["bytes"] += nbytes
        t["units"] += 1
        t["also"] |= set(also) - {label}
        t["probable"] = t["probable"] or probable

    root_mounts: dict[str, str] = {}      # a store root's mount, found once per root
    for u in units:
        root = roots.get(u["store"])
        if root is None:
            continue
        path = root / u["rel_path"]
        if not os.path.lexists(path):
            continue        # gone since the last scan (e.g. in the recycle bin)
        rkey = str(root)
        if rkey not in root_mounts:
            root_mounts[rkey] = _mount_of(rkey)
        if root_mounts[rkey] != mount:
            continue
        size = int(u.get("size_bytes") or 0)
        p = str(path)
        held = [f for f in eng if f["real"] == p or f["real"].startswith(p + os.sep)]
        in_eng = sum(int(f["size"]) for f in held)
        rest = max(0, size - in_eng)
        mine = users.get(u["unit_id"]) or []
        if held and mine:
            for f in held:
                shared[f["ability"]] = shared.get(f["ability"], 0) + int(f["size"])
        if rest == 0:
            continue
        if u["store"] in OKURO_STORES:
            _bill_tool(OKURO_HELPERS, rest, u["unit_id"])
            continue
        if u["store"] in observed:
            _bill_tool(OBSERVED, rest, u["unit_id"])
            continue
        if mine:
            ranked = sorted({r["consumer"] for r in mine},
                            key=lambda c: (0 if any(r["tier"] == "PROTECTED" for r in mine
                                                    if r["consumer"] == c) else 1,
                                           -sum(1 for r in mine if r["consumer"] == c), c))
            names = [tool_label(c, labels) for c in ranked]
            _bill_tool(names[0], rest, u["unit_id"], names[1:])
            continue
        if _kept(p, keep):
            _bill_tool(KEPT, rest, u["unit_id"])
            continue
        owner = _dead_owner(u, path, dead)
        if owner:
            _bill_tool(tool_label(owner, labels), rest, u["unit_id"], probable=True)
            continue
        if held:
            # the rest of a model folder okuro partly uses: never "not used"
            # (removing the folder would take okuro's engine with it)
            _bill_tool(OKURO_PARTS, rest, u["unit_id"])
            continue
        candidates.append((u, p, rest, read_at(path)))

    # A minute in which many unreferenced models were read at once is a SCAN
    # (okuro's first identity pass read 75 in one minute on 2026-09-15; a
    # backup does the same), not a use. Real use touches a model or a few.
    minutes: dict[int, int] = {}
    for _u, _p, _r, read in candidates:
        if read is not None and read >= recent:
            minutes[int(read // 60)] = minutes.get(int(read // 60), 0) + 1
    bulk = {m for m, n in minutes.items() if n >= BULK_READ_UNITS}
    if guard is None:
        # one batch of questions: the observe roots, inventory and unit rows are
        # read once, not once per candidate (observe.guard_reason ``memo``)
        batch: dict = {}

        def guard(*, unit_id=None, path=None):
            return _guard(unit_id=unit_id, path=path, memo=batch)
    for u, p, rest, read in candidates:
        # LAST WORD (critique L5): the one guard every destructive path asks —
        # an observe root, or a unit a protected tool uses (ruling 2026-08-25,
        # wider than the consumer map's PROTECTED tier). Billed to that, never
        # offered for the recycle bin.
        why = guard(unit_id=u["unit_id"], path=p)
        if why:
            _bill_tool(OBSERVED if why.startswith("read-only") else KEPT, rest,
                       u["unit_id"])
            continue
        if read is not None and read >= recent and int(read // 60) not in bulk:
            _bill_tool(UNNAMED, rest, u["unit_id"])
            continue
        unused.append({"unit_id": u["unit_id"], "name": u["name"], "path": p,
                       "gb": round(rest / GiB, 2), "bytes": rest, "last_read": read,
                       "read_in_bulk": read is not None and int(read // 60) in bulk,
                       "added": u.get("first_seen"), "status": u.get("status")})

    eng_bytes = sum(int(f["size"]) for f in engine_files)
    tool_bytes = sum(t["bytes"] for t in tools.values())
    unused_bytes = sum(x["bytes"] for x in unused)
    # Disjoint by construction: engine files are subtracted from the unit that
    # holds them, so abilities + tools + not used never overlap.
    other_files = (max(0, used_bytes - eng_bytes - tool_bytes - unused_bytes - bin_bytes)
                   if used_bytes is not None else None)
    unused.sort(key=lambda x: -x["bytes"])
    return {
        "tools": sorted(({**t, "gb": round(t["bytes"] / GiB, 1), "also": sorted(t["also"])}
                         for t in tools.values()), key=lambda t: -t["bytes"]),
        "tools_gb": round(tool_bytes / GiB, 1),
        "unused": unused,
        "unused_gb": round(unused_bytes / GiB, 1),
        "other_files_gb": round(other_files / GiB, 1) if other_files is not None else None,
        # still on the disk until the bin is emptied (by the user or after 30 days)
        "recycle_gb": round(bin_bytes / GiB, 1),
        "shared_gb": {a: round(b / GiB, 1) for a, b in shared.items()},
    }


def _guard(*, unit_id: Optional[str] = None, path: Optional[str] = None,
           memo: Optional[dict] = None) -> Optional[str]:
    from okuro.ai_models.observe import guard_reason

    return guard_reason(unit_id=unit_id, path=path, memo=memo)


# --- "remove" one model with no known use: to the recycle bin, never deleted ------

def remove_unused(unit_id: str, *, confirm: bool = False, mount: Optional[str] = None,
                  classify_fn: Optional[Callable[[], dict]] = None,
                  move: Optional[Callable[..., dict]] = None) -> dict:
    """MOVE one model that still has no known use into the recycle bin —
    re-checked NOW (fresh consumer rows, dead-ref and recent-read guards,
    okuro's engines). ``confirm`` is the user's one click. Nothing is deleted:
    "Put back" restores it for 30 days (ai_models.recycle)."""
    if not confirm:
        raise PermissionError("moving a model to the recycle bin needs the user's confirmation")
    verdict = (classify_fn or (lambda: _classify_live(mount)))()
    item = next((x for x in verdict["unused"] if x["unit_id"] == unit_id), None)
    if item is None:
        raise RuntimeError("Something uses this model, or it is gone. Nothing was moved.")
    why = _guard(unit_id=unit_id, path=item["path"])
    if why:
        raise RuntimeError(f"Not moved: {why}.")
    if move is None:
        from okuro.ai_models.recycle import move_to_bin as move
    try:
        out = move(Path(item["path"]), unit_id=unit_id, name=item.get("name") or "")
    except Exception as exc:  # RecycleError and friends: user-facing, nothing changed
        raise RuntimeError(str(exc)) from exc
    return {"ok": True, "unit_id": unit_id, "in_bin_gb": item["gb"], "entry": out.get("id"),
            "path": item["path"], "expires_at": out.get("expires_at")}


def _classify_live(mount: Optional[str]) -> dict:
    from okuro.ai_models import space as S

    rep = S.space_report()
    d = next((x for x in rep["disks"] if mount is None or x["mount"] == mount), None)
    if d is None:
        return {"unused": []}
    return {"unused": d.get("unused") or []}


__all__ = ["OBSERVED", "OKURO_HELPERS", "RECENT_READ_DAYS", "UNNAMED", "classify", "last_read",
           "remove_unused", "tool_label"]
