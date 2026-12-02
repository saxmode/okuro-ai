# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The images an artifact shows — stored in the blob store, linked by
#          id, carrying where they were taken. The one way an image enters a
#          report: a local file path in an artifact body is refused.
# index:
#   def store_image     (bytes or file -> row + blob; provenance required;
#                        reuse=True returns the row already holding those bytes)
#   def prepare_body    (artifact_write's image pass: place, ingest, refuse)
#   def store_root      (<blob store>/artifacts — the permanent image store)
#   def get_image       (id -> (bytes, mime, row) for the HTTP route)
#   def adopt_legacy    (one-time: copy pre-namespace images into the store)
# AGENT_HEADER_END -->
"""Artifact images.

WHY THIS EXISTS (owner ruling 2026-10-04). Reports used to cite screenshots
by FILE PATH — first ``{project}/docs/`` (521 PNGs committed to okuro's repo,
every worktree dirtied by tests rewriting them), then the agent's session
scratchpad (gone the day scratchpads are cleaned). A path is not a reference
that survives. An image now lives in okuro's blob store and a report links
it by id.

WHERE THE BYTES ARE. Their own store, ``<blob root>/artifacts/`` — the blob
root is ``blobs.dir`` in ``~/.okuro/config.yaml`` when the user chose a
volume, else ``$OKURO_HOME/blobs``; a fresh install needs no configuration.
Separate from the transcript blobs on purpose: an image an agent decided to
put in an artifact is KEPT — nothing prunes this store, ever (owner ruling
2026-10-04). Working screenshots that never made it into an artifact are the
other half of that ruling and live elsewhere: ``okuro.sense.working_images``
removes them. The row here holds only metadata; okuro.db never holds the
image.

PROVENANCE IS REQUIRED. Every image says where it was taken (``source``: a
URL, a route, a command) so it can be re-captured; ``capture`` adds viewport,
theme, git sha and time when known. Pixel size is read from the file itself.

HOW AN ARTIFACT USES ONE. ``artifact_write(images=[...])`` stores each file;
the body places it with ``![caption](image:N)`` (1-based), and the write
rewrites that to ``/api/artifact-images/<id>``. An image not placed is
appended. A ``data:`` image in the body is moved into the store. A markdown or
HTML image pointing at a local file is REFUSED with the remedy — the rule is
enforced where it is written, not remembered by agents.
"""

from __future__ import annotations

import json
import re
import secrets
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

URL_PREFIX = "/api/artifact-images/"
MAX_BYTES = 15 * 1024 * 1024
STORE_DIRNAME = "artifacts"

#: magic -> mime, checked against the first bytes. Images only.
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)

#: ![alt](target "title") — target captured up to whitespace or ')'
_MD_IMG = re.compile(r'!\[(?P<alt>[^\]]*)\]\((?P<target><[^>]*>|[^)\s]+)(?P<title>\s+"[^"]*")?\)')
#: <img ... src="target" ...>
_HTML_IMG = re.compile(r'(<img\b[^>]*?\bsrc=)(["\'])(?P<target>[^"\']+)\2', re.I)
_PLACEHOLDER = re.compile(r"^image:(\d+)$")
_DATA_URI = re.compile(r"^data:(image/[a-z0-9.+-]+);base64,(.+)$", re.I | re.S)


class ImageError(ValueError):
    """Refused input; the message is the remedy shown to the caller."""


def store_root() -> Path:
    """The permanent artifact image store: ``<blob root>/artifacts``."""
    from okuro.db.blobs import blob_root

    return blob_root() / STORE_DIRNAME


def sniff_mime(data: bytes) -> Optional[str]:
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_size(data: bytes, mime: str) -> tuple[Optional[int], Optional[int]]:
    """(width, height) from the file header — PNG, GIF, JPEG; else (None, None)."""
    try:
        if mime == "image/png" and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
        if mime == "image/gif" and len(data) >= 10:
            return struct.unpack("<HH", data[6:10])
        if mime == "image/jpeg":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                length = struct.unpack(">H", data[i + 2:i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + length
    except struct.error:
        pass
    return None, None


def _title(row: dict) -> str:
    """The provenance line shown as the image's tooltip."""
    cap = row.get("capture") or {}
    parts = [f"taken from {row['source']}"]
    if row.get("width") and row.get("height"):
        parts.append(f"{row['width']}×{row['height']}")
    for key in ("viewport", "theme", "git_sha", "taken_at"):
        if cap.get(key):
            parts.append(str(cap[key]))
    return " · ".join(parts).replace('"', "'")


def _row_out(row: dict) -> dict:
    row["url"] = URL_PREFIX + row["id"]
    row["markdown"] = f'![{row.get("caption") or ""}]({row["url"]} "{_title(row)}")'
    return row


def store_image(data: bytes, *, source: str, caption: Optional[str] = None,
                capture: Optional[dict] = None, artifact_id: Optional[str] = None,
                reuse: bool = False) -> dict:
    """Put the bytes in the blob store and record the image. Returns the row
    (with ``url`` and ``markdown``). Raises ImageError on refused input.

    ``reuse=True``: when an image with the same bytes is already recorded,
    return THAT row instead of adding a second one. For callers that hold only
    a reference and may ingest the same file again on every save (okuro-flow
    node screenshots) — an artifact keeps its own row per write, as before."""
    import hashlib

    from okuro.db import get_db
    from okuro.db.blobs import put_bytes

    if not (source or "").strip():
        raise ImageError("an image needs `source` — where it was taken (URL, route or "
                         "command) — so it can be re-captured")
    if not data:
        raise ImageError("empty image")
    if len(data) > MAX_BYTES:
        raise ImageError(f"image is {len(data)} bytes; the limit is {MAX_BYTES}")
    mime = sniff_mime(data)
    if not mime:
        raise ImageError("not an image (PNG, JPEG, GIF or WebP expected)")
    if reuse:
        found = get_db().fetchone(
            "SELECT * FROM artifact_images WHERE sha256 = ? ORDER BY created_at, id LIMIT 1",
            (hashlib.sha256(data).hexdigest(),))
        if found:
            row = dict(found)
            row["capture"] = json.loads(row.pop("capture_json") or "{}")
            # the bytes may predate the store's own folder — make sure they are here
            put_bytes(data, store_root())
            return _row_out(row)
    width, height = image_size(data, mime)
    sha, _path, _existed = put_bytes(data, store_root())
    capture = {k: v for k, v in (capture or {}).items() if v not in (None, "")}
    row = {"id": secrets.token_hex(8), "artifact_id": artifact_id, "sha256": sha,
           "mime": mime, "bytes": len(data), "width": width, "height": height,
           "caption": caption, "source": source.strip(), "capture": capture}
    db = get_db()
    with db.write():
        db.execute(
            "INSERT INTO artifact_images (id, artifact_id, sha256, mime, bytes, width, "
            "height, caption, source, capture_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["id"], artifact_id, sha, mime, len(data), width, height, caption,
             row["source"], json.dumps(capture)),
        )
    return _row_out(row)


def _is_local_path(target: str) -> bool:
    t = target.strip("<>")
    # /api/… is a served route (notes images, task artifacts), not a file
    if t.startswith(("http://", "https://", "data:", "/api/", "image:", "#")):
        return False
    return bool(re.search(r"\.(png|jpe?g|gif|webp|svg)(\?.*)?$", t, re.I)) or t.startswith(
        ("file:", "/", "./", "../", "~"))


def prepare_body(body: Optional[str], images: Optional[list[dict]],
                 artifact_id: str) -> tuple[Optional[str], list[str]]:
    """Store ``images``, place them, move ``data:`` images into the store and
    refuse local file links. Returns (new body, image ids). Raises ImageError."""
    images = list(images or [])
    rows: list[dict] = []
    for n, spec in enumerate(images, start=1):
        if not isinstance(spec, dict) or not spec.get("path"):
            raise ImageError(f"images[{n}] needs a `path` to the image file")
        path = Path(str(spec["path"])).expanduser()
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ImageError(f"images[{n}]: cannot read {path}: {exc.strerror or exc}") from exc
        capture = {k: spec.get(k) for k in ("viewport", "theme", "git_sha", "taken_at")}
        if not capture.get("taken_at"):
            capture["taken_at"] = datetime.fromtimestamp(
                path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        try:
            rows.append(store_image(data, source=str(spec.get("source") or ""),
                                    caption=spec.get("caption"), capture=capture,
                                    artifact_id=artifact_id))
        except ImageError as exc:
            raise ImageError(f"images[{n}] ({path.name}): {exc}") from exc

    placed: set[int] = set()
    refused: list[str] = []
    stored_inline: list[str] = []

    def target_for(target: str) -> Optional[str]:
        """The replacement URL for a target, None to keep it as is."""
        t = target.strip("<>")
        m = _PLACEHOLDER.match(t)
        if m:
            idx = int(m.group(1))
            if not 1 <= idx <= len(rows):
                raise ImageError(f"{t} has no matching entry in images (got {len(rows)})")
            placed.add(idx)
            return rows[idx - 1]["url"]
        d = _DATA_URI.match(t)
        if d:
            import base64
            import binascii
            try:
                raw = base64.b64decode(d.group(2), validate=False)
            except (binascii.Error, ValueError) as exc:
                raise ImageError(f"undecodable data: image in body: {exc}") from exc
            row = store_image(raw, source="embedded as a data: URI in the artifact body",
                              artifact_id=artifact_id)
            stored_inline.append(row["id"])
            return row["url"]
        if _is_local_path(t):
            refused.append(t)
        return None

    def md_sub(m: re.Match) -> str:
        new = target_for(m.group("target"))
        if new is None:
            return m.group(0)
        if new.startswith(URL_PREFIX) and not m.group("title"):
            row = next((r for r in rows if r["url"] == new), None)
            title = f' "{_title(row)}"' if row else ""
            return f"![{m.group('alt')}]({new}{title})"
        return f"![{m.group('alt')}]({new}{m.group('title') or ''})"

    def html_sub(m: re.Match) -> str:
        new = target_for(m.group("target"))
        return m.group(0) if new is None else f"{m.group(1)}{m.group(2)}{new}{m.group(2)}"

    out = body
    if out:
        out = _MD_IMG.sub(md_sub, out)
        out = _HTML_IMG.sub(html_sub, out)
    if refused:
        shown = ", ".join(refused[:5]) + (" …" if len(refused) > 5 else "")
        raise ImageError(
            f"the body links local image file(s): {shown}. A path is not a reference "
            f"that survives (repo clutter, cleaned scratchpads). Pass each file in "
            f"`images` as {{path, source, caption}} and place it with "
            f"![caption](image:N) — it is stored in okuro's image store and linked by id.")
    unplaced = [r for i, r in enumerate(rows, start=1) if i not in placed]
    if unplaced:
        tail = "\n\n".join(r["markdown"] for r in unplaced)
        out = f"{out.rstrip()}\n\n{tail}\n" if out else tail
    return out, [r["id"] for r in rows] + stored_inline


def get_image(image_id: str) -> Optional[tuple[bytes, str, dict]]:
    """(bytes, mime, row) or None when the row or its blob is gone."""
    from okuro.db import get_db
    from okuro.db.blobs import get_bytes

    if not re.fullmatch(r"[0-9a-f]{16}", image_id or ""):
        return None
    row = get_db().fetchone("SELECT * FROM artifact_images WHERE id = ?", (image_id,))
    if not row:
        return None
    row = dict(row)
    data = get_bytes(row["sha256"], store_root())
    if data is None:
        # written before the store had its own folder (2026-10-04 morning)
        data = get_bytes(row["sha256"])
    if data is None:
        return None
    return data, row["mime"], row


def adopt_legacy() -> dict:
    """Copy images stored before the artifact store had its own folder from
    the shared blob root into it. Idempotent; the shared copy stays (the
    transcript store may hold the same bytes)."""
    from okuro.db import get_db
    from okuro.db.blobs import get_bytes, put_bytes

    copied = present = missing = 0
    for row in get_db().fetchall("SELECT DISTINCT sha256 FROM artifact_images"):
        sha = row["sha256"]
        if get_bytes(sha, store_root()) is not None:
            present += 1
            continue
        data = get_bytes(sha)
        if data is None:
            missing += 1
            continue
        put_bytes(data, store_root())
        copied += 1
    return {"copied": copied, "already": present, "missing": missing}


__all__ = ["ImageError", "URL_PREFIX", "adopt_legacy", "get_image", "image_size",
           "prepare_body", "sniff_mime", "store_image", "store_root"]

