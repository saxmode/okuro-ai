# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WHAT A FILE IS, as a medium a Studio wire carries (the media words of
#          media/studio_plan and the mode registry: image, video, audio, text,
#          3d) — its store kind, nothing else; and which OTHER port media it
#          FITS, from its stored pixel facts (assets/picture_facts, read once
#          when it was stored): a two-tone picture fits a mask port. A fit is a
#          capability the PORT checks (studio_plan.wire_rule), never the file's
#          identity — review a33c82d6: "two-tone" called 303 of 8,289 imported
#          pictures masks (line drawings) — so a line drawing stays a picture
#          and is never labelled a mask. Read only from stored fields: a
#          listing opens no file (review S3).
# index: KIND_MEDIA / FILE_MEDIA / FITS / PORT_FITS · def media_of · def fits_of
# AGENT_HEADER_END -->
"""What a stored file is, and which other ports it fits."""

from __future__ import annotations

from typing import Optional

#: A store kind as the medium a wire carries (a picture by any name is a picture).
KIND_MEDIA = {"image": "image", "illustration": "image", "icon": "image", "video": "video",
              "audio": "audio", "text": "text", "3d": "3d"}
#: Every medium a file is.
FILE_MEDIA = frozenset(KIND_MEDIA.values())
#: A port medium a file of another medium may still feed, and the stored pixel
#: fact that says it does (assets/picture_facts): a two-tone picture fits a mask.
FITS = {"mask": "two_tone"}
#: The port media a file can fit beyond its own.
PORT_FITS = frozenset(FITS)


def media_of(row: Optional[dict]) -> Optional[str]:
    """The medium a store item IS (its kind's, :data:`KIND_MEDIA`), or None
    for a kind no wire carries. Never from its pixels."""
    if not row:
        return None
    return KIND_MEDIA.get(str(row.get("kind") or ""))


def fits_of(row: Optional[dict]) -> list[str]:
    """The port media this item also fits (:data:`FITS`), from its STORED
    facts only — none while they are not read yet (the background pass reads
    them for older items)."""
    from okuro.assets import picture_facts

    facts = picture_facts.facts_of(row) or {}
    return sorted(m for m, fact in FITS.items() if facts.get(fact))


__all__ = ["FILE_MEDIA", "FITS", "KIND_MEDIA", "PORT_FITS", "fits_of", "media_of"]
