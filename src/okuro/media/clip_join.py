# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: JOIN CLIPS INTO ONE (Film plan A4) — ffmpeg only, CPU, no store and no
#          okuro rule: probe every clip, pick ONE size and frame rate, re-encode
#          each clip to it, then put them end to end in the order given.
#          THE RULE (pinned): the film takes the FIRST clip's size (rounded down
#          to even — H.264 needs it) and its frame rate. Every other clip is
#          scaled to fit inside that size with its own shape kept (black bars
#          fill the rest, never stretched or cropped) and set to that frame
#          rate. SOUND: when NO clip has sound the film has none; when ANY clip
#          has sound the film has one track (48 kHz stereo) and a clip without
#          sound adds silence for its length, so the sound never slides against
#          the picture. Every part is encoded the same way (H.264 yuv420p, AAC),
#          so the parts are joined without a second encode (concat demuxer,
#          stream copy). An encoder this ffmpeg lacks is replaced by the next
#          one it has (libx264 > libopenh264 > mpeg4).
#          SOUNDS LAID OVER A FILM (lay_sounds, Studio's Combine — owner
#          2026-11-24, decision d9c36794 "A"): the sounds play one after
#          another from 0:00, MIXED with the film's own sound when it has one
#          (never replacing it); the film's length is the length — a soundtrack
#          longer than the film is cut at its end, a shorter one leaves silence.
#          The picture is copied as it is (no second encode).
# index: RULE / FPS_FALLBACK / AUDIO_RATE / SOUND_RULE / MIX_LIMIT | class JoinError | probe |
#        target | video_codec | normalise | concat | join | probe_sound | lay_sounds
# AGENT_HEADER_END -->
"""Join clips end to end at one size and frame rate (ffmpeg)."""

from __future__ import annotations

import functools
import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Callable, Iterable, Optional

#: the normalisation rule, as it is recorded on the result
RULE = "first_shot"
#: a frame rate when the first clip names none ffmpeg can read
FPS_FALLBACK = "24/1"
#: the film's sound, when it has any
AUDIO_RATE = 48000
#: one ffmpeg step gives up after this long (a stuck decoder)
STEP_TIMEOUT_S = 1800
#: H.264 first; the next one this ffmpeg has when it lacks it
_CODECS = (("libx264", ["-preset", "veryfast", "-crf", "18"]),
           ("libopenh264", ["-b:v", "8M"]),
           ("mpeg4", ["-q:v", "3"]))


class JoinError(RuntimeError):
    """A clip that cannot be read, or an ffmpeg step that failed."""


def _tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise JoinError(f"{name} is not installed")
    return found


def _run(cmd: list[str]) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=STEP_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise JoinError(f"{Path(cmd[0]).name} took longer than {STEP_TIMEOUT_S} s") from exc
    if p.returncode != 0:
        raise JoinError(f"{Path(cmd[0]).name} exit {p.returncode}: "
                        f"{p.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return p.stdout.decode("utf-8", "replace")


def _rate(value) -> Optional[str]:
    """``num/den`` when it is a real frame rate (both above 0), else None."""
    try:
        f = Fraction(str(value or ""))
    except (ValueError, ZeroDivisionError):
        return None
    return f"{f.numerator}/{f.denominator}" if f > 0 else None


def probe(path: Path) -> dict:
    """``{width, height, fps ("num/den" | None), has_audio, duration_s}`` of a
    clip; :class:`JoinError` when it holds no picture ffmpeg can read."""
    raw = _run([_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                str(path)])
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise JoinError("ffprobe answered no JSON") from exc
    out: dict = {"has_audio": False, "fps": None, "duration_s": None}
    for s in data.get("streams") or []:
        if s.get("codec_type") == "video" and "width" not in out and s.get("width"):
            out["width"], out["height"] = int(s["width"]), int(s["height"])
            out["fps"] = _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate"))
        elif s.get("codec_type") == "audio":
            out["has_audio"] = True
    if "width" not in out:
        raise JoinError("it holds no picture")
    try:
        out["duration_s"] = round(float((data.get("format") or {}).get("duration")), 3)
    except (TypeError, ValueError):
        pass
    return out


def target(probes: list[dict]) -> dict:
    """THE RULE: the first clip's size (rounded down to even) and frame rate;
    sound when any clip has it. ``{width, height, fps, audio, rule}``."""
    if not probes:
        raise JoinError("there is no clip to join")
    first = probes[0]
    return {"width": max(2, first["width"] - first["width"] % 2),
            "height": max(2, first["height"] - first["height"] % 2),
            "fps": first.get("fps") or FPS_FALLBACK,
            "audio": any(p.get("has_audio") for p in probes), "rule": RULE}


@functools.lru_cache(maxsize=4)
def video_codec(ffmpeg: str) -> tuple[str, ...]:
    """The encoder args: the first of :data:`_CODECS` this ffmpeg has."""
    try:
        listed = _run([ffmpeg, "-hide_banner", "-encoders"])
    except JoinError:
        listed = ""
    for name, args in _CODECS:
        if f" {name} " in listed:
            return ("-c:v", name, *args)
    return ("-c:v", _CODECS[-1][0], *_CODECS[-1][1])


def normalise(src: Path, out: Path, tgt: dict, *, has_audio: bool) -> None:
    """One clip at the film's size, frame rate and sound (see the rule)."""
    ffmpeg = _tool("ffmpeg")
    w, h, fps = tgt["width"], tgt["height"], tgt["fps"]
    graph = (f"[0:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps},"
             f"format=yuv420p[v]")
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src)]
    maps = ["-map", "[v]"]
    if tgt["audio"]:
        if has_audio:
            graph += (f";[0:a:0]aresample={AUDIO_RATE},"
                      f"aformat=sample_fmts=fltp:channel_layouts=stereo,apad[a]")
            maps += ["-map", "[a]"]
        else:
            # silence as long as the picture (-shortest ends it with the picture)
            cmd += ["-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate={AUDIO_RATE}"]
            maps += ["-map", "1:a:0"]
        sound = ["-c:a", "aac", "-b:a", "160k", "-ar", str(AUDIO_RATE), "-ac", "2", "-shortest"]
    else:
        sound = ["-an"]
    _run([*cmd, "-filter_complex", graph, *maps, *video_codec(ffmpeg), "-pix_fmt", "yuv420p",
          *sound, "-video_track_timescale", "90000", "-movflags", "+faststart", str(out)])


def concat(parts: Iterable[Path], out: Path) -> None:
    """The parts end to end, as they are (all encoded alike: no second encode)."""
    parts = [Path(p) for p in parts]
    listing = out.with_name(out.name + ".parts.txt")
    listing.write_text("".join("file '{}'\n".format(str(p.resolve()).replace("'", "'\\''"))
                               for p in parts), encoding="utf-8")
    try:
        _run([_tool("ffmpeg"), "-v", "error", "-y", "-f", "concat", "-safe", "0",
              "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out)])
    finally:
        listing.unlink(missing_ok=True)


def join(clips: list[Path], out: Path, *, work: Path, probes: Optional[list[dict]] = None,
         on_step: Optional[Callable[[int, int], None]] = None) -> dict:
    """``clips`` in order -> one clip at ``out`` (parts made in ``work``).
    ``on_step(done, total)`` after each clip and after the join (total =
    clips + 1). The film's ``{width, height, fps, audio, rule, duration_s}``."""
    probes = probes if probes is not None else [probe(Path(c)) for c in clips]
    tgt = target(probes)
    total = len(clips) + 1
    parts = []
    for i, (clip, info) in enumerate(zip(clips, probes)):
        part = Path(work) / f"part-{i:03d}.mp4"
        normalise(Path(clip), part, tgt, has_audio=bool(info.get("has_audio")))
        parts.append(part)
        if on_step:
            on_step(i + 1, total)
    concat(parts, Path(out))
    if on_step:
        on_step(total, total)
    return {**tgt, "duration_s": probe(Path(out)).get("duration_s")}


# --- sounds laid over a film (Studio's Combine) ----------------------------------------------

#: the sound rule, as it is recorded on the result (owner 2026-11-24, decision d9c36794 "A")
SOUND_RULE = "after_one_another_from_0_mixed"
#: the mix's ceiling: two full-scale tracks summed are held under it (a lookahead
#: limiter, its delay compensated) — never halved, so each stays as loud as it was
MIX_LIMIT = 0.95


def probe_sound(path: Path) -> dict:
    """``{duration_s}`` of a sound file; :class:`JoinError` when it holds no
    sound ffmpeg can read."""
    raw = _run([_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                str(path)])
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise JoinError("ffprobe answered no JSON") from exc
    if not any(s.get("codec_type") == "audio" for s in data.get("streams") or []):
        raise JoinError("it holds no sound")
    try:
        return {"duration_s": round(float((data.get("format") or {}).get("duration")), 3)}
    except (TypeError, ValueError) as exc:
        raise JoinError("its length cannot be read") from exc


def lay_sounds(film: Path, sounds: list[Path], out: Path, *, duration_s: float,
               film_audio: bool, durations: Optional[list[float]] = None) -> dict:
    """THE SOUND RULE: ``sounds`` one after another from 0:00 over ``film``,
    mixed with the film's own sound when it has one (``film_audio``), cut at
    the film's length ``duration_s``. ``durations`` = each sound's length, when
    the caller probed them. ``{rule, duration_s, sounds: [{start_s, end_s,
    heard}]}`` — where each sound plays; ``heard`` false = it starts after the
    film ends."""
    if not sounds:
        raise JoinError("there is no sound to lay")
    ffmpeg = _tool("ffmpeg")
    durations = durations if durations is not None else [probe_sound(Path(s))["duration_s"]
                                                         for s in sounds]
    fmt = f"aresample={AUDIO_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
    graph = [f"[{i}:a:0]{fmt}[s{i}]" for i in range(1, len(sounds) + 1)]
    graph.append("".join(f"[s{i}]" for i in range(1, len(sounds) + 1))
                 + f"concat=n={len(sounds)}:v=0:a=1[snd]")
    if film_audio:
        graph.append(f"[0:a:0]{fmt}[own]")
        graph.append("[own][snd]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                     f"alimiter=limit={MIX_LIMIT}:level=0:latency=1[a]")
    else:
        graph.append("[snd]apad[a]")
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(film)]
    for s in sounds:
        cmd += ["-i", str(s)]
    _run([*cmd, "-filter_complex", ";".join(graph), "-map", "0:v:0", "-map", "[a]",
          "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", str(AUDIO_RATE), "-ac", "2",
          "-t", f"{float(duration_s):.3f}", "-movflags", "+faststart", str(out)])
    laid, at = [], 0.0
    for d in durations:
        laid.append({"start_s": round(at, 3), "end_s": round(min(at + d, duration_s), 3),
                     "heard": at < duration_s})
        at += d
    return {"rule": SOUND_RULE, "duration_s": probe(Path(out)).get("duration_s"),
            "sounds": laid}


__all__ = ["AUDIO_RATE", "FPS_FALLBACK", "JoinError", "MIX_LIMIT", "RULE", "SOUND_RULE", "concat",
           "join", "lay_sounds", "normalise", "probe", "probe_sound", "target", "video_codec"]
