# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: JOIN A FILM (Film plan A4): a film's CUT — its locked clip takes in
#          shot order (media/studio_film_plan.cut, read from the takes, never
#          stored) — becomes ONE clip in Made, the user's own work (never
#          derived), in the scope the film lives in: inside an isolation its
#          store and folder only (the job unit re-enters it, jobs/work). The
#          join is a `film_join` job (CPU, ffmpeg — media/clip_join: the first
#          shot's size and frame rate, sound only when a clip has it), started
#          from a SNAPSHOT of the cut: the takes the person saw when they asked.
#          Its meta (``film_plan``) names the film, the join's version, the
#          cut's key and every shot in order with its take and clip — what made
#          it. No key, argument or folder is called "film": that is the Film
#          Module's id, and a film plan is not that Module. Each join is a
#          NEW Made item (version 1, 2, …): an older version is never
#          overwritten; the one whose cut key is the cut's NOW "matches". A
#          start is refused in plain words, naming the shots: a shot without a
#          locked clip, a locked clip that is gone or has no file; a join of
#          the film already under way; a cut already joined (that version).
#          Only ids and numbers leave the scope (the job row, its result and
#          progress live in okuro's jobs folder): never a name or words.
# index: KIND / FOLDER / PLAN_KEY / ARG / LABEL / plain words | class JoinRefused | shots_words | cut_key |
#        missing_files | latest_job | versions | next_version | view (GET) | start (POST) |
#        make (the job's work)
# AGENT_HEADER_END -->
"""A film's locked shots, joined into one Made clip — a new version per cut."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

#: the job kind (jobs/kinds.py, jobs/film_join.py)
KIND = "film_join"
#: the Made folder a joined film is stored under (the scope's own files)
FOLDER = "joined-films"
#: the asset meta key of a joined film's record (never "film": the Film Module's id)
PLAN_KEY = "film_plan"
#: the job argument naming the film
ARG = "film_id"
#: what the job surfaces call the job — never the film's name (it leaves the scope)
LABEL = "Join film"
#: the unit the job counts its progress in: clips made alike (never "steps" —
#: on Studio's page a step is a Module node, J's plain words)
UNIT = "clips"

NO_SHOTS = "The film has no shots yet."
INCOMPLETE = "Lock a clip in every shot first: {shots} {has} no locked clip yet."
MISSING = "{why} — lock another take, or make the shot again."
GONE = "shot {n}'s clip is gone from Made"
NO_FILE = "shot {n}'s clip file is missing"
UNREADABLE = "shot {n}'s clip cannot be read ({why})"
BUSY = "This film is being joined now — wait until it is done."
JOINED = "This cut is joined already: version {v}."
FILM_GONE = "the film is gone"
READ_ONLY = "This film is from normal okuro — copy it into this mode to join it."

#: a join job that has not settled (jobs.store PENDING + LIVE)
_OPEN = ("queued", "requeued", "running", "waiting_gpu")


class JoinRefused(Exception):
    """A join that cannot start (HTTP 409 ``code``) or a job that cannot make
    it (exit 3). ``says`` is the plain sentence; ``shots`` the shot numbers it
    names; ``extra`` what the page needs (the running job, the version)."""

    def __init__(self, code: str, says: str, *, shots: Optional[list[int]] = None, **extra):
        super().__init__(says)
        self.code, self.says, self.shots, self.extra = code, says, list(shots or []), extra


def shots_words(ns: list[int]) -> str:
    """``shot 2`` · ``shots 2 and 4`` · ``shots 1, 3 and 4``."""
    ns = [int(n) for n in ns]
    if len(ns) == 1:
        return f"shot {ns[0]}"
    return "shots " + ", ".join(str(n) for n in ns[:-1]) + f" and {ns[-1]}"


def cut_key(shots: list[dict]) -> str:
    """The key of a cut: its shots in order, each with its locked take — two
    cuts with the same key join to the same film."""
    pairs = [[str(s.get("shot")), str(s.get("take"))] for s in shots]
    return hashlib.sha256(json.dumps(pairs).encode("utf-8")).hexdigest()[:16]


def _incomplete(cut: dict) -> Optional[JoinRefused]:
    if not cut["shots"]:
        return JoinRefused("cut_incomplete", NO_SHOTS)
    ns = [s["n"] for s in cut["shots"] if not s.get("take")]
    if not ns:
        return None
    return JoinRefused("cut_incomplete", INCOMPLETE.format(
        shots=shots_words(ns), has="has" if len(ns) == 1 else "have"), shots=ns)


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _file_of(n: int, asset_id: Any) -> tuple[Optional[Path], Optional[str]]:
    """``(the clip's file, None)`` or ``(None, why)`` — read in the scope's stores."""
    from okuro.assets import store

    row = store.get_asset(str(asset_id)) if asset_id else None
    if row is None or (row.get("meta") or {}).get("made_deleted_at"):
        return None, GONE.format(n=n)
    found = store.resolve_file(row)
    if found is None:
        return None, NO_FILE.format(n=n)
    return Path(found), None


def missing_files(shots: list[dict]) -> Optional[JoinRefused]:
    """A refusal naming every shot whose locked clip is gone or has no file."""
    whys, ns = [], []
    for s in shots:
        _, why = _file_of(s["n"], s.get("asset"))
        if why:
            whys.append(why)
            ns.append(s["n"])
    if not whys:
        return None
    return JoinRefused("clip_missing", _sentence(MISSING.format(why="; ".join(whys))), shots=ns)


def latest_job(film_id: str) -> Optional[dict]:
    """The newest join job of this film — ``{id, state, reason, not_before}`` —
    from okuro's jobs table (ids only live there), or None."""
    from okuro.jobs.store import JobStore

    try:
        row = JobStore().db().fetchone(
            "SELECT id, state, reason, not_before FROM jobs WHERE kind = ? "
            f"AND json_extract(args, '$.{ARG}') = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (KIND, str(film_id)))
    except Exception:  # noqa: BLE001 — no jobs table yet: no join
        return None
    return dict(row) if row else None


def _assets_db(db: Any = None):
    if db is not None:
        return db
    from okuro.assets import store

    return store.get_db()


def versions(film_id: str, *, key: Optional[str] = None, db: Any = None) -> list[dict]:
    """The film's joined versions in Made (not deleted there), newest first:
    ``[{asset, version, made_at, duration_s, shots, matches}]`` — ``matches``
    when its cut key is ``key`` (the cut now) and its file is still there."""
    from okuro.assets import store

    d = _assets_db(db)
    rows = d.fetchall(
        f"SELECT * FROM assets WHERE kind = 'video' AND json_extract(meta, '$.{PLAN_KEY}.id') = ? "
        "AND json_extract(meta, '$.made_deleted_at') IS NULL "
        f"ORDER BY CAST(json_extract(meta, '$.{PLAN_KEY}.version') AS INTEGER) DESC, created_at DESC",
        (str(film_id),))
    out = []
    for r in rows:
        row = dict(r)
        meta = json.loads(row.get("meta") or "{}")
        f = meta.get(PLAN_KEY) or {}
        same = bool(key) and f.get("key") == key
        out.append({"asset": row["id"], "version": f.get("version"),
                    "made_at": row.get("created_at"), "duration_s": meta.get("duration"),
                    "shots": len(f.get("shots") or []),
                    "matches": same and store.resolve_file(row) is not None,
                    "url": f"/api/assets/media/{row['id']}/file"})
    return out


def next_version(film_id: str, db: Any = None) -> int:
    """One more than every version this film was ever joined at — a version
    deleted from Made keeps its number."""
    row = _assets_db(db).fetchone(
        f"SELECT MAX(CAST(json_extract(meta, '$.{PLAN_KEY}.version') AS INTEGER)) AS v FROM assets "
        f"WHERE json_extract(meta, '$.{PLAN_KEY}.id') = ?", (str(film_id),))
    return int((dict(row) if row else {}).get("v") or 0) + 1


def _port(port):
    if port is not None:
        return port
    from okuro.media import studio_film_plan as FP

    return FP.Port()


def view(film_id: str, *, port=None) -> Optional[dict]:
    """GET: what the page shows for the join — ``{complete, missing (shot
    numbers without a locked clip), key, job {id, state, reason, not_before} |
    None, joining, versions, current (the version that matches the cut) |
    None, can_join, says}``. Normal okuro's film inside an isolation: its
    versions read through, never joined there. None: no such film."""
    from okuro.extensions.isolation import normal_store
    from okuro.media import studio_film_plan as FP
    from okuro.media import studio_films

    film = studio_films.read(film_id)
    if film is None:
        return None
    ro = bool(film.get("read_only"))
    chosen = {} if ro else _port(port).chosen(film.get("flow_id"))
    cut = FP.cut(film, chosen)
    key = cut_key(cut["shots"]) if cut["complete"] else None
    db = normal_store(_assets_db()) if ro else None
    vers = versions(film_id, key=key, db=db)
    job = None if ro else latest_job(film_id)
    joining = bool(job and job["state"] in _OPEN)
    current = next((v["version"] for v in vers if v["matches"]), None)
    says = None
    if ro:
        says = READ_ONLY
    elif (bad := _incomplete(cut)) is not None:
        says = bad.says
    elif joining:
        says = BUSY
    elif current is not None:
        says = JOINED.format(v=current)
    return {"complete": cut["complete"], "missing": [s["n"] for s in cut["shots"] if not s["take"]],
            "key": key, "job": job, "joining": joining, "versions": vers, "current": current,
            "can_join": says is None, "says": says}


def start(film_id: str, *, port=None, start_job: Optional[Callable] = None) -> dict:
    """POST: start the join of the cut as it is NOW — ``{job_id, kind, label,
    status, poll, key, shots}``. KeyError: no such film here ·
    isolation.ReadOnlyNormal · :class:`JoinRefused` (cut_incomplete ·
    clip_missing · busy · joined) · JobRefused from the runner."""
    from okuro.media import studio_film_plan as FP

    film = FP._writable(film_id)
    cut = FP.cut(film, _port(port).chosen(film.get("flow_id")))
    bad = _incomplete(cut)
    if bad is not None:
        raise bad
    shots = [{"shot": s["shot"], "n": s["n"], "take": s["take"], "asset": s["asset"]}
             for s in cut["shots"]]
    bad = missing_files(shots)
    if bad is not None:
        raise bad
    job = latest_job(film_id)
    if job and job["state"] in _OPEN:
        raise JoinRefused("busy", BUSY, job_id=job["id"])
    key = cut_key(shots)
    done = next((v for v in versions(film_id, key=key) if v["matches"]), None)
    if done is not None:
        raise JoinRefused("joined", JOINED.format(v=done["version"]), version=done["version"],
                          asset=done["asset"])
    if start_job is None:
        from okuro import jobs

        start_job = jobs.start
    job_id = start_job(KIND, {ARG: film["id"], "shots": shots, "key": key, "label": LABEL})
    return {"job_id": job_id, "kind": KIND, "label": LABEL, "status": "queued",
            "poll": f"/api/jobs/{job_id}", "key": key, "shots": len(shots)}


def make(film_id: str, shots: list[dict], key: str, *,
         on_step: Optional[Callable[[int, int], None]] = None) -> dict:
    """THE JOB'S WORK, in the scope it runs in: the snapshot's clips joined in
    shot order (media/clip_join), stored as a NEW Made clip of the scope —
    ``{film_id, asset, version, shots, width, height, fps, audio, duration_s}``.
    :class:`JoinRefused`: the film is gone, a clip is gone, has no file or
    cannot be read — said per shot."""
    from okuro.assets import store
    from okuro.media import clip_join as CJ
    from okuro.media import studio_films

    film = studio_films.get(film_id)
    if film is None:
        raise JoinRefused("film_gone", FILM_GONE)
    shots = sorted(shots, key=lambda s: int(s["n"]))
    bad = missing_files(shots)
    if bad is not None:
        raise bad
    files = [_file_of(s["n"], s["asset"])[0] for s in shots]
    probes, whys, ns = [], [], []
    for s, f in zip(shots, files):
        try:
            probes.append(CJ.probe(f))
        except CJ.JoinError as exc:
            whys.append(UNREADABLE.format(n=s["n"], why=exc))
            ns.append(s["n"])
    if whys:
        raise JoinRefused("clip_unreadable", _sentence(MISSING.format(why="; ".join(whys))),
                          shots=ns)
    with tempfile.TemporaryDirectory(prefix="okuro-film-join-") as tmp:
        out = Path(tmp) / "film.mp4"
        info = CJ.join(files, out, work=Path(tmp), probes=probes, on_step=on_step)
        data = out.read_bytes()
    db = store.get_db()
    version = next_version(film["id"], db)
    meta = {PLAN_KEY: {"id": film["id"], "name": film["name"], "version": version, "key": key,
                     "shots": [{"shot": s["shot"], "n": int(s["n"]), "take": s["take"],
                                "asset": s["asset"]} for s in shots]},
            "join": {k: info[k] for k in ("width", "height", "fps", "audio", "rule")},
            "duration": info.get("duration_s")}
    # the user's own work: never inside a derived block (deriving(None) says so)
    with store.deriving(None):
        row = store.register_asset(kind="video", source="studio", folder=FOLDER, data=data,
                                   mime="video/mp4", width=info["width"], height=info["height"],
                                   title=film["name"], meta=meta, db=db)
    return {ARG: film["id"], "asset": row["id"], "version": version, "shots": len(shots),
            **{k: info[k] for k in ("width", "height", "fps", "audio", "duration_s")}}


__all__ = ["ARG", "BUSY", "FOLDER", "INCOMPLETE", "JOINED", "JoinRefused", "KIND", "LABEL",
           "NO_SHOTS", "PLAN_KEY", "UNIT", "cut_key", "latest_job", "make", "missing_files",
           "next_version", "shots_words", "start", "versions", "view"]
