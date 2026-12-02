# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: VRAM broker — the ONE admission path for every model load. Atomic
#          SQLite leases, a cross-process FIFO wait queue per GPU (interactive
#          before background), one load per GPU at a time, lease groups for
#          multi-GPU placements, and eviction that really frees VRAM (stop hook,
#          then VRAM observed back) and never touches a lease in use.
# index:
#   imports / constants (tiers, priorities, phases, timings)
#   class BrokerRejection / BrokerTimeout / BrokerNeverFits
#   class Lease
#   schema (leases + side tables lease_meta / lease_use / lease_queue)
#   def default_stop_hook / _pid_gone / _pid_alive
#   class Broker
#     infra        __init__ / _connect / _now / _gpu_* / _probe_free / _smi_free
#     admission    _ledger_used / _admissible / acquire / request / _round / _grant_group
#     queue        _upsert_ticket / _drop_ticket / _reap_tickets / _queue_rows / queue_report
#     writing guard (owner rule 2026-11-20) writing_of / _writing_of / _guarded — READS
#                  only (inference/writing_guard owns the records and their writes):
#                  while a list-run job's unit writes prompts (writing_units, owned by
#                  pid + start ticks), its own loads and the starts it waits for
#                  (ticket caller_unit / caller_units, the door's caller lookup) never
#                  take its helpers as victims — the engine bundles the gateway served
#                  it (writing_helpers: durable, exact; lease_bundle) — and its waiting
#                  load never holds their reload off in the queue. Not a hold. A load
#                  only the writing keeps out waits with the TYPED code
#                  wait_reason.GPU_WRITING (its status ``wait``, its queue row's
#                  ``wait`` beside its ``work``: F1, the run's slice loop reads it)
#     eviction     _plan_unload (ONE unload planner: idle engines + idle runtimes,
#                  VRAM and host RAM, the same _available as the cap) / _pick_victims
#                  (whole-GPU waiters) / _group_pid / _evict / _await_vram_back / evict
#     use + phase  begin_use / end_use / in_flight / mark_ready
#     lifecycle    heartbeat / release / reap / get_lease / active_leases / evicted_since
#                  (the eviction record since a time) / adopt
#     booking      book (a measured correction, written as is — never an admission) /
#                  resize. ONE capacity function (R2, slotline step 2a): _available =
#                  min(capacity − Σ max(booked, used) − unattributed use, measured free)
#                  − headroom; an unknown reading = wait
#     jobs         (R4) admit_job: EVERY job start is admitted before it runs (also with
#                  no growth), by its work id, against need_for(); booking = max(idle
#                  footprint, Σ open works' needs); end_job / end_work give it back.
#                  One open work at a time on a serial (ComfyUI) lease
#     queue        (R6) per-GPU FIFO with a head reservation: a waiter reserves only the
#                  option it is closest to; backfill only where it delays no head.
#                  Nobody is refused: a patient waiter waits until granted or cancelled
#     authority    (R1) one decider: a Broker that is not the owner's forwards every
#                  admission (acquire, admit_job) to okuro-gpu's control socket when an
#                  owner serves its ledger (_owner_client); bookkeeping stays local
#     runtimes     one active lease per runtime model (a grant / adopt ends the older)
#     reports      free_report / tenants_report (every holder classified, gpu_truth) / eta_s
#                  / wait_hint
#     exclusive    _foreign_used / exclusive admission in _round (whole-GPU leases)
#     holders      lease_holder side table: holder pid + start time — a provably gone holder
#                  releases at once (its orphaned engine stopped); unknown start → grace
#     lease life   (R8, slotline step 1) a lease lives as long as its holder process:
#                  refresh_live_holders (the GPU owner's writer keeps heartbeat_at fresh, so
#                  old-code TTL readers agree) · a TTL lapse of a live holder or a lease in
#                  use only FLAGS (_still_held) · _end_group = THE one lease-end path (state,
#                  ended_at, uses, job holds, registry rows, event) · close_orphan_holds ·
#                  every signal by identity (_group_engine → proc_signal), in-flight read
#                  at the moment of action
#     growth       grow (= admit_job of one work) / _holder_pid
# AGENT_HEADER_END -->
"""VRAM broker — the single authority that decides whether a model may occupy
a GPU, makes a model that does not fit yet WAIT its turn, and frees VRAM for
real when it has to make room.

Design:

- **Atomic** — every admission round runs inside one SQLite ``BEGIN
  IMMEDIATE`` transaction, so concurrent requests (threads or processes) can't
  both win the same VRAM.
- **Single authority** (R1/R2, slotline step 2a) — available VRAM =
  ``min(capacity − Σ_groups max(booked, used) − unattributed use, measured
  free) − headroom`` (:meth:`Broker._available`), where capacity = total −
  desktop reserve, a group's ``used`` is what its holder's processes measure
  and unattributed use is every process no active lease names (an expired
  runtime, a user program). A request is admitted only if it fits BOTH the
  ledger and the measured card; an unreadable card is "wait", never room.
  Programs okuro did not start are never evicted. okuro-gpu's broker is the
  only one that decides: a Broker in another process forwards its admission
  calls to the owner (:meth:`Broker._owner_client`).
- **Every job is admitted before it runs** (R4) — :meth:`Broker.admit_job`
  admits a job start by its work id (also when its need fits the booking
  already) and books ``max(idle footprint, Σ needs of the open works)``;
  :meth:`Broker.end_job` / :meth:`Broker.end_work` give it back. A booking
  never grows after the fact.
- **Waitable** — :meth:`Broker.acquire` puts a ticket in ``lease_queue`` and
  waits until it is granted or its timeout passes (``BrokerTimeout``, never a
  silent hang). The queue is FIFO per GPU, interactive callers (gateway, chat,
  Studio) ahead of background ones (activation). A ticket may carry several
  placement options (e.g. gpu0 alone, or gpu0+gpu1 split); the first option
  that fits NOW, with nobody queued ahead on its GPUs, is granted — as one
  lease GROUP across its GPUs, atomically.
- **One load per GPU** — a grant starts in phase ``loading`` (spawn until
  healthy, :meth:`mark_ready`); while a GPU has a loading lease, nothing else
  is granted on it, even when co-residence would fit.
- **Eviction that frees VRAM** — only a lease that opted in (``evictable``),
  is ``ready``, not PINNED, has NO request in flight (:meth:`begin_use` /
  :meth:`end_use`, counted per holder pid across processes) and whose engine
  process is known (engine registry pid) can be evicted. The broker marks it
  ``evicting`` atomically, runs the stop hook (SIGTERM → SIGKILL, bounded),
  and drops the lease only once the release is CONFIRMED (R7, step 4): the
  victim's own process holds ≤ 25 % of what it held (≥ 75 % back), or is
  gone. Not confirmed within the wait: the booking STAYS (still ``evicting``),
  a ``release_unconfirmed`` event flags it, and it ends once measured back
  (:meth:`_confirm_releases`, every round and housekeeping tick). The waiter
  is granted in the next round, against a fresh nvidia-smi reading — never on
  the assumption that a revoked lease freed anything.
- **Anti-thrash** (R7, step 4) — every placement option is tried before
  anything is evicted: one that fits now is granted. Otherwise the option
  whose victims are fewest WARM (used within :data:`WARM_WINDOW_S`) runs;
  victims go cold before warm, least recently used first, and a victim the
  fit does not need stays. An idle runtime's recency is its last job's end.
- **Opportunistic requests** (``acquire(..., opportunistic=True)``) — a load
  nobody waits for (a reader kept ready before anyone asks): granted only into
  room that is free NOW, as booked: it never books an idle tenant down to its
  real use to make room (no reclaim), never evicts, never waits in the queue (one round,
  still behind anyone queued ahead), never engages the admission policy (no
  alert, no skip notice), and its "no" is not a refusal: nothing is written to
  the GPU event log. Its ticket never outlives the round's transaction, so no
  other reader of the queue sees it waiting — above all the GPU owner's
  serve_waiters, which frees idle ComfyUIs and unloads idle runtimes for the
  first waiter. The caller asks again later.
- **A lease lives as long as its holder process** (R8, 2026-11-17) — a lease
  whose holder (``lease_holder`` pid + start time) runs is kept fresh by the GPU
  owner's liveness writer (:meth:`refresh_live_holders`), and a reap in any
  process never frees it: a TTL lapse of a live holder, or of a lease with a
  request in flight, is only FLAGGED (``gpu_events`` ``ttl_lapsed``). A lease
  with no holder known alive and nothing in flight still expires after its
  TTL (heartbeat leases; off Linux, where no start time is readable). Every
  end goes through ONE path (:meth:`_end_group`). Every read path leaves a
  lease past its TTL out, as before (old-release readers agree: the writer
  keeps ``heartbeat_at`` fresh). Stale queue tickets (a waiter that died) are
  dropped after ``_TICKET_STALE_S``.

- **Exclusive whole-GPU leases** (``acquire(..., exclusive=True)``) — the
  GASO lease model next to the GB-sized one: granted only when okuro holds
  nothing on that GPU (idle evictable okuro engines are evicted as usual) and
  the GPU's compute processes together hold at most ``exclusive_free_gb``
  (GASO's "VRAM free" test: an idle CUDA context or a small helper does not
  block). The lease books the GPU's whole capacity, so nothing co-resides.
  Foreign VRAM above the threshold is never killed: an injected
  ``foreign_evictor(gpu, gb)`` may free a GOVERNED tenant (ComfyUI ``/free``)
  and the round is re-evaluated; otherwise the request waits.
- **Foreign holders** — a process outside okuro that holds a lease names its
  ``holder_pid``; once that pid is gone for ``_HOLDER_GRACE_S`` the lease is
  released (GASO's dead-caller reaper, same 60 s grace), so a crashed tool
  never keeps a GPU.

The ``leases`` table keeps its original columns so a process still running
the previous release (an MCP server started before an update) reads and writes
it unchanged; everything new lives in side tables (or columns added to them).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from okuro.db.engine import okuro_home
from okuro.inference import gpu_events
from okuro.inference import writing_guard
from okuro.inference.ledger_con import ClosingConnection
from okuro.inference.wait_reason import GPU_WRITING
from okuro.inference.writing_guard import lease_bundle

log = logging.getLogger("okuro.inference.broker")

#: set while a GPU-owner PASS runs on this thread (housekeeping, truth): a
#: growth it finds hands its room-making to the owner's remediation worker
#: (Broker.remediator) instead of evicting / unloading on the pass's thread
_PASS = threading.local()


class owner_pass:
    """``with owner_pass():`` — the code inside is an owner pass (see _PASS)."""

    def __enter__(self):
        self._was = getattr(_PASS, "active", False)
        _PASS.active = True
        return self

    def __exit__(self, *exc):
        _PASS.active = self._was
        return False


def in_owner_pass() -> bool:
    return bool(getattr(_PASS, "active", False))

PINNED, WARM, BURST = "pinned", "warm", "burst"
#: A lease held for its holder PROCESS's lifetime that nothing releases on
#: request (gpu_hold: okuro-embed, the embed fallback, cortex rerank — step 3a
#: review C1): never evicted, and it STAYS in the cap (_reach) like a standing
#: lease. A pinned engine is not this: it ends on its own (idle unload).
RESIDENT = "resident"
_EVICT_ORDER = {BURST: 0, WARM: 1, PINNED: 2, RESIDENT: 3}  # lower = evicted first
INTERACTIVE, BACKGROUND, QUIET = "interactive", "background", "quiet"
#: lower = served first. QUIET (owner 2026-11-24) is scheduled work like
#: BACKGROUND — served after the owner's live work — that waits instead of
#: being skipped at night and never alerts (gpu_policy.decide).
_PRIORITY_RANK = {INTERACTIVE: 0, BACKGROUND: 1, QUIET: 1}
LOADING, READY, EVICTING = "loading", "ready", "evicting"

_DEFAULT_HEADROOM_GB = 2.0
_DEFAULT_TTL_S = 300.0
_DEFAULT_WAIT_S = 120.0
_DEFAULT_POLL_S = 1.0
#: Between full rounds a waiter checks the WAKE file this often. A round
#: (BEGIN IMMEDIATE + an nvidia-smi read) is too heavy to run faster than
#: _DEFAULT_POLL_S for every waiter; the wake file's mtime is one stat. Every
#: event that can free room — a lease released, expired or evicted, a load
#: finished, a booking shrunk — touches it, in any process, so a waiter acts
#: within this interval instead of up to a whole poll later.
_WAKE_CHECK_S = 0.1
#: A waiter refreshes its ticket every poll; one silent this long is dead.
_TICKET_STALE_S = 60.0
#: SIGTERM grace before SIGKILL when an evicted engine is stopped.
_STOP_GRACE_S = 15.0
#: How long eviction waits for nvidia-smi to show the VRAM back.
_VRAM_BACK_WAIT_S = 30.0
#: R7 (slotline step 4): a release is CONFIRMED only when at least this share
#: of what the victim's process held is measured back — its own bytes in the
#: process table at most 25 % of what it held when it was picked (a free delta
#: of 75 % of that when the process table is unreadable). Until then its
#: booking stays (phase EVICTING) and an unconfirmed release is flagged. Was
#: 0.5 of the BOOKING as a free delta, and the booking was dropped even when
#: nothing came back (3 of 98 evictions 11–17 Nov, okuro-gpu journal).
_RELEASE_BACK_FRACTION = 0.75
#: R7 anti-thrash: an idle lease used within this window is WARM. A warm one
#: is evicted only when no option avoids it — cold victims first, then warm,
#: least recently used in each. Measured 16–17 Nov 2026 (inference.db, read
#: only): 158 evictions, 111 of them reloaded within 10 min; 109 of those 111
#: victims had been idle < 120 s (p50 2 s, p90 43 s); 300 s or 600 s catches
#: none more.
WARM_WINDOW_S = 120.0
#: A runtime asked to go for a head has carried its release out (never named
#: "stalled") once its host RAM booking is within this of its idle footprint…
_CACHE_EPS_GB = 0.25
#: …and its measured VRAM is at most its booking + this (the free bar reclaim
#: uses to choose a free over a stop: runtimes.FREE_BAR_GB).
_CACHE_BAR_GB = 2.0
#: An idle runtime asked to be released for a head waiter (stop: docker stop
#: -t 60 + start-up of the next; free: the progress-aware wait) and still
#: holding its lease after this long is named STALLED in the wait reason (the
#: head keeps waiting for it — R6; it never counts as staying in the cap).
RECLAIM_WAIT_S = 180.0
#: A runtime asked to be released for a head waiter is asked again at most
#: this often (it may have become idle; a release in progress needs the time).
RECLAIM_RETRY_S = 30.0
#: What the unload planner (:meth:`Broker._plan_unload`) asks of an idle
#: managed runtime: ``stop`` it (it gives its whole booking back) or ``free``
#: its cache above its booking through its own port (a ComfyUI's /free: the
#: booking stays). The waiter reclaimer gets ``{model id: action}``.
RECLAIM_STOP = "stop"
RECLAIM_FREE = "free"
_EVICT = "evict"
#: A waiter's reason when not even every tenant okuro may unload, together,
#: would make it fit: nothing is unloaded (Broker._plan_unload returns None)
_NO_PLAN_TEXT = "; unloading every idle model okuro may unload would not make it fit — it waits"
#: The waiter reclaimer's reason for a ``runtime:`` lease no runtime manager
#: here runs: okuro may not stop it (P5), so the owner item for a head kept
#: waiting behind it names it without an okuro stop (step 4).
UNMANAGED_RUNTIME = "not a runtime okuro manages here"
#: A foreign lease holder (``holder_pid``) dead this long → lease released.
_HOLDER_GRACE_S = 60.0
#: Lease = real use. A settle-able lease (``acquire(settle=True)``) is booked at
#: its holder's MEASURED VRAM (nvidia-smi per process) plus this margin —
#: ``max(SETTLE_MARGIN_GB, SETTLE_MARGIN_FRACTION x measured)`` — whenever it is
#: ready, has nothing in flight and was granted/grown at least
#: ``SETTLE_GRACE_S`` ago. A holder that needs more again GROWS through the
#: queue (:meth:`Broker.grow`), like any other load.
SETTLE_MARGIN_GB = 1.0
SETTLE_MARGIN_FRACTION = 0.10


def settled_gb(measured_gb: float) -> float:
    """What an idle booking shrinks to when someone waits for room: what its
    holder really holds plus ``max(SETTLE_MARGIN_GB, SETTLE_MARGIN_FRACTION x
    held)``. THE one rule — the broker's own settle, an idle runtime
    (``Runtime.settle_now``) and an idle whole-GPU lease (``RealUseBooker.
    shrink_for_waiters``) all book with it (owner 2026-11-07, "cheapest first":
    three rules had grown, two of them a flat 2 GB that kept empty runtimes'
    room from a waiting job)."""
    held = float(measured_gb)
    return round(held + max(SETTLE_MARGIN_GB, SETTLE_MARGIN_FRACTION * held), 2)
SETTLE_GRACE_S = 20.0
#: A booked size this close to the measured target is left alone (no churn).
_SETTLE_EPS_GB = 0.5
#: GASO's "GPU is free" bar: compute processes together below this (GB).
_EXCLUSIVE_FREE_GB = 2.0
#: Ended leases per model the wait estimate looks back on.
_ETA_SAMPLES = 20
#: R6 (slotline step 2a) — NOBODY IS REFUSED: a patient waiter
#: (``acquire(timeout_s=None)``, the default) waits until it is granted or
#: cancels (``should_continue`` False: its client hung up). A caller that
#: names a ``timeout_s`` names its OWN deadline (``caller_deadline_s`` in the
#: refusal event). Measured 2026-11-16: 28 STT refusals in 7 days, 24 at
#: exactly the old 120 s default; a patient waiter was refused at 1800 s.
#: PATIENCE_CAP_S stays the bound CLIENTS of a door plan their own waits with
#: (runtimes.queue_bound_s / door_hold_s, bridge.local): the broker never
#: enforces it. The ETA (eta_s + PATIENCE_SLACK_S) is still reported.
PATIENCE_MIN_S = 120.0
PATIENCE_SLACK_S = 120.0
PATIENCE_CAP_S = 1800.0
#: held_unused (step 2a, R8's side effect): a lease group that books at least
#: this much — and this share of its booking — above what its holder's
#: processes measure, with no job open and nothing in flight, for this long,
#: is FLAGGED once (gpu_events ``held_unused``; the guard counts it as a KPI).
#: Never released here: freeing an idle okuro tenant is step 4's (R7).
HELD_UNUSED_GB = 4.0
HELD_UNUSED_FRACTION = 0.3
HELD_UNUSED_S = 900.0
#: A forwarded wait (R1: a non-owner Broker asking okuro-gpu) is one HTTP call
#: per this many seconds; the ticket keeps its FIFO place between calls.
OWNER_CHUNK_S = 30.0
#: How long one non-owner Broker trusts its answer to "does an owner serve my
#: ledger?" (one /health over the control socket).
OWNER_PROBE_TTL_S = 30.0
#: Host RAM (class D): the GPU runtimes (and the engines placed with them) share
#: ONE host-RAM budget, okuro-runtimes.slice (runtime_slice.budget()); a lease
#: books what its model needs (``lease_meta.ram_gb``, learned peaks, gpu_peaks
#: ram_need) and is admitted against the slice's MemoryHigh like VRAM against
#: a card. Measured 2026-11-15: two ComfyUI runtimes peaked at 83-84 GB each on
#: a 122.7 GiB machine (constant reclaim + swap); with the slice capped the
#: kernel would OOM-kill one of them instead. The budget is re-read this often.
_RAM_BUDGET_TTL_S = 60.0
#: Lease model-id prefix of a runtime (runtimes.RUNTIME_PREFIX): a long-lived
#: holder whose room follows its JOBS, not its lease.
RUNTIME_PREFIX = "runtime:"
#: Retention of the per-group bookkeeping side tables (:meth:`Broker.
#: prune_side_rows`): ``lease_holder`` / ``lease_use`` rows of a group that
#: ended this long ago are dropped. Measured 2026-11-15: never pruned, they
#: had grown to 139k ``lease_holder`` rows (3 live) and the per-tick holder
#: pass scanned all of them (1.3 s a call).
SIDE_ROWS_KEEP_S = 3600.0
#: Rows one prune transaction deletes (keeps the write lock short), and the
#: most transactions one call runs (a big backlog drains over calls).
_RETENTION_BATCH = 2000
_RETENTION_MAX_BATCHES = 25
#: Retention of ENDED leases + their lease_meta (:meth:`Broker.prune_ledger`):
#: the longest window any reader of ended rows shows, plus a day. Readers
#: (2026-11-15): GPU page past timeline / stats — web.gpu_past.MAX_WINDOW_S
#: 92 d (stats periods up to 90 d); history list — 30 d ranges; GPU events
#: 30 d; the wait estimate — the newest _ETA_SAMPLES per model (kept whatever
#: their age); model "last used" / "history since" (ai_models.usage) — all
#: time, served from ``lease_use_summary`` for rows folded out. A test ties
#: this to the readers' constants.
LEDGER_KEEP_S = 93 * 86400.0
#: How long one holder classification serves every waiter's reason (P5).
_HOLDERS_TTL_S = 5.0
#: A booking above the GPU's bookable VRAM by less than this is not overbooked.
_OVERBOOK_EPS_GB = 0.05
#: Model-id prefix of a STANDING lease: the GPU owner books VRAM an okuro
#: service already holds (``standing:<unit>``, gpu_booking). It is a record of
#: what is on the card, not a claim on it: a whole-GPU request treats it like
#: any process outside okuro (counted against the free bar, never evicted).
STANDING_PREFIX = "standing:"
#: okuro's own ComfyUI's lease model id (own_comfy.OWN_MODEL_ID): like a
#: runtime, a long-lived holder whose room follows its JOBS (job_holds) — between
#: jobs its settle-able booking shrinks for a waiter at once.
OWN_COMFY_MODEL_ID = "comfyui"
class BrokerRejection(Exception):
    """A lease could not be admitted. ``queue`` carries the wait status."""

    def __init__(self, message: str = "", *, queue: Optional[dict] = None):
        super().__init__(message)
        self.queue = queue or {}


class BrokerTimeout(BrokerRejection):
    """The request waited its full timeout in the queue without a grant."""


class BrokerStillWaiting(BrokerTimeout):
    """A forwarded wait's CHUNK ended without a grant (R1): the ticket keeps
    its FIFO place (``queue["ticket_id"]`` / ``queue["enqueued_at"]``) and the
    asker calls again with them. Never a refusal: nothing is recorded."""


class BrokerNeverFits(BrokerRejection):
    """A VERDICT, not a wait: no placement option fits even the EMPTY GPU(s).

    Subclasses :class:`BrokerRejection` so every existing ``except`` still
    catches it; callers that record an outcome (activation, the image/video
    qualifiers) must tell it apart from a busy GPU — retrying it can never
    succeed, and treating it as "busy" re-queued three bundles every two
    minutes (measured 2026-09-26).
    """


class BrokerSkipped(BrokerRejection):
    """A VERDICT of the admission policy (P5): a scheduled (background)
    request blocked by user programs at night is not queued — the job is
    skipped, cleanly. ``queue["explain"]`` says who holds what. Callers turn
    it into their own clean-skip signal (HTTP 503 ``kind: skipped``,
    ``okuro gpu run`` exit 79)."""


@dataclass
class Lease:
    lease_id: str
    gpu_index: int
    model_id: str
    tier: str
    vram_gb: float
    state: str
    created_at: float
    heartbeat_at: float
    ttl_s: float
    caller: str = ""
    group_id: str = ""
    gpus: tuple = ()
    vram_by_gpu: dict = field(default_factory=dict)
    option: int = 0
    phase: str = READY
    in_flight: int = 0
    evictable: bool = False
    priority: str = INTERACTIVE
    exclusive: bool = False
    holder_pid: int = 0
    #: what the holder asked for (the booked ``vram_gb`` may be settled lower)
    planned_gb: float = 0.0
    settle: bool = False
    #: granted as a WHOLE GPU (exclusive at grant). Stays True after real-use
    #: booking drops ``exclusive`` (gpu_booking), so the lease can go back.
    whole: bool = False
    #: host RAM booked in the GPU runtimes' budget (the group's, on its primary)
    ram_gb: float = 0.0


_SCHEMA = """
CREATE TABLE IF NOT EXISTS leases (
    lease_id     TEXT PRIMARY KEY,
    gpu_index    INTEGER NOT NULL,
    model_id     TEXT NOT NULL,
    tier         TEXT NOT NULL,
    vram_gb      REAL NOT NULL,
    state        TEXT NOT NULL,
    created_at   REAL NOT NULL,
    heartbeat_at REAL NOT NULL,
    ttl_s        REAL NOT NULL,
    caller       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_leases_active ON leases(gpu_index, state);
-- state-first: every per-tick query that filters only on state='active' (reap,
-- active_leases, settle, the holder pass) searches the few live rows instead of
-- scanning the whole history; also serves state='evicted' (evicted_since)
CREATE INDEX IF NOT EXISTS idx_leases_state ON leases(state, gpu_index);
-- the wait estimate's per-model look-back (_typical_hold_s, every waiting
-- round): newest first, stops after _ETA_SAMPLES instead of reading all of a
-- model's history (a per-request churn left 100k+ rows for one model)
CREATE INDEX IF NOT EXISTS idx_leases_model ON leases(model_id, created_at);
CREATE TABLE IF NOT EXISTS lease_meta (
    lease_id  TEXT PRIMARY KEY,
    group_id  TEXT NOT NULL,
    phase     TEXT NOT NULL DEFAULT 'ready',
    evictable INTEGER NOT NULL DEFAULT 0,
    priority  TEXT NOT NULL DEFAULT 'interactive',
    last_used REAL NOT NULL DEFAULT 0,
    opt       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_lease_meta_group ON lease_meta(group_id);
CREATE TABLE IF NOT EXISTS lease_use (
    lease_id TEXT NOT NULL,
    pid      INTEGER NOT NULL,
    n        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lease_id, pid)
);
CREATE TABLE IF NOT EXISTS lease_queue (
    ticket_id   TEXT PRIMARY KEY,
    model_id    TEXT NOT NULL,
    priority    TEXT NOT NULL,
    rank        INTEGER NOT NULL,
    gpus        TEXT NOT NULL,
    options     TEXT NOT NULL,
    caller      TEXT NOT NULL DEFAULT '',
    pid         INTEGER NOT NULL DEFAULT 0,
    enqueued_at REAL NOT NULL,
    seen_at     REAL NOT NULL,
    reason      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS lease_holder (
    group_id   TEXT PRIMARY KEY,
    pid        INTEGER NOT NULL,
    dead_since REAL NOT NULL DEFAULT 0
);
-- one row per JOB a runtime lease ran (Broker.grow(job_key=...) -> its
-- booking shrank / the lease ended / the runtime went idle): the job-level
-- duration history the wait estimate reads for runtime holders
CREATE TABLE IF NOT EXISTS job_holds (
    lease_id   TEXT NOT NULL,
    job        TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at   REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (lease_id, started_at)
);
CREATE INDEX IF NOT EXISTS idx_job_holds_job ON job_holds(job, started_at);
CREATE INDEX IF NOT EXISTS idx_job_holds_open ON job_holds(ended_at, lease_id);
-- what the ledger retention folded out (Broker.prune_ledger): per model and
-- caller family, how many leases, the first start and the last use — so
-- "last used" / "history since" (ai_models.usage) read the same after a prune
CREATE TABLE IF NOT EXISTS lease_use_summary (
    model_id TEXT NOT NULL,
    caller   TEXT NOT NULL,
    n        INTEGER NOT NULL DEFAULT 0,
    first_at REAL NOT NULL,
    last_at  REAL NOT NULL,
    PRIMARY KEY (model_id, caller)
);
"""

#: Columns added to side tables after their first release (ALTER TABLE ADD
#: COLUMN is idempotent here: a present column is skipped).
_ADDED_COLUMNS = (
    ("lease_meta", "exclusive", "INTEGER NOT NULL DEFAULT 0"),
    ("lease_meta", "ended_at", "REAL NOT NULL DEFAULT 0"),
    ("lease_queue", "exclusive", "INTEGER NOT NULL DEFAULT 0"),
    # lease = real use (2026-09-30): what the holder ASKED for, and whether the
    # broker may book the lease at its MEASURED use while it is idle (settle)
    ("lease_meta", "planned_gb", "REAL NOT NULL DEFAULT 0"),
    ("lease_meta", "settle", "INTEGER NOT NULL DEFAULT 0"),
    ("lease_meta", "settled_at", "REAL NOT NULL DEFAULT 0"),
    # restart-clean (2026-09-30): the holder's process START TIME, so a dead
    # holder (or a pid the kernel reused) is recognised at once, not after the
    # heartbeat TTL. 0 = unknown (old rows, a pid on another host/namespace).
    ("lease_holder", "start_ticks", "INTEGER NOT NULL DEFAULT 0"),
    # real-use booking of whole-GPU leases (2026-10-02): granted exclusive —
    # survives the booking that sets ``exclusive`` to 0 while the client's
    # measured use is booked instead of the card
    ("lease_meta", "whole", "INTEGER NOT NULL DEFAULT 0"),
    # host RAM as a booked resource (2026-11-15): GB the holder needs in the
    # GPU runtimes' shared RAM budget (on a group's primary row), and what a
    # waiting ticket asks for
    ("lease_meta", "ram_gb", "REAL NOT NULL DEFAULT 0"),
    ("lease_queue", "ram_gb", "REAL NOT NULL DEFAULT 0"),
    # engine adoption (option C, 2026-11-15): the holder IS the engine process
    # (Broker.set_holder(engine=True)) — the lease outlives the process that
    # started the engine, so a GPU-owner restart re-attaches instead of
    # unloading; nobody heartbeating it for its TTL stops it (_reap_locked)
    ("lease_holder", "engine", "INTEGER NOT NULL DEFAULT 0"),
    # R4 (slotline step 2a): the lease's IDLE footprint (what it books with no
    # job open; 0 = not known yet: the booking before its first job), and
    # whether its runtime runs ONE job at a time (a ComfyUI: one prompt)
    ("lease_meta", "base_gb", "REAL NOT NULL DEFAULT 0"),
    ("lease_meta", "base_ram_gb", "REAL NOT NULL DEFAULT -1"),
    ("lease_meta", "serial", "INTEGER NOT NULL DEFAULT 0"),
    # every job is admitted by its WORK id with its own need (Σ open needs)
    ("job_holds", "work", "TEXT NOT NULL DEFAULT ''"),
    ("job_holds", "need_gb", "REAL NOT NULL DEFAULT 0"),
    ("job_holds", "ram_gb", "REAL NOT NULL DEFAULT 0"),
    # a waiting ticket that GROWS a lease group (a job start), not a new lease
    ("lease_queue", "grows", "TEXT NOT NULL DEFAULT ''"),
    # held_unused (step 2a): since when a lease books far above what its holder
    # uses with no job open, and whether that episode was flagged
    ("lease_meta", "unused_since", "REAL NOT NULL DEFAULT 0"),
    ("lease_meta", "unused_flagged", "INTEGER NOT NULL DEFAULT 0"),
    # idempotency (step 2a): the asker's request id — a retry after a lost
    # answer returns the grant it already got (a lease lives with its holder,
    # R8: a duplicate would never end). Kept as long as the lease row.
    ("lease_meta", "request_id", "TEXT NOT NULL DEFAULT ''"),
    # R3 (slotline step 3a): the measured profile a lease's samples belong to
    # (subject = model x runtime x job shape; '' = its model id) and its
    # placement key ('' = its cards) — profiles.placement_of
    ("lease_meta", "profile", "TEXT NOT NULL DEFAULT ''"),
    ("lease_meta", "profile_placement", "TEXT NOT NULL DEFAULT ''"),
    # R3 (step 3a review B1): only a run that COMPLETED may set or lower a
    # measured profile — how a job ended ('done' = cleanly, '' = unknown: a
    # safety-net end, the lease ending under it)
    ("job_holds", "outcome", "TEXT NOT NULL DEFAULT ''"),
    # the writing guard (owner rule 2026-11-20): the systemd unit(s) that sent
    # a waiting load or start (the door's caller lookup; several comma-joined
    # for a shared start) — a list run's own picture never holds the models
    # its run writes with off in the queue (_round)
    ("lease_queue", "caller_unit", "TEXT NOT NULL DEFAULT ''"),
    # F1 (owner 2026-11-23): a waiting load's work id and the TYPED code of what
    # keeps it out now — wait_reason.GPU_WRITING when only its own run's writing
    # does (_round); read by the run's job (writing_guard.held_works), never words
    ("lease_queue", "work", "TEXT NOT NULL DEFAULT ''"),
    ("lease_queue", "wait", "TEXT NOT NULL DEFAULT ''"),
)


def _default_db_path() -> Path:
    return Path(os.environ.get("OKURO_INFERENCE_DB", str(okuro_home() / "inference.db")))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return not _pid_gone(pid)


def proc_start_ticks(pid: int) -> Optional[int]:
    """The process's start time (clock ticks since boot, /proc/<pid>/stat
    field 22) — with the pid, an identity the kernel never reuses. None when
    the process does not exist here or /proc is unreadable."""
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
    except (OSError, ValueError):
        return None
    try:
        # comm (field 2) may contain spaces/parens: split after the last ')'
        return int(raw[raw.rindex(")") + 2:].split()[19])
    except (ValueError, IndexError):
        return None


_BOOT: list = []


def _boot_epoch() -> Optional[float]:
    """The boot time (epoch, /proc/stat ``btime``), read once; None off Linux."""
    if not _BOOT:
        val = None
        try:
            for line in Path("/proc/stat").read_text().splitlines():
                if line.startswith("btime "):
                    val = float(line.split()[1])
                    break
        except (OSError, ValueError, IndexError):
            val = None
        _BOOT.append(val)
    return _BOOT[0]


def _clk_tck() -> float:
    try:
        return float(os.sysconf("SC_CLK_TCK")) or 100.0
    except (ValueError, OSError, AttributeError):
        return 100.0


def _pid_gone(pid: int) -> bool:
    """True once ``pid`` no longer runs. A zombie counts as gone: its CUDA
    context died with it, only the parent has not reaped the exit status."""
    try:
        import psutil

        try:
            return psutil.Process(int(pid)).status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return True
    except Exception:  # noqa: BLE001 — no psutil, or no permission to read it
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return False


def default_stop_hook(pid: int) -> bool:
    """Stop an engine process for eviction: SIGTERM, grace, SIGKILL. True once gone.

    Never this process: an engine row pointing at our own pid is a broken
    record, not an engine we may kill. The broker itself never calls this
    with a bare pid: while it is the configured hook, an eviction stops its
    victim by identity through one pidfd (:func:`proc_signal.stop_process`)."""
    from okuro.inference import proc_signal

    if int(pid) == os.getpid():
        log.error("refusing to stop pid %s: it is this process", pid)
        return False
    ticks = proc_start_ticks(int(pid))
    if ticks is None:
        return True                     # nothing runs at that pid any more
    # identity read now and pinned by one pidfd for TERM → grace → KILL, so the
    # SIGKILL can never reach a process that got the pid during the grace
    return proc_signal.stop_process(int(pid), ticks=ticks, grace_s=_STOP_GRACE_S)


@dataclass
class _Ticket:
    ticket_id: str
    model_id: str
    priority: str
    rank: int
    opts: list  # [(original option index, {gpu: need_gb})]
    caller: str
    pid: int
    enqueued_at: float
    exclusive: bool = False
    ram_gb: float = 0.0
    #: a job start: the lease group it grows (its own booking and use are
    #: its own room), the work admitted, and whether it waits for the
    #: lease's job slot (serial: one open work at a time)
    grows: str = ""
    work: str = ""
    serial: bool = False
    #: the holder process of a NEW lease whose bytes may already be on the
    #: card (a running runtime booked at its next load): its use is its own
    holder_pid: int = 0
    #: a job start's host-RAM total for its group, capped at what the budget
    #: can ever give it (set by the round)
    ram_total: float = 0.0
    #: the asker's idempotency key: a retry with it returns the existing grant
    request_id: str = ""
    #: R3: the profile subject the lease's samples are learned under, and the
    #: profile placement of each option (by its original index)
    profile: str = ""
    placements: tuple = ()
    #: group -> (model id, why) the waiter reclaimer KEEPS for this wait (a
    #: request or WebSocket in flight, its starter's lease): the head waits
    #: for it, and its wait reason names it
    kept: dict = field(default_factory=dict)
    #: group -> (first, last) time the waiter reclaimer was asked to release it
    asked: dict = field(default_factory=dict)
    #: group -> what it was asked (RECLAIM_STOP / RECLAIM_FREE): while the ask
    #: is under way the unload planner counts it as going with that action
    acts: dict = field(default_factory=dict)
    #: the systemd unit that sent this load (a door's caller lookup, made
    #: before admission): while that unit writes prompts (writing_units), the
    #: models it writes with are never this load's victims (owner 2026-11-20)
    caller_unit: str = ""
    #: more senders: the units of every request a SHARED start is made for —
    #: an iterable, or a callable read again each round (requests join and
    #: leave while a start waits: Gate._waiting_units)
    caller_units: object = ()
    #: this round's senders (:meth:`units_now`, read once per round)
    unit_set: frozenset = frozenset()
    #: set by the round: ``(units, [model ids])`` the unload planner kept for
    #: those units' writing — its wait reason says so (_held_text)
    writing: tuple = ()
    #: set by the round (F1): only those units' writing keeps it out now — no
    #: plan with the models they write with left loaded, one with them gone
    #: (_plan_unload). Its wait is then typed wait_reason.GPU_WRITING
    writing_holds: bool = False

    @property
    def gpus(self) -> set[int]:
        return {g for _, o in self.opts for g in o}

    def units_now(self) -> frozenset:
        """Every unit this ticket is asked for, now (never raises)."""
        more = self.caller_units
        try:
            more = more() if callable(more) else more
            got = {str(u) for u in (more or ()) if u}
        except Exception:  # noqa: BLE001 — unreadable: only its own unit counts
            log.debug("ticket %s: its waiting units could not be read", self.ticket_id,
                      exc_info=True)
            got = set()
        if self.caller_unit:
            got.add(str(self.caller_unit))
        return frozenset(got)


@dataclass
class _Victim:
    group_id: str
    model_id: str
    pid: int
    lease_ids: list
    vram_by_gpu: dict
    #: the victim process's identity, read when it was picked (proc_signal)
    ticks: int = 0
    started_at: float = 0.0
    #: used within WARM_WINDOW_S when it was picked (R7 anti-thrash)
    warm: bool = False
    #: seconds since its last use when it was picked
    idle_s: float = 0.0
    #: ``{gpu: GB}`` its processes held when it was picked (the release is
    #: confirmed against this, R7); empty = unread (its booking is used)
    held: dict = field(default_factory=dict)


@dataclass
class _Round:
    lease: Optional[Lease] = None
    victims: list = field(default_factory=list)
    status: dict = field(default_factory=dict)
    #: {gpu: GB} held by processes outside okuro that block an exclusive grant
    foreign: dict = field(default_factory=dict)
    #: why each option was not granted (input of :meth:`Broker.explain`)
    detail: list = field(default_factory=list)
    #: ``[(gpu, group, model_id)]`` idle runtimes whose release would let this
    #: head waiter in (:attr:`Broker.waiter_reclaimer` decides and acts)
    reclaim: list = field(default_factory=list)


def _unshaped(subject: str) -> tuple:
    """``(job key without its shape,)`` of a shaped job subject
    (``runtime:x#comfy:y@1024x1024`` -> ``runtime:x#comfy:y``), else ``()``:
    the host-RAM samples learned before profiles were keyed without a shape,
    and a job's host RAM is mostly its models' weights, not its shape — so
    they are its RAM estimate until the shape is measured (else every
    ComfyUI job booked the 48 GB default on the first day). VRAM is not
    estimated this way: a never-measured ComfyUI shape books its card's
    reach (Runtime.load_plan)."""
    head, sep, rest = str(subject).partition("#")
    if not sep or "@" not in rest:
        return ()
    return (f"{head}#{rest.rsplit('@', 1)[0]}",)


def _normalise_options(options) -> list[dict[int, float]]:
    if isinstance(options, dict):
        options = [options]
    out = []
    for opt in options or []:
        o = getattr(opt, "option", opt)
        if callable(o):
            o = o()
        d = {int(g): float(v) for g, v in dict(o).items()}
        if d:
            out.append(d)
    return out


def _fmt_opt(opt: dict) -> str:
    return "+".join(f"gpu{g} {v:.1f} GB" for g, v in sorted(opt.items()))


class Broker:
    #: ``(gpu, [runtime model ids], why) -> {kept model id: why}``: releases
    #: idle managed runtimes for a head waiter by ``okuro gpu reclaim``'s rule
    #: (RuntimeManager.release_for_waiter, wired by the GPU owner). None: no
    #: runtime is released for a waiter here — the head waits for them (R6).
    waiter_reclaimer: Optional[Callable[[int, list, str], object]] = None
    #: ``(lease group id) -> object``: called once a job is admitted on that
    #: group, BEFORE admit_job returns (so before the job runs) — the GPU
    #: owner raises that runtime's host-RAM fence to its new booking (R9,
    #: GpuService.fence_on_grant). Its errors are logged, never raised.
    job_granted: Optional[Callable[[str], object]] = None

    def _job_granted(self, gid: str) -> None:
        hook = self.job_granted
        if hook is None:
            return
        try:
            hook(str(gid))
        except Exception:  # noqa: BLE001 — a fence error never fails or delays an admission
            log.exception("lease %s: host-RAM fence on grant failed (admission unaffected)", gid)

    def __init__(
        self,
        db_path: str | os.PathLike | None = None,
        *,
        gpu_totals: Optional[dict[int, float]] = None,
        gpu_reserves: Optional[dict[int, float]] = None,
        free_probe: Optional[Callable[[], dict[int, float]]] = None,
        headroom_gb: float = _DEFAULT_HEADROOM_GB,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        stop_hook: Optional[Callable[[int], bool]] = None,
        pid_alive: Optional[Callable[[int], bool]] = None,
        poll_s: float = _DEFAULT_POLL_S,
        vram_back_wait_s: float = _VRAM_BACK_WAIT_S,
        foreign_probe: Optional[Callable[[], dict[int, float]]] = None,
        process_probe: Optional[Callable[[], dict]] = None,
        foreign_evictor: Optional[Callable[[int, float], bool]] = None,
        exclusive_free_gb: float = _EXCLUSIVE_FREE_GB,
        holder_grace_s: float = _HOLDER_GRACE_S,
        proc_start: Optional[Callable[[int], Optional[int]]] = None,
        orphan_stop: Optional[Callable[[int], object]] = None,
        holder_probe: Optional[Callable[[], dict]] = None,
        policy=None,
        ram_budget: Optional[Callable[[], Optional[float]]] = None,
        proc_started_at: Optional[Callable[[int], Optional[float]]] = None,
        proc_cgroup: Optional[Callable[[int], Optional[str]]] = None,
        ram_resident: Optional[Callable[[str], Optional[float]]] = None,
    ):
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.headroom_gb = headroom_gb
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._gpu_totals = gpu_totals
        self._gpu_reserves = gpu_reserves
        self._gpu_cache: Optional[dict[int, dict]] = None
        self._free_probe = free_probe
        self._stop_hook = stop_hook or default_stop_hook
        self._pid_alive = pid_alive or _pid_alive
        self._poll_s = poll_s
        self._vram_back_wait_s = vram_back_wait_s
        self._foreign_probe = foreign_probe
        self._process_probe = process_probe
        self._foreign_evictor = foreign_evictor
        self.exclusive_free_gb = float(exclusive_free_gb)
        self.holder_grace_s = float(holder_grace_s)
        self._proc_start = proc_start or proc_start_ticks
        #: epoch start of a pid (engine registry identity: its row is written
        #: after the engine is healthy) — default engine_registry's reader
        self._proc_started_at = proc_started_at
        #: None = the default identity-checked signals (proc_signal); an
        #: injected hook is called only after the broker verified the identity
        self._orphan_stop = orphan_stop
        #: R7-part — ``remediator(key, fn) -> bool``: the GPU owner's
        #: remediation worker (serve() wires it; the broker itself no longer
        #: makes room after the fact — slotline step 2a)
        self.remediator: Optional[Callable[[str, Callable[[], object]], bool]] = None
        #: R1 — True on the ONE broker that decides (the one behind okuro-gpu's
        #: API, gpu_service.build_api). Any other broker forwards its
        #: admission calls to the owner serving its ledger (_owner_client).
        self.is_authority = False
        self._owner_probe: tuple[float, object] = (-1e18, None)
        #: ``pid -> cgroup path`` (/proc/<pid>/cgroup): a process of a lease's
        #: holder unit (a container's child, a wrapper's worker) is that
        #: lease's use, not unattributed (injectable; None = unknown)
        self._proc_cgroup = proc_cgroup
        #: P5 — ``{gpu: [holder row with class]}`` (gpu_truth) for the reason
        #: a request waits; default: one live classification, cached briefly
        self._holder_probe = holder_probe
        self._holders_cache: tuple[float, dict] = (0.0, {})
        #: P5 — the GPU owner's AdmissionPolicy (gpu_policy): alert by day,
        #: skip scheduled jobs blocked by user programs at night. None = wait.
        self.policy = policy
        #: class D — ``() -> GB`` of host RAM the leases may book together
        #: (None = no RAM admission). Default: the runtime slice's MemoryHigh;
        #: injected hardware (tests) carries no RAM budget unless given one.
        self._ram_budget = ram_budget
        self._ram_budget_cache: tuple[float, Optional[float]] = (-1e18, None)
        self._ram_book = None
        #: R9 — ``(group id) -> GB`` host RAM a lease group's holder really
        #: holds now (default: its cgroup's anon + shmem, gpu_peaks)
        self._ram_resident = ram_resident
        self.ensure_wal()
        with self._connect() as con:
            con.executescript(_SCHEMA)
            gpu_events.ensure_schema(con)     # the end path writes its event in its own txn
            con.executescript(writing_guard.SCHEMA)   # the guard's records, read in rounds
            for table, col, ddl in _ADDED_COLUMNS:
                have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    try:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                    except sqlite3.OperationalError:  # a concurrent process added it
                        pass
            con.execute("CREATE INDEX IF NOT EXISTS idx_lease_meta_request ON lease_meta(request_id) "
                        "WHERE request_id != ''")

    # ---- wake: an event, not the next poll ------------------------------
    @property
    def _wake_path(self) -> Path:
        return self.db_path.with_name(self.db_path.name + ".wake")

    def _wake_mark(self) -> int:
        try:
            return os.stat(self._wake_path).st_mtime_ns
        except OSError:
            return 0

    def _signal_wake(self) -> None:
        """Room may have been freed: every waiter, in every process, looks now."""
        try:
            with open(self._wake_path, "a"):
                pass
            os.utime(self._wake_path, None)
        except OSError:  # a missed wake costs one poll, nothing more
            pass

    def _nap(self, total: float, mark: int) -> None:
        """Sleep up to ``total`` s, back early when the wake file changed since
        ``mark`` (taken before the round, so an event during the round counts)."""
        slept = 0.0
        while slept < total:
            if self._wake_mark() != mark:
                return
            step = min(_WAKE_CHECK_S, total - slept)
            self._sleep(step)
            slept += step

    # ---- infra ---------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None → explicit BEGIN IMMEDIATE control.
        con = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=10, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        # WAL (set once on the file, ensure_wal): NORMAL is durable against
        # corruption there and skips an fsync per commit (okuro.db does the same)
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def ensure_wal(self) -> str:
        """Put the ledger's file in WAL mode — once; the mode is stored IN the
        file, so every connector (this broker, the engine registry, peaks,
        GPU events, the governor, the web's read-only readers) uses it from
        then on, old-release processes included. Returns the mode now.

        Why: in rollback-journal mode a reader blocks every writer's commit
        and a read that writes upgrades its lock; measured 2026-11-15, 92
        "database is locked" on one boot (queue_report's ticket cleanup 68,
        heartbeat 9, booking 7, reap 6) while status reads took 12-23 s. In
        WAL readers never block the writer nor the writer the readers. A
        switch another connection holds back (busy) is retried by the next
        Broker() and the GPU owner's housekeeping."""
        con = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=10)
        try:
            mode = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            if mode == "wal":
                return mode
            try:
                mode = str(con.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
            except sqlite3.OperationalError as exc:      # another connection holds it
                log.warning("inference ledger not switched to WAL yet (%s) — retried later", exc)
            if mode != "wal":
                log.warning("inference ledger journal mode is %s, not wal", mode)
            else:
                log.info("inference ledger %s switched to WAL", self.db_path)
            return mode
        finally:
            con.close()

    def checkpoint(self) -> dict:
        """One PASSIVE WAL checkpoint (never waits for a reader): bounds the
        -wal file between the automatic checkpoints. ``{busy, log, done}``
        pages, as the pragma reports them (consumed: ``busy=1`` means a reader
        held a snapshot and part of the log stays)."""
        con = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=10)
        try:
            row = con.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        finally:
            con.close()
        return {"busy": int(row[0]), "log": int(row[1]), "done": int(row[2])} if row else {}

    def _now(self) -> float:
        return self._clock()

    def _gpu_rows(self) -> dict[int, dict]:
        if self._gpu_cache is None:
            try:
                from okuro.capability import capabilities

                rows = capabilities().get("gpus", []) or []
            except Exception:  # noqa: BLE001 — no detection, no GPUs
                rows = []
            self._gpu_cache = {int(g["index"]): g for g in rows}
        return self._gpu_cache

    def _gpu_total(self, gpu_index: int) -> float:
        if self._gpu_totals is not None:
            return float(self._gpu_totals.get(gpu_index, 0.0))
        g = self._gpu_rows().get(gpu_index)
        return float(g["vram_gb"]) if g else 0.0

    def _gpu_reserve(self, gpu_index: int) -> float:
        """VRAM the ledger never books on this card (the desktop's share of a
        display GPU, ``capability.capabilities()['gpus'][i]['reserve_gb']``)."""
        if self._gpu_reserves is not None:
            return float(self._gpu_reserves.get(gpu_index, 0.0))
        if self._gpu_totals is not None:
            return 0.0  # explicitly injected hardware carries no reserve
        g = self._gpu_rows().get(gpu_index)
        return float(g.get("reserve_gb", 0) or 0) if g else 0.0

    def _gpu_capacity(self, gpu_index: int) -> float:
        return self._gpu_total(gpu_index) - self._gpu_reserve(gpu_index)

    def _probe_free(self) -> dict[int, float]:
        probe = self._free_probe
        if probe is None:
            from okuro.capability import gpu_memory_free

            probe = gpu_memory_free
        try:
            return {int(k): float(v) for k, v in (probe() or {}).items()}
        except Exception:  # noqa: BLE001 — an unreadable nvidia-smi is "unknown"
            return {}

    def _smi_free(self, gpu_index: int) -> Optional[float]:
        return self._probe_free().get(gpu_index)

    def _foreign_used(self) -> Optional[dict[int, Optional[float]]]:
        """GB held per GPU by compute processes (nvidia-smi compute apps).

        Read only for exclusive admission, when okuro itself holds nothing on
        the GPU — so every process counted here is outside okuro's ledger."""
        probe = self._foreign_probe
        try:
            if probe is not None:
                got = probe()
                return None if got is None else {
                    int(k): (None if v is None else float(v)) for k, v in got.items()}
            from okuro.system import nvml

            procs = nvml.processes()
            if procs is None:
                return None
            out: dict = {}
            for g, rows in procs.items():
                rows = [p for p in rows if "C" in str(p.get("type") or "C")]
                out[int(g)] = (None if any(p.get("used_known") is False for p in rows) else
                               round(sum(float(p.get("used_mb") or 0) for p in rows) / 1024, 3))
            return out
        except Exception:  # noqa: BLE001 — unreadable = UNKNOWN: a whole GPU waits (LB-3)
            log.debug("foreign process table unreadable", exc_info=True)
            return None

    # ---- host RAM (class D) ---------------------------------------------
    def ram_budget_gb(self) -> Optional[float]:
        """GB of host RAM every lease may book together, or None (no RAM
        admission: the slice is off, or injected hardware without a budget)."""
        if self._ram_budget is not None:
            try:
                got = self._ram_budget()
            except Exception:  # noqa: BLE001 — an unreadable budget: no RAM admission
                log.exception("host-RAM budget unreadable")
                return None
            return None if got is None else float(got)
        if self._gpu_totals is not None:
            return None
        at, cached = self._ram_budget_cache
        now = time.monotonic()
        if now - at < _RAM_BUDGET_TTL_S:
            return cached
        try:
            from okuro.inference.runtime_slice import budget

            b = budget()
            cached = float(b["high_gb"]) if b else None
        except Exception:  # noqa: BLE001 — a bad gpu.runtime_memory: no RAM admission
            log.exception("host-RAM budget (gpu.runtime_memory) unreadable")
            cached = None
        self._ram_budget_cache = (now, cached)
        return cached

    def ram_need(self, model_id: str, kind: str = "engine", *,
                 placement: Optional[str] = None, estimate: Optional[float] = None) -> float:
        """GB of host RAM a holder of ``model_id`` books (:meth:`ram_plan`)."""
        return self.ram_plan(model_id, kind, placement=placement, estimate=estimate)[0]

    def ram_plan(self, model_id: str, kind: str = "engine", *, placement: Optional[str] = None,
                 estimate: Optional[float] = None) -> tuple[float, str]:
        """``(GB, basis)`` of host RAM for ``model_id`` (R3/R9): its MEASURED
        host profile + margin; else the largest estimate (samples from before
        profiles, ``estimate``); else the default for ``kind`` (start 8 / job
        48 / engine 16 GB) — every non-measured value says "estimate"."""
        from okuro.inference.gpu_peaks import RAM_DEFAULT_GB
        from okuro.inference.profiles import HOST, booking

        plan = booking(self.profiles(), str(model_id), placement, HOST, estimate=estimate,
                       default=float(RAM_DEFAULT_GB.get(kind, RAM_DEFAULT_GB["job"])),
                       db_path=self.db_path, cap_gb=self.ram_budget_gb())
        return plan.gb, plan.basis

    # ---- R3: measured profiles ---------------------------------------------
    def profiles(self):
        """The measured profile store of this ledger (profiles.ProfileStore),
        or None when it cannot be opened (bookings use their estimates)."""
        from okuro.inference.profiles import store_for

        return store_for(self.db_path)

    def size_options(self, subject: str, options, *, placements: Optional[list] = None,
                     legacy: Iterable[str] = (), estimate_basis: str = "declared"
                     ) -> tuple[list[dict], list[str]]:
        """R3 — THE sizing of a new lease's placement options: each card of
        each option books ``subject``'s MEASURED profile there + margin; a
        card never measured books the largest estimate (a dry run, samples
        from before profiles, the option's own GB = the caller's estimate).
        ``placements`` = each option's profile placement (default: its
        cards). A learned size above a card's bookable VRAM books that VRAM
        (K7, profiles.booking ``cap_gb``); only the caller's own GB above it
        stays a never-fits. Returns ``(options, basis per option)``."""
        from okuro.inference.profiles import booking, device_of, placement_of

        store = self.profiles()
        out, why = [], []
        for i, opt in enumerate(_normalise_options(options)):
            place = (placements[i] if placements and i < len(placements) and placements[i]
                     else placement_of(opt))
            sized, bases = {}, []
            for g, est in opt.items():
                plan = booking(store, str(subject), place, device_of(g), estimate=float(est),
                               estimate_basis=estimate_basis, legacy=legacy,
                               db_path=self.db_path,
                               cap_gb=self._gpu_capacity(int(g)) - self.headroom_gb)
                sized[int(g)] = plan.gb if plan.gb > 0 else float(est)
                bases.append(f"gpu{int(g)} {plan.basis}")
            out.append(sized)
            why.append("; ".join(bases))
        return out, why

    def profile_of(self, lease_id: str) -> tuple[str, str]:
        """``(subject, placement)`` a lease group's samples are learned under:
        what it was acquired with (``profile=``), else its model id on its
        cards."""
        from okuro.inference.profiles import placement_of

        con = self._connect()
        try:
            gid, ids = self._group_of(con, lease_id)
            row = con.execute("SELECT l.model_id, m.profile, m.profile_placement FROM leases l "
                              "JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.lease_id=?",
                              (gid,)).fetchone()
            gpus = [int(r["gpu_index"]) for r in con.execute(
                "SELECT gpu_index FROM leases WHERE lease_id IN (SELECT lease_id FROM lease_meta "
                "WHERE group_id=?)", (gid,)).fetchall()]
        except sqlite3.OperationalError:
            return "", ""
        finally:
            con.close()
        if row is None:
            return "", ""
        return (str(row["profile"] or row["model_id"]),
                str(row["profile_placement"] or placement_of(gpus or [0])))

    def _ram_booked(self, con, *, live_at: Optional[float] = None) -> float:
        q = ("SELECT COALESCE(SUM(m.ram_gb), 0) FROM leases l JOIN lease_meta m "
             "ON m.lease_id=l.lease_id WHERE l.state='active'")
        args: tuple = ()
        if live_at is not None:
            q += " AND (? - l.heartbeat_at) <= l.ttl_s"
            args = (float(live_at),)
        try:
            return float(con.execute(q, args).fetchone()[0] or 0.0)
        except sqlite3.OperationalError:
            return 0.0

    def ram_report(self) -> dict:
        """``{budget_gb, booked_gb, free_gb, holders: [{model_id, ram_gb}]}`` —
        the GPU runtimes' shared host-RAM budget as admission sees it (a READ)."""
        budget = self.ram_budget_gb()
        con = self._connect()
        try:
            now = self._now()
            booked = self._ram_booked(con, live_at=now)
            rows = con.execute(
                "SELECT l.model_id, m.ram_gb FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                "WHERE l.state='active' AND (? - l.heartbeat_at) <= l.ttl_s AND m.ram_gb > 0 "
                "ORDER BY m.ram_gb DESC", (now,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
        return {"budget_gb": budget, "booked_gb": round(booked, 2),
                "free_gb": None if budget is None else round(budget - booked, 2),
                "holders": [{"model_id": r["model_id"], "ram_gb": round(float(r["ram_gb"]), 2)}
                            for r in rows]}

    def _ram_short(self, con, t: "_Ticket", ahead: list, *, need: Optional[float] = None,
                   exclude: str = "") -> Optional[dict]:
        """The RAM detail when ticket ``t`` does not fit the host-RAM budget,
        else None. Requests queued ahead (ANY GPU: RAM is one pool) count as
        booked — the RAM queue is global, FIFO like each GPU's. ``need`` = the
        total the grant books (a job start: its group's new total) and
        ``exclude`` = that group (its own booking is its room)."""
        need = float(t.ram_gb if need is None else need or 0.0)
        if need <= 1e-9:
            return None
        budget = self.ram_budget_gb()
        if budget is None:
            return None
        # R9 (step 3a): a need is booked AS MEASURED — never capped at what
        # the budget could give it. The cap (budget − other runtimes' starts)
        # admitted a job learned at 85.4 GB with 80.0 GB booked; it hit
        # MemoryMax and was killed mid-render (03:43:04, p0 S1-08). A need
        # that does not fit waits; a learned need above the whole budget books
        # the budget (it waits to run alone, profiles.booking cap_gb); only a
        # declared one above it is refused at once (admit_job / acquire).
        t.ram_total = need
        if not exclude:
            t.ram_gb = need                           # what a grant books
        booked = self._ram_booked(con) - (self._group_ram(con, exclude) if exclude else 0.0)
        queued = sum(float(r.get("ram_gb") or 0.0) for r in ahead)
        free = budget - booked - queued
        if need <= free + 1e-9:
            return None
        rows = con.execute(
            "SELECT l.model_id, m.ram_gb FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
            "WHERE l.state='active' AND m.ram_gb > 0 ORDER BY m.ram_gb DESC LIMIT 4").fetchall()
        held = ", ".join(f"{r['model_id']} {float(r['ram_gb']):.1f} GB" for r in rows)
        text = (f"host RAM: needs {need:.1f} GB, {max(0.0, free):.1f} GB of the {budget:.0f} GB "
                f"GPU-runtime budget left" + (f" (booked: {held})" if held else "")
                + (f"; {queued:.1f} GB asked by requests queued ahead" if queued > 1e-9 else ""))
        return {"blocked_by": "ram", "need_gb": round(need, 2), "free_gb": round(free, 2),
                "budget_gb": budget, "booked_gb": round(booked, 2),
                "queued_gb": round(queued, 2), "short_gb": round(need - free, 2), "text": text}

    def _group_ram(self, con, gid: str) -> float:
        try:
            return float(con.execute("SELECT COALESCE(SUM(m.ram_gb), 0) FROM leases l JOIN lease_meta m "
                                     "ON m.lease_id=l.lease_id WHERE l.state='active' "
                                     "AND m.group_id=?", (gid,)).fetchone()[0] or 0.0)
        except sqlite3.OperationalError:
            return 0.0

    def _ram_holder_gpus(self) -> set[int]:
        con = self._connect()
        try:
            return {int(r[0]) for r in con.execute(
                "SELECT DISTINCT l.gpu_index FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                "WHERE l.state='active' AND m.ram_gb > 0").fetchall()}
        except sqlite3.OperationalError:
            return set()
        finally:
            con.close()

    # ---- R7 anti-thrash: which idle tenant goes ---------------------------
    def _is_warm(self, last_used) -> bool:
        """Used within WARM_WINDOW_S (a model a writer calls every few
        seconds): evicted only when no option avoids it."""
        return self._now() - float(last_used or 0.0) < WARM_WINDOW_S

    def _plan_warm(self, con, victims: list, rts: list) -> bool:
        """An unload plan touches a tenant used within WARM_WINDOW_S: a warm
        engine victim, or a runtime last active that recently (owner D2: only
        an all-cold plan for one card goes before a split that fits now)."""
        return any(v.warm for v in victims) or any(
            self._is_warm(self._active_at(con, gid)) for _g, gid, _m, _a in rts)

    def _victim_rank(self) -> Callable:
        """Sort key of an idle victim row: cold before warm (R7 anti-thrash),
        then BURST before WARM tier, then least recently used."""
        def rank(r) -> tuple:
            return (self._is_warm(r["last_used"]), 0 if r["tier"] == BURST else 1,
                    float(r["last_used"] or 0.0))
        return rank

    def _active_at(self, con, gid: str) -> float:
        """When a lease group was last ACTIVE: its last use, or its last job's
        end (a runtime's jobs never touch its lease's last_used)."""
        row = con.execute(
            "SELECT MAX(COALESCE((SELECT MAX(last_used) FROM lease_meta WHERE group_id=?), 0), "
            "COALESCE((SELECT MAX(ended_at) FROM job_holds WHERE lease_id=?), 0))",
            (gid, gid)).fetchone()
        return float(row[0] or 0.0) if row else 0.0

    def _note_cold_cache_kept(self, con, t: "_Ticket", victims: list, plans: list, use,
                              now: float) -> None:
        """Soak counter (team-lead, step 4): a WARM engine is evicted while
        the idle cache of a COLD runtime on the same card — above its booking,
        last active WARM_WINDOW_S ago or more — would alone have let the head
        in through one of its options. That release (a /free, 4–22 s) is not
        chosen because an engine stop (< 1 s) runs now; ONE gpu_events row
        ``warm_evicted_cold_cache_kept`` (from_gb = warm GB evicted on that
        card, to_gb = the cache GB, the cache's idle seconds in detail) lets
        the soak count how often it would have helped. Never changes the
        decision."""
        if not use:
            return
        warm_cards = {g for v in victims if v.warm for g in v.vram_by_gpu}
        attributed: dict = {}
        for _pos, _victims, _rts, short in plans:
            if not short or len(short) != 1:
                continue                   # host RAM, or a shortfall on two cards
            (g, gap), = short.items()
            if g not in warm_cards:
                continue
            if g not in attributed:
                attributed[g] = self._attribution(con, g, use)[0]
            for gid, model in self._reclaimable_runtimes(con, g, exclude={t.grows}):
                booked, used, _known = (attributed[g].get(gid) or [0.0, 0.0, False])
                cache = float(used or 0.0) - float(booked or 0.0)
                idle_s = now - self._active_at(con, gid)
                if idle_s < WARM_WINDOW_S or cache < gap - 1e-9:
                    continue
                warm = [v for v in victims if v.warm and g in v.vram_by_gpu]
                warm_gb = sum(v.vram_by_gpu[g] for v in warm)
                gpu_events.insert(
                    con, "warm_evicted_cold_cache_kept", at=now, gpu=int(g),
                    subject=str(t.model_id), lease_id=gid, from_gb=round(warm_gb, 2),
                    to_gb=round(cache, 2),
                    detail=(f"evicted warm {', '.join(v.model_id for v in warm)} "
                            f"({warm_gb:.1f} GB on gpu{g}, idle "
                            f"{min(v.idle_s for v in warm):.0f} s) for {t.model_id}, "
                            f"{gap:.1f} GB short; {model} kept an idle cache of {cache:.1f} GB, "
                            f"idle {idle_s:.0f} s, that alone would have made it fit (a /free "
                            f"takes 4-22 s, an engine stop < 1 s)")[:500])
                log.info("warm %s evicted for %s while %s kept a cold %.1f GB cache that "
                         "alone would have made it fit", ", ".join(v.model_id for v in warm),
                         t.model_id, model, cache)
                return

    @staticmethod
    def _prune(victims: list, ok: Callable[[list], bool]) -> list:
        """Drop every picked victim the waiter does not need (``ok(rest)``
        still holds without it): the last one picked made it fit, an earlier
        one may be redundant beside it. Tried warmest first, so a warm victim
        is the one kept out when either could go."""
        keep = list(victims)
        for v in reversed(victims[:-1]):
            rest = [x for x in keep if x is not v]
            if rest and ok(rest):
                keep = rest
        return keep

    # ---- admission -----------------------------------------------------
    def _ledger_used(self, con: sqlite3.Connection, gpu_index: int, *,
                     standing: bool = True, live_at: Optional[float] = None) -> float:
        """GB the active leases on the GPU book. ``live_at`` (a read path that
        does not reap first): leases past their TTL at that time are not
        counted — the reap that marks them happens in a write path."""
        q = ("SELECT COALESCE(SUM(vram_gb), 0) AS used FROM leases "
             "WHERE gpu_index=? AND state='active'")
        args: tuple = (gpu_index,)
        if live_at is not None:
            q += " AND (? - heartbeat_at) <= ttl_s"
            args += (float(live_at),)
        if not standing:
            q += f" AND model_id NOT LIKE '{STANDING_PREFIX}%'"
        row = con.execute(q, args).fetchone()
        return float(row["used"])

    def _cgroup(self, pid: int) -> Optional[str]:
        """The cgroup (v2 path) of ``pid``, or None (gone, unreadable, not Linux)."""
        if self._proc_cgroup is not None:
            try:
                return self._proc_cgroup(int(pid))
            except Exception:  # noqa: BLE001 — unknown cgroup: matched by pid only
                return None
        if self._gpu_totals is not None or self._free_probe is not None:
            return None                       # injected hardware: no live process table
        try:
            for line in Path(f"/proc/{int(pid)}/cgroup").read_text().splitlines():
                if line.startswith("0::"):
                    path = line[3:].strip()
                    # a holder's own unit / container scope, never a shared parent
                    return path if path.endswith((".service", ".scope")) else None
        except (OSError, ValueError):
            return None
        return None

    def _use(self) -> Optional[dict[int, dict[int, Optional[float]]]]:
        """``{gpu: {pid: GB or None}}`` — every compute process's measured use
        (None = present, its use unreadable); None = the process table could
        not be read at all (unknown: admission WAITS — review LB-3). Injected
        hardware without a process probe has no process table: ``{}``."""
        probe = self._process_probe
        if probe is None and self._free_probe is not None:
            return {}                 # an injected card without its process table
        try:
            if probe is not None:
                raw = probe()
            else:
                from okuro.system import nvml

                procs = nvml.processes()
                raw = None if procs is None else {
                    g: [p for p in rows if "C" in str(p.get("type") or "C")]
                    for g, rows in procs.items()}
        except Exception:  # noqa: BLE001 — unreadable: unknown, never "no processes"
            log.debug("process table unreadable", exc_info=True)
            return None
        if raw is None:
            return None
        out: dict[int, dict[int, Optional[float]]] = {}
        for g, procs in raw.items():
            per = out.setdefault(int(g), {})
            for p in procs or []:
                try:
                    pid = int(p.get("pid") or 0)
                except (TypeError, ValueError):
                    continue
                if pid <= 0:
                    continue
                if p.get("used_known") is False or p.get("used_mb") is None:
                    per[pid] = None if pid not in per else per[pid]
                else:
                    per[pid] = (per.get(pid) or 0.0) + float(p["used_mb"]) / 1024
        return out

    def _attribution(self, con, gpu_index: int, use: dict, *, live_at: Optional[float] = None,
                     extra: Optional[dict] = None,
                     owner_of: Optional[dict] = None) -> tuple[dict, float]:
        """``({group: [booked, used, holder known]}, unattributed GB)`` on one card. A process
        is a group's when it is the group's holder or engine pid, or shares
        that holder's own unit / container cgroup; ``extra`` = ``{key: pid}``
        of holders not booked yet (a running runtime asking for its lease).
        A process of unknown use counts its group at its booking; an
        unattributed one of unknown use is covered by the measured free.
        ``owner_of`` (filled when given): ``{pid: group or None}`` of every
        process in the card's table (None = unattributed)."""
        q = ("SELECT l.lease_id, l.vram_gb, COALESCE(m.group_id, l.lease_id) AS gid FROM leases l "
             "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state='active' "
             "AND l.gpu_index=?")
        args: tuple = (int(gpu_index),)
        if live_at is not None:
            q += " AND (? - l.heartbeat_at) <= l.ttl_s"
            args += (float(live_at),)
        groups: dict[str, list] = {}
        members: dict[str, list] = {}
        for r in con.execute(q, args).fetchall():
            g = groups.setdefault(r["gid"], [0.0, 0.0])
            g[0] += float(r["vram_gb"])
            members.setdefault(r["gid"], []).append(r["lease_id"])
        holder: dict[int, str] = {}
        for gid in groups:
            try:
                h = con.execute("SELECT pid FROM lease_holder WHERE group_id=?", (gid,)).fetchone()
            except sqlite3.OperationalError:
                h = None
            if h is not None and int(h["pid"] or 0) > 0:
                holder.setdefault(int(h["pid"]), gid)
            ids = members[gid]
            try:
                for e in con.execute(f"SELECT pid FROM engines WHERE lease_id IN "
                                     f"({','.join('?' * len(ids))})", ids).fetchall():
                    holder.setdefault(int(e["pid"]), gid)
            except sqlite3.OperationalError:          # no engine registry on this db
                pass
        for key, pid in (extra or {}).items():
            groups.setdefault(key, [0.0, 0.0])
            holder.setdefault(int(pid), key)
        known = set(holder.values())
        for gid, g in groups.items():
            g.append(gid in known)                  # [booked, used, holder known]
        cg_of: dict[str, str] = {}
        if any(pid not in holder for pid in (use.get(int(gpu_index)) or {})):
            for pid, gid in holder.items():
                cg = self._cgroup(pid)
                if cg:
                    cg_of.setdefault(cg, gid)
        unattributed = 0.0
        for pid, gb in (use.get(int(gpu_index)) or {}).items():
            gid = holder.get(pid) or (cg_of.get(self._cgroup(pid) or "") if cg_of else None)
            if owner_of is not None:
                owner_of[int(pid)] = gid
            if gid is None:
                unattributed += float(gb or 0.0)
            elif gb is None:
                groups[gid][1] = max(groups[gid][1], groups[gid][0])
            else:
                groups[gid][1] += float(gb)
        return groups, unattributed

    def _available(self, con: sqlite3.Connection, gpu_index: int, *, smi: dict, use: dict,
                   exclude: str = "", live_at: Optional[float] = None,
                   holder_pid: int = 0, gone: Iterable[str] = (),
                   room: Optional[dict] = None, free_side: bool = True,
                   freed: Iterable[str] = ()) -> Optional[float]:
        """THE capacity function (R2): GB a request may be admitted at on this
        card now, or None when the card's memory cannot be read (unknown =
        WAIT, never room). ``min(capacity − Σ max(booked, used) of every other
        group − unattributed use, measured free + the asker's own use) −
        headroom``. ``exclude`` = the group a job start grows: its booking
        and its use are its own room (compare the result with its NEW total
        booking). ``holder_pid`` = a new lease's holder whose bytes are
        already on the card (counted as its own, never as foreign).

        The SAME function answers "if": ``gone`` = lease groups taken as
        gone (their booking off the ledger side, the bytes they hold back on
        the free side — what an eviction or their end gives), ``room`` =
        ``{pid: GB}`` of processes no lease names that are taken as gone
        (:meth:`_reach`). Both empty: the card as it is now. ``free_side=False``
        — the ledger side alone (a never-fits verdict: the measured free
        cannot tell bytes that stay from bytes that are about to go).
        ``freed`` = lease groups whose cache above their booking is taken as
        freed through their own port (an idle ComfyUI's /free, the unload
        planner): their booking stays, the bytes they use above it come back."""
        free = smi.get(int(gpu_index))
        if free is None or use is None:
            return None               # the card or its process table unread: wait
        extra = {"__asker__": int(holder_pid)} if holder_pid and not exclude else None
        owner_of: dict = {}
        groups, unattributed = self._attribution(con, gpu_index, use, live_at=live_at, extra=extra,
                                                 owner_of=owner_of)
        own = exclude or ("__asker__" if extra else "")
        gone = set(gone or ()) - {own}
        freed = set(freed or ()) - {own} - gone
        counted = sum((float(b) if gid in freed else max(b, u)) for gid, (b, u, k) in groups.items()
                      if gid != own and k and gid not in gone)
        # a group whose holder process is not known (no holder row, no engine
        # row yet) may be the owner of unattributed use: never counted twice
        holderless = sum(b for gid, (b, u, k) in groups.items()
                         if gid != own and not k and gid not in gone)
        own_used = float(groups.get(own, [0.0, 0.0, True])[1]) if own else 0.0
        # what a gone group gives back on the free side: the bytes its
        # processes hold in the card's table; a group none of whose processes
        # the table shows (no table — injected cards —, a load not on the card
        # yet) is taken at its booking, as the ledger side counts it
        seen = {gid for gid in owner_of.values() if gid is not None}
        back = sum(float(u) if (k and gid in seen) else float(b)
                   for gid, (b, u, k) in groups.items() if gid in gone)
        # a freed cache gives back what its processes use above the booking
        back += sum(max(0.0, float(u) - float(b)) for gid, (b, u, k) in groups.items()
                    if gid in freed and k and gid in seen)
        room_unattributed = 0.0
        procs = use.get(int(gpu_index)) or {}
        for pid, gb in (room or {}).items():
            if int(pid) in owner_of and owner_of[int(pid)] is not None:
                continue              # a group's process: that group's terms count it
            back += max(0.0, float(gb or 0.0))
            if int(pid) in owner_of:
                room_unattributed += float(procs.get(int(pid)) or 0.0)
        unattributed = max(0.0, unattributed - room_unattributed)
        # a gone group whose holder is unknown takes the unattributed bytes it
        # may own with it (up to its booking: the same absorption as above;
        # its booking is already back on the free side)
        unattributed -= min(unattributed, sum(b for gid, (b, u, k) in groups.items()
                                              if gid in gone and not k))
        ledger_view = self._gpu_capacity(int(gpu_index)) - counted - max(holderless, unattributed)
        if not free_side:
            return ledger_view - self.headroom_gb
        return min(ledger_view, float(free) + own_used + back) - self.headroom_gb

    def _reclaimable_runtimes(self, con, gpu_index: int, *, exclude: Iterable[str] = ()
                              ) -> list[tuple[str, str]]:
        """``[(group, model id)]`` — managed runtimes' leases on this card with
        no job open (``job_holds``), least recently used first: what
        ``okuro gpu reclaim`` may release for a head waiter (an idle runtime
        is stopped, an idle ComfyUI's cache above its booking freed through
        its own port — RuntimeManager.release_for_waiter decides, by
        ``Runtime.stop_blocker``). ``exclude`` = the asker's own group and the
        groups this wait was refused."""
        exclude = set(exclude)
        out: list[tuple[str, str]] = []
        # least recently ACTIVE (R7, step 4): a runtime's jobs never touch its
        # lease's last_used (the gpu0 ComfyUI's was 2.4 h old while it
        # rendered, 17 Nov), so its last job's end counts as its last use
        for r in con.execute(
                "SELECT DISTINCT m.group_id, l.model_id, MAX(m.last_used, COALESCE(("
                "SELECT MAX(j.ended_at) FROM job_holds j WHERE j.lease_id=m.group_id), 0)) "
                "AS active_at FROM leases l "
                "JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state='active' "
                "AND l.gpu_index=? AND l.model_id LIKE ? ORDER BY active_at ASC",
                (int(gpu_index), RUNTIME_PREFIX + "%")).fetchall():
            gid = r["group_id"]
            if gid in exclude or any(g == gid for g, _ in out) or self._open_works(con, gid):
                continue
            out.append((gid, str(r["model_id"])))
        return out

    def _cap_retry(self, con, job_key: str) -> bool:
        """Slotline step 3b: the job's last run ended ``cap_exceeded`` (a
        ComfyUI OOM past its hard cap — it needed more than its booking; the
        Make side reads that from ComfyUI's own error) and none completed
        since: its next admission books the card's reach (:meth:`need_plan`).
        The profile itself is never raised to the reach (profiles are
        high-water marks). Switch on only."""
        if not job_key:
            return False
        from okuro.inference import comfy_cap

        if not comfy_cap.enabled():
            return False
        try:
            row = con.execute("SELECT outcome FROM job_holds WHERE job=? AND ended_at > 0 "
                              "ORDER BY ended_at DESC LIMIT 1", (str(job_key),)).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None and str(row["outcome"] or "") == comfy_cap.CAP_EXCEEDED

    def _reach(self, con, gpu_index: int, *, smi: dict, use: dict, exclude: str = "",
               holder_pid: int = 0, ever: bool = False, verdict: bool = False,
               holders: Optional[Callable[[], dict]] = None) -> Optional[float]:
        """The most ONE request (``exclude`` = the group a job start grows,
        ``holder_pid`` = a new lease's holder) can be granted on this card —
        :meth:`_available` itself, with what okuro can take away taken away.
        None = the card unread.

        - default — the CAP of a runtime that offloads (a ComfyUI): EVERY
          okuro lease but a standing one is gone (it ends, is evicted or is
          released) — the cap binds only on what STAYS: the display and the
          desktop, unattributed bytes, standing leases, the reserve and the
          headroom. Never on another lease's booking: a ComfyUI has no hard
          cap (step 3b) and would run into it (R10 INV-1, main 3b0db608b). A
          busy or kept lease makes the head WAIT for it (R6), named.
        - ``ever`` — what one booking could ever get here (a card check, a
          runtime without its lease yet): the cap, and also every process
          the card's classification (gpu_truth, ``holders``) does not name as
          staying — a user program (the P5 policy waits for it and asks to
          close it), a governed tenant, a leased holder, a process not
          classified at all (unknown is never "stays").
        - ``verdict`` — ``ever`` on the ledger side alone: the never-fits
          verdict of a runtime that cannot offload (refused only when what
          stays, as counted, leaves no room)."""
        gone = {r["gid"] for r in con.execute(
            "SELECT DISTINCT COALESCE(m.group_id, l.lease_id) AS gid FROM leases l "
            "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state='active' "
            f"AND l.gpu_index=? AND l.model_id NOT LIKE '{STANDING_PREFIX}%' "
            f"AND l.tier != '{RESIDENT}'",                      # step 3a review C1: it stays
            (int(gpu_index),)).fetchall()}
        room: dict = {}
        if ever or verdict:
            from okuro.inference.gpu_truth import DESKTOP, LEASED, OKURO

            rows = ((holders or self._classified_holders)() or {}).get(int(gpu_index)) or []
            stays = set()
            for r in rows:
                try:
                    pid = int(r.get("pid") or 0)
                    gb = float(r.get("used_mb") or 0) / 1024
                except (TypeError, ValueError):
                    continue
                if r.get("class") in (DESKTOP, OKURO) or (
                        r.get("class") == LEASED and r.get("lease_kind") == "standing"):
                    stays.add(pid)
                elif pid > 0:
                    room[pid] = gb
            for pid, gb in ((use or {}).get(int(gpu_index)) or {}).items():
                if int(pid) not in stays and int(pid) not in room:
                    room[int(pid)] = float(gb or 0.0)
        return self._available(con, gpu_index, smi=smi, use=use, exclude=exclude,
                               holder_pid=holder_pid, gone=gone, room=room,
                               free_side=not verdict)

    def _admissible(self, con: sqlite3.Connection, gpu_index: int, *,
                    smi: Optional[dict] = None, live_at: Optional[float] = None,
                    use: Optional[dict] = None) -> Optional[float]:
        """:meth:`_available` for a new request (reports, the governor)."""
        return self._available(con, gpu_index,
                               smi=smi if smi is not None else self._probe_free(),
                               use=use if use is not None else self._use(), live_at=live_at)

    def reachable_gb(self, gpu_index: int, group: str = "") -> Optional[float]:
        """The most ONE booking on this card can be admitted at (GB), as the
        card is used now — :meth:`_reach`, i.e. the admission function
        :meth:`_available` itself (one capacity truth, hotfix 2026-11-17).
        ``group`` = the lease group whose next job asks (a ComfyUI's own
        lease): the cap its job is booked at — every idle okuro tenant okuro
        may evict gone. No group (a card check, a runtime without a lease
        yet): what any one booking could ever get here (``ever``). None when
        the card's use is unreadable.

        Why: a load that must offload anyway is booked AT the card. Measured
        2026-10-31: the display held 2.55 GB of a 2 GB reserve, MiniMax-H3's
        44.0 GB could never be admitted. Measured 2026-11-17 12:08: a second
        formula here (min(capacity − standing, total − what stays)) put the
        cap at 43.4 GB while admission, which also counts unattributed
        desktop use, could never grant more than ~43.1: the red film job
        waited forever and no eviction was tried ("nothing idle to unload")."""
        smi = self._probe_free()
        if smi.get(int(gpu_index)) is None or self._gpu_total(int(gpu_index)) <= 0:
            return None
        use = self._use()
        con = self._connect()
        try:
            top = self._reach(con, int(gpu_index), smi=smi, use=use, exclude=str(group or ""),
                              ever=not group)
        finally:
            con.close()
        return None if top is None else round(max(0.0, top), 2)

    # ---- R1: one authority ------------------------------------------------
    def _owner_client(self) -> Optional["_OwnerClient"]:
        """The GPU owner to ask, when this Broker is not it and an owner
        serves THIS ledger on its control socket (``/health`` names it);
        else None — this Broker decides (it is the owner's, or no owner runs
        here: an edition without GPU management, a test ledger). An owner
        seen once and silent now (it restarts) is still asked: the asker
        waits, it never decides on its own."""
        if self.is_authority or str(self.db_path) in _AUTHORITY_IN_PROCESS:
            return None              # okuro-gpu itself: every broker in it decides
        at, cached = self._owner_probe
        now = time.monotonic()
        if now - at < OWNER_PROBE_TTL_S and (cached is not None or at > 0):
            return cached
        client = None
        try:
            from okuro.inference.gpu_service import control_socket_path

            sock = control_socket_path()
            if os.path.exists(str(sock)):
                client = _OwnerClient.probe(sock, self.db_path, seen=cached is not None)
        except Exception:  # noqa: BLE001 — no owner found: decide here, as before
            log.debug("GPU owner probe failed", exc_info=True)
            client = cached
        self._owner_probe = (now, client)
        return client

    def acquire(self, model_id: str, options, **kw) -> Lease:
        """Grant a lease (see :meth:`_acquire`). A refusal — never fits, the
        caller's own deadline passed, the waiter went away — is written to
        the GPU event log (:mod:`gpu_events`) before it is raised: no other
        ledger keeps who was turned away. A Broker that is not the GPU owner's
        asks the owner instead of deciding (R1, :meth:`_owner_client`)."""
        owner = self._owner_client()
        if owner is not None:
            return owner.acquire(self, model_id, options, **kw)
        try:
            return self._acquire(model_id, options, **kw)
        except (BrokerSkipped, BrokerStillWaiting):
            raise          # recorded by the policy itself / a forwarded chunk, not a refusal
        except BrokerRejection as exc:
            if kw.get("opportunistic"):
                raise      # no free room now: not a refusal — the caller asks again later
            self._record_refusal(model_id, options, exc, kw.get("timeout_s"))
            raise

    def _record_refusal(self, model_id: str, options, exc: BrokerRejection, timeout_s) -> None:
        verdict = ("never fits" if isinstance(exc, BrokerNeverFits)
                   else "abandoned" if (getattr(exc, "queue", None) or {}).get("abandoned")
                   else "timed out" if isinstance(exc, BrokerTimeout) else "busy")
        gpus = _option_gpus(options)
        detail = f"{verdict}: {exc}"
        if timeout_s is not None and not isinstance(exc, BrokerNeverFits):
            detail += f"; caller_deadline_s={float(timeout_s):.0f}"
        gpu_events.record(self.db_path, "refused", gpu=gpus[0] if len(gpus) == 1 else None,
                          subject=str(model_id), detail=detail[:500])

    def _acquire(
        self,
        model_id: str,
        options,
        *,
        tier: str = BURST,
        priority: str = INTERACTIVE,
        caller: str = "",
        ttl_s: float = _DEFAULT_TTL_S,
        timeout_s: Optional[float] = None,
        poll_s: Optional[float] = None,
        evictable: bool = False,
        loading: bool = True,
        on_wait: Optional[Callable[[dict], None]] = None,
        exclusive: bool = False,
        holder_pid: Optional[int] = None,
        should_continue: Optional[Callable[[], bool]] = None,
        settle: bool = False,
        opportunistic: bool = False,
        patience_min_s: Optional[float] = None,
        ram_gb: Optional[float] = None,
        serial: bool = False,
        ticket_id: Optional[str] = None,
        enqueued_at: Optional[float] = None,
        chunk_s: Optional[float] = None,
        request_id: Optional[str] = None,
        profile: Optional[str] = None,
        placement=None,
        caller_units=None,
    ) -> Lease:
        """Wait in the queue until one placement option is granted.

        ``options`` — one ``{gpu_index: need_gb}`` dict or a list of them (best
        first); a multi-GPU option is granted as one lease group. The returned
        lease's ``option`` names which one. ``timeout_s=None`` (the default)
        — PATIENT: it waits until granted or until ``should_continue()``
        says the caller is gone (R6: nobody is refused). A number is the
        CALLER'S own deadline (``0`` evaluates once, still behind anyone
        already queued): :class:`BrokerTimeout` once it passes.
        :class:`BrokerNeverFits` at once when no option could fit even an
        empty GPU. ``loading=True`` starts the grant in the ``loading`` phase
        — call :meth:`mark_ready` once the engine is healthy. ``evictable=True``
        lets a waiter evict this lease while nothing is in flight on it (the
        holder must count requests with :meth:`begin_use` / :meth:`end_use`).

        ``exclusive=True`` asks for WHOLE GPUs: ``options`` is then a GPU index
        or a list of them (best first; any dict values are ignored), each
        booked at its full capacity. ``holder_pid`` names the process whose
        death releases the lease (and whose bytes already on the card count
        as the request's own). ``should_continue`` is polled between rounds;
        False (the caller hung up, its pid died) abandons the wait.

        ``opportunistic=True`` — take only room that is free NOW: one round,
        no eviction, no admission policy, no refusal record.

        ``ram_gb`` — host RAM the holder needs in the GPU runtimes' shared
        budget (class D). None: a runtime's lease books its learned start
        footprint; any other lease books none. ``serial`` — the runtime runs
        one job at a time (a ComfyUI): :meth:`admit_job` admits one open
        work at a time on it. ``ticket_id`` / ``enqueued_at`` / ``chunk_s``
        — a forwarded wait (R1): the ticket keeps its FIFO place across
        calls; a chunk without a grant raises :class:`BrokerStillWaiting`.
        ``request_id`` — the asker's idempotency key: a retry with the same
        key (its answer was lost) gets the grant it already has, never a
        second lease. ``profile`` / ``placement`` — the measured profile
        (R3) the owner learns this lease's samples under (default: the model
        id on its cards); size the options with :meth:`size_options`.
        ``caller_units`` — the systemd units this lease is asked for (a
        runtime's start: every request waiting on it; an iterable or a callable
        read again each round): while one of them writes prompts, the models it
        writes with are not this lease's victims (the writing guard).
        ``settle`` and ``patience_min_s`` are accepted and ignored (slotline
        step 2a: no booking follows real use after the fact)."""
        if tier not in _EVICT_ORDER:
            raise ValueError(f"unknown tier: {tier}")
        if priority not in _PRIORITY_RANK:
            raise ValueError(f"unknown priority: {priority}")
        if exclusive:
            opts = [{g: self._gpu_capacity(g)} for g in _exclusive_gpus(options)]
        else:
            opts = _normalise_options(options)
        if not opts:
            raise ValueError("acquire needs at least one placement option")
        if not exclusive and not str(model_id).startswith((RUNTIME_PREFIX, STANDING_PREFIX)) \
                and str(model_id) != OWN_COMFY_MODEL_ID:
            # R3, in ONE place for every caller: a lease books its MEASURED
            # profile per card (+ 1 GiB) — a size a caller typed is only an
            # estimate until then (STT's table, TTS's 8 GB, a tool's --vram:
            # p0 S1-10 / S1-13). A runtime's lease is its idle footprint (its
            # jobs are admitted on their own), so it is not sized here.
            pl = (list(placement) if isinstance(placement, (list, tuple))
                  else [placement] * len(opts) if placement else None)
            opts = self.size_options(str(profile or model_id), opts, placements=pl)[0]
        # Dead holders first, in autocommit, so the expiry survives even a
        # request that is refused before its first round.
        self.reap()
        if exclusive:
            feasible = [(i, o) for i, o in enumerate(opts)
                        if all(need > 0 for need in o.values())]
        else:
            feasible = [(i, o) for i, o in enumerate(opts)
                        if all(need <= self._gpu_capacity(g) - self.headroom_gb
                               for g, need in o.items())]
        if not feasible:
            raise BrokerNeverFits(
                f"{model_id}: can never fit — "
                + " | ".join(f"{_fmt_opt(o)} vs capacity "
                             + ", ".join(f"gpu{g} {self._gpu_capacity(g) - self.headroom_gb:.1f} GB"
                                         for g in sorted(o))
                             for o in opts),
                queue={"model_id": model_id, "reason": "larger than the GPU(s) even when empty"})
        if ram_gb is None:
            ram_gb = (self.ram_need(model_id + "@start", "start")
                      if str(model_id).startswith(RUNTIME_PREFIX) else 0.0)
        budget = self.ram_budget_gb() if float(ram_gb or 0) > 1e-9 else None
        if budget is not None and float(ram_gb) > float(budget) + 1e-9:
            raise BrokerNeverFits(
                f"{model_id}: host RAM: needs {float(ram_gb):.1f} GB, more than the whole "
                f"{float(budget):.0f} GB GPU-runtime budget — it can never run here",
                queue={"model_id": model_id, "blocked_by": "ram", "need_gb": round(float(ram_gb), 2),
                       "budget_gb": float(budget),
                       "reason": "host-RAM need above the GPU-runtime budget"})
        ticket = _Ticket(ticket_id=ticket_id or uuid.uuid4().hex[:12], model_id=model_id,
                         priority=priority, rank=_PRIORITY_RANK[priority], opts=feasible,
                         caller=caller, pid=os.getpid(),
                         enqueued_at=float(enqueued_at) if enqueued_at else self._now(),
                         exclusive=bool(exclusive), ram_gb=max(0.0, float(ram_gb or 0.0)),
                         serial=bool(serial), holder_pid=int(holder_pid or 0),
                         request_id=str(request_id or "")[:64], profile=str(profile or "")[:200],
                         placements=(tuple(str(x or "")[:80] for x in placement)
                                     if isinstance(placement, (list, tuple))
                                     else ((str(placement)[:80],) if placement else ())),
                         caller_units=(caller_units if callable(caller_units)
                                       else tuple(str(u) for u in (caller_units or ()) if u)))
        return self._wait_grant(ticket, timeout_s=timeout_s, poll_s=poll_s, on_wait=on_wait,
                                should_continue=should_continue, opportunistic=opportunistic,
                                chunk_s=chunk_s, grant=dict(tier=tier, ttl_s=ttl_s,
                                                            evictable=evictable, loading=loading,
                                                            holder_pid=holder_pid))

    def _wait_grant(self, ticket: "_Ticket", *, timeout_s: Optional[float], poll_s,
                    on_wait, should_continue, opportunistic: bool = False,
                    chunk_s: Optional[float] = None, grant: dict) -> Lease:
        """The one waiting loop of every admission (a new lease, a job start):
        rounds until granted; between rounds the waiter naps until a wake or
        its poll. Patient (``timeout_s`` None) = no deadline at all."""
        model_id, priority = ticket.model_id, ticket.priority
        st = self._wait_state(ticket.ticket_id)
        ticket.kept, ticket.asked, ticket.acts = st["kept"], st["asked"], st["acts"]
        patient = timeout_s is None
        deadline = None if patient else ticket.enqueued_at + max(0.0, float(timeout_s))
        chunk_end = None if not chunk_s else self._now() + float(chunk_s)
        poll = self._poll_s if poll_s is None else float(poll_s)
        ended = "no grant"
        keep = False
        try:
            while True:
                if should_continue is not None and not should_continue():
                    # a waiter that already left is never granted — not even
                    # by the round that would now find it room (todo fb0f0ad7:
                    # a paused shot was admitted 7 min after its Pause)
                    ended = "the caller went away"
                    raise BrokerTimeout(f"{model_id}: the waiter went away",
                                        queue={"model_id": model_id, "abandoned": True,
                                               "ticket_id": ticket.ticket_id})
                mark = self._wake_mark()  # before the round: an event during it counts
                rnd = self._round(ticket, evict=not opportunistic, keep_ticket=not opportunistic,
                                  **grant)
                if rnd.status.get("never_fits"):
                    ended = "it can never fit beside what stays on its card"
                    raise BrokerNeverFits(f"{model_id}: can never fit — {rnd.status.get('reason')}",
                                          queue=dict(rnd.status))
                if rnd.status.get("gone"):
                    ended = ""
                    raise BrokerRejection(f"{model_id}: {rnd.status.get('reason')}",
                                          queue=dict(rnd.status))
                if rnd.lease is not None:
                    ended = ""
                    if self.policy is not None and not opportunistic:
                        self._policy_call(self.policy.granted, model_id)
                    return rnd.lease
                if opportunistic:
                    ended = ""
                    raise BrokerRejection(
                        f"{model_id}: no free room for it right now — {rnd.status.get('reason')}",
                        queue=dict(rnd.status, opportunistic=True))
                if rnd.victims:
                    # ONE plan (placement B step 1): its runtimes are asked
                    # first — a runtime the reclaimer keeps means the plan does
                    # not make the room, so its engines are not evicted for it
                    if rnd.reclaim and self._reclaim_for(ticket, rnd.reclaim):
                        self._unmark_victims(rnd.victims)
                        continue  # re-plan without what was kept
                    self._evict(rnd.victims)
                    continue  # re-evaluate against a fresh nvidia-smi reading
                if rnd.foreign and self._free_foreign(rnd.foreign):
                    continue  # a governed tenant freed VRAM: re-evaluate now
                if rnd.reclaim:
                    self._reclaim_for(ticket, rnd.reclaim)   # acts on its own threads
                explain = self.explain(ticket, rnd.detail)
                rnd.status["explain"] = explain
                if explain.get("text") and explain["text"] != rnd.status.get("reason"):
                    rnd.status["reason"] = explain["text"] + (rnd.status.get("held") or "")
                    self._set_ticket_reason(ticket.ticket_id, rnd.status["reason"])
                if self.policy is not None and self._policy_call(
                        self.policy.decide, job=model_id, priority=priority, explain=explain,
                        waited_s=self._now() - ticket.enqueued_at,
                        can_wait=patient or float(timeout_s) > 0) == "skip":
                    ended = ""
                    raise BrokerSkipped(self.policy.skip_message(model_id, explain),
                                        queue=dict(rnd.status, skipped=True))
                if should_continue is not None and not should_continue():
                    ended = "the caller went away"
                    raise BrokerTimeout(f"{model_id}: the waiter went away",
                                        queue=dict(rnd.status, abandoned=True))
                now = self._now()
                status = dict(rnd.status, waited_s=round(now - ticket.enqueued_at, 1),
                              ticket_id=ticket.ticket_id, enqueued_at=ticket.enqueued_at)
                if deadline is not None and now >= deadline:
                    ended = f"its caller's {float(timeout_s):.0f} s deadline passed"
                    if timeout_s > 0:
                        raise BrokerTimeout(
                            f"{model_id}: waited {now - ticket.enqueued_at:.0f}s in the GPU queue "
                            f"without a grant (its caller's {float(timeout_s):.0f} s deadline) — "
                            f"{status.get('reason')}" + _waited_for(status, False), queue=status)
                    raise BrokerRejection(f"{model_id}: {status.get('reason')}", queue=status)
                if chunk_end is not None and now >= chunk_end:
                    ended, keep = "", True       # the asker calls again: its place is kept
                    raise BrokerStillWaiting(f"{model_id}: still waiting — {status.get('reason')}",
                                             queue=status)
                if on_wait is not None:
                    try:
                        on_wait(status)
                    except Exception:  # noqa: BLE001 — a status callback never stops a wait
                        pass
                limit = [poll]
                if deadline is not None:
                    limit.append(deadline - now)
                if chunk_end is not None:
                    limit.append(chunk_end - now)
                self._nap(max(0.0, min(limit)), mark)
        finally:
            if not keep:
                self._drop_ticket(ticket.ticket_id)
                self._waits.pop(ticket.ticket_id, None)
            if ended and self.policy is not None:
                self._policy_call(self.policy.ended, model_id, ended)

    def _wait_state(self, ticket_id: str) -> dict:
        """``{"kept", "asked", "seen"}`` of one wait, keyed by its ticket id:
        a forwarded wait (R1) builds a new _Ticket for every chunk, its
        reclaim state must outlive them (review B5). Entries not seen for an
        hour are dropped (their asker went away mid-wait)."""
        now = self._now()
        waits = self._waits
        if len(waits) > 64:
            for k in [k for k, v in list(waits.items()) if now - v["seen"] > 3600.0]:
                waits.pop(k, None)
        st = waits.setdefault(str(ticket_id), {"kept": {}, "asked": {}, "acts": {}, "seen": now})
        st.setdefault("acts", {})
        st["seen"] = now
        return st

    @property
    def _freed_at(self) -> dict:
        """``{group: when}`` a runtime's cache free for a head was answered
        (:meth:`book_idle`) — only HALF of "carried out" (see
        :meth:`_release_carried_out`)."""
        return self.__dict__.setdefault("_freed_at_store", {})

    def _release_carried_out(self, con, gid: str, use, asked_last: float) -> bool:
        """A runtime asked to go for a head that has CARRIED its release out
        and keeps its lease by design (step 4 review N2/B2) — never named
        "stalled". Both must hold: its cache free was answered after the LAST
        ask (:meth:`book_idle`; a stop never keeps the lease, so a runtime
        still holding one after a stop was asked is stalled), AND it measurably
        gives nothing more — no host RAM booked above its idle footprint, its
        VRAM at most its booking + _CACHE_BAR_GB. A free answered that gave
        nothing back (step-3a review B4) or only part of it is still a release
        the head waits for. Unknown is never done."""
        if self._freed_at.get(gid, 0.0) < asked_last:
            return False
        try:
            row = con.execute("SELECT l.gpu_index FROM leases l JOIN lease_meta m ON "
                              "m.lease_id=l.lease_id WHERE m.group_id=? AND l.state='active' "
                              "LIMIT 1", (gid,)).fetchone()
            if row is None:
                return True                       # gone: it holds nothing any more
            _base_vram, base_ram = self._base(con, gid)
            if self._group_ram(con, gid) > max(0.0, float(base_ram or 0.0)) + _CACHE_EPS_GB:
                return False                      # host RAM cache still booked
            if use is None or (self._process_probe is None and self._free_probe is not None):
                return False                      # unread, or injected hardware without a table
            booked, used, _known = (self._attribution(con, int(row["gpu_index"]), use)[0]
                                    .get(gid) or [0.0, None, False])
        except sqlite3.OperationalError:
            return False
        return used is not None and float(used) <= float(booked or 0.0) + _CACHE_BAR_GB

    @property
    def _waits(self) -> dict:
        return self.__dict__.setdefault("_waits_store", {})

    def _reclaim_for(self, ticket: "_Ticket", picked: list) -> set:
        """Ask the waiter reclaimer to release ``picked`` idle runtimes
        (``[(gpu, group, model id, action)]``, action RECLAIM_STOP or
        RECLAIM_FREE as the unload planner chose it) for ``ticket``, the head
        waiter on their card; per card ``{model id: action}``. What it keeps
        (a request or WebSocket in flight, …) is recorded with its reason: the
        head WAITS for it (R6) and its wait reason names it
        (:meth:`_held_text`) — it never counts as staying in the cap. Each
        runtime is asked again at most every RECLAIM_RETRY_S. Returns the
        groups kept by this ask."""
        now = self._now()
        by_gpu: dict[int, list] = {}
        for g, gid, model, act in picked:
            first = (ticket.asked.get(gid) or (now, now))[0]
            ticket.asked[gid] = (first, now)
            ticket.acts[gid] = act
            by_gpu.setdefault(int(g), []).append((gid, model, act))
        kept: set = set()
        for g, rows in sorted(by_gpu.items()):
            why = f"{ticket.model_id} waits at the head of the queue (gpu{g} or host RAM)"
            try:
                got = self.waiter_reclaimer(g, {m: a for _, m, a in rows}, why) or ()
            except Exception:  # noqa: BLE001 — a failing release: named, waited for
                log.exception("waiter reclaim on gpu%s failed", g)
                got = {m: "its release failed" for _, m, _ in rows}
            why_of = dict(got) if isinstance(got, dict) else {
                m: "busy (okuro gpu reclaim's rule keeps it)" for m in got}
            for gid, m, _act in rows:
                if m in why_of:
                    ticket.kept[gid] = (m, str(why_of[m]))
                    kept.add(gid)
                else:
                    ticket.kept.pop(gid, None)
        return kept

    def _unmark_victims(self, victims: list) -> None:
        """A plan's engines marked EVICTING by its round go back to READY —
        the plan did not go ahead (a runtime of it was kept)."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            for v in victims:
                con.execute("UPDATE lease_meta SET phase=? WHERE group_id=? AND phase=?",
                            (READY, v.group_id, EVICTING))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
            self._evicting_now.difference_update(v.group_id for v in victims)

    def _recently_asked(self, t: "_Ticket") -> set:
        now = self._now()
        return {gid for gid, (_first, last) in t.asked.items() if now - last < RECLAIM_RETRY_S}

    def _held_text(self, con, t: "_Ticket", gpus: Optional[Iterable[int]] = None,
                   use=None) -> str:
        """``"; waits for X: why; release of Y stalled …"`` — the runtimes a
        head waits for on ``gpus`` (any card: host RAM): kept by reclaim's
        rule, or asked to go RECLAIM_WAIT_S ago and still holding."""
        now = self._now()
        gpus = None if gpus is None else {int(g) for g in gpus}
        parts = []
        kept = set(t.writing[1]) if t.writing else set()
        if kept:
            units, models = " and ".join(t.writing[0]), ", ".join(t.writing[1])
            parts.append(f"waits until {units} has written its prompts: the models it writes "
                         f"with ({models}) are not unloaded for its own pictures before every "
                         f"prompt is written (owner rule 2026-11-20)")
        for gid, (first, _last) in sorted(t.asked.items()):
            row = con.execute("SELECT l.model_id, l.gpu_index FROM leases l JOIN lease_meta m "
                              "ON m.lease_id=l.lease_id WHERE m.group_id=? AND l.state='active' "
                              "LIMIT 1", (gid,)).fetchone()
            if row is None or (gpus is not None and int(row["gpu_index"]) not in gpus):
                continue
            if gid in t.kept:
                parts.append(f"waits for {t.kept[gid][0]}: {t.kept[gid][1]}")
            elif now - first >= RECLAIM_WAIT_S and not self._release_carried_out(
                    con, gid, use, t.asked[gid][1]):
                parts.append(f"release of {row['model_id']} asked {now - first:.0f} s ago, still "
                             f"holding its lease (stalled) — waits for it")
        if gpus:
            # every other lease the cap counts as movable that still holds the
            # card: the head waits for it (R6) — named, largest first. Never an
            # ALWAYS-LOADED tenant (S3, owner 2026-11-23): a standing lease, a
            # RESIDENT one (gpu_hold: okuro-embed, held for its process's
            # lifetime) or a PINNED engine neither ends nor goes idle for a waiter
            q = ",".join("?" * len(gpus))
            for r in con.execute(
                    "SELECT COALESCE(m.group_id, l.lease_id) AS gid, l.model_id, l.vram_gb FROM leases l "
                    "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state='active' "
                    f"AND l.gpu_index IN ({q}) AND l.model_id NOT LIKE '{STANDING_PREFIX}%' "
                    f"AND l.tier NOT IN ('{RESIDENT}', '{PINNED}') "
                    "ORDER BY l.vram_gb DESC LIMIT 4", sorted(gpus)).fetchall():
                if r["gid"] in (t.grows, *t.asked) or lease_bundle(r["model_id"]) in kept:
                    continue
                parts.append(f"waits for {r['model_id']} ({float(r['vram_gb']):.1f} GB booked) "
                             f"to end or go idle")
        return ("; " + "; ".join(parts)) if parts else ""

    @staticmethod
    def _policy_call(fn, *args, **kw):
        """A policy failure never changes admission: it waits as before."""
        try:
            return fn(*args, **kw)
        except Exception:  # noqa: BLE001
            log.exception("admission policy failed")
            return None

    def request(self, model_id: str, vram_gb: float, gpu_index: int, *, tier: str = BURST,
                caller: str = "", ttl_s: float = _DEFAULT_TTL_S, evictable: bool = False,
                holder_pid: Optional[int] = None, settle: bool = False) -> Lease:
        """ONE admission round on ``gpu_index`` (a caller deadline of 0): for
        tests and diagnostics only. No okuro caller asks this way any more
        (R6, slotline step 2a: a busy GPU is waited for — :meth:`acquire`)."""
        return self.acquire(model_id, [{gpu_index: vram_gb}], tier=tier, caller=caller,
                            ttl_s=ttl_s, timeout_s=0.0, evictable=evictable, loading=False,
                            holder_pid=holder_pid)

    def adopt(self, model_id: str, gpu_index: int, vram_gb: float, *, caller: str,
              holder_pid: int, tier: str = BURST, ttl_s: float = _DEFAULT_TTL_S,
              settle: bool = False) -> Lease:
        """Book VRAM an okuro-started process ALREADY holds, without admission.

        For okuro's own server processes that outlived the lease they were
        started under (their launcher exited, so its heartbeat stopped): the
        bytes are on the card whatever the ledger says, so an admission round
        would only refuse to see them. The lease is tied to ``holder_pid``
        (released once that process is gone) and must be heartbeated by the
        caller like any other. Only the GPU owner (governor) calls this.
        """
        now = self._now()
        gid = uuid.uuid4().hex[:12]
        with self._connect() as con:
            con.execute(
                "INSERT INTO leases (lease_id, gpu_index, model_id, tier, vram_gb, state, "
                "created_at, heartbeat_at, ttl_s, caller) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (gid, int(gpu_index), model_id, tier, float(vram_gb), "active", now, now,
                 float(ttl_s), caller))
            con.execute(
                "INSERT OR REPLACE INTO lease_meta (lease_id, group_id, phase, evictable, priority, "
                "last_used, opt, exclusive, planned_gb, settle, settled_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (gid, gid, READY, 0, INTERACTIVE, now, 0, 0, float(vram_gb), int(bool(settle)), now))
            self._put_holder(con, gid, int(holder_pid))
            con.execute("UPDATE lease_meta SET base_gb=? WHERE lease_id=?", (float(vram_gb), gid))
            self._one_lease_per_runtime(con, model_id, keep=gid, now=now)
        log.info("adopted %.1f GB on gpu%s for %s (pid %s)", vram_gb, gpu_index, model_id,
                 holder_pid)
        # the bytes are on the card whatever the ledger says: a record, never an
        # admission (and never a growth made room for after the fact — step 2a;
        # admission counts max(booked, used) of every holder, R2)
        return self.get_lease(gid)  # type: ignore[return-value]

    def _holder_pid(self, con, group_id: str) -> Optional[int]:
        """The process that holds a lease group's VRAM: its ``lease_holder``
        pid, else the engine registry pid of any member."""
        try:
            row = con.execute("SELECT pid FROM lease_holder WHERE group_id=?",
                              (group_id,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row and int(row["pid"] or 0) > 0 and self._pid_alive(int(row["pid"])):
            return int(row["pid"])
        ids = [r["lease_id"] for r in con.execute(
            "SELECT lease_id FROM lease_meta WHERE group_id=?", (group_id,)).fetchall()]
        return self._group_pid(con, ids)

    # ---- job admission (R4, slotline step 2a) ----------------------------
    def _open_works(self, con, gid: str) -> list[dict]:
        try:
            return [dict(r) for r in con.execute(
                "SELECT job, work, started_at, need_gb, ram_gb FROM job_holds "
                "WHERE lease_id=? AND ended_at=0 ORDER BY started_at", (gid,)).fetchall()]
        except sqlite3.OperationalError:
            return []

    def _base(self, con, gid: str) -> tuple[float, float]:
        """``(VRAM GB, host-RAM GB)`` the group books with NO job open — its
        idle footprint: what it was granted / adopted at; a lease from before
        step 2a: its booking when its first job here was admitted; host RAM of
        a runtime unknown: its learned start footprint."""
        row = con.execute("SELECT l.vram_gb, l.model_id, m.base_gb, m.base_ram_gb, m.ram_gb "
                          "FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                          "WHERE l.lease_id=?", (gid,)).fetchone()
        if row is None:
            return 0.0, 0.0
        vram = float(row["base_gb"] or 0) if float(row["base_gb"] or 0) > 0 else float(row["vram_gb"])
        ram = float(row["base_ram_gb"]) if row["base_ram_gb"] is not None and \
            float(row["base_ram_gb"]) >= 0 else None
        if ram is None:
            ram = (self.ram_need(str(row["model_id"]) + "@start", "start")
                   if str(row["model_id"]).startswith(RUNTIME_PREFIX) and self.ram_budget_gb()
                   is not None else float(row["ram_gb"] or 0))
        return vram, ram

    def need_for(self, model_id: str, job_key: str = "", *, declared_gb: Optional[float] = None,
                 ram_gb: Optional[float] = None, gpu: Optional[int] = None,
                 serial: bool = False, group: str = "") -> tuple[float, float]:
        """THE need of one job (R3/R4): ``(VRAM GB, host-RAM GB)``."""
        vram, ram, _why = self.need_plan(model_id, job_key, declared_gb=declared_gb,
                                         ram_gb=ram_gb, gpu=gpu, serial=serial, group=group)
        return vram, ram

    def need_plan(self, model_id: str, job_key: str = "", *, declared_gb: Optional[float] = None,
                  ram_gb: Optional[float] = None, gpu: Optional[int] = None,
                  serial: bool = False, group: str = "") -> tuple[float, float, str]:
        """``(VRAM GB, host-RAM GB, basis)`` of one job, from its MEASURED
        profile (subject ``job_key`` or the model, placement = its card): the
        measured peak + margin beats anything a caller declares (p0 S1-10);
        until measured, the largest estimate — the declared size, samples
        from before profiles — flagged "estimate". Host RAM for a runtime's
        job (a RAM budget exists): measured, else ``ram_gb`` / earlier
        samples (a shaped job: also those of its job key without the shape,
        :func:`_unshaped`), else the 48 GB job default. A serial runtime (ComfyUI
        offloads what does not fit) is never booked above what its card can
        ever admit (:meth:`reachable_gb` for its lease ``group`` — the same
        number the round caps it at)."""
        from okuro.inference.gpu_peaks import RAM_DEFAULT_GB
        from okuro.inference.profiles import HOST, booking, device_of, placement_of

        subject = str(job_key or model_id)
        place = placement_of([gpu]) if gpu is not None else None
        store = self.profiles()
        declared = max(0.0, float(declared_gb or 0.0))
        why = []
        vram = declared
        if gpu is not None:
            # K7 inside the one rule: a profile above the card books the card (it
            # ran at the card's limit); only a DECLARED size above it never fits
            plan = booking(store, subject, place, device_of(gpu), estimate=declared,
                           db_path=self.db_path,
                           cap_gb=self._gpu_capacity(int(gpu)) - self.headroom_gb)
            if plan.source != "none":
                vram = plan.gb
            why.append(f"VRAM {plan.basis}")
            from okuro.inference import comfy_cap

            retry = False
            if serial and group and comfy_cap.enabled():
                # slotline step 3b: its last run hit its hard cap — it books the reach
                con = self._connect()
                try:
                    retry = self._cap_retry(con, subject)
                finally:
                    con.close()
            if serial and (vram > declared + 1e-9 or retry):
                try:
                    reach = self.reachable_gb(int(gpu), group=str(group or ""))
                except Exception:  # noqa: BLE001 — an unreadable card: as measured
                    reach = None
                if retry and reach is not None:
                    why.append(f"its last run hit its cap: booked at the card's reach {reach:.1f} GB")
                    vram = reach
                elif reach is not None and vram > reach:
                    why.append(f"capped at the card's reach {reach:.1f} GB (it offloads)")
                    vram = reach
        ram = 0.0
        runtime_ram = str(model_id).startswith(RUNTIME_PREFIX) and self.ram_budget_gb() is not None
        if runtime_ram or ram_gb is not None:
            # R9 + K7: a learned need above the whole budget books the budget
            # (the job ran there: it waits until it is alone); only a DECLARED
            # need above it is refused at once (admit_job)
            plan = booking(store, subject, place, HOST,
                           estimate=None if ram_gb is None else max(0.0, float(ram_gb)),
                           default=float(RAM_DEFAULT_GB["job"]) if runtime_ram else None,
                           db_path=self.db_path, cap_gb=self.ram_budget_gb(),
                           legacy=_unshaped(subject))
            ram = plan.gb
            why.append(f"host RAM {plan.basis}")
        return vram, ram, "; ".join(why)

    def admit_job(self, lease_id: str, work: str, *, need_gb: float, ram_gb: Optional[float] = None,
                  job_key: str = "", job: str = "", priority: str = INTERACTIVE, caller: str = "",
                  timeout_s: Optional[float] = None, poll_s: Optional[float] = None,
                  on_wait: Optional[Callable[[dict], None]] = None, why: str = "",
                  should_continue: Optional[Callable[[], bool]] = None, serial: bool = False,
                  ticket_id: Optional[str] = None, enqueued_at: Optional[float] = None,
                  chunk_s: Optional[float] = None, caller_unit: str = "") -> bool:
        """Admit ONE job (``work`` = its identity) on an active lease BEFORE it
        runs (R4) — also when its need fits the booking already: the card
        may be over-committed by its neighbours (the 18:48 gpu1 OOM). The
        lease then books ``max(idle footprint, Σ needs of its open works)``
        VRAM and the same for host RAM, granted in ONE transaction with the
        admission check (compare-and-set). The same work id again is the
        same job (True, nothing booked twice). ``serial`` (a ComfyUI: one
        prompt at a time) — a second work waits until the open one ends.
        ``need_gb`` / ``ram_gb`` — this job's need (:meth:`need_for`).
        Waits like :meth:`acquire` (patient by default); True once admitted,
        False for an inactive lease; raises :class:`BrokerRejection` when its
        caller's deadline passes. A Broker that is not the owner's asks the
        owner (R1). ``caller_unit`` — the systemd unit that sent the load (the
        door's caller lookup): while it writes prompts, the models it writes
        with are not this job's victims (:meth:`_plan_unload`)."""
        owner = self._owner_client()
        if owner is not None:
            return owner.admit_job(self, lease_id, work, need_gb=need_gb, ram_gb=ram_gb,
                                   job_key=job_key, job=job, priority=priority, caller=caller,
                                   timeout_s=timeout_s, on_wait=on_wait, why=why,
                                   should_continue=should_continue, serial=serial,
                                   caller_unit=caller_unit)
        lease = self.get_lease(lease_id)
        if lease is None or lease.state != "active":
            return False
        gid = lease.group_id or lease.lease_id
        work = str(work or job_key or f"job:{uuid.uuid4().hex[:8]}")
        con = self._connect()
        try:
            again = any(w["work"] == work for w in self._open_works(con, gid))
        finally:
            con.close()
        if again:
            self._job_granted(gid)                    # R9: idempotent raise (a lost one retried)
            return True                               # one work = one job, admitted once
        con = self._connect()
        try:
            is_serial = bool(serial) or self._serial(con, gid)
        finally:
            con.close()
        vram, ram, basis = self.need_plan(lease.model_id, job_key, declared_gb=need_gb,
                                          ram_gb=ram_gb, gpu=int(lease.gpu_index),
                                          serial=is_serial, group=gid)
        label = job or (f"{lease.model_id}+{job_key.split('#', 1)[-1]}" if job_key
                        else f"{lease.model_id}+job")
        why = f"{why}; {basis}" if why and basis else (why or basis)
        budget = self.ram_budget_gb() if ram > 1e-9 else None
        if budget is not None and ram > float(budget) + 1e-9:
            # R9 + K7: only a DECLARED need (``ram_gb``) can be above the WHOLE
            # budget here — a learned one books the budget (need_plan): it ran
            # there, so it waits to run alone. A declared one never fits.
            exc = BrokerNeverFits(
                f"{label}: host RAM: needs {ram:.1f} GB, more than the whole {float(budget):.0f} GB "
                f"GPU-runtime budget — it can never run here ({basis})",
                queue={"model_id": label, "blocked_by": "ram", "need_gb": round(ram, 2),
                       "budget_gb": float(budget),
                       "reason": "host-RAM need above the GPU-runtime budget"})
            self._record_refusal(label, [{int(lease.gpu_index): vram}], exc, timeout_s)
            raise exc
        ticket = _Ticket(ticket_id=ticket_id or uuid.uuid4().hex[:12], model_id=label,
                         priority=priority, rank=_PRIORITY_RANK.get(priority, 0),
                         opts=[(0, {int(lease.gpu_index): vram})], caller=caller or lease.caller,
                         pid=os.getpid(), enqueued_at=float(enqueued_at) if enqueued_at
                         else self._now(), ram_gb=ram, grows=gid, work=work, serial=bool(serial),
                         caller_unit=str(caller_unit or ""))
        try:
            self._wait_grant(ticket, timeout_s=timeout_s, poll_s=poll_s, on_wait=on_wait,
                             should_continue=should_continue, chunk_s=chunk_s,
                             grant=dict(job_key=job_key or label, why=why))
        except BrokerStillWaiting:
            raise
        except BrokerSkipped:
            raise
        except BrokerRejection as exc:
            if (getattr(exc, "queue", None) or {}).get("gone"):
                return False                          # the lease ended while it waited
            # a never-fits verdict is recorded too: the owner reads who was turned away
            self._record_refusal(label, [{int(lease.gpu_index): vram}], exc, timeout_s)
            raise
        if should_continue is not None and not should_continue():
            # granted by the round that ran while its waiter left (a cut door
            # request, a paused shot): the grant goes back at once — a waiter
            # that went away books nothing (todo fb0f0ad7)
            self.end_job(lease_id, work=work)
            raise BrokerTimeout(f"{label}: the waiter went away — its grant is given back",
                                queue={"model_id": label, "abandoned": True, "work": work})
        self._job_granted(gid)                        # R9: the fence covers it before it runs
        return True

    def grow(self, lease_id: str, need_gb: float, *, priority: str = INTERACTIVE,
             caller: str = "", timeout_s: Optional[float] = None,
             on_wait: Optional[Callable[[dict], None]] = None, why: str = "",
             job: str = "", job_key: str = "", work: str = "",
             should_continue: Optional[Callable[[], bool]] = None, yielder=None,
             serial: bool = False) -> bool:
        """Before work that needs ``need_gb`` on a lease: the job start is
        admitted (:meth:`admit_job`, R4) — ``work`` its identity (default:
        ``job_key``, else one new job). ``yielder`` is accepted and ignored
        (slotline step 2a: a job boundary is an admission, not a yield)."""
        return self.admit_job(lease_id, work or job_key or "", need_gb=need_gb, job_key=job_key,
                              job=job, priority=priority, caller=caller, timeout_s=timeout_s,
                              on_wait=on_wait, why=why, should_continue=should_continue,
                              serial=serial)

    def _grant_job(self, con, t: "_Ticket", gpu: int, need_total: float, ram_total: float, *,
                   now: float, job_key: str, why: str = "") -> Optional[Lease]:
        """Book the admitted job on its lease group, in the round's
        transaction: the job row, then the booking = the new totals."""
        gid = t.grows
        row = con.execute("SELECT vram_gb, ram_gb, base_gb, base_ram_gb FROM leases l "
                          "JOIN lease_meta m ON m.lease_id=l.lease_id "
                          "WHERE l.lease_id=? AND l.state='active'", (gid,)).fetchone()
        if row is None:
            return None
        base, base_ram = self._base(con, gid)
        if float(row["base_gb"] or 0) <= 0 or float(row["base_ram_gb"] if row["base_ram_gb"]
                                                   is not None else -1) < 0:
            con.execute("UPDATE lease_meta SET base_gb=?, base_ram_gb=? WHERE lease_id=?",
                        (base, base_ram, gid))
        if t.serial:
            con.execute("UPDATE lease_meta SET serial=1 WHERE lease_id=?", (gid,))
        rams = [float(w["ram_gb"] or 0) for w in self._open_works(con, gid) if w["work"] != t.work]
        others_ram = 0.0 if (t.serial or self._serial(con, gid)) else sum(rams)
        con.execute("INSERT OR REPLACE INTO job_holds (lease_id, job, started_at, ended_at, work, "
                    "need_gb, ram_gb) VALUES (?,?,?,0,?,?,?)",
                    (gid, str(job_key), now, t.work, float(t.opts[0][1].get(gpu, 0.0)),
                     max(0.0, float(ram_total) - others_ram)))
        before, ram_before = float(row["vram_gb"]), float(row["ram_gb"] or 0)
        con.execute("UPDATE leases SET vram_gb=?, heartbeat_at=? WHERE lease_id=? AND state='active'",
                    (round(need_total, 3), now, gid))
        con.execute("UPDATE lease_meta SET settled_at=?, planned_gb=MAX(planned_gb, ?), ram_gb=? "
                    "WHERE lease_id=?", (now, need_total, round(ram_total, 3), gid))
        ram_text = (f"; host RAM {ram_before:.1f} -> {ram_total:.1f} GB"
                    if abs(ram_total - ram_before) >= 0.05 else "")
        log.info("lease %s: job %s admitted (work %s), booking %.1f -> %.1f GB%s", gid, job_key,
                 t.work, before, need_total, ram_text)
        if abs(need_total - before) >= gpu_events.MIN_STEP_GB or abs(ram_total - ram_before) >= \
                gpu_events.MIN_STEP_GB:
            gpu_events.insert(con, "grown", at=now, gpu=int(gpu), subject=str(t.model_id),
                              lease_id=gid, from_gb=before, to_gb=need_total,
                              detail=(f"before a load: job {job_key.split('#', 1)[-1]} "
                                      f"(work {t.work})" + (f"; {why}" if why else "")
                                      + ram_text)[:500])
        lease = self.get_lease_con(con, gid)
        return lease

    def resize(self, lease_id: str, vram_gb: float, *, exclusive: Optional[bool] = None) -> bool:
        """Book ``vram_gb`` on an active lease — :meth:`book`, True when written."""
        return bool(self.book(lease_id, vram_gb, exclusive=exclusive).get("booked"))

    def book(self, lease_id: str, vram_gb: float, *, exclusive: Optional[bool] = None,
             why: str = "") -> dict:
        """Write what an active lease books — a MEASURED correction (a standing
        lease, an unmanaged runtime booked at what it measures, a whole-GPU
        lease back to whole). It is no admission (step 2a: nothing is booked
        after the fact to make room; admission counts max(booked, used) of
        every holder, R2) and no job end (R1b: a correction never gives back a
        running job's host RAM). ``exclusive`` (when given) sets whether the
        lease still claims its whole GPU. ``{"booked", "from_gb", "to_gb"}``."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT l.vram_gb, l.gpu_index, l.model_id FROM leases l "
                "WHERE l.lease_id=? AND l.state='active'", (lease_id,)).fetchone()
            if row is None:
                con.execute("COMMIT")
                return {"booked": False}
            con.execute("UPDATE leases SET vram_gb=? WHERE state='active' AND lease_id=?",
                        (float(vram_gb), lease_id))
            if exclusive is not None:
                con.execute("UPDATE lease_meta SET exclusive=?, whole=MAX(whole, exclusive) "
                            "WHERE lease_id=?", (int(bool(exclusive)), lease_id))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        before = float(row["vram_gb"])
        if abs(float(vram_gb) - before) >= gpu_events.MIN_STEP_GB:
            gpu_events.record(self.db_path, "grown" if float(vram_gb) > before else "shrunk",
                              gpu=int(row["gpu_index"]), subject=str(row["model_id"]),
                              lease_id=lease_id, from_gb=before, to_gb=float(vram_gb),
                              detail=why)
        if float(vram_gb) < before - 1e-6:
            self._signal_wake()
        return {"booked": True, "from_gb": round(before, 2), "to_gb": round(float(vram_gb), 2)}

    def _group_booked(self, con, gid: str, gpu: int) -> float:
        row = con.execute("SELECT COALESCE(SUM(l.vram_gb), 0) FROM leases l JOIN lease_meta m "
                          "ON m.lease_id=l.lease_id WHERE m.group_id=? AND l.gpu_index=? "
                          "AND l.state='active'", (gid, int(gpu))).fetchone()
        return float(row[0] or 0.0)

    def _serial(self, con, gid: str) -> bool:
        try:
            row = con.execute("SELECT serial FROM lease_meta WHERE lease_id=?", (gid,)).fetchone()
        except sqlite3.OperationalError:
            return False
        return bool(row and row["serial"])

    def _totals(self, con, gid: str, work: str, need_gb: float, ram_gb: float, *,
                serial: Optional[bool] = None) -> tuple[float, float]:
        """A job start's NEW booking of group ``gid`` (the same work twice
        counts once): ``max(idle, Σ open needs + this one)`` VRAM and host
        RAM — a runtime that runs its works side by side (a model service).
        A SERIAL runtime (a ComfyUI: its own queue runs one prompt at a time)
        books ``max(idle, the largest open need)``: its prompts never hold
        the card together."""
        serial = self._serial(con, gid) if serial is None else serial
        base, base_ram = self._base(con, gid)
        others = [w for w in self._open_works(con, gid) if w["work"] != work]
        agg = max if serial else sum
        return (max(base, agg([float(w["need_gb"] or 0) for w in others] + [float(need_gb)])),
                max(base_ram, agg([float(w["ram_gb"] or 0) for w in others] + [float(ram_gb)])))

    def _row_need(self, con, r: dict, opt: dict) -> dict[int, float]:
        """What a queued ticket row needs per GPU of one option (a job start:
        its group's new total; a new lease: the option itself)."""
        gid = str(r.get("grows") or "")
        if not gid:
            return dict(opt)
        return {g: self._totals(con, gid, "", float(v), 0.0)[0] for g, v in opt.items()}

    def _reservations(self, con, ahead: list, avail, reach=None) -> dict[int, list]:
        """R6 head reservation: every ticket queued ahead reserves the GPUs of
        ONE of its options — the one it is closest to fitting (least short;
        the first on a tie) — never every card it could use. ``{gpu: [(row,
        its need there)]}``. A waiter for gpu0 no longer blocks gpu1.

        An offloading row (a job start on a serial lease, a ComfyUI) reserves
        at most what its OWN round books: its need capped at ``reach(gpu,
        group, ticket id)`` — the queued need may be above it for good (the
        display grew, a release was kept), and a reservation its head can
        never use blocks every backfill behind it (review B1)."""
        out: dict[int, list] = {}
        for r in ahead:
            if r.get("exclusive"):
                for g in r["gpus"]:
                    out.setdefault(g, []).append((r, float("inf")))
                continue
            best, best_short = None, None
            gid = str(r.get("grows") or "")
            offloads = bool(gid) and reach is not None and self._serial(con, gid)
            for opt in _parse_options(r.get("options")):
                need = self._row_need(con, r, opt)
                if offloads:
                    for g, v in list(need.items()):
                        top = reach(g, gid, str(r.get("ticket_id") or ""))
                        if top is not None and v > top + 1e-9:
                            booked = self._group_booked(con, gid, g)
                            need[g] = min(v, max(top, booked))
                shorts = []
                for g, v in need.items():
                    a = avail(g, str(r.get("grows") or ""))
                    shorts.append(float("inf") if a is None else v - a)
                short = max(shorts) if shorts else float("inf")
                if best is None or short < best_short - 1e-9:
                    best, best_short = need, short
            for g, v in (best or {}).items():
                out.setdefault(g, []).append((r, v))
        return out

    def _round(self, t: _Ticket, *, evict: bool = True, keep_ticket: bool = True,
               **grant) -> _Round:
        """One admission round for ticket ``t`` inside one IMMEDIATE
        transaction (check and grant are one compare-and-set). A ticket that
        ``grows`` a lease group is a JOB START (R4): admitted against the card
        with its group's own booking and use as its room. ``evict=False``: an
        option that is short is passed over. ``keep_ticket=False``: a round
        without a grant leaves no ticket behind."""
        smi = self._probe_free()  # once per round, read outside the write lock
        use = {} if t.exclusive else self._use()
        foreign = self._foreign_used() if t.exclusive else {}
        t.unit_set = t.units_now()  # who it is asked for NOW (a shared start: its waiters)
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            now = self._now()
            self._reap_locked(con)
            self._confirm_releases(con, None if t.exclusive else use)   # R7: confirmed back
            self._reap_tickets(con, now, keep=t.ticket_id)
            if t.grows and con.execute("SELECT 1 FROM leases WHERE lease_id=? AND state='active'",
                                       (t.grows,)).fetchone() is None:
                con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (t.ticket_id,))
                con.execute("COMMIT")
                return _Round(status={"gone": True, "reason": "its lease ended while it waited"})
            if t.request_id and not t.grows:
                # a retry of a request already granted (its answer was lost):
                # the same lease, in the same transaction that would grant
                done = con.execute("SELECT m.group_id FROM lease_meta m JOIN leases l "
                                   "ON l.lease_id=m.lease_id WHERE m.request_id=? "
                                   "AND l.state='active' LIMIT 1", (t.request_id,)).fetchone()
                if done is not None:
                    con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (t.ticket_id,))
                    con.execute("COMMIT")
                    log.info("request %s was granted already (lease %s): the same grant",
                             t.request_id, done["group_id"])
                    return _Round(lease=self._group_lease(done["group_id"]))
            self._upsert_ticket(con, t, now)
            # every ticket queued ahead — but one its own run's WRITING holds
            # holds nothing (owner 2026-11-24, A): no VRAM head reservation, no
            # host-RAM place, no part of this wait (_held_by_writing)
            held_memo: dict = {}
            ahead = [r for r in self._queue_rows(con)
                     if (r["rank"], r["enqueued_at"], r["ticket_id"])
                     < (t.rank, t.enqueued_at, t.ticket_id)
                     and not self._held_by_writing(con, r, held_memo)]
            cache: dict = {}
            t.writing = ()                    # this round's planner says what it kept
            t.writing_holds = False           # … and whether only that keeps it out (F1)
            guard_memo: dict = {}

            def avail(g: int, exclude: str = "", holder: int = 0):
                key = (int(g), exclude, holder)
                if key not in cache:
                    cache[key] = self._available(con, int(g), smi=smi, use=use, exclude=exclude,
                                                 holder_pid=holder)
                return cache[key]

            # the head waiter — of ANY priority, red and Make jobs included
            # (team-lead 2026-11-17) — may have idle managed runtimes released
            # for it by okuro gpu reclaim's rule; never its own group
            reclaim_ok = bool(evict and self.waiter_reclaimer is not None and not t.exclusive)
            # the HOST-RAM head: no ticket ahead asks host RAM (one pool, FIFO)
            ram_head = not any(float(r.get("ram_gb") or 0) > 1e-9 for r in ahead)

            def reach(g: int, exclude: str = "", holder: int = 0, verdict: bool = False):
                key = ("reach", int(g), exclude, holder, verdict)
                if key not in cache:
                    cache[key] = self._reach(con, int(g), smi=smi, use=use, exclude=exclude,
                                             holder_pid=holder, verdict=verdict)
                return cache[key]

            # R6 backfill: a grant okuro may evict once it is idle (an
            # evictable engine) may go ahead of a head whose own VRAM need fits
            # its card now (it waits for host RAM, another card, a load); it
            # counts as evictable-when-idle for that head (R7 takes it back)
            backfills = bool(not t.grows and not t.exclusive and grant.get("evictable")
                             and grant.get("tier", BURST) != PINNED)
            reclaim_pick: list = []
            held_text = ""

            def row_reach(g: int, gid: str, ticket_id: str):
                key = ("row-reach", int(g), gid, ticket_id)
                if key not in cache:
                    cache[key] = self._reach(con, int(g), smi=smi, use=use, exclude=gid)
                return cache[key]

            reserved = self._reservations(con, ahead, avail, row_reach)
            reasons: list[str] = []
            detail: list[dict] = []
            blocked_foreign: dict[int, float] = {}
            never: list[str] = []
            #: R7 anti-thrash (step 4): ``(position, victims, short)`` of every
            #: option that runs once its victims are evicted — chosen only after
            #: EVERY option was tried, so one that fits now is granted first
            #: (``short`` = its VRAM shortfall per card; None: host RAM)
            plans: list[tuple[int, list, Optional[dict]]] = []
            # ONE CARD BEFORE A SPLIT (owner D2, 2026-11-22): every one-card
            # option is tried before any split, whatever order the caller sent.
            # A split is granted or planned only when no one-card option fits
            # now and none fits by unloading COLD tenants alone; a one-card plan
            # that needs a WARM tenant gone stays below a split that fits now
            # (owner 2026-11-21: no ping-pong). Whole-GPU asks keep their order.
            ordered = (list(enumerate(t.opts)) if t.exclusive
                       else sorted(enumerate(t.opts), key=lambda e: len(e[1][1]) > 1))
            for pos, (idx, opt) in ordered:
                if len(opt) > 1 and not t.exclusive and plans:
                    cold = [p for p in plans if len(t.opts[p[0]][1]) == 1
                            and not self._plan_warm(con, p[1], p[2])]
                    if cold:
                        plans = cold          # one card, by unloading cold tenants only
                        break
                gpus = set(opt)
                ram_total = float(t.ram_gb)
                want = dict(opt)
                if t.grows:
                    serial = t.serial or self._serial(con, t.grows)
                    totals = {g: self._totals(con, t.grows, t.work, v, t.ram_gb, serial=serial)
                              for g, v in opt.items()}
                    want = {g: v[0] for g, v in totals.items()}
                    ram_total = max(v[1] for v in totals.values()) if totals else ram_total
                booked_now = {}
                if t.grows:
                    for r in con.execute("SELECT gpu_index, vram_gb FROM leases WHERE lease_id IN "
                                         "(SELECT lease_id FROM lease_meta WHERE group_id=?) AND "
                                         "state='active'", (t.grows,)).fetchall():
                        booked_now[int(r["gpu_index"])] = float(r["vram_gb"])
                capped: dict[int, tuple[float, float]] = {}
                if not t.exclusive:
                    # ONE capacity truth (hotfix 2026-11-17): a need above the
                    # most this card can grant is booked AT that reach when
                    # the runtime offloads (a serial lease = a ComfyUI, the
                    # one runtime that offloads what does not fit), and is a
                    # never-fits VERDICT when it cannot — never an endless wait
                    holder = 0 if t.grows else t.holder_pid
                    offloads = bool(t.serial or (t.grows and self._serial(con, t.grows)))
                    verdict = ""
                    for g in sorted(gpus):
                        if want[g] <= 1e-9 or (t.grows and want[g] <= booked_now.get(g, 0.0) + 1e-9):
                            continue          # nothing grows: conservation decides below
                        now_a = avail(g, t.grows, holder)
                        if now_a is not None and want[g] <= now_a + 1e-9:
                            continue          # it fits now: no reach to read
                        top = reach(g, t.grows, holder)
                        if top is None or want[g] <= top + 1e-9:
                            continue          # unknown is never a verdict; within reach
                        if offloads:
                            capped[g] = (want[g], top)
                            want[g] = max(top, booked_now.get(g, 0.0))
                            continue
                        ever_top = reach(g, t.grows, holder, verdict=True)
                        if ever_top is not None and want[g] > ever_top + 1e-9:
                            verdict = (f"gpu{g}: needs {want[g]:.1f} GB; the most it can ever be "
                                       f"granted there is {max(0.0, ever_top):.1f} GB beside what "
                                       f"stays on the card (the display, okuro's own services, "
                                       f"standing leases, the {self.headroom_gb:.1f} GB headroom) — "
                                       f"it cannot offload")
                            break
                    if verdict:
                        never.append(verdict)
                        reasons.append(verdict)
                        detail.append({"blocked_by": "never", "gpus": sorted(gpus), "text": verdict})
                        continue
                blockers = []
                for g in sorted(gpus):
                    added = max(0.0, want[g] - booked_now.get(g, 0.0))
                    for r, hneed in reserved.get(g, []):
                        if r["ticket_id"] == t.ticket_id:
                            continue
                        if lease_bundle(t.model_id) in self._guarded_by(
                                con, str(r.get("caller_unit") or "").split(","), guard_memo):
                            # the writing guard, queue side: a run's own load
                            # waiting for its writing never holds the models it
                            # writes with off (their reload goes first — else
                            # the writing waits for a picture that waits for it)
                            continue
                        a = avail(g, str(r.get("grows") or ""))
                        if a is None or t.exclusive:
                            blockers.append(r)
                            break
                        if a - added >= hneed - 1e-9:
                            continue          # the head keeps its room here
                        if backfills and a >= hneed - 1e-9:
                            continue          # the head fits here now; this grant is evictable
                        blockers.append(r)
                        break
                if blockers:
                    first = blockers[0]
                    reasons.append(
                        f"{'+'.join(f'gpu{g}' for g in sorted(gpus))}: queued behind "
                        f"{len(blockers)} earlier request(s) (first {first['model_id']}, "
                        f"{first['priority']})")
                    detail.append({"blocked_by": "queue", "gpus": sorted(gpus),
                                   "ahead": len(blockers), "first": first["model_id"],
                                   "text": reasons[-1]})
                    continue
                busy = [(g, m) for g, m, gid in self._loading_on(con, gpus, with_group=True)
                        if not t.grows or gid != t.grows]
                if busy:
                    reasons.append("; ".join(f"gpu{g} is loading {m} (one load per GPU at a time)"
                                             for g, m in busy))
                    detail.append({"blocked_by": "loading", "gpus": sorted(gpus),
                                   "loading": [m for _, m in busy], "text": reasons[-1]})
                    continue
                adm: dict = {}
                if t.exclusive:
                    # a whole GPU needs a READ card: its free memory and its
                    # process table (unknown = wait, never "nobody there")
                    unknown = sorted(g for g in opt if smi.get(g) is None or foreign is None
                                     or (g in foreign and foreign[g] is None))
                    if unknown:
                        reasons.append("; ".join(f"gpu{g}: its memory or its processes cannot "
                                                 f"be read now — waits (unknown is never room)"
                                                 for g in unknown))
                        detail.extend({"blocked_by": "unknown", "gpu": g, "whole": True,
                                       "text": reasons[-1]} for g in unknown)
                        continue
                    short = {g: used for g in opt
                             if (used := self._ledger_used(con, g, standing=False)) > 1e-9}
                    if not short:
                        over = {g: foreign.get(g, 0.0) for g in opt
                                if foreign.get(g, 0.0) > self.exclusive_free_gb + 1e-9}
                        if over:
                            blocked_foreign.update(over)
                            reasons.append("; ".join(
                                f"gpu{g} holds {gb:.1f} GB outside okuro (free bar "
                                f"{self.exclusive_free_gb:.1f} GB)" for g, gb in sorted(over.items())))
                            detail.extend({"blocked_by": "foreign", "gpu": g, "whole": True,
                                           "foreign_gb": round(gb, 2),
                                           "bar_gb": self.exclusive_free_gb,
                                           "smi_free_gb": smi.get(g)}
                                          for g, gb in sorted(over.items()))
                            continue
                else:
                    adm = {g: avail(g, t.grows, 0 if t.grows else t.holder_pid) for g in opt}
                    unknown = sorted(g for g in opt if adm[g] is None)
                    if unknown:
                        reasons.append("; ".join(f"gpu{g}: its memory cannot be read now — "
                                                 f"waits (unknown is never room)" for g in unknown))
                        detail.extend({"blocked_by": "unknown", "gpu": g, "need_gb": round(want[g], 2),
                                       "text": reasons[-1]} for g in unknown)
                        continue
                    if t.grows:
                        # a job start that books no more than the group holds
                        # booked already passes on the card's conservation
                        # alone (not over-committed by anyone); the headroom
                        # binds what GROWS (the 18:48 gpu1 card fails both)
                        adm = {g: a + (self.headroom_gb if want[g] <= booked_now.get(g, 0.0) + 1e-9
                                       else 0.0) for g, a in adm.items()}
                    short = {g: want[g] - adm[g] for g in opt
                             if want[g] > 1e-9 and want[g] > adm[g] + 1e-9}
                    if t.grows and not short and not any(opt[g] > 1e-9 for g in opt) \
                            and ram_total <= 1e-9:
                        short = {}
                t.ram_total = ram_total
                # host RAM is one pool queued FIFO; an evictable backfill takes
                # only what is free now (evictable-when-idle for those ahead)
                ahead_ram = [] if backfills else ahead
                ram = None if short else self._ram_short(con, t, ahead_ram, need=ram_total,
                                                         exclude=t.grows)
                if ram is not None:
                    # ONE unload planner (placement B step 1), host RAM only:
                    # idle engines and — for the HOST-RAM head (step-3a review
                    # B2) — idle runtimes on any card; never its own group
                    got = (self._plan_unload(
                        con, t, short={}, use=use, fits_vram=None, ram_short_gb=ram["short_gb"],
                        runtimes_ok=reclaim_ok and ram_head)
                        if evict and not t.exclusive else None)
                    victims, rts = got or ([], [])
                    if victims:
                        plans.append((pos, victims, rts, None))
                        continue
                    if rts and not reclaim_pick:
                        reclaim_pick = rts
                    held_text = held_text or self._held_text(con, t, use=use or None)
                    reasons.append(ram["text"] + (
                        "; releasing idle " + ", ".join(r[2] for r in reclaim_pick)
                        + " for it (okuro gpu reclaim's rule)" if reclaim_pick else "")
                        + (_NO_PLAN_TEXT if got is None and evict and not t.exclusive else "")
                        + held_text)
                    detail.append(dict(ram, gpus=sorted(gpus)))
                    continue
                if not short:
                    cap_text = "; ".join(
                        f"gpu{g}: {asked:.1f} GB asked, booked at the card's reach {top:.1f} GB "
                        f"(it offloads the rest)" for g, (asked, top) in sorted(capped.items()))
                    if t.grows:
                        g = sorted(opt)[0]
                        why = "; ".join(x for x in (str(grant.get("why") or ""), cap_text) if x)
                        lease = self._grant_job(con, t, g, want[g], float(t.ram_total), now=now,
                                                job_key=str(grant.get("job_key") or t.model_id),
                                                why=why)
                    else:
                        if cap_text:
                            log.info("%s: %s", t.model_id, cap_text)
                        lease = self._grant_group(con, t, idx, {g: want[g] for g in opt} if capped
                                                  else opt, now=now, **grant)
                    con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (t.ticket_id,))
                    con.execute("COMMIT")
                    if lease is None:
                        return _Round(status={"gone": True,
                                              "reason": "its lease ended while it waited"})
                    return _Round(lease=lease)
                fits = None
                if not t.exclusive:
                    holder = 0 if t.grows else t.holder_pid

                    def _fits(gone: set, freed: set = frozenset(), want=want, booked_now=booked_now,
                              holder=holder, short=short) -> bool:
                        """The admission check itself with ``gone`` evicted /
                        stopped and ``freed`` caches freed (R7: the head
                        waiter's unloads use the same numbers as the cap)."""
                        for g in short:
                            a = self._available(con, g, smi=smi, use=use, exclude=t.grows,
                                                holder_pid=holder, gone=gone, freed=freed)
                            if a is None:
                                return False
                            if t.grows and want[g] <= booked_now.get(g, 0.0) + 1e-9:
                                a += self.headroom_gb
                            if want[g] > a + 1e-9:
                                return False
                        return True

                    fits = _fits
                victims, rts, got = [], [], ([], [])
                ram_after = None
                if t.exclusive:
                    victims = self._pick_victims(con, short, exclude={t.grows} if t.grows else (),
                                                 fits=None) if evict else []
                elif evict:
                    # ONE unload planner (placement B step 1): VRAM on the short
                    # cards and host RAM together, engines and runtimes from
                    # one list — never an unload while host RAM keeps the
                    # waiter out anyway (a set that frees VRAM only goes for
                    # nothing), never a part of a set that would not make it fit
                    ram_after = self._ram_short(con, t, ahead_ram, need=ram_total, exclude=t.grows)
                    got = self._plan_unload(
                        con, t, short=short, use=use, fits_vram=fits,
                        ram_short_gb=None if ram_after is None else ram_after["short_gb"],
                        runtimes_ok=reclaim_ok and (ram_after is None or ram_head))
                    victims, rts = got or ([], [])
                if victims:
                    plans.append((pos, victims, rts, dict(short)))
                    continue
                if rts and not reclaim_pick:
                    reclaim_pick = rts
                if t.exclusive:
                    held = ", ".join(f"gpu{g}: okuro holds {gb:.1f} GB" for g, gb in sorted(short.items()))
                    reasons.append(f"whole GPU wanted; {held} (nothing idle to evict)")
                    detail.extend({"blocked_by": "okuro", "gpu": g, "whole": True,
                                   "okuro_gb": round(gb, 2), "smi_free_gb": smi.get(g)}
                                  for g, gb in sorted(short.items()))
                else:
                    if ram_after is not None and evict:
                        reasons.append(ram_after["text"])       # what really keeps it out
                        # …and the wait says so: host RAM is named before VRAM
                        # (17:38 gpu0 read "nothing idle to unload" while the
                        # gpu1 video's host RAM kept the film job out)
                        detail.append(dict(ram_after, gpus=sorted(gpus), text=ram_after["text"] + (
                            _NO_PLAN_TEXT if got is None else "")))
                    reasons.append(self._short_reason(con, want, adm, short))
                    if reclaim_pick:
                        reasons[-1] += ("; releasing idle " + ", ".join(r[2] for r in reclaim_pick)
                                        + " for it (okuro gpu reclaim's rule)")
                    if got is None:
                        reasons[-1] += _NO_PLAN_TEXT
                    held_text = held_text or self._held_text(con, t, short, use=use or None)
                    reasons[-1] += held_text
                    detail.extend({"blocked_by": "vram", "gpu": g, "need_gb": round(want[g], 2),
                                   "usable_gb": round(adm[g], 2), "smi_free_gb": smi.get(g),
                                   "ledger_free_gb": round(self._gpu_capacity(g)
                                                           - self._ledger_used(con, g), 2)}
                                  for g in sorted(short))
            if plans:
                # no option fits now (it would have been granted above), or one
                # card fits by unloading cold tenants (owner D2: before a split): a
                # plan of engines alone before one that also needs a runtime
                # released (an engine stop is synchronous, < 1 s), then the
                # fewest WARM victims, one card before a split, the earliest
                # option among equals
                _pos, victims, rts, _short = min(plans, key=lambda p: (
                    bool(p[2]), sum(1 for v in p[1] if v.warm), len(t.opts[p[0]][1]) > 1,
                    p[0]))
                if not t.exclusive and any(v.warm for v in victims):
                    try:
                        self._note_cold_cache_kept(con, t, victims, plans, use, now)
                    except Exception:  # noqa: BLE001 — a counter never fails admission
                        log.exception("warm_evicted_cold_cache_kept: not recorded")
                for v in victims:
                    con.execute("UPDATE lease_meta SET phase=? WHERE group_id=?",
                                (EVICTING, v.group_id))
                    self._evicting_now.add(v.group_id)
                con.execute("COMMIT")
                return _Round(victims=victims, reclaim=list(rts))
            if never and len(never) == len(t.opts):
                # every option needs more than its card could EVER grant a
                # runtime that cannot offload: a verdict, not a wait
                con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (t.ticket_id,))
                con.execute("COMMIT")
                return _Round(status={"never_fits": True, "model_id": t.model_id,
                                      "gpus": sorted(t.gpus), "reason": " | ".join(never)})
            status = {
                "ticket_id": t.ticket_id, "model_id": t.model_id, "priority": t.priority,
                "ahead": len({r["ticket_id"] for r in ahead if t.gpus & r["gpus"]}),
                "gpus": sorted(t.gpus), "reason": " | ".join(reasons),
                "exclusive": t.exclusive, "held": held_text,
                # F1: what keeps it out, TYPED — only its own run's writing (the
                # guard) or anything else ('')
                "wait": GPU_WRITING if t.writing_holds else "",
            }
            if keep_ticket:
                con.execute("UPDATE lease_queue SET reason=?, wait=? WHERE ticket_id=?",
                            (status["reason"], status["wait"], t.ticket_id))
            else:
                con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (t.ticket_id,))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        eta_gpus = set(t.gpus)
        ram_head = any(d.get("blocked_by") == "ram" for d in detail)
        if ram_head:
            # host RAM is one pool: its holders on every card decide when it frees
            eta_gpus |= self._ram_holder_gpus()
        # step 4: a host-RAM head waits for who BOOKS host RAM (named with its
        # GB), never for its own group
        info = self._eta(sorted(eta_gpus), ahead_ticket=t.ticket_id, exclude=t.grows, ram=ram_head)
        status.update(info)
        status["hint"] = wait_hint(info["eta_s"])
        return _Round(status=status, foreign=blocked_foreign, detail=detail, reclaim=reclaim_pick)

    def _free_foreign(self, blocked: dict[int, float]) -> bool:
        """Ask the governor to free governed foreign tenants on ``blocked``
        GPUs (e.g. ComfyUI ``/free``). True when it acted; the caller then
        re-evaluates against a fresh reading instead of sleeping."""
        if self._foreign_evictor is None:
            return False
        acted = False
        for g, gb in sorted(blocked.items()):
            try:
                acted = bool(self._foreign_evictor(int(g), float(gb))) or acted
            except Exception:  # noqa: BLE001 — a failing hook means: keep waiting
                log.exception("foreign evictor failed on gpu%s", g)
        return acted

    # ---- why a request waits (P5, N1) ----------------------------------------
    def _classified_holders(self) -> dict[int, list[dict]]:
        """``{gpu: [holder row with class]}`` — injected probe, else one live
        classification (gpu_truth), cached ``_HOLDERS_TTL_S`` so a queue of
        waiters polling every second reads nvidia-smi once per window."""
        now = time.monotonic()
        at, cached = self._holders_cache
        if cached and now - at < _HOLDERS_TTL_S:
            return cached
        try:
            if self._holder_probe is not None:
                data = self._holder_probe() or {}
            elif self._free_probe is not None or self._gpu_totals is not None:
                data = {}          # injected hardware: no live process table to name
            else:
                from okuro.inference.gpu_truth import classify_live

                data = classify_live(self)["holders"]
            data = {int(g): list(rows or []) for g, rows in data.items()}
        except Exception:  # noqa: BLE001 — a reason without names is still a reason
            log.debug("holder classification for the wait reason failed", exc_info=True)
            data = {}
        self._holders_cache = (now, data)
        return data

    def explain(self, t: "_Ticket", detail: list[dict]) -> dict:
        """The structured reason a request was not granted this round.

        ``{blocked_by, job, priority, gpu, need_gb, free_gb, whole_gpu,
        holders: [{who, kind, gb, pids, lease_id?}], options: [...], text}``.
        ``blocked_by``: ``queue`` / ``loading`` (ends on its own), ``okuro``
        (okuro's own leases and tenants hold the room), ``user_programs``
        (closing the programs outside okuro would let it run — the only
        case the admission policy alerts or skips). ``kind`` of a holder:
        ``user_program`` (software outside okuro), ``desktop`` (the display:
        never asked to close), ``okuro_tenant`` (an okuro service, a governed
        tenant, a standing lease) or ``lease`` (another job's lease)."""
        if not detail:
            return {}
        rows_by_gpu = (self._classified_holders()
                       if any("gpu" in d for d in detail) else {})
        options = []
        for d in detail:
            d = dict(d)
            if "gpu" in d:
                g = int(d["gpu"])
                holders = _holder_summary(rows_by_gpu.get(g) or [])
                d["holders"] = holders
                user_gb = round(sum(h["gb"] for h in holders if h["kind"] == "user_program"
                                    and h.get("compute", True)), 2)
                d["user_programs_gb"] = user_gb
                d["blocked_by"] = self._blocker(d, user_gb)
            options.append(d)
        kinds = [d["blocked_by"] for d in options]
        if "queue" in kinds:
            blocked_by = "queue"
        elif "loading" in kinds:
            blocked_by = "loading"
        elif "user_programs" in kinds:
            blocked_by = "user_programs"
        elif "ram" in kinds:
            blocked_by = "ram"            # host RAM (class D): okuro's own bookings
        else:
            blocked_by = "okuro"
        main = next((d for d in options if d["blocked_by"] == blocked_by), options[0])
        out = {"blocked_by": blocked_by, "job": t.model_id, "priority": t.priority,
               "whole_gpu": bool(t.exclusive), "options": options,
               "gpu": main.get("gpu"), "need_gb": main.get("need_gb"),
               "free_gb": main.get("smi_free_gb"), "holders": main.get("holders") or [],
               "margin_gb": self.headroom_gb}
        out["cause"] = self._cause(blocked_by, main)
        out["text"] = main.get("text") or self._explain_text(t, main, out)
        # step 4: who okuro may not release has kept this head waiting
        # RECLAIM_WAIT_S or more — the P5 policy raises ONE owner item for it
        out["held"] = self._held_rows(t)
        return out

    def _held_rows(self, t: "_Ticket") -> list[dict]:
        """The holders okuro may NOT release that this head has waited for
        RECLAIM_WAIT_S or more (step 4, the owner alert): kept by reclaim's
        rule (a request or a door WebSocket open, a runtime okuro does not
        manage), or asked to go that long ago and still holding (a stalled
        release). ``[{model, gpu, gb, kind: kept|stalled, why, since,
        okuro_may_stop}]`` — ``okuro_may_stop``: it is okuro's own runtime
        (the GPU page can stop it on the owner's tap, OD13); never acted on
        here."""
        if not t.asked:
            return []
        now = self._now()
        out: list[dict] = []
        use: Optional[dict] = None
        read = False
        con = self._connect()
        try:
            for gid, (first, _last) in sorted(t.asked.items(), key=lambda kv: kv[1][0]):
                if now - first < RECLAIM_WAIT_S:
                    continue
                row = con.execute(
                    "SELECT l.model_id, l.gpu_index, l.vram_gb FROM leases l JOIN lease_meta m "
                    "ON m.lease_id=l.lease_id WHERE m.group_id=? AND l.state='active' "
                    "ORDER BY l.lease_id != m.group_id LIMIT 1", (gid,)).fetchone()
                if row is None:
                    continue                      # gone: it holds nothing any more
                if gid in t.kept:
                    kind, why = "kept", str(t.kept[gid][1])
                    may_stop = why != UNMANAGED_RUNTIME
                else:
                    if not read:
                        use, read = self._use(), True   # once, and only for an old ask
                    if self._release_carried_out(con, gid, use, _last):
                        continue                  # released (measured): done, not stalled
                    kind, may_stop = "stalled", True
                    why = (f"asked to be released {now - first:.0f} s ago and still holding its "
                           f"lease (stalled)")
                out.append({"model": str(row["model_id"]), "gpu": int(row["gpu_index"]),
                            "gb": round(float(row["vram_gb"]), 2), "kind": kind, "why": why,
                            "since": float(first), "okuro_may_stop": bool(may_stop)})
        except sqlite3.OperationalError:
            return []
        finally:
            con.close()
        return out

    def _cause(self, blocked_by: str, d: dict) -> str:
        """What actually makes the request wait, for the words the owner reads
        (okuro.notify.templates.gpu_cause): ``margin`` when the memory is
        physically free and only okuro's own safety margin is short — then
        closing a program is NOT the answer, even if one is present and
        closing it would also make room (measured 2026-10-04: 0.3 GB short
        of the 2 GB margin, alert said "close BitwigStudio")."""
        if blocked_by in ("queue", "loading", "ram"):
            return blocked_by
        need, smi = d.get("need_gb"), d.get("smi_free_gb")
        if (blocked_by == "user_programs" and not d.get("whole") and need is not None
                and smi is not None and float(smi) >= float(need) - 1e-9):
            return "margin"
        return "user_programs" if blocked_by == "user_programs" else "okuro"

    def _blocker(self, d: dict, user_gb: float) -> str:
        if user_gb <= 1e-6:
            return "okuro"
        if d["blocked_by"] == "vram":
            smi = d.get("smi_free_gb")
            if smi is None:
                return "okuro"     # the ledger alone refuses: okuro's own bookings
            room = min(float(d["ledger_free_gb"]), float(smi) + user_gb) - self.headroom_gb
            return "user_programs" if room >= float(d["need_gb"]) - 1e-9 else "okuro"
        if d["blocked_by"] == "foreign":
            rest = float(d["foreign_gb"]) - user_gb
            return "user_programs" if rest <= float(d["bar_gb"]) + 1e-9 else "okuro"
        return "okuro"

    def _explain_text(self, t: "_Ticket", d: dict, out: dict) -> str:
        """The plain one-line reason (queue reason, `okuro gpu status`, the
        GPU event log) — one wording, owned by okuro.notify."""
        from okuro.notify.templates import gpu_reason

        ex = {**d, **out, "job": t.model_id, "holders": d.get("holders") or [],
              "whole_gpu": bool(d.get("whole")) or bool(out.get("whole_gpu"))}
        return gpu_reason(ex)

    def _short_reason(self, con, opt: dict, adm: dict, short: dict) -> str:
        parts = []
        for g in sorted(short):
            holders = con.execute(
                "SELECT l.model_id, l.vram_gb, COALESCE(m.phase,'ready') AS phase FROM leases l "
                "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                "WHERE l.state='active' AND l.gpu_index=? ORDER BY l.created_at", (g,)).fetchall()
            held = ", ".join(f"{h['model_id']} {h['vram_gb']:.1f} GB" for h in holders)
            parts.append(f"needs {opt[g]:.1f} GB on gpu{g}; admissible {adm[g]:.1f} GB"
                         + (f" (held by okuro: {held}; nothing idle to evict)" if held
                            else " (held outside okuro — see `okuro models gpu`)"))
        return "; ".join(parts)

    def _loading_on(self, con, gpus: Iterable[int], *, with_group: bool = False) -> list[tuple]:
        """R5: the leases LOADING on these GPUs (one load per GPU at a time)."""
        gpus = sorted(set(gpus))
        if not gpus:
            return []
        q = ",".join("?" * len(gpus))
        rows = con.execute(
            "SELECT l.gpu_index, l.model_id, m.group_id FROM leases l JOIN lease_meta m "
            "ON m.lease_id=l.lease_id "
            f"WHERE l.state='active' AND m.phase='loading' AND l.gpu_index IN ({q})", gpus).fetchall()
        if with_group:
            return [(r["gpu_index"], r["model_id"], r["group_id"]) for r in rows]
        return [(r["gpu_index"], r["model_id"]) for r in rows]

    def _one_lease_per_runtime(self, con, model_id: str, *, keep: str, now: float) -> int:
        """A runtime holds ONE lease (step-1 review L1): every other active
        lease group of ``model_id`` (``runtime:*``) ends here, in the caller's
        transaction — the newest booking is the runtime's. Nothing is
        signalled: it is the same runtime."""
        if not str(model_id).startswith(RUNTIME_PREFIX):
            return 0
        n = 0
        for r in con.execute("SELECT DISTINCT COALESCE(m.group_id, l.lease_id) AS gid FROM leases l "
                             "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                             "WHERE l.state='active' AND l.model_id=?", (model_id,)).fetchall():
            if r["gid"] != keep:
                n += self._end_group(con, r["gid"], "released", now=now,
                                     why=f"one lease per runtime: {model_id} is booked by {keep}")
        return n

    def dedupe_runtime_leases(self, con) -> int:
        """Housekeeping: a runtime with several active lease groups (left by an
        older owner, the mixed-version window) keeps its NEWEST only."""
        n = 0
        for r in con.execute("SELECT l.model_id, COALESCE(m.group_id, l.lease_id) AS gid, "
                             "MAX(l.created_at) AS at FROM leases l LEFT JOIN lease_meta m "
                             "ON m.lease_id=l.lease_id WHERE l.state='active' AND l.model_id LIKE ? "
                             "GROUP BY l.model_id, gid ORDER BY at DESC",
                             (RUNTIME_PREFIX + "%",)).fetchall():
            n += self._one_lease_per_runtime(con, r["model_id"], keep=r["gid"], now=self._now()) \
                if con.execute("SELECT COUNT(DISTINCT COALESCE(m.group_id, l.lease_id)) FROM leases l "
                               "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id WHERE "
                               "l.state='active' AND l.model_id=?",
                               (r["model_id"],)).fetchone()[0] > 1 else 0
        return n

    def _grant_group(self, con, t: _Ticket, idx: int, opt: dict, *, tier: str, ttl_s: float,
                     evictable: bool, loading: bool, now: float,
                     holder_pid: Optional[int] = None, settle: bool = False) -> Lease:
        gid = uuid.uuid4().hex[:12]
        phase = LOADING if loading else READY
        for n, g in enumerate(sorted(opt)):
            lid = gid if n == 0 else f"{gid}-{g}"
            con.execute(
                "INSERT INTO leases (lease_id, gpu_index, model_id, tier, vram_gb, state, "
                "created_at, heartbeat_at, ttl_s, caller) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (lid, g, t.model_id, tier, float(opt[g]), "active", now, now, float(ttl_s), t.caller))
            con.execute(
                "INSERT OR REPLACE INTO lease_meta (lease_id, group_id, phase, evictable, priority, "
                "last_used, opt, exclusive, planned_gb, settle, settled_at, whole, ram_gb) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lid, gid, phase, int(bool(evictable)), t.priority, now, idx, int(t.exclusive),
                 float(opt[g]), int(bool(settle) and not t.exclusive), now, int(t.exclusive),
                 float(t.ram_gb) if n == 0 else 0.0))
        if holder_pid:
            self._put_holder(con, gid, int(holder_pid))
        con.execute("UPDATE lease_meta SET base_gb=planned_gb, base_ram_gb=?, serial=?, "
                    "request_id=?, profile=?, profile_placement=? WHERE group_id=?",
                    (float(t.ram_gb), int(bool(t.serial)), t.request_id, t.profile,
                     t.placements[idx] if idx < len(t.placements)
                     else (t.placements[0] if len(t.placements) == 1 else ""), gid))
        con.execute("UPDATE lease_meta SET base_ram_gb=0 WHERE group_id=? AND lease_id != ?",
                    (gid, gid))
        self._one_lease_per_runtime(con, t.model_id, keep=gid, now=now)
        primary = min(opt)
        return Lease(
            lease_id=gid, gpu_index=primary, model_id=t.model_id, tier=tier,
            vram_gb=round(sum(opt.values()), 2), state="active", created_at=now,
            heartbeat_at=now, ttl_s=float(ttl_s), caller=t.caller, group_id=gid,
            gpus=tuple(sorted(opt)), vram_by_gpu=dict(opt), option=idx, phase=phase,
            evictable=bool(evictable), priority=t.priority, exclusive=t.exclusive,
            planned_gb=round(sum(opt.values()), 2), settle=bool(settle) and not t.exclusive,
            holder_pid=int(holder_pid or 0), whole=t.exclusive, ram_gb=float(t.ram_gb))

    # ---- queue ---------------------------------------------------------
    def _upsert_ticket(self, con, t: _Ticket, now: float) -> None:
        # INSERT OR REPLACE with the ORIGINAL enqueued_at: a ticket reaped while
        # its waiter was busy evicting comes back at its old position.
        con.execute(
            "INSERT OR REPLACE INTO lease_queue (ticket_id, model_id, priority, rank, gpus, options, "
            "caller, pid, enqueued_at, seen_at, reason, exclusive, ram_gb, grows, caller_unit, "
            "work) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, COALESCE((SELECT reason FROM lease_queue WHERE "
            "ticket_id=?), ''), ?, ?, ?, ?, ?)",
            (t.ticket_id, t.model_id, t.priority, t.rank,
             "," + ",".join(str(g) for g in sorted(t.gpus)) + ",",
             json.dumps([{str(g): v for g, v in o.items()} for _, o in t.opts]),
             t.caller, t.pid, t.enqueued_at, now, t.ticket_id, int(t.exclusive), float(t.ram_gb),
             str(t.grows or ""), ",".join(sorted(t.unit_set)), str(t.work or "")))

    def _set_ticket_reason(self, ticket_id: str, reason: str) -> None:
        try:
            with self._connect() as con:
                con.execute("UPDATE lease_queue SET reason=? WHERE ticket_id=?", (reason, ticket_id))
        except sqlite3.Error:  # pragma: no cover — the next round writes it again
            pass

    def _drop_ticket(self, ticket_id: str) -> None:
        try:
            with self._connect() as con:
                con.execute("DELETE FROM lease_queue WHERE ticket_id=?", (ticket_id,))
        except sqlite3.Error:  # pragma: no cover — the stale reaper gets it later
            pass

    def _reap_tickets(self, con, now: float, *, keep: str = "") -> int:
        cur = con.execute("DELETE FROM lease_queue WHERE seen_at < ? AND ticket_id != ?",
                          (now - _TICKET_STALE_S, keep))
        return cur.rowcount

    def _queue_rows(self, con) -> list[dict]:
        rows = con.execute(
            "SELECT * FROM lease_queue ORDER BY rank, enqueued_at, ticket_id").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["gpus"] = {int(x) for x in str(r["gpus"]).split(",") if x.strip()}
            out.append(d)
        return out

    def queue_report(self, gpu_index: Optional[int] = None) -> list[dict]:
        """Waiting requests in service order (per GPU when ``gpu_index`` is set).

        A READ: it writes nothing. A ticket whose waiter went silent is left
        out here and deleted by the next admission round or the GPU owner's
        housekeeping (:meth:`housekeep`) — before, every report deleted them
        itself, so every reader of the queue took the write lock (68 of the 92
        "database is locked" of 2026-11-15 came from here)."""
        con = self._connect()
        try:
            now = self._now()
            out = []
            held_memo: dict = {}
            for r in self._queue_rows(con):
                if float(r["seen_at"]) < now - _TICKET_STALE_S:
                    continue
                if gpu_index is not None and gpu_index not in r["gpus"]:
                    continue
                out.append({
                    "position": len(out) + 1, "model_id": r["model_id"],
                    "priority": r["priority"], "caller": r["caller"], "pid": r["pid"],
                    "gpus": sorted(r["gpus"]), "waited_s": round(now - r["enqueued_at"], 1),
                    "reason": r["reason"], "ticket_id": r["ticket_id"],
                    "enqueued_at": r["enqueued_at"],
                    "exclusive": bool(r["exclusive"]) if "exclusive" in r else False,
                    "options": _parse_options(r.get("options")),
                    # holds nothing while its own run's writing holds it (A)
                    "held": self._held_by_writing(con, r, held_memo),
                })
            return out
        finally:
            con.close()

    # ---- eviction ------------------------------------------------------
    def _group_members(self, con, group_id: str) -> list[sqlite3.Row]:
        return con.execute(
            "SELECT l.lease_id, l.gpu_index, l.vram_gb, l.model_id, l.state, m.phase "
            "FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id WHERE m.group_id=?",
            (group_id,)).fetchall()

    def _group_pid(self, con, lease_ids: list[str]) -> Optional[int]:
        """The engine process holding this lease group, or None when there
        is no live process of PROVEN identity (see :meth:`_group_engine`)."""
        eng = self._group_engine(con, lease_ids)
        return int(eng["pid"]) if eng else None

    def _started_at(self, pid: int) -> Optional[float]:
        """Epoch start of ``pid``: injected, else from the same start ticks
        the holder identity uses (boot time + ticks / CLK_TCK, one reader
        for both identities), else psutil (no /proc: not Linux)."""
        if self._proc_started_at is not None:
            return self._proc_started_at(int(pid))
        boot = _boot_epoch()
        if boot is not None:
            try:
                ticks = self._proc_start(int(pid))
            except Exception:  # noqa: BLE001 — unreadable: unknown, never "the same"
                return None
            return None if ticks is None else boot + float(ticks) / _clk_tck()
        from okuro.inference import engine_registry

        return engine_registry._proc_started_at(int(pid))

    def _same_process(self, pid: int, *, ticks: int = 0, started_at: float = 0.0) -> bool:
        """``pid`` still runs the process okuro recorded (pid + start ticks,
        or pid + "running at the registry row's time") — never on a guess."""
        from okuro.inference import proc_signal

        if int(pid) <= 0 or not self._pid_alive(int(pid)):
            return False
        return proc_signal.same_process(int(pid), ticks=ticks or None,
                                        started_at=started_at or None,
                                        ticks_of=self._proc_start, started_of=self._started_at)

    def _group_engine(self, con, lease_ids: list[str]) -> Optional[dict]:
        """``{pid, ticks, started_at}`` of the engine process holding this
        lease group — from the engine registry (same db: its pid, running
        since before its row's ``started_at``) or the group's engine holder
        (pid + start ticks). None when no live process of PROVEN identity
        holds it: a pid the kernel gave to another program since (pid space
        wraps within a day here, p0 S1-18) is never an engine to stop."""
        if not lease_ids:
            return None
        q = ",".join("?" * len(lease_ids))
        try:
            rows = con.execute(f"SELECT pid, started_at FROM engines WHERE lease_id IN ({q})",
                               lease_ids).fetchall()
        except sqlite3.OperationalError:  # no engine registry on this db yet
            rows = []
        for r in rows:
            pid, started = int(r["pid"] or 0), float(r["started_at"] or 0.0)
            if pid > 0 and started > 0 and self._same_process(pid, started_at=started):
                return {"pid": pid, "ticks": int(self._proc_start(pid) or 0), "started_at": started}
        try:
            # an engine-held lease names its engine itself (its registry row
            # may be another process's since: one row per model id)
            row = con.execute(
                f"SELECT h.pid, h.start_ticks FROM lease_holder h JOIN lease_meta m "
                f"ON m.group_id=h.group_id WHERE m.lease_id IN ({q}) AND h.engine=1 LIMIT 1",
                lease_ids).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row and int(row["pid"] or 0) > 0 and int(row["start_ticks"] or 0) > 0 \
                and self._same_process(int(row["pid"]), ticks=int(row["start_ticks"])):
            return {"pid": int(row["pid"]), "ticks": int(row["start_ticks"]), "started_at": 0.0}
        return None

    def _in_flight(self, con, group_id: str) -> int:
        rows = con.execute("SELECT pid, n FROM lease_use WHERE lease_id=? AND n > 0",
                           (group_id,)).fetchall()
        return sum(int(r["n"]) for r in rows if self._pid_alive(int(r["pid"])))

    # ---- the writing guard (owner rule 2026-11-20) ------------------------------
    def writing_of(self, unit: str) -> Optional[dict]:
        """The LIVE writing declaration of ``unit`` (writing_guard owns and
        writes it; the broker only reads), or None — what the gateway checks
        before it records a model as one the unit writes with."""
        con = self._connect()
        try:
            return self._writing_of(con, unit)
        finally:
            con.close()

    def _writing_of(self, con, unit: str) -> Optional[dict]:
        """The LIVE writing declaration of ``unit``, or None: none, or its
        process is gone / the pid runs another program now."""
        if not unit:
            return None
        try:
            row = con.execute("SELECT * FROM writing_units WHERE unit=?", (str(unit),)).fetchone()
        except sqlite3.OperationalError:          # a ledger from before the guard
            return None
        if row is None or not self._same_process(int(row["pid"]), ticks=int(row["start_ticks"])):
            return None
        return dict(row)

    def _guarded(self, con, unit: str, memo: Optional[dict] = None) -> frozenset:
        """The model ids ``unit`` writes with while it writes — its helpers as
        recorded on its LIVE declaration (:meth:`note_helper`); empty without
        one. ``memo`` (one round's) reads each unit once."""
        if not unit:
            return frozenset()
        if memo is not None and unit in memo:
            return memo[unit]
        out: frozenset = frozenset()
        decl = self._writing_of(con, unit)
        if decl is not None:
            try:
                out = frozenset(str(r["model_id"]) for r in con.execute(
                    "SELECT model_id FROM writing_helpers WHERE unit=? AND pid=? AND start_ticks=?",
                    (str(unit), int(decl["pid"]), int(decl["start_ticks"]))).fetchall())
            except sqlite3.OperationalError:      # a ledger from before the helpers table
                out = frozenset()
        if memo is not None:
            memo[unit] = out
        return out

    def _held_by_writing(self, con, r: dict, memo: Optional[dict] = None) -> bool:
        """Queued row ``r`` waits ONLY for its own run's writing NOW: its
        last round typed it wait_reason.GPU_WRITING (F1) and a unit it is
        asked for still has a LIVE writing declaration.

        Owner decision 2026-11-24 (A) — an explicit exception to "the head is
        never overtaken", valid only while that holds: such a row holds
        NOTHING — no VRAM head reservation (:meth:`_reservations`), no place
        in the host-RAM FIFO, no part of a later ticket's wait or estimate.
        The moment the writing ends (its declaration gone) it is ahead again
        by its own (rank, enqueued_at) — before its own next round has
        cleared its ``wait`` — so it keeps its order against later tickets.
        ``memo`` (one round's) reads each unit's declaration once."""
        if str(r.get("wait") or "") != GPU_WRITING:
            return False
        for u in sorted({x for x in str(r.get("caller_unit") or "").split(",") if x}):
            key = ("writing", u)
            if memo is not None and key in memo:
                live = memo[key]
            else:
                live = self._writing_of(con, u) is not None
                if memo is not None:
                    memo[key] = live
            if live:
                return True
        return False

    def _guarded_by(self, con, units: Iterable[str], memo: Optional[dict] = None) -> dict:
        """``{model id: unit}`` — every helper of every writing unit in
        ``units`` (a shared start is asked for several)."""
        out: dict = {}
        for u in sorted({str(x) for x in units if x}):
            for m in self._guarded(con, u, memo):
                out.setdefault(m, u)
        return out

    def _idle_victim(self, con, r) -> Optional[_Victim]:
        """The engine lease group of row ``r`` (an evictable, ready lease
        row) as a victim okuro may evict now, or None: a request in flight on
        it (never killed to make room), a member not READY, or no process of
        proven identity to stop (evicting the lease would free nothing)."""
        gid = r["group_id"]
        if self._in_flight(con, gid) > 0:
            return None
        members = [m for m in self._group_members(con, gid) if m["state"] == "active"]
        if any(m["phase"] != READY for m in members):
            return None
        eng = self._group_engine(con, [m["lease_id"] for m in members])
        if not eng:
            return None
        return _Victim(group_id=gid, model_id=r["model_id"], pid=int(eng["pid"]),
                       lease_ids=[m["lease_id"] for m in members],
                       vram_by_gpu={m["gpu_index"]: float(m["vram_gb"]) for m in members},
                       ticks=int(eng["ticks"] or 0), started_at=float(eng["started_at"] or 0),
                       warm=self._is_warm(r["last_used"]),
                       idle_s=max(0.0, self._now() - float(r["last_used"] or 0.0)))

    def _named_by_waiters(self, con, t: "_Ticket") -> tuple[set, set]:
        """``(groups, model ids)`` another queued request names — a job
        start's group, a new lease's model: unloaded for a waiter only LAST,
        when nothing else makes it fit (it would be loaded again soon), never
        protected outright — a request queued behind the head must not hold
        the head off (2026-11-20 17:36: the gpu0 ComfyUI's next picture named
        it, the writer at the head needed its idle cache, both waited for
        each other)."""
        groups, models = set(), set()
        for r in self._queue_rows(con):
            if r["ticket_id"] == t.ticket_id:
                continue
            if r.get("grows"):
                groups.add(str(r["grows"]))
            if r.get("model_id"):
                models.add(str(r["model_id"]))
        return groups, models

    def _plan_unload(self, con, t: "_Ticket", *, short: dict, use,
                     fits_vram: Optional[Callable[..., bool]], ram_short_gb: Optional[float],
                     runtimes_ok: bool) -> Optional[tuple[list, list]]:
        """THE unload planner for a waiter that does not fit (GPU placement
        B, step 1): what to take away so it fits, chosen from ONE list of
        every tenant okuro may reclaim — on the short cards for VRAM
        (``short``), on any card for host RAM (one pool, ``ram_short_gb``):

        - idle evictable ENGINES (:meth:`_idle_victim`) — evicted;
        - idle managed RUNTIMES with no job open (:meth:`_reclaimable_runtimes`,
          ``runtimes_ok``) — an idle ComfyUI's cache freed through its own
          port (RECLAIM_FREE: its booking stays), anything else, a cache
          whose free is not enough, or one whose free this wait already
          asked for (it did not make the room), stopped (RECLAIM_STOP).

        Cheapest first, counting the reload: COLD before WARM across kinds (a
        tenant used within WARM_WINDOW_S is unloaded only when no cold one
        makes room — owner 2026-11-21, no ping-pong), within the same warmth
        engines before runtimes (an engine stop < 1 s, a ComfyUI /free 4–22 s),
        longest idle first, a free before a stop. A tenant another queued
        request names comes after every other one (last resort, never
        excluded: a follower may not hold the head off). Never the asker's own group, never one this wait asked
        within RECLAIM_RETRY_S (one kept is left out; one going is counted as
        going with what it was asked), and an eviction under way counts as
        going. THE WRITING GUARD (owner rule 2026-11-20): a load or a start
        sent by a unit that is writing prompts (``t.unit_set``: its caller
        unit, or every unit a shared start is made for — with a live
        declaration, writing_guard.declare) never takes the models that unit
        writes with (:meth:`_guarded`: its writer, its judge) — they are left
        out like the asker's own group, and are named in ``t.writing`` for its
        wait reason.

        "Fits" is the admission check itself — ``fits_vram(gone, freed)``,
        :meth:`_available`, the function the cap (:meth:`_reach`) is — and,
        when host RAM is short, the host RAM the set gives back. Returns
        ``(engine victims, [(gpu, group, model id, action)])`` of NEW actions:
        the fewest that make it fit (a tenant the fit does not need is
        dropped, a stop a free can replace becomes a free). ``([], [])``: what
        is going already makes it fit. None: not even every reclaimable tenant
        together makes it fit — nothing is unloaded, the waiter waits."""
        asked = self._recently_asked(t)
        going = {gid: t.acts.get(gid, RECLAIM_STOP) for gid in asked if gid not in t.kept}
        for r in con.execute("SELECT DISTINCT m.group_id FROM leases l JOIN lease_meta m "
                             "ON m.lease_id=l.lease_id WHERE l.state='active' AND m.phase=?",
                             (EVICTING,)).fetchall():
            going.setdefault(r["group_id"], _EVICT)
        named_groups, named_models = self._named_by_waiters(con, t)
        skip = {t.grows} | set(asked) | set(going)
        # the writing guard: the unit's own load never unloads what it writes
        # with while it writes (no plan without them = this card does not fit)
        guarded = self._guarded_by(con, t.unit_set)
        kept: list[str] = []
        #: the lease groups left out for the writing (busy or idle): F1's check
        kept_groups: list[str] = []

        def named(gid: str, model: str) -> bool:
            return gid in named_groups or str(model) in named_models
        if ram_short_gb is None:
            cards = sorted({int(g) for g in short})
        else:
            cards = sorted(set(self._gpu_totals or {}) | set(short) | {
                int(r[0]) for r in con.execute("SELECT DISTINCT gpu_index FROM leases "
                                               "WHERE state='active'").fetchall()})
        engines: list[_Victim] = []
        if cards:
            q = ",".join("?" * len(cards))
            seen: set = set()
            for r in sorted(con.execute(
                    "SELECT l.lease_id, l.gpu_index, l.model_id, l.tier, m.group_id, m.last_used "
                    "FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                    "WHERE l.state='active' AND m.evictable=1 AND m.phase='ready' "
                    f"AND l.tier != 'pinned' AND l.gpu_index IN ({q})", cards).fetchall(),
                    key=self._victim_rank()):
                gid = r["group_id"]
                if gid in seen or gid in skip:
                    continue
                seen.add(gid)
                if lease_bundle(r["model_id"]) in guarded:
                    if lease_bundle(r["model_id"]) not in kept:
                        kept.append(lease_bundle(r["model_id"]))
                    kept_groups.append(gid)
                    continue
                v = self._idle_victim(con, r)
                if v is not None:
                    engines.append(v)
        if kept:
            units = list(t.writing[0]) if t.writing else []
            prev = list(t.writing[1]) if t.writing else []
            t.writing = (units + sorted({guarded[m] for m in kept} - set(units)),
                         prev + [m for m in kept if m not in prev])
        runtimes: list[tuple] = []
        cache: dict[str, bool] = {}
        if runtimes_ok:
            attributed: dict = {}
            for g in cards:
                for gid, model in self._reclaimable_runtimes(con, g, exclude=skip):
                    runtimes.append((self._active_at(con, gid), g, gid, model))
                    if g not in attributed:
                        attributed[g] = self._attribution(con, g, use or {})[0]
                    b, u, _k = attributed[g].get(gid) or (0.0, 0.0, False)
                    ram_cache = self._group_ram(con, gid) - float(self._base(con, gid)[1] or 0)
                    # a cache above its booking: a free first (a runtime with
                    # no free call is stopped by the reclaimer — it gives more).
                    # A free already asked in this wait did not make the room
                    # (it is asked again): the next ask is a stop
                    cache[gid] = t.acts.get(gid) != RECLAIM_FREE and (
                        float(u or 0) - float(b or 0) > _CACHE_EPS_GB
                        or ram_cache > _CACHE_EPS_GB)
            runtimes.sort(key=lambda x: x[0])           # least recently active first

        def ram_back(gid: str, act: str) -> float:
            ram = self._group_ram(con, gid)
            if act == RECLAIM_FREE:
                return max(0.0, ram - float(self._base(con, gid)[1] or 0.0))
            return ram

        def ok(plan: dict) -> bool:
            gone = {g for g, a in plan.items() if a != RECLAIM_FREE}
            freed = {g for g, a in plan.items() if a == RECLAIM_FREE}
            if fits_vram is not None and not fits_vram(gone, freed):
                return False
            return ram_short_gb is None or sum(
                ram_back(g, a) for g, a in plan.items()) >= float(ram_short_gb) - 1e-9

        plan = dict(going)
        if going and ok(plan):
            return [], []
        # COLD BEFORE WARM ACROSS KINDS (owner 2026-11-21: "intelligent, fast,
        # no ping-pong"): an idle ComfyUI cache nobody used for WARM_WINDOW_S
        # goes before an engine used within it — evicting a warm writer or
        # vision model costs its reload (avg 8-19 s, max ~80 s) on the next
        # request, a /free of a cold cache 4-22 s once; measured 2026-11-21
        # 12:50: writer and vision evicted each other while gpu0's ComfyUI kept
        # a cold 12.9 GB cache. Within the same warmth an engine stop (< 1 s)
        # goes before a ComfyUI /free. A tenant a queued request names: last.
        tiers = []
        for followed in (False, True):
            for warm in (False, True):
                tiers.append([(v.group_id, _EVICT) for v in engines
                              if named(v.group_id, v.model_id) == followed and v.warm == warm])
                tiers.append([(gid, RECLAIM_FREE if cache.get(gid) else RECLAIM_STOP)
                              for at, _g, gid, m in runtimes
                              if named(gid, m) == followed and self._is_warm(at) == warm])
        order = [x for tier in tiers for x in tier]
        chosen: list[str] = []
        fit = False
        for gid, act in order:
            plan[gid] = act
            chosen.append(gid)
            if ok(plan):
                fit = True
                break
            if act == RECLAIM_FREE:
                # its free is not enough: its stop gives it all — before a
                # warmer tenant is touched (the fewest, the coldest first)
                plan[gid] = RECLAIM_STOP
                if ok(plan):
                    fit = True
                    break
        if not fit:
            # F1, THE WRITING GUARD's typed wait: not even every tenant okuro may
            # reclaim makes it fit while the models its units write with stay —
            # with them gone too (idle or answering a prompt now) it would: only
            # the writing keeps it out (wait_reason.GPU_WRITING, set by the round)
            if kept_groups and ok(dict(plan, **{g: _EVICT for g in kept_groups})):
                t.writing_holds = True
            return None
        for gid in reversed(chosen):      # the fewest: warmest / latest dropped first
            rest = {k: a for k, a in plan.items() if k != gid}
            if ok(rest):
                plan = rest
        for gid in chosen:                # a stop a free can replace
            if plan.get(gid) == RECLAIM_STOP and cache.get(gid):
                trial = dict(plan, **{gid: RECLAIM_FREE})
                if ok(trial):
                    plan = trial
        new = {gid: a for gid, a in plan.items() if gid not in going}
        return ([v for v in engines if v.group_id in new],
                [(g, gid, model, new[gid]) for _at, g, gid, model in runtimes if gid in new])

    def _pick_victims(self, con, short: dict[int, float], *,
                      exclude: Iterable[str] = (),
                      fits: Optional[Callable[[set], bool]] = None) -> list[_Victim]:
        """Idle evictable lease groups that together cover ``short`` (GB per
        GPU): cold before warm (idle ≥ WARM_WINDOW_S, R7 anti-thrash), then
        BURST before WARM, least recently used first; a picked victim the fit
        does not need is dropped again (:meth:`_prune`). Empty when they
        can't — then evicting would free VRAM for nothing. ``exclude`` = lease
        groups never picked (the one that grows). ``fits(gone)`` — the
        waiter's own admission check with those groups gone (:meth:`_round`):
        when given it decides "covered", not the victims' bookings — what an
        eviction gives back is what admission counts for it (max(booked,
        used) on the ledger, its bytes on the free side; hotfix 2026-11-17)."""
        exclude = set(exclude)
        gpus = sorted(short)
        q = ",".join("?" * len(gpus))
        # R7 anti-thrash (step 4): cold victims before warm ones, then BURST
        # before WARM tier, least recently used first; a victim the fit does
        # not need stays (_prune)
        rows = sorted(con.execute(
            "SELECT l.lease_id, l.gpu_index, l.model_id, l.tier, m.group_id, m.last_used FROM leases l "
            "JOIN lease_meta m ON m.lease_id=l.lease_id "
            "WHERE l.state='active' AND m.evictable=1 AND m.phase='ready' AND l.tier != 'pinned' "
            f"AND l.gpu_index IN ({q})", gpus).fetchall(), key=self._victim_rank())
        freed = {g: 0.0 for g in short}
        chosen: dict[str, _Victim] = {}
        for r in rows:
            g, gid = r["gpu_index"], r["group_id"]
            if gid in chosen or gid in exclude or (fits is None and freed[g] >= short[g]):
                continue
            v = self._idle_victim(con, r)
            if v is None:
                continue
            chosen[gid] = v
            for gg, gb in v.vram_by_gpu.items():
                if gg in freed:
                    freed[gg] += float(gb)
            if fits is not None and fits(set(chosen)):
                # the fewest victims, cold first, that make it fit
                return self._prune(list(chosen.values()),
                                   lambda vs: fits({v.group_id for v in vs}))
        if fits is None and chosen and all(freed[g] >= short[g] - 1e-9 for g in short):
            return self._prune(list(chosen.values()), lambda vs: all(
                sum(v.vram_by_gpu.get(g, 0.0) for v in vs) >= short[g] - 1e-9 for g in short))
        return []

    def _stop_victim(self, v: _Victim) -> bool:
        """Stop the victim BY IDENTITY, checked at the moment of action (it
        was read when the victim was picked, a stop hook may run seconds
        later). Not the same process any more → ours is gone: True, and
        nothing is signalled. The default hook stops it through one pidfd
        (SIGTERM → grace → SIGKILL to that process only)."""
        from okuro.inference import proc_signal

        if not self._same_process(v.pid, ticks=v.ticks, started_at=v.started_at):
            log.warning("eviction of %s: pid %s no longer runs it — nothing signalled",
                        v.model_id, v.pid)
            return True
        if self._stop_hook is default_stop_hook:
            return proc_signal.stop_process(v.pid, ticks=v.ticks or None,
                                            started_at=v.started_at or None, grace_s=_STOP_GRACE_S)
        return bool(self._stop_hook(v.pid))

    def _evict(self, victims: list[_Victim]) -> None:
        self._evicting_now.update(v.group_id for v in victims)
        try:
            for v in victims:
                self._evict_one(v)
        finally:
            self._evicting_now.difference_update(v.group_id for v in victims)

    def _evict_one(self, v: _Victim) -> None:
        before = self._probe_free()
        # what its process holds now: the release is confirmed against it (R7)
        v.held = self._victim_bytes(v, self._use()) or {}
        gone = False
        try:
            gone = self._stop_victim(v)
        except Exception:  # noqa: BLE001
            log.exception("stop hook failed for %s (pid %s)", v.model_id, v.pid)
        back = self._await_vram_back(v, before) if gone else False
        log.info("evicted %s (pid %s): process %s, VRAM %s", v.model_id, v.pid,
                 "stopped" if gone else "NOT stopped",
                 "back" if back else "not observed back")
        self._finish_eviction(v, gone, back=back)

    def _victim_bytes(self, v: _Victim, use) -> Optional[dict[int, float]]:
        """``{gpu: GB}`` the victim's own process holds now on its cards (0 on
        a card it no longer holds; 0 everywhere once that process — pid AND
        identity — is gone), or None when the process table is unread."""
        if use is None or (self._process_probe is None and self._free_probe is not None):
            return None                     # unread, or injected hardware without a table
        mine = v.pid > 0 and self._same_process(v.pid, ticks=v.ticks, started_at=v.started_at)
        out: dict[int, float] = {}
        for g in v.vram_by_gpu:
            gb = (use.get(int(g)) or {}).get(v.pid) if mine else 0.0
            if mine and v.pid in (use.get(int(g)) or {}) and gb is None:
                return None                 # present, its use unreadable: unknown, never 0
            out[int(g)] = float(gb or 0.0)
        return out

    def _release_back(self, v: _Victim, before: Optional[dict[int, float]] = None,
                      use=None) -> bool:
        """R7: is the victim's memory CONFIRMED back — at least
        _RELEASE_BACK_FRACTION of what its process held (its booking when
        that was unread)? By its own bytes in the process table; by the free
        side (``before`` = nvidia-smi free before the stop) only when the
        table is unread. Unknown is never "back"."""
        base = {int(g): float(gb) for g, gb in (v.held or v.vram_by_gpu).items()}
        now = self._victim_bytes(v, self._use() if use is None else use)
        if now is not None:
            return all(now.get(g, 0.0) <= (1.0 - _RELEASE_BACK_FRACTION) * gb + 1e-6
                       for g, gb in base.items())
        if not before:
            return False
        free = self._probe_free()
        return all(free.get(g) is not None and g in before
                   and free[g] >= before[g] + _RELEASE_BACK_FRACTION * gb - 1e-6
                   for g, gb in base.items())

    def _await_vram_back(self, v: _Victim, before: dict[int, float]) -> bool:
        watch = {g: need for g, need in v.vram_by_gpu.items() if g in before}
        if not watch:
            return True  # no nvidia-smi: nothing to observe
        deadline = self._now() + self._vram_back_wait_s
        # Bounded by reads as well as by time, so an injected clock that does
        # not advance can never turn this into a hang.
        reads_left = int(self._vram_back_wait_s / 0.25) + 1
        while True:
            if self._release_back(v, before):
                return True
            reads_left -= 1
            if self._now() >= deadline or reads_left <= 0:
                log.warning("eviction of %s: VRAM not observed back within %.0fs",
                            v.model_id, self._vram_back_wait_s)
                return False
            self._sleep(0.25)

    def _finish_eviction(self, v: _Victim, gone: bool, *, back: bool = True) -> None:
        """End the victim's lease once its release is CONFIRMED (R7). Stopped
        but not measured back: the booking STAYS (phase EVICTING: never picked
        or granted into again) and a ``release_unconfirmed`` event flags it;
        :meth:`_confirm_releases` ends it once its process is gone or its
        bytes are back. Not stopped: kept, never picked again."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            if gone and back:
                self._end_group(con, v.group_id, "evicted", now=self._now(), drop_engines=True)
            elif gone:
                now_b = self._victim_bytes(v, self._use())
                g = min(v.vram_by_gpu) if v.vram_by_gpu else None
                held = sum((v.held or v.vram_by_gpu).values())
                still = "unread" if now_b is None else f"{sum(now_b.values()):.1f} GB"
                gpu_events.insert(con, "release_unconfirmed", at=self._now(), gpu=g,
                                  subject=str(v.model_id), lease_id=v.group_id, from_gb=held,
                                  to_gb=None if now_b is None else sum(now_b.values()),
                                  detail=(f"stopped (pid {v.pid}), but its memory is not measured "
                                          f"back within {self._vram_back_wait_s:.0f} s: held "
                                          f"{held:.1f} GB, still {still}; the booking stays until "
                                          f"its process is gone or its memory is back"))
                self._releasing[v.group_id] = v
                log.warning("eviction of %s (pid %s) not confirmed: its booking stays until its "
                            "memory is measured back", v.model_id, v.pid)
            else:
                # The process would not stop: never pick it again, keep the lease.
                con.execute("UPDATE lease_meta SET phase=?, evictable=0 WHERE group_id=?",
                            (READY, v.group_id))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        if gone and back:
            self._signal_wake()

    @property
    def _evicting_now(self) -> set:
        """Groups an evictor in THIS process is stopping / waiting for now."""
        return self.__dict__.setdefault("_evicting_now_store", set())

    @property
    def _releasing(self) -> dict:
        """``{group: _Victim}`` — evictions stopped but not yet confirmed back
        (this process; after a restart the ledger's EVICTING rows say it)."""
        return self.__dict__.setdefault("_releasing_store", {})

    def _confirm_releases(self, con, use) -> int:
        """R7: end every EVICTING group no eviction is busy with whose release
        is now confirmed — its process gone (pid and identity), or its bytes
        measured back. On the caller's open transaction; ``use`` = the process
        table read before the lock (None: unread — only a group whose process
        is gone ends). Returns the groups ended."""
        rows = con.execute(
            "SELECT DISTINCT m.group_id, l.model_id FROM leases l JOIN lease_meta m "
            "ON m.lease_id=l.lease_id WHERE l.state='active' AND m.phase=?", (EVICTING,)).fetchall()
        n = 0
        for r in rows:
            gid = r["group_id"]
            if gid in self._evicting_now:
                continue                       # its evictor is still waiting for it
            v = self._releasing.get(gid)
            members = [m for m in self._group_members(con, gid) if m["state"] == "active"]
            if v is None:
                # after a restart: the engine of record, else no process (gone)
                eng = self._group_engine(con, [m["lease_id"] for m in members]) or {}
                v = _Victim(group_id=gid, model_id=str(r["model_id"]), pid=int(eng.get("pid") or 0),
                            lease_ids=[m["lease_id"] for m in members],
                            vram_by_gpu={m["gpu_index"]: float(m["vram_gb"]) for m in members},
                            ticks=int(eng.get("ticks") or 0),
                            started_at=float(eng.get("started_at") or 0.0))
            gone = v.pid <= 0 or not self._same_process(v.pid, ticks=v.ticks,
                                                         started_at=v.started_at)
            if not gone and (use is None or not self._release_back(v, use=use)):
                continue
            n += self._end_group(con, gid, "evicted", now=self._now(), drop_engines=True)
            self._releasing.pop(gid, None)
            log.info("eviction of %s confirmed: its memory is back", r["model_id"])
        return n

    def evict(self, lease_id: str, *, force: bool = False) -> bool:
        """Stop the engine holding ``lease_id`` for real and drop its lease.

        Refuses (False) while a request is in flight on it, unless ``force``.
        False as well when the lease is not active. With no known process the
        lease is simply released.
        """
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            self._reap_locked(con)
            gid, ids = self._group_of(con, lease_id)
            q = ",".join("?" * len(ids))
            active = con.execute(f"SELECT lease_id, gpu_index, vram_gb, model_id FROM leases "
                                 f"WHERE state='active' AND lease_id IN ({q})", ids).fetchall()
            if not active or (not force and self._in_flight(con, gid) > 0):
                con.execute("COMMIT")
                return False
            con.execute("UPDATE lease_meta SET phase=? WHERE group_id=?", (EVICTING, gid))
            eng = self._group_engine(con, ids)
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        victim = _Victim(group_id=gid, model_id=active[0]["model_id"], pid=int((eng or {}).get("pid") or 0),
                         lease_ids=[r["lease_id"] for r in active],
                         vram_by_gpu={r["gpu_index"]: float(r["vram_gb"]) for r in active},
                         ticks=int((eng or {}).get("ticks") or 0),
                         started_at=float((eng or {}).get("started_at") or 0.0))
        if not victim.pid:
            self._finish_eviction(victim, True)
            return True
        self._evict([victim])
        return True

    # ---- use + phase ---------------------------------------------------
    def _group_of(self, con, lease_id: str) -> tuple[str, list[str]]:
        row = con.execute("SELECT group_id FROM lease_meta WHERE lease_id=?", (lease_id,)).fetchone()
        if row is None:
            return lease_id, [lease_id]
        gid = row["group_id"]
        ids = [r["lease_id"] for r in con.execute(
            "SELECT lease_id FROM lease_meta WHERE group_id=?", (gid,)).fetchall()]
        return gid, ids or [lease_id]

    def begin_use(self, lease_id: str, *, pid: Optional[int] = None) -> Optional[bool]:
        """Count one request in flight on ``lease_id`` (for holder ``pid``).

        True — counted, the lease is safe from eviction until :meth:`end_use`.
        False — the lease is gone or being evicted: do not use its engine.
        None — unknown lease (not in this ledger): nothing to protect.
        """
        pid = os.getpid() if pid is None else int(pid)
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            gid, ids = self._group_of(con, lease_id)
            q = ",".join("?" * len(ids))
            rows = con.execute(
                f"SELECT l.state, l.heartbeat_at, l.ttl_s, COALESCE(m.phase, 'ready') AS phase "
                f"FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                f"WHERE l.lease_id IN ({q})", ids).fetchall()
            if not rows:
                con.execute("COMMIT")
                return None
            now = self._now()
            if any(r["state"] != "active" or r["phase"] == EVICTING
                   or now - float(r["heartbeat_at"]) > float(r["ttl_s"]) for r in rows):
                con.execute("COMMIT")
                return False
            con.execute("INSERT INTO lease_use (lease_id, pid, n) VALUES (?,?,1) "
                        "ON CONFLICT(lease_id, pid) DO UPDATE SET n = n + 1", (gid, pid))
            con.execute("UPDATE lease_meta SET last_used=? WHERE group_id=?", (self._now(), gid))
            con.execute("COMMIT")
            return True
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def end_use(self, lease_id: str, *, pid: Optional[int] = None) -> None:
        pid = os.getpid() if pid is None else int(pid)
        with self._connect() as con:
            gid, _ = self._group_of(con, lease_id)
            con.execute("UPDATE lease_use SET n = MAX(0, n - 1) WHERE lease_id=? AND pid=?",
                        (gid, pid))
            con.execute("UPDATE lease_meta SET last_used=? WHERE group_id=?", (self._now(), gid))

    def in_flight(self, lease_id: str) -> int:
        """Requests in flight on ``lease_id`` across every live holder process."""
        con = self._connect()
        try:
            gid, _ = self._group_of(con, lease_id)
            return self._in_flight(con, gid)
        finally:
            con.close()

    def mark_ready(self, lease_id: str) -> bool:
        """End the load phase (engine healthy): the GPU may start its next load."""
        with self._connect() as con:
            gid, _ = self._group_of(con, lease_id)
            cur = con.execute("UPDATE lease_meta SET phase=? WHERE group_id=? AND phase=?",
                              (READY, gid, LOADING))
            done = cur.rowcount > 0
        if done:
            self._signal_wake()  # the GPU's load slot is free
        return done

    # ---- lifecycle -----------------------------------------------------
    def heartbeat(self, lease_id: str) -> bool:
        """Keep an active lease alive. A lease already past its TTL stays dead
        (False) even before a reap marked it: reads no longer reap, and a
        heartbeat must not revive what every read already leaves out."""
        now = self._now()
        with self._connect() as con:
            _, ids = self._group_of(con, lease_id)
            q = ",".join("?" * len(ids))
            cur = con.execute(
                f"UPDATE leases SET heartbeat_at=? WHERE state='active' AND (? - heartbeat_at) <= ttl_s "
                f"AND lease_id IN ({q})", (now, now, *ids))
            return cur.rowcount > 0

    def release(self, lease_id: str) -> bool:
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            gid, _ids = self._group_of(con, lease_id)
            ph = con.execute("SELECT m.phase FROM lease_meta m JOIN leases l ON "
                             "l.lease_id=m.lease_id WHERE m.group_id=? AND l.state='active' "
                             "LIMIT 1", (gid,)).fetchone()
            if ph is not None and ph["phase"] == EVICTING:
                # R7: a lease being evicted ends with its eviction, once its
                # memory is CONFIRMED back — not when its engine runner sees
                # the process die (engine._forget_dead) while the card still
                # holds its bytes
                con.execute("COMMIT")
                return True
            ended = self._end_group(con, gid, "released", now=self._now()) > 0
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        if ended:
            self._signal_wake()
        return ended

    # ---- THE lease-end path (R8) ------------------------------------------
    def _end_group(self, con, gid: str, state: str, *, now: float, why: str = "",
                   keep_uses: bool = False, drop_engines: bool = False) -> int:
        """End every active lease of group ``gid`` as ``state`` — the ONE
        place a lease ends (release, eviction, expiry, a holder gone), on the
        caller's open connection / transaction. In one step: the state,
        ``ended_at``, the in-flight rows (unless ``keep_uses``: an end nobody
        confirmed keeps its use evidence for the engine runner and the
        guard), the open job holds (job_holds — before 2026-11-17 expiry and
        both dead-holder paths left them open), the engine registry rows when
        ``drop_engines``, and — for an end the holder did not ask for
        (``why``) — one ``gpu_events`` row in the same commit. Returns the
        leases ended (0: nothing was active)."""
        members = [r["lease_id"] for r in con.execute(
            "SELECT lease_id FROM lease_meta WHERE group_id=?", (gid,)).fetchall()] or [gid]
        q = ",".join("?" * len(members))
        rows = con.execute(f"SELECT lease_id, gpu_index, model_id, vram_gb FROM leases "
                           f"WHERE state='active' AND lease_id IN ({q})", members).fetchall()
        if not rows:
            return 0
        n = con.execute(f"UPDATE leases SET state=? WHERE state='active' AND lease_id IN ({q})",
                        (state, *members)).rowcount
        con.execute("UPDATE lease_meta SET ended_at=? WHERE group_id=?", (now, gid))
        if not keep_uses:
            con.execute("DELETE FROM lease_use WHERE lease_id=?", (gid,))
        self.end_job(gid, at=now, con=con)
        if drop_engines:
            try:
                con.execute(f"DELETE FROM engines WHERE lease_id IN ({q})", members)
            except sqlite3.OperationalError:          # no engine registry on this db
                pass
        if why:
            primary = next((r for r in rows if r["lease_id"] == gid), rows[0])
            gpu_events.insert(con, state, at=now, gpu=int(primary["gpu_index"]),
                              subject=str(primary["model_id"]), lease_id=gid,
                              from_gb=sum(float(r["vram_gb"]) for r in rows), detail=why)
            log.warning("lease %s (%s) %s: %s", gid, primary["model_id"], state, why)
        return n

    def close_orphan_holds(self, con=None) -> int:
        """Close every open job hold whose lease is not active (rows earlier
        releases — or a process still running old code — left open: 10 on
        2026-11-16, oldest 15.5 h), at the lease's end. Returns rows closed."""
        own = con is None
        con = self._connect() if own else con
        try:
            return con.execute(
                "UPDATE job_holds SET ended_at = MAX(started_at, COALESCE((SELECT NULLIF(m.ended_at, 0) "
                "FROM lease_meta m WHERE m.lease_id = job_holds.lease_id), ?)) "
                "WHERE ended_at = 0 AND lease_id NOT IN (SELECT lease_id FROM leases "
                "WHERE state='active')", (self._now(),)).rowcount
        except sqlite3.OperationalError:
            return 0
        finally:
            if own:
                con.close()

    def _holder_live(self, h) -> bool:
        """The holder row's process runs, by identity (pid + start ticks)."""
        ticks = int((h["start_ticks"] if "start_ticks" in h.keys() else 0) or 0)
        return ticks > 0 and self._same_process(int(h["pid"]), ticks=ticks)

    def _still_held(self, con, gid: str) -> str:
        """Why a lease group past its TTL is still held (kept, only flagged —
        R8), or "" when nothing says so: its holder lives (pid + start time),
        or a request is in flight on it (live pids in ``lease_use``)."""
        try:
            h = con.execute("SELECT * FROM lease_holder WHERE group_id=?", (gid,)).fetchone()
        except sqlite3.OperationalError:
            h = None
        if h is not None and self._holder_live(h):
            return f"its holder pid {int(h['pid'])} lives"
        ph = con.execute("SELECT phase FROM lease_meta WHERE group_id=? LIMIT 1", (gid,)).fetchone()
        if ph is not None and ph["phase"] == EVICTING:
            # R7: its booking stays until the release is confirmed — it ends
            # through _confirm_releases (process gone, or its memory back)
            return "its eviction is not confirmed yet (its memory is not measured back)"
        used = self._in_flight(con, gid)
        if used > 0:
            return f"{used} request(s) in flight on it"
        return ""

    def refresh_live_holders(self) -> dict:
        """R8 — the GPU owner's liveness writer (its own thread): every active
        lease group whose holder process lives (pid + start time) gets
        ``heartbeat_at`` = now, LOADING and EVICTING leases included. A stalled
        owner pass, a growth waiting for minutes, a process running OLD code
        on this shared ledger: none of them sees the lease of a live holder
        past its TTL. The /proc reads run outside the write lock; one short
        transaction writes. ``{"groups", "refreshed"}``."""
        con = self._connect()
        try:
            try:
                rows = con.execute(
                    "SELECT h.* FROM lease_holder h WHERE h.start_ticks > 0 AND h.group_id IN ("
                    "SELECT m.group_id FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                    "WHERE l.state='active')").fetchall()
            except sqlite3.OperationalError:
                return {"groups": 0, "refreshed": 0}
            live = sorted({r["group_id"] for r in rows if self._holder_live(r)})
            if not live:
                return {"groups": 0, "refreshed": 0}
            q = ",".join("?" * len(live))
            con.execute("BEGIN IMMEDIATE")
            try:
                n = con.execute(
                    f"UPDATE leases SET heartbeat_at=? WHERE state='active' AND lease_id IN ("
                    f"SELECT lease_id FROM lease_meta WHERE group_id IN ({q}))",
                    (self._now(), *live)).rowcount
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
            return {"groups": len(live), "refreshed": n}
        finally:
            con.close()

    def _reap_locked(self, con: sqlite3.Connection) -> int:
        """On an open connection: leases past their TTL, and leases whose
        holder process is gone. R8 — a lease lives as long as its holder
        process: a TTL lapse of a lease whose holder lives (pid + start time)
        or that has a request in flight is only FLAGGED (log + ``ttl_lapsed``
        event) and its heartbeat renewed, never freed; the rest expire. Every
        end goes through :meth:`_end_group`. Nothing here signals a process
        because a TTL lapsed."""
        now = self._now()
        lapsed = con.execute(
            "SELECT l.lease_id, COALESCE(m.group_id, l.lease_id) AS gid, l.heartbeat_at "
            "FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
            "WHERE l.state='active' AND (? - l.heartbeat_at) > l.ttl_s", (now,)).fetchall()
        n = 0
        groups: dict[str, float] = {}
        for r in lapsed:
            groups[r["gid"]] = max(groups.get(r["gid"], 0.0), now - float(r["heartbeat_at"]))
        for gid, age in groups.items():
            held = self._still_held(con, gid)
            if held:
                members = [x["lease_id"] for x in con.execute(
                    "SELECT lease_id FROM lease_meta WHERE group_id=?", (gid,)).fetchall()] or [gid]
                q = ",".join("?" * len(members))
                con.execute(f"UPDATE leases SET heartbeat_at=? WHERE state='active' "
                            f"AND lease_id IN ({q})", (now, *members))
                row = con.execute("SELECT model_id, gpu_index, vram_gb FROM leases WHERE lease_id=?",
                                  (gid,)).fetchone()
                gpu_events.insert(con, "ttl_lapsed", at=now,
                                  gpu=None if row is None else int(row["gpu_index"]),
                                  subject="" if row is None else str(row["model_id"]), lease_id=gid,
                                  from_gb=None if row is None else float(row["vram_gb"]),
                                  detail=f"no heartbeat for {age:.0f} s; kept: {held}")
                log.warning("lease %s: no heartbeat for %.0f s — kept, %s (a TTL only flags)",
                            gid, age, held)
                continue
            n += self._end_group(con, gid, "expired", now=now, keep_uses=True, drop_engines=True,
                                 why=f"no heartbeat for {age:.0f} s, no holder known alive, "
                                     f"nothing in flight")
        try:
            # From the ACTIVE leases out (idx_leases_state → lease_meta pk →
            # lease_holder pk): cost follows the live leases, not the history
            # (the old EXISTS per holder row scanned every holder ever: 1.3 s).
            holders = con.execute(
                "SELECT h.* FROM lease_holder h WHERE h.group_id IN ("
                "SELECT m.group_id FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                "WHERE l.state='active')").fetchall()
        except sqlite3.OperationalError:
            holders = []
        for h in holders:
            if self._holder_gone_now(h):
                # The SAME process is provably gone (pid + start time): its
                # lease ends at once; an engine it started that still runs is
                # stopped unless it serves a request (restart-clean, 2026-09-30).
                n += self._release_group_of_dead_holder(con, h, now)
                continue
            if self._pid_alive(int(h["pid"])):
                if h["dead_since"]:
                    con.execute("UPDATE lease_holder SET dead_since=0 WHERE group_id=?",
                                (h["group_id"],))
                continue
            if not h["dead_since"]:
                con.execute("UPDATE lease_holder SET dead_since=? WHERE group_id=?",
                            (now, h["group_id"]))
                continue
            if now - float(h["dead_since"]) < self.holder_grace_s:
                continue
            n += self._end_group(con, h["group_id"], "released", now=now,
                                 why=f"holder pid {h['pid']} dead for "
                                     f"{now - float(h['dead_since']):.0f} s")
        if n:
            self._signal_wake()
        return n

    def _put_holder(self, con, group_id: str, pid: int, *, engine: bool = False) -> None:
        ticks = 0
        try:
            ticks = int(self._proc_start(pid) or 0)
        except Exception:  # noqa: BLE001 — unknown start: the grace path decides
            ticks = 0
        con.execute("INSERT OR REPLACE INTO lease_holder (group_id, pid, dead_since, start_ticks, "
                    "engine) VALUES (?,?,0,?,?)", (group_id, int(pid), ticks, int(bool(engine))))

    def set_holder(self, lease_id: str, pid: int, *, engine: bool = False) -> bool:
        """Tie a lease to the process that really holds its VRAM (e.g. the
        ComfyUI a launcher spawned, which outlives the launcher).

        ``engine`` — the holder is the model server itself, not the process
        that started it: the lease lives as long as the engine and its
        heartbeats (:meth:`take_over` hands both to a new owner process), and
        one nobody heartbeats for its TTL is stopped by the reap."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            self._put_holder(con, gid, int(pid), engine=engine)
            if engine:
                # An engine's booking stays as admitted, exactly as before:
                # with its starter as holder, settle measured a process that
                # holds no VRAM and never changed an engine booking. Booking
                # engines at real use would be a separate admission change.
                con.execute("UPDATE lease_meta SET settle=0 WHERE group_id=?", (gid,))
            return True
        finally:
            con.close()

    def holder_of(self, lease_id: str) -> Optional[dict]:
        """``{"pid", "start_ticks", "engine"}`` of the lease group's holder, or None."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            row = con.execute("SELECT * FROM lease_holder WHERE group_id=?", (gid,)).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            con.close()
        if row is None:
            return None
        keys = row.keys()
        return {"pid": int(row["pid"]), "start_ticks": int(row["start_ticks"] or 0)
                if "start_ticks" in keys else 0,
                "engine": bool(row["engine"]) if "engine" in keys else False}

    def ended_runtime_holders(self, *, since: float) -> list[dict]:
        """Runtime leases (``runtime:*``) that ENDED since ``since`` while their
        holder process still runs (pid + start time) — newest per model, only
        for models with no active lease and holders no active lease names.
        The owner re-adopts them (an old owner's reap expired them while the
        runtime ran: 11-16 19:07, trellis-image). Holder rows are kept for
        ``SIDE_ROWS_KEEP_S`` after a lease ends; older ones are not found."""
        con = self._connect()
        try:
            try:
                rows = con.execute(
                    "SELECT l.lease_id, l.model_id, l.gpu_index, l.vram_gb, l.ttl_s, l.state, "
                    "m.ram_gb, m.ended_at, h.pid, h.start_ticks, h.group_id FROM leases l "
                    "JOIN lease_meta m ON m.lease_id=l.lease_id AND m.group_id=l.lease_id "
                    "JOIN lease_holder h ON h.group_id=m.group_id "
                    "WHERE l.state != 'active' AND l.model_id LIKE ? AND m.ended_at >= ? "
                    "AND h.start_ticks > 0 ORDER BY m.ended_at DESC",
                    (RUNTIME_PREFIX + "%", float(since))).fetchall()
                active = {str(r["model_id"]) for r in con.execute(
                    "SELECT DISTINCT model_id FROM leases WHERE state='active'").fetchall()}
                held = {int(r["pid"]) for r in con.execute(
                    "SELECT h.pid FROM lease_holder h WHERE h.group_id IN (SELECT m.group_id "
                    "FROM leases l JOIN lease_meta m ON m.lease_id=l.lease_id "
                    "WHERE l.state='active')").fetchall()}
            except sqlite3.OperationalError:
                return []
        finally:
            con.close()
        out, seen = [], set()
        for r in rows:
            model = str(r["model_id"])
            if model in seen or model in active or int(r["pid"]) in held:
                continue
            seen.add(model)
            if self._holder_live(r):
                out.append(dict(r))
        return out

    def set_ram(self, lease_id: str, ram_gb: float) -> bool:
        """Book ``ram_gb`` of host RAM on the lease group (its primary row) —
        what a process that already runs MEASURES (no admission: the bytes
        are in use whatever the ledger says, as :meth:`adopt` for VRAM)."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            n = con.execute("UPDATE lease_meta SET ram_gb=? WHERE lease_id=?",
                            (max(0.0, float(ram_gb)), gid)).rowcount
        finally:
            con.close()
        if n:
            self._signal_wake()
        return n > 0

    def take_over(self, lease_id: str, *, caller: str) -> bool:
        """A new owner process takes over a live engine's lease: one
        heartbeat and the caller rewritten, in one transaction. False when
        the lease is not active, past its TTL or being evicted — then the
        engine is not adoptable."""
        now = self._now()
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            gid, ids = self._group_of(con, lease_id)
            q = ",".join("?" * len(ids))
            rows = con.execute(
                f"SELECT l.state, l.heartbeat_at, l.ttl_s, COALESCE(m.phase, 'ready') AS phase "
                f"FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                f"WHERE l.lease_id IN ({q})", ids).fetchall()
            if not rows or any(r["state"] != "active" or r["phase"] == EVICTING
                               or now - float(r["heartbeat_at"]) > float(r["ttl_s"])
                               for r in rows):
                con.execute("COMMIT")
                return False
            con.execute(f"UPDATE leases SET heartbeat_at=?, caller=? WHERE lease_id IN ({q})",
                        (now, str(caller), *ids))
            con.execute("COMMIT")
            return True
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def _holder_gone_now(self, h) -> bool:
        """True only when the holder is PROVABLY gone: its start time was
        recorded and the pid now runs nothing, or runs a different process."""
        ticks = int((h["start_ticks"] if "start_ticks" in h.keys() else 0) or 0)
        if ticks <= 0:
            return False
        try:
            now_ticks = self._proc_start(int(h["pid"]))
        except Exception:  # noqa: BLE001
            return False
        return now_ticks is None or int(now_ticks) != ticks

    def _release_group_of_dead_holder(self, con, h, now: float) -> int:
        """The holder of group ``h`` is provably gone. An engine it started
        that still runs (identity proven) and serves a request right now —
        the in-flight count read HERE, inside the reap's transaction, so no
        request can begin between the read and the action — is never
        stopped: the lease lives on with the ENGINE as its holder (its bytes
        are on the card). An idle one is asked to stop (SIGTERM through its
        pidfd, no wait: we are inside the transaction). Then the lease ends
        through :meth:`_end_group`."""
        gid = h["group_id"]
        ids = [r["lease_id"] for r in con.execute(
            "SELECT lease_id FROM lease_meta WHERE group_id=?", (gid,)).fetchall()]
        if not ids:
            return 0
        eng = self._group_engine(con, ids)
        if eng and int(eng["pid"]) != int(h["pid"]):
            used = self._in_flight(con, gid)
            if used > 0:
                self._put_holder(con, gid, int(eng["pid"]), engine=True)
                con.execute("UPDATE lease_meta SET settle=0 WHERE group_id=?", (gid,))
                row = con.execute("SELECT model_id, gpu_index, vram_gb FROM leases WHERE lease_id=?",
                                  (gid,)).fetchone()
                gpu_events.insert(con, "holder_moved", at=now,
                                  gpu=None if row is None else int(row["gpu_index"]),
                                  subject="" if row is None else str(row["model_id"]), lease_id=gid,
                                  detail=f"holder pid {h['pid']} gone; engine pid {eng['pid']} serves "
                                         f"{used} request(s): kept, the engine holds it now")
                log.warning("lease %s: holder pid %s gone, engine pid %s serves %d request(s) — "
                            "not stopped, the engine holds the lease now", gid, h["pid"],
                            eng["pid"], used)
                return 0
            self._stop_orphan(eng, why=f"its lease holder pid {h['pid']} is gone")
        return self._end_group(con, gid, "released", now=now, drop_engines=True,
                               why=f"holder pid {h['pid']} is gone (restart or exit)")

    def _stop_orphan(self, eng: dict, *, why: str) -> bool:
        """SIGTERM an orphaned engine by identity (no wait). An injected
        ``orphan_stop`` is called only for a process whose identity was just
        verified."""
        from okuro.inference import proc_signal

        pid = int(eng["pid"])
        try:
            if self._orphan_stop is not None:
                if not self._same_process(pid, ticks=int(eng.get("ticks") or 0),
                                          started_at=float(eng.get("started_at") or 0.0)):
                    return False
                self._orphan_stop(pid)
                sent = True
            else:
                import signal as _signal

                sent = proc_signal.signal_process(pid, _signal.SIGTERM,
                                                  ticks=int(eng.get("ticks") or 0) or None,
                                                  started_at=float(eng.get("started_at") or 0) or None)
        except Exception:  # noqa: BLE001 — released anyway; the card still counts it
            log.exception("could not stop orphaned engine pid %s", pid)
            return False
        if sent:
            log.warning("stopped orphaned engine pid %s: %s", pid, why)
        return sent

    def reap(self) -> int:
        """Expire active leases whose heartbeat is older than their TTL."""
        con = self._connect()
        try:
            return self._reap_locked(con)
        finally:
            con.close()

    def housekeep(self) -> dict:
        """The ledger's physical cleanup, in ONE short write transaction: leases
        past their TTL expire, leases of gone holders are released, stale
        queue tickets are dropped. The GPU owner runs it every housekeeping
        tick; the read reports (``queue_report``, ``free_report``,
        ``active_leases``, ``get_lease``) only leave those rows out."""
        use = self._use()                 # the process table, outside the write lock
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                leases = self._reap_locked(con)
                confirmed = self._confirm_releases(con, use)      # R7: confirmed back
                leases += confirmed
                tickets = self._reap_tickets(con, self._now())
                deduped = self.dedupe_runtime_leases(con)
                holds = self.close_orphan_holds(con)
                unused = self.flag_held_unused(con, use)
                ram_down = self.follow_resident_ram(con)
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()
        if deduped or ram_down or confirmed:
            self._signal_wake()
        return {"leases": leases, "tickets": tickets, "runtime_leases_deduped": deduped,
                "holds_closed": holds, "held_unused": unused, "ram_followed_down": ram_down}

    # ---- R9: host RAM released by measurement --------------------------------
    def _resident_ram(self, con, gid: str) -> Optional[float]:
        """GB of host RAM the holder of group ``gid`` really holds now — its
        cgroup's anon + shmem (gpu_peaks.RAM_BASIS), never its file cache —
        or None when unknown."""
        if self._ram_resident is not None:
            try:
                got = self._ram_resident(str(gid))
            except Exception:  # noqa: BLE001 — unknown, never 0
                return None
            return None if got is None else float(got)
        pid = self._holder_pid(con, gid)
        if not pid:
            return None
        from okuro.inference import gpu_peaks

        path = gpu_peaks.cgroup_dir(int(pid))
        return gpu_peaks.cgroup_resident_gb(path) if path is not None else None

    def follow_resident_ram(self, con) -> int:
        """R9 — a SERIAL runtime (ComfyUI) with no job open books what its
        unit still holds while that is above its idle footprint: as its RAM
        cache goes, the booking follows it DOWN (a release confirmed by
        measurement, R7's rule for RAM). Never up — more room is admitted,
        never booked after the fact. Unknown use leaves the booking as it is.
        Returns how many bookings went down."""
        n = 0
        try:
            rows = con.execute(
                "SELECT l.lease_id, m.ram_gb FROM leases l JOIN lease_meta m "
                "ON m.lease_id=l.lease_id WHERE l.state='active' AND m.lease_id=m.group_id "
                "AND m.serial=1 AND m.ram_gb > 0").fetchall()
        except sqlite3.OperationalError:
            return 0
        for r in rows:
            gid, booked = str(r["lease_id"]), float(r["ram_gb"] or 0)
            if self._open_works(con, gid):
                continue
            held = self._resident_ram(con, gid)
            if held is None:
                continue
            _vram, base_ram = self._base(con, gid)
            target = round(max(base_ram, float(held)), 3)
            if target < booked - 0.25:
                con.execute("UPDATE lease_meta SET ram_gb=? WHERE lease_id=?", (target, gid))
                log.info("lease %s: host RAM %.1f -> %.1f GB (its unit holds %.1f GB now)", gid,
                         booked, target, float(held))
                n += 1
        return n

    def flag_held_unused(self, con, use: dict) -> int:
        """Make a lost release VISIBLE (R8 keeps a lease while its holder
        lives): a group booked ``HELD_UNUSED_GB`` (and ``HELD_UNUSED_FRACTION``)
        above what its holder's processes measure, READY, no job open, nothing
        in flight, for ``HELD_UNUSED_S``, gets ONE ``held_unused`` event per
        episode. Only groups whose holder is known and whose use was read
        (unknown use is never "unused"). Nothing is released. Returns flags."""
        if not use:
            return 0
        now = self._now()
        seen: dict[str, list] = {}
        for g in sorted(use):
            groups, _un = self._attribution(con, g, use)
            for gid, (b, u, known) in groups.items():
                if not known:
                    continue
                acc = seen.setdefault(gid, [0.0, 0.0])
                acc[0] += b
                acc[1] += u
        n = 0
        for gid, (booked, used) in seen.items():
            row = con.execute("SELECT l.model_id, l.gpu_index, m.phase, m.unused_since, "
                              "m.unused_flagged FROM leases l JOIN lease_meta m ON "
                              "m.lease_id=l.lease_id WHERE l.lease_id=? AND l.state='active'",
                              (gid,)).fetchone()
            if row is None:
                continue
            excess = booked - used
            idle = (row["phase"] == READY and not self._open_works(con, gid)
                    and self._in_flight(con, gid) == 0)
            if not (idle and excess >= HELD_UNUSED_GB and excess >= HELD_UNUSED_FRACTION * booked):
                if float(row["unused_since"] or 0) or int(row["unused_flagged"] or 0):
                    con.execute("UPDATE lease_meta SET unused_since=0, unused_flagged=0 "
                                "WHERE lease_id=?", (gid,))
                continue
            since = float(row["unused_since"] or 0)
            if not since:
                con.execute("UPDATE lease_meta SET unused_since=? WHERE lease_id=?", (now, gid))
                continue
            if now - since >= HELD_UNUSED_S and not int(row["unused_flagged"] or 0):
                con.execute("UPDATE lease_meta SET unused_flagged=1 WHERE lease_id=?", (gid,))
                gpu_events.insert(con, "held_unused", at=now, gpu=int(row["gpu_index"]),
                                  subject=str(row["model_id"]), lease_id=gid, from_gb=booked,
                                  to_gb=used,
                                  detail=f"booked {booked:.1f} GB, its holder uses {used:.1f} GB, "
                                         f"no job open for {now - since:.0f} s — kept (a lost "
                                         f"release? step 4 frees idle okuro tenants)")
                log.warning("lease %s (%s) books %.1f GB, uses %.1f GB, idle %.0f s: held_unused",
                            gid, row["model_id"], booked, used, now - since)
                n += 1
        return n

    def _gone_groups(self, con, groups: Iterable[str]) -> set[str]:
        """The groups among ``groups`` whose holder process is PROVABLY gone
        (pid + start time, :meth:`_holder_gone_now`) — computed, not written:
        a read leaves their leases out exactly as a reap would release them."""
        groups = sorted({g for g in groups if g})
        if not groups:
            return set()
        q = ",".join("?" * len(groups))
        try:
            rows = con.execute(f"SELECT * FROM lease_holder WHERE group_id IN ({q})",
                               groups).fetchall()
        except sqlite3.OperationalError:
            return set()
        return {r["group_id"] for r in rows if self._holder_gone_now(r)}

    # ---- retention -----------------------------------------------------
    #: Side rows (``lease_holder`` group_id / ``lease_use`` lease_id, both a
    #: group id) whose group has no lease still live or ended within
    #: ``SIDE_ROWS_KEEP_S`` — their holder pid and in-flight counts are read by
    #: nothing any more (reap / settle / eviction only look at live groups).
    #: Correlated per side row with LIMIT: it stops at the first
    #: ``_RETENTION_BATCH`` matches, so one batch is one short transaction.
    _ENDED_SIDE_ROWS = ("SELECT s.rowid FROM {table} s WHERE NOT EXISTS ("
                        "SELECT 1 FROM lease_meta m JOIN leases l ON l.lease_id=m.lease_id "
                        "WHERE m.group_id=s.{col} AND (l.state='active' "
                        "OR COALESCE(NULLIF(m.ended_at, 0), l.heartbeat_at) >= ?)) LIMIT ?")

    def prune_side_rows(self, *, now: Optional[float] = None) -> dict:
        """Drop the holder / in-flight bookkeeping (``lease_holder``,
        ``lease_use``) of lease groups that ended more than
        ``SIDE_ROWS_KEEP_S`` ago. The ledger itself (``leases`` +
        ``lease_meta``) is HISTORY — GPU page history / past / stats, model
        "last used", the onboarding audit read ended rows — and is never
        touched here. Work per call is bounded (``_RETENTION_BATCH`` rows per
        transaction, ``_RETENTION_MAX_BATCHES`` transactions); a backlog
        drains over successive calls. Returns the rows dropped per table."""
        now = self._now() if now is None else float(now)
        cutoff = now - SIDE_ROWS_KEEP_S
        out = {"lease_holder": 0, "lease_use": 0}
        budget = _RETENTION_MAX_BATCHES
        con = self._connect()
        try:
            for table, col in (("lease_holder", "group_id"), ("lease_use", "lease_id")):
                sel = self._ENDED_SIDE_ROWS.format(table=table, col=col)
                while budget > 0:
                    budget -= 1
                    con.execute("BEGIN IMMEDIATE")
                    try:
                        n = con.execute(f"DELETE FROM {table} WHERE rowid IN ({sel})",
                                        (cutoff, _RETENTION_BATCH)).rowcount
                    except Exception:
                        con.execute("ROLLBACK")
                        raise
                    con.execute("COMMIT")
                    out[table] += n
                    if n < _RETENTION_BATCH:
                        break
        finally:
            con.close()
        if any(out.values()):
            log.info("lease side rows pruned: %s", out)
        return out

    #: A caller as ``lease_use_summary`` keeps it: ``comfy:<weights file>``
    #: verbatim (usage maps the file to its engine), every other one as its
    #: family ``<prefix>:`` (``qualify:`` stays a test, ``local-gateway:<pid>``
    #: is one row, not one per process) — exactly what ai_models.usage tells
    #: apart, so the summary is bounded by models x families.
    _SUMMARY_CALLER = ("CASE WHEN l.caller LIKE 'comfy:%' THEN l.caller "
                       "WHEN instr(l.caller, ':') > 0 THEN substr(l.caller, 1, instr(l.caller, ':')) "
                       "ELSE l.caller END")

    def prune_ledger(self, *, now: Optional[float] = None) -> dict:
        """Retention of the ledger itself: ENDED leases (and their lease_meta)
        that ended — and started — more than :data:`LEDGER_KEEP_S` ago are
        deleted, so the table is bounded by its readers' longest window, not
        by the history. Never touched: active leases; the newest
        ``_ETA_SAMPLES`` ended primaries of each model (the wait estimate
        reads them whatever their age). Before a row goes, its use is folded
        into ``lease_use_summary`` (model "last used" / "history since" read
        it). Bounded per call like :meth:`prune_side_rows`. Returns
        ``{"leases": n, "lease_meta": n, "summarised": n}``."""
        now = self._now() if now is None else float(now)
        cutoff = now - LEDGER_KEEP_S
        out = {"leases": 0, "lease_meta": 0, "summarised": 0}
        con = self._connect()
        try:
            # whole groups: a kept primary keeps the members of its split lease
            keep = {r[0] for r in con.execute(
                "SELECT lease_id FROM (SELECT m.lease_id, ROW_NUMBER() OVER ("
                "PARTITION BY l.model_id ORDER BY l.created_at DESC) AS rn FROM leases l "
                "JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state != 'active' "
                "AND m.ended_at > 0 AND m.lease_id = m.group_id AND l.model_id IN ("
                "SELECT DISTINCT model_id FROM leases WHERE created_at < ?)) WHERE rn <= ?",
                (cutoff, _ETA_SAMPLES)).fetchall()}
            for _ in range(_RETENTION_MAX_BATCHES):
                ids = [r[0] for r in con.execute(
                    "SELECT l.lease_id, COALESCE(m.group_id, l.lease_id) FROM leases l "
                    "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                    "WHERE l.state != 'active' AND l.created_at < ? "
                    "AND COALESCE(NULLIF(m.ended_at, 0), l.heartbeat_at) < ? LIMIT ?",
                    (cutoff, cutoff, _RETENTION_BATCH + 4 * len(keep))).fetchall()
                    if r[1] not in keep][:_RETENTION_BATCH]
                if not ids:
                    break
                q = ",".join("?" * len(ids))
                con.execute("BEGIN IMMEDIATE")
                try:
                    out["summarised"] += con.execute(
                        "INSERT INTO lease_use_summary (model_id, caller, n, first_at, last_at) "
                        f"SELECT l.model_id, {self._SUMMARY_CALLER}, COUNT(*), MIN(l.created_at), "
                        "MAX(MAX(l.created_at, COALESCE(m.last_used, 0), COALESCE(m.ended_at, 0))) "
                        "FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                        f"WHERE l.lease_id IN ({q}) GROUP BY 1, 2 "
                        "ON CONFLICT(model_id, caller) DO UPDATE SET n = n + excluded.n, "
                        "first_at = MIN(first_at, excluded.first_at), "
                        "last_at = MAX(last_at, excluded.last_at)", ids).rowcount
                    out["lease_meta"] += con.execute(
                        f"DELETE FROM lease_meta WHERE lease_id IN ({q})", ids).rowcount
                    out["leases"] += con.execute(
                        f"DELETE FROM leases WHERE lease_id IN ({q})", ids).rowcount
                except BaseException:
                    con.execute("ROLLBACK")
                    raise
                con.execute("COMMIT")
                if len(ids) < _RETENTION_BATCH:
                    break
            # the job-duration history: the same window, the newest samples kept
            con.execute("BEGIN IMMEDIATE")
            try:
                out["job_holds"] = con.execute(
                    "DELETE FROM job_holds WHERE ended_at > 0 AND ended_at < ? AND rowid NOT IN ("
                    "SELECT rowid FROM (SELECT rowid, ROW_NUMBER() OVER (PARTITION BY job "
                    "ORDER BY started_at DESC) AS rn FROM job_holds WHERE ended_at > 0) "
                    "WHERE rn <= ?)", (cutoff, _ETA_SAMPLES)).rowcount
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()
        if out["leases"] or out.get("job_holds"):
            log.info("lease ledger pruned (ended before %.0f): %s", cutoff, out)
        return out

    _SELECT = ("SELECT l.*, m.group_id AS m_group, m.phase AS m_phase, m.evictable AS m_evictable, "
               "m.priority AS m_priority, m.opt AS m_opt, m.exclusive AS m_exclusive, "
               "m.ended_at AS m_ended_at, m.planned_gb AS m_planned, m.settle AS m_settle, "
               "m.whole AS m_whole, m.ram_gb AS m_ram, "
               "h.pid AS h_pid FROM leases l "
               "LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
               "LEFT JOIN lease_holder h ON h.group_id=m.group_id")

    def _group_lease(self, gid: str) -> Optional[Lease]:
        """The lease GROUP ``gid`` as a grant returns it (every GPU of it)."""
        con = self._connect()
        try:
            rows = con.execute(self._SELECT + " WHERE m.group_id=? ORDER BY l.gpu_index",
                               (gid,)).fetchall()
        finally:
            con.close()
        if not rows:
            return None
        lease = _row_to_lease(next((r for r in rows if r["lease_id"] == gid), rows[0]))
        lease.gpus = tuple(int(r["gpu_index"]) for r in rows)
        lease.vram_by_gpu = {int(r["gpu_index"]): float(r["vram_gb"]) for r in rows}
        lease.vram_gb = round(sum(lease.vram_by_gpu.values()), 2)
        return lease

    def get_lease_con(self, con, lease_id: str) -> Optional[Lease]:
        """:meth:`get_lease`'s row on an open connection (inside a round)."""
        row = con.execute(self._SELECT + " WHERE l.lease_id=?", (lease_id,)).fetchone()
        return None if row is None else _row_to_lease(row)

    def get_lease(self, lease_id: str) -> Optional[Lease]:
        """One lease by id, in whatever state it is (None if unknown).

        A READ (writes nothing): an active lease past its TTL reads as
        ``expired``, one whose holder is provably gone as ``released`` —
        what the next reap writes."""
        con = self._connect()
        try:
            row = con.execute(self._SELECT + " WHERE l.lease_id=?", (lease_id,)).fetchone()
            if row is None:
                return None
            lease = _row_to_lease(row)
            if lease.state == "active":
                if self._now() - float(lease.heartbeat_at) > float(lease.ttl_s):
                    lease.state = "expired"
                elif self._gone_groups(con, [lease.group_id]):
                    lease.state = "released"
            lease.in_flight = self._in_flight(con, lease.group_id)
            return lease
        finally:
            con.close()

    def active_leases(self, gpu_index: Optional[int] = None) -> list[Lease]:
        """Active leases, oldest first. A READ (writes nothing): leases past
        their TTL and leases of a provably gone holder are left out — the
        GPU owner's housekeeping and every admission round reap them."""
        q = self._SELECT + " WHERE l.state='active' AND (? - l.heartbeat_at) <= l.ttl_s"
        args: tuple = (self._now(),)
        if gpu_index is not None:
            q += " AND l.gpu_index=?"
            args += (gpu_index,)
        q += " ORDER BY l.created_at"
        con = self._connect()
        try:
            out = [_row_to_lease(r) for r in con.execute(q, args).fetchall()]
            gone = self._gone_groups(con, [ln.group_id for ln in out if ln.holder_pid])
            out = [ln for ln in out if ln.group_id not in gone]
            for lease in out:
                lease.in_flight = self._in_flight(con, lease.group_id)
            return out
        finally:
            con.close()

    def evicted_since(self, since: float) -> list[Lease]:
        """The leases this broker EVICTED at or after ``since`` (epoch
        seconds, the broker's clock) — one per GPU of a group, oldest first:
        the record of a load that pushed another model off its card. A
        released or expired lease is not here (nothing made it leave)."""
        q = (self._SELECT + " WHERE l.state='evicted' AND COALESCE(m.ended_at, 0) >= ?"
             " ORDER BY m.ended_at")
        con = self._connect()
        try:
            return [_row_to_lease(r) for r in con.execute(q, (float(since),)).fetchall()]
        finally:
            con.close()

    # ---- reports -------------------------------------------------------
    def free_report(self, gpu_index: int, *, smi: Optional[dict] = None) -> dict:
        """Admission snapshot for a GPU (Models page / CLI / diagnostics),
        including who is loading and who is waiting, in order.

        A READ (writes nothing; leases past their TTL are not counted) with
        ONE nvidia-smi reading (``smi``: a reading the caller already took).
        ``admissible_gb`` None = the card cannot be read (admission waits)."""
        smi = self._probe_free() if smi is None else smi
        con = self._connect()
        try:
            now = self._now()
            adm = self._admissible(con, gpu_index, smi=smi, live_at=now)
            report = {
                "gpu_index": gpu_index,
                "total_gb": self._gpu_total(gpu_index),
                "reserve_gb": self._gpu_reserve(gpu_index),
                "ledger_used_gb": round(self._ledger_used(con, gpu_index, live_at=now), 2),
                "smi_free_gb": smi.get(gpu_index),
                "admissible_gb": None if adm is None else round(adm, 2),
                "headroom_gb": self.headroom_gb,
                "loading": [m for _, m in self._loading_on(con, [gpu_index])],
            }
        finally:
            con.close()
        report["queue"] = self.queue_report(gpu_index)
        return report

    def tenants_report(self, gpu_index: Optional[int] = None, *, processes=None,
                       smi: Optional[dict] = None) -> dict:
        """Who holds each GPU, by IDENTITY (gpu_truth): okuro's leases from the
        ledger, EVERY process holding VRAM (``holders``: compute and graphics,
        each with one class — leased / governed / okuro / desktop / user_program —
        its identity and the lease it is linked to), the compute holders whose
        VRAM no okuro lease of its own books (``external``), the standing
        leases, and the queue. ``processes`` is injectable for tests; ``smi``
        = an nvidia-smi free reading the caller already took (one per report)."""
        smi = self._probe_free() if smi is None else smi
        if processes is None:
            try:
                from okuro.inference.gpu_governor import governed_tenants
                from okuro.inference.gpu_holders import holders

                processes = holders(tenants=governed_tenants())
            except Exception:  # noqa: BLE001 — fall back to the plain nvidia-smi view
                from okuro.capability import gpu_processes

                processes = gpu_processes()

        every = self.active_leases()
        leases = [ln for ln in every if gpu_index is None or ln.gpu_index == gpu_index]
        try:
            from okuro.inference.gpu_truth import classify_live

            truth = classify_live(self, processes=processes, leases=every)
            classified, attr = truth["holders"], truth["attribution"]
        except Exception:  # noqa: BLE001 — a report never fails on classification
            log.exception("holder classification failed")
            classified = {int(g): [dict(p, **{"class": "unknown"}) for p in ps or []]
                          for g, ps in (processes or {}).items()}
            attr = {}
        queue = self.queue_report()
        # Enumerate every detected GPU (incl. idle ones) so the report reads
        # like a full board, not only the busy cards.
        base: set[int] = set(self._gpu_totals or {})
        base |= set(smi)
        indices = set(classified) | {ln.gpu_index for ln in leases} | base
        if gpu_index is not None:
            indices = {gpu_index}

        from okuro.inference.gpu_truth import OWN_BOOKED_KINDS, lease_kind

        engine_leases = self._engine_leases()

        def lease_row(ln) -> dict:
            a = attr.get(ln.lease_id) or {}
            return {"model_id": ln.model_id, "tier": ln.tier, "vram_gb": ln.vram_gb,
                    "phase": ln.phase, "in_flight": ln.in_flight,
                    "evictable": ln.evictable, "caller": ln.caller,
                    "exclusive": ln.exclusive, "holder_pid": ln.holder_pid,
                    "lease_id": ln.lease_id, "planned_gb": ln.planned_gb,
                    "kind": lease_kind(ln, engine_leases),
                    "attributed_gb": a.get("gb") if a.get("linked") else None,
                    "group": list(ln.gpus) if len(ln.gpus) > 1 else []}

        report: dict[int, dict] = {}
        for idx in sorted(indices):
            rows = classified.get(idx, [])
            mine = [ln for ln in leases if ln.gpu_index == idx]
            report[idx] = {
                "gpu_index": idx,
                "total_gb": self._gpu_total(idx),
                "smi_free_gb": smi.get(idx),
                "okuro_leases": [lease_row(ln) for ln in mine
                                 if not ln.model_id.startswith(STANDING_PREFIX)],
                "standing_leases": [lease_row(ln) for ln in mine
                                    if ln.model_id.startswith(STANDING_PREFIX)],
                "holders": rows,
                # Compute holders whose VRAM is not already booked by okuro's
                # own engine / standing lease (those are in the lists above).
                "external": [p for p in rows
                             if "C" in str(p.get("type") or "C")
                             and p.get("lease_kind") not in OWN_BOOKED_KINDS],
                "queue": [dict(w, position=n + 1) for n, w in
                          enumerate(w for w in queue if idx in w["gpus"])],
            }
        return report

    def _engine_leases(self) -> set[str]:
        try:
            con = self._connect()
            try:
                return {str(r["lease_id"]) for r in con.execute(
                    "SELECT lease_id FROM engines WHERE lease_id != ''").fetchall()}
            finally:
                con.close()
        except sqlite3.OperationalError:
            return set()

    # ---- wait estimate -------------------------------------------------
    def _typical_hold_s(self, con, model_id: str) -> Optional[float]:
        """Median hold time of this model's recent ended leases (None if none).
        "Recent" = the newest by START (idx_leases_model walks them newest
        first and stops at the limit; ordering by end time read every row of
        the model, 270 ms for one with 100k ended leases)."""
        rows = con.execute(
            "SELECT m.ended_at - l.created_at AS held FROM leases l "
            "JOIN lease_meta m ON m.lease_id=l.lease_id "
            "WHERE l.model_id=? AND l.state != 'active' AND m.ended_at > 0 "
            "AND m.lease_id = m.group_id ORDER BY l.created_at DESC LIMIT ?",
            (model_id, _ETA_SAMPLES)).fetchall()
        held = sorted(float(r["held"]) for r in rows if r["held"] is not None and r["held"] >= 0)
        if not held:
            return None
        return held[len(held) // 2]

    def _typical_job_s(self, con, job: str) -> Optional[float]:
        """Median duration of this job's recent runs (``job_holds``), None
        without history."""
        try:
            rows = con.execute(
                "SELECT ended_at - started_at AS held FROM job_holds WHERE job=? AND ended_at > 0 "
                "ORDER BY started_at DESC LIMIT ?", (job, _ETA_SAMPLES)).fetchall()
        except sqlite3.OperationalError:
            return None
        held = sorted(float(r["held"]) for r in rows if r["held"] is not None and r["held"] >= 0)
        return held[len(held) // 2] if held else None

    def _holder_eta(self, con, r, now: float) -> Optional[tuple[Optional[float], str, str]]:
        """``(seconds until this holder frees its room, who, basis)`` or None
        (unknown, or a holder whose room never frees on its own).

        A runtime's lease lives for hours while its room follows its JOBS:
        with a job open (``job_holds``) it is that job's learned duration
        minus how long it runs. Between jobs it frees only when it is
        RELEASED for the head (okuro gpu reclaim's rule) — seconds ``None``,
        named, never "0 s": nothing settles after the fact since step 2a
        (step 4, class of the false "about 0 s"). A standing lease (an
        always-on service) never frees: not an ETA. Any other lease: its
        model's typical hold. A holder already PAST its typical time (a
        render running long, an engine lease held for hours) has no estimate
        left: seconds ``None``, named with how far past it is — never "0 s"
        (step 4 review B1)."""
        model, gid = str(r["model_id"]), str(r["gid"])
        if model.startswith(STANDING_PREFIX):
            return None
        try:
            job = con.execute("SELECT job, started_at FROM job_holds WHERE lease_id=? AND ended_at=0 "
                              "ORDER BY started_at DESC LIMIT 1", (gid,)).fetchone()
        except sqlite3.OperationalError:
            job = None
        if job is not None:
            typ = self._typical_job_s(con, job["job"])
            if typ is None:
                return None
            ran = max(0.0, now - float(job["started_at"]))
            if typ - ran <= 0.0:
                return (None, str(job["job"]),
                        f"taking longer than usual: running {ran:.0f} s, typically {typ:.0f} s")
            return (typ - ran, str(job["job"]), f"job typically {typ:.0f} s, running {ran:.0f} s")
        if model.startswith(RUNTIME_PREFIX) or model == OWN_COMFY_MODEL_ID:
            return None, model, ("idle between jobs: it frees only when it is released for the "
                                 "head (okuro gpu reclaim's rule)")
        typ = self._typical_hold_s(con, model)
        if typ is None:
            return None
        held = max(0.0, now - float(r["created_at"]))
        if typ - held <= 0.0:
            return None, model, (f"taking longer than usual: held {held:.0f} s, typically "
                                 f"{typ:.0f} s")
        return typ - held, model, f"typical hold {typ:.0f} s, held {held:.0f} s"

    def _eta(self, gpus: Iterable[int], *, ahead_ticket: str = "", exclude: str = "",
             ram: bool = False) -> dict:
        """``{eta_s, eta_for, eta_basis}``: rough seconds until a request for
        ``gpus`` could start — the longest expected remaining hold of the
        holders on those GPUs (:meth:`_holder_eta`), plus the typical hold of
        every request queued ahead — who that longest holder is and why.
        ``eta_s`` None when there is nothing to estimate from; when the only
        holders free when RELEASED (idle runtimes), None with them named.
        ``exclude`` = the asker's own group (never what it waits for).
        ``ram`` — a head waiting for HOST RAM: the holders are the leases
        booking host RAM, on any card, named with their GB (step 4)."""
        gpus = sorted({int(g) for g in gpus})
        out: dict = {"eta_s": None, "eta_for": None, "eta_basis": None}
        if not gpus and not ram:
            return out
        con = self._connect()
        try:
            now = self._now()
            if ram:
                rows = con.execute(
                    "SELECT COALESCE(m.group_id, l.lease_id) AS gid, l.model_id, "
                    "MIN(l.created_at) AS created_at, SUM(m.ram_gb) AS ram_gb FROM leases l "
                    "JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.state='active' "
                    "AND m.ram_gb > 0 GROUP BY 1, 2 ORDER BY SUM(m.ram_gb) DESC").fetchall()
            else:
                q = ",".join("?" * len(gpus))
                rows = con.execute(
                    f"SELECT DISTINCT COALESCE(m.group_id, l.lease_id) AS gid, l.model_id, "
                    f"l.created_at FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
                    f"WHERE l.state='active' AND l.gpu_index IN ({q})", gpus).fetchall()
            rows = [r for r in rows if not exclude or r["gid"] != exclude]
            remaining, who, basis = 0.0, None, None
            #: holders with no estimate (idle until released, past their
            #: typical time): named when nothing else gives an estimate
            idle: list[tuple[str, str]] = []
            known = not rows
            for r in rows:
                got = self._holder_eta(con, r, now)
                if got is None:
                    continue
                name = got[1] + (f" ({float(r['ram_gb']):.1f} GB host RAM)" if ram else "")
                if got[0] is None:
                    idle.append((name, got[2]))     # no estimate: named, no seconds
                    continue
                if who is None or got[0] > remaining:
                    remaining, who, basis = got[0], name, got[2]
                known = True
            if who is None and idle:
                return {"eta_s": None, "eta_for": ", ".join(n for n, _ in idle[:3]),
                        "eta_basis": idle[0][1]}
            queued = 0.0
            if ahead_ticket:
                me = con.execute("SELECT rank, enqueued_at FROM lease_queue WHERE ticket_id=?",
                                 (ahead_ticket,)).fetchone()
                if me is not None:
                    held_memo: dict = {}
                    for w in self._queue_rows(con):
                        if (w["rank"], w["enqueued_at"]) >= (me["rank"], me["enqueued_at"]):
                            continue
                        if not set(gpus) & w["gpus"]:
                            continue
                        if self._held_by_writing(con, w, held_memo):
                            continue      # holds nothing while its writing holds it (A)
                        typ = self._typical_hold_s(con, w["model_id"])
                        if typ is not None:
                            queued += typ
                            known = True
            if not known:
                return out
            return {"eta_s": round(max(0.0, remaining) + queued, 1), "eta_for": who,
                    "eta_basis": basis if not queued else
                    (basis + "; " if basis else "") + f"{queued:.0f} s of requests queued ahead"}
        finally:
            con.close()

    def eta_s(self, gpus: Iterable[int], *, ahead_ticket: str = "") -> Optional[float]:
        """Rough seconds until a request for ``gpus`` could start (:meth:`_eta`)."""
        return self._eta(gpus, ahead_ticket=ahead_ticket)["eta_s"]

    # ---- job-level holds (runtime holders) -------------------------------
    def start_job(self, lease_id: str, job: str, *, at: Optional[float] = None) -> None:
        """Record a job on a lease WITHOUT admission (an owner record, e.g. a
        replayed history): the job that was open on it ends here, a new one
        opens. Admission of a job start is :meth:`admit_job`."""
        at = self._now() if at is None else float(at)
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE job_holds SET ended_at=? WHERE lease_id=? AND ended_at=0", (at, gid))
            con.execute("INSERT OR REPLACE INTO job_holds (lease_id, job, started_at, ended_at) "
                        "VALUES (?,?,?,0)", (gid, str(job), at))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def end_job(self, lease_id: str, *, work: Optional[str] = None, at: Optional[float] = None,
                con=None, outcome: str = "") -> int:
        """A job on this lease (group) ended: ``work`` — that one (its owner
        says so: a terminal prompt state, a relay that ended), None — every
        open one (the lease ended, its runtime's queue proved empty). The
        booking goes back to ``max(idle footprint, Σ needs of the works still
        open)``, VRAM and host RAM. ``outcome`` — how it ended, as its owner
        knows it (``done`` = completed cleanly; '' = not known): only a
        ``done`` job's samples may set its measured profile (R3, review B1).
        Idempotent. Returns rows closed."""
        at = self._now() if at is None else float(at)
        own = con is None
        con = self._connect() if own else con
        try:
            gid, _ids = self._group_of(con, lease_id)
            if work is None:
                n = con.execute("UPDATE job_holds SET ended_at=MAX(started_at, ?), outcome=? "
                                "WHERE lease_id=? AND ended_at=0",
                                (at, str(outcome or "")[:32], gid)).rowcount
            else:
                n = con.execute("UPDATE job_holds SET ended_at=MAX(started_at, ?), outcome=? "
                                "WHERE lease_id=? AND ended_at=0 AND work=?",
                                (at, str(outcome or "")[:32], gid, str(work))).rowcount
            if n:
                row = con.execute("SELECT l.model_id, l.vram_gb, m.ram_gb, m.base_gb FROM leases l "
                                  "JOIN lease_meta m ON m.lease_id=l.lease_id "
                                  "WHERE l.lease_id=? AND l.state='active'", (gid,)).fetchone()
                if row is not None:
                    base, base_ram = self._base(con, gid)
                    left = self._open_works(con, gid)
                    serial = self._serial(con, gid)
                    agg = max if serial else sum
                    vram = max(base, agg([float(w["need_gb"] or 0) for w in left] or [0.0]))
                    ram = max(base_ram, agg([float(w["ram_gb"] or 0) for w in left] or [0.0]))
                    if serial and not left:
                        # R9: a ComfyUI keeps its RAM model cache (anon) after a
                        # prompt — the booking goes back to what its unit still
                        # HOLDS, never below it (p0 S1-07); housekeep follows it
                        # down as the cache goes (follow_resident_ram)
                        held = self._resident_ram(con, gid)
                        if held is not None:
                            ram = max(ram, min(float(held), float(row["ram_gb"] or 0)))
                    if float(row["base_gb"] or 0) <= 0 and not left:
                        vram = float(row["vram_gb"])     # a lease from before step 2a: as it was
                    if vram < float(row["vram_gb"]) - 1e-6 or ram < float(row["ram_gb"] or 0) - 1e-6:
                        con.execute("UPDATE leases SET vram_gb=? WHERE lease_id=? AND state='active'",
                                    (round(min(vram, float(row["vram_gb"])), 3), gid))
                        con.execute("UPDATE lease_meta SET ram_gb=? WHERE lease_id=?",
                                    (round(min(ram, float(row["ram_gb"] or 0)), 3), gid))
                        log.info("lease %s: job %s ended, booking %.1f -> %.1f GB, host RAM "
                                 "%.1f -> %.1f GB", gid, work or "(all)", float(row["vram_gb"]),
                                 min(vram, float(row["vram_gb"])), float(row["ram_gb"] or 0),
                                 min(ram, float(row["ram_gb"] or 0)))
                        self._signal_wake()
            return n
        except sqlite3.OperationalError:
            return 0
        finally:
            if own:
                con.close()

    def ram_cache_gb(self, lease_id: str) -> float:
        """Host RAM an idle group books above its idle footprint (its cache
        between jobs), 0 while a job is open on it or nothing is known."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            if self._open_works(con, gid):
                return 0.0
            _base, base_ram = self._base(con, gid)
            return max(0.0, self._group_ram(con, gid) - float(base_ram or 0.0))
        except sqlite3.OperationalError:
            return 0.0
        finally:
            con.close()

    def book_idle(self, lease_id: str, *, ram_gb: Optional[float] = None, why: str = "") -> bool:
        """The group's cache was freed through its own port (a head waiter's
        release, RuntimeManager.release_for_waiter): with no job open its VRAM
        booking drops to its idle footprint (admission still counts what it
        measurably uses), its host RAM to ``max(footprint, ram_gb)`` — the
        resident RAM MEASURED after the free; ``ram_gb`` None keeps the RAM
        booking (host-RAM admission is ledger-only: nothing unmeasured is
        given back — review B4). True when a booking dropped."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            gid, _ids = self._group_of(con, lease_id)
            row = con.execute("SELECT l.vram_gb, l.gpu_index, l.model_id, m.ram_gb FROM leases l "
                              "JOIN lease_meta m ON m.lease_id=l.lease_id "
                              "WHERE l.lease_id=? AND l.state='active'", (gid,)).fetchone()
            if row is None or self._open_works(con, gid):
                con.execute("COMMIT")
                return False
            base, base_ram = self._base(con, gid)
            vram = min(float(row["vram_gb"]), base) if base > 0 else float(row["vram_gb"])
            ram = float(row["ram_gb"] or 0.0)
            if ram_gb is not None:
                ram = min(ram, max(float(base_ram or 0.0), float(ram_gb)))
            dropped = vram < float(row["vram_gb"]) - 1e-6 or ram < float(row["ram_gb"] or 0) - 1e-6
            if dropped:
                con.execute("UPDATE leases SET vram_gb=? WHERE lease_id=? AND state='active'",
                            (round(vram, 3), gid))
                con.execute("UPDATE lease_meta SET ram_gb=? WHERE lease_id=?", (round(ram, 3), gid))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        self._freed_at[gid] = self._now()    # answered — "carried out" only if measured too
        if dropped:
            log.info("lease %s: %s; booking %.1f -> %.1f GB, host RAM %.1f -> %.1f GB", gid,
                     why or "cache freed", float(row["vram_gb"]), vram,
                     float(row["ram_gb"] or 0), ram)
            self._signal_wake()
        return dropped

    def end_work(self, work: str, *, outcome: str = "") -> int:
        """The work ``work`` ended wherever it ran (any process may say so —
        it only gives room back): its job ends on every lease it is open on.
        ``outcome`` as in :meth:`end_job`."""
        con = self._connect()
        try:
            rows = con.execute("SELECT DISTINCT lease_id FROM job_holds WHERE work=? AND ended_at=0",
                               (str(work),)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
        return sum(self.end_job(r["lease_id"], work=str(work), outcome=outcome) for r in rows)

    def run_complete(self, lease_id: str, *, work: Optional[str] = None,
                     started_at: Optional[float] = None, since: Optional[float] = None) -> bool:
        """R3 (step 3a review B1): did this JOB complete cleanly — may its
        high-water set or lower a measured profile? The job of ``work`` (or
        the one started at ``started_at``) on this runtime lease ended with
        outcome ``done``, and began at or after ``since`` (the sampler's
        start: what it measured of an older job is only the part after its
        own start). Anything unknown is not complete. (A LEASE's run is
        complete once the sampler saw it READY — GpuService._record_peaks.)"""
        if work is None and started_at is None:
            return False
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            q = "SELECT started_at, ended_at, outcome FROM job_holds WHERE lease_id=?"
            args: tuple = (gid,)
            if work is not None:
                q += " AND work=?"
                args += (str(work),)
            if started_at is not None:
                q += " AND started_at=?"
                args += (float(started_at),)
            rows = con.execute(q + " ORDER BY started_at DESC LIMIT 1", args).fetchall()
            if not rows:
                return False
            r = rows[0]
            return (float(r["ended_at"] or 0) > 0 and str(r["outcome"] or "") == "done"
                    and (since is None or float(r["started_at"]) >= float(since)))
        except sqlite3.OperationalError:
            return False
        finally:
            con.close()

    def open_works(self, lease_id: str) -> list[dict]:
        """``[{job, work, started_at, need_gb, ram_gb}]`` open on this lease."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            return self._open_works(con, gid)
        finally:
            con.close()

    def open_job(self, lease_id: str) -> Optional[dict]:
        """``{job, started_at}`` of the job open on this lease, or None."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            row = con.execute("SELECT job, started_at FROM job_holds WHERE lease_id=? AND ended_at=0 "
                              "ORDER BY started_at DESC LIMIT 1", (gid,)).fetchone()
            return dict(row) if row else None
        except sqlite3.OperationalError:
            return None
        finally:
            con.close()

    def ran_job(self, lease_id: str) -> bool:
        """Whether any job ever opened on this lease (group) — the record
        survives a GPU-owner restart, unlike the owner's in-memory view. An
        unreadable store answers True: a lease of unknown history is never
        measured as a fresh start."""
        con = self._connect()
        try:
            gid, _ids = self._group_of(con, lease_id)
            return con.execute("SELECT 1 FROM job_holds WHERE lease_id=? LIMIT 1",
                               (gid,)).fetchone() is not None
        except sqlite3.OperationalError:
            return True
        finally:
            con.close()

    def backfill_jobs(self) -> int:
        """Learn job durations the GPU event log already holds — once, while
        ``job_holds`` is empty (a deploy then starts with an estimate, not
        none). A job = a ``grown`` row "before a load: job <key> ..." of a
        runtime lease until that lease's next ``shrunk`` / ``released`` row;
        its key is the runtime's job model id ``<runtime model>#<key>``
        (runtimes.Runtime.job_model_id, the key VRAM peaks use)."""
        con = self._connect()
        try:
            try:
                if con.execute("SELECT 1 FROM job_holds LIMIT 1").fetchone():
                    return 0
                rows = con.execute(
                    "SELECT at, kind, subject, lease_id, detail FROM gpu_events "
                    "WHERE kind IN ('grown', 'shrunk', 'released') AND lease_id != '' "
                    "AND subject LIKE ? ORDER BY lease_id, at", (RUNTIME_PREFIX + "%",)).fetchall()
            except sqlite3.OperationalError:     # no event log on this db
                return 0
            jobs: list[tuple] = []
            open_: dict[str, tuple] = {}
            for r in rows:
                lid, at = str(r["lease_id"]), float(r["at"])
                key = _job_key_of(str(r["detail"] or ""))
                if r["kind"] == "grown" and key:
                    if lid in open_:
                        jobs.append(open_.pop(lid) + (at,))
                    open_[lid] = (lid, f"{r['subject']}#{key}", at)
                elif r["kind"] in ("shrunk", "released") and lid in open_:
                    jobs.append(open_.pop(lid) + (at,))
            con.execute("BEGIN IMMEDIATE")
            con.executemany("INSERT OR IGNORE INTO job_holds (lease_id, job, started_at, ended_at) "
                            "VALUES (?,?,?,?)", jobs)
            con.execute("COMMIT")
            if jobs:
                log.info("job durations learned from the GPU event log: %d jobs", len(jobs))
            return len(jobs)
        finally:
            con.close()


#: ledgers whose GPU owner (gpu_service.build_api) runs in THIS process: any
#: Broker here on one of them decides itself — it never asks itself over the
#: socket (a forwarded call from the owner's own loop would wait on itself)
_AUTHORITY_IN_PROCESS: set = set()


class _OwnerClient:
    """R1 — a non-owner Broker's way to the ONE authority: okuro-gpu's
    control socket. Admission calls go there; bookkeeping (heartbeat,
    release, in-flight, job end) stays a local write on the shared ledger.
    A wait is one call per :data:`OWNER_CHUNK_S` with the ticket's id and
    enqueue time, so it keeps its FIFO place; an owner that does not answer
    is waited for (unknown = wait), never decided around."""

    def __init__(self, sock):
        self.sock = sock

    @classmethod
    def probe(cls, sock, ledger: Path, *, seen: bool = False) -> Optional["_OwnerClient"]:
        from okuro.inference.lease_client import LeaseError, owner_call

        try:
            status, body = owner_call("GET", "/health", timeout=5.0, socket_path=sock)
        except LeaseError:
            return cls(sock) if seen else None
        led = str(body.get("ledger") or "")
        if status != 200 or not led:
            return None
        try:
            same = Path(led).resolve() == Path(ledger).resolve()
        except OSError:
            same = False
        return cls(sock) if same else None

    def _call(self, path: str, body: dict, *, timeout_s, should_continue, on_wait,
              subject: str, poll_s: float = 1.0) -> dict:
        from okuro.inference.lease_client import LeaseError, owner_call

        if should_continue is not None and not should_continue():
            # gone before it asked: nothing is queued at the owner
            raise BrokerTimeout(f"{subject}: the waiter went away", queue={"abandoned": True})
        t0 = time.monotonic()
        while True:
            left = None if timeout_s is None else float(timeout_s) - (time.monotonic() - t0)
            chunk = OWNER_CHUNK_S if left is None else max(0.0, min(OWNER_CHUNK_S, left))
            body = dict(body, wait_s=timeout_s, chunk_s=chunk if timeout_s != 0 else None)
            try:
                status, data = owner_call("POST", path, body, timeout=chunk + 60.0,
                                          socket_path=self.sock)
            except LeaseError as exc:          # the owner restarts / is slow: wait for it
                data, status = {"kind": "waiting", "error": str(exc), "queue": {}}, 0
            if status == 200:
                return data
            kind = str(data.get("kind") or "")
            queue = dict(data.get("queue") or {})
            if kind != "waiting":
                msg = str(data.get("error") or f"{subject}: refused by the GPU owner ({status})")
                exc_cls = {"never_fits": BrokerNeverFits, "skipped": BrokerSkipped,
                           "timeout": BrokerTimeout}.get(kind, BrokerRejection)
                raise exc_cls(msg, queue=queue)
            if queue.get("ticket_id"):
                body["ticket_id"], body["enqueued_at"] = queue["ticket_id"], queue.get("enqueued_at")
            if on_wait is not None and queue:
                try:
                    on_wait(queue)
                except Exception:  # noqa: BLE001 — a status callback never stops a wait
                    pass
            gone = should_continue is not None and not should_continue()
            late = left is not None and time.monotonic() - t0 >= float(timeout_s)
            if gone or late:
                if body.get("ticket_id"):
                    try:
                        owner_call("DELETE", f"/v1/gpu/queue/{body['ticket_id']}", timeout=5.0,
                                   socket_path=self.sock)
                    except LeaseError:
                        pass
                raise BrokerTimeout(f"{subject}: the waiter went away" if gone else
                                    f"{subject}: waited {time.monotonic() - t0:.0f}s in the GPU "
                                    f"queue without a grant (its caller's deadline)",
                                    queue=dict(queue, abandoned=gone))
            if status == 0:
                time.sleep(poll_s)

    def acquire(self, broker: "Broker", model_id: str, options, **kw) -> Lease:
        exclusive = bool(kw.get("exclusive"))
        body = {"model": str(model_id), "priority": kw.get("priority", INTERACTIVE),
                "caller": kw.get("caller", ""), "ttl_s": kw.get("ttl_s", _DEFAULT_TTL_S),
                "tier": kw.get("tier", BURST), "evictable": bool(kw.get("evictable")),
                "loading": bool(kw.get("loading", True)), "holder_pid": kw.get("holder_pid"),
                "ram_gb": kw.get("ram_gb"), "serial": bool(kw.get("serial")),
                "opportunistic": bool(kw.get("opportunistic")), "exact": True,
                "profile": kw.get("profile"), "placement": kw.get("placement"),
                # the writing guard: the units it is asked for, as they are now
                "caller_units": _units_list(kw.get("caller_units")),
                # idempotency: the SAME key on every call of this acquire — a
                # retry after a lost answer gets the grant it already has
                "request_id": f"rq-{os.getpid()}-{uuid.uuid4().hex[:16]}"}
        body["ticket_id"] = body["request_id"][-12:]
        if exclusive:
            body["gpus"] = _exclusive_gpus(options)
        else:
            body["options"] = [{str(g): float(v) for g, v in o.items()}
                               for o in _normalise_options(options)]
        data = self._call("/v1/gpu/leases", body, timeout_s=0 if kw.get("opportunistic")
                          else kw.get("timeout_s"), should_continue=kw.get("should_continue"),
                          on_wait=kw.get("on_wait"), subject=str(model_id))
        return _lease_of(data)

    def admit_job(self, broker: "Broker", lease_id: str, work: str, **kw) -> bool:
        body = {"work": str(work or ""), "need_gb": float(kw.get("need_gb") or 0.0),
                "ram_gb": kw.get("ram_gb"), "job_key": kw.get("job_key", ""),
                "job": kw.get("job", ""), "priority": kw.get("priority", INTERACTIVE),
                "caller": kw.get("caller", ""), "serial": bool(kw.get("serial")),
                "why": kw.get("why", ""), "caller_unit": kw.get("caller_unit") or ""}
        keep_on = kw.get("should_continue")
        data = self._call(f"/v1/gpu/leases/{lease_id}/jobs", body, timeout_s=kw.get("timeout_s"),
                          should_continue=keep_on, on_wait=kw.get("on_wait"),
                          subject=f"{lease_id} job {work}")
        admitted = bool(data.get("admitted"))
        if admitted and work and keep_on is not None and not keep_on():
            # the owner granted it within a chunk that ran while its waiter
            # left (a Pause, a cut request): the job end is a local ledger
            # write like every other — the grant goes back at once
            broker.end_job(lease_id, work=str(work))
            raise BrokerTimeout(f"{lease_id} job {work}: the waiter went away — its grant is "
                                f"given back", queue={"abandoned": True, "work": str(work)})
        return admitted


def _units_list(units) -> list:
    """A ``caller_units`` value (iterable or callable) as a JSON list now."""
    try:
        got = units() if callable(units) else units
        return sorted({str(u) for u in (got or ()) if u})
    except Exception:  # noqa: BLE001 — unreadable: none named
        return []


def _lease_of(d: dict) -> Lease:
    """A Lease from the owner API's JSON (gpu_service._lease_dict)."""
    import dataclasses

    names = {f.name for f in dataclasses.fields(Lease)}
    kw = {k: v for k, v in d.items() if k in names}
    kw["gpus"] = tuple(int(g) for g in kw.get("gpus") or ())
    kw["vram_by_gpu"] = {int(g): float(v) for g, v in (kw.get("vram_by_gpu") or {}).items()}
    return Lease(**kw)


def wait_hint(eta_s: Optional[float]) -> str:
    """Plain words for a queued request: never a promise, never a job killed."""
    if eta_s is None:
        return "Waiting for the graphics card. Starts when the current job finishes."
    minutes = max(1, int(round(eta_s / 60.0)))
    return f"Starts in about {minutes} min"


def _job_key_of(detail: str) -> str:
    """The job key in a growth's detail ("before a load: job <key> learned")."""
    marker = "job "
    i = detail.find(marker)
    if i < 0:
        return ""
    key = detail[i + len(marker):].split(" ", 1)[0].strip(";,")
    return "" if key in ("", "?") else key


def _waited_for(status: dict, patient: bool) -> str:
    """What a refused waiter waited for, and when that was expected to free
    the room — appended to the refusal (gpu_events 'refused', HTTP 503)."""
    who, eta = status.get("eta_for"), status.get("eta_s")
    if not who and eta is None:
        return "; no estimate of when the room frees" if patient else ""
    text = f"; it waited for {who or 'the GPU'}"
    if eta is not None:
        text += f", expected to free the room in about {float(eta):.0f} s"
    if status.get("eta_basis"):
        text += f" ({status['eta_basis']})"
    if patient and status.get("patience_s") is not None:
        text += f"; patience {float(status['patience_s']):.0f} s"
    return text


def _option_gpus(options) -> list[int]:
    """Every GPU a request's options name (for the event log); [] when the
    options are not plain GPU indices or ``{gpu: gb}`` dicts."""
    try:
        return _exclusive_gpus(options)
    except (TypeError, ValueError):
        return []


def _exclusive_gpus(options) -> list[int]:
    """GPU indices of an exclusive request: an int, a list of ints, or the
    dict options of a sized request (keys taken, values ignored)."""
    if isinstance(options, int):
        return [int(options)]
    if isinstance(options, dict):
        options = [options]
    out: list[int] = []
    for o in options or []:
        if isinstance(o, dict):
            keys = [int(g) for g in o]
        else:
            keys = [int(o)]
        for g in keys:
            if g not in out:
                out.append(g)
    return out


#: Holders below this are not named in a wait reason (an idle CUDA context).
_HOLDER_MIN_GB = 0.05


def _holder_summary(rows: list[dict]) -> list[dict]:
    """Classified holder rows of one GPU → who holds how much, by identity,
    largest first. Several pids of one identity are one holder."""
    from okuro.inference.gpu_truth import DESKTOP, GOVERNED, LEASED, OKURO

    by: dict[tuple, dict] = {}
    for r in rows:
        cls = r.get("class")
        if cls == LEASED:
            kind = "okuro_tenant" if r.get("lease_kind") in ("standing", "runtime", "engine",
                                                            "own-comfyui") else "lease"
        elif cls in (OKURO, GOVERNED):
            kind = "okuro_tenant"
        elif cls == DESKTOP:           # the display itself: never "close it"
            kind = "desktop"
        else:                          # a user program: software outside okuro
            kind = "user_program"
        who = str(r.get("identity") or r.get("name") or r.get("pid"))
        key = (kind, who, r.get("lease_id") or "")
        h = by.setdefault(key, {"who": who, "kind": kind, "gb": 0.0, "pids": [],
                                "compute": False})
        if r.get("lease_id"):
            h["lease_id"] = r["lease_id"]
        h["gb"] = round(h["gb"] + float(r.get("used_mb") or 0) / 1024, 2)
        h["compute"] = h["compute"] or "C" in str(r.get("type") or "C").upper()
        if r.get("pid") not in h["pids"]:
            h["pids"].append(r.get("pid"))
    return sorted((h for h in by.values() if h["gb"] >= _HOLDER_MIN_GB),
                  key=lambda h: -h["gb"])


def _parse_options(raw) -> list[dict[int, float]]:
    try:
        return [{int(g): float(v) for g, v in o.items()} for o in json.loads(raw or "[]")]
    except (TypeError, ValueError, AttributeError):
        return []


def _row_to_lease(r: sqlite3.Row) -> Lease:
    keys = r.keys()
    gid = (r["m_group"] if "m_group" in keys else None) or r["lease_id"]
    return Lease(
        lease_id=r["lease_id"], gpu_index=r["gpu_index"], model_id=r["model_id"],
        tier=r["tier"], vram_gb=r["vram_gb"], state=r["state"],
        created_at=r["created_at"], heartbeat_at=r["heartbeat_at"],
        ttl_s=r["ttl_s"], caller=r["caller"], group_id=gid,
        gpus=(r["gpu_index"],), vram_by_gpu={r["gpu_index"]: r["vram_gb"]},
        option=int((r["m_opt"] if "m_opt" in keys else 0) or 0),
        phase=(r["m_phase"] if "m_phase" in keys else None) or READY,
        evictable=bool((r["m_evictable"] if "m_evictable" in keys else 0) or 0),
        priority=(r["m_priority"] if "m_priority" in keys else None) or INTERACTIVE,
        exclusive=bool((r["m_exclusive"] if "m_exclusive" in keys else 0) or 0),
        holder_pid=int((r["h_pid"] if "h_pid" in keys else 0) or 0),
        planned_gb=float((r["m_planned"] if "m_planned" in keys else 0) or 0) or r["vram_gb"],
        settle=bool((r["m_settle"] if "m_settle" in keys else 0) or 0),
        whole=bool((r["m_whole"] if "m_whole" in keys else 0) or 0)
        or bool((r["m_exclusive"] if "m_exclusive" in keys else 0) or 0),
        ram_gb=float((r["m_ram"] if "m_ram" in keys else 0) or 0),
    )
