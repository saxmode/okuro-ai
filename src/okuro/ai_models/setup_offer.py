# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: What the inline set-up card (wireframe 5.2) can promise for ONE
#          ability that "Can add": the real download size of what set-up would
#          fetch (metadata only — the source's file listing, no download),
#          free space on the disk it lands on, free after, the time from a
#          measured download speed, the early "Needs N GB, you have M." verdict,
#          and — when the user removed an engine of this ability — the engine
#          "Add again" brings back (no size when its files are still here).
# index:
#   def download_candidate      (what set-up would fetch for this ability)
#   def remote_size_gb          (source file listing → GiB)
#   def setup_offer             (the card's numbers, cached per ability)
# AGENT_HEADER_END -->
"""The set-up card's numbers, looked up when the card opens.

What set-up would fetch, per ability:

* **any ability with a removed engine** — that engine ("Add again"): no
  download when its files are still on this computer, else its source.
* **otherwise** — the highest-scored discovery candidate for the ability
  that fits this computer (the one the ability map counted as "Can add").

Sizes are GiB shown as GB (okuro-wide). A lookup that fails (offline, the
source publishes no size) leaves the size unknown — never guessed.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

log = logging.getLogger("okuro.ai_models.setup_offer")

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL_S = 3600.0
_CATEGORIES = {"write": ("text", "text-abliterated"), "see": ("vision",), "draw": ("image",),
               "film": ("video",), "compose": ("music",), "shape": ("3d",)}


def _again(ability: str, root=None) -> Optional[dict]:
    from okuro.ai_models.space import _CAP_ABILITY, adopted_here, removed_engines

    rows = [t for t in removed_engines(root).values()
            if (t.get("ability") or _CAP_ABILITY.get(t.get("capability") or "")) == ability]
    if not rows:
        return None
    t = min(rows, key=lambda r: r.get("size_gb") or 0)
    here = adopted_here(t.get("adopted_from"))
    return {"engine": t["id"], "comes_back": "linked" if here else "download",
            "size_gb": 0.0 if here else t.get("size_gb"), "catalog_id": t.get("catalog_id")}


def download_candidate(ability: str) -> Optional[str]:
    """Catalog id set-up would fetch for ``ability`` (None = nothing known):
    the best-scored fitting discovery of its category — never a curated
    model of okuro's own (a fresh install ships none, owner D6)."""
    cats = _CATEGORIES.get(ability)
    if not cats:
        return None
    try:
        from okuro.db import get_db

        from okuro.ai_models.hidden import not_hidden_sql

        q = ",".join("?" * len(cats))
        hidden_cond, hidden_args = not_hidden_sql()     # never a hidden row
        row = get_db().fetchone(
            f"SELECT catalog_id FROM model_discoveries WHERE status = 'new' "
            f"AND fit_gpu IS NOT NULL AND category IN ({q}) AND {hidden_cond} "
            f"ORDER BY score DESC LIMIT 1", tuple(cats) + hidden_args)
        return row["catalog_id"] if row else None
    except Exception as exc:  # noqa: BLE001
        log.debug("discoveries unavailable: %s", exc)
        return None


def remote_size_gb(catalog_id: str) -> Optional[float]:
    """GiB of exactly the files a pull would fetch (file listing, no download).

    None when those files hold no model weights at all (measured 2026-09-28:
    the pull's checkpoint pick for FLUX.1-dev is ``ae.safetensors``, the
    300 MB VAE) — a size for a download that cannot become an engine would
    be a false promise."""
    from okuro.ai_models import acquire
    from okuro.ai_models.discovery import resolve_entry

    entry = resolve_entry(catalog_id)
    if entry is None:
        return None
    plan = acquire.plan(entry)
    resolved = acquire.resolve_files(entry, plan.variant)
    names = [str(f.get("name") or "") for f in resolved.files]
    if names and not any(acquire._role_for(n) == "weights" for n in names):
        log.info("%s: the planned files %s hold no weights — size withheld", catalog_id, names)
        return None
    return resolved.total_gb or (plan.variant.size_gb or None)


def setup_offer(ability: str, *, now: Optional[float] = None, root=None,
                candidate: Callable[[str], Optional[str]] = download_candidate,
                size: Callable[[str], Optional[float]] = remote_size_gb,
                free: Optional[Callable[[], Optional[float]]] = None,
                speed: Optional[Callable[[], Optional[float]]] = None) -> dict:
    """The set-up card's numbers for ``ability``. Cached for an hour."""
    now = time.time() if now is None else now
    hit = _CACHE.get(ability)
    if hit and now - hit[0] < _TTL_S and root is None:
        out = dict(hit[1])
    else:
        again = _again(ability, root)
        cid, gb = None, None
        if again is not None:
            gb = again["size_gb"]
            cid = again.get("catalog_id")
        else:
            cid = candidate(ability)
            if cid:
                try:
                    gb = size(cid)
                except Exception as exc:  # noqa: BLE001 — offline: size unknown
                    log.info("size of %s unknown: %s", cid, exc)
        out = {"ability": ability, "catalog_id": cid, "again": again,
               "size_gb": round(gb, 1) if gb is not None else None}
        if root is None:
            _CACHE[ability] = (now, dict(out))
    from okuro.ai_models.space import disk_fit, free_gb

    f = free() if free is not None else free_gb()
    if speed is None:
        try:
            from okuro.ai_models.first_run import _state

            bps = (_state().get("speed") or {}).get("bps")
        except Exception:  # noqa: BLE001
            bps = None
    else:
        bps = speed()
    gb = out["size_gb"]
    fit = disk_fit(gb or None, f)
    out.update({
        "free_gb": f,
        "free_after_gb": round(f - gb, 1) if (f is not None and gb) else None,
        # measured download speed only (first run's probe / a past set-up)
        "time_s": round(gb * 1024 ** 3 / bps) if (gb and bps) else None,
        "fits": fit["fits"], "fit_text": fit["text"],
    })
    return out


__all__ = ["download_candidate", "remote_size_gb", "setup_offer"]
