# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: "How fast is it on MY computer?" for a model okuro has not installed
#          (owner 2026-10-31: Discovery shows where a model is strong and how
#          fast it is here; estimates are fine, said as such). No language
#          model and nothing loaded: an estimate rests on what was MEASURED
#          here — the run times of this computer's own Made results, per
#          engine — or on the speed its model card states, scaled to this
#          computer's graphics card. Every answer names its basis. A measured
#          run speaks only for the same job (Module), and only as far as its
#          setup carries: steps unknown, a run with a speed-up is a FLOOR
#          ("≥") for a model whose name names none, a full run a CEILING
#          ("≤") for one that does.
# index:
#   GPU_SPEED | gpu_factor | host_factor (rough relative speed of graphics cards; this one)
#   ENGINE_MEDIUM | MODE_ABILITY | per_word (what one result is; which Module compares)
#   anchors                          (measured runs here, per engine)
#   SPEED_FAMILY | family_of         (a release's, a base model's or an engine's family)
#   estimate                         (one model: measured family run, else the card)
# AGENT_HEADER_END -->
"""Speed here, for a discovered model.

**Bases, best first.**

* ``family`` — an engine of the SAME family (lineage) and the same kind of
  result was measured on this computer (the median of its Made results at
  Quick). The estimate is that time, scaled by the steps when both the
  model's card and the engine's Recipe state them (a 4-step turbo of a
  20-step model is about five times faster). A LoRA rides its base model,
  so it is placed by its base's family.
* ``card`` — the model card states a time on a named graphics card; that
  time is scaled by :data:`GPU_SPEED` (a ROUGH comparison of the cards'
  throughput, not a benchmark).
* None — nothing measured here and no stated time: unknown, never a guess.

The numbers are estimates and the page says so; the measured run of the
model itself, once it is tried, replaces them (Make's own estimate).
"""

from __future__ import annotations

import logging
import re
import statistics
import time
from typing import Iterable, Optional

log = logging.getLogger(__name__)

#: Rough relative speed of graphics cards for diffusion work (RTX 4090 = 1.0),
#: from their published tensor throughput. Good enough to turn "2 min on a
#: 4090" into "about 2 min here"; never a measurement. Keys are lowercased
#: name fragments, most specific first.
GPU_SPEED: tuple[tuple[str, float], ...] = (
    ("rtx pro 6000", 1.45), ("rtx 6000 ada", 1.0), ("6000 ada", 1.0), ("a6000", 0.45),
    ("rtx pro 4000", 0.35), ("rtx pro 5000", 0.7),
    ("h200", 2.4), ("h100", 2.3), ("b200", 4.0), ("a100", 0.95), ("l40s", 1.05), ("l40", 0.9),
    ("5090", 1.3), ("5080", 0.7), ("5070 ti", 0.55), ("5070", 0.45),
    ("4090", 1.0), ("4080", 0.6), ("4070 ti", 0.45), ("4070", 0.35), ("4060", 0.2),
    ("3090 ti", 0.5), ("3090", 0.45), ("3080", 0.35), ("3060", 0.15),
)

#: The kind of result an engine's Make results are, by the Module that made them.
ENGINE_MEDIUM = {"film": "video", "first-last-picture-video": "video",
                 "draw": "image", "edit": "image", "repaint": "image",
                 "compose": "audio", "speak": "audio", "shape": "3d"}

#: The Module whose measured runs a model of this mode compares with first
#: (a text-to-picture model with Draw's, not with inpainting's).
MODE_ABILITY = {"t2i": "draw", "i2i": "draw", "i2i-edit": "edit", "inpaint": "repaint",
                "t2v": "film", "i2v": "film", "r2v": "film", "flf2v": "first-last-picture-video",
                "t2a-video": "film", "i2a-video": "film", "t2m-music": "compose",
                "song": "compose", "i23d": "shape", "t23d": "shape", "tts": "speak"}

#: A name that says it runs at few steps (a distilled / turbo build or a
#: speed-up LoRA).
_FAST = re.compile(r"turbo|lightning|lightx2v|distill|\bfast\b|\d+[-_ ]?(?:step|nfe)|causvid|"
                   r"accvid|\brcm\b|\blcm\b|hyper|schnell|self[-_ ]?forcing", re.I)
#: At or below this many steps a measured run used a speed-up.
FEW_STEPS = 8

_PER_WORD = {"video": "clip", "audio+video": "clip", "image": "picture", "audio": "piece",
             "3d": "object"}


def per_word(medium: Optional[str]) -> Optional[str]:
    return _PER_WORD.get(medium or "")


def gpu_factor(name: Optional[str]) -> Optional[float]:
    """The rough relative speed of a graphics card named in free text, or None."""
    low = " ".join(str(name or "").lower().replace("-", " ").split())
    for key, f in GPU_SPEED:
        if key in low:
            return f
    return None


_HOST: dict = {}


def host_factor() -> tuple[Optional[float], Optional[str]]:
    """The biggest graphics card here: its rough speed and its name (read
    once per process: the cards do not change while it runs)."""
    if "v" not in _HOST:
        _HOST["v"] = _read_host()
    return _HOST["v"]


def _read_host() -> tuple[Optional[float], Optional[str]]:
    try:
        from okuro.capability import capabilities

        gpus = sorted((capabilities().get("gpus") or []),
                      key=lambda g: -float(g.get("vram_gb") or 0))
    except Exception as exc:  # noqa: BLE001 — no GPU view: no card scaling
        log.debug("no gpu view: %s", exc)
        return None, None
    for g in gpus:
        name = str(g.get("name") or "")
        f = gpu_factor(name)
        if f:
            return f, name
    return None, (str(gpus[0].get("name")) if gpus else None)


#: Families that run at the same speed as another (fine-tunes of one
#: architecture): a Pony or Illustrious checkpoint draws like SDXL.
SPEED_FAMILY = {"pony": "sdxl", "illustrious": "sdxl", "noobai": "sdxl", "realvis": "sdxl",
                "juggernaut": "sdxl"}

#: Words of a base-model NAME as sources write it ("Wan Video 2.2 I2V-A14B",
#: "Illustrious", "SDXL 1.0") when lineage reads no family from it.
_FAMILY_WORDS: tuple[tuple[str, str], ...] = (
    ("minimax h", "minimax-h"), ("wan video", "wan"), ("wan 2", "wan"), ("wan2", "wan"),
    ("hunyuan video", "hunyuanvideo"), ("ltx", "ltx"), ("illustrious", "sdxl"),
    ("noobai", "sdxl"), ("pony", "sdxl"), ("sdxl", "sdxl"), ("sd 1.5", "sd15"),
    ("flux", "flux"), ("qwen image", "qwen-image"),
)


def family_of(name: Optional[str]) -> Optional[str]:
    """The speed family of a release name, a base-model name or an engine id
    (an engine's ``<kind>.`` prefix is not part of its name): lineage's
    family, else a known word of the name, folded by :data:`SPEED_FAMILY`."""
    if not name:
        return None
    from okuro.ai_models import lineage as L

    s = str(name)
    m = re.match(r"^(text|image|video|audio|tts|vision|3d|music|stt)\.(.+)$", s)
    fam = L.parse(m.group(2) if m else s.split("/")[-1]).family
    if not fam:
        low = " ".join(re.sub(r"[-_./]", " ", s.lower()).split())
        fam = next((f for w, f in _FAMILY_WORDS if w in low), None)
    return SPEED_FAMILY.get(fam or "", fam)


def _engine_families() -> dict[str, Optional[str]]:
    """Engine id → the family its bundle records (abilities.bundle_family)."""
    try:
        from okuro.ai_models.abilities import bundle_family
        from okuro.ai_models.bundle import scan_bundles

        return {b.id: bundle_family(b) for b in scan_bundles()}
    except Exception as exc:  # noqa: BLE001 — no bundle store: names only
        log.debug("no bundles: %s", exc)
        return {}


def _size_token(name: str) -> Optional[str]:
    m = re.search(r"(?<![a-z0-9])(?:a)?(\d{1,3}(?:\.\d)?)b(?![a-z])", str(name).lower())
    return m.group(1) if m else None


_CACHE: dict = {"at": 0.0, "v": None}
_TTL_S = 300.0


def anchors(*, db=None, fresh: bool = False) -> list[dict]:
    """Measured runs here, one row per engine at Quick: ``{engine, ability,
    medium, family, size, n, seconds (median), steps}``. Read from the Made
    store's run records (their own measured run time); ``steps`` from the
    engine's Recipe in that Module (its Quick setting), None when unstated.
    Cached five minutes."""
    now = time.monotonic()
    if not fresh and _CACHE["v"] is not None and now - _CACHE["at"] < _TTL_S:
        return _CACHE["v"]
    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        rows = db.fetchall(
            "SELECT json_extract(meta, '$.recipe.ability') AS a, "
            "json_extract(meta, '$.recipe.engine') AS e, "
            "COALESCE(json_extract(meta, '$.recipe.run_s'), json_extract(meta, '$.recipe.wall_s')) AS s "
            "FROM assets WHERE json_extract(meta, '$.recipe.wall_s') IS NOT NULL "
            "AND COALESCE(json_extract(meta, '$.recipe.quality'), 'quick') = 'quick'")
    except Exception as exc:  # noqa: BLE001 — no store: nothing measured
        log.debug("no run records: %s", exc)
        rows = []
    by: dict[tuple, list[float]] = {}
    for r in rows:
        a, e, s = r["a"], r["e"], r["s"]
        try:
            s = float(s)
        except (TypeError, ValueError):
            continue
        if a in ENGINE_MEDIUM and e and s > 0:
            by.setdefault((a, e), []).append(s)
    steps = _quick_steps(db)
    fams = _engine_families()
    out = []
    for (a, e), secs in by.items():
        fam = fams.get(e)
        out.append({"engine": e, "ability": a, "medium": ENGINE_MEDIUM[a],
                    "family": SPEED_FAMILY.get(fam or "", fam) or family_of(e),
                    "size": _size_token(e), "n": len(secs),
                    "seconds": round(statistics.median(secs), 1),
                    "steps": steps.get((a, e))})
    out.sort(key=lambda x: -x["n"])
    _CACHE.update(at=now, v=out)
    return out


def _quick_steps(db) -> dict[tuple, int]:
    """(Module, engine) → the Quick steps of its newest live / tested Recipe."""
    try:
        from okuro.ai_models import recipes as R

        recs = R.list_recipes(db=db)
    except Exception as exc:  # noqa: BLE001 — no Recipes: steps unknown
        log.debug("no recipes: %s", exc)
        return {}
    out: dict[tuple, int] = {}
    for r in recs:
        if r.get("status") not in ("live", "tested"):
            continue
        q = ((r.get("settings") or {}).get("quick") or {})
        try:
            n = int(q.get("steps"))
        except (TypeError, ValueError):
            continue
        out[(r.get("module"), r.get("model_ref"))] = n
    return out


def _fmt(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def estimate(*, name: str, base: Optional[str], medium: Optional[str],
             mode: Optional[str] = None,
             steps: Optional[int] = None, card_speed: Iterable[dict] = (),
             found: Optional[list[dict]] = None,
             host: Optional[tuple[Optional[float], Optional[str]]] = None,
             addon: bool = False) -> Optional[dict]:
    """How long one result takes here: ``{seconds, text, per, basis, from}``
    or None (unknown). ``name`` / ``base`` = the release and the base model
    it rides on (a LoRA's); ``medium`` = what one result is (video, image,
    …); ``steps`` = the steps its card recommends (fast use); ``card_speed``
    = times its card states, ``[{gpu, seconds}]``; ``addon`` = an add-on
    (LoRA) — it runs inside the setup its base runs in here."""
    per = per_word(medium)
    med = "video" if medium == "audio+video" else medium
    fam = family_of(name) or family_of(base)
    runs = anchors() if found is None else found
    # a run measured here speaks only for the SAME job: a mode okuro maps to
    # no Module (upscaling, avatars, v2v …) has no measured run to compare
    job = MODE_ABILITY.get(mode or "")
    if fam and med and (job or not mode):
        same = [a for a in runs if a["family"] == fam and a["medium"] == med]
        if job:
            same = [a for a in same if a["ability"] == job]
        size = _size_token(name) or _size_token(base or "")
        if size:
            same = [a for a in same if a["size"] == size] or same
        if same:
            a = max(same, key=lambda x: x["n"])
            secs = float(a["seconds"])
            notes, bound = [], ""
            if steps and a.get("steps") and int(steps) != int(a["steps"]):
                secs = secs * float(steps) / float(a["steps"])
                notes.append(f"{a['steps']} steps → {steps}")
            elif not steps and a.get("steps"):
                # its steps unknown: the measured run's setup carries over only
                # as far as the name says the same — a run with a speed-up is
                # a floor for a model without one, a full run a ceiling for a
                # model that names one
                fast = bool(_FAST.search(f"{name} {base or ''}"))
                if addon and not fast:
                    notes.append("an add-on: it runs in the setup measured here")
                elif int(a["steps"]) <= FEW_STEPS and not fast:
                    bound = "≥ "
                    notes.append(f"measured with a {a['steps']}-step speed-up; its own steps "
                                 "unknown — slower without one")
                elif int(a["steps"]) > FEW_STEPS and fast:
                    bound = "≤ "
                    notes.append(f"measured at {a['steps']} steps; it names a speed-up, its "
                                 "steps unknown")
            if size and a.get("size") and size != a["size"]:
                # a bigger model of the line: about proportionally slower
                secs = secs * float(size) / float(a["size"])
                notes.append(f"{a['size']}B → {size}B")
            src = (f"{a['engine'].split('.', 1)[-1]} measured here, median of {a['n']} "
                   f"at Quick" + (f" ({', '.join(notes)})" if notes else ""))
            return {"seconds": round(secs, 1), "text": f"{bound or '≈ '}{_fmt(secs)}", "per": per,
                    "basis": "family", "from": src}
    claims = list(card_speed or ())
    if not claims:
        return None
    hf, hname = host if host is not None else host_factor()
    for c in claims:
        f = gpu_factor(c.get("gpu"))
        try:
            s = float(c.get("seconds"))
        except (TypeError, ValueError):
            continue
        if not f or not hf or s <= 0:
            continue
        secs = s * f / hf
        return {"seconds": round(secs, 1), "text": f"≈ {_fmt(secs)}", "per": per,
                "basis": "card",
                "from": f"its card: {_fmt(s)} on {c.get('gpu')}, scaled to {hname or 'this card'}"}
    return None


__all__ = ["ENGINE_MEDIUM", "GPU_SPEED", "MODE_ABILITY", "SPEED_FAMILY", "anchors", "estimate",
           "family_of", "gpu_factor", "host_factor", "per_word"]
