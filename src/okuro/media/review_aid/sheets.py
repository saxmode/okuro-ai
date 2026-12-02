# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: COMPARISON SHEETS for the review aid — one PNG grid of inputs
#          (rows) × variants (columns), whatever the kind: a picture /
#          depth / normal / mask cell is the result itself, a video cell is
#          its first · middle · last frame, an audio cell is a waveform over
#          a spectrogram, a 3D cell is four point views (front, side, back,
#          top). Pillow + numpy; written to a working dir the caller owns —
#          the images reach the owner only through artifact_write's image
#          store, never a repo.
# index: CELL | font | fit | label_cell | grid | frames_cell | audio_cell |
#        mesh_cell | text_cell | result_cell (one result file, any family) |
#        files_sheet (P3a: the PNG export from files alone — agents and the
#        acceptance job; no asset store, no port)
# AGENT_HEADER_END -->
"""Compose comparison sheets."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

#: cell size (px) of one result in a sheet
CELL = 256
#: a video cell: first · middle · last frame side by side
VIDEO_W, VIDEO_H = 504, 140
#: rows per sheet before it is split (a sheet stays readable on a phone)
ROWS_PER_SHEET = 6
_BG = (18, 18, 20)
_FG = (235, 235, 235)
_MUTED = (150, 150, 155)
_ACCENT = (120, 200, 140)


#: a TrueType face with the glyphs the sheet uses (× · ★ —) when one is
#: installed; Pillow's own default font lacks them, so text is made ASCII then
_FACES = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
          "/usr/share/fonts/TTF/DejaVuSans.ttf", "/Library/Fonts/Arial Unicode.ttf",
          "C:/Windows/Fonts/arial.ttf")
_ASCII = {"×": "x", "★": "*", "—": "-", "–": "-", "·": "|", "↔": "<->", "✗": "X", "…": "..."}


def font(size: int = 14):
    from PIL import ImageFont

    for face in _FACES:
        try:
            f = ImageFont.truetype(face, size)
            f.unicode_ok = True
            return f
        except (OSError, AttributeError):
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                       # Pillow < 10.1
        return ImageFont.load_default()


def _safe(text: str, fnt) -> str:
    if getattr(fnt, "unicode_ok", False):
        return str(text)
    return "".join(_ASCII.get(ch, ch if ord(ch) < 128 else "?") for ch in str(text))


def _open_rgb(path: Path):
    """RGB copy of a picture; 16-bit / float maps are scaled by their range."""
    import numpy as np
    from PIL import Image

    with Image.open(path) as im:
        if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
            arr = np.asarray(im, dtype=np.float32)
            lo, hi = float(arr.min()), float(arr.max())
            arr = (arr - lo) / (hi - lo) * 255.0 if hi > lo else arr * 0.0
            return Image.fromarray(arr.astype(np.uint8), "L").convert("RGB")
        return im.convert("RGB")


def fit(img, w: int = CELL, h: int = CELL):
    """``img`` letterboxed into a w×h tile."""
    from PIL import Image

    tile = Image.new("RGB", (w, h), _BG)
    im = img.copy()
    im.thumbnail((w, h))
    tile.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    return tile


def label_cell(text: str, w: int = CELL, h: int = CELL, *, muted: bool = True):
    """A tile that says something instead of showing a result (failed, missing)."""
    from PIL import Image, ImageDraw

    tile = Image.new("RGB", (w, h), _BG)
    d = ImageDraw.Draw(tile)
    _wrap(d, text, (10, h // 2 - 20), w - 20, font(13), _MUTED if muted else _FG)
    return tile


def _wrap(draw, text: str, xy, width: int, fnt, fill, max_lines: int = 4) -> int:
    words, line, lines = str(text or "").split(), "", []
    for wd in words:
        trial = f"{line} {wd}".strip()
        if draw.textlength(trial, font=fnt) <= width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = wd
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: max(0, len(lines[-1]) - 1)] + "…"
    x, y = xy
    for ln in lines:
        draw.text((x, y), _safe(ln, fnt), font=fnt, fill=fill)
        y += int(getattr(fnt, "size", 12) * 1.25) + 1
    return y


def grid(rows: list[dict], col_labels: list[str], out: Path, *, title: str = "",
         input_label: str = "input", cell_w: int = CELL, cell_h: int = CELL,
         highlight: Optional[int] = None) -> list[Path]:
    """Write one or more sheets. ``rows`` = ``[{"label", "input": PIL|None,
    "cells": [PIL, ...], "captions": [str, ...]}]``; ``highlight`` = the
    1-based column of the recommended variant (its header is marked).
    Returns the written paths (``out`` itself, or ``out-2.png`` … when the
    rows are split)."""
    from PIL import Image, ImageDraw

    has_input = any(r.get("input") is not None for r in rows)
    ncols = len(col_labels) + (1 if has_input else 0)
    pad, head, cap, rowlab = 8, 46, 30, 22
    title_h = 30 if title else 0
    paths: list[Path] = []
    chunks = [rows[i:i + ROWS_PER_SHEET] for i in range(0, len(rows), ROWS_PER_SHEET)] or [[]]
    for n, chunk in enumerate(chunks, 1):
        W = pad + ncols * (cell_w + pad)
        H = title_h + head + len(chunk) * (rowlab + cell_h + cap + pad) + pad
        sheet = Image.new("RGB", (W, H), _BG)
        d = ImageDraw.Draw(sheet)
        if title:
            f16 = font(16)
            d.text((pad, 8), _safe(title + (f"  ({n}/{len(chunks)})" if len(chunks) > 1 else ""),
                                   f16), font=f16, fill=_FG)
        x = pad
        heads = ([input_label] if has_input else []) + list(col_labels)
        for ci, lab in enumerate(heads):
            k = ci - (1 if has_input else 0) + 1
            mark = highlight is not None and k == highlight
            _wrap(d, ("★ recommended · " if mark else "") + lab, (x, title_h + 6), cell_w,
                  font(14), _ACCENT if mark else _FG, max_lines=2)
            x += cell_w + pad
        y = title_h + head
        for r in chunk:
            f13 = font(13)
            d.text((pad, y + 3), _safe(str(r.get("label") or "")[:120], f13), font=f13,
                   fill=_MUTED)
            y += rowlab
            x = pad
            tiles = ([r.get("input") or label_cell("no input", cell_w, cell_h)]
                     if has_input else []) + list(r.get("cells") or [])
            caps = ([r.get("input_caption") or ""] if has_input else []) + list(
                r.get("captions") or [])
            for ti, tile in enumerate(tiles):
                sheet.paste(fit(tile, cell_w, cell_h), (x, y))
                if ti < len(caps) and caps[ti]:
                    _wrap(d, caps[ti], (x, y + cell_h + 3), cell_w, font(12), _MUTED, 2)
                x += cell_w + pad
            y += cell_h + cap + pad
        p = out if n == 1 else out.with_name(f"{out.stem}-{n}{out.suffix}")
        p.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(p, "PNG", optimize=True)
        paths.append(p)
    return paths


def picture_cell(path: Path):
    return _open_rgb(path)


def frames_cell(paths: list[Path], w: int = CELL * 3 // 2, h: int = CELL):
    """first · middle · last frame side by side in one wide tile."""
    from PIL import Image, ImageDraw

    tile = Image.new("RGB", (w, h), _BG)
    n = max(1, len(paths))
    fw = (w - (n - 1) * 3) // n
    d = ImageDraw.Draw(tile)
    for i, p in enumerate(paths):
        try:
            im = fit(_open_rgb(p), fw, h - 16)
        except Exception:  # noqa: BLE001
            im = label_cell("frame unreadable", fw, h - 16)
        tile.paste(im, (i * (fw + 3), 0))
        d.text((i * (fw + 3) + 2, h - 14), ("first", "middle", "last")[min(i, 2)]
               if n == 3 else f"frame {i + 1}", font=font(11), fill=_MUTED)
    return tile


def audio_cell(samples, rate: int, w: int = CELL, h: int = CELL):
    """Waveform (top third) over a log-magnitude spectrogram."""
    import numpy as np
    from PIL import Image, ImageDraw

    x = np.asarray(samples, dtype=np.float32)
    tile = Image.new("RGB", (w, h), _BG)
    d = ImageDraw.Draw(tile)
    wh = h // 3
    if x.size:
        cols = np.array_split(np.abs(x), w)
        peaks = np.array([c.max() if c.size else 0.0 for c in cols])
        mid = wh // 2
        for i, pk in enumerate(peaks):
            amp = int(min(1.0, float(pk)) * (mid - 1))
            d.line([(i, mid - amp), (i, mid + amp)],
                   fill=(230, 90, 80) if pk >= 0.999 else (120, 170, 230))
        n_fft, hop = 512, max(1, x.size // w)
        frames_ = [x[i:i + n_fft] for i in range(0, max(1, x.size - n_fft), hop)][:w]
        if frames_:
            win = np.hanning(n_fft).astype(np.float32)
            spec = np.stack([np.abs(np.fft.rfft(np.pad(f, (0, n_fft - f.size)) * win))
                             for f in frames_], axis=1)
            spec = 20 * np.log10(spec + 1e-6)
            spec = np.clip((spec - (spec.max() - 80)) / 80.0, 0, 1)[::-1]
            img = Image.fromarray((spec * 255).astype(np.uint8), "L").resize((w, h - wh - 2))
            tile.paste(Image.merge("RGB", (img, img.point(lambda v: v * 0.8),
                                           img.point(lambda v: v * 0.5))), (0, wh + 2))
    else:
        _wrap(d, "no samples", (10, h // 2), w - 20, font(13), _MUTED)
    return tile


def mesh_cell(points, w: int = CELL, h: int = CELL):
    """Four orthographic point views (front, side, back, top) in one tile."""
    import numpy as np
    from PIL import Image, ImageDraw

    tile = Image.new("RGB", (w, h), _BG)
    d = ImageDraw.Draw(tile)
    p = np.asarray(points, dtype=np.float32)
    if p.ndim != 2 or p.shape[0] == 0:
        _wrap(d, "no points", (10, h // 2), w - 20, font(13), _MUTED)
        return tile
    if p.shape[0] > 20000:
        p = p[:: p.shape[0] // 20000 + 1]
    p = p - p.mean(axis=0)
    s = float(np.abs(p).max()) or 1.0
    views = (("front", 0, 1, 1), ("side", 2, 1, 1), ("back", 0, 1, -1), ("top", 0, 2, 1))
    qw, qh = w // 2, h // 2
    for i, (name, a, b, sign) in enumerate(views):
        ox, oy = (i % 2) * qw, (i // 2) * qh
        xs = ((sign * p[:, a] / s) * 0.45 + 0.5) * (qw - 4) + ox + 2
        ys = ((-p[:, b] / s) * 0.45 + 0.5) * (qh - 16) + oy + 2
        for xx, yy in zip(xs.astype(int), ys.astype(int)):
            d.point((int(xx), int(yy)), fill=(200, 200, 210))
        d.text((ox + 3, oy + qh - 13), name, font=font(11), fill=_MUTED)
    return tile


def text_cell(text: str, w: int = CELL, h: int = CELL):
    from PIL import Image, ImageDraw

    tile = Image.new("RGB", (w, h), _BG)
    d = ImageDraw.Draw(tile)
    _wrap(d, text, (8, 8), w - 16, font(12), _FG, max_lines=14)
    return tile


def result_cell(family: str, path: Path, *, work_dir: Path, tag: str,
                metrics: Optional[dict] = None):
    """The tile of ONE result file, whatever its measurement family — a
    picture itself, a clip's first · middle · last frame (stills written into
    ``work_dir`` named by ``tag``), a sound's waveform + spectrogram, a mesh's
    four views, a text's first lines. A file that cannot be drawn is a label
    saying why, never an exception."""
    from okuro.media.review_aid import measure as M

    try:
        if family == "picture":
            return picture_cell(path)
        if family == "video":
            m = metrics or {}
            d = float(m.get("duration_s") or 1.0)
            tail = max(0.25, 2.0 / float(m.get("fps") or 8.0))
            stills = [M.still(path, t, Path(work_dir) / f"frame-{tag}-{n}.png")
                      for n, t in enumerate((0.0, d / 2, max(0.0, d - tail)))]
            return frames_cell(stills, VIDEO_W, VIDEO_H)
        if family == "audio":
            return audio_cell(M.decode(path), M.AUDIO_RATE)
        if family == "3d":
            pts = M.mesh(path, want_points=True).get("points")
            return mesh_cell(pts) if pts is not None else label_cell("no point data")
        if family == "text":
            return text_cell(Path(path).read_text(encoding="utf-8", errors="replace")[:900])
    except Exception as exc:  # noqa: BLE001
        return label_cell(f"cannot draw: {str(exc)[:60]}")
    return label_cell("—")


def files_sheet(family: str, rows: list[dict], col_labels: list[str], out: Path, *,
                title: str = "", work_dir: Optional[Path] = None) -> list[Path]:
    """The PNG export an agent or the owner reads: a sheet straight from
    FILES, no asset store and no port. ``rows`` = ``[{"label", "input": path
    | None, "files": [path | None, ...], "captions": [str, ...], "metrics":
    [dict, ...]?}]`` — one file per column, None = a "no result" tile.
    Returns the written PNG paths (split like :func:`grid`)."""
    work = Path(work_dir or Path(out).parent)
    work.mkdir(parents=True, exist_ok=True)
    tiles = []
    for i, r in enumerate(rows):
        row = {"label": r.get("label") or "", "cells": [], "captions": list(r.get("captions") or [])}
        if r.get("input") is not None:
            try:
                row["input"] = picture_cell(Path(r["input"]))
            except Exception:  # noqa: BLE001
                row["input"] = label_cell("input unreadable")
        mets = list(r.get("metrics") or [])
        for k, f in enumerate(r.get("files") or []):
            row["cells"].append(label_cell("no result") if f is None else result_cell(
                family, Path(f), work_dir=work, tag=f"{i}-{k}",
                metrics=mets[k] if k < len(mets) else None))
        tiles.append(row)
    wide = family == "video"
    return grid(tiles, col_labels, Path(out), title=title,
                cell_w=VIDEO_W if wide else CELL, cell_h=VIDEO_H if wide else CELL)


__all__ = ["CELL", "ROWS_PER_SHEET", "VIDEO_H", "VIDEO_W", "audio_cell", "files_sheet", "fit",
           "font", "frames_cell", "grid", "label_cell", "mesh_cell", "picture_cell",
           "result_cell", "text_cell"]
