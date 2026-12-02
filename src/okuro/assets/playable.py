# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A clip's PLAYABLE VARIANT — VP9/WebM. The okuro desktop app (Qt
#          WebEngine from the PySide6 wheels) has no H.264 decoder (measured
#          2026-10-09: canPlayType('video/mp4; codecs="avc1…"') is "", the
#          player is black), and every clip a ComfyUI graph writes is H.264 in
#          an MP4. The same clip as VP9/WebM plays there (a 3 s clip encodes in
#          ~0.7 s, ~20 % smaller). The variant is made on the first ask and
#          kept beside the store that holds the asset (<store files
#          root>/.playable — an isolated scope's variants stay in that scope's
#          own folder, as assets/thumbs' previews do), named by the source's
#          mtime and size so a changed file gets a new one. Two asks for the
#          same clip at once make it once. A clip that is already WebM is its
#          own variant. None = no variant (not a clip, no ffmpeg, the encode
#          failed): the caller serves the original.
# index: playable_of
# AGENT_HEADER_END -->
"""The VP9/WebM variant of a stored clip, made once and kept."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

#: an encode that takes longer than this is given up (a stuck decoder)
_ENCODE_TIMEOUT_S = 600
#: VP9 quality (lower = better; with -b:v 0 this is constant quality) and the
#: speed of the encode (the first ask waits for it). Measured 2026-11-10 on a
#: loaded host, 5 s of 1280x720: crf 34 / cpu-used 8 0.53 s, crf 30 / cpu-used 6
#: 0.67 s (kept), crf 30 / "good" cpu-used 4 2.2 s for 15 % less size.
_CRF = "30"
_CPU_USED = "6"

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _kept(root: Path, asset_id: str, src: Path) -> Path:
    st = src.stat()
    return root / ".playable" / f"{asset_id}-{int(st.st_mtime)}-{st.st_size}.webm"


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _encode(src: Path, out: Path) -> bool:
    """``src`` as VP9/WebM at ``out`` (picture and the first sound track, when
    it has one). False when ffmpeg is missing or the encode fails."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        log.warning("playable: no ffmpeg, %s is served as it is", src)
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex}")
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a:0?",
           "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", _CRF, "-pix_fmt", "yuv420p",
           "-deadline", "realtime", "-cpu-used", _CPU_USED, "-row-mt", "1",
           "-c:a", "libopus", "-b:a", "96k", "-f", "webm", str(tmp)]
    try:
        subprocess.run(cmd, check=True, timeout=_ENCODE_TIMEOUT_S, capture_output=True)
        os.replace(tmp, out)
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        log.warning("playable: could not encode %s: %s %s", src, exc,
                    detail.decode("utf-8", "replace")[-300:])
        tmp.unlink(missing_ok=True)
        return False
    return True


def playable_of(asset: dict) -> Optional[Path]:
    """The file to serve as ``asset``'s playable variant: the kept VP9/WebM
    (made now if missing), the clip itself when it is already WebM, None when
    the asset is not a clip, has no file, or no variant could be made."""
    from okuro.assets import store

    mime = str(asset.get("mime") or "")
    if not mime.startswith("video/"):
        return None
    src = store.resolve_file(asset)
    if src is None:
        return None
    if mime == "video/webm":
        return src
    asset_id = str(asset.get("id") or "")
    out = _kept(store.files_root_of(asset_id), asset_id, src)
    if out.exists():
        return out
    with _lock_for(str(out)):
        if out.exists():             # another ask made it while this one waited
            return out
        return out if _encode(src, out) else None


__all__ = ["playable_of"]
