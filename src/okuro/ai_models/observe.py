# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: READ-ONLY model stores found automatically (store tier `observe`)
#          and the ONE guard every destructive model path asks before it acts.
#          Observe roots: the HF cache, the dirs ComfyUI installs read through
#          extra_model_paths.yaml, model mounts of running docker containers.
#          They are scanned and identified like any store, and are NEVER a
#          recycle, space-cleanup, auto-remove or pull target.
# index:
#   CONFIG_KEY / ENV_AUTO / ENV_ROOTS          (switches)
#   class Root                                 (one candidate root + why kept/skipped)
#   def hf_cache_candidates                    (HF_HUB_CACHE / HF_HOME / ~/.cache)
#   def comfyui_candidates                     (extra_model_paths.yaml, mounts mapped)
#   def docker_candidates                      (docker inspect, readable mounts only)
#   def discover / def observe_stores          (overlap-filtered, cached)
#   RULED_PROTECTED_CONSUMERS / def guarded_consumers
#   def guard_reason                           (None = may act; else the refusal)
# AGENT_HEADER_END -->
"""Read-only stores okuro finds on its own, and the guard over destructive paths.

**Why a tier and not more declared stores.** Stores used to be a hand-declared
list, so a 17 GB HF cache and the dirs other installs read were invisible
(audit 059a82c4 §2). Declaring them as ordinary stores would have made their
units "no known use → recycle" candidates and possible pull destinations
(critique ae03c32a L5) — and those dirs belong to other programs. So an
auto-found root gets tier ``observe``: scanned, identified, reconciled, shown;
never moved, deleted, cleaned up or written into.

**Overlap.** A candidate inside (or equal to) a declared store is already
walked by that store and is skipped; a candidate that CONTAINS a declared store
is skipped too (its walk would count that store twice). Between candidates the
outermost wins. Every skip is kept with its reason, so "why is X not observed"
has an answer.

**The guard.** ``guard_reason`` is the one predicate the recycle bin, the
"not used" list, engine removal and the pull destination ask. It refuses for
(1) anything under an observe root, (2) any unit ANY tool references — a
resolved consumer row of any tier, or an unresolved reference of a guarded
consumer that names it. (2) is deliberately wider than the PROTECTED tier:
the owner's protection ruling names more tools than the config's
``protected_consumers`` does, and the tool tags the rest ACTIVE. Blocking on
any reference covers the whole ruling without a list of tool names in code.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.observe")

#: ``conventions.ai_models.observe``: ``{auto: bool (default true),
#: docker: bool (default true), comfyui_configs: [path], guard_consumers: [name]}``.
CONFIG_KEY = "ai_models.observe"
#: "0" turns auto-discovery off, "1" forces it on (even with env-declared stores).
ENV_AUTO = "OKURO_OBSERVE_AUTO"
#: JSON list of ``{name, path}`` — used INSTEAD of auto-discovery (tests, one-off runs).
ENV_ROOTS = "OKURO_OBSERVE_ROOTS"
TIER = "observe"
CACHE_TTL_S = 600.0

#: A mount whose host or container path names one of these holds models.
_MODEL_PATH_RE = re.compile(
    r"(^|/)(models?|huggingface|hf|hub|checkpoints?|weights|ollama|"
    r"diffusion_models|loras?|ckpts?)(/|$)", re.I)



# --- config ------------------------------------------------------------------


def _cfg() -> dict:
    try:
        from okuro.yu.conventions import get_convention

        v = get_convention(CONFIG_KEY, {}) or {}
        return v if isinstance(v, dict) else {}
    except Exception:  # noqa: BLE001 — config must never take okuro down
        return {}


def _truthy(v: str) -> bool:
    return v.strip().lower() not in ("", "0", "false", "no", "off")


def auto_enabled() -> bool:
    """Is auto-discovery on? Env override, then config (default ON).

    Stores declared through ``OKURO_MODEL_STORES`` (tests, one-off runs) turn
    it OFF unless ``OKURO_OBSERVE_AUTO=1``: such a run describes its own
    stores and must not pick up this machine's caches behind its back.
    """
    env = os.environ.get(ENV_AUTO)
    if env is not None:
        return _truthy(env)
    from .store_scan import ENV_KEY

    if os.environ.get(ENV_KEY):
        return False
    return bool(_cfg().get("auto", True))


# --- candidates ----------------------------------------------------------------


@dataclass
class Root:
    """One candidate root and, when it is not used, why."""

    name: str
    path: str
    source: str               # hf-cache | comfyui:<file> | docker:<container> | declared | env
    skipped: Optional[str] = None
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"name": self.name, "path": self.path, "source": self.source,
                "skipped": self.skipped, **({"detail": self.detail} if self.detail else {})}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "root"


def hf_cache_candidates(env: Optional[dict] = None) -> list[Root]:
    """The HF hub cache: ``HF_HUB_CACHE``, ``HF_HOME/hub``, ``~/.cache/huggingface/hub``."""
    env = os.environ if env is None else env
    paths: list[str] = []
    if env.get("HF_HUB_CACHE"):
        paths.append(env["HF_HUB_CACHE"])
    if env.get("HF_HOME"):
        paths.append(os.path.join(env["HF_HOME"], "hub"))
    paths.append(os.path.join(env.get("HOME") or os.path.expanduser("~"),
                              ".cache", "huggingface", "hub"))
    out, seen = [], set()
    for p in paths:
        p = os.path.expanduser(p)
        if p in seen:
            continue
        seen.add(p)
        out.append(Root("hf-cache", p, "hf-cache"))
    return out


def _compose_mounts(yaml_path: Path) -> list[tuple[str, str]]:
    """``(host, container)`` bind mounts from a docker-compose file next to it."""
    import yaml

    out: list[tuple[str, str]] = []
    for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        f = yaml_path.parent / name
        if not f.is_file():
            continue
        try:
            data = yaml.safe_load(f.read_text()) or {}
        except Exception:  # noqa: BLE001 — a broken compose file is not our failure
            continue
        for svc in (data.get("services") or {}).values():
            for v in (svc or {}).get("volumes") or []:
                host = cont = None
                if isinstance(v, str) and ":" in v:
                    parts = v.split(":")
                    host, cont = parts[0], parts[1]
                elif isinstance(v, dict):
                    host, cont = v.get("source"), v.get("target")
                if not host or not cont:
                    continue
                if not host.startswith(("/", "~", ".")):
                    continue          # a named volume, not a host path
                host = os.path.expanduser(host)
                if not os.path.isabs(host):
                    host = os.path.normpath(str(f.parent / host))
                out.append((host.rstrip("/"), cont.rstrip("/")))
    return out


def _to_host(path: str, mounts: Iterable[tuple[str, str]]) -> str:
    for host, cont in sorted(mounts, key=lambda m: -len(m[1])):
        if path == cont or path.startswith(cont + "/"):
            return host + path[len(cont):]
    return path


def _comfy_configs() -> list[tuple[Path, list[tuple[str, str]]]]:
    """Every extra_model_paths.yaml okuro knows of, with its mount mappings."""
    found: list[tuple[Path, list[tuple[str, str]]]] = []
    try:
        from okuro.inference.comfy_install import comfy_home

        own = comfy_home() / "extra_model_paths.yaml"
        if own.is_file():
            found.append((own, []))
    except Exception:  # noqa: BLE001
        pass
    try:
        from okuro.ai_models.consumers import _expand, configured_roots

        for r in configured_roots():
            if not str(r.path).endswith("extra_model_paths.yaml"):
                continue
            for p in _expand(r.path):
                if p.is_file():
                    found.append((p, [r.mount] if r.mount else []))
    except Exception as exc:  # noqa: BLE001
        log.debug("consumer roots unreadable for comfyui configs: %s", exc)
    for extra in _cfg().get("comfyui_configs") or []:
        p = Path(os.path.expanduser(str(extra)))
        if p.is_file():
            found.append((p, []))
    out, seen = [], set()
    for p, mounts in found:
        rp = os.path.realpath(p)
        if rp in seen:
            continue
        seen.add(rp)
        out.append((p, mounts + _compose_mounts(p)))
    return out


def comfyui_candidates(configs: Optional[list[tuple[Path, list[tuple[str, str]]]]] = None
                       ) -> list[Root]:
    """Model dirs ComfyUI installs read, mapped from container to host paths."""
    import yaml

    configs = _comfy_configs() if configs is None else configs
    out: list[Root] = []
    for cfg_path, mounts in configs:
        try:
            data = yaml.safe_load(Path(cfg_path).read_text()) or {}
        except Exception as exc:  # noqa: BLE001
            log.debug("unreadable %s: %s", cfg_path, exc)
            continue
        owner = _slug(Path(cfg_path).parent.name)
        if not isinstance(data, dict):
            continue
        for section, spec in data.items():
            if not isinstance(spec, dict):
                continue
            base = str(spec.get("base_path") or "").strip()
            if not base:
                continue
            if not os.path.isabs(os.path.expanduser(base)):
                base = str(Path(cfg_path).parent / base)
            base = os.path.expanduser(base).rstrip("/")
            subs: list[str] = []
            for k, v in spec.items():
                if k in ("base_path", "is_default") or v is None:
                    continue
                for line in str(v).splitlines():
                    line = line.strip()
                    if line:
                        subs.append(line)
            # One root per base_path (its category dirs live inside it), plus
            # any category that points OUTSIDE the base. Names derive from the
            # section (and the category dir when outside), never from an order:
            # a store name is part of every unit id and must be stable.
            dirs = [(base, f"comfyui-{owner}-{_slug(section)}")]
            for sub in subs:
                d = os.path.normpath(os.path.join(base, sub))
                if not _under(d, base):
                    dirs.append((d, f"comfyui-{owner}-{_slug(section)}-{_slug(sub)}"))
            for d, name in dirs:
                host = _to_host(d, mounts)
                out.append(Root(name, host, f"comfyui:{cfg_path}",
                                detail={"section": section, "container_path": d}
                                if host != d else {"section": section}))
    return out


def _docker_inspect(run: Callable = subprocess.run, timeout: float = 5.0) -> list[dict]:
    """``docker inspect`` of every running container — read-only, fail-soft."""
    exe = shutil.which("docker")
    if not exe:
        return []
    try:
        ids = run([exe, "ps", "-q"], capture_output=True, text=True,
                  timeout=timeout, check=False).stdout.split()
        if not ids:
            return []
        res = run([exe, "inspect", *ids], capture_output=True, text=True,
                  timeout=timeout, check=False)
        return json.loads(res.stdout or "[]")
    except Exception as exc:  # noqa: BLE001 — no daemon, no permission: nothing found
        log.debug("docker inspect unavailable: %s", exc)
        return []


def docker_candidates(inspect: Optional[list[dict]] = None) -> list[Root]:
    """Host dirs mounted into running containers whose path names models."""
    if inspect is None:
        if not bool(_cfg().get("docker", True)):
            return []
        inspect = _docker_inspect()
    out: list[Root] = []
    for c in inspect or []:
        cname = str(c.get("Name") or "").lstrip("/") or str(c.get("Id", ""))[:12]
        for m in c.get("Mounts") or []:
            src = str(m.get("Source") or "")
            dst = str(m.get("Destination") or "")
            if not src or not (_MODEL_PATH_RE.search(dst) or _MODEL_PATH_RE.search(src)):
                continue
            r = Root(f"docker-{_slug(cname)}-{_slug(os.path.basename(dst) or 'root')}",
                     src, f"docker:{cname}",
                     detail={"container_path": dst, "type": m.get("Type")})
            if not os.path.isdir(src):
                r.skipped = "not a directory (a file mount)" if os.path.exists(src) \
                    else "not readable without root" if m.get("Type") == "volume" \
                    else "does not exist on the host"
            out.append(r)
    return out


def _env_roots() -> Optional[list[Root]]:
    raw = os.environ.get(ENV_ROOTS)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("%s is not valid JSON — ignoring", ENV_ROOTS)
        return None
    out = []
    for e in data if isinstance(data, list) else []:
        if isinstance(e, dict) and e.get("path"):
            out.append(Root(str(e.get("name") or _slug(Path(str(e["path"])).name)),
                            os.path.expanduser(str(e["path"])), "env"))
    return out


# --- discovery -------------------------------------------------------------------


def _under(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("/") + os.sep)


def _filter(cands: list[Root], declared: list[tuple[str, str]]) -> list[Root]:
    """Mark candidates skipped by existence, readability and overlap; name them uniquely."""
    kept: list[tuple[str, Root]] = []
    for r in cands:
        if r.skipped:
            continue
        if not os.path.isdir(r.path):
            r.skipped = "does not exist"
            continue
        if not os.access(r.path, os.R_OK | os.X_OK):
            r.skipped = "not readable without root"
            continue
        real = os.path.realpath(r.path)
        for dname, dpath in declared:
            dreal = os.path.realpath(dpath)
            if _under(real, dreal):
                r.skipped = f"inside declared store {dname} (already scanned there)"
                break
            if _under(dreal, real):
                r.skipped = f"contains declared store {dname} (would count it twice)"
                break
        if r.skipped:
            continue
        kept.append((real, r))
    # outermost wins; identical paths collapse to the first
    kept.sort(key=lambda t: len(t[0]))
    final: list[tuple[str, Root]] = []
    for real, r in kept:
        outer = next((o for o in final if _under(real, o[0])), None)
        if outer is not None:
            r.skipped = f"inside observe root {outer[1].name}"
            continue
        final.append((real, r))
    names: set[str] = set()
    for _real, r in final:
        base, n = r.name, 2
        while r.name in names:
            r.name = f"{base}-{n}"
            n += 1
        names.add(r.name)
    return cands


_CACHE: dict[str, Any] = {}


def reset_cache() -> None:
    _CACHE.clear()


def discover(*, refresh: bool = False, declared: Optional[list] = None,
             hf: Optional[list[Root]] = None, comfy: Optional[list[Root]] = None,
             docker: Optional[list[Root]] = None) -> dict:
    """Every observe candidate, with the ones used and the ones skipped (and why).

    Cached for :data:`CACHE_TTL_S`: ``resolve_store`` is called per unit, and
    a ``docker inspect`` per call would turn a reconcile into minutes.
    """
    from .store_scan import bundle_store, configured_stores, declared_observe_stores

    explicit = declared is not None or hf is not None or comfy is not None \
        or docker is not None
    key = json.dumps([os.environ.get(ENV_AUTO), os.environ.get(ENV_ROOTS),
                      os.environ.get("HF_HOME"), os.environ.get("HF_HUB_CACHE"),
                      [str(s.path) for s in configured_stores()]])
    now = time.monotonic()
    if not explicit and not refresh and _CACHE.get("key") == key \
            and now - _CACHE.get("at", 0) < CACHE_TTL_S:
        return _CACHE["val"]

    stores = configured_stores()
    hand = declared_observe_stores()
    if declared is None:
        declared = [(s.name, str(s.path)) for s in stores]
        b = bundle_store()
        if b is not None:
            declared.append((b.name, str(b.path)))
    hand_roots = [Root(s.name, str(s.path), "declared") for s in hand]
    env_roots = _env_roots()
    if env_roots is not None:
        cands = env_roots
        enabled = True
    elif not stores and not hand_roots and not explicit:
        # Feature off: no declared store means okuro is not managing models on
        # this machine at all, and finding caches would switch it on silently.
        cands, enabled = [], False
    elif auto_enabled() or explicit:
        cands = (hf if hf is not None else hf_cache_candidates()) \
            + (comfy if comfy is not None else comfyui_candidates()) \
            + (docker if docker is not None else docker_candidates())
        enabled = True
    else:
        cands, enabled = [], False
    # hand-declared observe stores come first and keep their names
    _filter(hand_roots, declared)
    taken = declared + [(r.name, r.path) for r in hand_roots if not r.skipped]
    _filter(cands, taken)
    roots = [r for r in hand_roots + cands if not r.skipped]
    val = {"enabled": enabled, "roots": [r.to_dict() for r in roots],
           "skipped": [r.to_dict() for r in hand_roots + cands if r.skipped]}
    if not explicit:
        _CACHE.update({"key": key, "at": now, "val": val})
    return val


def observe_stores(*, refresh: bool = False) -> list:
    """The observe roots as ``ModelStore`` (tier ``observe``) — the inventory's view."""
    from .store_scan import ModelStore

    try:
        roots = discover(refresh=refresh)["roots"]
    except Exception as exc:  # noqa: BLE001 — discovery must never break the inventory
        log.warning("observe-root discovery failed: %s", exc)
        return []
    return [ModelStore(r["name"], Path(r["path"]), TIER) for r in roots]


def observe_names() -> set[str]:
    return {s.name for s in observe_stores()}


# --- the guard ------------------------------------------------------------------


def guarded_consumers() -> set[str]:
    """Consumers whose UNRESOLVED references also protect a unit.

    ``protected_consumers`` ∪ ``conventions.ai_models.observe.guard_consumers``
    (the place to name the rest of a protection ruling — tool names are the
    owner's data and stay out of code).
    """
    out: set[str] = set()
    try:
        from okuro.ai_models.consumers import protected_consumers

        out |= protected_consumers()
    except Exception:  # noqa: BLE001
        pass
    extra = _cfg().get("guard_consumers") or []
    if isinstance(extra, list):
        out |= {str(x) for x in extra if x}
    return out


def observe_root_of(path: str, stores: Optional[list] = None) -> Optional[str]:
    """Name of the observe root holding ``path`` (textually or by realpath), else None."""
    stores = observe_stores() if stores is None else stores
    p = os.path.abspath(str(path))
    rp = os.path.realpath(p)
    for s in stores:
        sp = os.path.abspath(str(s.path))
        if _under(p, sp) or _under(rp, os.path.realpath(sp)):
            return s.name
    return None


def _has_table(db, name: str) -> bool:
    try:
        return bool(db.fetchone(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))
    except Exception:  # noqa: BLE001
        return False


def _once(memo: Optional[dict], key, make):
    """``make()``, remembered in ``memo`` under ``key`` when the caller gave one.

    ``memo`` is a dict the caller owns for ONE batch of guard questions (the
    Space page asks about every unreferenced unit in a row): the inventory, the
    observe roots and the unit rows are read once for the batch instead of once
    per question. No memo = every call reads fresh, as before.
    """
    if memo is None:
        return make()
    if key not in memo:
        memo[key] = make()
    return memo[key]


def _units_at(path: str, db, memo: Optional[dict] = None) -> list[dict]:
    """Inventory units that ARE ``path``, contain it, or lie under it."""
    from .store_scan import inventory_stores

    p = os.path.abspath(str(path))
    out = []
    for s in _once(memo, "inventory", inventory_stores):
        sp = os.path.abspath(str(s.path))
        if not (_under(p, sp) or _under(sp, p)):
            continue
        rows = _once(memo, ("units", s.name), lambda s=s: db.fetchall(
            "SELECT unit_id, name, store, rel_path FROM model_units "
            "WHERE store = ? AND status != 'missing'", (s.name,)))
        for r in rows:
            up = os.path.join(sp, r["rel_path"])
            if _under(p, up) or _under(up, p):
                out.append(dict(r) | {"abs": up})
    return out


def guard_reason(*, unit_id: Optional[str] = None, path: Optional[str] = None,
                 db=None, stores: Optional[list] = None,
                 memo: Optional[dict] = None) -> Optional[str]:
    """``None`` when okuro may move/remove/clean this; otherwise the refusal.

    Refuses for an observe store or path, and for a unit a guarded consumer
    uses — by a resolved consumer row (any tier) or by an UNRESOLVED reference
    that names it (the consumer map's dead refs). An unreadable consumer record
    refuses: never remove on a guess.

    ``memo`` = a dict owned by a caller that asks about many units in one batch
    (:func:`okuro.ai_models.space_other.classify`): what is the same for every
    question (the observe roots, the inventory, the unit rows, the guarded
    consumers, the unresolved references) is read once for the batch. Each
    question is still answered from the records, never from an earlier answer.
    """
    obs = _once(memo, "observe", observe_stores) if stores is None else stores
    names = {s.name for s in obs}
    if unit_id and unit_id.split(":", 1)[0] in names:
        return (f"read-only store {unit_id.split(':', 1)[0]} — okuro observes it and "
                "never moves, removes or writes there")
    if path:
        root = observe_root_of(path, obs)
        if root:
            return f"read-only store {root} — okuro observes it and never moves, removes or writes there"
    if db is None:
        try:
            from okuro.db import get_db

            db = get_db()
        except Exception:  # noqa: BLE001
            return "the consumer record is unreadable — nothing is removed on a guess"
    if not _once(memo, "has_consumers", lambda: _has_table(db, "model_consumers")):
        return None
    try:
        units: list[dict] = []
        if unit_id:
            row = db.fetchone("SELECT unit_id, name, store, rel_path FROM model_units "
                              "WHERE unit_id = ?", (unit_id,))
            if row:
                units.append(dict(row))
        if path:
            units += [u for u in _units_at(path, db, memo)
                      if u["unit_id"] not in {x["unit_id"] for x in units}]
        if not units:
            return None
        guarded = _once(memo, "guarded", guarded_consumers)
        ids = [u["unit_id"] for u in units]
        rows = db.fetchall(
            "SELECT consumer, unit_id, tier FROM model_consumers WHERE unit_id IN (%s)"
            % ",".join("?" * len(ids)), tuple(ids))
        for r in sorted(rows, key=lambda r: (r["tier"] != "PROTECTED",
                                             r["consumer"] not in guarded)):
            # ANY reference blocks: a model a tool names is never okuro's to move.
            kind = "protected" if (r["tier"] == "PROTECTED" or r["consumer"] in guarded) \
                else "in use"
            return (f"{kind} — {r['consumer']} uses {r['unit_id']} "
                    "(never removed or moved)")
        dead = _once(memo, "dead", lambda: [dict(r) for r in db.fetchall(
            "SELECT consumer, unit_id, tier, model_ref FROM model_consumers "
            "WHERE unit_id IS NULL")
            if r["consumer"] in guarded or r["tier"] == "PROTECTED"])
        if dead:
            from .space_other import _dead_owner
            from .store_scan import inventory_stores

            roots = {s.name: Path(s.path)
                     for s in _once(memo, "inventory", inventory_stores)}
            for u in units:
                root = roots.get(u["store"])
                upath = root / u["rel_path"] if root else Path(u.get("abs") or u["rel_path"])
                owner = _dead_owner(u, upath, dead)
                if owner:
                    return (f"protected — {owner} names {u['unit_id']} "
                            "(unresolved reference; never removed or moved)")
    except Exception as exc:  # noqa: BLE001
        log.info("guard: consumer record unreadable (%s)", exc)
        return "the consumer record is unreadable — nothing is removed on a guess"
    return None


__all__ = ["CONFIG_KEY", "ENV_AUTO", "ENV_ROOTS", "Root",
           "TIER", "auto_enabled", "comfyui_candidates", "discover", "docker_candidates",
           "guard_reason", "guarded_consumers", "hf_cache_candidates", "observe_names",
           "observe_root_of", "observe_stores", "reset_cache"]
