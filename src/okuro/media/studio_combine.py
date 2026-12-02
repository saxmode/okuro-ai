# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO'S COMBINE (design v2 §6, owner Q14 A + decision d9c36794 "A"):
#          many films and many sounds, in order -> ONE Made film, made on the
#          CPU (ffmpeg, media/clip_join) by the flow runner as a step of its run
#          (jobs/studio_flow) — so versions, Run all and an isolation come with the
#          run, as for any Maker. The films are joined end to end in the order
#          given (clip_join.join: the first film's size and frame rate, each
#          film's own sound kept); then the sounds play one after another from
#          0:00 over the whole film, MIXED with the films' own sound
#          (clip_join.lay_sounds — never replacing it), cut at the film's end.
#          Stored as the user's own work (never derived) in the scope the run
#          runs in: inside an isolation its store and folder only. Its meta
#          (``combine``) names every film and sound in order and where each
#          sound plays. A film or sound that is gone, has no file or cannot be
#          read is refused in plain words, naming which (Film 2, Sound 1).
#          Also the length of a film (seconds_of): what a score for it is set to.
# index: FOLDER / META_KEY / TITLE / plain words | class CombineError | file_of | seconds_of | make
# AGENT_HEADER_END -->
"""Studio's Combine: films end to end, sounds from 0:00 mixed over them — one Made film."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Optional

#: the Made folder a combined film is stored under (the scope's own files)
FOLDER = "combined-films"
#: the asset meta key of a combined film's record
META_KEY = "combine"
#: what a combined film is called in Made
TITLE = "Combined film"

NO_FILM = "Combine needs at least one film"
GONE = "{what} is gone from Made"
NO_FILE = "{what}'s file is missing"
UNREADABLE = "{what} cannot be read ({why})"


class CombineError(ValueError):
    """A film or sound Combine cannot use — said in plain words, naming which."""


def file_of(asset_id: Any, what: str) -> Path:
    """The item's file, read in the scope's stores — :class:`CombineError`
    when it is gone or has no file."""
    from okuro.assets import store

    row = store.get_asset(str(asset_id)) if asset_id else None
    if row is None or (row.get("meta") or {}).get("made_deleted_at"):
        raise CombineError(GONE.format(what=what))
    found = store.resolve_file(row)
    if found is None:
        raise CombineError(NO_FILE.format(what=what))
    return Path(found)


def seconds_of(asset_id: str) -> Optional[float]:
    """A film's length in seconds (ffprobe), or None when it cannot be read."""
    from okuro.media import clip_join as CJ

    try:
        return CJ.probe(file_of(asset_id, "the film")).get("duration_s")
    except (CombineError, CJ.JoinError):
        return None


def make(films: list[str], sounds: list[str], *, db: Any = None) -> dict:
    """THE STEP'S WORK, in the scope it runs in: ``films`` (Made item ids, in
    order) joined, ``sounds`` laid over them from 0:00 — stored as a NEW Made
    film of the scope. ``{asset, films, sounds, width, height, fps, audio,
    duration_s, laid}``. :class:`CombineError` for an item it cannot use."""
    from okuro.assets import store
    from okuro.media import clip_join as CJ

    if not films:
        raise CombineError(NO_FILM)
    film_files = [file_of(a, f"Film {i}") for i, a in enumerate(films, 1)]
    sound_files = [file_of(a, f"Sound {i}") for i, a in enumerate(sounds, 1)]
    probes, lengths = [], []
    for i, f in enumerate(film_files, 1):
        try:
            probes.append(CJ.probe(f))
        except CJ.JoinError as exc:
            raise CombineError(UNREADABLE.format(what=f"Film {i}", why=exc)) from exc
    for i, f in enumerate(sound_files, 1):
        try:
            lengths.append(CJ.probe_sound(f)["duration_s"])
        except CJ.JoinError as exc:
            raise CombineError(UNREADABLE.format(what=f"Sound {i}", why=exc)) from exc
    with tempfile.TemporaryDirectory(prefix="okuro-combine-") as tmp:
        joined = Path(tmp) / "joined.mp4"
        info = CJ.join(film_files, joined, work=Path(tmp), probes=probes)
        laid = None
        out = joined
        if sound_files:
            out = Path(tmp) / "combined.mp4"
            laid = CJ.lay_sounds(joined, sound_files, out, duration_s=float(info["duration_s"] or 0),
                                 film_audio=bool(info["audio"]), durations=lengths)
        data = out.read_bytes()
    duration = (laid or {}).get("duration_s") or info.get("duration_s")
    meta = {META_KEY: {"films": list(films), "sounds": list(sounds),
                       "sound_rule": CJ.SOUND_RULE if sounds else None,
                       "laid": (laid or {}).get("sounds") or []},
            "join": {k: info[k] for k in ("width", "height", "fps", "audio", "rule")},
            "duration": duration}
    # the user's own work: never inside a derived block (deriving(None) says so)
    with store.deriving(None):
        row = store.register_asset(kind="video", source="studio", folder=FOLDER, data=data,
                                   mime="video/mp4", width=info["width"], height=info["height"],
                                   title=TITLE, meta=meta, db=db or store.get_db())
    return {"asset": row["id"], "films": len(films), "sounds": len(sounds),
            "width": info["width"], "height": info["height"], "fps": info["fps"],
            "audio": bool(info["audio"] or sounds), "duration_s": duration,
            "laid": (laid or {}).get("sounds") or []}


__all__ = ["CombineError", "FOLDER", "META_KEY", "TITLE", "file_of", "make", "seconds_of"]
