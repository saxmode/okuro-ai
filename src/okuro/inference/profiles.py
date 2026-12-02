# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Measured model profiles (target design R3, slotline step 3a) — ONE
#          store of what a model really needs, keyed by model x runtime x job
#          shape (the SUBJECT) x placement (card or split), one row per device
#          (gpuN = VRAM on that card, host = host RAM), plus one row per COMPLETED
#          run (profile_runs). Owner option A (phase 2, 2026-11-18, D2 "book
#          what the model actually uses"): the booking is the 90th percentile
#          of the subject's last 10 completed runs + margin — with fewer than
#          10 runs their MEDIAN (owner D4, 2026-11-22) — never its
#          all-time high-water; an unreadable job shape ('?') books its job's
#          last 10 runs on that card, any shape. ONE sizing rule for every
#          caller: that measurement beats any estimate; estimates (fit dry
#          run, samples learned before profiles, the caller's declared size, a
#          default) are flagged "estimate" and the largest of them is booked.
# index:
#   constants        MEASURED / DRYRUN / HOST / VRAM_MARGIN_GB / RECENT_RUNS / PERCENTILE
#   def device_of / placement_of / margin_gb / percentile (p90 from 10 values, median
#                    under 10) / stat_of (its name for a booking's words)
#   class Plan       (gb, basis, source) — what to book and why
#   class ProfileStore (row / rows / observe (one run's high-water; final = it COMPLETED:
#                       one profile_runs row, else raise-only, also of the estimate:
#                       OBSERVED) / recent (p90 of the last 10 runs, of a subject or
#                       of its job) / seed (a dry run) / forget) — tables
#                       model_profiles + profile_runs
#   def store_for    (one store per ledger path)
#   def legacy_peak  (vram_peaks / ram_peaks samples from before profiles, p90 of the
#                     latest 10: an ESTIMATE)
#   shapes (decision C): split_shape / shape_size / no_larger / shape_bound (a never-measured
#                    shape no larger than a measured one of its job: that peak)
#   def booking      (THE precedence: completed runs (own, or the job's for a '?' shape) >
#                     a measured row without runs yet > max(estimates) > default; K7: a
#                     learned size above the card / RAM budget books it — _capped)
# AGENT_HEADER_END -->
"""Measured model profiles.

Why (p0 S3-01, S3-17, S4-06, S1-10, S1-13, S2-19, S3-09, S1-09): okuro booked
formulas and tables — the STT table (4.5 GB, held 14.5), ComfyUI's model file
x 1.2 (cosmos 10.1, held 15.6), a typed size over the learned one, a p95 of one
sample, peaks pooled across cards, fixed 8 / 48 / 16 GB defaults. Every one of
them was off by up to 3x, and each caller had its OWN precedence.

The rule now (research rules 3 and 4; llama.cpp router ``on_ready``, Ollama's
measured buffers): book a MEASUREMENT. Every COMPLETED clean run of a subject
leaves its high-water on each device (``profile_runs``); the booking is the
90th percentile (nearest rank: a value a run really reached) of the last
:data:`RECENT_RUNS` of them plus :data:`VRAM_MARGIN_GB` (llama.cpp's fit
target, 1024 MiB) per card, or the host-RAM margin (owner option A,
2026-11-18). One outlier among 10 runs drops out (the TTS booked 30.9 GB from
1 of 41 samples); with fewer than 10 runs it is their MEDIAN — the upper one
of an even count, still a value a run reached (owner D4, 2026-11-22: 14 live
profiles booked 1-13 GB above their median while the highest run ruled). A run
still going, cancelled or crashed never counts: admission already counts a
running holder at max(booked, measured use). A clean run is one whose holder
is known, linked, not split, and — on a runtime — the only open work (the GPU
owner's sampler, gpu_service). A profile row is still each subject's
high-water (``n`` = completed runs); a MEASURED row with no run recorded yet
(measured before ``profile_runs`` existed) books its peak until its next
completed run.

A job whose shape okuro cannot read (``@?x?``, review C2) is never a profile
of its own — runs of different real sizes share that key. It books the p90
of its JOB's last runs on that card, any shape (owner option A), never the
card's reach.

Before a subject is measured its booking is an ESTIMATE and says so: the
largest of a llama.cpp fit dry run, the samples learned before profiles existed
(``vram_peaks`` / ``ram_peaks``: pooled across works and processes — p0 S1-12 —
so only an estimate), and the caller's declared size; else a default. The first
measured run REPLACES the estimate (it is never max'ed with it).
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from okuro.inference.ledger_con import ClosingConnection

log = logging.getLogger("okuro.inference.profiles")

TABLE = "model_profiles"
MEASURED, DRYRUN = "measured", "dryrun"
#: An ESTIMATE row raised by samples of runs that did not complete (step 3a
#: review B1): raise-only, never a measurement — a completed run replaces it.
OBSERVED = "observed"
#: The host-RAM device of a profile row (VRAM rows are ``gpu<N>``).
HOST = "host"
#: Booked above a measured VRAM peak, per card: llama.cpp's --fit-target
#: (1024 MiB, common.h:509) — Ollama #14751 OOMed at 21.4 of 21.5 GiB.
VRAM_MARGIN_GB = 1.0
#: a runtime job never run on THIS card but run on another (owner 2026-11-21,
#: option B: the whole card only for a model that never ran anywhere): its p90
#: there plus this share of it (at least VRAM_MARGIN_GB) — a smaller card
#: offloads more, so its runs read low (chroma1-hd: gpu1 20.25, gpu0 22.15 GB)
OTHER_CARD_MARGIN_FRACTION = 0.15
#: Host RAM is booked at its peak + max(GB, fraction x peak) (gpu_peaks' rule).
RAM_MARGIN_GB = 1.0
RAM_MARGIN_FRACTION = 0.10
#: One row per COMPLETED run and device (owner option A): what a booking reads.
RUNS = "profile_runs"
#: A booking looks back on this many completed runs (owner option A) ...
RECENT_RUNS = 10
#: ... and books this percentile of them (nearest rank).
PERCENTILE = 0.90
#: Samples from before profiles a legacy estimate looks back on (per device).
LEGACY_SAMPLES = RECENT_RUNS
#: Below this a measurement is "nothing loaded" — never a peak.
MIN_PEAK_GB = 0.5
#: A raise must beat the stored peak by this much to be written (no churn).
_EPS_GB = 0.05

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    subject   TEXT NOT NULL,
    placement TEXT NOT NULL,
    device    TEXT NOT NULL,
    peak_gb   REAL NOT NULL,
    n         INTEGER NOT NULL DEFAULT 0,
    source    TEXT NOT NULL,
    first_at  REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (subject, placement, device)
);
CREATE TABLE IF NOT EXISTS {RUNS} (
    subject   TEXT NOT NULL,
    job       TEXT NOT NULL,
    placement TEXT NOT NULL,
    device    TEXT NOT NULL,
    gb        REAL NOT NULL,
    at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_{RUNS}_subject ON {RUNS}(subject, placement, device, at);
CREATE INDEX IF NOT EXISTS idx_{RUNS}_job ON {RUNS}(job, placement, device, at);
"""


def device_of(gpu) -> str:
    """The VRAM device name of card ``gpu`` (``gpu0``)."""
    return f"gpu{int(gpu)}"


def placement_of(gpus: Iterable[int], *, n_cpu_moe: Optional[int] = None,
                 n_gpu_layers: Optional[int] = None) -> str:
    """The placement part of a profile key: the card(s) (``0``, ``0+1``)
    plus what moves weights off them (``/moe12`` experts in host RAM,
    ``/ngl30`` layers on the GPU) — a --n-cpu-moe placement holds tens of GB
    of host RAM the all-GPU one does not (p0 S1-34)."""
    out = "+".join(str(int(g)) for g in sorted({int(g) for g in gpus}))
    if n_cpu_moe:
        out += f"/moe{int(n_cpu_moe)}"
    if n_gpu_layers is not None and int(n_gpu_layers) < 999:
        out += f"/ngl{int(n_gpu_layers)}"
    return out


def margin_gb(device: str, peak_gb: float) -> float:
    if device == HOST:
        return max(RAM_MARGIN_GB, RAM_MARGIN_FRACTION * float(peak_gb))
    return VRAM_MARGIN_GB


def percentile(values: Iterable[float], q: float = PERCENTILE) -> float:
    """The ``q`` percentile of ``values`` by nearest rank once there are
    :data:`RECENT_RUNS` of them (10 runs: the 9th highest, so one outlier
    drops out); with fewer, their MEDIAN (owner D4, 2026-11-22) — the upper
    one of an even count. Always a value a run really reached."""
    s = sorted(float(v) for v in values)
    if len(s) < RECENT_RUNS:
        return s[len(s) // 2]
    return s[max(0, math.ceil(q * len(s)) - 1)]


def stat_of(n: int) -> str:
    """What :func:`percentile` took of ``n`` values — for a booking's words."""
    return f"p{round(PERCENTILE * 100)}" if int(n) >= RECENT_RUNS else "median"


@dataclass(frozen=True)
class Plan:
    """What to book on one device and why. ``source``: measured | estimate |
    default | none."""
    gb: float
    basis: str
    source: str

    @property
    def measured(self) -> bool:
        return self.source == MEASURED


class ProfileStore:
    """The ``model_profiles`` table in the broker's ledger (created on first
    use, expand-only)."""

    def __init__(self, db_path=None, *, clock: Optional[Callable[[], float]] = None):
        if db_path is None:
            from okuro.inference.broker import _default_db_path

            db_path = _default_db_path()
        self.db_path = Path(db_path)
        self._clock = clock or time.time
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        return con

    def row(self, subject: str, placement: Optional[str], device: str) -> Optional[dict]:
        """The profile row of one device. ``placement`` None = the highest of
        the subject's placements (a reader that does not know where it runs
        books the most any placement needed)."""
        q = (f"SELECT subject, placement, device, peak_gb, n, source, updated_at FROM {TABLE} "
             "WHERE subject=? AND device=?")
        args: tuple = (str(subject), str(device))
        if placement is not None:
            q += " AND placement=?"
            args += (str(placement),)
        q += " ORDER BY (source=?) DESC, peak_gb DESC LIMIT 1"
        args += (MEASURED,)
        try:
            with self._connect() as con:
                r = con.execute(q, args).fetchone()
        except sqlite3.Error:
            log.debug("profile of %s unreadable", subject, exc_info=True)
            return None
        return dict(r) if r else None

    def rows(self, subject: Optional[str] = None) -> list[dict]:
        q = f"SELECT * FROM {TABLE}"
        args: tuple = ()
        if subject is not None:
            q += " WHERE subject=?"
            args = (str(subject),)
        with self._connect() as con:
            return [dict(r) for r in con.execute(q + " ORDER BY subject, placement, device", args)]

    def observe(self, subject: str, placement: str, device: str, gb: float, *,
                final: bool = False) -> Optional[str]:
        """The high-water mark ONE run reached so far on ``device``.

        A measured row is RAISED at once when the run beats it (``raised``)
        and counts the run at its end (``final``). A row that is only an
        estimate (a dry run, an earlier partial run), or none, becomes
        MEASURED when the run ENDS — replaced, not max'ed (``learned``): a
        sample taken while the model still loads is never a profile.
        ``final`` means the run COMPLETED cleanly (step 3a review B1): a run
        that was cancelled, failed, crashed mid-load or began before the
        sampler is observed with ``final=False`` at its end. Every
        ``final=False`` sample is RAISE-ONLY — it raises a measured row, or
        the subject's ESTIMATE (an :data:`OBSERVED` row, ``estimate``), and
        never sets or lowers anything. A completed run (``final``) is also
        ONE row of :data:`RUNS` — what a booking reads (owner option A: the
        p90 of the last 10); a '?' shape's run is a run of its JOB there.
        Returns what changed in the profile row, or None."""
        gb = float(gb or 0.0)
        if not subject or gb < MIN_PEAK_GB:
            return None
        completed = bool(final)
        if final and "?" in split_shape(subject)[1]:
            # a shape with a dimension okuro could not read (review C2) is never a
            # measurement: runs of different real sizes share that key — raise-only
            final = False
        now = self._clock()
        key = (str(subject), str(placement), str(device))
        with self._lock, self._connect() as con:
            if completed:
                con.execute(f"INSERT INTO {RUNS} (subject, job, placement, device, gb, at) "
                            "VALUES (?,?,?,?,?,?)",
                            (key[0], split_shape(subject)[0], key[1], key[2], round(gb, 3), now))
            r = con.execute(f"SELECT peak_gb, n, source FROM {TABLE} WHERE subject=? AND "
                            "placement=? AND device=?", key).fetchone()
            if r is not None and r["source"] == MEASURED:
                peak, n = float(r["peak_gb"]), int(r["n"] or 0)
                if gb > peak + _EPS_GB:
                    con.execute(f"UPDATE {TABLE} SET peak_gb=?, n=?, updated_at=? WHERE subject=? "
                                "AND placement=? AND device=?",
                                (round(gb, 3), n + (1 if final else 0), now, *key))
                    log.info("profile %s @%s %s raised %.2f -> %.2f GB", *key, peak, gb)
                    return "raised"
                if final:
                    con.execute(f"UPDATE {TABLE} SET n=?, updated_at=? WHERE subject=? AND "
                                "placement=? AND device=?", (n + 1, now, *key))
                return None
            if not final:
                # not measured yet: the run's end decides the measurement; a
                # sample above the estimate raises the ESTIMATE (raise-only)
                if r is not None and gb <= float(r["peak_gb"]) + _EPS_GB:
                    return None
                con.execute(f"INSERT INTO {TABLE} (subject, placement, device, peak_gb, n, source, "
                            "first_at, updated_at) VALUES (?,?,?,?,0,?,?,?) "
                            "ON CONFLICT(subject, placement, device) DO UPDATE SET "
                            "peak_gb=MAX(peak_gb, excluded.peak_gb), source=excluded.source, "
                            "updated_at=excluded.updated_at",
                            (*key, round(gb, 3), OBSERVED, now, now))
                return "estimate"
            con.execute(f"INSERT INTO {TABLE} (subject, placement, device, peak_gb, n, source, "
                        "first_at, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(subject, placement, device) DO UPDATE SET "
                        "peak_gb=excluded.peak_gb, n=excluded.n, source=excluded.source, "
                        "updated_at=excluded.updated_at",
                        (*key, round(gb, 3), 1 if final else 0, MEASURED, now, now))
            log.info("profile %s @%s %s measured at %.2f GB%s", *key, gb,
                     "" if r is None else f" (was the {r['source']} {float(r['peak_gb']):.2f} GB)")
            return "learned"

    def seed(self, subject: str, placement: str, device: str, gb: float, *,
             source: str = DRYRUN) -> bool:
        """Store an estimate (a fit dry run) where nothing is measured yet."""
        if not subject or float(gb or 0) <= 0:
            return False
        now = self._clock()
        key = (str(subject), str(placement), str(device))
        with self._lock, self._connect() as con:
            r = con.execute(f"SELECT source FROM {TABLE} WHERE subject=? AND placement=? AND "
                            "device=?", key).fetchone()
            if r is not None and r["source"] == MEASURED:
                return False
            # an estimate never lowers another (a partial run's OBSERVED peak
            # stays when the dry run says less)
            con.execute(f"INSERT INTO {TABLE} (subject, placement, device, peak_gb, n, source, "
                        "first_at, updated_at) VALUES (?,?,?,?,0,?,?,?) "
                        "ON CONFLICT(subject, placement, device) DO UPDATE SET "
                        "source=CASE WHEN excluded.peak_gb >= peak_gb THEN excluded.source "
                        "ELSE source END, peak_gb=MAX(peak_gb, excluded.peak_gb), "
                        "updated_at=excluded.updated_at",
                        (*key, round(float(gb), 3), str(source), now, now))
        return True

    def forget(self, subject: str) -> int:
        """Drop ``subject``'s profile rows and its recorded runs (a booking
        falls back to its estimate). Returns the profile rows dropped."""
        with self._lock, self._connect() as con:
            con.execute(f"DELETE FROM {RUNS} WHERE subject=?", (str(subject),))
            return con.execute(f"DELETE FROM {TABLE} WHERE subject=?", (str(subject),)).rowcount

    def recent(self, key: str, placement: Optional[str], device: str, *,
               of_job: bool = False) -> Optional[tuple[float, int]]:
        """``(p90 GB, runs)`` over the last :data:`RECENT_RUNS` completed runs
        of subject ``key`` — or, ``of_job``, of every subject of job ``key``
        (any shape) — on ``placement`` and ``device``; None without a run.
        ``placement`` None = the highest of its placements (as :meth:`row`)."""
        col = "job" if of_job else "subject"
        try:
            with self._connect() as con:
                if placement is None:
                    places = [r[0] for r in con.execute(
                        f"SELECT DISTINCT placement FROM {RUNS} WHERE {col}=? AND device=?",
                        (str(key), str(device)))]
                else:
                    places = [str(placement)]
                best: Optional[tuple[float, int]] = None
                for place in places:
                    gbs = [float(r[0]) for r in con.execute(
                        f"SELECT gb FROM {RUNS} WHERE {col}=? AND placement=? AND device=? "
                        "ORDER BY at DESC, rowid DESC LIMIT ?",
                        (str(key), place, str(device), RECENT_RUNS))]
                    if gbs and (best is None or percentile(gbs) > best[0]):
                        best = (percentile(gbs), len(gbs))
        except sqlite3.Error:
            log.debug("runs of %s unreadable", key, exc_info=True)
            return None
        return best

    def other_cards(self, subject: str, device: str) -> Optional[tuple[float, int, str]]:
        """``(p90 GB, runs, card)`` of the SAME runtime job (the part after
        ``#``, its shape included) on another card, by any runtime there —
        the card whose p90 is highest; None for a subject that is no runtime
        job or a job with no completed run on another card."""
        head, sep, job = str(subject).partition("#")
        if not sep or not job or str(device) == HOST:
            return None
        tail = "#" + job
        try:
            with self._connect() as con:
                devices = [r[0] for r in con.execute(
                    f"SELECT DISTINCT device FROM {RUNS} WHERE substr(subject, -?) = ? "
                    "AND device NOT IN (?, ?)", (len(tail), tail, str(device), HOST))]
                best: Optional[tuple[float, int, str]] = None
                for dev in devices:
                    gbs = [float(r[0]) for r in con.execute(
                        f"SELECT gb FROM {RUNS} WHERE substr(subject, -?) = ? AND device=? "
                        "ORDER BY at DESC, rowid DESC LIMIT ?",
                        (len(tail), tail, str(dev), RECENT_RUNS))]
                    if gbs and (best is None or percentile(gbs) > best[0]):
                        best = (percentile(gbs), len(gbs), str(dev))
        except sqlite3.Error:
            log.debug("runs of %s on other cards unreadable", subject, exc_info=True)
            return None
        return best

    def measured_shapes(self, base: str, placement: str, device: str) -> list[dict]:
        """The MEASURED rows of every shape of job ``base`` (``<subject>@<shape>``)
        on one placement and device."""
        try:
            with self._connect() as con:
                rows = con.execute(f"SELECT subject, peak_gb FROM {TABLE} WHERE subject LIKE ? "
                                   "AND placement=? AND device=? AND source=?",
                                   (str(base) + "@%", str(placement), str(device),
                                    MEASURED)).fetchall()
        except sqlite3.Error:
            return []
        return [dict(r) for r in rows if str(r["subject"]).startswith(str(base) + "@")]


# ---- shapes (step 3a decision C) ---------------------------------------------
#: comfy.job_shape: ``<w>x<h>[x<frames>f][x<batch>b][+img|+vid]``
_SHAPE_RE = re.compile(r"^(\d+)x(\d+)(?:x(\d+)f)?(?:x(\d+)b)?(?:\+(img|vid))?$")


def split_shape(subject: str) -> tuple[str, str]:
    """``(job without its shape, shape)`` of a job subject
    (``runtime:x#comfy:y@1024x1024`` -> ``(runtime:x#comfy:y, 1024x1024)``);
    a subject with no shape: ``(subject, "")``."""
    head, sep, rest = str(subject).partition("#")
    if not sep or "@" not in rest:
        return str(subject), ""
    job, _, shape = rest.rpartition("@")
    return f"{head}#{job}", shape


def shape_size(shape: str) -> Optional[tuple[int, int, int, str]]:
    """``(pixels, frames, batch, source)`` of a shape, or None when it
    cannot be compared (no shape, an unknown resolution)."""
    m = _SHAPE_RE.match(str(shape or ""))
    if not m:
        return None
    pixels = int(m.group(1)) * int(m.group(2))
    if pixels <= 0:
        return None
    return pixels, int(m.group(3) or 1), int(m.group(4) or 1), m.group(5) or ""


def no_larger(a: tuple, b: tuple) -> bool:
    """Shape ``a`` is PROVABLY no larger than ``b``: the same source (text,
    picture, clip) and no more pixels, frames or batch."""
    return a[3] == b[3] and a[0] <= b[0] and a[1] <= b[1] and a[2] <= b[2]


def shape_bound(store: Optional["ProfileStore"], subject: str, placement: str,
                device: str) -> Optional[tuple[float, str]]:
    """Decision C (team-lead 2026-11-17): ``(peak GB, measured subject)`` —
    the smallest MEASURED peak among the shapes of the same job that are
    provably no smaller than ``subject``'s shape (:func:`no_larger`), on the
    same placement and device. None when the shape is not comparable or no
    measured shape bounds it: a larger or new shape is never estimated from
    a smaller one (p0 S4-06: a longer clip under-booked by a shorter one)."""
    if store is None:
        return None
    base, shape = split_shape(subject)
    size = shape_size(shape)
    if size is None:
        return None
    best: Optional[tuple[float, str]] = None
    for r in store.measured_shapes(base, placement, device):
        other = shape_size(split_shape(r["subject"])[1])
        if other is None or not no_larger(size, other):
            continue
        if best is None or float(r["peak_gb"]) < best[0]:
            best = (float(r["peak_gb"]), str(r["subject"]))
    return best


_STORES: dict[str, ProfileStore] = {}
_STORES_LOCK = threading.Lock()


def store_for(db_path) -> Optional[ProfileStore]:
    """The profile store of the ledger at ``db_path`` (one per path), or None
    when it cannot be opened (a booking then falls back to its estimate)."""
    key = str(Path(db_path))
    with _STORES_LOCK:
        got = _STORES.get(key)
        if got is not None and got.db_path.exists():
            return got
        try:
            got = ProfileStore(db_path)
        except (sqlite3.Error, OSError):
            log.debug("profile store at %s unavailable", db_path, exc_info=True)
            return None
        _STORES[key] = got
        return got


def legacy_peak(db_path, subject: str, device: str) -> Optional[tuple[float, int]]:
    """``(p90 GB, samples)`` learned for ``subject`` on ``device`` BEFORE
    profiles existed (``vram_peaks`` on that card; ``ram_peaks`` counted
    inside the runtime budget, resident basis), over the latest
    :data:`LEGACY_SAMPLES` — or None. Never their maximum (owner option A:
    qwen2.5-7b's max 36.96 GB against a p90 of 7.12). Those samples were
    taken with several works open and whole processes attributed to one lease
    (p0 S1-12): an estimate, never a measurement."""
    try:
        con = sqlite3.connect(str(db_path), timeout=10)
    except sqlite3.Error:
        return None
    try:
        if device == HOST:
            rows = con.execute("SELECT peak_gb FROM ram_peaks WHERE model_id=? AND in_budget=1 "
                               "AND basis='resident' ORDER BY last_at DESC LIMIT ?",
                               (str(subject), LEGACY_SAMPLES)).fetchall()
        else:
            rows = con.execute("SELECT peak_gb FROM vram_peaks WHERE model_id=? AND gpu=? "
                               "ORDER BY last_at DESC LIMIT ?",
                               (str(subject), int(str(device)[3:]), LEGACY_SAMPLES)).fetchall()
    except (sqlite3.Error, ValueError):
        return None
    finally:
        con.close()
    if not rows:
        return None
    return percentile(float(r[0]) for r in rows), len(rows)


def _capped(plan: Plan, device: str, cap_gb: Optional[float], declared: float) -> Plan:
    """K7 in the ONE sizing rule: a size LEARNED by running (a measured
    profile, samples from before profiles, a dry run) or a default above
    ``cap_gb`` (a card's bookable VRAM, the runtimes' host-RAM budget) books
    the cap — the model ran at that limit, so it waits for the whole card /
    budget and is never refused. Only a size the CALLER declared above the
    cap stays above it (admission refuses it at once: it can never fit)."""
    if cap_gb is None or float(cap_gb) <= 0 or plan.gb <= float(cap_gb) + 1e-9:
        return plan
    cap = round(float(cap_gb), 2)
    gb = cap if plan.source == MEASURED else max(cap, round(float(declared or 0.0), 2))
    if gb >= plan.gb - 1e-9:
        return plan                        # the caller's own size: above the cap, as declared
    what = "the host-RAM budget" if device == HOST else f"{device}'s bookable VRAM"
    return Plan(gb, f"{plan.basis}; capped at {what} {cap:.1f} GB", plan.source)


def booking(store: Optional[ProfileStore], subject: str, placement: Optional[str], device: str, *,
            estimate: Optional[float] = None, estimate_basis: str = "declared",
            default: Optional[float] = None, legacy: Iterable[str] = (),
            db_path=None, cap_gb: Optional[float] = None) -> Plan:
    """THE sizing rule (R3, owner option A) — what ``subject`` books on ``device``:

    1. its COMPLETED runs there: the p90 of the last 10 (under 10 runs: their
       median, owner D4) + margin (a typed or
       declared size never beats it — p0 S1-10). A job shape okuro cannot
       read (``?``): its JOB's last 10 runs there, any shape — never the
       card's reach;
    2. else a MEASURED profile row with no run recorded yet (measured before
       runs were): its peak + margin, until its next completed run;
    2b. else, for a runtime job (``<runtime>#<job>``), the same job's runs on
       ANOTHER card: their p90 + :data:`OTHER_CARD_MARGIN_FRACTION` of it (at
       least the margin) — owner 2026-11-21 option B: only a model that never
       ran anywhere falls through to the estimate (a ComfyUI's: its card's reach);
    3. else the largest ESTIMATE: a fit dry run + margin, the samples learned
       before profiles (``subject`` or one of its ``legacy`` names, p90 of
       the latest 10) + margin, the caller's ``estimate``;
    4. else ``default`` (8 / 48 / 16 GB host RAM), flagged as an estimate;
    5. else nothing (0 GB, ``none``).

    ``cap_gb`` (K7): what the device can ever give — a learned size above it
    books it (:func:`_capped`); only the caller's own ``estimate`` above it
    stays above (never fits)."""
    declared = float(estimate) if estimate is not None and float(estimate) > 0 else 0.0
    return _capped(_booking(store, subject, placement, device, estimate=estimate,
                            estimate_basis=estimate_basis, default=default, legacy=legacy,
                            db_path=db_path), device, cap_gb, declared)


def _booking(store: Optional[ProfileStore], subject: str, placement: Optional[str], device: str, *,
             estimate: Optional[float], estimate_basis: str, default: Optional[float],
             legacy: Iterable[str], db_path) -> Plan:
    where = device if device == HOST else f"{device}"
    if store is not None and subject:
        job, shape = split_shape(subject)
        unreadable = "?" in shape
        got = store.recent(job if unreadable else subject, placement, device, of_job=unreadable)
        if got is not None:
            p90, n = got
            whose = f"its job's (any shape: {shape} is unreadable)" if unreadable else "its"
            return Plan(round(p90 + margin_gb(device, p90), 2),
                        f"{stat_of(n)} {p90:.2f} GB of {whose} last {n} completed run(s) on {where} "
                        f"+ {margin_gb(device, p90):.1f} GB", MEASURED)
    r = store.row(subject, placement, device) if store is not None and subject else None
    if r is not None and r["source"] == MEASURED:
        peak = float(r["peak_gb"])
        return Plan(round(peak + margin_gb(device, peak), 2),
                    f"measured peak {peak:.2f} GB on {where} over {int(r['n'] or 0)} run(s), "
                    f"no run recorded since + {margin_gb(device, peak):.1f} GB", MEASURED)
    if store is not None and subject and "#" in str(subject) and device != HOST:
        got = store.other_cards(subject, device)
        if got is not None:
            p90, n, other = got
            m = max(margin_gb(device, p90), OTHER_CARD_MARGIN_FRACTION * p90)
            return Plan(round(p90 + m, 2),
                        f"not run on {where} yet — {stat_of(n)} {p90:.2f} GB of the same job's last {n} "
                        f"completed run(s) on {other} + {m:.1f} GB", MEASURED)
    ests: list[tuple[float, str]] = []
    if r is not None:
        peak = float(r["peak_gb"])
        ests.append((round(peak + margin_gb(device, peak), 2),
                     f"{r['source']} {peak:.2f} GB + {margin_gb(device, peak):.1f} GB"))
    path = db_path if db_path is not None else (store.db_path if store is not None else None)
    # VRAM samples from before profiles carry a card, never a placement: an
    # estimate for that card alone, never for a split / offload share of it.
    # Host-RAM samples are the WHOLE holder process's resident RAM, whatever
    # its placement — an estimate for every placement (a split llama-server
    # holds all of its host RAM; without them it fell to the 16 GB default:
    # text.qwen3-coder-next on 0+1 holds 45.2 GB, 2026-11-17 09:32).
    plain = device == HOST or placement is None or str(placement).isdigit()
    if path is not None and plain:
        for name in [subject, *legacy]:
            got = legacy_peak(path, name, device) if name else None
            if got:
                peak, n = got
                ests.append((round(peak + margin_gb(device, peak), 2),
                             f"learned before profiles {peak:.2f} GB ({stat_of(n)} of the latest {n} "
                             f"sample(s)) + {margin_gb(device, peak):.1f} GB"))
                break
    if estimate is not None and float(estimate) > 0:
        ests.append((round(float(estimate), 2), f"{estimate_basis} {float(estimate):.1f} GB"))
    if ests:
        gb, why = max(ests, key=lambda e: e[0])
        return Plan(gb, f"estimate: {why} — not measured on {where} yet", "estimate")
    if default is not None:
        return Plan(round(float(default), 2),
                    f"estimate: default {float(default):g} GB — nothing measured on {where} yet",
                    "default")
    return Plan(0.0, f"estimate: nothing measured or declared on {where}", "none")


__all__ = ["DRYRUN", "HOST", "LEGACY_SAMPLES", "MEASURED", "OBSERVED", "PERCENTILE", "Plan",
           "OTHER_CARD_MARGIN_FRACTION", "ProfileStore", "RAM_MARGIN_FRACTION", "RAM_MARGIN_GB", "RECENT_RUNS", "RUNS", "TABLE",
           "VRAM_MARGIN_GB", "booking", "device_of", "legacy_peak", "margin_gb", "no_larger",
           "percentile", "placement_of", "shape_bound", "shape_size", "split_shape", "stat_of",
           "store_for"]
