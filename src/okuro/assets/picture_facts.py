# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: PIXEL FACTS of a stored picture, read ONCE — when the store keeps the
#          file (register_asset) or by the background pass for older items
#          (backfill, the daemon task picture-facts) — and kept in its meta
#          (``meta.picture``). A read path never opens a picture for them: a
#          Made listing reads the stored fact or none. The one fact today:
#          ``two_tone`` — no colour and two tones (the 99th percentile of
#          |R-G| + |G-B| at most 12; 90 % of pixels below 40 or above 215, read
#          at 256 px from the original). It is a FACT about the pixels, never
#          what the file is: a mask port may take such a picture
#          (media/file_media.fits_of), and a line drawing is two-tone too
#          (review a33c82d6: 303 of 8,289 imported pictures, 12/12 sampled line
#          art) — it stays a picture.
# index: KEY / VERSION / COLOUR_MAX / TONES / TWO_TONE_SHARE / READ_SIDE · def read (a
#        file) · def facts_of (a row) · def backfill / backfill_task (older items)
# AGENT_HEADER_END -->
"""Pixel facts of a stored picture, read once and kept in its meta."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("okuro.assets.picture_facts")

#: where the facts live in an asset's meta
KEY = "picture"
#: bumped when a fact is added or its rule changes (older facts are read again)
VERSION = 1
#: no colour: the 99th percentile of |R-G| + |G-B| at most this
COLOUR_MAX = 12
#: two tones: a pixel's brightness below the first or above the second …
TONES = (40, 215)
#: … for at least this share of the pixels
TWO_TONE_SHARE = 0.9
#: the side the pixels are read at (from the original — no preview is written)
READ_SIDE = 256
#: store kinds that are pictures
PICTURE_KINDS = ("image", "illustration")
#: how many older pictures one background pass reads
BACKFILL_BATCH = 2000


def read(path: Path) -> dict:
    """The facts of one picture file: ``{"v", "two_tone"}`` (an unreadable
    picture: ``two_tone`` false, ``unreadable`` true)."""
    import numpy as np
    from PIL import Image

    try:
        with Image.open(path) as im:
            im.draft("RGB", (READ_SIDE, READ_SIDE))
            rgb = im.convert("RGB")
            rgb.thumbnail((READ_SIDE, READ_SIDE))
            a = np.asarray(rgb, dtype=np.int16)
    except Exception as exc:  # noqa: BLE001 — an unreadable picture has no two tones
        log.debug("picture facts of %s unreadable: %s", path, exc)
        return {"v": VERSION, "two_tone": False, "unreadable": True}
    spread = np.abs(a[..., 0] - a[..., 1]) + np.abs(a[..., 1] - a[..., 2])
    lum = a.mean(axis=2)
    low, high = TONES
    two = (float(np.percentile(spread, 99)) <= COLOUR_MAX
           and float(((lum < low) | (lum > high)).mean()) >= TWO_TONE_SHARE)
    return {"v": VERSION, "two_tone": bool(two)}


def facts_of(row: Optional[dict]) -> Optional[dict]:
    """The stored facts of a store row (current version), or None — never read
    from the file here."""
    got = ((row or {}).get("meta") or {}).get(KEY)
    return got if isinstance(got, dict) and got.get("v") == VERSION else None


def backfill(*, limit: int = BACKFILL_BATCH, db: Any = None) -> dict:
    """Read the facts of up to ``limit`` stored pictures that have none (or an
    older version) and keep them — the background pass for items stored before
    the facts existed. ``{"read", "left"}``."""
    from okuro.assets import store

    d = db or store.get_db()
    marks = ",".join("?" * len(PICTURE_KINDS))
    missing = (f"kind IN ({marks}) AND (json_extract(meta, '$.{KEY}.v') IS NULL "
               f"OR json_extract(meta, '$.{KEY}.v') < ?)")
    rows = d.fetchall(f"SELECT * FROM assets WHERE {missing} ORDER BY created_at DESC LIMIT ?",
                      (*PICTURE_KINDS, VERSION, int(limit)))
    done = 0
    for r in rows:
        row = store.get_asset(dict(r)["id"], db=d)
        path = store.resolve_file(row) if row else None
        facts = read(Path(path)) if path else {"v": VERSION, "two_tone": False,
                                               "unreadable": True}
        store.update_meta(row["id"], {KEY: facts}, db=d)
        done += 1
    left = d.fetchone(f"SELECT COUNT(*) AS n FROM assets WHERE {missing}",
                      (*PICTURE_KINDS, VERSION))
    return {"read": done, "left": int(dict(left)["n"]) if left else 0}


def backfill_task() -> dict:
    """The daemon task picture-facts: one background pass over okuro's store."""
    got = backfill()
    if got["read"]:
        log.info("picture facts: read %d, %d left", got["read"], got["left"])
    return got


__all__ = ["BACKFILL_BATCH", "COLOUR_MAX", "KEY", "PICTURE_KINDS", "READ_SIDE", "TONES",
           "TWO_TONE_SHARE", "VERSION", "backfill", "backfill_task", "facts_of", "read"]
