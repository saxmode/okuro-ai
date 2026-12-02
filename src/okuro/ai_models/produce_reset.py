# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro-produce D10 reset — forget the DATA of the produce abilities
#          (Recipes, data Modules, engine records, side-ledger entries, okuro's
#          ComfyUI links) so the owner can re-onboard from Discoveries. Dry run
#          by default; apply needs the dry run's token. Every item carries who
#          else uses it, computed fresh; anything another tool uses is KEPT.
#          Links and records only — a real file (a weight) is never deleted.
# index:
#   constants (kinds, verdicts, events, audit dir) · ResetRefused
#   scope:    produce_capabilities / comfy_homes
#   class UseIndex           (who else uses a path / a name — refs, units, ComfyUI files)
#   def fresh_index          (the consumer walk of model_consumers refresh=true, no write)
#   def build_plan           (the dry run: items by kind, uses, KEEP propagation, token)
#   def apply                (token-checked, owner-only, one audit record, idempotent)
#   def render_text          (the CLI's dry-run page)
# AGENT_HEADER_END -->
"""The owner-gated reset of okuro-produce's data (decision D10, 2026-10-14).

Owner rules this module enforces (memories eee26207, fc185544, 6fd846a1):

* **Nothing another tool uses is reset.** "Used" is decided per item at run
  time from a FRESH walk of the declared consumer roots (the same walk
  ``model_consumers refresh=true`` runs, without its cache write) plus every
  ComfyUI workflow / config outside okuro's code that names the item. A
  model's users are the users of the Recipe, the engine record and the
  ComfyUI links that point at it, so they share one verdict.
* **"No declared user" is not "unused".** A loader can build a path at
  runtime; the page says what was found, never that nothing uses it.
* **Links and records only.** Symlinks, ``bundle.json`` and okuro's own rows
  go; every regular file stays where it is (deleting a weight is a separate
  per-item owner go, D11).
* **Kept:** Made items, Recipe test runs, onboarding requests, the eight seed
  Modules and okuro's infrastructure (Write / See / decide engines, the
  TTS / STT built-ins — D9).
* **Apply is the owner's.** It needs the token the dry run printed; a list
  that changed since (a new user, a new item) has another token and is
  refused. It is refused from a task process, writes one audit record, and a
  second apply of the same token changes nothing.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

log = logging.getLogger("okuro.ai_models.produce_reset")

RESET, KEEP = "reset", "keep"
NO_USER = "no declared user"

#: Item kinds, in the order the page lists them and apply runs them.
KINDS = ("recipe", "module", "try_unblock", "comfy_link", "bundle", "orphan",
         "removed_engine", "offer")
KIND_LABELS = {
    "recipe": "Recipe versions (every status: draft, tested, live, retired)",
    "module": "Data Modules (made by onboarding; the 8 seed Modules stay)",
    "try_unblock": "Try released (done/live onboarding request stays, stops blocking Try)",
    "comfy_link": "ComfyUI links (okuro's links into produce engines; targets stay)",
    "bundle": "Engine records (bundle.json + links; real files stay)",
    "orphan": "Orphan engine folders (no bundle.json; links only, real files stay)",
    "removed_engine": "Ledger: removed-engine entries (.removed-engines.json)",
    "offer": "Ledger: can-get-better offers (.can-get-better.json)",
}

#: Abilities that are okuro infrastructure (D9) — never in the reset.
INFRA_ABILITIES = ("write", "see", "speak", "listen")
#: Bundle id prefixes of produce engines, for folders and links whose
#: ``bundle.json`` is already gone (ids are ``<kind>.<slug>``).
PRODUCE_ID_PREFIXES = ("image.", "video.", "audio.", "3d.")

#: recipe_events kinds written by apply.
RECIPE_EVENT = "reset"
MODULE_EVENT = "module_reset"

AUDIT_DIR = ".reset-audit"
AUDIT_SCHEMA = "okuro.produce-reset/v1"
_REMOVED = ".removed-engines.json"
_BETTER = ".can-get-better.json"
_MANIFEST_FILES = ("bundle.json", ".activation.lock")
#: Job states after which a job pinning a Recipe is history, not use.
_JOB_DONE = ("done", "failed", "cancelled")
_COMFY_EXTS = (".json", ".yaml", ".yml")
_COMFY_MAX_BYTES = 8 * 1024 * 1024


class ResetRefused(PermissionError):
    """apply refused: wrong / stale token, task process, a blocker."""


# --- scope ---------------------------------------------------------------------

def produce_capabilities() -> frozenset:
    """Bundle capabilities of the produce abilities (Draw, Film, Compose, Shape)."""
    from .abilities import ABILITIES

    return frozenset(c for a in ABILITIES if a["id"] not in INFRA_ABILITIES
                     for c in a["capabilities"])


def produce_abilities() -> frozenset:
    from .abilities import ABILITIES

    return frozenset(a["id"] for a in ABILITIES if a["id"] not in INFRA_ABILITIES)


def comfy_homes() -> list[Path]:
    """okuro's ComfyUI homes: the one the runtime runs, the default home and
    every other ``comfyui*`` home under okuro's dir (an old install keeps its
    links after a move to a new one)."""
    from okuro.db.engine import okuro_home
    from okuro.inference.comfy_install import comfy_home

    homes: list[Path] = []
    for h in [comfy_home(), okuro_home() / "comfyui", *sorted(okuro_home().glob("comfyui*"))]:
        h = Path(os.path.expanduser(str(h)))
        if (h / "models").is_dir() and h not in homes:
            homes.append(h)
    return homes


# --- who else uses it -------------------------------------------------------------

@dataclass
class Use:
    who: str
    where: str
    why: str

    def to_dict(self) -> dict:
        return {"who": self.who, "where": self.where, "why": self.why}


def _under(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


def _name_key(name: str) -> Optional[str]:
    """The normalised stem a reference and a file are compared by, or None
    when the name is too generic to identify a model on its own."""
    from .consumers import _nameable, _strip_exts, norm

    base = os.path.basename(str(name).rstrip("/"))
    if not base or not _nameable(base):
        return None
    return norm(_strip_exts(base))


class UseIndex:
    """Who uses a path or a name, from three sources:

    * ``refs`` — consumer references ``{consumer, location, model_ref,
      unit_id, abs_path}`` (a fresh consumer walk);
    * ``units`` — inventory units ``{unit_id, abs_path}`` (a path inside a
      unit is that unit; a ref resolved to it is a use);
    * ``comfy_files`` — ``(path, text)`` of ComfyUI workflows and configs
      outside okuro's code: a line naming the item, or mapping an okuro folder
      the item lives in (``okuro_dirs``), is a use.
    """

    def __init__(self, *, refs: Iterable[dict], units: Iterable[dict],
                 comfy_files: Iterable[tuple[str, str]], okuro_dirs: Iterable[str],
                 meta: Optional[dict] = None):
        self.refs = list(refs)
        self.units = [{**u, "abs_path": os.path.realpath(u["abs_path"])} for u in units]
        self.comfy = [(p, t.splitlines()) for p, t in comfy_files]
        self.okuro_dirs = [d.rstrip("/") for d in okuro_dirs if d]
        self.meta = meta or {}
        for r in self.refs:
            r["_key"] = _name_key(r.get("model_ref") or "")

    def _unit_ids(self, paths: list[str]) -> set:
        out = set()
        for u in self.units:
            for p in paths:
                if _under(p, u["abs_path"]) or _under(u["abs_path"], p):
                    out.add(u["unit_id"])
        return out

    def users(self, paths: Iterable[str] = (), names: Iterable[str] = (),
              locations: Iterable[str] = ()) -> list[dict]:
        reals = sorted({os.path.realpath(p) for p in paths if p})
        raw_names = sorted({os.path.basename(str(n).rstrip("/")) for n in names if n})
        keys = {k for k in (_name_key(n) for n in raw_names) if k}
        units = self._unit_ids(reals)
        out: dict[tuple, Use] = {}
        for r in self.refs:
            why = None
            if r.get("unit_id") and r["unit_id"] in units:
                why = f"names {r['model_ref']} (unit {r['unit_id']})"
            elif r.get("abs_path") and any(_under(os.path.realpath(r["abs_path"]), p)
                                           or _under(p, os.path.realpath(r["abs_path"]))
                                           for p in reals):
                why = f"names {r['model_ref']} (same path)"
            elif r.get("_key") and r["_key"] in keys:
                why = f"names {r['model_ref']} (same file name)"
            if why:
                out.setdefault((r["consumer"], r["location"]),
                               Use(r["consumer"], r["location"], why))
        lowered = [(n, n.lower()) for n in raw_names if _name_key(n)]
        locs = [os.path.normpath(str(x)) for x in locations if x]
        mapped = [d for d in self.okuro_dirs if any(_under(x, d) for x in locs)]
        for path, lines in self.comfy:
            for no, line in enumerate(lines, 1):
                low = line.lower()
                hit = next((n for n, ln in lowered if ln in low), None)
                why = f"ComfyUI file names {hit}" if hit else None
                if why is None:
                    d = next((d for d in mapped if d in line), None)
                    why = f"ComfyUI file maps okuro's folder {d}" if d else None
                if why:
                    out.setdefault(("comfyui", f"{path}:{no}"),
                                   Use("comfyui", f"{path}:{no}", why))
        return [u.to_dict() for u in out.values()]


def _units() -> list[dict]:
    """Inventory units with their absolute path (okuro's bundle store excluded:
    a bundle is okuro's own view of a unit, never a consumer's)."""
    from okuro.db import get_db

    from .store_scan import BUNDLE_STORE_NAME, inventory_stores

    roots = {s.name: os.path.expanduser(str(s.path)) for s in inventory_stores()
             if s.name != BUNDLE_STORE_NAME}
    out = []
    for r in get_db().fetchall("SELECT unit_id, store, rel_path FROM model_units "
                               "WHERE status != 'missing'"):
        base = roots.get(r["store"])
        if base:
            out.append({"unit_id": r["unit_id"],
                        "abs_path": os.path.join(base, str(r["rel_path"]))})
    return out


def _comfy_files(homes: Iterable[Path]) -> list[tuple[str, str]]:
    """Workflows and configs of every ComfyUI outside okuro's code: the user
    folders of okuro's own homes (other tools send work through okuro's
    ComfyUI door) and the declared consumer roots of kind workflows / yaml."""
    from okuro.fsutil import data_entries

    from .consumers import _expand, configured_roots

    dirs: list[Path] = [Path(h) / "user" for h in homes]
    for r in configured_roots():
        if r.kind in ("workflows", "yaml"):
            dirs += _expand(r.path)
    out: list[tuple[str, str]] = []
    seen: set = set()
    for d in dirs:
        # okuro.fsutil's one rule: a sidecar (cortex's .okuro-index.yaml) is
        # never read as a workflow that names a model
        files = [d] if d.is_file() else data_entries(d, suffixes=_COMFY_EXTS, recursive=True)
        for f in files:
            if f.suffix.lower() not in _COMFY_EXTS or not f.is_file() or f in seen:
                continue
            seen.add(f)
            try:
                if f.stat().st_size > _COMFY_MAX_BYTES:
                    continue
                out.append((str(f), f.read_text(errors="replace")))
            except OSError:
                continue
    return out


def fresh_index(*, root: Path, homes: list[Path]) -> UseIndex:
    """The use index at THIS moment: the consumer walk ``model_consumers
    refresh=true`` runs (``consumers.scan_all``), not its cached table, and
    without writing that table — a dry run changes nothing."""
    from . import consumers as C

    t0 = time.time()
    res = C.scan_all()
    refs: list[dict] = []
    if res.get("configured"):
        for r in res["refs"]:
            refs.append({"consumer": r.consumer, "location": f"{r.config_path}:{r.line}",
                         "model_ref": r.model_ref, "unit_id": r.unit_id,
                         "abs_path": C.absolute_for(r.model_ref, r.root) if r.root else None})
    comfy = _comfy_files(homes)
    meta = {"consumer_roots": len(res.get("roots") or []), "references": len(refs),
            "consumers": len({r["consumer"] for r in refs}), "comfy_files": len(comfy),
            "errors": res.get("errors") or [],
            "configured": bool(res.get("configured")),
            "walked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "seconds": round(time.time() - t0, 1)}
    if not res.get("configured"):
        meta["note"] = res.get("reason")
    return UseIndex(refs=refs, units=_units(), comfy_files=comfy,
                    okuro_dirs=[str(root)] + [str(h / "models") for h in homes], meta=meta)


# --- the plan ----------------------------------------------------------------------

def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _abs_target(link: Path) -> str:
    return os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(link)))


def _dir_contents(d: Path) -> tuple[list[dict], list[str]]:
    """``(remove, keep)`` of an engine folder: every symlink and okuro's
    manifest files go (``{path, target?}``); every other regular file stays."""
    remove: list[dict] = []
    keep: list[str] = []
    for dirpath, dirs, files in os.walk(d, followlinks=False):
        for name in sorted(files + [x for x in dirs if os.path.islink(os.path.join(dirpath, x))]):
            p = os.path.join(dirpath, name)
            if os.path.islink(p):
                remove.append({"path": p, "target": os.readlink(p)})
            elif os.path.dirname(p) == str(d) and name in _MANIFEST_FILES:
                remove.append({"path": p})
            else:
                keep.append(p)
        dirs[:] = [x for x in dirs if not os.path.islink(os.path.join(dirpath, x))]
    return remove, keep


def _engine_paths(bundle_dir: Path) -> tuple[list[str], list[str]]:
    """Physical paths and file names an engine folder holds or links to
    (dangling links included: the path they name is still a model path)."""
    paths, names = [], []
    for dirpath, dirs, files in os.walk(bundle_dir, followlinks=False):
        for name in files + dirs:
            p = os.path.join(dirpath, name)
            if os.path.islink(p):
                tgt = _abs_target(Path(p))
                paths.append(os.path.realpath(tgt) if os.path.exists(tgt) else tgt)
                names += [name, os.path.basename(tgt)]
            elif os.path.isfile(p) and name not in _MANIFEST_FILES:
                paths.append(os.path.realpath(p))
                names.append(name)
    return paths, names


def _item(kind: str, item_id: str, *, detail: str = "", paths=(), names=(), remove=(),
          keep_files=(), uses=(), links: Optional[dict] = None) -> dict:
    return {"kind": kind, "id": item_id, "detail": detail, "uses": list(uses),
            "held_by": [], "remove": list(remove), "keep_files": list(keep_files),
            "verdict": RESET, "_paths": list(paths), "_names": list(names),
            "_links": links or {}}


def _references_now(recipe_id: str, version: int, *, db, tasks_dir) -> list[dict]:
    """Uses of a Recipe version that are LIVE work, never history: a job not
    finished, an open gate of a task in flight. Test runs and Made items stay
    (they are kept, not users)."""
    from .recipes import draft_references

    out = []
    for r in draft_references(recipe_id, version, db=db, tasks_dir=tasks_dir):
        if r["kind"] in ("make_job", "job") and r.get("state") in _JOB_DONE:
            continue
        if r["kind"] in ("test_run", "made_item"):
            continue
        out.append({"who": "okuro", "where": f"{r['kind']} {r['id']}",
                    "why": f"in use now: {r['text']}"})
    return out


def build_plan(*, db=None, root: Optional[Path] = None, homes: Optional[list[Path]] = None,
               index: Optional[UseIndex] = None, tasks_dir: Optional[Path] = None,
               in_use: Optional[Callable[[str], bool]] = None) -> dict:
    """The dry run. Writes nothing. Returns ``{items, skipped, blockers,
    token, counts, index}``; each item ``{kind, id, detail, verdict, uses,
    held_by, remove, keep_files}``."""
    from . import recipes as R
    from .bundle import bundles_root, scan_bundles
    from .space import _in_use_now, adopted_paths, engine_files

    if db is None:
        from okuro.db import get_db

        db = get_db()
    base = Path(root) if root is not None else bundles_root()
    homes = list(homes) if homes is not None else comfy_homes()
    index = index if index is not None else fresh_index(root=base, homes=homes)
    in_use = in_use or _in_use_now
    caps = produce_capabilities()
    abilities = produce_abilities()

    bundles = {b.id: b for b in scan_bundles(base)}
    produce = {bid: b for bid, b in bundles.items() if b.capability in caps}
    infra_keys: dict = {}
    for bid, b in bundles.items():
        if bid not in produce:
            for f in engine_files(b.path):
                infra_keys.setdefault(f["key"], bid)
    tombs = _load_json(base / _REMOVED)
    better = _load_json(base / _BETTER)

    def produce_id(bid: str) -> bool:
        if bid in bundles:
            return bid in produce
        t = tombs.get(bid) or {}
        if t.get("capability") or t.get("ability"):
            return t.get("capability") in caps or t.get("ability") in abilities
        return bid.startswith(PRODUCE_ID_PREFIXES)

    items: list[dict] = []
    skipped: list[dict] = []

    # Engine records
    for bid, b in sorted(produce.items()):
        paths, names = _engine_paths(b.path)
        remove, keep = _dir_contents(b.path)
        uses = index.users(paths, names, [str(b.path)])
        shared = sorted({infra_keys[f["key"]] for f in engine_files(b.path)
                         if f["key"] in infra_keys})
        uses += [{"who": "okuro infrastructure", "where": s,
                  "why": "an infrastructure engine shares a file"} for s in shared]
        if in_use(bid):
            uses.append({"who": "okuro", "where": bid, "why": "working right now"})
        items.append(_item("bundle", bid, detail=f"{b.capability}", paths=paths,
                           names=names, remove=remove, keep_files=keep, uses=uses))

    # Orphan folders
    for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if (d / "bundle.json").exists() or not produce_id(d.name):
            continue
        paths, names = _engine_paths(d)
        remove, keep = _dir_contents(d)
        if not remove:
            skipped.append({"kind": "orphan", "id": d.name,
                            "why": f"no bundle.json, no links — only {len(keep)} real "
                                   "file(s), which stay (a weight goes only on its own owner go)"})
            continue
        items.append(_item("orphan", d.name, detail="no bundle.json", paths=paths,
                           names=names, remove=remove, keep_files=keep,
                           uses=index.users(paths, names, [str(d)])))

    # Recipes
    modules = {m["id"]: m for m in R.list_modules(db=db)}

    def recipe_in_scope(r: dict) -> bool:
        m = modules.get(r["module"])
        if m is not None and m["id"] in INFRA_ABILITIES:
            return False
        if m is not None and m.get("capabilities"):
            return bool(set(m["capabilities"]) & caps)
        return produce_id(r["model_ref"])

    for r in R.list_recipes(db=db):
        if not recipe_in_scope(r):
            continue
        ref = r["model_ref"]
        if ref in bundles:
            paths, names = _engine_paths(bundles[ref].path)
        else:
            paths = adopted_paths((tombs.get(ref) or {}).get("adopted_from"))
            names = [os.path.basename(p) for p in paths]
        comps = r.get("components") or {}
        names += [str(v) for v in (comps.values() if isinstance(comps, dict) else comps)]
        uses = index.users(paths, names)
        uses += _references_now(r["id"], r["version"], db=db, tasks_dir=tasks_dir)
        items.append(_item("recipe", f"{r['id']} v{r['version']}",
                           detail=f"{r['status']} · {r['runner']}", paths=paths, names=names,
                           remove=[{"recipe_id": r["id"], "version": r["version"]}],
                           uses=uses, links={"model_ref": ref, "module": r["module"]}))

    # Data Modules
    for mid, m in sorted(modules.items()):
        if R.is_seed(mid) or not (set(m.get("capabilities") or []) & caps):
            continue
        items.append(_item("module", mid, detail=f"{m['status']} · output "
                           f"{(m.get('output') or {}).get('type')}",
                           remove=[{"module": mid}]))

    # Ledgers
    for tid, t in sorted(tombs.items()):
        if not (t.get("capability") in caps or t.get("ability") in abilities):
            continue
        paths = adopted_paths(t.get("adopted_from"))
        items.append(_item("removed_engine", tid, detail=f"{t.get('ability')}",
                           paths=paths, names=[os.path.basename(p) for p in paths],
                           remove=[{"ledger": _REMOVED, "key": tid}],
                           uses=index.users(paths, [os.path.basename(p) for p in paths])))
    for oid, o in sorted((better.get("offers") or {}).items()):
        if o.get("ability") not in abilities:
            continue
        items.append(_item("offer", oid, detail=f"replaces {o.get('replaces') or '—'}",
                           remove=[{"ledger": _BETTER, "key": oid}]))

    # ComfyUI links
    for home in homes:
        models = Path(home) / "models"
        for dirpath, dirs, files in os.walk(models, followlinks=False):
            for name in sorted(files + dirs):
                p = Path(dirpath) / name
                if not p.is_symlink():
                    continue
                tgt = _abs_target(p)
                rel_folder = p.relative_to(models)
                exposed = str(Path(*rel_folder.parts[1:])) if len(rel_folder.parts) > 1 \
                    else name
                if not _under(tgt, str(base)):
                    skipped.append({"kind": "comfy_link", "id": str(p),
                                    "why": f"not an okuro engine link (-> {tgt}); left alone"})
                    continue
                bid = Path(tgt).relative_to(base).parts[0]
                if not produce_id(bid):
                    skipped.append({"kind": "comfy_link", "id": str(p),
                                    "why": f"links an infrastructure engine ({bid})"})
                    continue
                real = os.path.realpath(p) if p.exists() else tgt
                items.append(_item(
                    "comfy_link", str(p),
                    detail=f"{rel_folder.parts[0]}/{exposed} -> {bid}"
                           + ("" if p.exists() else " (dangling)"),
                    paths=[real], names=[exposed, os.path.basename(tgt)],
                    remove=[{"path": str(p), "target": os.readlink(p)}],
                    uses=index.users([real], [exposed, os.path.basename(tgt)], [str(p)]),
                    links={"bundle": bid}))
            dirs[:] = [x for x in dirs if not (Path(dirpath) / x).is_symlink()]

    _propagate(items)
    _try_unblocks(items, db=db, bundles=produce)

    for it in items:
        it["verdict"] = KEEP if (it["uses"] or it["held_by"]) else RESET
    order = {k: n for n, k in enumerate(KINDS)}
    items.sort(key=lambda i: (order[i["kind"]], i["id"]))
    blockers = _blockers(db)
    plan = {"items": [{k: v for k, v in i.items() if not k.startswith("_")} for i in items],
            "skipped": skipped, "blockers": blockers,
            "bundles_root": str(base), "homes": [str(h) for h in homes],
            "index": index.meta}
    plan["token"] = plan_token(plan)
    plan["counts"] = {k: {RESET: sum(1 for i in plan["items"]
                                     if i["kind"] == k and i["verdict"] == RESET),
                          KEEP: sum(1 for i in plan["items"]
                                    if i["kind"] == k and i["verdict"] == KEEP)}
                      for k in KINDS}
    return plan


def _propagate(items: list[dict]) -> None:
    """Spread a KEEP to what removing the other items would break, to a fixed
    point: a kept link keeps its engine; a kept engine keeps its links and
    Recipes; a kept Recipe keeps its engine and its data Module."""
    bundles = {i["id"]: i for i in items if i["kind"] in ("bundle", "orphan")}
    links = [i for i in items if i["kind"] == "comfy_link"]
    recipes = [i for i in items if i["kind"] == "recipe"]
    modules = {i["id"]: i for i in items if i["kind"] == "module"}

    def kept(i: dict) -> bool:
        return bool(i["uses"] or i["held_by"])

    def hold(target: Optional[dict], why: str) -> bool:
        if target is None or why in target["held_by"]:
            return False
        target["held_by"].append(why)
        return True

    changed = True
    while changed:
        changed = False
        for ln in links:
            b = bundles.get(ln["_links"]["bundle"])
            if kept(ln) and b is not None:
                changed |= hold(b, f"its ComfyUI link {ln['id']} is kept")
            if b is not None and kept(b):
                changed |= hold(ln, f"its engine record {b['id']} is kept")
        for r in recipes:
            b = bundles.get(r["_links"]["model_ref"])
            if b is not None and kept(b):
                changed |= hold(r, f"its engine record {b['id']} is kept")
            if kept(r):
                changed |= hold(b, f"its Recipe {r['id']} is kept")
                changed |= hold(modules.get(r["_links"]["module"]),
                                f"its Recipe {r['id']} is kept")


def _try_unblocks(items: list[dict], *, db, bundles: dict) -> None:
    """A done/live onboarding request keeps its Try ("Queued — okuro will
    prepare it") forever: judgement._decisions holds the last ``try`` while
    its request went live. For a model whose engine or data Module this reset
    removes, one ``reset`` decision row releases it — the request row stays."""
    from .judgement import _decisions

    try:
        reqs = db.fetchall("SELECT id, catalog_id, status, outcome, target_module "
                           "FROM model_onboarding_requests WHERE status = 'done' "
                           "AND outcome = 'live'")
    except Exception:  # noqa: BLE001 — no requests table on this store
        return
    last = _decisions(db)
    by_catalog: dict[str, list[dict]] = {}
    for b in bundles.values():
        cid = (b.source or {}).get("catalog_id")
        if cid:
            by_catalog.setdefault(cid, []).append(
                next(i for i in items if i["kind"] == "bundle" and i["id"] == b.id))
    modules = {i["id"]: i for i in items if i["kind"] == "module"}
    seen: set = set()
    for r in reqs:
        cid = r["catalog_id"]
        dec = last.get(cid) or {}
        if cid in seen or dec.get("decision") != "try" or dec.get("request_id") != r["id"]:
            continue
        seen.add(cid)
        linked = by_catalog.get(cid, []) + ([modules[r["target_module"]]]
                                            if r["target_module"] in modules else [])
        if not linked:
            continue
        it = _item("try_unblock", cid, detail=f"request {r['id']} (done, live) stays",
                   remove=[{"catalog_id": cid, "request_id": r["id"]}])
        for ln in linked:
            if ln["uses"] or ln["held_by"]:
                it["held_by"].append(f"{ln['kind']} {ln['id']} is kept")
        items.append(it)


def _blockers(db) -> list[str]:
    """What stops an apply as a whole: an onboarding run in flight."""
    from .onboarding import CLOSED

    try:
        rows = db.fetchall("SELECT id, catalog_id, status FROM model_onboarding_requests "
                           f"WHERE status NOT IN ({','.join('?' * len(CLOSED))})",
                           tuple(CLOSED))
    except Exception:  # noqa: BLE001
        return []
    return [f"onboarding request {r['id']} ({r['catalog_id']}) is {r['status']}"
            for r in rows]


def plan_token(plan: dict) -> str:
    """A digest of exactly what apply would do: every item's verdict and the
    paths / rows it removes, plus the blockers. Any change = another token."""
    body = [[i["kind"], i["id"], i["verdict"],
             sorted(json.dumps(x, sort_keys=True) for x in i["remove"])]
            for i in plan["items"]]
    raw = json.dumps({"items": body, "blockers": plan["blockers"]}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# --- apply ---------------------------------------------------------------------------

def _audits(base: Path) -> list[Path]:
    from okuro.fsutil import data_entries

    return data_entries(base / AUDIT_DIR, suffixes=(".json",))


def _audit_for(base: Path, token: str) -> Optional[Path]:
    return next((p for p in _audits(base) if p.stem.endswith(f"-{token}")), None)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str))
    tmp.replace(path)


def apply(token: str, *, db=None, root: Optional[Path] = None,
          homes: Optional[list[Path]] = None, index: Optional[UseIndex] = None,
          tasks_dir: Optional[Path] = None, in_use: Optional[Callable[[str], bool]] = None,
          actor: Optional[str] = None, surface: str = "cli",
          env: Optional[Mapping[str, str]] = None) -> dict:
    """Reset every RESET item of a FRESH plan whose token is ``token``.

    Refused (:class:`ResetRefused`) from a task process, from a surface that
    is not the owner's, for a token that is not the fresh plan's, and while a
    blocker holds. A token already applied returns ``already_applied`` and
    changes nothing. Writes one audit record under the bundle store."""
    from okuro.orchestrator.product_guard import task_marker

    from .bundle import bundles_root
    from .recipes import OWNER_SURFACES

    marker = task_marker(env)
    if marker:
        raise ResetRefused(f"the produce reset is the owner's action — refused from a task "
                           f"process ({marker})")
    if surface not in OWNER_SURFACES:
        raise ResetRefused(f"{surface!r} is not an owner surface")
    base = Path(root) if root is not None else bundles_root()
    token = str(token or "").strip()
    done = _audit_for(base, token) if token else None
    if done is not None:
        return {"applied": False, "already_applied": True, "audit": str(done), "token": token}
    if db is None:
        from okuro.db import get_db

        db = get_db()
    plan = build_plan(db=db, root=base, homes=homes, index=index, tasks_dir=tasks_dir,
                      in_use=in_use)
    if plan["token"] != token:
        raise ResetRefused(f"the list changed since that dry run (token {token or '—'}, now "
                           f"{plan['token']}) — nothing reset; run the dry run again and "
                           "read the new list")
    if plan["blockers"]:
        raise ResetRefused("nothing reset — " + "; ".join(plan["blockers"])
                           + " (an onboarding in flight must end first)")
    todo = [i for i in plan["items"] if i["verdict"] == RESET]
    who = actor or _whoami()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    results: list[dict] = []
    error = None
    try:
        _apply_db(todo, db=db, token=token, actor=who, surface=surface, results=results)
        for it in todo:
            if it["kind"] in ("comfy_link", "bundle", "orphan"):
                results.append(_apply_files(it, base))
        _apply_ledgers(todo, base, results)
    except Exception as exc:  # noqa: BLE001 — recorded, then raised
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record = {"schema": AUDIT_SCHEMA, "token": token, "actor": who, "surface": surface,
                  "applied_at": started,
                  "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "error": error, "bundles_root": str(base), "homes": plan["homes"],
                  "index": plan["index"], "counts": plan["counts"],
                  "kept": [{"kind": i["kind"], "id": i["id"], "uses": i["uses"],
                            "held_by": i["held_by"]}
                           for i in plan["items"] if i["verdict"] == KEEP],
                  "results": results}
        path = base / AUDIT_DIR / f"{started.replace(':', '')}-{token}.json"
        _save_json(path, record)
    _invalidate()
    log.info("produce reset %s applied by %s: %d items, audit %s", token, who, len(todo), path)
    return {"applied": True, "already_applied": False, "token": token, "audit": str(path),
            "results": results}


def _whoami() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return "unknown"


def _apply_db(todo: list[dict], *, db, token: str, actor: str, surface: str,
              results: list[dict]) -> None:
    """Recipes, data Modules and Try releases — one transaction, with the
    recipe store's own event rows (the full row is in the audit record)."""
    from .judgement import RESET_DECISION
    from .recipes import _module_event, owner_token

    ref = owner_token(surface)
    with db.write():
        for it in todo:
            if it["kind"] == "recipe":
                for x in it["remove"]:
                    row = db.fetchone("SELECT * FROM recipes WHERE id = ? AND version = ?",
                                      (x["recipe_id"], x["version"]))
                    if row is None:
                        results.append({"kind": "recipe", "id": it["id"], "done": "already gone"})
                        continue
                    snap = dict(row)
                    db.execute("DELETE FROM recipes WHERE id = ? AND version = ?",
                               (x["recipe_id"], x["version"]))
                    db.execute("INSERT INTO recipe_events (recipe_id, version, kind, "
                               "decision_ref, actor, surface, decision) VALUES "
                               "(?, ?, ?, ?, ?, ?, ?)",
                               (x["recipe_id"], x["version"], RECIPE_EVENT, ref, actor,
                                surface, json.dumps({"token": token,
                                                     "status": snap.get("status")})))
                    results.append({"kind": "recipe", "id": it["id"], "done": "deleted",
                                    "snapshot": snap})
            elif it["kind"] == "module":
                mid = it["remove"][0]["module"]
                row = db.fetchone("SELECT * FROM modules WHERE id = ?", (mid,))
                if row is None:
                    results.append({"kind": "module", "id": mid, "done": "already gone"})
                    continue
                db.execute("DELETE FROM modules WHERE id = ?", (mid,))
                _module_event(db, mid, MODULE_EVENT, ref, actor, surface, {"token": token})
                results.append({"kind": "module", "id": mid, "done": "deleted",
                                "snapshot": dict(row)})
            elif it["kind"] == "try_unblock":
                x = it["remove"][0]
                db.execute("INSERT INTO model_discovery_decisions (catalog_id, decision, "
                           "triggers, request_id) VALUES (?, ?, '[]', ?)",
                           (x["catalog_id"], RESET_DECISION, x["request_id"]))
                results.append({"kind": "try_unblock", "id": x["catalog_id"],
                                "done": "released", "request_id": x["request_id"]})


def _apply_files(it: dict, base: Path) -> dict:
    """Unlink exactly the links / manifest files the plan named — each only
    while it is still what the plan saw — then drop folders left empty. A
    regular file other than okuro's manifest is never touched."""
    out = {"kind": it["kind"], "id": it["id"], "removed": [], "unchanged": [],
           "kept_files": it["keep_files"]}
    for x in it["remove"]:
        p = Path(x["path"])
        if "target" in x:
            if p.is_symlink() and os.readlink(p) == x["target"]:
                p.unlink()
                out["removed"].append(x)
            else:
                out["unchanged"].append({**x, "why": "not the link the plan saw"})
        elif p.name in _MANIFEST_FILES and p.is_file() and not p.is_symlink():
            if p.name == "bundle.json":
                out["manifest"] = _load_json(p)
            p.unlink()
            out["removed"].append(x)
        else:
            out["unchanged"].append({**x, "why": "gone or not okuro's manifest"})
    if it["kind"] in ("bundle", "orphan"):
        d = base / it["id"]
        if d.is_dir():
            for dirpath, _dirs, _files in os.walk(d, topdown=False):
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass
        out["folder_left"] = d.exists()
    return out


def _apply_ledgers(todo: list[dict], base: Path, results: list[dict]) -> None:
    removed = [i for i in todo if i["kind"] == "removed_engine"]
    offers = [i for i in todo if i["kind"] == "offer"]
    if removed:
        data = _load_json(base / _REMOVED)
        for it in removed:
            entry = data.pop(it["id"], None)
            results.append({"kind": "removed_engine", "id": it["id"],
                            "done": "deleted" if entry is not None else "already gone",
                            "snapshot": entry})
        _save_json(base / _REMOVED, data)
    if offers:
        data = _load_json(base / _BETTER)
        for it in offers:
            entry = (data.get("offers") or {}).pop(it["id"], None)
            results.append({"kind": "offer", "id": it["id"],
                            "done": "deleted" if entry is not None else "already gone",
                            "snapshot": entry})
        _save_json(base / _BETTER, data)


def _invalidate() -> None:
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass


# --- the page ------------------------------------------------------------------------

def _uses_text(it: dict) -> str:
    if it["uses"]:
        u = it["uses"][0]
        more = f" (+{len(it['uses']) - 1} more)" if len(it["uses"]) > 1 else ""
        return f"used by {u['who']} — {u['where']} ({u['why']}){more}"
    if it["held_by"]:
        return it["held_by"][0]
    return NO_USER


def render_text(plan: dict) -> str:
    """The dry-run page: one block per kind, one line per item, then the token."""
    idx = plan.get("index") or {}
    lines = ["DRY RUN — okuro-produce reset (D10). Nothing was changed.",
             f"Use check: {idx.get('references', '?')} references from "
             f"{idx.get('consumers', '?')} consumers in {idx.get('consumer_roots', '?')} "
             f"declared roots, {idx.get('comfy_files', '?')} ComfyUI files; walked "
             f"{idx.get('walked_at', 'now')}.",
             "KEEP = another tool or project uses it, or a kept item needs it. "
             f"\"{NO_USER}\" = nothing declared names it; a program can still load it "
             "by a path it builds at runtime.", ""]
    for err in idx.get("errors") or []:
        lines.append(f"  ! consumer walk: {err}")
    if idx.get("note"):
        lines.append(f"  ! {idx['note']}")
    for kind in KINDS:
        rows = [i for i in plan["items"] if i["kind"] == kind]
        if not rows:
            continue
        c = plan["counts"][kind]
        lines.append(f"== {KIND_LABELS[kind]} — reset {c[RESET]}, keep {c[KEEP]}")
        for i in rows:
            tag = "RESET" if i["verdict"] == RESET else "KEEP "
            lines.append(f"  {tag} {i['id']}  [{i['detail']}]")
            lines.append(f"        {_uses_text(i)}")
            if i["verdict"] == RESET and i["keep_files"]:
                lines.append(f"        real files stay: {len(i['keep_files'])} "
                             f"(e.g. {i['keep_files'][0]})")
        lines.append("")
    if plan["skipped"]:
        lines.append(f"== Not okuro-produce, left alone — {len(plan['skipped'])}")
        lines += [f"  {s['id']}  ({s['why']})" for s in plan["skipped"]]
        lines.append("")
    total = sum(c[RESET] for c in plan["counts"].values())
    kept = sum(c[KEEP] for c in plan["counts"].values())
    lines.append(f"Total: reset {total}, keep {kept}. Weight files: none deleted.")
    if plan["blockers"]:
        lines.append("BLOCKED — apply is refused while: " + "; ".join(plan["blockers"]))
    lines.append(f"Token: {plan['token']}")
    lines.append(f"Apply exactly this list: okuro produce reset --apply --token {plan['token']}")
    return "\n".join(lines)


__all__ = [
    "RESET", "KEEP", "NO_USER", "KINDS", "KIND_LABELS", "INFRA_ABILITIES",
    "RECIPE_EVENT", "MODULE_EVENT", "AUDIT_DIR", "ResetRefused",
    "produce_capabilities", "produce_abilities", "comfy_homes", "UseIndex", "fresh_index",
    "build_plan", "plan_token", "apply", "render_text",
]
