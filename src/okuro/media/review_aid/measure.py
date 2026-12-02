# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MEASUREMENTS for the review aid — per file (one result) and per
#          pair (two variants of the same input), by measurement family:
#          picture (incl. depth / normal / mask), video, audio, 3d, text.
#          Plus the Module quality_checks this package can run (decodes,
#          not_blank, audible, min_faces; acceptance P3a: not_noise (picture
#          structure on a full-resolution crop), moves, has_text (strict
#          UTF-8, no echo of the words), says_words — the last reads the word
#          error a speech recognizer left in the metrics, look.heard). Pure
#          functions over local files;
#          numpy + Pillow + ffmpeg/ffprobe, every one fail-soft: a file that
#          cannot be read yields {"error": ...}, never an exception.
# index: load_gray | picture | video (probe, frames, still) | audio (decode) |
#        mesh (glb / obj) | text | measure | pair | auto_checks |
#        warm_up_runs (the one timing rule: model load, reload, cold input)
# AGENT_HEADER_END -->
"""Kind-appropriate measurements of test outputs."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

#: longest side pictures are measured at (speed; differences survive it)
MEASURE_PX = 512
#: frames sampled per clip for motion / flicker
VIDEO_SAMPLES = 16
#: audio analysis rate and the silence floor
AUDIO_RATE = 16000
SILENCE_DB = -45.0
#: subprocess ceiling per call (seconds)
TOOL_TIMEOUT_S = 120
#: a clip whose mean frame-to-frame change is below this is a frozen still —
#: the same line the review aid flags as "nearly frozen" (aid.FLAGS video)
MOTION_MIN = 0.5
#: speech says its words when a recognizer hears them with at most this word
#: error rate (%) — the bar okuro's own Listen test passes at
#: (inference/voice_qualify.STT_WER_MAX = 0.15)
WER_MAX = 15.0
#: a picture whose neighbouring pixels agree less than this (structure, %)
#: is noise — real pictures measured >= 67.4, noise ~0 (see structure)
NOISE_STRUCTURE_MIN = 30.0
#: the centre crop (px) structure is measured on, at full resolution
STRUCTURE_CROP = 512


def _np():
    import numpy as np

    return np


def _image(path: Path, max_px: Optional[int] = MEASURE_PX):
    """``(gray float32 0..255, size)``. 16-bit / float pictures (depth maps
    are often saved as I;16) are scaled to 0..255 by their own range."""
    from PIL import Image

    np = _np()
    with Image.open(path) as im:
        size = im.size
        if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
            arr = np.asarray(im, dtype=np.float32)
            lo, hi = float(arr.min()), float(arr.max())
            arr = (arr - lo) / (hi - lo) * 255.0 if hi > lo else arr * 0.0
            im2 = Image.fromarray(arr.astype(np.uint8), "L")
        else:
            im2 = im.convert("L")
        if max_px and max(im2.size) > max_px:
            im2 = im2.copy()
            im2.thumbnail((max_px, max_px))
        return np.asarray(im2, dtype=np.float32), size


def load_gray(path, size: Optional[tuple[int, int]] = None):
    """Gray float32 0..255, resized to ``size`` when given."""
    from PIL import Image

    np = _np()
    arr, _ = _image(Path(path), None if size else MEASURE_PX)
    if size:
        arr = np.asarray(Image.fromarray(arr.astype(np.uint8), "L").resize(size),
                         dtype=np.float32)
    return arr


def _grad(arr):
    np = _np()
    gx = np.abs(np.diff(arr, axis=1))[:-1, :]
    gy = np.abs(np.diff(arr, axis=0))[:, :-1]
    return np.sqrt(gx * gx + gy * gy)


def sharpness(arr) -> float:
    """Variance of the Laplacian — the standard focus measure. Mean gradient
    (edge strength) barely moves under blur (a blurred step keeps its total
    rise); the Laplacian's variance drops sharply."""
    lap = (arr[1:-1, :-2] + arr[1:-1, 2:] + arr[:-2, 1:-1] + arr[2:, 1:-1]
           - 4 * arr[1:-1, 1:-1])
    return float(lap.var())


def _stats(arr) -> dict:
    np = _np()
    p2, p98 = np.percentile(arr, [2, 98])
    return {
        "mean": round(float(arr.mean()), 1),
        "std": round(float(arr.std()), 1),
        "edge_strength": round(float(_grad(arr).mean()), 2),
        "sharpness": round(sharpness(arr), 1),
        "clipped_pct": round(float(((arr <= 2) | (arr >= 253)).mean() * 100), 1),
        "range_pct": round(float((p98 - p2) / 255.0 * 100), 1),
    }


def edge_agree(a, b) -> Optional[float]:
    """How well the edges of ``a`` sit where ``b`` has edges — cosine of the
    two gradient maps, 0..100. A depth / normal / mask map whose outlines
    follow the input picture scores high; a halo or offset scores lower."""
    np = _np()
    ga, gb = _grad(a).ravel(), _grad(b).ravel()
    na, nb = float(np.linalg.norm(ga)), float(np.linalg.norm(gb))
    if na == 0 or nb == 0:
        return None
    return round(float(ga @ gb) / (na * nb) * 100, 1)


def structure(path: Path, crop: int = STRUCTURE_CROP) -> float:
    """How much neighbouring pixels agree, 0..100: the lag-1 correlation of
    the picture (horizontal and vertical, averaged) on a centre crop at FULL
    resolution — never resampled, because resampling correlates noise.
    White noise reads ~0; every real picture measured reads far above
    :data:`NOISE_STRUCTURE_MIN` (MEASURED 2026-10-22: 419 pictures — okuro's
    Made pictures and the system wallpapers — minimum 67.4, fine line art;
    uniform / gaussian noise at 64-4096 px: -0.2..0.2). A flat picture is
    100 (not noise; not_blank judges it)."""
    from PIL import Image

    np = _np()
    with Image.open(path) as im:
        w, h = im.size
        left, top = max(0, (w - crop) // 2), max(0, (h - crop) // 2)
        part = im.crop((left, top, min(w, left + crop), min(h, top + crop)))
        if part.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
            arr = np.asarray(part, dtype=np.float32)
        else:
            arr = np.asarray(part.convert("L"), dtype=np.float32)

    def corr(a, b) -> float:
        a, b = a - a.mean(), b - b.mean()
        d = float(np.sqrt((a * a).sum() * (b * b).sum()))
        return float((a * b).sum()) / d if d else 1.0
    if arr.shape[0] < 2 or arr.shape[1] < 2:
        return 100.0
    return round((corr(arr[:, :-1], arr[:, 1:]) + corr(arr[:-1, :], arr[1:, :])) / 2 * 100, 1)


def picture(path: Path, input_path: Optional[Path] = None) -> dict:
    arr, size = _image(path)
    out = {"width": size[0], "height": size[1], **_stats(arr),
           "structure_pct": structure(path)}
    if input_path is not None:
        try:
            ref = load_gray(input_path, size=(arr.shape[1], arr.shape[0]))
            agree = edge_agree(arr, ref)
            if agree is not None:
                out["edge_agree"] = agree
        except Exception:  # noqa: BLE001 — the input is optional context
            pass
    return out


# ---- video ---------------------------------------------------------------

def _run(cmd: list[str], *, binary: bool = False):
    if not shutil.which(cmd[0]):
        raise RuntimeError(f"{cmd[0]} is not installed")
    p = subprocess.run(cmd, capture_output=True, timeout=TOOL_TIMEOUT_S)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exit {p.returncode}: "
                           f"{p.stderr.decode('utf-8', 'replace')[-300:]}")
    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


def probe(path: Path) -> dict:
    """ffprobe: duration, fps, size, frames, whether it has sound."""
    data = json.loads(_run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", str(path)]))
    out: dict = {"has_audio": False}
    for s in data.get("streams") or []:
        if s.get("codec_type") == "video" and "width" not in out:
            out["width"], out["height"] = s.get("width"), s.get("height")
            num, _, den = str(s.get("avg_frame_rate") or "0/1").partition("/")
            try:
                out["fps"] = round(float(num) / float(den or 1), 2)
            except (ValueError, ZeroDivisionError):
                pass
            if s.get("nb_frames"):
                out["frames"] = int(s["nb_frames"])
        if s.get("codec_type") == "audio":
            out["has_audio"] = True
    try:
        out["duration_s"] = round(float((data.get("format") or {}).get("duration")), 2)
    except (TypeError, ValueError):
        pass
    return out


def frames(path: Path, *, n: int = VIDEO_SAMPLES, width: int = 160,
           duration: Optional[float] = None):
    """``n`` gray frames spread over the clip, as an (n, h, w) float array."""
    np = _np()
    info = probe(path)
    duration = duration or info.get("duration_s") or 1.0
    rate = max(0.1, n / float(duration))
    w = width
    h = int(round((info.get("height") or width) * width / float(info.get("width") or width)))
    h = max(2, h + h % 2)
    raw = _run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                f"fps={rate:.4f},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
               binary=True)
    per = w * h
    if not raw or per == 0:
        raise RuntimeError("no frames decoded")
    count = len(raw) // per
    return np.frombuffer(raw[: count * per], dtype=np.uint8).reshape(count, h, w).astype(
        np.float32)


def still(path: Path, at_s: float, out: Path) -> Path:
    """One colour frame at ``at_s`` seconds as a PNG (a seek past the last
    frame writes nothing — then one earlier point is tried)."""
    for t in (at_s, at_s - 0.5, 0.0):
        _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
              "-frames:v", "1", str(out)])
        if out.exists() and out.stat().st_size:
            return out
    raise RuntimeError("no frame decoded")


def video(path: Path) -> dict:
    np = _np()
    info = probe(path)
    fr = frames(path, duration=info.get("duration_s"))
    out = {k: info[k] for k in ("width", "height", "fps", "duration_s", "has_audio")
           if k in info}
    if len(fr) >= 2:
        diffs = np.abs(np.diff(fr, axis=0))
        means = fr.reshape(len(fr), -1).mean(axis=1)
        out["motion"] = round(float(diffs.mean()), 2)
        out["flicker"] = round(float(np.abs(np.diff(means)).mean()), 2)
    out["std"] = round(float(fr.std()), 1)
    out["clipped_pct"] = round(float(((fr <= 2) | (fr >= 253)).mean() * 100), 1)
    out["mean"] = round(float(fr.mean()), 1)
    if info.get("has_audio"):
        try:
            out["rms_db"] = audio(path).get("rms_db")
        except Exception:  # noqa: BLE001 — sound is a side note on a clip
            pass
    return out


# ---- audio ---------------------------------------------------------------

def decode(path: Path):
    """Mono float32 samples at AUDIO_RATE (any format ffmpeg reads)."""
    np = _np()
    raw = _run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(AUDIO_RATE),
                "-f", "f32le", "-"], binary=True)
    return np.frombuffer(raw, dtype=np.float32)


def _db(x: float) -> float:
    import math

    return round(20 * math.log10(x), 1) if x > 1e-9 else -120.0


def audio(path: Path, samples=None) -> dict:
    np = _np()
    x = decode(path) if samples is None else samples
    if x.size == 0:
        raise RuntimeError("no samples decoded")
    win = AUDIO_RATE // 20                      # 50 ms
    n = x.size // win
    rms_w = np.sqrt((x[: n * win].reshape(n, win) ** 2).mean(axis=1)) if n else np.array([0.0])
    silent = rms_w < 10 ** (SILENCE_DB / 20)
    longest = run = 0
    for s in silent:
        run = run + 1 if s else 0
        longest = max(longest, run)
    return {
        "duration_s": round(x.size / AUDIO_RATE, 2),
        "rms_db": _db(float(np.sqrt((x ** 2).mean()))),
        "peak_db": _db(float(np.abs(x).max())),
        "clipped_pct": round(float((np.abs(x) >= 0.999).mean() * 100), 2),
        "silence_pct": round(float(silent.mean() * 100), 1),
        "longest_silence_s": round(longest * win / AUDIO_RATE, 2),
    }


# ---- 3d --------------------------------------------------------------------

_COMP = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4),
         5126: ("f", 4)}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def mesh(path: Path, *, want_points: bool = False) -> dict:
    """Vertices / faces of a .glb (binary glTF) or .obj, and optionally the
    POSITION points (for the preview views). Pure python + numpy."""
    np = _np()
    p = Path(path)
    if p.suffix.lower() == ".obj":
        v = f = 0
        pts = []
        for line in p.read_text(errors="replace").splitlines():
            if line.startswith("v "):
                v += 1
                if want_points:
                    pts.append([float(t) for t in line.split()[1:4]])
            elif line.startswith("f "):
                f += 1
        out = {"vertices": v, "faces": f}
        if want_points and pts:
            out["points"] = np.asarray(pts, dtype=np.float32)
        return out
    data = p.read_bytes()
    if data[:4] != b"glTF":
        raise RuntimeError("not a binary glTF (.glb) file")
    off, gltf, binchunk = 12, None, b""
    while off + 8 <= len(data):
        ln, typ = struct.unpack_from("<I4s", data, off)
        chunk = data[off + 8: off + 8 + ln]
        if typ == b"JSON":
            gltf = json.loads(chunk)
        elif typ == b"BIN\x00":
            binchunk = chunk
        off += 8 + ln
    if not gltf:
        raise RuntimeError("glb without a JSON chunk")
    acc = gltf.get("accessors") or []
    views = gltf.get("bufferViews") or []
    verts = faces = 0
    pts = []
    for m in gltf.get("meshes") or []:
        for prim in m.get("primitives") or []:
            pos = (prim.get("attributes") or {}).get("POSITION")
            if pos is not None and pos < len(acc):
                verts += int(acc[pos].get("count") or 0)
                if want_points and binchunk:
                    a = acc[pos]
                    bv = views[a.get("bufferView", 0)]
                    fmt, size = _COMP.get(a.get("componentType"), ("f", 4))
                    start = int(bv.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
                    count = int(a.get("count") or 0)
                    stride = int(bv.get("byteStride") or size * 3)
                    if fmt == "f" and stride == 12:
                        pts.append(np.frombuffer(binchunk, dtype=np.float32, count=count * 3,
                                                 offset=start).reshape(count, 3))
            idx = prim.get("indices")
            if idx is not None and idx < len(acc):
                faces += int(acc[idx].get("count") or 0) // 3
            elif pos is not None and pos < len(acc):
                faces += int(acc[pos].get("count") or 0) // 3
    out = {"vertices": verts, "faces": faces}
    if want_points and pts:
        out["points"] = np.concatenate(pts)
    return out


# ---- text ------------------------------------------------------------------

def _tokens(t: str) -> list[str]:
    import re

    return re.findall(r"[\w']+", t.lower())


def text(path: Path) -> dict:
    """Words, characters, lines of a TEXT file — strict UTF-8 with no NUL
    byte, so a picture or any binary handed to a text Module does not
    decode (it used to read as 'words' through errors='replace')."""
    raw = Path(path).read_bytes()
    if b"\x00" in raw:
        raise ValueError("not text: the file holds NUL bytes")
    try:
        t = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"not UTF-8 text ({exc.reason} at byte {exc.start})") from exc
    toks = _tokens(t)
    out = {"words": len(t.split()), "chars": len(t), "lines": t.count("\n") + 1}
    if toks:   # word diversity: distinct words / words, 0..100 (levers W2)
        out["word_diversity"] = round(len(set(toks)) / len(toks) * 100, 1)
    return out


def word_error(hyp: str, ref: str) -> Optional[float]:
    """Word error rate of a transcript against a reference, in % (word-level
    edit distance / reference words; case and punctuation ignored). None
    when the reference has no words."""
    r, h = _tokens(ref), _tokens(hyp)
    if not r:
        return None
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, hw in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw))
        prev = cur
    return round(prev[-1] / len(r) * 100, 1)


# ---- the dispatch ----------------------------------------------------------

def measure(family: str, path: Optional[Path], input_path: Optional[Path] = None) -> dict:
    """Per-file metrics for ``family``; ``{"error": ...}`` when unreadable."""
    if path is None or not Path(path).exists():
        return {"error": "file not found"}
    try:
        if family == "picture":
            return picture(Path(path), input_path)
        if family == "video":
            return video(Path(path))
        if family == "audio":
            return audio(Path(path))
        if family == "3d":
            return mesh(Path(path))
        if family == "text":
            return text(Path(path))
    except Exception as exc:  # noqa: BLE001 — a bad file is a finding, not a crash
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return {}


def pair(family: str, a: Optional[Path], b: Optional[Path], ma: dict, mb: dict) -> dict:
    """How different two variants' results for the SAME input are."""
    np = _np()
    out: dict = {}
    try:
        if family == "picture" and a and b:
            ga = load_gray(a, size=(256, 256))
            gb = load_gray(b, size=(256, 256))
            out["mean_diff"] = round(float(np.abs(ga - gb).mean()), 2)
        elif family == "video" and a and b:
            fa = frames(Path(a), n=4, width=128, duration=ma.get("duration_s"))
            fb = frames(Path(b), n=4, width=128, duration=mb.get("duration_s"))
            k = min(len(fa), len(fb))
            if k and fa.shape[1:] == fb.shape[1:]:
                out["mean_diff"] = round(float(np.abs(fa[:k] - fb[:k]).mean()), 2)
        elif family == "text" and a and b:
            ta = Path(a).read_text(encoding="utf-8", errors="replace")
            tb = Path(b).read_text(encoding="utf-8", errors="replace")
            out["same_pct"] = round(SequenceMatcher(None, ta, tb).ratio() * 100, 1)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    for key in ("duration_s", "rms_db", "faces", "words"):
        if isinstance(ma.get(key), (int, float)) and isinstance(mb.get(key), (int, float)):
            out[f"{key}_delta"] = round(float(mb[key]) - float(ma[key]), 2)
    return out


def auto_checks(names: list[str], family: str, m: dict) -> list[dict]:
    """Run the Module's quality_checks that apply to ``family`` against the
    metrics already measured. ``ok`` None = cannot be judged here."""
    from okuro.media.review_aid.kinds import AUTO_CHECKS

    out = []
    for name in names or []:
        fams, words = AUTO_CHECKS.get(name, ((), ""))
        if family not in fams:
            out.append({"name": name, "ok": None, "detail": "not measured for this kind"})
            continue
        err = m.get("error")
        if name == "decodes":
            ok, det = (not err), (err or words)
        elif err:
            ok, det = False, err
        elif name == "not_blank":
            std = m.get("std")
            ok, det = (std is None or std >= 2.0), f"spread {std}"
        elif name == "audible":
            rms = m.get("rms_db")
            ok = rms is not None and rms > -50.0
            det = f"loudness {rms} dBFS" if rms is not None else "no sound track"
        elif name == "min_faces":
            ok, det = (m.get("faces") or 0) > 0, f"{m.get('faces', 0)} faces"
        elif name == "not_noise":
            st = m.get("structure_pct")
            ok = st is not None and st >= NOISE_STRUCTURE_MIN
            det = (f"neighbouring pixels agree {st}% (noise ~0, at least "
                   f"{NOISE_STRUCTURE_MIN:g}%)" if st is not None else "structure not measured")
        elif name == "moves":
            # fewer than two frames is no motion at all — never "not judged"
            mo = m.get("motion")
            ok = mo is not None and mo >= MOTION_MIN
            det = f"motion {mo}" if mo is not None else "fewer than two frames read"
        elif name == "has_text":
            # an answer that only repeats the words it was given is no answer
            # (the caller sets ``echo``, it knows the words)
            n = m.get("words") or 0
            ok = n >= 1 and not m.get("echo")
            det = "it only repeats the words it was given" if m.get("echo") else f"{n} words"
        elif name == "says_words":
            # the speech recognizer's word error rate, merged into the metrics
            # by the caller (look.heard) — no recognizer = cannot be judged
            wer = m.get("wer")
            ok = None if wer is None else wer <= WER_MAX
            det = (f"word error {wer}% (at most {WER_MAX:g}%)" if wer is not None
                   else m.get("heard_error") or "no speech recognizer here")
        else:
            ok, det = None, "unknown check"
        out.append({"name": name, "ok": ok, "detail": det})
    return out


# ---- timing: which runs measure the setting, which the warm-up -------------

#: a run slower than this x the batch median is a model (re)load
COLD_FACTOR = 3.0


def warm_up_runs(runs: list[dict], *, per_input: bool = False) -> set[int]:
    """Indexes of ``runs`` whose wall time is NOT the cost of their setting —
    ONE rule for every review aid (variant times and lever costs alike).
    ``runs`` = ``[{"wall_s", "at"?, "input"?}]``; run order = ``at`` (the
    Made item's made_at) where every timed run has one, else list order.

    1. the batch's FIRST run — it loads the model;
    2. a run slower than COLD_FACTOR x the batch median — a reload;
    3. ``per_input``: the FIRST run on each input — a new start picture is
       uploaded and encoded, later runs on the same input reuse ComfyUI's
       node cache, so it is not like-for-like with them (MEASURED, Film batch
       d8084710de63: the default run of input 2 took 29.5 s, the next run
       with the same sampler and LoRA 26.8 s).
    """
    timed = [n for n, r in enumerate(runs) if _is_num(r.get("wall_s"))]
    if not timed:
        return set()
    if all(r.get("at") for r in (runs[n] for n in timed)):
        timed.sort(key=lambda n: str(runs[n]["at"]))
    out = {timed[0]}
    med = _median_of([runs[n]["wall_s"] for n in timed])
    if med:
        out |= {n for n in timed if runs[n]["wall_s"] > COLD_FACTOR * med}
    if per_input:
        seen: set = set()
        for n in timed:
            key = runs[n].get("input")
            if key not in seen:
                seen.add(key)
                out.add(n)
    return out


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _median_of(vals: list) -> Optional[float]:
    import statistics

    nums = [float(v) for v in vals if _is_num(v)]
    return statistics.median(nums) if nums else None


__all__ = ["COLD_FACTOR", "MOTION_MIN", "NOISE_STRUCTURE_MIN", "STRUCTURE_CROP", "WER_MAX",
           "audio", "auto_checks", "decode", "edge_agree", "sharpness", "frames", "load_gray",
           "measure", "mesh", "pair", "picture", "probe", "still", "structure", "text", "video",
           "warm_up_runs"]
