# <!-- AGENT_HEADER
# role: code
# purpose: The server is the truth for typography — every font a brand names is
#          handed to the client as a FILE from this machine, so a remote browser
#          renders the server's faces instead of whatever it has installed.
#          Maps a brand's families to /engine-fonts/<id> URLs (for the emitter),
#          every listed family to its URLs (for the typeface picker's previews)
#          and an /engine-fonts/<id> name back to the one file it stands for.
# index: urls | sources | preview_sources | file_for
# AGENT_HEADER_END -->
"""Font files, served from the machine that owns the design system.

THE OWNER'S RULING, 2026-11-27: "I'm the only consumer. So every font." Every
family a kit names -- main, second, a guest brand's -- is served, proprietary
included. Before this the engine emitted `local()` only, so a phone or a laptop
saw the configured typography only if it happened to have the same family
installed; measured that day with a client whose fontconfig could not see the
user font folder: 0 faces loaded, 2 errored.

WHAT LEAVES THE MACHINE IS DECIDED HERE, NOT BY THE URL. A URL carries an opaque
id (a hash of the file's path), never a path, and `file_for` answers only for a
file that `font_inventory` itself found -- a font file in a font folder. There
is no parameter a caller can bend into reading anything else.

This is I/O, which is why it is not in `emit`: the emitter takes the mapping as
an argument and stays a pure function of what it is handed.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import font_inventory
from .schema import Brand

ROUTE = "/engine-fonts"
"""Outside /api/* for the reason `/engine.css` is: a CSS `url()` fetch carries no
bearer, so a gated font is a font that never loads."""

MEDIA_TYPES: dict[str, str] = {".ttf": "font/ttf", ".otf": "font/otf"}
"""The file kinds `font_inventory` lists -- it keeps .ttf and .otf only."""

_NAME = re.compile(r"^[0-9a-f]{20}\.(ttf|otf)$")


def _file_id(path: str) -> str:
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:20]


def url_of(path: str) -> str:
    """The URL one font file is served at. Same file, same URL -- so a variable
    font that draws nine weights is downloaded once, not nine times."""
    return f"{ROUTE}/{_file_id(path)}{Path(path).suffix.lower()}"


def sources(*brands: Brand) -> dict[str, dict[str, str]]:
    """family -> {descriptor -> URL} for every face these brands state.

    A face is joined to its file by DESCRIPTOR first (the kit's faces came from
    the same inventory), then by WEIGHT, so a descriptor spelled differently
    ("Semibold" / "SemiBold") still finds the file that draws 600. A family this
    machine does not have gets no entry: the sheet then names it by `local()`
    only, which is all anyone can do without the file.
    """
    out: dict[str, dict[str, str]] = {}
    for brand in brands:
        for _field, font in brand.authored_fonts():
            if font.family in out:
                continue
            entry = font_inventory.find(font.family)
            if not entry:
                continue
            face_files: dict[str, str] = entry.get("face_files") or {}
            by_weight = {
                weight: face_files[d]
                for d, weight in (entry.get("faces") or {}).items()
                if d in face_files
            }
            urls: dict[str, str] = {}
            for descriptor, weight in (font.faces or {}).items():
                path = face_files.get(descriptor) or by_weight.get(weight)
                if path:
                    urls[descriptor] = url_of(path)
            if urls:
                out[font.family] = urls
    return out


def preview_sources() -> dict[str, dict[str, tuple[int, str]]]:
    """family -> {descriptor -> (weight, URL)} for EVERY family the inventory lists.

    WHY EVERY FAMILY (todo 523a90ac): the typeface picker draws each name in its
    own face. `sources` covers only what a kit names, so on a phone or a laptop
    the picker's previews fell back to a system font until a family was saved
    into a kit -- a preview that shows the client's fonts, not the server's.

    Listing every face costs nothing on the wire: a browser downloads a
    `@font-face` file only when text on the page is drawn in it, so the picker
    fetches the families it shows, one file each. The URLs are the same opaque
    ids `file_for` already answers, so nothing new can be reached through them.
    """
    out: dict[str, dict[str, tuple[int, str]]] = {}
    for entry in font_inventory.families():
        files: dict[str, str] = entry.get("face_files") or {}
        faces = {
            descriptor: (weight, url_of(files[descriptor]))
            for descriptor, weight in (entry.get("faces") or {}).items()
            if files.get(descriptor)
        }
        if faces:
            out[entry["family"]] = faces
    return out


def file_for(name: str) -> Path | None:
    """The font file an `/engine-fonts/<name>` request stands for, or None.

    Only a file the inventory found answers; anything else -- a malformed name,
    an id no listed file hashes to -- is None, and the route turns that into 404.
    """
    if not _NAME.match(name):
        return None
    for family in font_inventory.families():
        for path in family.get("files") or ():
            if url_of(path).rsplit("/", 1)[1] == name:
                return Path(path)
    return None


__all__ = ["ROUTE", "MEDIA_TYPES", "url_of", "sources", "preview_sources", "file_for"]
