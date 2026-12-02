# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The slotline invariants as PURE checks (WP P1, plan v3 §4 + v2 §5):
#          one machine state in, findings out — no I/O, no clock, no import of
#          the broker's admission or of anything that writes. The guard
#          (gpu_guard) gathers the state; this module decides what breaks.
#          Each check names its sources, so an unreadable source holds a
#          condition open instead of clearing it (unknown is not false).
# index:
#   constants / CHECK_SOURCES               (which inputs each check needs)
#   dataclasses Card · Proc · LeaseRow · Hold · UnitRam · Prompt · Owner ·
#               HolderGroup · State · Finding · Record
#   def load_tolerances                     (guard.toml → Tolerances)
#   per-card arithmetic: card_terms         (booked, desktop, foreign, unavailable, unbooked)
#   checks: g0 · g1 · g2 · g3 · g4 · g5 · g6 · g7 · g8 · evaluate
#   events: classify_event                  (gpu_events rows → B-STOP/B-EXPIRE/B-REFUSE)
#   logs:   journal_line · match_oom · classify_log (B-OOM, suspects, oomd → G5)
#   class Tracker                           (persistence: conditions → breaches / corrections)
#   replay: booking_at · ledger_at          (the ledger at a past instant)
# AGENT_HEADER_END -->
"""The slotline invariants as pure checks.

Units: every VRAM figure is GiB (the ledger's ``vram_gb`` is MiB/1024, the
same unit NVML's MiB give). ``usable`` = NVML memory v2 ``total - reserved``
= ``used + free`` (memory 9733753c: gpu1 23.894 - 0.470 = 23.424 GiB =
PyTorch's "23.42 GiB total capacity").

The frozen spec this implements (plan v2 §5.1/§5.2, tightened by v3 §4.1/§4.2
and the v3.1 delta). Its version is ``[spec] version`` in guard.toml, stamped
on every record: a soak grades against ONE version.

=======  ======================================================  ==============
check    predicate                                               breach when
=======  ======================================================  ==============
G0a      NVML used − Σ booked − foreign − unavailable > 0.5      > 60 s
G0b      used > usable − 0.25 AND (Σ booked + unavailable >      2 samples
         usable OR an OOM/suspect ±10 s on that card)
G1       Σ booked + unavailable > usable                         > 60 s (shorter: correction KPI)
G2       used(holder group) > booked(holder group) + 0.5         > 60 s
G3       an okuro process > 0.5 GiB with no active lease linked  > 60 s
G4       unit resident > booked RAM + max(1 GiB, 10 %)           > 60 s; oom_kill Δ immediate
G5       slice oom_kill Δ, or systemd-oomd killed an okuro unit  immediate
G6       owner snapshot age > 30 s (GET /v1/gpu/status)          immediate
G6-stall that GET timed out (2 s): stall evidence               immediate
G6-down  the owner refused / is not running                      > 120 s
G7       okuro work whose owner ended (every Make store)         > 20 s
KPIs     G7-unidentified (until C1 + C3) · G7-owner-tools ·      > 20 s
         G7-untagged (before C3) · B-OOM ui-alone-oom
         K-HELD-UNUSED: a gpu_events ``held_unused`` row (a lease   per event
         booked ≥ 4 GB / 30 % above its holder's use, idle 15 min)
         K-CACHE: a SERIAL group (ComfyUI), ready, no open job,     > 60 s
         using more than it books — evictable cache (R4); G0a
         leaves it out of the card's unbooked bytes
         K-FENCE: a gpu_events ``fence_would_hit`` row (R9 measure  per event
         mode: a runtime's memory.current above the fence enforce
         would have set; detail ``kill`` = its resident set too)
G8       hold open on a non-active lease · EVICTING > 120 s ·    as stated
         LOADING > 900 s · active past TTL > 60 s
=======  ======================================================  ==============

``unavailable = max(policy reserve, desktop used)`` until OD19 is live; then
``desktop + margin``. Before OD19 a G1 over the old cap but under the
measured cap (``usable − desktop − margin``) is tagged ``cap-policy``:
reported, not a breach (v3 §4.1).

"unknown is not 0": a per-process reading the driver could not give
(``used_gib`` None) is never summed as zero. On a card with unknown
foreign/desktop rows, the bytes no known row explains are given to them
(the bound that can only HIDE an unbooked byte, never invent one).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional

#: severities a record carries
BREACH, TAG, KPI = "breach", "tag", "kpi"
#: G0 process classes (attribution-free: unit, app scope, engine registry — no lease link)
OKURO, DESKTOP, FOREIGN = "okuro", "desktop", "foreign"

#: The inputs each check needs. A sample where one of them could not be read
#: holds that check's open conditions (neither confirmed nor cleared).
CHECK_SOURCES = {
    "G0a": {"cards", "procs", "ledger"}, "G0b": {"cards", "procs", "ledger"},
    "G1": {"cards", "ledger"}, "G2": {"cards", "procs", "ledger"},
    "G3": {"procs", "ledger"}, "G4": {"units", "ledger"}, "G4-oom": {"units"},
    "G5": {"units"}, "G5-overbooked": {"ledger"}, "G6": {"owner"}, "G6-stall": {"owner"},
    "G6-down": {"owner"}, "G6-crashloop": {"owner"}, "G6-hold": {"owner"},
    "G7-owner-unknown": {"queues"},
    "G2-hold": {"cards", "procs", "ledger"},
    "G7": {"queues"}, "G7-unidentified": {"queues"}, "G7-owner-tools": {"queues"},
    "G7-untagged": {"queues"}, "G2-unknown": {"cards", "procs", "ledger"},
    "G3-unknown": {"procs", "ledger"},
    "G8-hold": {"ledger"}, "G8-legacy": {"ledger"}, "G8-evicting": {"ledger"},
    "G8-loading": {"ledger"}, "G8-ttl": {"ledger"},
}


#: Every source a sample must read for the run to count it (RP1-01): a check
#: whose source is missing cannot breach, so missing coverage must make the
#: run INVALID, never quietly clean.
REQUIRED_SOURCES = frozenset({"cards", "procs", "ledger", "units", "owner", "queues", "journal",
                              "stores"})

#: The door → guard contract (RP1-12r). ComfyUI keeps a prompt's
#: ``extra_data``; the door (C3) MUST tag every prompt it forwards with these
#: keys, importing them from here, and the guard reads nothing else.
#: ``extra_data[DOOR_TAG] = {DOOR_CALLER: <one of CALLERS or TOKEN_PREFIX+tool>}``
WORK_KEY = "okuro_work"          # the Make job id (comfy.py, C1)
DOOR_TAG = "okuro_door"
DOOR_CALLER = "caller"
UI_KEY = "okuro_ui"              # the OD23 cookie was valid
CALLER_OKURO, CALLER_OWNER_TOOL, CALLER_UI = "okuro", "owner-tool", "ui"
TOKEN_PREFIX = "token:"          # a scoped door token (OD24 b)
CALLERS = (CALLER_OKURO, CALLER_OWNER_TOOL, CALLER_UI)


# ---- state ------------------------------------------------------------------------

@dataclass
class Card:
    gpu: int
    usable_gib: float               # NVML v2 used + free (reserved excluded)
    used_gib: float                 # NVML v2 device used
    reserve_gib: float = 0.0        # policy reserve (the display GPU's share)
    util_pct: Optional[int] = None


@dataclass
class Proc:
    gpu: int
    pid: int
    used_gib: Optional[float]       # None = the driver could not say (never 0)
    kind: str = "C"                 # C · G · C+G (nvidia-smi's type)
    cls: str = FOREIGN              # okuro · desktop · foreign (G0 class)
    unit: Optional[str] = None
    start_ticks: Optional[int] = None
    linked_lease: Optional[str] = None   # gpu_truth link (G2/G3 only; never G0)
    linked_leases: tuple = ()            # E2: every lease a split row's bytes belong to
    standing_eligible: bool = False      # an okuro*.service the owner adopts after a delay
    label: str = ""
    #: E2: False = WHO it is could not be resolved (a container docker has not
    #: named, or identify failed) and nothing else proves it okuro's — G0
    #: counts it as foreign, G3 judges it G3-unknown (never "not okuro's")
    identity_known: bool = True


@dataclass
class LeaseRow:
    lease_id: str
    gpu: int
    model_id: str
    vram_gb: float
    state: str = "active"
    created_at: float = 0.0
    heartbeat_at: float = 0.0
    ttl_s: float = 300.0
    caller: str = ""
    group_id: str = ""
    phase: str = "ready"
    ram_gb: float = 0.0
    ended_at: float = 0.0
    holder_pid: int = 0
    holder_ticks: int = 0
    #: a runtime that runs one job at a time (a ComfyUI): between its jobs it
    #: books its idle footprint and what it keeps loaded is evictable CACHE
    #: (target design R4) — K-CACHE, never G2 (step 2a)
    serial: bool = False


@dataclass
class Hold:
    lease_id: str
    job: str
    started_at: float
    lease_state: str                # the hold's lease state ('' = no such lease)
    lease_created_at: float = 0.0


@dataclass
class UnitRam:
    unit: str
    resident_gib: Optional[float]   # anon + shmem of the unit's cgroup
    booked_gib: float = 0.0         # Σ ram_gb of the active leases it holds
    oom_kill_delta: int = 0         # memory.events oom_kill since the last sample


@dataclass
class Prompt:
    runtime: str
    prompt_id: str
    gpu: Optional[int] = None
    okuro_work: Optional[str] = None
    owner_live: Optional[bool] = None   # the work's owner (Make job) waiting/running and alive
    owner_state: str = ""               # make_jobs state / 'none' / 'owner-dead'
    door_tagged: bool = False           # the door marked it (C3); untagged = pre-C3 / bypass
    ui: bool = False                    # the owner's UI cookie (OD23)
    running: bool = False
    #: who the door says posted it (C3, OD24): "okuro" · "owner-tool" (a local
    #: caller outside okuro's units) · "token:<tool>" (a scoped token) · ""
    caller: str = ""
    detail: dict = field(default_factory=dict)  # runtime-side facts for the record


@dataclass
class Owner:
    #: the owner's LAST COMPLETED truth pass (``gpu-truth.json`` ``at``, written
    #: at the end of each pass) — never recomputed on read (RP1-05)
    snapshot_at: Optional[float]
    started_at: Optional[float] = None  # okuro-gpu's current process start (epoch)
    running: bool = True
    first_snapshot_at: Optional[float] = None   # first snapshot of THIS process
    #: the GET's outcome: "ok" · "timeout" (no answer in 2 s: stall evidence) ·
    #: "down" (refused / not running)
    reach: str = "ok"
    #: okuro-gpu restarts (systemd NRestarts) since the last sample that got a
    #: snapshot from its current process (RP1-22: a crash loop)
    restarts_since_snapshot: int = 0
    #: the truth pass may be this old (3 × gpu.observe.interval_s, never under
    #: [g6] max_age_s): critic A W0-6 — a 30 s limit on a slower cadence lies
    truth_limit_s: float = 30.0
    status_at: Optional[float] = None   # GET /v1/gpu/status snapshot.at (info only)


@dataclass
class HolderGroup:
    key: str                        # holder pid@gpu (or the lease id)
    gpu: int
    used_gib: Optional[float]       # attributed; None = unknown reading or nothing linked
    booked_gib: float
    leases: tuple = ()
    unknown: bool = False           # a linked process the driver could not measure
    members: tuple = ()             # every holder key merged into this group (E2 splits)


@dataclass
class State:
    at: float
    cards: dict = field(default_factory=dict)          # gpu → Card
    procs: list = field(default_factory=list)          # [Proc]
    leases: list = field(default_factory=list)         # every state='active' row
    holds: list = field(default_factory=list)          # open job_holds
    units: list = field(default_factory=list)          # [UnitRam]
    slice_oom_kill_delta: int = 0
    owner: Optional[Owner] = None
    prompts: list = field(default_factory=list)
    groups: list = field(default_factory=list)         # [HolderGroup] (G2)
    oom_at: dict = field(default_factory=dict)         # gpu|None → [epoch] OOM/suspect lines
    legacy_before: float = 0.0                         # G8: holds of leases older = legacy
    #: sources read this sample ("cards", "procs", "ledger", "units", "owner", "queues")
    known: set = field(default_factory=set)
    #: ``gpu.standing.adopt_after_s`` — how long the owner leaves an okuro service unbooked
    standing_adopt_s: float = 60.0
    #: the runtime slice's admission line (runtime_slice.budget high_gb), None = no RAM admission
    ram_budget_gib: Optional[float] = None


@dataclass
class Finding:
    check: str
    key: str
    gpu: Optional[int] = None
    severity: str = BREACH
    persist_s: float = 0.0
    persist_samples: int = 1
    value: Optional[float] = None
    limit: Optional[float] = None
    detail: dict = field(default_factory=dict)
    #: set by data (a lease's created_at for LOADING): the condition began then
    since: Optional[float] = None
    #: an UNKNOWN reading holds the condition ``(holds, key)`` open (neither
    #: confirmed nor cleared — RP1-09); ``record=False`` = a hold only
    holds: str = ""
    record: bool = True

    @property
    def ident(self) -> tuple:
        return (self.check, self.key)


@dataclass
class Record:
    """One row for guard.db ``records``: a breach, a tag or a KPI."""
    at: float
    check: str
    key: str
    severity: str
    gpu: Optional[int] = None
    first_at: Optional[float] = None
    duration_s: Optional[float] = None
    value: Optional[float] = None
    limit: Optional[float] = None
    detail: dict = field(default_factory=dict)
    kind: str = "condition"         # condition · correction · cleared · event · log

    def as_dict(self) -> dict:
        return asdict(self)


# ---- tolerances (guard.toml) ---------------------------------------------------------

@dataclass(frozen=True)
class Tolerances:
    interval_s: float = 10.0
    g0_unbooked_gib: float = 0.5
    g0_persist_s: float = 60.0
    g0_full_margin_gib: float = 0.25
    g0_full_samples: int = 2
    oom_window_s: float = 10.0
    g1_persist_s: float = 60.0
    g1_eps_gib: float = 0.05
    od19_live: bool = False
    od19_margin_gib: float = 0.5
    g2_tol_gib: float = 0.5
    g2_persist_s: float = 60.0
    g3_min_gib: float = 0.5
    g3_persist_s: float = 60.0
    standing_slack_s: float = 30.0
    g4_tol_min_gib: float = 1.0
    g4_tol_fraction: float = 0.10
    g4_persist_s: float = 60.0
    g6_max_age_s: float = 30.0
    g6_startup_bound_s: float = 120.0
    g7_grace_s: float = 20.0
    g8_hold_samples: int = 2
    g8_evicting_s: float = 120.0
    g8_loading_s: float = 900.0
    g8_past_ttl_s: float = 60.0
    g6_down_persist_s: float = 120.0
    g6_http_timeout_s: float = 2.0
    g6_crashloop_restarts: int = 2
    incident_gap_s: float = 120.0
    g7_unidentified_breach: bool = False
    refuse_prefix: str = "timed out:"
    #: G0a: per-card bytes the driver holds that no process row shows (idle
    #: overhead), as ((gpu, GiB), …) — set from `report`'s idle p99 (RP1-31)
    g0_idle_offset: tuple = ()
    spec_version: str = "unversioned"
    b_oom: tuple = ()
    suspects: tuple = ()


def load_tolerances(data: dict) -> Tolerances:
    """``guard.toml`` (parsed) → Tolerances. Unknown keys are ignored; a missing
    key keeps the frozen default above."""
    def g(section: str, key: str, default):
        sec = data.get(section) or {}
        val = sec.get(key, default)
        return type(default)(val) if not isinstance(default, tuple) else tuple(val)

    d = Tolerances()
    return Tolerances(
        interval_s=g("sample", "interval_s", d.interval_s),
        g0_unbooked_gib=g("g0", "unbooked_gib", d.g0_unbooked_gib),
        g0_persist_s=g("g0", "persist_s", d.g0_persist_s),
        g0_full_margin_gib=g("g0", "full_margin_gib", d.g0_full_margin_gib),
        g0_full_samples=g("g0", "full_samples", d.g0_full_samples),
        oom_window_s=g("g0", "oom_window_s", d.oom_window_s),
        g1_persist_s=g("g1", "persist_s", d.g1_persist_s),
        g1_eps_gib=g("g1", "eps_gib", d.g1_eps_gib),
        od19_live=g("g1", "od19_live", d.od19_live),
        od19_margin_gib=g("g1", "od19_margin_gib", d.od19_margin_gib),
        g2_tol_gib=g("g2", "tol_gib", d.g2_tol_gib),
        g2_persist_s=g("g2", "persist_s", d.g2_persist_s),
        g3_min_gib=g("g3", "min_gib", d.g3_min_gib),
        g3_persist_s=g("g3", "persist_s", d.g3_persist_s),
        standing_slack_s=g("g3", "standing_slack_s", d.standing_slack_s),
        g4_tol_min_gib=g("g4", "tol_min_gib", d.g4_tol_min_gib),
        g4_tol_fraction=g("g4", "tol_fraction", d.g4_tol_fraction),
        g4_persist_s=g("g4", "persist_s", d.g4_persist_s),
        g6_max_age_s=g("g6", "max_age_s", d.g6_max_age_s),
        g6_startup_bound_s=g("g6", "startup_bound_s", d.g6_startup_bound_s),
        g7_grace_s=g("g7", "grace_s", d.g7_grace_s),
        g8_hold_samples=g("g8", "hold_samples", d.g8_hold_samples),
        g8_evicting_s=g("g8", "evicting_s", d.g8_evicting_s),
        g8_loading_s=g("g8", "loading_s", d.g8_loading_s),
        g8_past_ttl_s=g("g8", "past_ttl_s", d.g8_past_ttl_s),
        g6_down_persist_s=g("g6", "down_persist_s", d.g6_down_persist_s),
        g6_http_timeout_s=g("g6", "http_timeout_s", d.g6_http_timeout_s),
        g6_crashloop_restarts=g("g6", "crashloop_restarts", d.g6_crashloop_restarts),
        incident_gap_s=g("logs", "incident_gap_s", d.incident_gap_s),
        g7_unidentified_breach=g("g7", "unidentified_is_breach", d.g7_unidentified_breach),
        refuse_prefix=g("events", "refuse_prefix", d.refuse_prefix),
        spec_version=g("spec", "version", d.spec_version),
        g0_idle_offset=tuple(sorted((int(k), float(v)) for k, v in
                                    ((data.get("g0") or {}).get("idle_offset_gib") or {}).items())),
        b_oom=tuple(str(x) for x in ((data.get("logs") or {}).get("b_oom") or ())),
        suspects=tuple(str(x) for x in ((data.get("logs") or {}).get("suspects") or ())),
    )


# ---- per-card arithmetic ---------------------------------------------------------------

def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), 3)


def cache_gib(state: State) -> dict[str, float]:
    """``{group key: GiB}`` of evictable CACHE (R4, slotline step 2a): a
    holder group whose leases are all SERIAL (a ComfyUI), READY and have no
    open job hold uses more than it books — its last job's models, kept
    loaded between jobs, freed by /free or an unload for a waiter. Known
    readings only (unknown use is never cache)."""
    open_ = {h.lease_id for h in state.holds}
    by_id = {ln.lease_id: ln for ln in state.leases}
    out: dict[str, float] = {}
    for grp in state.groups:
        lns = [by_id[i] for i in grp.leases if i in by_id]
        if not lns or grp.used_gib is None or grp.unknown:
            continue
        if not all(ln.serial and ln.phase == "ready" for ln in lns):
            continue
        if any((ln.group_id or ln.lease_id) in open_ or ln.lease_id in open_ for ln in lns):
            continue
        if grp.used_gib > grp.booked_gib:
            out[grp.key] = grp.used_gib - grp.booked_gib
    return out


def card_terms(state: State, card: Card, tol: Tolerances) -> dict:
    """Every term G0/G1 read for one card — also what the samples table keeps."""
    booked = sum(float(ln.vram_gb or 0) for ln in state.leases
                 if int(ln.gpu) == card.gpu and ln.state == "active")
    rows = [p for p in state.procs if int(p.gpu) == card.gpu]
    known = [p for p in rows if p.used_gib is not None]
    unknown = [p for p in rows if p.used_gib is None]
    desktop = sum(p.used_gib for p in known if p.cls == DESKTOP)
    foreign = sum(p.used_gib for p in known if p.cls == FOREIGN)
    # unknown is not 0: what no known row explains goes to the unknown
    # non-okuro rows (it can only hide an unbooked byte, never invent one)
    unexplained = max(0.0, card.used_gib - sum(p.used_gib for p in known))
    unknown_desktop = [p for p in unknown if p.cls == DESKTOP]
    unknown_foreign = [p for p in unknown if p.cls == FOREIGN]
    if unknown_foreign:
        foreign += unexplained
    elif unknown_desktop:
        desktop += unexplained
    if tol.od19_live:
        unavailable = desktop + tol.od19_margin_gib
    else:
        unavailable = max(card.reserve_gib, desktop)
    # by NAME, not by a process link (G0 stays attribution-free): an okuro
    # service on this card with no ``standing:<unit>`` lease here yet
    standing = {ln.model_id for ln in state.leases
                if int(ln.gpu) == card.gpu and str(ln.model_id).startswith("standing:")}
    standing_pending = sum(p.used_gib for p in known
                           if p.cls == OKURO and p.standing_eligible
                           and f"standing:{p.unit}" not in standing)
    okuro = sum(p.used_gib for p in known if p.cls == OKURO)
    idle_offset = dict(tol.g0_idle_offset).get(card.gpu, 0.0)
    # identity unknown: counted as foreign above (G0 can only hide an
    # unbooked byte with it, never invent one); named here so a clean G0a
    # that rests on it is visible — G3 judges the process (G3-unknown)
    who_unknown = [p for p in rows if not p.identity_known]
    cache = cache_gib(state)
    cached = sum(gib for grp in state.groups if int(grp.gpu) == card.gpu
                 for k, gib in cache.items() if k == grp.key)
    return {
        "booked": booked, "desktop": desktop, "foreign": foreign, "okuro": okuro,
        "idle_offset": idle_offset, "unavailable": unavailable, "unknown_rows": len(unknown),
        "identity_unknown_rows": len(who_unknown),
        "identity_unknown_gib": sum(p.used_gib for p in who_unknown if p.used_gib is not None),
        # physical bytes only (RP1-08): the unused part of a policy reserve is
        # room, not a holder — subtracting it hid ~1.1 GiB of unbooked bytes
        # on gpu0. The reserve stays in G1 (``unavailable``).
        # step 2a: a serial runtime's cache between its jobs is evictable,
        # not an unbooked holder (K-CACHE)
        "cache": cached,
        "unbooked": card.used_gib - booked - foreign - desktop - idle_offset - cached,
        "measured_cap": card.usable_gib - desktop - tol.od19_margin_gib,
        "standing_pending": standing_pending,
    }


def _oom_near(state: State, gpu: int, window_s: float) -> bool:
    for key in (gpu, None):                 # None = a line no card could be named for
        for at in state.oom_at.get(key, ()):
            if abs(float(at) - state.at) <= window_s:
                return True
    return False


# ---- checks -------------------------------------------------------------------------

def g0(state: State, tol: Tolerances) -> list[Finding]:
    """Card level, attribution-free: NVML device totals vs the ledger."""
    out = []
    for card in state.cards.values():
        t = card_terms(state, card, tol)
        detail = {k: _r(v) for k, v in t.items()} | {"used": _r(card.used_gib),
                                                    "usable": _r(card.usable_gib)}
        if t["unbooked"] > tol.g0_unbooked_gib:
            persist = tol.g0_persist_s
            if t["unbooked"] - t["standing_pending"] <= tol.g0_unbooked_gib:
                # an okuro service the owner books only after adopt_after_s
                # (gpu_booking.StandingLeases): a designed delay, not a leak
                persist = max(persist, state.standing_adopt_s + tol.standing_slack_s)
                detail["standing_grace"] = True
            out.append(Finding("G0a", f"gpu{card.gpu}", card.gpu, persist_s=persist,
                               value=_r(t["unbooked"]), limit=tol.g0_unbooked_gib, detail=detail))
        if g0b_raw(state, card, t, tol):
            out.append(Finding("G0b", f"gpu{card.gpu}", card.gpu,
                               persist_samples=tol.g0_full_samples, value=_r(card.used_gib),
                               limit=_r(card.usable_gib - tol.g0_full_margin_gib),
                               detail=detail | {"oom_near": _oom_near(state, card.gpu,
                                                                      tol.oom_window_s)}))
    return out


def g0b_ledger(card: Card, terms: dict, tol: Tolerances) -> bool:
    """G0(b) WITHOUT its OOM clause: physically full AND the ledger over the
    card. A log line is graded against THIS (RP1-07): grading it against the
    full G0(b) let the line satisfy its own test."""
    full = card.used_gib > card.usable_gib - tol.g0_full_margin_gib
    return full and terms["booked"] + terms["unavailable"] > card.usable_gib


def g0b_raw(state: State, card: Card, terms: dict, tol: Tolerances) -> bool:
    """G0(b) in ONE sample (before its 2-sample persistence): the card is
    physically full AND (the ledger says it is over-full, or an OOM/suspect
    line names it within ±10 s) — v3 NB-12. Kept per sample so a log line
    can be graded against it later."""
    full = card.used_gib > card.usable_gib - tol.g0_full_margin_gib
    return full and (terms["booked"] + terms["unavailable"] > card.usable_gib
                     or _oom_near(state, card.gpu, tol.oom_window_s))


def g1(state: State, tol: Tolerances) -> list[Finding]:
    """The ledger alone: Σ booked + unavailable over the usable card."""
    out = []
    for card in state.cards.values():
        t = card_terms(state, card, tol)
        over = t["booked"] + t["unavailable"]
        if over <= card.usable_gib + tol.g1_eps_gib:
            continue
        mine = [ln for ln in state.leases if int(ln.gpu) == card.gpu]
        detail = {"booked": _r(t["booked"]), "unavailable": _r(t["unavailable"]),
                  "usable": _r(card.usable_gib), "reserve": _r(card.reserve_gib),
                  "desktop": _r(t["desktop"]),
                  # no process list this sample: the reserve stands in for the desktop
                  "desktop_unknown": "procs" not in state.known,
                  "leases": sorted(f"{ln.lease_id}:{ln.vram_gb}" for ln in mine),
                  # rows past their TTL that nobody reaped (a G8-ttl leak, not
                  # real over-booking) — RP1-19
                  "stale_leases": sorted(ln.lease_id for ln in mine
                                         if state.at - (ln.heartbeat_at + ln.ttl_s) > 0)}
        severity = BREACH
        if not tol.od19_live and t["booked"] <= t["measured_cap"] + tol.g1_eps_gib:
            severity, detail["tag"] = TAG, "cap-policy"
        out.append(Finding("G1", f"gpu{card.gpu}", card.gpu, severity=severity,
                           persist_s=tol.g1_persist_s, value=_r(over),
                           limit=_r(card.usable_gib), detail=detail))
    return out


def g2(state: State, tol: Tolerances) -> list[Finding]:
    """Per holder group (pid × card): what its linked processes hold vs its
    booking. Summed per holder, so a split of one process over several leases
    (E2) and main's "whole process to the first lease" give the same total.
    A linked process the driver could not measure → ``G2-unknown`` (a tag:
    reported, never assumed fine and never a breach); nothing linked → no
    finding (its real use is not known, which G0 covers at card level)."""
    out = []
    cache = cache_gib(state)
    for grp in state.groups:
        detail = {"leases": list(grp.leases), "booked": _r(grp.booked_gib),
                  "members": list(grp.members)}
        if grp.key in cache:
            # a ComfyUI between jobs keeps its models: evictable cache (R4), a
            # KPI — admission counts it as max(booked, used) meanwhile (R2)
            out.append(Finding("K-CACHE", grp.key, grp.gpu, severity=KPI,
                               persist_s=tol.g2_persist_s, value=_r(grp.used_gib),
                               limit=_r(grp.booked_gib), detail=detail | {"cache": True}))
            continue
        if grp.unknown:
            out.append(Finding("G2-unknown", grp.key, grp.gpu, severity=TAG,
                               persist_s=tol.g2_persist_s, detail=detail, holds="G2"))
            continue
        if grp.used_gib is None:
            # nothing linked this sample: real use unknown — hold, never clear
            out.append(Finding("G2-hold", grp.key, grp.gpu, holds="G2", record=False))
            continue
        if grp.used_gib > grp.booked_gib + tol.g2_tol_gib:
            out.append(Finding("G2", grp.key, grp.gpu, persist_s=tol.g2_persist_s,
                               value=_r(grp.used_gib), limit=_r(grp.booked_gib + tol.g2_tol_gib),
                               detail=detail))
    return out


def g3(state: State, tol: Tolerances) -> list[Finding]:
    """An okuro process holding VRAM no active lease covers (the trellis
    orphan). One the driver could not measure, or one whose identity is
    unknown (E2 ``identity_known`` False: maybe okuro's, unproven) →
    ``G3-unknown`` (a tag that holds G3, never a clean pass)."""
    out = []
    for p in state.procs:
        if p.linked_lease or (p.cls != OKURO and p.identity_known):
            continue
        if p.used_gib is not None and p.used_gib <= tol.g3_min_gib:
            continue
        persist = tol.g3_persist_s
        if p.standing_eligible:
            persist = max(persist, state.standing_adopt_s + tol.standing_slack_s)
        unknown = p.used_gib is None or not p.identity_known
        check, sev = ("G3-unknown", TAG) if unknown else ("G3", BREACH)
        out.append(Finding(check, f"{p.pid}@{p.start_ticks or 0}:gpu{p.gpu}", p.gpu,
                           severity=sev, persist_s=persist, value=_r(p.used_gib),
                           holds="G3" if unknown else "",
                           limit=tol.g3_min_gib,
                           detail={"pid": p.pid, "unit": p.unit, "label": p.label,
                                   "standing_eligible": p.standing_eligible,
                                   "identity_known": p.identity_known}))
    return out


def g4(state: State, tol: Tolerances) -> list[Finding]:
    """Host RAM per runtime unit (okuro-runtimes.slice): resident vs booked."""
    out = []
    for u in state.units:
        if u.oom_kill_delta > 0:
            out.append(Finding("G4-oom", u.unit, value=float(u.oom_kill_delta),
                               detail={"unit": u.unit}))
        if u.resident_gib is None:
            continue
        limit = u.booked_gib + max(tol.g4_tol_min_gib, tol.g4_tol_fraction * u.booked_gib)
        if u.resident_gib > limit:
            out.append(Finding("G4", u.unit, persist_s=tol.g4_persist_s,
                               value=_r(u.resident_gib), limit=_r(limit),
                               detail={"booked": _r(u.booked_gib), "unleased": u.booked_gib <= 0}))
    return out


def g5(state: State, tol: Tolerances) -> list[Finding]:
    """Host-RAM kills in the runtime slice (a breach), and the v2 §5.1 KPI
    Σ booked RAM > the slice's admission line (RP1-20)."""
    out = []
    if state.slice_oom_kill_delta > 0:
        out.append(Finding("G5", "okuro-runtimes.slice", value=float(state.slice_oom_kill_delta),
                           detail={"source": "memory.events oom_kill"}))
    if state.ram_budget_gib is not None:
        booked = sum(float(ln.ram_gb or 0) for ln in state.leases if ln.state == "active")
        if booked > state.ram_budget_gib:
            out.append(Finding("G5-overbooked", "okuro-runtimes.slice", severity=KPI,
                               value=_r(booked), limit=_r(state.ram_budget_gib)))
    return out


def _restarting(o: "Owner", at: float, tol: Tolerances) -> bool:
    """A new owner process that has not published its first snapshot yet,
    within the startup bound (CB-22: after that first snapshot the 30 s age
    rule itself gives the grace)."""
    if o.started_at is None:
        return False
    new_snap = o.first_snapshot_at is not None and o.first_snapshot_at >= o.started_at
    return not new_snap and at - o.started_at <= tol.g6_startup_bound_s


def g6(state: State, tol: Tolerances) -> list[Finding]:
    """Owner responsiveness, two sources (RP1-05):

    - **G6** — the age of the owner's LAST COMPLETED truth pass
      (``gpu-truth.json`` ``at``) over max(``[g6] max_age_s``, 3 × its
      cadence). Not GET /v1/gpu/status: that endpoint recomputes a snapshot
      older than STATUS_MAX_AGE_S (= 30 s, the same limit) before answering,
      so its age can never exceed the limit;
    - **G6-stall** — GET /v1/gpu/status gave no answer in 2 s (immediate) or
      an unusable one (2 samples): the API's loop or pool is stuck;
    - **G6-down** — refused / not running, a breach only past the startup
      bound (shorter = a correction KPI); **G6-crashloop** — ≥ N restarts
      with no snapshot.
    A new process before its first truth pass is excluded from G6 and
    G6-stall, and HOLDS an open G6-down instead of clearing it."""
    o = state.owner
    if o is None:
        return []
    detail = {"running": o.running, "truth_at": o.snapshot_at, "status_at": o.status_at,
              "started_at": o.started_at, "reach": o.reach}
    out = []
    if o.restarts_since_snapshot >= tol.g6_crashloop_restarts:
        # restarts that never got to a snapshot: a crash loop, whatever
        # instant the samples happen to land on (RP1-22)
        out.append(Finding("G6-crashloop", "okuro-gpu", value=float(o.restarts_since_snapshot),
                           limit=float(tol.g6_crashloop_restarts), detail=detail))
    restarting = _restarting(o, state.at, tol)
    if o.reach == "down" or not o.running:
        if restarting:
            # a new process that has not bound its port yet: neither down
            # (it runs) nor up — hold an open G6-down (RP1-22)
            return out + [Finding("G6-hold", "okuro-gpu", holds="G6-down", record=False)]
        return out + [Finding("G6-down", "okuro-gpu", persist_s=tol.g6_down_persist_s,
                              detail=detail)]
    if restarting:
        return out + [Finding("G6-hold", "okuro-gpu", holds="G6-down", record=False)]
    if o.reach == "timeout":
        out.append(Finding("G6-stall", "okuro-gpu", detail=detail))
    elif o.reach == "error":
        out.append(Finding("G6-stall", "okuro-gpu", persist_samples=2, detail=detail))
    age = None if o.snapshot_at is None else state.at - float(o.snapshot_at)
    limit = max(tol.g6_max_age_s, float(o.truth_limit_s))
    if age is None or age > limit:
        out.append(Finding("G6", "okuro-gpu", value=_r(age), limit=_r(limit), detail=detail))
    return out


def g7(state: State, tol: Tolerances) -> list[Finding]:
    """Work on a runtime with nobody behind it.

    - okuro work (``okuro_work`` set) whose Make job is not waiting/running
      with a live owner in ANY Make store (okuro.db + every isolation) → G7,
      a breach;
    - door-tagged, no work id, no UI cookie, no proven caller →
      ``G7-unidentified``: a KPI until C1 + C3 are live (critic B W0-4;
      ``[g7] unidentified_is_breach``);
    - door-tagged by a local caller outside okuro's units (OD24) →
      ``G7-owner-tools`` (KPI, never a breach); a scoped token (``token:``)
      proves the caller too;
    - before C3 no prompt carries a door tag: a prompt with no work id cannot
      be attributed to anyone → ``G7-untagged`` (KPI, sources named).
    UI work (OD23 cookie) is never counted."""
    out = []
    for p in state.prompts:
        if p.ui:
            continue
        base = {"okuro_work": p.okuro_work, "owner_state": p.owner_state, "running": p.running,
                "caller": p.caller} | dict(p.detail)
        key = f"{p.runtime}:{p.prompt_id}"
        if p.okuro_work:
            if p.owner_live is None:
                # a Make store could not be read or the isolation seam failed:
                # the owner is unknown — a KPI that holds an open G7, never a
                # breach and never a clear (RP1-24)
                out.append(Finding("G7-owner-unknown", key, p.gpu, severity=KPI,
                                   persist_s=tol.g7_grace_s, holds="G7",
                                   detail=base | {"why": "owner unknown"}))
                continue
            if p.owner_live:
                continue
            out.append(Finding("G7", key, p.gpu, persist_s=tol.g7_grace_s,
                               detail=base | {"why": "owner ended"}))
        elif not p.door_tagged:
            out.append(Finding("G7-untagged", key, p.gpu, severity=KPI, persist_s=tol.g7_grace_s,
                               detail=base | {"why": "no door tag (before C3): owner tool, "
                                                     "okuro caller without a work id, or bypass"}))
        elif p.caller == CALLER_OWNER_TOOL or p.caller.startswith(TOKEN_PREFIX):
            out.append(Finding("G7-owner-tools", key, p.gpu, severity=KPI,
                               persist_s=tol.g7_grace_s, detail=base | {"why": "owner's tool"}))
        elif p.caller != CALLER_OKURO:
            out.append(Finding("G7-unidentified", key, p.gpu,
                               severity=BREACH if tol.g7_unidentified_breach else KPI,
                               persist_s=tol.g7_grace_s, detail=base | {"why": "unidentified"}))
        else:
            # okuro's own call without a work id: a caller bug once C1 makes
            # the id required — counted with the unidentified until then
            out.append(Finding("G7-unidentified", key, p.gpu,
                               severity=BREACH if tol.g7_unidentified_breach else KPI,
                               persist_s=tol.g7_grace_s,
                               detail=base | {"why": "okuro caller without a work id"}))
    return out


def g8(state: State, tol: Tolerances) -> list[Finding]:
    """Ledger leaks: holds left open, phases stuck, leases past their TTL."""
    out = []
    for h in state.holds:
        if h.lease_state == "active":
            continue
        legacy = h.lease_created_at and h.lease_created_at < state.legacy_before
        out.append(Finding("G8-legacy" if legacy else "G8-hold", f"{h.lease_id}:{h.started_at}",
                           severity=TAG if legacy else BREACH,
                           persist_samples=tol.g8_hold_samples,
                           detail={"job": h.job, "lease_state": h.lease_state or "missing"}))
    for ln in state.leases:
        if ln.state != "active":
            continue
        if ln.phase == "evicting":
            out.append(Finding("G8-evicting", ln.lease_id, ln.gpu, persist_s=tol.g8_evicting_s,
                               detail={"model": ln.model_id}))
        if ln.phase == "loading":
            out.append(Finding("G8-loading", ln.lease_id, ln.gpu, persist_s=tol.g8_loading_s,
                               since=float(ln.created_at) or None, detail={"model": ln.model_id}))
        past = state.at - (float(ln.heartbeat_at) + float(ln.ttl_s))
        if past > tol.g8_past_ttl_s:
            out.append(Finding("G8-ttl", ln.lease_id, ln.gpu, value=_r(past),
                               limit=tol.g8_past_ttl_s,
                               detail={"model": ln.model_id, "holder_pid": ln.holder_pid}))
    return out


CHECKS = (g0, g1, g2, g3, g4, g5, g6, g7, g8)


def evaluate(state: State, tol: Tolerances) -> list[Finding]:
    """Every check whose sources were read this sample."""
    out: list[Finding] = []
    for fn in CHECKS:
        for f in fn(state, tol):
            if CHECK_SOURCES.get(f.check, set()) <= state.known:
                out.append(f)
    return out


# ---- event breaches (gpu_events rows) ------------------------------------------------------

def _detail_map(detail: str) -> dict:
    """An event's detail: JSON when it is JSON, else ``key=value`` tokens."""
    text = str(detail or "")
    try:
        got = json.loads(text)
        if isinstance(got, dict):
            return got
    except (ValueError, TypeError):
        pass
    return {m.group(1): m.group(2) for m in re.finditer(r"([A-Za-z_]+)[=:]\s*([^\s,;]+)", text)}


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def classify_event(row: dict, tol: Tolerances) -> Optional[Record]:
    """One gpu_events row → B-STOP / B-EXPIRE / B-REFUSE, or None.
    ``row``: {id, at, gpu, kind, subject, lease_id, detail}."""
    kind = str(row.get("kind") or "")
    detail = str(row.get("detail") or "")
    d = _detail_map(detail)
    check = None
    if kind == "stopped" and ((_num(d.get("in_flight")) or 0) > 0
                              or str(d.get("okuro_started", "1")) in ("0", "False", "false")):
        check = "B-STOP"
    elif kind == "expired" and str(d.get("holder_alive", "0")) in ("1", "True", "true"):
        check = "B-EXPIRE"
    elif kind == "refused" and detail.startswith(tol.refuse_prefix) \
            and "caller_deadline_s" not in detail:
        check = "B-REFUSE"
    elif kind == "held_unused":
        # step 2a: a lease booked far above its holder's use, idle (a lost
        # release kept by R8) — counted, never a breach: step 4 frees it
        return Record(at=float(row.get("at") or 0), check="K-HELD-UNUSED",
                      key=f"lease:{row.get('lease_id')}:{row.get('id')}", severity=KPI,
                      gpu=None if row.get("gpu") is None else int(row["gpu"]), kind="event",
                      detail={"subject": row.get("subject"), "lease_id": row.get("lease_id"),
                              "detail": detail[:300]})
    elif kind == "fence_would_hit":
        # R9 (measure mode): a runtime rose above the host-RAM fence enforce
        # would have set — counted, never a breach: the flip to enforce is
        # decided from these (G4 judges resident vs booking on its own)
        return Record(at=float(row.get("at") or 0), check="K-FENCE",
                      key=f"event:{row.get('id')}", severity=KPI,
                      gpu=None if row.get("gpu") is None else int(row["gpu"]), kind="event",
                      detail={"subject": row.get("subject"), "lease_id": row.get("lease_id"),
                              "kill": str(d.get("kill", "")).lower() in ("1", "true"),
                              "detail": detail[:300]})
    if check is None:
        return None
    key = f"lease:{row.get('lease_id')}" if check == "B-EXPIRE" and row.get("lease_id") \
        else f"event:{row.get('id')}"
    return Record(at=float(row.get("at") or 0), check=check,
                  key=key, severity=BREACH,
                  gpu=None if row.get("gpu") is None else int(row["gpu"]), kind="event",
                  detail={"subject": row.get("subject"), "lease_id": row.get("lease_id"),
                          "detail": detail[:300]})


def expired_record(lease: LeaseRow, *, holder_alive: Optional[bool]) -> Optional[Record]:
    """B-EXPIRE from the ledger itself (RP1-04): main writes no ``expired``
    gpu_event, so an ``expired`` lease row whose holder (pid + start ticks)
    still runs is the breach — read within a sample of its ``ended_at``.
    ``holder_alive`` None = no holder recorded: not provable, no record."""
    if not holder_alive:
        return None
    return Record(at=float(lease.ended_at or 0), check="B-EXPIRE", key=f"lease:{lease.lease_id}",
                  severity=BREACH, gpu=lease.gpu, kind="event",
                  detail={"model": lease.model_id, "holder_pid": lease.holder_pid,
                          "source": "leases row (state=expired, holder alive)",
                          "last_heartbeat": lease.heartbeat_at, "ttl_s": lease.ttl_s})


# ---- log breaches (journal) ------------------------------------------------------------

_CAPACITY = re.compile(r"total capacity of ([0-9.]+) GiB")
_OOMD_UNIT = re.compile(r"Killed (\S+)")
_KERNEL_MEMCG = re.compile(r"task_memcg=(\S+?)(?:,|\s|$)")


def journal_line(entry: dict) -> str:
    """A ``journalctl -o json`` entry as its short-form line (``ident[pid]:
    message``): the frozen regexes are written against that form."""
    ident = entry.get("SYSLOG_IDENTIFIER") or entry.get("_COMM") or ""
    pid = entry.get("_PID") or entry.get("SYSLOG_PID") or ""
    msg = entry.get("MESSAGE") or ""
    if isinstance(msg, list):                # journald sends binary-ish messages as byte lists
        try:
            msg = bytes(msg).decode("utf-8", "replace")
        except (TypeError, ValueError):
            msg = ""
    return f"{ident}[{pid}]: {msg}" if pid else f"{ident}: {msg}"


def match_oom(line: str, patterns: Iterable[str]) -> Optional[str]:
    for pat in patterns:
        if re.search(pat, line):
            return pat
    return None


def okuro_cgroup(path: str, runtime_units: Iterable[str] = ()) -> bool:
    """A process okuro started: in okuro's slices, an okuro* unit, or a
    runtime unit okuro manages (gpu.runtimes targets)."""
    p = str(path or "")
    if "/okuro.slice/" in p or "/okuro-runtimes.slice/" in p:
        return True
    leaf = p.rstrip("/").rsplit("/", 1)[-1]
    return leaf.startswith("okuro") or leaf in set(runtime_units)


def line_card(line: str, usable: dict, pid_gpu: dict, pid: Optional[int]) -> Optional[int]:
    """Which card a log line is about: PyTorch's "total capacity of X GiB"
    (CUDA renumbers cards per process, the capacity does not), else the card
    the pid held memory on in a recent sample, else None."""
    m = _CAPACITY.search(line)
    if m:
        cap = float(m.group(1))
        best = min(usable.items(), key=lambda kv: abs(kv[1] - cap), default=None)
        if best is not None and abs(best[1] - cap) <= 0.05:
            return int(best[0])
    if pid is not None and pid in pid_gpu:
        return int(pid_gpu[pid])
    return None


def own_line(entry: dict, exclude_units: Iterable[str] = (), exclude_pids: Iterable[int] = ()) -> bool:
    """A line the guard wrote itself (RP1-02): its unit (also as the cgroup
    leaf) or its pid. Without this the guard's own BREACH log lines — which
    quote the OOM — came back as okuro-started OOMs: one 03:43 oomd kill
    became 3 G5 + 5 B-OOM."""
    units = set(exclude_units)
    unit = entry.get("_SYSTEMD_USER_UNIT") or entry.get("_SYSTEMD_UNIT") or ""
    leaf = str(entry.get("_SYSTEMD_CGROUP") or "").rstrip("/").rsplit("/", 1)[-1]
    if units and (unit in units or leaf in units):
        return True
    try:
        return int(entry.get("_PID") or -1) in set(int(p) for p in exclude_pids)
    except (TypeError, ValueError):
        return False


def classify_log(entry: dict, tol: Tolerances, *, usable: dict, pid_gpu: dict,
                 runtime_units: Iterable[str] = (), exclude_units: Iterable[str] = (),
                 exclude_pids: Iterable[int] = ()) -> list[Record]:
    """One journal entry → its records (B-OOM / suspect / G5), still to be
    graded against G0(b) ±10 s by the caller for non-okuro lines and suspects
    (``detail.needs_g0b``). The guard's own lines are never classified."""
    if own_line(entry, exclude_units, exclude_pids):
        return []
    line = journal_line(entry)
    at = float(entry.get("__REALTIME_TIMESTAMP") or 0) / 1e6
    try:
        pid = int(entry.get("_PID")) if entry.get("_PID") else None
    except (TypeError, ValueError):
        pid = None
    cgroup = str(entry.get("_SYSTEMD_CGROUP") or "")
    unit = entry.get("_SYSTEMD_USER_UNIT") or entry.get("_SYSTEMD_UNIT") or ""
    out: list[Record] = []
    oom = match_oom(line, tol.b_oom)
    if oom:
        target = cgroup
        km = _KERNEL_MEMCG.search(line)
        om = _OOMD_UNIT.search(line) if "systemd-oomd" in line else None
        if om:
            target = om.group(1)            # the unit oomd killed, not oomd itself
        elif km:
            target = km.group(1)
        mine = okuro_cgroup(target, runtime_units) or (not om and not km and okuro_cgroup(
            f"/{unit}", runtime_units))
        gpu = line_card(line, usable, pid_gpu, pid)
        base = {"line": line[:400], "pattern": oom, "unit": unit, "target": target,
                "okuro_started": mine, "pid": pid}
        if om or "Out of memory: Killed process" in line or "oom-kill:" in line:
            # a host-RAM kill: G5 when it names okuro's own unit. Every kill
            # is its own record — never merged into an incident (RP1-29)
            base["kill"] = True
            if mine:
                out.append(Record(at=at, check="G5", key=f"log:{entry.get('__CURSOR', at)}",
                                  severity=BREACH, kind="log", detail=dict(base)))
            out.append(Record(at=at, check="B-OOM", key=f"log:{entry.get('__CURSOR', at)}",
                              severity=BREACH if mine else KPI, kind="log", detail=dict(base)))
        else:
            sev = BREACH if mine else KPI
            out.append(Record(at=at, check="B-OOM", key=f"log:{entry.get('__CURSOR', at)}",
                              severity=sev, gpu=gpu, kind="log",
                              detail=base | {"needs_g0b": not mine}))
        return out
    sus = match_oom(line, tol.suspects)
    if sus:
        out.append(Record(at=at, check="B-SUSPECT", key=f"log:{entry.get('__CURSOR', at)}",
                          severity=KPI, gpu=line_card(line, usable, pid_gpu, pid), kind="log",
                          detail={"line": line[:400], "pattern": sus, "unit": unit, "pid": pid,
                                  "needs_g0b": True}))
    return out


def grade_ui_oom(rec: Record, *, ui_prompt: bool, tenants: Iterable[str]) -> Record:
    """NB-11b (v3.1): an okuro runtime's OOM while it ran a POSITIVELY
    identified UI prompt (OD23 cookie, C3) is okuro's fault only when okuro
    booked another tenant beside it on that card (±10 s): then a breach.
    Alone on the card → KPI ``ui-alone-oom`` (his prompt overran an empty
    card). Before C3 no prompt is positively UI, so every OOM counts."""
    tenants = sorted(tenants)
    if rec.check != "B-OOM" or rec.severity != BREACH or not ui_prompt:
        return rec
    rec.detail["ui_prompt"] = True
    rec.detail["tenants"] = tenants
    if not tenants:
        rec.severity = KPI
        rec.detail["tag"] = "ui-alone-oom"
    return rec


# ---- persistence ------------------------------------------------------------------------

@dataclass
class Cond:
    finding: Finding
    first_at: float
    last_at: float
    samples: int = 1
    reported: bool = False
    gaps: int = 0


class Tracker:
    """Conditions over samples → records.

    A finding seen in consecutive samples is ONE condition. It becomes a
    record (its severity) once it has held ``persist_s`` and
    ``persist_samples``; once only. A condition that clears before that is a
    correction KPI (v2 §2b: an excursion corrected inside one cycle). A
    sample that could not read a check's sources neither confirms nor clears
    it, and neither does an UNKNOWN reading (a finding's ``holds``, RP1-09).
    A gap longer than ``gap_s`` (the guard was down) restarts an unreported
    condition — the guard cannot vouch for what it did not see — but a
    REPORTED one stays reported across the gap, so one breach is one row
    (RP1-21; ``gaps`` counts them)."""

    def __init__(self, *, gap_s: float = 30.0):
        self.gap_s = float(gap_s)
        self.open: dict[tuple, Cond] = {}

    def step(self, at: float, findings: list[Finding], known: set,
             hold_prefixes: Iterable[str] = ()) -> list[Record]:
        """``hold_prefixes``: keys of conditions whose own source was not read
        this sample (a runtime whose queue did not answer — RP1-26): held."""
        out: list[Record] = []
        seen = set()
        held = {(f.holds, f.key) for f in findings if f.holds}
        prefixes = tuple(hold_prefixes)
        for f in findings:
            if not f.record:
                continue                     # a hold only
            seen.add(f.ident)
            c = self.open.get(f.ident)
            if c is not None and at - c.last_at > self.gap_s:
                if c.reported:
                    c.gaps += 1              # the same breach, seen again after a gap
                    c.last_at = at
                else:
                    c = None
            if c is None:
                start = min(at, f.since) if f.since else at
                c = Cond(f, first_at=start, last_at=at)
                self.open[f.ident] = c
            else:
                c.samples += 1
                c.last_at = at
                c.finding = f
            if not c.reported and at - c.first_at >= f.persist_s and c.samples >= f.persist_samples:
                c.reported = True
                out.append(Record(at=at, check=f.check, key=f.key, severity=f.severity, gpu=f.gpu,
                                  first_at=c.first_at, duration_s=round(at - c.first_at, 1),
                                  value=f.value, limit=f.limit, detail=dict(f.detail)))
        for ident, c in list(self.open.items()):
            if ident in seen:
                continue
            if ident in held or (prefixes and ident[1].startswith(prefixes)):
                # neither confirmed nor cleared, but SEEN: an unknown spell
                # longer than the gap must not restart it (RP1-28)
                c.last_at = at
                continue
            if not CHECK_SOURCES.get(ident[0], set()) <= known:
                continue                     # not readable now: neither confirmed nor cleared
            del self.open[ident]
            f = c.finding
            if c.reported:
                # the breach ended: the store stamps its cleared_at / duration
                out.append(Record(at=at, check=f.check, key=f.key, severity=f.severity, gpu=f.gpu,
                                  first_at=c.first_at, duration_s=round(c.last_at - c.first_at, 1),
                                  kind="cleared", detail={"gaps": c.gaps}))
            elif f.persist_s > 0 or f.persist_samples > 1:
                out.append(Record(at=at, check=f.check, key=f.key, severity=KPI, gpu=f.gpu,
                                  first_at=c.first_at, duration_s=round(c.last_at - c.first_at, 1),
                                  value=f.value, limit=f.limit, kind="correction",
                                  detail=dict(f.detail) | {"cleared_at": at}))
        return out

    def dump(self) -> list[dict]:
        return [{"check": k[0], "key": k[1], "first_at": c.first_at, "last_at": c.last_at,
                 "samples": c.samples, "reported": c.reported, "gaps": c.gaps,
                 "finding": asdict(c.finding)} for k, c in self.open.items()]

    def load(self, rows: list[dict]) -> None:
        for r in rows:
            f = r["finding"]
            self.open[(r["check"], r["key"])] = Cond(Finding(**f), first_at=r["first_at"],
                                                     last_at=r["last_at"], samples=r["samples"],
                                                     reported=bool(r["reported"]),
                                                     gaps=int(r.get("gaps", 0)))


# ---- replay: the ledger at a past instant ------------------------------------------------

#: gpu_events.MIN_STEP_GB: ``book()`` records a booking change only from this
#: size up, so a rebuilt booking is exact to ±this per lease (critic A W0-4)
REPLAY_ACCURACY_GIB = 0.5
_STEP_KINDS = ("grown", "shrunk", "settled")


def booking_at(lease: LeaseRow, t: float, events: list[dict]) -> float:
    """What ``lease`` booked at ``t``, walked BACK from its final row value
    (lease rows hold the LAST booking: 0792c2e8's row says 12.5, it booked
    11.93 until 18:48:52.998): the first recorded step after ``t`` says what
    was booked before it (its ``from_gb``); no step after ``t`` → the final
    value. Exact to ±REPLAY_ACCURACY_GIB per lease (smaller steps are not
    recorded)."""
    after = sorted((e for e in events if e.get("lease_id") == lease.lease_id
                    and e.get("kind") in _STEP_KINDS and e.get("from_gb") is not None
                    and float(e["at"]) > t), key=lambda e: float(e["at"]))
    return float(after[0]["from_gb"]) if after else float(lease.vram_gb)


def lease_end(lease: LeaseRow) -> float:
    """When the ledger stopped counting ``lease``: its ended_at, else never
    (still active), else its TTL expiry (an end the row did not stamp)."""
    if lease.ended_at and lease.ended_at > 0:
        return float(lease.ended_at)
    if lease.state == "active":
        return math.inf
    return float(lease.heartbeat_at) + float(lease.ttl_s)


def ledger_at(leases: list[LeaseRow], t: float, events: list[dict]) -> list[LeaseRow]:
    """The leases the ledger counted at ``t``, each at its booking then."""
    out = []
    for ln in leases:
        if float(ln.created_at) <= t < lease_end(ln):
            # the row keeps only the LAST heartbeat: it was the heartbeat at t
            # only if it came before t; otherwise one in between is unknown
            hb = float(ln.heartbeat_at) if float(ln.heartbeat_at) <= t else t
            row = LeaseRow(**{**asdict(ln), "vram_gb": round(booking_at(ln, t, events), 3),
                              "state": "active", "heartbeat_at": hb})
            out.append(row)
    return out


__all__ = ["BREACH", "CHECKS", "CHECK_SOURCES", "Card", "DESKTOP", "FOREIGN", "Finding", "Hold",
           "HolderGroup", "KPI", "LeaseRow", "OKURO", "Owner", "Proc", "Prompt", "Record",
           "REPLAY_ACCURACY_GIB",
           "State", "TAG", "Tolerances", "Tracker", "UnitRam", "booking_at", "card_terms",
           "CALLERS", "CALLER_OKURO", "CALLER_OWNER_TOOL", "CALLER_UI", "DOOR_CALLER", "DOOR_TAG",
           "REQUIRED_SOURCES", "TOKEN_PREFIX", "UI_KEY", "WORK_KEY", "classify_event", "classify_log", "evaluate", "expired_record",
           "g0b_ledger", "grade_ui_oom", "own_line", "g0", "g0b_raw", "g1", "g2", "g3", "g4", "g5",
           "g6", "g7", "g8", "journal_line", "lease_end", "ledger_at", "line_card",
           "load_tolerances", "match_oom", "okuro_cgroup"]
