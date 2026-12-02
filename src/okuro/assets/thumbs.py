# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: SMALL PREVIEWS of a stored picture or clip (owner 2026-11-04: "preview
#          images need to be smaller than the original … performance"). Measured
#          before: Made's first page pulled 40 full 1024x1024 PNGs (54.7 MB,
#          1.37 MB each) into tiles ~150 px wide. A preview is made once per
#          width step and kept beside the store that holds the asset
#          (<store files root>/.thumbs — an isolated scope's previews stay in
#          that scope's own folder), named by the source's mtime and size so a
#          changed file gets a new one. Pictures shrink with Pillow so the SHORT
#          side is the asked width (tiles crop to a square, object-cover); a
#          picture already that small, an animated GIF or an SVG is served as
#          it is. A clip's preview is its first frame (ffmpeg, when installed —
#          else there is none and the page shows the clip itself). Never
#          upscales.
# index: WIDTHS | width_for | preview_of
# AGENT_HEADER_END -->
"""Small previews of stored pictures and clips, made once and kept."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

#: The widths a preview is made at; an asked width snaps UP to the next one.
WIDTHS = (256, 512, 1024)
_STILL = ("image/png", "image/jpeg", "image/webp")
#: a clip's first frame: no longer than this to make (a stuck decoder gives up)
_FRAME_TIMEOUT_S = 20


def width_for(asked: object) -> int:
    """The width step for an asked width (the next step up; the largest past it)."""
    try:
        w = int(asked)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return WIDTHS[0]
    return next((s for s in WIDTHS if w <= s), WIDTHS[-1])


def _kept(root: Path, asset_id: str, w: int, src: Path) -> Path:
    st = src.stat()
    return root / ".thumbs" / f"{asset_id}-{w}-{int(st.st_mtime)}-{st.st_size}.webp"


def _shrink(src: Path, w: int, out: Path) -> Optional[Path]:
    """``src`` with its short side ``w`` as WebP at ``out``; None when it is
    already that small (the original is the preview)."""
    from PIL import Image

    with Image.open(src) as im:
        if getattr(im, "is_animated", False):
            return None
        short = min(im.width, im.height)
        if short <= w:
            return None
        scale = w / short
        size = (max(1, round(im.width * scale)), max(1, round(im.height * scale)))
        img = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        img = img.resize(size, Image.LANCZOS)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex}")
        img.save(tmp, "WEBP", quality=82, method=4)
        os.replace(tmp, out)
    return out


def _first_frame(src: Path, w: int, out: Path) -> Optional[Path]:
    """A clip's first frame, short side ``w``, as WebP; None without ffmpeg
    or when the clip gives no frame."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex}.webp")
    # scale the SHORT side to w, never up
    scale = f"scale='if(lt(iw,ih),min({w},iw),-2)':'if(lt(iw,ih),-2,min({w},ih))'"
    try:
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-frames:v", "1",
                        "-vf", scale, "-quality", "80", str(tmp)],
                       check=True, timeout=_FRAME_TIMEOUT_S, capture_output=True)
        os.replace(tmp, out)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("preview: no first frame of %s: %s", src, exc)
        tmp.unlink(missing_ok=True)
        return None
    return out


def preview_of(asset: dict, asked: object) -> Optional[Path]:
    """The file to serve as ``asset``'s preview at about ``asked`` px wide:
    a kept preview (made now if missing), the original when it is already
    small or cannot be shrunk, None when the asset has no file or no preview
    (a sound, a text, a clip without ffmpeg)."""
    from okuro.assets import store

    src = store.resolve_file(asset)
    if src is None:
        return None
    mime = str(asset.get("mime") or "")
    w = width_for(asked)
    root = store.files_root_of(str(asset.get("id") or ""))
    out = _kept(root, str(asset["id"]), w, src)
    if out.exists():
        return out
    if mime in _STILL:
        try:
            return _shrink(src, w, out) or src
        except Exception as exc:  # noqa: BLE001 — an unreadable picture: the original
            log.debug("preview: %s not shrunk: %s", src, exc)
            return src
    if mime.startswith("image/"):
        return src                     # a GIF keeps its motion, an SVG is small
    if mime.startswith("video/"):
        return _first_frame(src, w, out)
    return None


__all__ = ["WIDTHS", "preview_of", "width_for"]
